from __future__ import annotations

import asyncio
import json
import logging

import pytest
from google.antigravity import (
    GeminiAPIEndpoint,
    Image,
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
)
from pydantic import BaseModel

from pharma_ad_compliance.agents._llm import (
    DEFAULT_MODEL,
    FAST_MODEL,
    LLMOutputError,
    LLMUnavailableError,
    _build_agent_config,
    _build_prompt,
    _collect_text,
    _execute_agent,
    _extract_json,
    _get_semaphore,
    _is_transient_sdk_error,
    auth_summary,
    run_json,
)


class _SampleOutput(BaseModel):
    drug_class: str
    reasoning: str = ""


class _QuotaError(RuntimeError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg)
        self.stop_reason = types.StopReason.QUOTA_EXHAUSTED


def test_default_and_fast_model_constants():
    assert DEFAULT_MODEL
    assert FAST_MODEL


def test_build_config_disables_all_tools_and_subagents(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("PHARMA_AD_VERTEX", raising=False)
    monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
    monkeypatch.delenv("GOOGLE_GENAI_USE_ENTERPRISE", raising=False)
    monkeypatch.delenv("PHARMA_AD_THINKING", raising=False)

    cfg = _build_agent_config(
        system_prompt="sys prompt",
        model="gemini-2.5-flash",
        response_schema=_SampleOutput,
    )

    assert cfg.capabilities.enabled_tools == []
    assert cfg.capabilities.enable_subagents is False
    assert cfg.system_instructions == "sys prompt"
    assert cfg.response_schema is not None
    assert cfg.models is not None
    assert cfg.models[0].name == "gemini-2.5-flash"
    assert isinstance(cfg.models[0].endpoint, GeminiAPIEndpoint)
    assert cfg.models[0].endpoint.options is not None
    assert cfg.models[0].endpoint.options.thinking_level == ThinkingLevel.MINIMAL


def test_build_config_vertex_standard_mode_is_mutually_exclusive_with_api_key(monkeypatch):
    monkeypatch.setenv("PHARMA_AD_VERTEX", "1")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "proj-123")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-mix")
    monkeypatch.setenv("GOOGLE_API_KEY", "also-should-not-mix")
    monkeypatch.setenv("PHARMA_AD_THINKING", "1")

    cfg = _build_agent_config(
        system_prompt="sys",
        model=None,
        response_schema=None,
    )

    assert cfg.capabilities.enabled_tools == []
    assert cfg.capabilities.enable_subagents is False
    assert cfg.models is not None
    assert cfg.models[0].name == DEFAULT_MODEL
    assert all(isinstance(m.endpoint, VertexEndpoint) for m in cfg.models)
    for model_target in cfg.models:
        endpoint = model_target.endpoint
        assert isinstance(endpoint, VertexEndpoint)
        assert endpoint.project == "proj-123"
        assert endpoint.location == "us-central1"
        assert endpoint.api_key is None
        endpoint.validate_endpoint()
    assert cfg.models[0].endpoint is not None
    assert cfg.models[0].endpoint.options is None


@pytest.mark.parametrize("env_var", ["GOOGLE_API_KEY", "GEMINI_API_KEY"])
def test_build_config_vertex_express_mode_uses_api_key_without_project_location(
    monkeypatch, env_var: str
):
    monkeypatch.setenv("PHARMA_AD_VERTEX", "1")
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv(env_var, "express-secret-key")
    monkeypatch.delenv("PHARMA_AD_THINKING", raising=False)

    cfg = _build_agent_config(
        system_prompt="sys",
        model="gemini-2.5-flash",
        response_schema=_SampleOutput,
    )

    assert cfg.capabilities.enabled_tools == []
    assert cfg.capabilities.enable_subagents is False
    assert cfg.models is not None
    assert cfg.models[0].name == "gemini-2.5-flash"
    for model_target in cfg.models:
        endpoint = model_target.endpoint
        assert isinstance(endpoint, VertexEndpoint)
        assert endpoint.api_key == "express-secret-key"
        assert endpoint.project is None
        assert endpoint.location is None
        endpoint.validate_endpoint()
    assert cfg.models[0].endpoint is not None
    assert cfg.models[0].endpoint.options is not None
    assert cfg.models[0].endpoint.options.thinking_level == ThinkingLevel.MINIMAL


