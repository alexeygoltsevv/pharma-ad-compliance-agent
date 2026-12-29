from __future__ import annotations

import asyncio
import base64
import json
import logging

import httpx
import pytest
from pydantic import BaseModel

from pharma_ad_compliance.agents._llm import (
    DEFAULT_MODEL,
    FAST_MODEL,
    VISION_MODEL,
    LLMConfig,
    LLMOutputError,
    LLMUnavailableError,
    _build_messages,
    _collect_text,
    _extract_json,
    _get_semaphore,
    _strip_think_tags,
    auth_summary,
    load_llm_config,
    run_json,
    run_text,
)


class _SampleOutput(BaseModel):
    x: int
    label: str = ""


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _mock_async_client(handler):
    """Build an httpx.AsyncClient factory backed by httpx.MockTransport."""
    transport = httpx.MockTransport(handler)

    def _factory(*args, **kwargs):
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    return _factory


def _chat_completion_response(content: str, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "PHARMA_AD_LLM_BASE_URL",
        "PHARMA_AD_LLM_API_KEY",
        "PHARMA_AD_MODEL",
        "PHARMA_AD_FAST_MODEL",
        "PHARMA_AD_VISION_BASE_URL",
        "PHARMA_AD_VISION_MODEL",
        "PHARMA_AD_JSON_SCHEMA_MODE",
        "PHARMA_AD_LLM_TIMEOUT",
        "PHARMA_AD_MAX_CONCURRENCY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_default_model_constants_and_vision_export():
    assert DEFAULT_MODEL
    assert FAST_MODEL
    assert VISION_MODEL is None or isinstance(VISION_MODEL, str)


def test_load_llm_config_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch):
    _clear_llm_env(monkeypatch)
    cfg = load_llm_config()
    assert isinstance(cfg, LLMConfig)
    assert cfg.base_url == "http://127.0.0.1:8000/v1"
    assert cfg.api_key is None
    assert cfg.model == "Qwen/Qwen2.5-72B-Instruct"
    assert cfg.fast_model == "Qwen/Qwen2.5-14B-Instruct"
    assert cfg.vision_base_url is None
    assert cfg.vision_model is None
    assert cfg.timeout_s == 120.0
    assert cfg.max_concurrency == 6

    monkeypatch.setenv("PHARMA_AD_LLM_BASE_URL", "https://llm.corp.ru/v1/")
    monkeypatch.setenv("PHARMA_AD_LLM_API_KEY", "sk-corp-secret")
    monkeypatch.setenv("PHARMA_AD_MODEL", "custom-pro")
    monkeypatch.setenv("PHARMA_AD_FAST_MODEL", "custom-fast")
    monkeypatch.setenv("PHARMA_AD_VISION_BASE_URL", "https://vlm.corp.ru/v1/")
    monkeypatch.setenv("PHARMA_AD_VISION_MODEL", "custom-vl")
    monkeypatch.setenv("PHARMA_AD_LLM_TIMEOUT", "45")
    monkeypatch.setenv("PHARMA_AD_MAX_CONCURRENCY", "3")

    cfg2 = load_llm_config()
    assert cfg2.base_url == "https://llm.corp.ru/v1"
    assert cfg2.api_key == "sk-corp-secret"
    assert cfg2.model == "custom-pro"
    assert cfg2.fast_model == "custom-fast"
    assert cfg2.vision_base_url == "https://vlm.corp.ru/v1"
    assert cfg2.vision_model == "custom-vl"
    assert cfg2.timeout_s == 45.0
    assert cfg2.max_concurrency == 3


def test_auth_summary_reports_host_only_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    default_summary = auth_summary()
    assert default_summary["mode"] == "openai_compatible"
    assert default_summary["configured"] is True
    assert default_summary["provider_host"] == "127.0.0.1:8000"

    monkeypatch.setenv(
        "PHARMA_AD_LLM_BASE_URL",
        "https://user:pass@llm.example.ru:8443/v1?api_key=leak-query",
    )
    monkeypatch.setenv("PHARMA_AD_LLM_API_KEY", "super-secret-rf-key")
    summary = auth_summary()
    assert summary["mode"] == "openai_compatible"
    assert summary["configured"] is True
    assert summary["provider_host"] == "llm.example.ru:8443"
    serialized = str(summary)
    assert "super-secret-rf-key" not in serialized
    assert "user" not in serialized
    assert "pass" not in serialized
    assert "leak-query" not in serialized


