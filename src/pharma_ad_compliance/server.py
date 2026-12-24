"""FastAPI local server exposing REST endpoints, SSE progress streaming, and exports."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__
from .agents import parser_agent
from .agents._llm import LLMOutputError, LLMUnavailableError
from .agents.parser_agent import ParserInputError
from .renderers.export import (
    format_html_report,
    format_markdown_report,
    format_plain_text_report,
)
from .schemas import ComplianceReport, PipelineEvent, ProgressCallback
from .service import CheckResult, ComplianceService, DemoPreset, HealthStatus

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent / "web"

_UPLOAD_CHUNK_SIZE = 64 * 1024
_MULTIPART_OVERHEAD_BYTES = 256 * 1024
_SSE_HEARTBEAT_SECONDS = 15.0
_VALID_MODES = frozenset({"text", "url", "image", "pdf", "preset"})
_PUBLIC_API_PATHS = frozenset({"/api/v1/health"})
_LIMITED_UPLOAD_PATHS = frozenset({"/api/v1/check", "/api/v1/check/stream"})
_UNAUTHORIZED_DETAIL = "Требуется корректный Bearer-токен доступа."

CheckMode = Literal["text", "url", "image", "pdf", "preset"]
ExportFormat = Literal["txt", "md", "html", "json"]


class ApproveReportRequest(BaseModel):
    """JSON body for approving and storing a compliance report."""

    report: ComplianceReport
    feedback: list[str] = Field(default_factory=list)


class ApproveReportResponse(BaseModel):
    """JSON response confirming the persisted approved report path and count."""

    saved_path: str
    approved_reports_count: int


class ExportReportRequest(BaseModel):
    """JSON body for exporting a compliance report in a downloadable format."""

    report: ComplianceReport
    feedback: list[str] | None = None
    format: ExportFormat


@dataclass(frozen=True)
class _ParsedCheckInput:
    mode: CheckMode
    text: str | None
    url: str | None
    preset_id: str | None
    file_bytes: bytes | None
    filename: str | None
    include_rewrite: bool
    variants: int
    user_feedback: list[str] | None


class _RequestBodyTooLargeError(Exception):
    """Raised by `_ApiGuardMiddleware` when an incoming stream exceeds the body cap."""


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=_UNAUTHORIZED_DETAIL,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _is_authorized(authorization: str | None) -> bool:
    """Validate Bearer token in constant time whenever PHARMA_AD_API_TOKEN is non-empty."""
    expected = os.environ.get("PHARMA_AD_API_TOKEN", "").strip()
    if not expected:
        return True
    if not authorization:
        return False
    scheme, sep, token = authorization.partition(" ")
    if sep != " " or scheme.lower() != "bearer" or not token:
        return False
    return secrets.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


def _require_bearer_token(
    authorization: str | None = Header(default=None),
) -> None:
    """Enforce Bearer auth dynamically whenever PHARMA_AD_API_TOKEN is non-empty."""
    if not _is_authorized(authorization):
        raise _unauthorized()


def _oversized_detail(max_bytes: int) -> str:
    return f"Файл слишком большой: превышает лимит {_format_limit(max_bytes)}."


def _extract_headers(scope: Scope) -> dict[bytes, list[bytes]]:
    grouped: dict[bytes, list[bytes]] = {}
    for key, value in scope.get("headers", ()):
        grouped.setdefault(key.lower(), []).append(value)
    return grouped


def _is_protected_api_path(normalized_path: str) -> bool:
    if normalized_path in _PUBLIC_API_PATHS:
        return False
    return normalized_path == "/api/v1" or normalized_path.startswith("/api/v1/")


async def _send_json_error(
    send: Send,
    *,
    status_code: int,
    detail: str,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": body,
            "more_body": False,
        }
    )


class _ApiGuardMiddleware:
    """Pure-ASGI guard enforcing auth and upload size caps before Starlette parses bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_path = str(scope.get("path", ""))
        normalized_path = raw_path.rstrip("/") or "/"
        method = str(scope.get("method", "")).upper()

        headers: dict[bytes, list[bytes]] | None = None
        if _is_protected_api_path(normalized_path):
            headers = _extract_headers(scope)
            auth_values = headers.get(b"authorization", [])
            auth_header = (
                auth_values[0].decode("latin-1") if len(auth_values) == 1 else None
            )
            if not _is_authorized(auth_header):
                await _send_json_error(
                    send,
                    status_code=401,
                    detail=_UNAUTHORIZED_DETAIL,
                    extra_headers=[(b"www-authenticate", b"Bearer")],
                )
                return

        if method != "POST" or normalized_path not in _LIMITED_UPLOAD_PATHS:
            await self.app(scope, receive, send)
            return

        max_file_bytes = parser_agent.MAX_FILE_BYTES
        body_cap = max_file_bytes + _MULTIPART_OVERHEAD_BYTES
        if headers is None:
            headers = _extract_headers(scope)
        content_lengths = headers.get(b"content-length", [])
        if content_lengths:
            if len(content_lengths) != 1:
                await _send_json_error(
                    send,
                    status_code=400,
                    detail="Некорректный заголовок Content-Length.",
                )
                return
            try:
                raw_len = content_lengths[0].decode("ascii").strip()
            except UnicodeDecodeError:
                raw_len = ""
            if not raw_len or not raw_len.isdigit():
                await _send_json_error(
                    send,
                    status_code=400,
                    detail="Некорректный заголовок Content-Length.",
                )
                return
            try:
                content_length = int(raw_len)
            except ValueError:
                await _send_json_error(
                    send,
                    status_code=400,
                    detail="Некорректный заголовок Content-Length.",
                )
                return
            if content_length > body_cap:
                await _send_json_error(
                    send,
                    status_code=413,
                    detail=_oversized_detail(max_file_bytes),
                )
                return

        total_bytes = 0
        too_large = False
        response_started = False

        async def bounded_receive() -> Message:
            nonlocal total_bytes, too_large
            if too_large:
                raise _RequestBodyTooLargeError()
            message = await receive()
            if message["type"] == "http.request":
                total_bytes += len(message.get("body", b""))
                if total_bytes > body_cap:
                    too_large = True
                    raise _RequestBodyTooLargeError()
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if too_large and not response_started:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, bounded_receive, tracked_send)
        except _RequestBodyTooLargeError:
            if not response_started:
                await _send_json_error(
                    send,
                    status_code=413,
                    detail=_oversized_detail(max_file_bytes),
                )
                return
            raise
        if too_large and not response_started:
            await _send_json_error(
                send,
                status_code=413,
                detail=_oversized_detail(max_file_bytes),
            )
            return