def test_auth_summary_reports_modes_without_leaking_secrets(monkeypatch):
    for var in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "PHARMA_AD_VERTEX",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GENAI_USE_ENTERPRISE",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
    ):
        monkeypatch.delenv(var, raising=False)

    assert auth_summary()["mode"] == "unconfigured"
    assert auth_summary()["configured"] is False

    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-api-key")
    api_summary = auth_summary()
    assert api_summary["mode"] == "api_key"
    assert api_summary["configured"] is True
    assert "super-secret-api-key" not in str(api_summary)

    # Vertex Express Mode via GEMINI_API_KEY (no project/location).
    monkeypatch.setenv("PHARMA_AD_VERTEX", "1")
    express_gemini = auth_summary()
    assert express_gemini["mode"] == "vertex"
    assert express_gemini["configured"] is True
    assert express_gemini["vertex"] is True
    assert express_gemini["vertex_mode"] == "express"
    assert "super-secret-api-key" not in str(express_gemini)

    # Vertex Express Mode via GOOGLE_API_KEY (no project/location).
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "google-express-secret")
    express_google = auth_summary()
    assert express_google["mode"] == "vertex"
    assert express_google["configured"] is True
    assert express_google["vertex"] is True
    assert express_google["vertex_mode"] == "express"
    assert "google-express-secret" not in str(express_google)

    # Partial Standard Mode takes precedence over API key (mutually exclusive).
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "my-secret-project")
    partial_vertex = auth_summary()
    assert partial_vertex["mode"] == "unconfigured"
    assert partial_vertex["configured"] is False
    assert partial_vertex["vertex"] is True
    assert "my-secret-project" not in str(partial_vertex)
    assert "google-express-secret" not in str(partial_vertex)

    # Full Standard Mode (project + location).
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    vertex_summary = auth_summary()
    assert vertex_summary["mode"] == "vertex"
    assert vertex_summary["configured"] is True
    assert vertex_summary["vertex"] is True
    assert "my-secret-project" not in str(vertex_summary)
    assert "google-express-secret" not in str(vertex_summary)

    # Vertex with no credentials at all.
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    empty_vertex = auth_summary()
    assert empty_vertex["mode"] == "unconfigured"
    assert empty_vertex["configured"] is False
    assert empty_vertex["vertex"] is True


def test_build_prompt_text_only():
    assert _build_prompt("привет", images=None) == "привет"
    assert _build_prompt("привет", images=[]) == "привет"


def test_build_prompt_with_images_creates_sdk_image_parts():
    raw = b"raw"
    prompt = _build_prompt("текст", [("image/png", raw)])

    assert isinstance(prompt, list)
    assert prompt[0] == "текст"
    assert isinstance(prompt[1], Image)
    assert prompt[1].data == raw
    assert prompt[1].mime_type == "image/png"


def test_extract_json_plain_object():
    assert json.loads(_extract_json('{"a": 1}')) == {"a": 1}


def test_extract_json_from_fenced_block():
    raw = 'Вот результат:\n```json\n{"drug_class": "OTC"}\n```\nготово'
    assert json.loads(_extract_json(raw)) == {"drug_class": "OTC"}


def test_extract_json_strips_leading_prose():
    raw = 'Конечно! {"violations": []} — нарушений нет'
    assert json.loads(_extract_json(raw)) == {"violations": []}


def test_extract_json_object_with_braces_inside_string():
    raw = 'prefix {"q": "a {brace} inside"} suffix'
    assert json.loads(_extract_json(raw)) == {"q": "a {brace} inside"}


def test_extract_json_top_level_array_of_scalars():
    raw = "prefix [1, 2, 3] suffix"
    assert json.loads(_extract_json(raw)) == [1, 2, 3]


def test_extract_json_handles_brackets_and_escaped_quotes_inside_strings():
    obj_raw = r'note: {"quote": "a } and [b] and \"c\""} tail'
    assert json.loads(_extract_json(obj_raw)) == {"quote": 'a } and [b] and "c"'}

    arr_raw = 'prefix ["a ] b", "c"] suffix'
    assert json.loads(_extract_json(arr_raw)) == ["a ] b", "c"]

    mixed_raw = 'prefix ["a ] b", "c"] {"x": 1}'
    assert json.loads(_extract_json(mixed_raw)) == ["a ] b", "c"]