def test_strip_think_tags_closed_multiple_and_unclosed():
    assert _strip_think_tags('<think>reasoning {a: 1}</think>\n{"x": 42}').strip() == '{"x": 42}'
    assert (
        _strip_think_tags("<THINK>step 1</THINK>mid<think>step 2</think>final").strip()
        == "midfinal"
    )
    assert _strip_think_tags('{"x": 1}<think>unclosed reasoning {"x": 2}').strip() == '{"x": 1}'
    assert _strip_think_tags("<think>only unclosed reasoning").strip() == ""
    assert _strip_think_tags("plain text") == "plain text"


def test_extract_json_handles_fences_prose_arrays_and_think_tags():
    assert json.loads(_extract_json('{"a": 1}')) == {"a": 1}
    assert json.loads(_extract_json('```json\n{"a": 2}\n```')) == {"a": 2}
    assert json.loads(_extract_json('Конечно! {"a": 3} — ок')) == {"a": 3}
    assert json.loads(_extract_json('prefix {"q": "a {b} [c] \\"d\\""} tail')) == {
        "q": 'a {b} [c] "d"'
    }
    assert json.loads(_extract_json("prefix [1, 2, 3] suffix")) == [1, 2, 3]
    assert json.loads(_extract_json('<think>{"wrong": 1}</think>\n{"right": 2}')) == {
        "right": 2
    }
    with pytest.raises(LLMOutputError):
        _extract_json("sorry, no JSON here")
    with pytest.raises(LLMOutputError):
        _extract_json("<think>{\"only_in_think\": 1}</think>no json outside")


def test_build_messages_text_and_multimodal():
    msgs_text = _build_messages("привет", "система", images=None)
    assert msgs_text == [
        {"role": "system", "content": "система"},
        {"role": "user", "content": "привет"},
    ]
    msgs_img = _build_messages("текст", "система", images=[("image/png", b"raw")])
    expected_b64 = base64.b64encode(b"raw").decode("ascii")
    assert msgs_img[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "текст"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{expected_b64}"}},
        ],
    }


def test_semaphore_isolated_across_event_loops():
    async def _acquire_and_return() -> asyncio.Semaphore:
        sem = _get_semaphore()
        async with sem:
            assert _get_semaphore() is sem
        return sem

    sem1 = asyncio.run(_acquire_and_return())
    sem2 = asyncio.run(_acquire_and_return())
    assert isinstance(sem1, asyncio.Semaphore)
    assert isinstance(sem2, asyncio.Semaphore)
    assert sem1 is not sem2


async def test_run_json_calls_openai_compatible_chat_completions_without_tools(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PHARMA_AD_LLM_BASE_URL", "https://llm.local/v1")
    monkeypatch.setenv("PHARMA_AD_LLM_API_KEY", "secret-token")

    seen: list[tuple[str, str, dict[str, object], dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append((request.method, str(request.url), body, dict(request.headers)))
        return _chat_completion_response('{"x": 7, "label": "ok"}')

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))

    result = await run_json(
        prompt="check",
        system_prompt="sys",
        schema=_SampleOutput,
        model="Qwen/Qwen2.5-72B-Instruct",
    )

    assert result == _SampleOutput(x=7, label="ok")
    assert len(seen) == 1
    method, url, body, headers = seen[0]
    assert method == "POST"
    assert url == "https://llm.local/v1/chat/completions"
    assert headers.get("authorization") == "Bearer secret-token"
    assert "tools" not in body
    assert "tool_choice" not in body
    assert "functions" not in body
    assert body["model"] == "Qwen/Qwen2.5-72B-Instruct"
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "_SampleOutput",
            "schema": _SampleOutput.model_json_schema(),
        },
    }


