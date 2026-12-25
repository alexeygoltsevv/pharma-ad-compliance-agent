"""Unit tests for the FastAPI local server (REST API, SSE streaming, exports, auth)."""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pharma_ad_compliance.agents import parser_agent
from pharma_ad_compliance.agents._llm import LLMOutputError, LLMUnavailableError
from pharma_ad_compliance.agents.parser_agent import ParserInputError
from pharma_ad_compliance.renderers.export import build_annotated_segments, build_word_diff
from pharma_ad_compliance.schemas import (
    ComplianceReport,
    DrugClass,
    PipelineEvent,
    ProgressCallback,
    RewriteScore,
    RewriteVariant,
    RuleId,
    Severity,
    Violation,
)
from pharma_ad_compliance.service import CheckResult, DemoPreset, HealthStatus


def _score(total: int = 85) -> RewriteScore:
    return RewriteScore(
        total=total,
        breakdown={
            "concreteness": 17,
            "mechanism": 17,
            "jtbd": 17,
            "voice_and_structure": 17,
            "register": 17,
        },
        notes="Чёткая и корректная формулировка.",
    )


def _sample_report(
    *,
    extracted_text: str = "Препарат полностью безопасен для <script>alert(1)</script>.",
) -> ComplianceReport:
    violations = [
        Violation(
            rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
            severity=Severity.CRITICAL,
            quote="полностью безопасен",
            explanation="Гарантия безопасности запрещена ч. 1 п. 8 ст. 24.",
            suggested_fix="хорошо переносится по данным клинических исследований",
        )
    ]
    variants = (
        RewriteVariant(
            text=(
                "Препарат способствует снижению симптомов. "
                "Имеются противопоказания, проконсультируйтесь со специалистом."
            ),
            frame="mechanism",
            compliance_passed=True,
            recheck_violations=(),
            quality_score=_score(85),
        ),
    )
    return ComplianceReport(
        creative_id="srv-1",
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text=extracted_text,
        violations=violations,
        rewrite_variants=variants,
    )


def _sample_check_result(report: ComplianceReport | None = None) -> CheckResult:
    rep = report or _sample_report()
    return CheckResult(
        report=rep,
        elapsed_s=0.42,
        annotated_segments=build_annotated_segments(rep.extracted_text, rep.violations),
        variant_diffs={
            str(v.frame): build_word_diff(rep.extracted_text, v.text)
            for v in rep.rewrite_variants
        },
    )