def test_extract_json_skips_invalid_fence_and_finds_valid_json():
    raw = '```text\nnot json\n```\n```json\n{"ok": true}\n```'
    assert json.loads(_extract_json(raw)) == {"ok": True}


def test_extract_json_raises_when_no_json_found():
    with pytest.raises(LLMOutputError):
        _extract_json("sorry, no JSON here")


def test_extract_json_raises_when_braces_not_valid_json():
    with pytest.raises(LLMOutputError):
        _extract_json("prefix {not json} suffix")


def test_is_transient_sdk_error_non_transient_validation_and_quota():
    assert _is_transient_sdk_error(AntigravityValidationError("bad config")) is False
    assert _is_transient_sdk_error(AntigravityCancelledError("cancelled")) is False
    assert _is_transient_sdk_error(ToolExecutionError("boom", tool_name="run_command")) is False
    assert _is_transient_sdk_error(_QuotaError("limit hit")) is False
    assert _is_transient_sdk_error(AntigravityExecutionError("QUOTA_EXHAUSTED")) is False

    assert _is_transient_sdk_error(AntigravityConnectionError("lost connection")) is True
    assert _is_transient_sdk_error(TimeoutError("timed out")) is True
    assert _is_transient_sdk_error(AntigravityExecutionError("transient failure")) is True


def test_semaphore_isolated_across_event_loops():
    async def _acquire_and_return() -> asyncio.Semaphore:
        sem = _get_semaphore()
        async with sem:
            same = _get_semaphore()
            assert same is sem
        return sem

    sem1 = asyncio.run(_acquire_and_return())
    sem2 = asyncio.run(_acquire_and_return())
    assert isinstance(sem1, asyncio.Semaphore)
    assert isinstance(sem2, asyncio.Semaphore)
    assert sem1 is not sem2


async def test_run_json_uses_native_structured_output_then_falls_back_to_text(monkeypatch):
    seen: list[tuple[bool, bool]] = []
    responses: list[tuple[str | dict[str, object], bool]] = [
        ({"drug_class": "OTC", "reasoning": "structured"}, False),
        ('Note: {"drug_class": "BAD", "reasoning": "text"} trailing', False),
    ]

    async def fake_execute_agent(_prompt, config, *, expect_structured: bool):
        seen.append((expect_structured, config.response_schema is not None))
        return responses.pop(0)

    monkeypatch.setattr(
        "pharma_ad_compliance.agents._llm._execute_agent", fake_execute_agent
    )

    first = await run_json(prompt="hi", system_prompt="sys", schema=_SampleOutput)
    second = await run_json(prompt="hi", system_prompt="sys", schema=_SampleOutput)

    assert first == _SampleOutput(drug_class="OTC", reasoning="structured")
    assert second == _SampleOutput(drug_class="BAD", reasoning="text")
    assert seen == [(True, True), (True, True)]