def _format_limit(max_bytes: int) -> str:
    if max_bytes >= 1024 * 1024 and max_bytes % (1024 * 1024) == 0:
        return f"{max_bytes // (1024 * 1024)} МБ"
    if max_bytes >= 1024 * 1024:
        return f"{max_bytes / (1024 * 1024):.1f} МБ"
    return f"{max_bytes} байт"


def _is_oversized_error(exc: ParserInputError) -> bool:
    msg = str(exc).lower()
    return (
        "слишком больш" in msg
        or "превышает лимит" in msg
        or "too large" in msg
        or ("лимит" in msg and "байт" in msg)
    )


def _map_exception(exc: Exception) -> tuple[int, str]:
    """Translate domain and SDK exceptions into `(http_status_code, russian_detail)`."""
    if isinstance(exc, HTTPException):
        return exc.status_code, str(exc.detail)
    if isinstance(exc, ParserInputError):
        status_code = 413 if _is_oversized_error(exc) else 400
        return status_code, str(exc)
    if isinstance(exc, ValidationError):
        msg = exc.errors()[0]["msg"] if exc.errors() else str(exc)
        return 400, f"Некорректные входные данные: {msg}"
    if isinstance(exc, KeyError):
        key_msg = str(exc.args[0]) if exc.args else str(exc)
        return 400, f"Неизвестный параметр: {key_msg}"
    if isinstance(exc, ValueError):
        return 400, str(exc) or "Некорректный запрос."
    if isinstance(exc, LLMUnavailableError):
        logger.warning("LLM unavailable during request: %s", exc)
        return (
            502,
            "Не удалось связаться с языковой моделью. Проверьте GEMINI_API_KEY "
            "или настройки Vertex AI (GOOGLE_CLOUD_PROJECT / GOOGLE_CLOUD_LOCATION) "
            "и повторите попытку.",
        )
    if isinstance(exc, LLMOutputError):
        logger.warning("Invalid LLM output during request: %s", exc)
        return (
            502,
            "Модель вернула некорректный ответ: не удалось разобрать результат проверки. "
            "Попробуйте повторить запрос.",
        )
    logger.exception("Unexpected error during compliance request")
    return 500, "Внутренняя ошибка сервера при выполнении проверки. Повторите попытку позже."