class _StubService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.result: CheckResult = _sample_check_result()
        self.error: Exception | None = None
        self.events: list[PipelineEvent] = [
            PipelineEvent(
                stage="parser",
                status="started",
                message="Извлекаю текст…",
                progress_pct=5,
                elapsed_s=0.01,
            ),
            PipelineEvent(
                stage="checkers",
                status="progress",
                message="Проверяю правила…",
                progress_pct=50,
                elapsed_s=0.2,
            ),
            PipelineEvent(
                stage="done",
                status="completed",
                message="Готово",
                progress_pct=100,
                elapsed_s=0.42,
            ),
        ]
        self.approved_path = Path("/tmp/approved_reports/report_001.json")
        self.approved_count = 3
        self.wait_forever = False
        self.cancelled = False

    def health(self) -> HealthStatus:
        return HealthStatus(
            status="ok",
            version="0.1.0",
            model="gemini-2.5-pro",
            fast_model="gemini-2.5-flash",
            auth_mode="api_key",
            approved_reports_count=self.approved_count,
        )

    def list_presets(self) -> list[DemoPreset]:
        return [
            DemoPreset(
                id="otc-noncompliant",
                label="Неконформное объявление",
                description="Демо с 3 нарушениями",
                kind="text",
                text="Врачи рекомендуют! Полностью безопасен.",
            )
        ]

    async def _execute(
        self,
        method: str,
        kwargs: dict[str, Any],
        on_progress: ProgressCallback | None,
    ) -> CheckResult:
        self.calls.append((method, kwargs))
        if self.wait_forever:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        if on_progress is not None:
            for event in self.events:
                maybe = on_progress(event)
                if asyncio.iscoroutine(maybe):
                    await maybe
        if self.error is not None:
            raise self.error
        return self.result

    async def check_text(
        self,
        text: str,
        *,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CheckResult:
        return await self._execute(
            "check_text",
            {
                "text": text,
                "include_rewrite": include_rewrite,
                "variants": variants,
                "user_feedback": user_feedback,
            },
            on_progress,
        )

    async def check_url(
        self,
        url: str,
        *,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CheckResult:
        return await self._execute(
            "check_url",
            {
                "url": url,
                "include_rewrite": include_rewrite,
                "variants": variants,
                "user_feedback": user_feedback,
            },
            on_progress,
        )

    async def check_bytes(
        self,
        data: bytes,
        *,
        filename: str,
        kind: str,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CheckResult:
        return await self._execute(
            "check_bytes",
            {
                "data": data,
                "filename": filename,
                "kind": kind,
                "include_rewrite": include_rewrite,
                "variants": variants,
                "user_feedback": user_feedback,
            },
            on_progress,
        )

    async def check_preset(
        self,
        preset_id: str,
        *,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> CheckResult:
        return await self._execute(
            "check_preset",
            {
                "preset_id": preset_id,
                "include_rewrite": include_rewrite,
                "variants": variants,
                "user_feedback": user_feedback,
            },
            on_progress,
        )

    def approve(
        self,
        report: ComplianceReport,
        feedback: list[str] | None = None,
    ) -> tuple[Path, int]:
        self.calls.append(("approve", {"report": report, "feedback": feedback}))
        return self.approved_path, self.approved_count


def _parse_sse(raw: str) -> list[tuple[str, str]]:
    frames: list[tuple[str, str]] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_lines.append(line.removeprefix("data:").strip())
        if event_name or data_lines:
            frames.append((event_name, "\n".join(data_lines)))
    return frames


def _make_client(stub: _StubService | None = None) -> tuple[TestClient, _StubService]:
    from pharma_ad_compliance.server import create_app

    service = stub or _StubService()
    app = create_app(service=service)  # type: ignore[arg-type]
    return TestClient(app), service


def test_health_and_presets_endpoints() -> None:
    client, _stub = _make_client()

    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    assert health_resp.json() == {
        "status": "ok",
        "version": "0.1.0",
        "model": "gemini-2.5-pro",
        "fast_model": "gemini-2.5-flash",
        "auth_mode": "api_key",
        "approved_reports_count": 3,
        "api_auth_mode": "local",
    }

    presets_resp = client.get("/api/v1/presets")
    assert presets_resp.status_code == 200
    presets = presets_resp.json()
    assert isinstance(presets, list)
    assert len(presets) == 1
    assert presets[0]["id"] == "otc-noncompliant"
    assert presets[0]["kind"] == "text"


def test_check_sync_endpoint_returns_check_result() -> None:
    client, stub = _make_client()

    resp = client.post(
        "/api/v1/check",
        data={
            "mode": "text",
            "text": "Препарат полностью безопасен.",
            "include_rewrite": "true",
            "variants": "2",
            "user_feedback": json.dumps(["Сохраните дозировку"], ensure_ascii=False),
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"report", "elapsed_s", "annotated_segments", "variant_diffs"}
    assert body["report"]["drug_class"] == "OTC"
    assert any(seg["severity"] == "CRITICAL" for seg in body["annotated_segments"])
    assert "mechanism" in body["variant_diffs"]

    assert len(stub.calls) == 1
    method, kwargs = stub.calls[0]
    assert method == "check_text"
    assert kwargs == {
        "text": "Препарат полностью безопасен.",
        "include_rewrite": True,
        "variants": 2,
        "user_feedback": ["Сохраните дозировку"],
    }


def test_check_sync_dispatches_url_image_pdf_and_preset() -> None:
    client, stub = _make_client()

    r_url = client.post("/api/v1/check", data={"mode": "url", "url": "https://example.com/ad"})
    assert r_url.status_code == 200
    assert stub.calls[-1][0] == "check_url"

    r_img = client.post(
        "/api/v1/check",
        data={"mode": "image"},
        files={"file": ("banner.png", b"\x89PNGfake", "image/png")},
    )
    assert r_img.status_code == 200
    assert stub.calls[-1][0] == "check_bytes"
    assert stub.calls[-1][1]["kind"] == "image"
    assert stub.calls[-1][1]["filename"] == "banner.png"

    r_pdf = client.post(
        "/api/v1/check",
        data={"mode": "pdf"},
        files={"file": ("deck.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert r_pdf.status_code == 200
    assert stub.calls[-1][0] == "check_bytes"
    assert stub.calls[-1][1]["kind"] == "pdf"

    r_preset = client.post("/api/v1/check", data={"mode": "preset", "preset_id": "otc-noncompliant"})
    assert r_preset.status_code == 200
    assert stub.calls[-1][0] == "check_preset"
    assert stub.calls[-1][1]["preset_id"] == "otc-noncompliant"


def test_check_stream_emits_progress_then_result_sse() -> None:
    client, _stub = _make_client()

    resp = client.post(
        "/api/v1/check/stream",
        data={"mode": "text", "text": "Тестовый текст креатива."},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["cache-control"] == "no-cache"

    frames = _parse_sse(resp.text)
    event_names = [name for name, _ in frames]
    assert event_names == ["progress", "progress", "progress", "result"]

    progress_payloads = [json.loads(data) for name, data in frames if name == "progress"]
    assert [p["stage"] for p in progress_payloads] == ["parser", "checkers", "done"]
    assert progress_payloads[-1]["progress_pct"] == 100

    result_payload = json.loads(frames[-1][1])
    parsed = CheckResult.model_validate(result_payload)
    assert parsed.report.creative_id == "srv-1"
    assert parsed.elapsed_s == 0.42


def test_check_stream_emits_error_event_on_service_failure() -> None:
    client, stub = _make_client()
    stub.error = LLMUnavailableError("upstream timeout")

    resp = client.post(
        "/api/v1/check/stream",
        data={"mode": "text", "text": "Тестовый текст."},
    )
    assert resp.status_code == 200
    frames = _parse_sse(resp.text)
    assert frames[-1][0] == "error"
    err = json.loads(frames[-1][1])
    assert err["status_code"] == 502
    assert (
        "языковой моделью" in err["detail"].lower()
        or "pharma_ad_llm_base_url" in err["detail"].lower()
    )

    stub.error = ParserInputError("Ссылка ведёт на внутренний адрес (SSRF).")
    resp2 = client.post(
        "/api/v1/check/stream",
        data={"mode": "url", "url": "http://127.0.0.1/secret"},
    )
    frames2 = _parse_sse(resp2.text)
    assert frames2[-1][0] == "error"
    err2 = json.loads(frames2[-1][1])
    assert err2["status_code"] == 400
    assert "SSRF" in err2["detail"]


def test_check_rejects_oversized_file_with_413_and_unsafe_url_with_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parser_agent, "MAX_FILE_BYTES", 32)
    client, stub = _make_client()

    # Upload exceeding cap is rejected with 413 before invoking the service.
    resp_big = client.post(
        "/api/v1/check",
        data={"mode": "image"},
        files={"file": ("huge.png", b"x" * 128, "image/png")},
    )
    assert resp_big.status_code == 413
    assert "лимит" in resp_big.json()["detail"].lower()
    assert stub.calls == []

    # Oversized upload rejected on streaming endpoint too with HTTP 413.
    resp_big_stream = client.post(
        "/api/v1/check/stream",
        data={"mode": "pdf"},
        files={"file": ("huge.pdf", b"x" * 128, "application/pdf")},
    )
    assert resp_big_stream.status_code == 413
    assert stub.calls == []

    # Service-level oversized ParserInputError also maps to 413.
    stub.error = ParserInputError("PDF слишком большой: 25 МБ (лимит 20 МБ).")
    resp_srv_big = client.post(
        "/api/v1/check",
        data={"mode": "text", "text": "Проверка."},
    )
    assert resp_srv_big.status_code == 413
    assert "слишком большой" in resp_srv_big.json()["detail"].lower()

    # SSRF / unsafe URL ParserInputError maps to 400 with Russian detail.
    stub.error = ParserInputError(
        "Ссылка ведёт на внутренний/непубличный адрес (127.0.0.1) — запрещено (SSRF)."
    )
    resp_ssrf = client.post(
        "/api/v1/check",
        data={"mode": "url", "url": "http://127.0.0.1/admin"},
    )
    assert resp_ssrf.status_code == 400
    assert "внутренний" in resp_ssrf.json()["detail"].lower()

    # Unknown preset KeyError maps to 400.
    stub.error = KeyError("Unknown preset: 'nope'")
    resp_key = client.post("/api/v1/check", data={"mode": "preset", "preset_id": "nope"})
    assert resp_key.status_code == 400

    # ValueError (e.g. invalid variants) maps to 400.
    stub.error = ValueError("variants must be an integer between 1 and 3")
    resp_val = client.post("/api/v1/check", data={"mode": "text", "text": "ok", "variants": "9"})
    assert resp_val.status_code == 400

    # Invalid mode / malformed user_feedback / missing fields map to 400.
    stub.error = None
    assert client.post("/api/v1/check", data={"mode": "video"}).status_code == 400
    assert client.post("/api/v1/check", data={"mode": "text"}).status_code == 400
    assert client.post("/api/v1/check", data={"mode": "url"}).status_code == 400
    assert client.post("/api/v1/check", data={"mode": "preset"}).status_code == 400
    assert client.post("/api/v1/check", data={"mode": "image"}).status_code == 400
    assert (
        client.post(
            "/api/v1/check",
            data={"mode": "text", "text": "ok", "user_feedback": "{not-json"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/check",
            data={"mode": "text", "text": "ok", "user_feedback": json.dumps({"a": 1})},
        ).status_code
        == 400
    )

    # LLM errors map to 502 with friendly Russian detail.
    stub.error = LLMUnavailableError("connection refused")
    r_unavail = client.post("/api/v1/check", data={"mode": "text", "text": "ok"})
    assert r_unavail.status_code == 502
    assert "PHARMA_AD_LLM_BASE_URL" in r_unavail.json()["detail"]

    stub.error = LLMOutputError("bad json")
    r_out = client.post("/api/v1/check", data={"mode": "text", "text": "ok"})
    assert r_out.status_code == 502
    assert "некорректный ответ" in r_out.json()["detail"].lower()


async def test_read_upload_bounded_stops_at_cap_plus_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    from pharma_ad_compliance.server import _read_upload_bounded

    monkeypatch.setattr(parser_agent, "MAX_FILE_BYTES", 100)
    bytes_read = 0

    class _HugeUpload:
        async def read(self, size: int = -1) -> bytes:
            nonlocal bytes_read
            assert size > 0
            chunk = b"a" * min(size, 500_000_000 - bytes_read)
            bytes_read += len(chunk)
            return chunk

    with pytest.raises(HTTPException) as exc_info:
        await _read_upload_bounded(_HugeUpload())  # type: ignore[arg-type]

    assert exc_info.value.status_code == 413
    assert bytes_read == 101


def test_approve_and_export_endpoints() -> None:
    client, stub = _make_client()
    report = _sample_report()
    report_payload = report.model_dump(mode="json")

    approve_resp = client.post(
        "/api/v1/reports/approve",
        json={"report": report_payload, "feedback": ["Учтено"]},
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json() == {
        "saved_path": str(stub.approved_path),
        "approved_reports_count": 3,
    }

    expected_formats = {
        "txt": ("text/plain", "compliance-report.txt", "ОТЧЁТ О КОМПЛАЕНС-ПРОВЕРКЕ"),
        "md": ("text/markdown", "compliance-report.md", "# Отчёт о комплаенс-проверке"),
        "html": ("text/html", "compliance-report.html", "&lt;script&gt;alert(1)&lt;/script&gt;"),
        "json": ("application/json", "compliance-report.json", '"drug_class": "OTC"'),
    }
    for fmt, (media_prefix, filename, marker) in expected_formats.items():
        resp = client.post(
            "/api/v1/reports/export",
            json={"report": report_payload, "feedback": ["Учтено"], "format": fmt},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith(media_prefix)
        assert f'filename="{filename}"' in resp.headers["content-disposition"]
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert marker in resp.text
        if fmt == "html":
            assert "<script>alert(1)</script>" not in resp.text
        if fmt == "json":
            parsed = ComplianceReport.model_validate_json(resp.text)
            assert parsed.creative_id == "srv-1"


def test_optional_bearer_auth_enforced_when_env_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHARMA_AD_API_TOKEN", "secret")
    client, _stub = _make_client()
    report_payload = _sample_report().model_dump(mode="json")

    # Health remains public.
    assert client.get("/api/v1/health").status_code == 200

    # Missing/wrong/malformed/non-ASCII tokens are rejected with 401.
    protected_requests = [
        ("GET", "/api/v1/presets", {}),
        ("POST", "/api/v1/check", {"data": {"mode": "text", "text": "test"}}),
        ("POST", "/api/v1/check/stream", {"data": {"mode": "text", "text": "test"}}),
        ("POST", "/api/v1/reports/approve", {"json": {"report": report_payload, "feedback": []}}),
        (
            "POST",
            "/api/v1/reports/export",
            {"json": {"report": report_payload, "feedback": [], "format": "txt"}},
        ),
    ]
    for method, path, req_kwargs in protected_requests:
        r_missing = client.request(method, path, **req_kwargs)
        assert r_missing.status_code == 401, path
        assert r_missing.headers["www-authenticate"] == "Bearer"

        r_wrong = client.request(
            method, path, headers={"Authorization": "Bearer wrong"}, **req_kwargs
        )
        assert r_wrong.status_code == 401, path

    r_bad_scheme = client.get("/api/v1/presets", headers={"Authorization": "Basic secret"})
    assert r_bad_scheme.status_code == 401

    # Verify non-ASCII token handling directly (HTTP clients reject non-ASCII headers client-side).
    from fastapi import HTTPException

    from pharma_ad_compliance.server import _require_bearer_token

    with pytest.raises(HTTPException) as exc_info:
        _require_bearer_token(authorization="Bearer секрет")
    assert exc_info.value.status_code == 401

    # Valid Bearer token is accepted on every protected endpoint.
    headers = {"Authorization": "Bearer secret"}
    for method, path, req_kwargs in protected_requests:
        r_ok = client.request(method, path, headers=headers, **req_kwargs)
        assert r_ok.status_code == 200, path


def test_static_web_mount_when_present(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import pharma_ad_compliance.server as server_mod

    web_dir = tmp_path / "web"
    assets_dir = web_dir / "assets"
    assets_dir.mkdir(parents=True)
    (web_dir / "index.html").write_text("<!doctype html><title>Compliance UI</title>", "utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", "utf-8")

    monkeypatch.setattr(server_mod, "WEB_DIR", web_dir)
    monkeypatch.setenv("PHARMA_AD_API_TOKEN", "secret")
    client, _stub = _make_client()

    # Static UI files remain accessible without auth.
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "Compliance UI" in r_index.text

    r_asset = client.get("/assets/app.js")
    assert r_asset.status_code == 200
    assert "console.log('ok');" in r_asset.text


async def test_sse_stream_cancels_producer_task_on_disconnect() -> None:
    from pharma_ad_compliance.server import _iter_sse_events

    stub = _StubService()
    stub.wait_forever = True

    gen: AsyncIterator[str] = _iter_sse_events(
        lambda cb: stub.check_text("long running", on_progress=cb),
        heartbeat_s=0.05,
    )
    # Wait for first heartbeat comment, then close the generator as a client disconnect would.
    first_chunk = await asyncio.wait_for(gen.__anext__(), timeout=1.0)
    assert first_chunk.startswith(":")
    await gen.aclose()
    await asyncio.sleep(0)
    assert stub.cancelled is True


async def _call_asgi(
    app: Any,
    *,
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
) -> tuple[int, dict[bytes, bytes], bytes, int]:
    """Invoke an ASGI app directly and track how many times `receive` is called."""
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
    }
    receive_calls = 0
    chunk_iter = iter(chunks)

    async def receive() -> dict[str, Any]:
        nonlocal receive_calls
        receive_calls += 1
        try:
            body = next(chunk_iter)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}
        more = receive_calls < len(chunks)
        return {"type": "http.request", "body": body, "more_body": more}

    status_code = 0
    resp_headers: dict[bytes, bytes] = {}
    body_parts: list[bytes] = []

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for key, value in message.get("headers", []):
                resp_headers[key.lower()] = value
        elif message["type"] == "http.response.body":
            body_parts.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, resp_headers, b"".join(body_parts), receive_calls


@pytest.mark.parametrize("path", ["/api/v1/check", "/api/v1/check/stream"])
async def test_oversized_content_length_rejected_before_reading_body(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    import pharma_ad_compliance.server as server_mod

    monkeypatch.setattr(parser_agent, "MAX_FILE_BYTES", 32)
    monkeypatch.setattr(server_mod, "_MULTIPART_OVERHEAD_BYTES", 64)

    stub = _StubService()
    app = server_mod.create_app(service=stub)  # type: ignore[arg-type]

    boundary = "----testboundary"
    status, _headers, body, receive_calls = await _call_asgi(
        app,
        method="POST",
        path=path,
        headers=[
            (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            (b"content-length", b"97"),  # 32 + 64 + 1
        ],
        chunks=[b"should-never-be-read"],
    )

    assert status == 413
    assert "лимит" in json.loads(body.decode("utf-8"))["detail"].lower()
    assert receive_calls == 0
    assert stub.calls == []


async def test_huge_content_length_digits_rejected_with_400_not_500() -> None:
    import pharma_ad_compliance.server as server_mod

    stub = _StubService()
    app = server_mod.create_app(service=stub)  # type: ignore[arg-type]

    boundary = "----testboundary"
    status, _headers, body, receive_calls = await _call_asgi(
        app,
        method="POST",
        path="/api/v1/check",
        headers=[
            (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            (b"content-length", b"1" * 5000),
        ],
        chunks=[b"should-never-be-read"],
    )

    assert status == 400
    assert "content-length" in json.loads(body.decode("utf-8"))["detail"].lower()
    assert receive_calls == 0
    assert stub.calls == []


@pytest.mark.parametrize("path", ["/api/v1/check", "/api/v1/check/stream"])
async def test_chunked_upload_aborts_with_413_without_reading_remaining_chunks(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    import pharma_ad_compliance.server as server_mod

    monkeypatch.setattr(parser_agent, "MAX_FILE_BYTES", 32)
    monkeypatch.setattr(server_mod, "_MULTIPART_OVERHEAD_BYTES", 256)

    stub = _StubService()
    app = server_mod.create_app(service=stub)  # type: ignore[arg-type]

    boundary = "----testboundary"
    prefix = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="mode"\r\n\r\n'
        "image\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="big.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode("ascii")
    assert len(prefix) < 256
    # First chunk is valid multipart headers below cap (288); second chunk crosses cap; trailing chunks must stay unread.
    chunks = [
        prefix,
        b"A" * 160,
        b"B" * 160,
        b"C" * 160,
    ]
    status, _headers, body, receive_calls = await _call_asgi(
        app,
        method="POST",
        path=path,
        headers=[
            (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
        ],
        chunks=chunks,
    )

    assert status == 413
    assert "лимит" in json.loads(body.decode("utf-8"))["detail"].lower()
    assert receive_calls == 2
    assert stub.calls == []


@pytest.mark.parametrize("path", ["/api/v1/check", "/api/v1/check/stream"])
async def test_unauthenticated_check_rejected_before_reading_body(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    import pharma_ad_compliance.server as server_mod

    monkeypatch.setenv("PHARMA_AD_API_TOKEN", "secret")
    stub = _StubService()
    app = server_mod.create_app(service=stub)  # type: ignore[arg-type]

    boundary = "----testboundary"
    status, headers, body, receive_calls = await _call_asgi(
        app,
        method="POST",
        path=path,
        headers=[
            (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            (b"content-length", b"1000000"),
        ],
        chunks=[b"should-never-be-read"],
    )

    assert status == 401
    assert headers[b"www-authenticate"] == b"Bearer"
    assert "bearer" in json.loads(body.decode("utf-8"))["detail"].lower()
    assert receive_calls == 0
    assert stub.calls == []


def test_web_ui_index_serves_html_with_expected_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHARMA_AD_API_TOKEN", "secret")
    client, _stub = _make_client()

    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    html = resp.text
    assert "/assets/styles.css" in html
    assert "/assets/app.js" in html
    assert "Юрист" in html
    assert "Бренд-менеджер" in html
    # Corporate RBAC login, brand/product/ОХЛП selector, catalog drawer
    assert 'id="login-dialog"' in html
    assert 'id="login-form"' in html
    assert 'id="login-email"' in html
    assert 'id="login-password"' in html
    assert 'id="role-badge"' in html
    assert 'id="logout-btn"' in html
    assert 'id="brand-select"' in html
    assert 'id="product-select"' in html
    assert 'id="ohlp-version-badge"' in html
    assert 'id="catalog-manage-btn"' in html
    assert 'id="catalog-dialog"' in html
    # Extended input tabs
    assert "Текст" in html
    assert "Баннер" in html
    assert "Пакет баннеров (до 20)" in html
    assert "PDF / DOCX / PPTX" in html
    assert "Ссылка" in html
    # Banner geometry, batch view, waiver, passport PDF, role-gated approve
    assert 'id="kpi-banner-geometry"' in html
    assert 'id="batch-results-view"' in html
    assert 'id="waiver-note-input"' in html
    assert 'id="passport-pdf-btn"' in html
    assert "Скачать Паспорт пре-чека (PDF)" in html
    assert "Утвердить в базу знаний" in html
    # Air-gapped / zero CDN / zero Telegram
    html_lower = html.lower()
    assert "fonts.googleapis" not in html_lower
    assert "cdn." not in html_lower
    assert "unpkg.com" not in html_lower
    assert "jsdelivr" not in html_lower
    assert "cdnjs" not in html_lower
    assert "telegram" not in html_lower


def test_web_ui_assets_serve_matching_mime_types() -> None:
    import re

    client, _stub = _make_client()

    css_resp = client.get("/assets/styles.css")
    assert css_resp.status_code == 200
    assert css_resp.headers["content-type"].startswith("text/css")
    assert "fonts.googleapis" not in css_resp.text.lower()
    assert "cdn." not in css_resp.text.lower()
    assert "telegram" not in css_resp.text.lower()

    js_resp = client.get("/assets/app.js")
    assert js_resp.status_code == 200
    assert "javascript" in js_resp.headers["content-type"].lower()
    js = js_resp.text
    for endpoint in (
        "/api/v1/check/stream",
        "/api/v1/auth/login",
        "/api/v1/auth/me",
        "/api/v1/brands",
        "/api/v1/products",
        "/api/v1/check/batch",
        "/api/v1/reports/passport",
        "/api/v1/history",
    ):
        assert endpoint in js, endpoint

    # Zero unsafe HTML injection sinks in code (strip JS comments first)
    js_no_comments = re.sub(r"//[^\n]*|/\*.*?\*/", "", js, flags=re.DOTALL)
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert not re.search(rf"\b{re.escape(sink)}\b", js_no_comments), f"Found sink: {sink}"
    assert "telegram" not in js.lower()

    # All 12 RuleId keys must be present in both RULE_LABELS and RULE_ARTICLE_REFS
    labels_match = re.search(r"const RULE_LABELS\s*=\s*\{(.*?)\};", js, flags=re.DOTALL)
    refs_match = re.search(r"const RULE_ARTICLE_REFS\s*=\s*\{(.*?)\};", js, flags=re.DOTALL)
    assert labels_match is not None
    assert refs_match is not None
    labels_block = labels_match.group(1)
    refs_block = refs_match.group(1)
    for rule_id in RuleId:
        assert re.search(rf"\b{re.escape(rule_id.value)}\s*:", labels_block), rule_id.value
        assert re.search(rf"\b{re.escape(rule_id.value)}\s*:", refs_block), rule_id.value

    # BRAND_STOPWORD must not have " ФЗ-38" appended unconditionally
    assert "BRAND_STOPWORD" in js_no_comments
    assert "formatRuleSource" in js_no_comments
    # Incomplete check awareness (failed_checkers & banner_contrast_unavailable)
    assert "banner_contrast_unavailable" in js_no_comments
    assert "failed_checkers" in js_no_comments
    # Auth token stored in sessionStorage, not localStorage
    assert re.search(r"sessionStorage\.(?:getItem|setItem|removeItem)\(\s*TOKEN_STORAGE_KEY", js)
    assert not re.search(r"localStorage\.(?:getItem|setItem|removeItem)\(\s*TOKEN_STORAGE_KEY", js)

    # Batch critical count computed from items when BatchComplianceReport.total_critical is absent
    assert "function computeBatchCriticalCount(" in js_no_comments
    assert "batchReport.total_critical || 0" not in js_no_comments
    assert js_no_comments.count("computeBatchCriticalCount(") >= 3  # def + executeBatchCheck + renderBatchView

    # Logout & 401 clean up in-flight checks, open dialogs, drafts, presets, and catalog forms
    assert "function abortInFlightCheck(" in js_no_comments
    assert "function closeSecondaryDialogs(" in js_no_comments
    assert "function clearSessionWorkspace(" in js_no_comments
    assert "check_run_id" in js_no_comments
    assert "batch_item_index" in js_no_comments
    assert "ст. 25 ч. 1.1" in js_no_comments
    clear_match = re.search(
        r"function clearSessionWorkspace\(\)\s*\{(.*?)\n\}", js_no_comments, re.DOTALL
    )
    unauth_match = re.search(
        r"function handleUnauthorized\([^)]*\)\s*\{(.*?)\n\}", js_no_comments, re.DOTALL
    )
    logout_match = re.search(r"function handleLogout\(\)\s*\{(.*?)\n\}", js_no_comments, re.DOTALL)
    assert clear_match is not None
    assert unauth_match is not None
    assert logout_match is not None
    clear_body = clear_match.group(1)
    unauth_body = unauth_match.group(1)
    logout_body = logout_match.group(1)
    assert "clearSessionWorkspace()" in unauth_body
    assert "abortInFlightCheck()" in unauth_body
    assert "clearSessionWorkspace()" in logout_body
    for snippet in (
        "abortInFlightCheck()",
        "closeSecondaryDialogs()",
        "state.presets = []",
        "dom.inputText.value = \"\"",
        "dom.inputUrl.value = \"\"",
        "clearImageFile(true)",
        "clearBatchFiles()",
        "clearOfficeFile()",
        "dom.createBrandForm.reset()",
        "dom.createProductForm.reset()",
        "dom.uploadOhlpForm.reset()",
        "dom.stopwordsForm.reset()",
        "setCatalogStatus(\"\")",
        "renderBrandSelectors()",
        "dom.resultsView.hidden = true",
        "dom.batchResultsView.hidden = true",
        "dom.emptyState.hidden = false",
    ):
        assert snippet in clear_body, snippet