async def test_run_json_strips_think_blocks_and_extracts_json(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return _chat_completion_response('<think>reasoning with {braces}</think>\n{"x": 42}')

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))

    result = await run_json(prompt="compute", system_prompt="sys", schema=_SampleOutput)
    assert result.x == 42


async def test_run_json_degrades_gracefully_when_server_rejects_json_schema(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    seen_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if len(seen_bodies) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "unsupported response_format json_schema"}},
            )
        return _chat_completion_response('{"x": 99, "label": "fallback"}')

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)

    result = await run_json(prompt="compute", system_prompt="sys", schema=_SampleOutput)
    assert result == _SampleOutput(x=99, label="fallback")
    assert len(seen_bodies) == 2
    assert "response_format" in seen_bodies[0]
    assert "response_format" not in seen_bodies[1]
    assert "tools" not in seen_bodies[1]


async def test_run_json_skips_json_schema_when_mode_is_off(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PHARMA_AD_JSON_SCHEMA_MODE", "off")
    seen_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return _chat_completion_response('{"x": 5}')

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))

    result = await run_json(prompt="p", system_prompt="s", schema=_SampleOutput)
    assert result.x == 5
    assert "response_format" not in seen_bodies[0]


async def test_retries_on_429_503_and_does_not_retry_401(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PHARMA_AD_LLM_API_KEY", "do-not-leak-me")
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)

    calls = {"n": 0}

    def transient_handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text="rate limited")
        if calls["n"] == 2:
            return httpx.Response(503, text="service unavailable")
        return _chat_completion_response("recovered")

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(transient_handler))
    out = await run_text(prompt="hi", system_prompt="sys")
    assert out == "recovered"
    assert calls["n"] == 3

    calls_401 = {"n": 0}

    def auth_error_handler(_request: httpx.Request) -> httpx.Response:
        calls_401["n"] += 1
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(auth_error_handler))
    with pytest.raises(LLMUnavailableError) as exc_info:
        await run_text(prompt="hi", system_prompt="sys")
    assert calls_401["n"] == 1
    assert "do-not-leak-me" not in str(exc_info.value)


async def test_multimodal_prompt_encodes_openai_image_url_parts(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PHARMA_AD_VISION_BASE_URL", "https://vlm.local/v1")
    monkeypatch.setenv("PHARMA_AD_VISION_MODEL", "Qwen/Qwen2.5-VL-7B-Instruct")

    seen: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append((str(request.url), body))
        return _chat_completion_response('{"x": 1, "label": "ocr"}')

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))

    out = await run_json(
        prompt="ocr",
        system_prompt="sys",
        schema=_SampleOutput,
        images=[("image/png", b"raw")],
    )
    assert out == _SampleOutput(x=1, label="ocr")
    url, body = seen[0]
    assert url == "https://vlm.local/v1/chat/completions"
    assert body["model"] == "Qwen/Qwen2.5-VL-7B-Instruct"
    assert "tools" not in body
    expected_b64 = base64.b64encode(b"raw").decode("ascii")
    messages = body["messages"]
    assert isinstance(messages, list)
    assert messages[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "ocr"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{expected_b64}"}},
        ],
    }


async def test_run_text_strips_think_tags_and_logs_non_stop_finish_reason(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    _clear_llm_env(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return _chat_completion_response(
            "<think>drafting</think>\nГотовый текст",
            finish_reason="length",
        )

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))

    with caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.agents._llm"):
        out = await _collect_text(prompt="hi", system_prompt="sys")

    assert out == "Готовый текст"
    assert any("length" in rec.message for rec in caplog.records)


async def test_malformed_200_response_raises_llm_output_error(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))

    with pytest.raises(LLMOutputError):
        await run_text(prompt="hi", system_prompt="sys")