def _parse_user_feedback(raw: str | None) -> list[str] | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail="Поле user_feedback должно быть корректным JSON-массивом строк.",
        ) from exc
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise HTTPException(
            status_code=400,
            detail="Поле user_feedback должно быть JSON-массивом строк.",
        )
    return parsed


async def _read_upload_bounded(upload: UploadFile) -> bytes:
    """Stream-read an uploaded file with a hard `MAX_FILE_BYTES + 1` cap."""
    max_bytes = parser_agent.MAX_FILE_BYTES
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = (max_bytes + 1) - total
        chunk = await upload.read(min(_UPLOAD_CHUNK_SIZE, remaining))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=_oversized_detail(max_bytes),
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=400, detail="Загруженный файл пуст.")
    return data


async def _prepare_check_input(
    *,
    mode: str,
    text: str | None,
    url: str | None,
    preset_id: str | None,
    file: UploadFile | None,
    include_rewrite: bool,
    variants: int,
    user_feedback: str | None,
) -> _ParsedCheckInput:
    try:
        if mode not in _VALID_MODES:
            allowed = ", ".join(sorted(_VALID_MODES))
            raise HTTPException(
                status_code=400,
                detail=f"Неподдерживаемый режим проверки: {mode!r} (допустимы: {allowed}).",
            )
        feedback_list = _parse_user_feedback(user_feedback)

        file_bytes: bytes | None = None
        filename: str | None = None
        if mode == "text":
            if text is None or not text.strip():
                raise HTTPException(status_code=400, detail="Текст креатива не может быть пустым.")
        elif mode == "url":
            if url is None or not url.strip():
                raise HTTPException(status_code=400, detail="Укажите ссылку на креатив.")
        elif mode == "preset":
            if preset_id is None or not preset_id.strip():
                raise HTTPException(status_code=400, detail="Укажите идентификатор пресета.")
        else:
            if file is None:
                raise HTTPException(
                    status_code=400,
                    detail="Для выбранного режима необходимо загрузить файл.",
                )
            file_bytes = await _read_upload_bounded(file)
            filename = file.filename or ("upload.png" if mode == "image" else "upload.pdf")

        return _ParsedCheckInput(
            mode=mode,  # type: ignore[arg-type]
            text=text,
            url=url,
            preset_id=preset_id,
            file_bytes=file_bytes,
            filename=filename,
            include_rewrite=include_rewrite,
            variants=variants,
            user_feedback=feedback_list,
        )
    finally:
        if file is not None:
            await file.close()


async def _dispatch_check(
    service: ComplianceService,
    params: _ParsedCheckInput,
    *,
    on_progress: ProgressCallback | None = None,
) -> CheckResult:
    if params.mode == "text":
        assert params.text is not None
        return await service.check_text(
            params.text,
            include_rewrite=params.include_rewrite,
            variants=params.variants,
            user_feedback=params.user_feedback,
            on_progress=on_progress,
        )
    if params.mode == "url":
        assert params.url is not None
        return await service.check_url(
            params.url,
            include_rewrite=params.include_rewrite,
            variants=params.variants,
            user_feedback=params.user_feedback,
            on_progress=on_progress,
        )
    if params.mode == "preset":
        assert params.preset_id is not None
        return await service.check_preset(
            params.preset_id,
            include_rewrite=params.include_rewrite,
            variants=params.variants,
            user_feedback=params.user_feedback,
            on_progress=on_progress,
        )
    assert params.file_bytes is not None
    assert params.filename is not None
    return await service.check_bytes(
        params.file_bytes,
        filename=params.filename,
        kind=params.mode,
        include_rewrite=params.include_rewrite,
        variants=params.variants,
        user_feedback=params.user_feedback,
        on_progress=on_progress,
    )


def _format_sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