async def test_collect_text_retries_on_transient_then_succeeds(monkeypatch):
    """First call raises a transient AntigravityConnectionError; second returns text."""
    calls = {"n": 0}

    async def fake_execute_agent(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AntigravityConnectionError("transient")
        return ("ok", False)

    monkeypatch.setattr(
        "pharma_ad_compliance.agents._llm._execute_agent", fake_execute_agent
    )
    monkeypatch.setattr(
        "pharma_ad_compliance.agents._llm.asyncio.sleep",
        _async_noop,
    )

    out = await _collect_text(prompt="hi", system_prompt="sys")
    assert out == "ok"
    assert calls["n"] == 2


async def test_collect_text_does_not_retry_validation_error(monkeypatch):
    """AntigravityValidationError is not transient -> must surface after a single attempt."""
    calls = {"n": 0}

    async def fake_execute_agent(*_args, **_kwargs):
        calls["n"] += 1
        raise AntigravityValidationError("missing api key")

    monkeypatch.setattr(
        "pharma_ad_compliance.agents._llm._execute_agent", fake_execute_agent
    )
    monkeypatch.setattr(
        "pharma_ad_compliance.agents._llm.asyncio.sleep",
        _async_noop,
    )

    with pytest.raises(LLMUnavailableError):
        await _collect_text(prompt="hi", system_prompt="sys")
    assert calls["n"] == 1


async def test_collect_text_serializes_dict_payload(monkeypatch):
    async def fake_execute_agent(*_args, **_kwargs):
        return ({"drug_class": "OTC", "reasoning": "ok"}, False)

    monkeypatch.setattr(
        "pharma_ad_compliance.agents._llm._execute_agent", fake_execute_agent
    )

    out = await _collect_text(
        prompt="hi", system_prompt="sys", response_schema=_SampleOutput
    )
    assert json.loads(out) == {"drug_class": "OTC", "reasoning": "ok"}


async def test_execute_agent_structured_fallback_and_quota(monkeypatch):
    class _FakeResponse:
        def __init__(
            self,
            *,
            structured: object,
            text: str,
            stop_reason: types.StopReason = types.StopReason.UNSPECIFIED,
        ) -> None:
            self._structured = structured
            self._text = text
            self.stop_reason = stop_reason
            self.usage_metadata = None

        async def structured_output(self) -> object:
            return self._structured

        async def text(self) -> str:
            return self._text

        @property
        def thoughts(self):
            async def _gen():
                if False:
                    yield ""

            return _gen()

    queued: list[_FakeResponse] = [
        _FakeResponse(structured={"drug_class": "OTC", "reasoning": "ok"}, text=""),
        _FakeResponse(structured=None, text='  {"drug_class": "BAD"}  '),
        _FakeResponse(
            structured=None,
            text="",
            stop_reason=types.StopReason.QUOTA_EXHAUSTED,
        ),
    ]

    class _FakeAgent:
        def __init__(self, _config) -> None:
            pass

        async def __aenter__(self) -> _FakeAgent:
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def chat(self, _prompt) -> _FakeResponse:
            return queued.pop(0)

    monkeypatch.setattr("pharma_ad_compliance.agents._llm.Agent", _FakeAgent)
    cfg = _build_agent_config(system_prompt="sys", model="gemini-2.5-flash")

    payload1, thinking1 = await _execute_agent("hi", cfg, expect_structured=True)
    assert payload1 == {"drug_class": "OTC", "reasoning": "ok"}
    assert thinking1 is False

    payload2, thinking2 = await _execute_agent("hi", cfg, expect_structured=True)
    assert payload2 == '{"drug_class": "BAD"}'
    assert thinking2 is False

    with pytest.raises(RuntimeError) as exc_info:
        await _execute_agent("hi", cfg, expect_structured=False)
    assert _is_transient_sdk_error(exc_info.value) is False


async def test_execute_agent_logs_warning_on_non_default_stop_reason(
    monkeypatch, caplog: pytest.LogCaptureFixture
):
    class _FakeResponse:
        stop_reason = types.StopReason.MAX_OUTPUT_TOKENS_EXCEEDED
        usage_metadata = None

        async def structured_output(self) -> object:
            return None

        async def text(self) -> str:
            return "partial output"

        @property
        def thoughts(self):
            async def _gen():
                if False:
                    yield ""

            return _gen()

    class _FakeAgent:
        def __init__(self, _config) -> None:
            pass

        async def __aenter__(self) -> _FakeAgent:
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def chat(self, _prompt) -> _FakeResponse:
            return _FakeResponse()

    monkeypatch.setattr("pharma_ad_compliance.agents._llm.Agent", _FakeAgent)
    cfg = _build_agent_config(system_prompt="sys", model="gemini-2.5-flash")

    with caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.agents._llm"):
        payload, saw_thinking = await _execute_agent("hi", cfg, expect_structured=False)

    assert payload == "partial output"
    assert saw_thinking is False
    assert any(
        rec.levelno == logging.WARNING
        and "MAX_OUTPUT_TOKENS_EXCEEDED" in rec.message
        and "gemini-2.5-flash" in rec.message
        for rec in caplog.records
    )


async def _async_noop(*_args, **_kwargs):
    return None