async def test_retries_on_transport_error_and_fails_fast_on_non_schema_400(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)

    calls = {"n": 0}

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return _chat_completion_response("after-timeout")

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(timeout_handler))
    assert await run_text(prompt="hi", system_prompt="sys") == "after-timeout"
    assert calls["n"] == 2

    bad_calls = {"n": 0}

    def bad_request_handler(_request: httpx.Request) -> httpx.Response:
        bad_calls["n"] += 1
        return httpx.Response(400, json={"error": {"message": "context length exceeded"}})

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(bad_request_handler))
    with pytest.raises(LLMUnavailableError):
        await run_json(prompt="hi", system_prompt="sys", schema=_SampleOutput)
    assert bad_calls["n"] == 1


async def test_json_schema_fallback_does_not_burn_transient_retry_budget(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)

    calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(422, text="extra inputs are not permitted: response_format")
        if len(calls) in (2, 3):
            return httpx.Response(503, text="busy")
        return _chat_completion_response('{"x": 12}')

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(handler))
    out = await run_json(prompt="hi", system_prompt="sys", schema=_SampleOutput)
    assert out.x == 12
    assert len(calls) == 4
    assert "response_format" in calls[0]
    assert all("response_format" not in body for body in calls[1:])


async def test_redacts_secret_straddling_truncation_boundary_and_transport_parse_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    _clear_llm_env(monkeypatch)
    secret = "sk-secret-key-12345"
    monkeypatch.setenv("PHARMA_AD_LLM_API_KEY", secret)
    monkeypatch.setenv(
        "PHARMA_AD_LLM_BASE_URL",
        "https://svcuser:svcpass@llm.example.ru/v1?token=query-secret-999",
    )
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)

    def auth_echo_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=("x" * 295) + secret)

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(auth_echo_handler))
    with pytest.raises(LLMUnavailableError) as exc_info:
        await run_text(prompt="hi", system_prompt="sys")
    err_msg = str(exc_info.value)
    assert secret not in err_msg
    assert "sk-se" not in err_msg
    assert "svcpass" not in err_msg
    assert "query-secret-999" not in err_msg

    def transport_leak_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"failed {request.url} key={secret} svcpass query-secret-999",
            request=request,
        )

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(transport_leak_handler))
    with (
        caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.agents._llm"),
        pytest.raises(LLMUnavailableError) as transport_exc,
    ):
        await run_text(prompt="hi", system_prompt="sys")
    combined = str(transport_exc.value) + "\n" + "\n".join(r.message for r in caplog.records)
    assert secret not in combined
    assert "svcuser" not in combined
    assert "svcpass" not in combined
    assert "query-secret-999" not in combined

    def malformed_leak_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=("z" * 295) + secret)

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(malformed_leak_handler))
    with pytest.raises(LLMOutputError) as parse_exc:
        await run_text(prompt="hi", system_prompt="sys")
    parse_msg = str(parse_exc.value)
    assert secret not in parse_msg
    assert "sk-se" not in parse_msg


@pytest.mark.parametrize("bad_url", ["ftp://llm.example.ru/v1", "http://[::1"])
async def test_invalid_or_unsupported_url_fails_fast_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
):
    from pharma_ad_compliance.agents import _llm

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PHARMA_AD_LLM_BASE_URL", bad_url)
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)

    real_post = _llm._post_chat_completions
    calls = {"n": 0}

    async def counting_post(**kwargs):
        calls["n"] += 1
        return await real_post(**kwargs)

    monkeypatch.setattr(_llm, "_post_chat_completions", counting_post)

    with pytest.raises(LLMUnavailableError):
        await run_text(prompt="hi", system_prompt="sys")
    assert calls["n"] == 1


async def test_redirect_302_raises_llm_unavailable_without_retry(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setattr("pharma_ad_compliance.agents._llm.asyncio.sleep", _async_noop)
    calls = {"n": 0}

    def redirect_handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(302, headers={"Location": "https://other.example/redirect"})

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client(redirect_handler))
    with pytest.raises(LLMUnavailableError) as exc_info:
        await run_text(prompt="hi", system_prompt="sys")
    assert "302" in str(exc_info.value)
    assert calls["n"] == 1


async def _async_noop(*_args, **_kwargs):
    return None
