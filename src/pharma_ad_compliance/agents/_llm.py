"""Thin wrapper around `google-antigravity` SDK for structured-output LLM calls.

Supports Gemini Developer API (`GEMINI_API_KEY`, default) and Vertex AI:
- Standard Mode (ADC): `PHARMA_AD_VERTEX=1` with `GOOGLE_CLOUD_PROJECT` and
  `GOOGLE_CLOUD_LOCATION`.
- Express Mode: `PHARMA_AD_VERTEX=1` with `GOOGLE_API_KEY` or `GEMINI_API_KEY`
  (when `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION` are unset).
Each call runs with `CapabilitiesConfig(enabled_tools=[], enable_subagents=False)`
so the agent is pure text/image-in, text/JSON-out and cannot invoke tools or
spawn subagents on untrusted creative content.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from typing import Any, TypeVar
from weakref import WeakKeyDictionary

from google.antigravity import (
    Agent,
    CapabilitiesConfig,
    GeminiAPIEndpoint,
    GeminiModelOptions,
    Image,
    LocalAgentConfig,
    ModelTarget,
    ModelType,
    ThinkingLevel,
    VertexEndpoint,
    types,
)
from google.antigravity.types import (
    AntigravityCancelledError,
    AntigravityConnectionError,
    AntigravityExecutionError,
    AntigravityValidationError,
    ToolExecutionError,
    UsageMetadata,
)
from pydantic import BaseModel, ValidationError

# (media_type, raw_bytes) pairs for vision input, e.g. ("image/png", b"...").
ImageInput = tuple[str, bytes]

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

DEFAULT_MODEL = os.environ.get("PHARMA_AD_MODEL", "gemini-2.5-pro")
# Shared fast model for mechanical tasks (classifier, editor rewrite, scoring, OCR).
FAST_MODEL = os.environ.get("PHARMA_AD_FAST_MODEL", "gemini-2.5-flash")


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("", "0", "false", "no", "off")


def _use_vertex() -> bool:
    return (
        _env_flag("PHARMA_AD_VERTEX", False)
        or _env_flag("GOOGLE_GENAI_USE_VERTEXAI", False)
        or _env_flag("GOOGLE_GENAI_USE_ENTERPRISE", False)
    )


def _thinking_enabled() -> bool:
    return _env_flag("PHARMA_AD_THINKING", False)


# Per-call latency logging. Off by default; enable with PHARMA_AD_TIMING=1.
_TIMING = _env_flag("PHARMA_AD_TIMING", False)
if _TIMING and not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

# Cap concurrent Antigravity agent sessions (6 fits all rule checkers in one wave).
_CONCURRENT_LLM_CALLS = int(os.environ.get("PHARMA_AD_MAX_CONCURRENCY", "6"))
_SEMAPHORES: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    WeakKeyDictionary()
)

_MAX_RETRIES = 2
_RETRY_INITIAL_DELAY = 1.5  # seconds; doubles on each retry

# Hard ceiling per LLM call (model execution time only; semaphore wait excluded).
_LLM_TIMEOUT = float(os.environ.get("PHARMA_AD_LLM_TIMEOUT", "120"))

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
_JSON_START_RE = re.compile(r"[\[{]")
_JSON_DECODER = json.JSONDecoder()

_PROMPT_CACHE_WARNED = False


class LLMOutputError(RuntimeError):
    """Raised when the model returns text that cannot be parsed into the expected schema."""


class LLMUnavailableError(RuntimeError):
    """Raised when all retries to the underlying Antigravity SDK fail."""


class _NonTransientStopError(RuntimeError):
    """Raised when the model terminates with a non-retryable StopReason."""

    def __init__(self, message: str, *, stop_reason: types.StopReason) -> None:
        super().__init__(message)
        self.stop_reason = stop_reason


def _vertex_auth() -> tuple[str | None, str | None, str | None]:
    """Resolve mutually exclusive Vertex auth as `(project, location, api_key)`.

    Standard Mode (`project`/`location`) takes precedence whenever either
    `GOOGLE_CLOUD_PROJECT` or `GOOGLE_CLOUD_LOCATION` is set; otherwise Express
    Mode uses `GOOGLE_API_KEY` or `GEMINI_API_KEY`.
    """
    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip() or None
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "").strip() or None
    if project or location:
        return project, location, None
    api_key = (
        os.environ.get("GOOGLE_API_KEY", "").strip()
        or os.environ.get("GEMINI_API_KEY", "").strip()
        or None
    )
    return None, None, api_key


def auth_summary() -> dict[str, str | bool]:
    """Return a non-secret summary of LLM authentication configuration."""
    if _use_vertex():
        project, location, api_key = _vertex_auth()
        if api_key is not None:
            return {
                "mode": "vertex",
                "configured": True,
                "vertex": True,
                "vertex_mode": "express",
            }
        configured = bool(project and location)
        return {
            "mode": "vertex" if configured else "unconfigured",
            "configured": configured,
            "vertex": True,
            "has_project": bool(project),
            "has_location": bool(location),
        }
    has_api_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    return {
        "mode": "api_key" if has_api_key else "unconfigured",
        "configured": has_api_key,
        "vertex": False,
    }


def _get_semaphore() -> asyncio.Semaphore:
    """Return a concurrency semaphore bound to the currently running event loop."""
    loop = asyncio.get_running_loop()
    sem = _SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_CONCURRENT_LLM_CALLS)
        _SEMAPHORES[loop] = sem
    return sem


def _is_transient_sdk_error(exc: BaseException) -> bool:
    """Decide whether a failed call is worth retrying."""
    if isinstance(
        exc,
        AntigravityValidationError | AntigravityCancelledError | ToolExecutionError,
    ):
        return False
    stop_reason = getattr(exc, "stop_reason", None)
    if stop_reason == types.StopReason.QUOTA_EXHAUSTED:
        return False
    msg = str(exc).upper()
    if (
        "QUOTA_EXHAUSTED" in msg
        or "QUOTA EXHAUSTED" in msg
        or "API_KEY" in msg
        or "UNAUTHENTICATED" in msg
        or "PERMISSION_DENIED" in msg
    ):
        return False
    if isinstance(exc, TimeoutError | AntigravityConnectionError | AntigravityExecutionError):
        return True
    return (
        "UNAVAILABLE" in msg
        or "DEADLINE_EXCEEDED" in msg
        or "CONNECTION" in msg
        or "TEMPORARY" in msg
    )


def _build_agent_config(
    *,
    system_prompt: str,
    model: str | None = None,
    response_schema: type[BaseModel] | None = None,
) -> LocalAgentConfig:
    """Build a locked-down LocalAgentConfig with all tools and subagents disabled."""
    resolved_model = model or DEFAULT_MODEL
    options = (
        None
        if _thinking_enabled()
        else GeminiModelOptions(thinking_level=ThinkingLevel.MINIMAL)
    )
    if _use_vertex():
        project, location, vertex_api_key = _vertex_auth()
        endpoint: GeminiAPIEndpoint | VertexEndpoint = VertexEndpoint(
            project=project,
            location=location,
            api_key=vertex_api_key,
            options=options,
        )
        # Pass vertex and auth kwargs at top level too so LocalAgentConfig's
        # default image model inherits the matching VertexEndpoint mode.
        return LocalAgentConfig(
            system_instructions=system_prompt,
            # SAFETY INVARIANT: never expose built-in tools or subagents to untrusted ad copy.
            capabilities=CapabilitiesConfig(enabled_tools=[], enable_subagents=False),
            response_schema=response_schema,
            models=[
                ModelTarget(
                    name=resolved_model,
                    types=[ModelType.TEXT],
                    endpoint=endpoint,
                )
            ],
            vertex=True,
            project=project,
            location=location,
            api_key=vertex_api_key,
        )

    api_key = os.environ.get("GEMINI_API_KEY", "").strip() or None
    endpoint = GeminiAPIEndpoint(
        api_key=api_key,
        options=options,
    )
    return LocalAgentConfig(
        system_instructions=system_prompt,
        # SAFETY INVARIANT: never expose built-in tools or subagents to untrusted ad copy.
        capabilities=CapabilitiesConfig(enabled_tools=[], enable_subagents=False),
        response_schema=response_schema,
        models=[
            ModelTarget(
                name=resolved_model,
                types=[ModelType.TEXT],
                endpoint=endpoint,
            )
        ],
        vertex=False,
        api_key=api_key,
    )


def _build_prompt(
    text: str, images: list[ImageInput] | None = None
) -> str | list[str | Image]:
    """Return a plain string for text-only calls, or `[text, Image, ...]` for vision."""
    if not images:
        return text
    parts: list[str | Image] = [text]
    for media_type, data in images:
        parts.append(Image(data=data, mime_type=media_type))
    return parts


async def _execute_agent(
    prompt: str | list[str | Image],
    config: LocalAgentConfig,
    *,
    expect_structured: bool,
) -> tuple[str | dict[str, Any], bool]:
    """Run a single turn via Antigravity Agent and return `(payload, saw_thinking)`."""
    async with Agent(config) as agent:
        response = await agent.chat(prompt)
        if expect_structured:
            structured = await response.structured_output()
            if structured is not None:
                if isinstance(structured, dict):
                    payload: str | dict[str, Any] = structured
                elif isinstance(structured, BaseModel):
                    payload = structured.model_dump()
                elif isinstance(structured, str):
                    payload = structured
                else:
                    payload = json.dumps(structured, ensure_ascii=False)
            else:
                payload = (await response.text()).strip()
        else:
            payload = (await response.text()).strip()

        stop_reason = response.stop_reason
        if stop_reason == types.StopReason.QUOTA_EXHAUSTED:
            raise _NonTransientStopError(
                f"Model stopped with {stop_reason.value}",
                stop_reason=stop_reason,
            )
        if stop_reason is not None and stop_reason != types.StopReason.UNSPECIFIED:
            model_name = config.models[0].name if config.models else DEFAULT_MODEL
            logger.warning(
                "Antigravity model %s stopped with non-default stop_reason=%s",
                model_name,
                getattr(stop_reason, "value", stop_reason),
            )

        saw_thinking = False
        async for _thought in response.thoughts:
            saw_thinking = True
            break

        _log_usage_metadata(response.usage_metadata, has_system_prompt=bool(config.system_instructions))
        return payload, saw_thinking


async def _run_with_retries(
    *,
    prompt: str | list[str | Image],
    config: LocalAgentConfig,
    resolved_model: str,
    expect_structured: bool,
) -> str | dict[str, Any]:
    """Execute an agent call under the per-loop semaphore with timeout and retries."""
    last_exc: BaseException | None = None
    for attempt in range(_MAX_RETRIES + 1):
        try:
            async with _get_semaphore():
                started = time.perf_counter()
                payload, saw_thinking = await asyncio.wait_for(
                    _execute_agent(prompt, config, expect_structured=expect_structured),
                    timeout=_LLM_TIMEOUT,
                )
                elapsed = time.perf_counter() - started
                out_chars = (
                    len(payload)
                    if isinstance(payload, str)
                    else len(json.dumps(payload, ensure_ascii=False))
                )
                _log_call_observability(
                    resolved_model=resolved_model,
                    elapsed=elapsed,
                    saw_thinking=saw_thinking,
                    out_chars=out_chars,
                )
                return payload
        except Exception as e:  # noqa: BLE001 — SDK raises mixed exception types
            last_exc = e
            if attempt < _MAX_RETRIES and _is_transient_sdk_error(e):
                delay = _RETRY_INITIAL_DELAY * (2**attempt) + random.uniform(0, 0.5)
                logger.warning(
                    "Transient Antigravity SDK error (attempt %s/%s): %s — retrying in %.1fs",
                    attempt + 1,
                    _MAX_RETRIES + 1,
                    e,
                    delay,
                )
                await asyncio.sleep(delay)
                continue
            break

    raise LLMUnavailableError(
        f"Antigravity SDK failed after {_MAX_RETRIES + 1} attempt(s): {last_exc}"
    ) from last_exc


async def _collect_text(
    prompt: str,
    system_prompt: str,
    model: str | None = None,
    images: list[ImageInput] | None = None,
    response_schema: type[BaseModel] | None = None,
) -> str:
    """Run a single-turn Antigravity call and return text (JSON-serializing dicts)."""
    resolved_model = model or DEFAULT_MODEL
    config = _build_agent_config(
        system_prompt=system_prompt,
        model=resolved_model,
        response_schema=response_schema,
    )
    payload = await _run_with_retries(
        prompt=_build_prompt(prompt, images),
        config=config,
        resolved_model=resolved_model,
        expect_structured=response_schema is not None,
    )
    if isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False)
    return payload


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


def _log_usage_metadata(
    usage: UsageMetadata | None,
    *,
    has_system_prompt: bool,
) -> None:
    """Log token usage metadata when available. Defensive — never raises."""
    global _PROMPT_CACHE_WARNED
    if usage is None:
        return
    try:
        in_tokens = usage.prompt_token_count
        out_tokens = usage.candidates_token_count
        thoughts_tokens = usage.thoughts_token_count
        cache_read = usage.cached_content_token_count
    except AttributeError:
        return

    cache_hit = isinstance(cache_read, int) and cache_read > 0
    if _TIMING or cache_hit:
        logger.info(
            "llm usage: in=%s out=%s thoughts=%s cache_read=%s",
            in_tokens,
            out_tokens,
            thoughts_tokens,
            cache_read,
        )
    if (
        not _PROMPT_CACHE_WARNED
        and has_system_prompt
        and isinstance(cache_read, int)
        and cache_read == 0
    ):
        logger.info(
            "no prompt caching observed; consider trimming static system prompt "
            "or checking PHARMA_AD_THINKING / model settings"
        )
        _PROMPT_CACHE_WARNED = True


def _find_json_span(text: str) -> str | None:
    """Return the earliest valid JSON object or array substring in `text`."""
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
    """Pull the first valid JSON object/array out of free-form model output.

    Tries fenced code blocks first, then scans from each `{` or `[` with
    `json.JSONDecoder().raw_decode` so brackets, braces, and escaped quotes
    inside JSON strings are handled accurately.
    """
    for fenced in _JSON_BLOCK_RE.finditer(raw):
        span = _find_json_span(fenced.group(1))
        if span is not None:
            return span
    span = _find_json_span(raw)
    if span is not None:
        return span
    raise LLMOutputError(
        f"no JSON object or array found in model output: {raw[:200]!r}"
    )


async def run_json(
    *,
    prompt: str,
    system_prompt: str,
    schema: type[T],
    model: str | None = None,
    images: list[ImageInput] | None = None,
) -> T:
    """Call Antigravity SDK with native `response_schema`, falling back to text JSON parsing."""
    resolved_model = model or DEFAULT_MODEL
    config = _build_agent_config(
        system_prompt=system_prompt,
        model=resolved_model,
        response_schema=schema,
    )
    result = await _run_with_retries(
        prompt=_build_prompt(prompt, images),
        config=config,
        resolved_model=resolved_model,
        expect_structured=True,
    )
    if isinstance(result, dict):
        data: Any = result
        raw_for_error = json.dumps(result, ensure_ascii=False)
    else:
        payload = _extract_json(result)
        raw_for_error = result
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as e:
            raise LLMOutputError(f"Model returned invalid JSON:\n{result[:500]}") from e
    try:
        return schema.model_validate(data)
    except ValidationError as e:
        raise LLMOutputError(
            f"Model JSON did not match {schema.__name__}: {e}\nRaw: {raw_for_error[:500]}"
        ) from e


async def run_text(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None = None,
    images: list[ImageInput] | None = None,
) -> str:
    """Same as run_json but returns raw text — used by the editor agent."""
    return await _collect_text(
        prompt=prompt,
        system_prompt=system_prompt,
        model=model,
        images=images,
    )
