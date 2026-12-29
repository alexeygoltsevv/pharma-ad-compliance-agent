"""OpenAI-compatible embeddings client for local/RF endpoints (zero foreign egress)."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from ..agents._llm import _parse_provider_host, _redact_secret, _safe_preview

EMBEDDING_DIM = 1024

_DEFAULT_EMBED_BASE_URL = "http://127.0.0.1:8001/v1"
_DEFAULT_EMBED_MODEL = "BAAI/bge-m3"
_DEFAULT_EMBED_TIMEOUT = 30.0


class EmbeddingError(RuntimeError):
    """Raised when the configured embedding endpoint cannot return valid vectors."""


@dataclass(frozen=True, slots=True)
class EmbeddingConfig:
    """Runtime settings for the RF / on-prem OpenAI-compatible embeddings server."""

    base_url: str
    api_key: str | None
    model: str
    timeout_s: float


def _parse_origin(base_url: str) -> tuple[str, str, int] | None:
    """Return normalized `(scheme, hostname, port)` for an http(s) URL, or None if invalid."""
    try:
        parsed = urlparse(base_url)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    default_port = 443 if scheme == "https" else 80
    return scheme, parsed.hostname.lower(), port if port is not None else default_port


def load_embedding_config() -> EmbeddingConfig:
    """Load embedding settings dynamically from env vars with same-origin LLM fallbacks."""
    embed_base_raw = os.environ.get("PHARMA_AD_EMBED_BASE_URL", "").strip()
    llm_base_raw = os.environ.get("PHARMA_AD_LLM_BASE_URL", "").strip()
    base_url = (embed_base_raw or llm_base_raw or _DEFAULT_EMBED_BASE_URL).rstrip("/")

    embed_key = os.environ.get("PHARMA_AD_EMBED_API_KEY", "").strip() or None
    llm_key = os.environ.get("PHARMA_AD_LLM_API_KEY", "").strip() or None
    embed_origin = _parse_origin(embed_base_raw) if embed_base_raw else None
    llm_origin = _parse_origin(llm_base_raw) if llm_base_raw else None
    same_origin = embed_origin is not None and llm_origin is not None and embed_origin == llm_origin
    if embed_key:
        api_key = embed_key
    elif llm_key and (not embed_base_raw or same_origin):
        api_key = llm_key
    else:
        api_key = None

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
        detail = _redact_secret(str(exc), config.api_key, base_url=config.base_url)
        raise EmbeddingError(
            f"Embedding endpoint {provider_host} request failed: {detail}"
        ) from None

    if response.status_code < 200 or response.status_code >= 300:
        detail = _safe_preview(
            response.text,
            api_key=config.api_key,
            base_url=config.base_url,
            limit=300,
        )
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
