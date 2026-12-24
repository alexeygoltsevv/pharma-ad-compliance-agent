"""OpenAI-compatible embeddings client for local/RF endpoints (zero foreign egress)."""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

EMBEDDING_DIM = 1024

_DEFAULT_EMBED_BASE_URL = "http://127.0.0.1:8001/v1"
_DEFAULT_EMBED_MODEL = "BAAI/bge-m3"
_DEFAULT_EMBED_TIMEOUT = 30.0

_URL_USERINFO_RE = re.compile(r"(https?://)[^@\s/]+@")
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#]+)[?#][^\s]*")


class EmbeddingError(RuntimeError):
    """Raised when the configured embedding endpoint cannot return valid vectors."""


@dataclass(frozen=True, slots=True)
class EmbeddingConfig:
    """Runtime settings for the RF / on-prem OpenAI-compatible embeddings server."""

    base_url: str
    api_key: str | None
    model: str
    timeout_s: float


def _parse_provider_host(base_url: str) -> str:
    """Return `host[:port]` from an http(s) URL without credentials, path, or query."""
    try:
        parsed = urlparse(base_url)
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"{host}:{port}" if port is not None else host


def _redact_secret(text: str, api_key: str | None) -> str:
    sanitized = text
    if api_key:
        sanitized = sanitized.replace(api_key, "***")
    sanitized = _URL_USERINFO_RE.sub(r"\1***@", sanitized)
    sanitized = _URL_QUERY_RE.sub(r"\1", sanitized)
    return sanitized


def load_embedding_config() -> EmbeddingConfig:
    """Load embedding settings dynamically from env vars with local/RF LLM fallbacks."""
    base_url = (
        os.environ.get("PHARMA_AD_EMBED_BASE_URL", "").strip()
        or os.environ.get("PHARMA_AD_LLM_BASE_URL", "").strip()
        or _DEFAULT_EMBED_BASE_URL
    ).rstrip("/")
    api_key = (
        os.environ.get("PHARMA_AD_EMBED_API_KEY", "").strip()
        or os.environ.get("PHARMA_AD_LLM_API_KEY", "").strip()
        or None
    )
    model = os.environ.get("PHARMA_AD_EMBED_MODEL", "").strip() or _DEFAULT_EMBED_MODEL

    timeout_raw = os.environ.get("PHARMA_AD_EMBED_TIMEOUT", "").strip()
    if timeout_raw:
        try:
            timeout_s = float(timeout_raw)
        except ValueError:
            raise EmbeddingError("PHARMA_AD_EMBED_TIMEOUT must be a positive number") from None
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise EmbeddingError("PHARMA_AD_EMBED_TIMEOUT must be a positive finite number")
    else:
        timeout_s = _DEFAULT_EMBED_TIMEOUT

    return EmbeddingConfig(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_s=timeout_s,
    )


def _validate_and_order_embeddings(payload: Any, expected_count: int) -> list[list[float]]:
    if not isinstance(payload, dict):
        raise EmbeddingError("Embedding response must be a JSON object")
    items = payload.get("data")
    if not isinstance(items, list):
        raise EmbeddingError("Embedding response missing 'data' list")
    if len(items) != expected_count:
        raise EmbeddingError(
            f"Embedding response count mismatch: expected {expected_count}, got {len(items)}"
        )

    ordered: dict[int, list[float]] = {}
    expected_dim: int | None = None
    for item in items:
        if not isinstance(item, dict):
            raise EmbeddingError("Embedding item must be an object")
        idx = item.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise EmbeddingError("Embedding item missing integer 'index'")
        if idx < 0 or idx >= expected_count:
            raise EmbeddingError(f"Embedding item index out of range: {idx}")
        if idx in ordered:
            raise EmbeddingError(f"Duplicate embedding item index: {idx}")

        raw_vec = item.get("embedding")
        if not isinstance(raw_vec, list) or not raw_vec:
            raise EmbeddingError(f"Embedding vector at index {idx} must be a non-empty list")
        vec: list[float] = []
        for value in raw_vec:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise EmbeddingError(f"Embedding vector at index {idx} contains non-numeric value")
            fval = float(value)
            if not math.isfinite(fval):
                raise EmbeddingError(f"Embedding vector at index {idx} contains non-finite value")
            vec.append(fval)

        if expected_dim is None:
            expected_dim = len(vec)
        elif len(vec) != expected_dim:
            raise EmbeddingError(
                f"Inconsistent embedding dimensions: expected {expected_dim}, got {len(vec)}"
            )
        ordered[idx] = vec

    return [ordered[i] for i in range(expected_count)]


async def embed_texts(
    texts: list[str],
    *,
    client: httpx.AsyncClient | None = None,
) -> list[list[float]]:
    """Call OpenAI-compatible `POST {base_url}/embeddings` and return ordered float vectors."""
    if not texts:
        return []

    config = load_embedding_config()
    provider_host = _parse_provider_host(config.base_url)
    if not provider_host:
        raise EmbeddingError("Invalid PHARMA_AD_EMBED_BASE_URL: expected http(s) URL with host")

    url = f"{config.base_url}/embeddings"
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    body = {"model": config.model, "input": texts}

    async def _post(active_client: httpx.AsyncClient) -> httpx.Response:
        return await active_client.post(
            url,
            headers=headers,
            json=body,
            timeout=config.timeout_s,
        )

    try:
        if client is not None:
            response = await _post(client)
        else:
            async with httpx.AsyncClient(timeout=config.timeout_s) as owned_client:
                response = await _post(owned_client)
    except httpx.HTTPError as exc:
        detail = _redact_secret(str(exc), config.api_key)
        raise EmbeddingError(
            f"Embedding endpoint {provider_host} request failed: {detail}"
        ) from None

    if response.status_code < 200 or response.status_code >= 300:
        detail = _redact_secret(response.text[:300], config.api_key)
        raise EmbeddingError(
            f"Embedding endpoint {provider_host} returned HTTP {response.status_code}: {detail}"
        )

    try:
        payload = response.json()
    except ValueError:
        raise EmbeddingError(
            f"Embedding endpoint {provider_host} returned invalid JSON"
        ) from None

    return _validate_and_order_embeddings(payload, len(texts))