async def _iter_sse_events(
    run_check: Callable[[ProgressCallback], Awaitable[CheckResult]],
    *,
    heartbeat_s: float = _SSE_HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def on_progress(event: PipelineEvent) -> None:
        queue.put_nowait(("progress", event))

    async def producer() -> None:
        try:
            result = await run_check(on_progress)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — surfaced as SSE error frame
            status_code, detail = _map_exception(exc)
            queue.put_nowait(("error", {"status_code": status_code, "detail": detail}))
        else:
            queue.put_nowait(("result", result))

    task = asyncio.create_task(producer())
    try:
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
            except TimeoutError:
                yield ": heartbeat\n\n"
                continue
            if kind == "progress":
                yield _format_sse("progress", payload.model_dump_json())
            elif kind == "result":
                yield _format_sse("result", payload.model_dump_json())
                break
            elif kind == "error":
                yield _format_sse("error", json.dumps(payload, ensure_ascii=False))
                break
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def _build_export_response(payload: ExportReportRequest) -> Response:
    if payload.format == "txt":
        content = format_plain_text_report(payload.report, payload.feedback)
        media_type = "text/plain; charset=utf-8"
        filename = "compliance-report.txt"
    elif payload.format == "md":
        content = format_markdown_report(payload.report, payload.feedback)
        media_type = "text/markdown; charset=utf-8"
        filename = "compliance-report.md"
    elif payload.format == "html":
        content = format_html_report(payload.report, payload.feedback)
        media_type = "text/html; charset=utf-8"
        filename = "compliance-report.html"
    else:
        content = payload.report.model_dump_json(indent=2)
        media_type = "application/json; charset=utf-8"
        filename = "compliance-report.json"

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def create_app(service: ComplianceService | None = None) -> FastAPI:
    """Create and configure the FastAPI application backed by `service`."""
    svc = service if service is not None else ComplianceService()
    application = FastAPI(
        title="Pharma Ad Compliance API",
        version=__version__,
    )
    application.add_middleware(_ApiGuardMiddleware)

    auth_deps = [Depends(_require_bearer_token)]

    @application.get("/api/v1/health", response_model=HealthStatus)
    def health() -> HealthStatus:
        return svc.health()

    @application.get(
        "/api/v1/presets",
        response_model=list[DemoPreset],
        dependencies=auth_deps,
    )
    def list_presets() -> list[DemoPreset]:
        return svc.list_presets()

    @application.post(
        "/api/v1/check",
        response_model=CheckResult,
        dependencies=auth_deps,
    )
    async def check(
        mode: str = Form(...),
        text: str | None = Form(default=None),
        url: str | None = Form(default=None),
        preset_id: str | None = Form(default=None),
        file: UploadFile | None = File(default=None),
        include_rewrite: bool = Form(default=True),
        variants: int = Form(default=3),
        user_feedback: str | None = Form(default=None),
    ) -> CheckResult:
        params = await _prepare_check_input(
            mode=mode,
            text=text,
            url=url,
            preset_id=preset_id,
            file=file,
            include_rewrite=include_rewrite,
            variants=variants,
            user_feedback=user_feedback,
        )
        try:
            return await _dispatch_check(svc, params)
        except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
            status_code, detail = _map_exception(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc

    @application.post(
        "/api/v1/check/stream",
        dependencies=auth_deps,
    )
    async def check_stream(
        mode: str = Form(...),
        text: str | None = Form(default=None),
        url: str | None = Form(default=None),
        preset_id: str | None = Form(default=None),
        file: UploadFile | None = File(default=None),
        include_rewrite: bool = Form(default=True),
        variants: int = Form(default=3),
        user_feedback: str | None = Form(default=None),
    ) -> StreamingResponse:
        params = await _prepare_check_input(
            mode=mode,
            text=text,
            url=url,
            preset_id=preset_id,
            file=file,
            include_rewrite=include_rewrite,
            variants=variants,
            user_feedback=user_feedback,
        )
        return StreamingResponse(
            _iter_sse_events(
                lambda cb: _dispatch_check(svc, params, on_progress=cb),
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @application.post(
        "/api/v1/reports/approve",
        response_model=ApproveReportResponse,
        dependencies=auth_deps,
    )
    def approve_report(payload: ApproveReportRequest) -> ApproveReportResponse:
        try:
            saved_path, count = svc.approve(payload.report, payload.feedback)
        except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
            status_code, detail = _map_exception(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc
        return ApproveReportResponse(
            saved_path=str(saved_path),
            approved_reports_count=count,
        )

    @application.post(
        "/api/v1/reports/export",
        dependencies=auth_deps,
    )
    def export_report(payload: ExportReportRequest) -> Response:
        return _build_export_response(payload)

    web_dir = WEB_DIR
    if web_dir.is_dir():
        assets_dir = web_dir / "assets"
        static_dir = assets_dir if assets_dir.is_dir() else web_dir
        application.mount(
            "/assets",
            StaticFiles(directory=str(static_dir)),
            name="web-assets",
        )
        index_file = web_dir / "index.html"
        if index_file.is_file():

            @application.get("/", include_in_schema=False)
            def serve_index() -> FileResponse:
                return FileResponse(index_file)

    return application


app: FastAPI = create_app()

__all__ = ["WEB_DIR", "app", "create_app"]
