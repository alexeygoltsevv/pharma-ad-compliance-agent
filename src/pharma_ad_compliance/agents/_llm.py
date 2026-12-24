"""Thin OpenAI-compatible HTTP client for RF/on-prem LLM deployments.

Supports local vLLM / SGLang / Ollama servers as well as Russian corporate
endpoints exposing ``POST /chat/completions`` (Cloud.ru, Yandex AI Studio,
GigaChat OpenAI proxy).

SAFETY INVARIANT: never pass ``tools``, ``tool_choice``, or ``functions`` in
the request payload — ad copy, PDFs, banners, and URLs are untrusted data.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Literal, TypeVar
from urllib.parse import parse_qsl, urlparse
from weakref import WeakKeyDictionary

import httpx
from pydantic import BaseModel, ValidationError

# (media_type, raw_bytes) pairs for vision input, e.g. ("image/png", b"...").
ImageInput = tuple[str, bytes]

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
_DEFAULT_MODEL_NAME = "Qwen/Qwen2.5-72B-Instruct"
_DEFAULT_FAST_MODEL_NAME = "Qwen/Qwen2.5-14B-Instruct"

DEFAULT_MODEL = os.environ.get("PHARMA_AD_MODEL", _DEFAULT_MODEL_NAME)
# Shared fast model for mechanical tasks (classifier, editor rewrite, scoring, OCR).
FAST_MODEL = os.environ.get("PHARMA_AD_FAST_MODEL", _DEFAULT_FAST_MODEL_NAME)
VISION_MODEL: str | None = os.environ.get("PHARMA_AD_VISION_MODEL", "").strip() or None


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("", "0", "false", "no", "off")


def _json_schema_mode() -> Literal["auto", "off"]:
    raw = os.environ.get("PHARMA_AD_JSON_SCHEMA_MODE", "auto").strip().lower()
    if raw in ("off", "0", "false", "no"):
        return "off"
    if raw in ("", "auto"):
        return "auto"
    logger.warning("Unknown PHARMA_AD_JSON_SCHEMA_MODE=%r; defaulting to 'auto'", raw)
    return "auto"


@dataclass(frozen=True)
class LLMConfig:
    """Resolved runtime configuration for the OpenAI-compatible LLM endpoint."""

    base_url: str
    api_key: str | None
    model: str
    fast_model: str
    vision_base_url: str | None
    vision_model: str | None
    timeout_s: float
    max_concurrency: int
    json_schema_mode: Literal["auto", "off"] = "auto"


def load_llm_config() -> LLMConfig:
    """Read OpenAI-compatible LLM settings dynamically from environment variables."""
    base_url = (os.environ.get("PHARMA_AD_LLM_BASE_URL", "").strip() or _DEFAULT_BASE_URL).rstrip(
        "/"
    )
    api_key = os.environ.get("PHARMA_AD_LLM_API_KEY", "").strip() or None
    model = os.environ.get("PHARMA_AD_MODEL", "").strip() or _DEFAULT_MODEL_NAME
    fast_model = os.environ.get("PHARMA_AD_FAST_MODEL", "").strip() or _DEFAULT_FAST_MODEL_NAME
    vision_base_url = os.environ.get("PHARMA_AD_VISION_BASE_URL", "").strip().rstrip("/") or None
    vision_model = os.environ.get("PHARMA_AD_VISION_MODEL", "").strip() or None
    timeout_raw = os.environ.get("PHARMA_AD_LLM_TIMEOUT", "").strip()
    timeout_s = float(timeout_raw) if timeout_raw else 120.0
    conc_raw = os.environ.get("PHARMA_AD_MAX_CONCURRENCY", "").strip()
    max_concurrency = int(conc_raw) if conc_raw else 6
    return LLMConfig(
        base_url=base_url,
        api_key=api_key,
        model=model,
        fast_model=fast_model,
        vision_base_url=vision_base_url,
        vision_model=vision_model,
        timeout_s=timeout_s,
        max_concurrency=max_concurrency,
        json_schema_mode=_json_schema_mode(),
    )


# Per-call latency logging. Off by default; enable with PHARMA_AD_TIMING=1.
_TIMING = _env_flag("PHARMA_AD_TIMING", False)
if _TIMING and not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

# Cap concurrent LLM calls per event loop (6 fits all rule checkers in one wave).
_SEMAPHORES: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    WeakKeyDictionary()
)

_MAX_RETRIES = 2
_RETRY_INITIAL_DELAY = 1.5  # seconds; doubles on each retry
_TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_SCHEMA_ERROR_MARKERS = (
    "response_format",
    "json_schema",
    "json schema",
    "guided_json",
    "structured",
    "unsupported parameter",
    "extra inputs are not permitted",
    "unknown field",
)

_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think>", re.IGNORECASE | re.DOTALL)
_THINK_UNCLOSED_RE = re.compile(r"<think\b[^>]*>.*$", re.IGNORECASE | re.DOTALL)
_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
_JSON_START_RE = re.compile(r"[\[{]")
_JSON_DECODER = json.JSONDecoder()


class LLMOutputError(RuntimeError):
    """Raised when the model returns text that cannot be parsed into the expected schema."""


class LLMUnavailableError(RuntimeError):
    """Raised when requests to the OpenAI-compatible LLM endpoint fail."""


def _parse_provider_host(base_url: str) -> str:
    """Extract only host[:port] from an http(s) URL, never credentials, path, or query."""
    if not base_url:
        return ""
    try:
        parsed = urlparse(base_url)
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"{host}:{port}" if port is not None else host


def auth_summary() -> dict[str, str | bool]:
    """Return a non-secret summary of LLM endpoint configuration."""
    config = load_llm_config()
    provider_host = _parse_provider_host(config.base_url)
    configured = bool(provider_host)
    return {
        "mode": "openai_compatible" if configured else "unconfigured",
        "configured": configured,
        "provider_host": provider_host,
        "has_api_key": bool(config.api_key),
    }


def _get_semaphore(max_concurrency: int | None = None) -> asyncio.Semaphore:
    """Return a concurrency semaphore bound to the currently running event loop."""
    loop = asyncio.get_running_loop()
    sem = _SEMAPHORES.get(loop)
    if sem is None:
        limit = max_concurrency if max_concurrency is not None else load_llm_config().max_concurrency
        sem = asyncio.Semaphore(limit)
        _SEMAPHORES[loop] = sem
    return sem


def _strip_think_tags(raw: str) -> str:
    """Remove ``<think>...</think>`` reasoning blocks and any unclosed ``<think>`` tail."""
    cleaned = _THINK_BLOCK_RE.sub("", raw)
    return _THINK_UNCLOSED_RE.sub("", cleaned)


def _is_transient_status(status_code: int) -> bool:
    return status_code in _TRANSIENT_STATUS_CODES


def _is_unsupported_json_schema_error(status_code: int, body_text: str) -> bool:
    if status_code not in (400, 422):
        return False
    lowered = body_text.lower()
    return any(marker in lowered for marker in _SCHEMA_ERROR_MARKERS)


def _resolve_target(
    config: LLMConfig,
    *,
    model: str | None,
    images: list[ImageInput] | None,
) -> tuple[str, str]:
    """Return ``(base_url, resolved_model)`` honoring optional VLM overrides."""
    if images:
        base_url = config.vision_base_url or config.base_url
        resolved_model = config.vision_model or model or config.model
        return base_url, resolved_model
    return config.base_url, model or config.model


def _build_messages(
    prompt: str,
    system_prompt: str,
    images: list[ImageInput] | None = None,
) -> list[dict[str, Any]]:
    """Build OpenAI chat-completions messages with optional base64 image_url parts."""
    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    if not images:
        messages.append({"role": "user", "content": prompt})
        return messages

    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for media_type, data in images:
        encoded = base64.b64encode(data).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{media_type};base64,{encoded}"},
            }
        )
    messages.append({"role": "user", "content": parts})
    return messages


def _messages_with_schema_hint(
    messages: list[dict[str, Any]],
    response_schema: type[BaseModel],
) -> list[dict[str, Any]]:
    """Append compact JSON schema instructions when ``response_format`` is omitted."""
    schema_json = json.dumps(response_schema.model_json_schema(), ensure_ascii=False)
    hint = f"\n\nОтветь строго валидным JSON по схеме:\n{schema_json}"
    if messages and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
        updated = dict(messages[0])
        updated["content"] = messages[0]["content"] + hint
        return [updated, *messages[1:]]
    return [{"role": "system", "content": hint.strip()}, *messages]


def _build_payload(
    *,
    model: str,
    messages: list[dict[str, Any]],
    response_schema: type[BaseModel] | None,
    use_json_schema: bool,
) -> dict[str, Any]:
    """Build a locked-down chat-completions payload with zero tool definitions."""
    # SAFETY INVARIANT: never send tools, tool_choice, or functions on untrusted ad copy.
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
    }
    if response_schema is not None and use_json_schema:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": response_schema.__name__,
                "schema": response_schema.model_json_schema(),
            },
        }
    return payload


async def _post_chat_completions(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_s: float,
) -> httpx.Response:
    """Send a single POST request to an OpenAI-compatible ``/chat/completions`` URL."""
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        return await client.post(url, headers=headers, json=payload)


def _extract_message_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                chunks.append(part["text"])
            elif isinstance(part, str):
                chunks.append(part)
        return "".join(chunks)
    if content is None:
        return ""
    raise LLMOutputError(f"Unsupported assistant message content type: {type(content).__name__}")


def _parse_chat_completion(
    response: httpx.Response,
    *,
    resolved_model: str,
    elapsed: float,
    api_key: str | None = None,
    base_url: str = "",
) -> str:
    """Extract and sanitize assistant text from a 2xx chat-completions response."""
    try:
        data = response.json()
    except ValueError as e:
        preview = _safe_preview(response.text, api_key=api_key, base_url=base_url)
        raise LLMOutputError(f"LLM endpoint returned non-JSON body: {preview!r}") from e

    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        preview = _safe_preview(response.text, api_key=api_key, base_url=base_url)
        raise LLMOutputError(
            f"LLM endpoint response missing non-empty choices: {preview!r}"
        )

    choice = choices[0]
    finish_reason = choice.get("finish_reason")
    if finish_reason is not None and finish_reason not in ("stop", ""):
        logger.warning(
            "LLM model %s stopped with non-default finish_reason=%s",
            resolved_model,
            finish_reason,
        )

    message = choice.get("message")
    if not isinstance(message, dict):
        preview = _safe_preview(response.text, api_key=api_key, base_url=base_url)
        raise LLMOutputError(
            f"LLM endpoint choice missing message object: {preview!r}"
        )

    raw_content = _extract_message_content(message.get("content"))
    saw_thinking = "<think" in raw_content.lower()
    cleaned = _strip_think_tags(raw_content).strip()

    _log_call_observability(
        resolved_model=resolved_model,
        elapsed=elapsed,
        saw_thinking=saw_thinking,
        out_chars=len(cleaned),
    )
    _log_usage_metadata(data.get("usage"))
    return cleaned


def _redact_secret(
    text: str,
    secret: str | None,
    *,
    base_url: str = "",
) -> str:
    """Redact API key and any credentials/query strings present in ``base_url``."""
    redacted = text
    replacements: list[tuple[str, str]] = []
    if secret:
        replacements.append((secret, "[REDACTED]"))
    if base_url:
        try:
            parsed = urlparse(base_url)
        except ValueError:
            parsed = None
        if parsed is not None:
            if "@" in parsed.netloc:
                safe_host = _parse_provider_host(base_url) or "[REDACTED]"
                replacements.append((parsed.netloc, safe_host))
            if parsed.password:
                replacements.append((parsed.password, "[REDACTED]"))
            if parsed.query:
                replacements.append((f"?{parsed.query}", "?[REDACTED]"))
                replacements.append((parsed.query, "[REDACTED]"))
                for _key, value in parse_qsl(parsed.query, keep_blank_values=False):
                    if len(value) >= 4:
                        replacements.append((value, "[REDACTED]"))
    seen: set[str] = set()
    for token, mask in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
        if token in seen:
            continue
        seen.add(token)
        if token in redacted:
            redacted = redacted.replace(token, mask)
    return redacted


def _safe_preview(
    text: str,
    *,
    api_key: str | None,
    base_url: str = "",
    limit: int = 300,
) -> str:
    """Redact secrets before truncating so secret prefixes cannot straddle the cut."""
    return _redact_secret(text, api_key, base_url=base_url)[:limit]


async def _run_with_retries(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None = None,
    images: list[ImageInput] | None = None,
    response_schema: type[BaseModel] | None = None,
) -> str:
    """Execute chat-completions call with concurrency cap, timeout, fallback, and retries."""
    config = load_llm_config()
    base_url, resolved_model = _resolve_target(config, model=model, images=images)
    provider_host = _parse_provider_host(base_url) or "<invalid-host>"
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"

    base_messages = _build_messages(prompt, system_prompt, images=images)
    use_json_schema = response_schema is not None and config.json_schema_mode == "auto"
    schema_fallback_used = False
    last_error_msg: str | None = None
    attempt = 0

    while attempt <= _MAX_RETRIES:
        messages = (
            _messages_with_schema_hint(base_messages, response_schema)
            if response_schema is not None and not use_json_schema
            else base_messages
        )
        payload = _build_payload(
            model=resolved_model,
            messages=messages,
            response_schema=response_schema,
            use_json_schema=use_json_schema,
        )
        try:
            async with _get_semaphore(config.max_concurrency):
                started = time.perf_counter()
                response = await asyncio.wait_for(
                    _post_chat_completions(
                        url=url,
                        headers=headers,
                        payload=payload,
                        timeout_s=config.timeout_s,
                    ),
                    timeout=config.timeout_s,
                )
            elapsed = time.perf_counter() - started

            if response.status_code < 200 or response.status_code >= 300:
                if (
                    use_json_schema
                    and not schema_fallback_used
                    and _is_unsupported_json_schema_error(response.status_code, response.text)
                ):
                    logger.info(
                        "LLM endpoint (%s) rejected response_format json_schema (HTTP %d); "
                        "retrying once without response_format",
                        provider_host,
                        response.status_code,
                    )
                    use_json_schema = False
                    schema_fallback_used = True
                    continue

                body_preview = _safe_preview(
                    response.text,
                    api_key=config.api_key,
                    base_url=base_url,
                )
                status_err = RuntimeError(
                    f"HTTP {response.status_code} from {provider_host}: {body_preview}"
                )
                if attempt < _MAX_RETRIES and _is_transient_status(response.status_code):
                    last_error_msg = str(status_err)
                    delay = _RETRY_INITIAL_DELAY * (2**attempt) + random.uniform(0, 0.5)
                    logger.warning(
                        "Transient LLM HTTP error (attempt %s/%s): %s — retrying in %.1fs",
                        attempt + 1,
                        _MAX_RETRIES + 1,
                        status_err,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    attempt += 1
                    continue
                raise LLMUnavailableError(
                    f"LLM endpoint ({provider_host}) returned HTTP {response.status_code}: "
                    f"{body_preview}"
                ) from status_err

            return _parse_chat_completion(
                response,
                resolved_model=resolved_model,
                elapsed=elapsed,
                api_key=config.api_key,
                base_url=base_url,
            )
        except (LLMOutputError, LLMUnavailableError):
            raise
        except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
            redacted_exc = _redact_secret(str(exc), config.api_key, base_url=base_url)
            raise LLMUnavailableError(
                f"Invalid LLM endpoint URL ({provider_host}): {redacted_exc}"
            ) from None
        except (TimeoutError, httpx.TimeoutException, httpx.TransportError) as exc:
            redacted_exc = _redact_secret(str(exc), config.api_key, base_url=base_url)
            last_error_msg = redacted_exc
            if attempt < _MAX_RETRIES:
                delay = _RETRY_INITIAL_DELAY * (2**attempt) + random.uniform(0, 0.5)
                logger.warning(
                    "Transient LLM transport error (attempt %s/%s): %s — retrying in %.1fs",
                    attempt + 1,
                    _MAX_RETRIES + 1,
                    redacted_exc,
                    delay,
                )
                await asyncio.sleep(delay)
                attempt += 1
                continue
            break

    raise LLMUnavailableError(
        f"LLM endpoint ({provider_host}) failed after {_MAX_RETRIES + 1} attempt(s): "
        f"{last_error_msg}"
    ) from None


async def _collect_text(
    prompt: str,
    system_prompt: str,
    model: str | None = None,
    images: list[ImageInput] | None = None,
    response_schema: type[BaseModel] | None = None,
) -> str:
    """Run a single-turn OpenAI-compatible call and return cleaned assistant text."""
    return await _run_with_retries(
        prompt=prompt,
        system_prompt=system_prompt,
        model=model,
        images=images,
        response_schema=response_schema,
    )


def _log_call_observability(
    *,
    resolved_model: str,
    elapsed: float,
    saw_thinking: bool,
    out_chars: int,
) -> None:
    """Log per-call latency metadata when PHARMA_AD_TIMING is enabled."""
    if _TIMING:
        logger.info(
            "llm call: model=%s elapsed=%.1fs thinking=%s out_chars=%d",
            resolved_model,
            elapsed,
            saw_thinking,
            out_chars,
        )


def _log_usage_metadata(usage: Any) -> None:
    """Log OpenAI-style token usage metadata when PHARMA_AD_TIMING is enabled."""
    if not _TIMING or not isinstance(usage, dict):
        return
    logger.info(
        "llm usage: in=%s out=%s total=%s",
        usage.get("prompt_tokens"),
        usage.get("completion_tokens"),
        usage.get("total_tokens"),
    )


def _find_json_span(text: str) -> str | None:
    """Return the earliest valid JSON object or array substring in ``text``."""
    for match in _JSON_START_RE.finditer(text):
        start = match.start()
        try:
            obj, end = _JSON_DECODER.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict | list):
            return text[start:end]
    return None


def _extract_json(raw: str) -> str:
    """Strip ``<think>`` blocks and pull the first valid JSON object/array from model output.

    Tries fenced code blocks first, then scans from each ``{`` or ``[`` with
    ``json.JSONDecoder().raw_decode`` so brackets, braces, and escaped quotes
    inside JSON strings are handled accurately.
    """
    cleaned = _strip_think_tags(raw)
    for fenced in _JSON_BLOCK_RE.finditer(cleaned):
        span = _find_json_span(fenced.group(1))
        if span is not None:
            return span
    span = _find_json_span(cleaned)
    if span is not None:
        return span
    raise LLMOutputError(
        f"no JSON object or array found in model output: {cleaned[:200]!r}"
    )


async def run_json(
    *,
    prompt: str,
    system_prompt: str,
    schema: type[T],
    model: str | None = None,
    images: list[ImageInput] | None = None,
) -> T:
    """Call OpenAI-compatible ``/chat/completions`` and validate JSON into ``schema``."""
    result = await _run_with_retries(
        prompt=prompt,
        system_prompt=system_prompt,
        model=model,
        images=images,
        response_schema=schema,
    )
    payload = _extract_json(result)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as e:
        raise LLMOutputError(f"Model returned invalid JSON:\n{result[:500]}") from e
    try:
        return schema.model_validate(data)
    except ValidationError as e:
        raise LLMOutputError(
            f"Model JSON did not match {schema.__name__}: {e}\nRaw: {result[:500]}"
        ) from e


async def run_text(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None = None,
    images: list[ImageInput] | None = None,
) -> str:
    """Same as ``run_json`` but returns cleaned text — used by the editor agent."""
    return await _collect_text(
        prompt=prompt,
        system_prompt=system_prompt,
        model=model,
        images=images,
    )
