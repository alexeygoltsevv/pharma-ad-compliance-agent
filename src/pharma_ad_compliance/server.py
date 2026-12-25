"""FastAPI server exposing REST endpoints, RBAC auth, SSE streaming, batch checks, and exports."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import jwt
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__, storage
from .agents import parser_agent
from .agents._llm import LLMOutputError, LLMUnavailableError
from .agents.parser_agent import ParserInputError
from .auth import (
    ROLE_LEVEL,
    AuthConfigError,
    Role,
    TenantScope,
    TokenPayload,
    create_access_token,
    decode_access_token,
    has_min_role,
    hash_password,
    verify_password,
)
from .db.models import (
    EMBEDDING_DIM,
    Brand,
    CheckRun,
    KnowledgeEntry,
    Membership,
    OhlpChunk,
    OhlpVersion,
    Organization,
    Product,
    User,
)
from .db.repositories import (
    AuditRepository,
    BrandRepository,
    CheckRunRepository,
    KnowledgeRepository,
    OhlpChunkData,
    ProductRepository,
)
from .db.session import create_db_engine, create_session_factory, get_database_url
from .rag.embeddings import embed_texts
from .rag.ohlp_parser import parse_ohlp_sections
from .rag.retriever import EmbedFn, HybridRetriever, RetrievedContext
from .renderers.export import (
    format_html_report,
    format_markdown_report,
    format_plain_text_report,
)
from .renderers.passport import PassportMeta, render_passport_html, render_passport_pdf
from .schemas import (
    BatchComplianceReport,
    ComplianceReport,
    DocxCreative,
    DrugClass,
    OhlpSection,
    PdfCreative,
    PipelineEvent,
    ProductContext,
    ProgressCallback,
    RuleId,
    Severity,
)
from .service import CheckResult, ComplianceService, DemoPreset, HealthStatus

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent / "web"

_UPLOAD_CHUNK_SIZE = 64 * 1024
_MULTIPART_OVERHEAD_BYTES = 256 * 1024
_SSE_HEARTBEAT_SECONDS = 15.0
_VALID_MODES = frozenset({"text", "url", "image", "pdf", "docx", "pptx", "preset"})
_LOCAL_PUBLIC_API_PATHS = frozenset({"/api/v1/health"})
_RBAC_PUBLIC_API_PATHS = frozenset({"/api/v1/health", "/api/v1/auth/login"})
_SINGLE_UPLOAD_PATHS = frozenset({"/api/v1/check", "/api/v1/check/stream"})
_BATCH_UPLOAD_PATHS = frozenset({"/api/v1/check/batch"})
_OHLP_UPLOAD_PATH_RE = re.compile(r"^/api/v1/products/[^/]+/ohlp$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_UNAUTHORIZED_DETAIL = "Требуется корректный Bearer-токен доступа."
_RBAC_ONLY_DETAIL = "Эндпоинт доступен только в режиме PHARMA_AD_AUTH_MODE=rbac."

AuthMode = Literal["rbac", "local"]
CheckMode = Literal["text", "url", "image", "pdf", "docx", "pptx", "preset"]
ExportFormat = Literal["txt", "md", "html", "json"]
PassportFormat = Literal["pdf", "html"]


class HealthResponse(HealthStatus):
    """Server health payload preserving LLM `auth_mode` and exposing `api_auth_mode`."""

    api_auth_mode: AuthMode


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=1, max_length=320)
    password: str = Field(..., min_length=1, max_length=512)


class MembershipSummary(BaseModel):
    brand_id: UUID | None
    role: Role


class UserSummary(BaseModel):
    id: UUID
    org_id: UUID
    org_name: str
    email: str
    full_name: str
    role: Role
    brand_ids: list[UUID] | None
    memberships: list[MembershipSummary] = Field(default_factory=list)


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserSummary


class BrandResponse(BaseModel):
    id: UUID
    org_id: UUID
    name: str
    description: str
    created_at: datetime


class CreateBrandRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)


class ProductResponse(BaseModel):
    id: UUID
    org_id: UUID
    brand_id: UUID
    name: str
    inn: str
    reg_number: str
    drug_class: str
    stopwords: list[str]
    active_ohlp_version_id: UUID | None
    active_ohlp_version_label: str | None = None
    created_at: datetime


class CreateProductRequest(BaseModel):
    brand_id: UUID
    name: str = Field(..., min_length=1, max_length=255)
    inn: str = Field(default="", max_length=255)
    reg_number: str = Field(default="", max_length=120)
    drug_class: DrugClass = DrugClass.UNKNOWN
    stopwords: list[str] = Field(default_factory=list)


class UpdateStopwordsRequest(BaseModel):
    stopwords: list[str] = Field(default_factory=list)


class OhlpUploadResponse(BaseModel):
    id: UUID
    product_id: UUID
    version_label: str
    effective_date: date | None
    source_filename: str
    chunks_count: int
    embeddings_computed: bool
    sections: list[str]
    activated: bool


class ApproveReportRequest(BaseModel):
    """JSON body for approving and storing a compliance report."""

    report: ComplianceReport
    feedback: list[str] = Field(default_factory=list)
    brand_id: UUID | None = None
    check_run_id: UUID | None = None


class ApproveReportResponse(BaseModel):
    """JSON response confirming the persisted approved report path and count."""

    saved_path: str
    approved_reports_count: int
    entry_id: str | None = None


class ExportReportRequest(BaseModel):
    """JSON body for exporting a compliance report in a downloadable format."""

    report: ComplianceReport
    feedback: list[str] | None = None
    format: ExportFormat


class PassportRequest(BaseModel):
    """JSON body for generating a downloadable «Паспорт пре-чека»."""

    report: ComplianceReport | BatchComplianceReport | None = None
    check_run_id: UUID | None = None
    batch_item_index: int | None = Field(default=None, ge=0)
    format: PassportFormat = "pdf"
    waiver_note: str | None = Field(default=None, max_length=4000)
    org_name: str | None = Field(default=None, max_length=255)
    brand_name: str | None = Field(default=None, max_length=255)
    product_name: str | None = Field(default=None, max_length=255)
    ohlp_version: str | None = Field(default=None, max_length=120)
    creative_sha256: str | None = Field(default=None, max_length=64)
    passport_id: str | None = Field(default=None, max_length=120)


class CheckRunSummary(BaseModel):
    id: UUID
    org_id: UUID
    brand_id: UUID | None
    product_id: UUID | None
    ohlp_version_id: UUID | None
    user_id: UUID | None
    source_kind: str
    creative_sha256: str
    is_compliant: bool
    critical_count: int
    waiver_note: str | None
    created_at: datetime


class CheckRunDetail(CheckRunSummary):
    report_json: dict[str, Any]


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
    product_id: str | None = None


@dataclass(frozen=True)
class _AuthContext:
    user_id: UUID
    org_id: UUID
    org_name: str
    email: str
    full_name: str
    retention_days: int
    primary_role: Role
    brand_roles: dict[UUID | None, Role]
    scope: TenantScope


@dataclass(frozen=True)
class _PreparedProductContext:
    product_context: ProductContext | None
    brand_id: UUID | None
    product_id: UUID | None
    ohlp_version_id: UUID | None


@dataclass(frozen=True)
class _StreamCheckOutcome:
    result: CheckResult
    check_run_id: str | None = None


class _RequestBodyTooLargeError(Exception):
    """Raised by `_ApiGuardMiddleware` when an incoming stream exceeds the body cap."""


class _ShortLivedSessionRetriever:
    """Adapter that opens a DB session strictly for `HybridRetriever.retrieve()`."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        embed_fn: EmbedFn,
    ) -> None:
        self._session_factory = session_factory
        self._embed_fn = embed_fn

    async def retrieve(
        self,
        *,
        scope: TenantScope,
        query_text: str,
        product_id: UUID | None,
        rule_id: RuleId | None = None,
        top_k_ohlp: int = 4,
        top_k_cases: int = 3,
    ) -> RetrievedContext:
        async with self._session_factory() as session:
            return await HybridRetriever(session, embed_fn=self._embed_fn).retrieve(
                scope=scope,
                query_text=query_text,
                product_id=product_id,
                rule_id=rule_id,
                top_k_ohlp=top_k_ohlp,
                top_k_cases=top_k_cases,
            )


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    """Lazily computed Argon2id hash to equalize login work for missing/inactive accounts."""
    return hash_password("__pharma_ad_timing_equalizer__")


def _resolve_auth_mode(
    explicit: str | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> AuthMode:
    if explicit is not None:
        normalized = explicit.strip().lower()
    else:
        raw = os.environ.get("PHARMA_AD_AUTH_MODE", "").strip().lower()
        if raw:
            normalized = raw
        elif (
            session_factory is not None
            or bool(os.environ.get("PHARMA_AD_DATABASE_URL", "").strip())
            or bool(os.environ.get("DATABASE_URL", "").strip())
        ):
            return "rbac"
        else:
            return "local"
    if normalized not in ("rbac", "local"):
        raise ValueError(
            f"Unsupported PHARMA_AD_AUTH_MODE={normalized!r}; expected 'rbac' or 'local'"
        )
    return normalized  # type: ignore[return-value]


def _unauthorized(detail: str = _UNAUTHORIZED_DETAIL) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, sep, token = authorization.partition(" ")
    if sep != " " or scheme.lower() != "bearer" or not token:
        return None
    return token


def _is_authorized(authorization: str | None) -> bool:
    """Validate static Bearer token in constant time whenever PHARMA_AD_API_TOKEN is non-empty."""
    expected = os.environ.get("PHARMA_AD_API_TOKEN", "").strip()
    if not expected:
        return True
    token = _extract_bearer_token(authorization)
    if not token:
        return False
    return secrets.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


def _require_bearer_token(
    authorization: str | None = Header(default=None),
) -> None:
    """Enforce static Bearer auth dynamically in local mode when PHARMA_AD_API_TOKEN is set."""
    if not _is_authorized(authorization):
        raise _unauthorized()


def _format_limit(max_bytes: int) -> str:
    if max_bytes >= 1024 * 1024 and max_bytes % (1024 * 1024) == 0:
        return f"{max_bytes // (1024 * 1024)} МБ"
    if max_bytes >= 1024 * 1024:
        return f"{max_bytes / (1024 * 1024):.1f} МБ"
    return f"{max_bytes} байт"


def _oversized_detail(max_bytes: int) -> str:
    return f"Файл слишком большой: превышает лимит {_format_limit(max_bytes)}."


def _extract_headers(scope: Scope) -> dict[bytes, list[bytes]]:
    grouped: dict[bytes, list[bytes]] = {}
    for key, value in scope.get("headers", ()):
        grouped.setdefault(key.lower(), []).append(value)
    return grouped


def _is_protected_api_path(normalized_path: str, auth_mode: AuthMode) -> bool:
    public_paths = _RBAC_PUBLIC_API_PATHS if auth_mode == "rbac" else _LOCAL_PUBLIC_API_PATHS
    if normalized_path in public_paths:
        return False
    return normalized_path == "/api/v1" or normalized_path.startswith("/api/v1/")


def _upload_limit_for_path(normalized_path: str) -> int | None:
    if normalized_path in _BATCH_UPLOAD_PATHS:
        return parser_agent.MAX_BATCH_TOTAL_BYTES
    if normalized_path in _SINGLE_UPLOAD_PATHS or _OHLP_UPLOAD_PATH_RE.match(normalized_path):
        return parser_agent.MAX_FILE_BYTES
    return None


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

    def __init__(self, app: ASGIApp, *, auth_mode: AuthMode = "local") -> None:
        self.app = app
        self.auth_mode = auth_mode

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_path = str(scope.get("path", ""))
        normalized_path = raw_path.rstrip("/") or "/"
        method = str(scope.get("method", "")).upper()

        headers: dict[bytes, list[bytes]] | None = None
        if _is_protected_api_path(normalized_path, self.auth_mode):
            headers = _extract_headers(scope)
            auth_values = headers.get(b"authorization", [])
            auth_header = (
                auth_values[0].decode("latin-1") if len(auth_values) == 1 else None
            )
            if self.auth_mode == "rbac":
                token = _extract_bearer_token(auth_header)
                if not token:
                    await _send_json_error(
                        send,
                        status_code=401,
                        detail=_UNAUTHORIZED_DETAIL,
                        extra_headers=[(b"www-authenticate", b"Bearer")],
                    )
                    return
                try:
                    payload = decode_access_token(token)
                except AuthConfigError:
                    logger.error("JWT authentication secret is missing or invalid")
                    await _send_json_error(
                        send,
                        status_code=500,
                        detail="Ошибка конфигурации аутентификации сервера.",
                    )
                    return
                except jwt.InvalidTokenError:
                    await _send_json_error(
                        send,
                        status_code=401,
                        detail="Недействительный или просроченный токен доступа.",
                        extra_headers=[(b"www-authenticate", b"Bearer")],
                    )
                    return
                scope.setdefault("state", {})["token_payload"] = payload
            elif not _is_authorized(auth_header):
                await _send_json_error(
                    send,
                    status_code=401,
                    detail=_UNAUTHORIZED_DETAIL,
                    extra_headers=[(b"www-authenticate", b"Bearer")],
                )
                return

        if method != "POST":
            await self.app(scope, receive, send)
            return
        max_upload_bytes = _upload_limit_for_path(normalized_path)
        if max_upload_bytes is None:
            await self.app(scope, receive, send)
            return

        body_cap = max_upload_bytes + _MULTIPART_OVERHEAD_BYTES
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
                    detail=_oversized_detail(max_upload_bytes),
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
                    detail=_oversized_detail(max_upload_bytes),
                )
                return
            raise
        if too_large and not response_started:
            await _send_json_error(
                send,
                status_code=413,
                detail=_oversized_detail(max_upload_bytes),
            )
            return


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
    if isinstance(exc, PermissionError):
        return 403, str(exc) or "Недостаточно прав для выполнения операции."
    if isinstance(exc, ParserInputError):
        status_code = 413 if _is_oversized_error(exc) else 400
        return status_code, str(exc)
    if isinstance(exc, ValidationError):
        msg = exc.errors()[0]["msg"] if exc.errors() else str(exc)
        return 400, f"Некорректные входные данные: {msg}"
    if isinstance(exc, KeyError):
        key_msg = str(exc.args[0]) if exc.args else str(exc)
        return 400, f"Неизвестный параметр: {key_msg}"
    if isinstance(exc, LookupError):
        return 404, str(exc) or "Ресурс не найден."
    if isinstance(exc, IntegrityError):
        return 409, "Конфликт данных: запись с такими параметрами уже существует."
    if isinstance(exc, AuthConfigError):
        logger.error("Auth configuration error: %s", exc)
        return 500, "Ошибка конфигурации аутентификации сервера."
    if isinstance(exc, ValueError):
        return 400, str(exc) or "Некорректный запрос."
    if isinstance(exc, LLMUnavailableError):
        logger.warning("LLM unavailable during request: %s", exc)
        return (
            502,
            "Не удалось связаться с языковой моделью. Проверьте "
            "PHARMA_AD_LLM_BASE_URL / PHARMA_AD_LLM_API_KEY и повторите попытку.",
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


def _parse_bool_form(raw: str | None, *, default: bool = True) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _parse_uuid_value(raw: str, *, field_name: str) -> UUID:
    try:
        return UUID(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Поле {field_name} должно быть корректным UUID.",
        ) from exc


def _sanitize_filename_token(raw: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("-", raw).strip(".-")
    if not cleaned:
        return "report"
    return cleaned[:80]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_check_sha256(params: _ParsedCheckInput, report: ComplianceReport) -> str:
    if params.file_bytes is not None:
        return _sha256_hex(params.file_bytes)
    if params.mode == "text" and params.text is not None:
        return _sha256_hex(params.text.strip().encode("utf-8"))
    if params.mode == "url" and params.url is not None:
        return _sha256_hex(params.url.strip().encode("utf-8"))
    return _sha256_hex(report.extracted_text.encode("utf-8"))


def _compute_report_sha256(report: ComplianceReport | BatchComplianceReport) -> str:
    if isinstance(report, BatchComplianceReport):
        payload = json.dumps(
            [
                {
                    "filename": item.filename,
                    "text": item.report.extracted_text if item.report is not None else "",
                }
                for item in report.items
            ],
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        return _sha256_hex(payload)
    return _sha256_hex(report.extracted_text.encode("utf-8"))


def _compute_batch_sha256(items: list[tuple[str, bytes]]) -> str:
    hasher = hashlib.sha256()
    for name, data in items:
        hasher.update(name.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(_sha256_hex(data).encode("ascii"))
        hasher.update(b"\n")
    return hasher.hexdigest()


async def _read_upload_bounded(
    upload: StarletteUploadFile,
    *,
    max_bytes: int | None = None,
) -> bytes:
    """Stream-read an uploaded file with a hard `max_bytes + 1` cap."""
    limit = parser_agent.MAX_FILE_BYTES if max_bytes is None else max_bytes
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = (limit + 1) - total
        chunk = await upload.read(min(_UPLOAD_CHUNK_SIZE, remaining))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=_oversized_detail(limit),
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
    product_id: str | None = None,
) -> _ParsedCheckInput:
    default_names = {
        "image": "upload.png",
        "pdf": "upload.pdf",
        "docx": "upload.docx",
        "pptx": "upload.pptx",
    }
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
            filename = file.filename or default_names[mode]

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
            product_id=product_id.strip() if product_id and product_id.strip() else None,
        )
    finally:
        if file is not None:
            await file.close()


async def _dispatch_check(
    service: ComplianceService,
    params: _ParsedCheckInput,
    *,
    on_progress: ProgressCallback | None = None,
    product_context: ProductContext | None = None,
    retriever: HybridRetriever | None = None,
    tenant_scope: TenantScope | None = None,
) -> CheckResult:
    extra_kwargs: dict[str, Any] = {}
    if product_context is not None:
        extra_kwargs["product_context"] = product_context
    if retriever is not None:
        extra_kwargs["retriever"] = retriever
    if tenant_scope is not None:
        extra_kwargs["tenant_scope"] = tenant_scope

    if params.mode == "text":
        assert params.text is not None
        return await service.check_text(
            params.text,
            include_rewrite=params.include_rewrite,
            variants=params.variants,
            user_feedback=params.user_feedback,
            on_progress=on_progress,
            **extra_kwargs,
        )
    if params.mode == "url":
        assert params.url is not None
        return await service.check_url(
            params.url,
            include_rewrite=params.include_rewrite,
            variants=params.variants,
            user_feedback=params.user_feedback,
            on_progress=on_progress,
            **extra_kwargs,
        )
    if params.mode == "preset":
        assert params.preset_id is not None
        return await service.check_preset(
            params.preset_id,
            include_rewrite=params.include_rewrite,
            variants=params.variants,
            user_feedback=params.user_feedback,
            on_progress=on_progress,
            **extra_kwargs,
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
        **extra_kwargs,
    )


def _format_sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


async def _iter_sse_events(
    run_check: Callable[[ProgressCallback], Awaitable[CheckResult | _StreamCheckOutcome]],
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
                if isinstance(payload, _StreamCheckOutcome):
                    data_dict = payload.result.model_dump(mode="json")
                    if payload.check_run_id is not None:
                        data_dict["check_run_id"] = payload.check_run_id
                    yield _format_sse("result", json.dumps(data_dict, ensure_ascii=False))
                else:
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


def _coerce_drug_class(raw: str) -> DrugClass:
    try:
        return DrugClass(raw)
    except ValueError:
        return DrugClass.UNKNOWN


def _build_brand_roles(memberships: list[Membership]) -> tuple[dict[UUID | None, Role], Role]:
    brand_roles: dict[UUID | None, Role] = {}
    for membership in memberships:
        role_val: Role = membership.role  # type: ignore[assignment]
        existing = brand_roles.get(membership.brand_id)
        if existing is None or ROLE_LEVEL[role_val] > ROLE_LEVEL[existing]:
            brand_roles[membership.brand_id] = role_val
    if None in brand_roles:
        primary_role = brand_roles[None]
    else:
        primary_role = max(brand_roles.values(), key=lambda r: ROLE_LEVEL[r])
    return brand_roles, primary_role


def _build_read_scope(user_id: UUID, org_id: UUID, brand_roles: dict[UUID | None, Role]) -> TenantScope:
    if None in brand_roles:
        return TenantScope(
            org_id=org_id,
            user_id=user_id,
            role=brand_roles[None],
            allowed_brand_ids=None,
        )
    allowed_ids = frozenset(bid for bid in brand_roles if bid is not None)
    role = max(brand_roles.values(), key=lambda r: ROLE_LEVEL[r])
    return TenantScope(
        org_id=org_id,
        user_id=user_id,
        role=role,
        allowed_brand_ids=allowed_ids,
    )


def _has_any_min_role(ctx: _AuthContext, required: Role) -> bool:
    return any(has_min_role(r, required) for r in ctx.brand_roles.values())


def _scope_for_min_role(
    ctx: _AuthContext,
    required: Role,
    *,
    brand_id: UUID | None = None,
) -> TenantScope:
    org_role = ctx.brand_roles.get(None)
    if org_role is not None and has_min_role(org_role, required):
        return TenantScope(
            org_id=ctx.org_id,
            user_id=ctx.user_id,
            role=org_role,
            allowed_brand_ids=None,
        )
    if brand_id is not None:
        brand_role = ctx.brand_roles.get(brand_id)
        if brand_role is not None and has_min_role(brand_role, required):
            return TenantScope(
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                role=brand_role,
                allowed_brand_ids=frozenset({brand_id}),
            )
    raise HTTPException(
        status_code=403,
        detail=f"Недостаточно прав: требуется роль '{required}' или выше.",
    )


def _brand_response(brand: Brand) -> BrandResponse:
    return BrandResponse(
        id=brand.id,
        org_id=brand.org_id,
        name=brand.name,
        description=brand.description,
        created_at=brand.created_at,
    )


def _product_response(
    product: Product,
    *,
    active_version_label: str | None = None,
) -> ProductResponse:
    return ProductResponse(
        id=product.id,
        org_id=product.org_id,
        brand_id=product.brand_id,
        name=product.name,
        inn=product.inn,
        reg_number=product.reg_number,
        drug_class=product.drug_class,
        stopwords=list(product.stopwords_json or []),
        active_ohlp_version_id=product.active_ohlp_version_id,
        active_ohlp_version_label=active_version_label,
        created_at=product.created_at,
    )


def _check_run_summary(run: CheckRun) -> CheckRunSummary:
    return CheckRunSummary(
        id=run.id,
        org_id=run.org_id,
        brand_id=run.brand_id,
        product_id=run.product_id,
        ohlp_version_id=run.ohlp_version_id,
        user_id=run.user_id,
        source_kind=run.source_kind,
        creative_sha256=run.creative_sha256,
        is_compliant=run.is_compliant,
        critical_count=run.critical_count,
        waiver_note=run.waiver_note,
        created_at=run.created_at,
    )


async def _compute_embeddings_best_effort(
    embed_fn: EmbedFn,
    texts: list[str],
    *,
    purpose: str,
) -> list[list[float] | None]:
    if not texts:
        return []
    try:
        vectors = await embed_fn(texts)
    except Exception as exc:  # noqa: BLE001 — degrade gracefully when embedding endpoint is unavailable
        logger.warning("%s embedding failed (%s) — storing without embeddings", purpose, exc)
        return [None] * len(texts)
    if len(vectors) != len(texts):
        logger.warning(
            "%s embedding count mismatch (%d != %d) — storing without embeddings",
            purpose,
            len(vectors),
            len(texts),
        )
        return [None] * len(texts)
    for idx, vec in enumerate(vectors):
        if len(vec) != EMBEDDING_DIM:
            logger.warning(
                "%s embedding dimension mismatch at index %d (%d != %d) — storing without embeddings",
                purpose,
                idx,
                len(vec),
                EMBEDDING_DIM,
            )
            return [None] * len(texts)
    return [list(vec) for vec in vectors]


async def _extract_ohlp_text(
    *,
    inline_text: str | None,
    file: UploadFile | None,
) -> tuple[str, str]:
    try:
        if file is not None:
            data = await _read_upload_bounded(file)
            filename = Path(file.filename or "ohlp.txt").name
            suffix = Path(filename).suffix.lower()
            if suffix in (".txt", ".md", ""):
                try:
                    raw_text = data.decode("utf-8")
                except UnicodeDecodeError:
                    raw_text = data.decode("utf-8", errors="replace")
                return raw_text, filename
            if suffix == ".pdf":
                with storage.managed_temp_file(data, ".pdf") as tmp_path:
                    parsed = await parser_agent.parse(PdfCreative(pdf_path=tmp_path))
                return parsed.extracted_text, filename
            if suffix == ".docx":
                with storage.managed_temp_file(data, ".docx") as tmp_path:
                    parsed = await parser_agent.parse(DocxCreative(docx_path=tmp_path))
                return parsed.extracted_text, filename
            raise HTTPException(
                status_code=400,
                detail=f"Неподдерживаемый формат ОХЛП: {suffix!r} (допустимы: .pdf, .docx, .txt, .md).",
            )
        if inline_text is not None and inline_text.strip():
            return inline_text, "inline.txt"
        raise HTTPException(
            status_code=400,
            detail="Передайте файл ОХЛП (PDF/DOCX/TXT) или текстовое поле text.",
        )
    finally:
        if file is not None:
            await file.close()


async def _load_active_version_labels(
    session: AsyncSession,
    org_id: UUID,
    products: list[Product],
) -> dict[UUID, str]:
    version_ids = [
        p.active_ohlp_version_id for p in products if p.active_ohlp_version_id is not None
    ]
    if not version_ids:
        return {}
    stmt = select(OhlpVersion.id, OhlpVersion.version_label).where(
        OhlpVersion.org_id == org_id,
        OhlpVersion.id.in_(version_ids),
    )
    rows = (await session.execute(stmt)).all()
    return {vid: label for vid, label in rows}


async def _load_product_context_for_check(
    session: AsyncSession,
    scope: TenantScope,
    product_id_raw: str | None,
) -> _PreparedProductContext:
    if product_id_raw is None:
        if scope.allowed_brand_ids is not None:
            raise HTTPException(
                status_code=400,
                detail="Укажите product_id для проверки в рамках назначенного бренда.",
            )
        return _PreparedProductContext(
            product_context=None,
            brand_id=None,
            product_id=None,
            ohlp_version_id=None,
        )

    prod_uuid = _parse_uuid_value(product_id_raw, field_name="product_id")
    product_repo = ProductRepository(session)
    product = await product_repo.get(scope, prod_uuid)
    if product is None:
        raise HTTPException(status_code=404, detail="Препарат не найден в вашей области доступа.")

    version_label: str | None = None
    sections: list[OhlpSection] = []
    if product.active_ohlp_version_id is not None:
        v_stmt = select(OhlpVersion).where(
            OhlpVersion.id == product.active_ohlp_version_id,
            OhlpVersion.org_id == scope.org_id,
            OhlpVersion.product_id == product.id,
        )
        version = (await session.execute(v_stmt)).scalar_one_or_none()
        if version is not None:
            version_label = version.version_label
        chunks: list[OhlpChunk] = await product_repo.get_ohlp_chunks(
            scope, product.active_ohlp_version_id
        )
        sections = [
            OhlpSection(
                code=chunk.section_code,
                title=chunk.section_title,
                content=chunk.content,
            )
            for chunk in chunks
        ]

    ctx = ProductContext(
        product_id=str(product.id),
        name=product.name,
        inn=product.inn or None,
        drug_class=_coerce_drug_class(product.drug_class),
        ohlp_version_label=version_label,
        ohlp_sections=tuple(sections),
        stopwords=tuple(product.stopwords_json or ()),
    )
    return _PreparedProductContext(
        product_context=ctx,
        brand_id=product.brand_id,
        product_id=product.id,
        ohlp_version_id=product.active_ohlp_version_id,
    )


def create_app(
    service: ComplianceService | None = None,
    *,
    auth_mode: str | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    embed_fn: EmbedFn | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application backed by `service`."""
    svc = service if service is not None else ComplianceService()
    resolved_auth_mode = _resolve_auth_mode(auth_mode, session_factory)
    active_embed_fn: EmbedFn = embed_texts if embed_fn is None else embed_fn
    lazy_engine: AsyncEngine | None = None
    lazy_factory: async_sessionmaker[AsyncSession] | None = session_factory

    def _get_session_factory() -> async_sessionmaker[AsyncSession]:
        nonlocal lazy_engine, lazy_factory
        if lazy_factory is None:
            db_url = get_database_url()
            lazy_engine = create_db_engine(db_url)
            lazy_factory = create_session_factory(lazy_engine)
        return lazy_factory

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if lazy_engine is not None:
                await lazy_engine.dispose()

    def _ensure_rbac_mode() -> None:
        if resolved_auth_mode != "rbac":
            raise HTTPException(status_code=404, detail=_RBAC_ONLY_DETAIL)

    async def _resolve_auth_context(request: Request) -> _AuthContext | None:
        if resolved_auth_mode != "rbac":
            return None
        payload: TokenPayload | None = getattr(request.state, "token_payload", None)
        if payload is None:
            token = _extract_bearer_token(request.headers.get("authorization"))
            if not token:
                raise _unauthorized()
            try:
                payload = decode_access_token(token)
            except AuthConfigError as exc:
                logger.error("JWT configuration error: %s", exc)
                raise HTTPException(
                    status_code=500,
                    detail="Ошибка конфигурации аутентификации сервера.",
                ) from exc
            except jwt.InvalidTokenError as exc:
                raise _unauthorized("Недействительный или просроченный токен доступа.") from exc

        async with _get_session_factory()() as session:
            user = await session.get(User, payload.sub)
            if user is None or not user.is_active or user.org_id != payload.org_id:
                raise _unauthorized("Пользователь не найден или деактивирован.")
            org = await session.get(Organization, user.org_id)
            if org is None:
                raise _unauthorized("Организация не найдена.")
            m_stmt = select(Membership).where(
                Membership.user_id == user.id,
                Membership.org_id == user.org_id,
            )
            memberships = list((await session.execute(m_stmt)).scalars().all())
            if not memberships:
                raise HTTPException(
                    status_code=403,
                    detail="У пользователя отсутствуют активные роли в организации.",
                )
            brand_roles, primary_role = _build_brand_roles(memberships)
            read_scope = _build_read_scope(user.id, user.org_id, brand_roles)
            return _AuthContext(
                user_id=user.id,
                org_id=user.org_id,
                org_name=org.name,
                email=user.email,
                full_name=user.full_name,
                retention_days=org.retention_days,
                primary_role=primary_role,
                brand_roles=brand_roles,
                scope=read_scope,
            )

    async def _require_rbac_context(request: Request) -> _AuthContext:
        _ensure_rbac_mode()
        ctx = await _resolve_auth_context(request)
        assert ctx is not None
        return ctx

    def _local_or_rbac_auth_deps() -> list[Any]:
        if resolved_auth_mode == "rbac":
            return [Depends(_require_rbac_context)]
        return [Depends(_require_bearer_token)]

    async def _persist_check_run(
        auth_ctx: _AuthContext,
        prepared: _PreparedProductContext,
        *,
        source_kind: str,
        creative_sha256: str,
        is_compliant: bool,
        critical_count: int,
        report_json: dict[str, Any],
        audit_action: str,
        audit_details: dict[str, Any],
    ) -> CheckRun:
        async with _get_session_factory()() as save_session:
            expires_at = datetime.now(UTC) + timedelta(days=auth_ctx.retention_days)
            run = await CheckRunRepository(save_session).create(
                auth_ctx.scope,
                source_kind=source_kind,
                creative_sha256=creative_sha256,
                is_compliant=is_compliant,
                critical_count=critical_count,
                report_json=report_json,
                brand_id=prepared.brand_id,
                product_id=prepared.product_id,
                ohlp_version_id=prepared.ohlp_version_id,
                raw_expires_at=expires_at,
            )
            await AuditRepository(save_session).record(
                auth_ctx.scope,
                action=audit_action,
                resource_type="check_run",
                resource_id=str(run.id),
                details=audit_details,
            )
            await save_session.commit()
            return run

    application = FastAPI(
        title="Pharma Ad Compliance API",
        version=__version__,
        lifespan=lifespan,
    )
    application.add_middleware(_ApiGuardMiddleware, auth_mode=resolved_auth_mode)

    auth_deps = _local_or_rbac_auth_deps()

    @application.get("/api/v1/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        base = svc.health()
        return HealthResponse(
            status=base.status,
            version=base.version,
            model=base.model,
            fast_model=base.fast_model,
            auth_mode=base.auth_mode,
            approved_reports_count=base.approved_reports_count,
            api_auth_mode=resolved_auth_mode,
        )

    @application.post("/api/v1/auth/login", response_model=LoginResponse)
    async def login(payload: LoginRequest) -> LoginResponse:
        _ensure_rbac_mode()
        normalized_email = payload.email.strip().lower()
        async with _get_session_factory()() as session:
            stmt = select(User).where(func.lower(User.email) == normalized_email)
            user = (await session.execute(stmt)).scalar_one_or_none()
            target_hash = (
                user.password_hash
                if user is not None and user.is_active
                else _dummy_password_hash()
            )
            password_ok = await asyncio.to_thread(
                verify_password, payload.password, target_hash
            )
            if user is None or not user.is_active or not password_ok:
                raise _unauthorized("Неверный email или пароль.")
            org = await session.get(Organization, user.org_id)
            if org is None:
                raise _unauthorized("Организация не найдена.")
            m_stmt = select(Membership).where(
                Membership.user_id == user.id,
                Membership.org_id == user.org_id,
            )
            memberships = list((await session.execute(m_stmt)).scalars().all())
            if not memberships:
                raise HTTPException(
                    status_code=403,
                    detail="У пользователя отсутствуют активные роли в организации.",
                )
            brand_roles, primary_role = _build_brand_roles(memberships)
            read_scope = _build_read_scope(user.id, user.org_id, brand_roles)
            try:
                token = create_access_token(user.id, user.org_id, primary_role)
            except AuthConfigError as exc:
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc

            await AuditRepository(session).record(
                read_scope,
                action="auth.login",
                resource_type="user",
                resource_id=str(user.id),
                details={"email": user.email, "role": primary_role},
            )
            await session.commit()

            brand_ids = (
                None
                if read_scope.allowed_brand_ids is None
                else sorted(read_scope.allowed_brand_ids, key=str)
            )
            return LoginResponse(
                access_token=token,
                user=UserSummary(
                    id=user.id,
                    org_id=user.org_id,
                    org_name=org.name,
                    email=user.email,
                    full_name=user.full_name,
                    role=primary_role,
                    brand_ids=brand_ids,
                    memberships=[
                        MembershipSummary(brand_id=bid, role=role)
                        for bid, role in sorted(
                            brand_roles.items(), key=lambda kv: "" if kv[0] is None else str(kv[0])
                        )
                    ],
                ),
            )

    @application.get("/api/v1/auth/me", response_model=UserSummary)
    async def auth_me(ctx: _AuthContext = Depends(_require_rbac_context)) -> UserSummary:
        brand_ids = (
            None
            if ctx.scope.allowed_brand_ids is None
            else sorted(ctx.scope.allowed_brand_ids, key=str)
        )
        return UserSummary(
            id=ctx.user_id,
            org_id=ctx.org_id,
            org_name=ctx.org_name,
            email=ctx.email,
            full_name=ctx.full_name,
            role=ctx.primary_role,
            brand_ids=brand_ids,
            memberships=[
                MembershipSummary(brand_id=bid, role=role)
                for bid, role in sorted(
                    ctx.brand_roles.items(), key=lambda kv: "" if kv[0] is None else str(kv[0])
                )
            ],
        )

    @application.get("/api/v1/brands", response_model=list[BrandResponse])
    async def list_brands(ctx: _AuthContext = Depends(_require_rbac_context)) -> list[BrandResponse]:
        async with _get_session_factory()() as session:
            brands = await BrandRepository(session).list(ctx.scope)
            return [_brand_response(b) for b in brands]

    @application.post("/api/v1/brands", response_model=BrandResponse, status_code=201)
    async def create_brand(
        payload: CreateBrandRequest,
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> BrandResponse:
        admin_scope = _scope_for_min_role(ctx, "admin")
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="Название бренда не может быть пустым.")
        async with _get_session_factory()() as session:
            try:
                brand = await BrandRepository(session).create(
                    admin_scope,
                    name=cleaned_name,
                    description=payload.description.strip(),
                )
                await AuditRepository(session).record(
                    admin_scope,
                    action="brand.create",
                    resource_type="brand",
                    resource_id=str(brand.id),
                    details={"name": brand.name},
                )
                await session.commit()
                return _brand_response(brand)
            except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                await session.rollback()
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc

    @application.get("/api/v1/products", response_model=list[ProductResponse])
    async def list_products(
        brand_id: UUID | None = Query(default=None),
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> list[ProductResponse]:
        async with _get_session_factory()() as session:
            products = await ProductRepository(session).list(ctx.scope, brand_id=brand_id)
            labels = await _load_active_version_labels(session, ctx.org_id, products)
            return [
                _product_response(
                    p,
                    active_version_label=(
                        labels.get(p.active_ohlp_version_id)
                        if p.active_ohlp_version_id is not None
                        else None
                    ),
                )
                for p in products
            ]

    @application.post("/api/v1/products", response_model=ProductResponse, status_code=201)
    async def create_product(
        payload: CreateProductRequest,
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> ProductResponse:
        reviewer_scope = _scope_for_min_role(ctx, "reviewer", brand_id=payload.brand_id)
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="Название препарата не может быть пустым.")
        cleaned_stopwords = [w.strip() for w in payload.stopwords if w.strip()]
        async with _get_session_factory()() as session:
            try:
                product = await ProductRepository(session).create(
                    reviewer_scope,
                    brand_id=payload.brand_id,
                    name=cleaned_name,
                    inn=payload.inn.strip(),
                    reg_number=payload.reg_number.strip(),
                    drug_class=payload.drug_class.value,
                    stopwords=cleaned_stopwords,
                )
                await AuditRepository(session).record(
                    reviewer_scope,
                    action="product.create",
                    resource_type="product",
                    resource_id=str(product.id),
                    details={"brand_id": str(product.brand_id), "name": product.name},
                )
                await session.commit()
                return _product_response(product)
            except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                await session.rollback()
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc

    @application.put("/api/v1/products/{product_id}/stopwords", response_model=ProductResponse)
    async def update_product_stopwords(
        product_id: UUID,
        payload: UpdateStopwordsRequest,
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> ProductResponse:
        if not _has_any_min_role(ctx, "reviewer"):
            raise HTTPException(
                status_code=403,
                detail="Недостаточно прав: требуется роль 'reviewer' или выше.",
            )
        cleaned = [word.strip() for word in payload.stopwords if word.strip()]
        async with _get_session_factory()() as session:
            product_repo = ProductRepository(session)
            existing = await product_repo.get(ctx.scope, product_id)
            if existing is None:
                raise HTTPException(status_code=404, detail="Препарат не найден.")
            reviewer_scope = _scope_for_min_role(ctx, "reviewer", brand_id=existing.brand_id)
            try:
                updated = await product_repo.update_stopwords(reviewer_scope, product_id, cleaned)
                await AuditRepository(session).record(
                    reviewer_scope,
                    action="product.stopwords.update",
                    resource_type="product",
                    resource_id=str(updated.id),
                    details={"count": len(cleaned)},
                )
                await session.commit()
                labels = await _load_active_version_labels(session, ctx.org_id, [updated])
                return _product_response(
                    updated,
                    active_version_label=(
                        labels.get(updated.active_ohlp_version_id)
                        if updated.active_ohlp_version_id is not None
                        else None
                    ),
                )
            except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                await session.rollback()
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc

    @application.post(
        "/api/v1/products/{product_id}/ohlp",
        response_model=OhlpUploadResponse,
        status_code=201,
    )
    async def upload_ohlp(
        product_id: UUID,
        version_label: str = Form(...),
        effective_date: str | None = Form(default=None),
        text: str | None = Form(default=None),
        file: UploadFile | None = File(default=None),
        activate: bool = Form(default=True),
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> OhlpUploadResponse:
        try:
            if not _has_any_min_role(ctx, "reviewer"):
                raise HTTPException(
                    status_code=403,
                    detail="Недостаточно прав: требуется роль 'reviewer' или выше.",
                )
            cleaned_label = version_label.strip()
            if not cleaned_label:
                raise HTTPException(status_code=400, detail="Укажите метку версии ОХЛП.")
            parsed_date: date | None = None
            if effective_date and effective_date.strip():
                try:
                    parsed_date = date.fromisoformat(effective_date.strip())
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400,
                        detail="effective_date должна быть в формате YYYY-MM-DD.",
                    ) from exc

            async with _get_session_factory()() as session:
                existing = await ProductRepository(session).get(ctx.scope, product_id)
                if existing is None:
                    raise HTTPException(status_code=404, detail="Препарат не найден.")
                reviewer_scope = _scope_for_min_role(ctx, "reviewer", brand_id=existing.brand_id)

            try:
                raw_text, source_filename = await _extract_ohlp_text(inline_text=text, file=file)
            except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc

            sections = parse_ohlp_sections(raw_text)
            if not sections:
                raise HTTPException(
                    status_code=400,
                    detail="Не удалось извлечь текст разделов ОХЛП.",
                )

            embed_inputs = [f"{sec.code} {sec.title}\n{sec.content}".strip() for sec in sections]
            embeddings = await _compute_embeddings_best_effort(
                active_embed_fn, embed_inputs, purpose="OHLP upload"
            )
            chunk_rows = [
                OhlpChunkData(
                    section_code=sec.code,
                    section_title=sec.title,
                    content=sec.content,
                    embedding=emb,
                )
                for sec, emb in zip(sections, embeddings, strict=True)
            ]

            async with _get_session_factory()() as session:
                try:
                    version = await ProductRepository(session).create_ohlp_version(
                        reviewer_scope,
                        product_id,
                        version_label=cleaned_label,
                        raw_text=raw_text,
                        effective_date=parsed_date,
                        source_filename=source_filename,
                        chunks=chunk_rows,
                        activate=activate,
                    )
                    embeddings_computed = any(emb is not None for emb in embeddings)
                    await AuditRepository(session).record(
                        reviewer_scope,
                        action="ohlp.upload",
                        resource_type="ohlp_version",
                        resource_id=str(version.id),
                        details={
                            "product_id": str(product_id),
                            "version_label": version.version_label,
                            "chunks_count": len(chunk_rows),
                            "embeddings_computed": embeddings_computed,
                        },
                    )
                    await session.commit()
                except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                    await session.rollback()
                    status_code, detail = _map_exception(exc)
                    raise HTTPException(status_code=status_code, detail=detail) from exc

            return OhlpUploadResponse(
                id=version.id,
                product_id=product_id,
                version_label=version.version_label,
                effective_date=version.effective_date,
                source_filename=version.source_filename,
                chunks_count=len(chunk_rows),
                embeddings_computed=embeddings_computed,
                sections=sorted({sec.code for sec in sections}),
                activated=activate,
            )
        finally:
            if file is not None:
                await file.close()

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
    )
    async def check(
        request: Request,
        response: Response,
        mode: str = Form(...),
        text: str | None = Form(default=None),
        url: str | None = Form(default=None),
        preset_id: str | None = Form(default=None),
        file: UploadFile | None = File(default=None),
        include_rewrite: bool = Form(default=True),
        variants: int = Form(default=3),
        user_feedback: str | None = Form(default=None),
        product_id: str | None = Form(default=None),
    ) -> CheckResult:
        auth_ctx: _AuthContext | None = None
        if resolved_auth_mode == "rbac":
            auth_ctx = await _resolve_auth_context(request)
        else:
            _require_bearer_token(request.headers.get("authorization"))

        params = await _prepare_check_input(
            mode=mode,
            text=text,
            url=url,
            preset_id=preset_id,
            file=file,
            include_rewrite=include_rewrite,
            variants=variants,
            user_feedback=user_feedback,
            product_id=product_id,
        )

        prepared: _PreparedProductContext | None = None
        if auth_ctx is not None:
            async with _get_session_factory()() as prep_session:
                prepared = await _load_product_context_for_check(
                    prep_session, auth_ctx.scope, params.product_id
                )

        try:
            if auth_ctx is not None and prepared is not None:
                retriever = cast(
                    HybridRetriever,
                    _ShortLivedSessionRetriever(_get_session_factory(), active_embed_fn),
                )
                result = await _dispatch_check(
                    svc,
                    params,
                    product_context=prepared.product_context,
                    retriever=retriever,
                    tenant_scope=auth_ctx.scope,
                )
                critical_count = len(result.report.by_severity(Severity.CRITICAL))
                run = await _persist_check_run(
                    auth_ctx,
                    prepared,
                    source_kind=params.mode,
                    creative_sha256=_compute_check_sha256(params, result.report),
                    is_compliant=result.report.is_compliant,
                    critical_count=critical_count,
                    report_json=result.report.model_dump(mode="json"),
                    audit_action="check.run",
                    audit_details={
                        "source_kind": params.mode,
                        "product_id": str(prepared.product_id) if prepared.product_id else None,
                        "is_compliant": result.report.is_compliant,
                        "critical_count": critical_count,
                    },
                )
                response.headers["X-Check-Run-Id"] = str(run.id)
                return result
            return await _dispatch_check(svc, params)
        except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
            status_code, detail = _map_exception(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc

    @application.post("/api/v1/check/stream")
    async def check_stream(
        request: Request,
        mode: str = Form(...),
        text: str | None = Form(default=None),
        url: str | None = Form(default=None),
        preset_id: str | None = Form(default=None),
        file: UploadFile | None = File(default=None),
        include_rewrite: bool = Form(default=True),
        variants: int = Form(default=3),
        user_feedback: str | None = Form(default=None),
        product_id: str | None = Form(default=None),
    ) -> StreamingResponse:
        auth_ctx: _AuthContext | None = None
        if resolved_auth_mode == "rbac":
            auth_ctx = await _resolve_auth_context(request)
        else:
            _require_bearer_token(request.headers.get("authorization"))

        params = await _prepare_check_input(
            mode=mode,
            text=text,
            url=url,
            preset_id=preset_id,
            file=file,
            include_rewrite=include_rewrite,
            variants=variants,
            user_feedback=user_feedback,
            product_id=product_id,
        )

        prepared: _PreparedProductContext | None = None
        if auth_ctx is not None:
            async with _get_session_factory()() as prep_session:
                prepared = await _load_product_context_for_check(
                    prep_session, auth_ctx.scope, params.product_id
                )

        async def _run_stream(cb: ProgressCallback) -> CheckResult | _StreamCheckOutcome:
            if auth_ctx is not None and prepared is not None:
                retriever = cast(
                    HybridRetriever,
                    _ShortLivedSessionRetriever(_get_session_factory(), active_embed_fn),
                )
                result = await _dispatch_check(
                    svc,
                    params,
                    on_progress=cb,
                    product_context=prepared.product_context,
                    retriever=retriever,
                    tenant_scope=auth_ctx.scope,
                )
                critical_count = len(result.report.by_severity(Severity.CRITICAL))
                saved_run = await _persist_check_run(
                    auth_ctx,
                    prepared,
                    source_kind=params.mode,
                    creative_sha256=_compute_check_sha256(params, result.report),
                    is_compliant=result.report.is_compliant,
                    critical_count=critical_count,
                    report_json=result.report.model_dump(mode="json"),
                    audit_action="check.run",
                    audit_details={
                        "source_kind": params.mode,
                        "product_id": str(prepared.product_id) if prepared.product_id else None,
                        "is_compliant": result.report.is_compliant,
                        "critical_count": critical_count,
                    },
                )
                return _StreamCheckOutcome(result=result, check_run_id=str(saved_run.id))
            return await _dispatch_check(svc, params, on_progress=cb)

        return StreamingResponse(
            _iter_sse_events(_run_stream),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @application.post("/api/v1/check/batch", response_model=BatchComplianceReport)
    async def check_batch(
        request: Request,
        response: Response,
    ) -> BatchComplianceReport:
        auth_ctx: _AuthContext | None = None
        if resolved_auth_mode == "rbac":
            auth_ctx = await _resolve_auth_context(request)
        else:
            _require_bearer_token(request.headers.get("authorization"))

        try:
            form = await request.form(
                max_files=parser_agent.MAX_BATCH_FILES,
                max_fields=parser_agent.MAX_BATCH_FILES + 16,
            )
        except (MultiPartException, StarletteHTTPException) as exc:
            raw_detail = exc.detail if isinstance(exc, StarletteHTTPException) else str(exc)
            msg = str(raw_detail).lower()
            if "too many" in msg or "exceeded maximum" in msg:
                raise HTTPException(
                    status_code=413,
                    detail=f"Превышены лимиты multipart-запроса: {raw_detail}",
                ) from exc
            if isinstance(exc, StarletteHTTPException):
                raise
            raise HTTPException(
                status_code=400,
                detail=f"Некорректный multipart-запрос: {raw_detail}",
            ) from exc
        try:
            uploads = [
                item
                for item in (*form.getlist("files[]"), *form.getlist("files"))
                if isinstance(item, StarletteUploadFile)
            ]
            if not uploads:
                raise HTTPException(status_code=400, detail="Пакет изображений пуст.")
            if len(uploads) > parser_agent.MAX_BATCH_FILES:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        f"Слишком много файлов в пакете: {len(uploads)} "
                        f"(превышает лимит {parser_agent.MAX_BATCH_FILES})."
                    ),
                )

            raw_batch_id = form.get("batch_id")
            batch_id = raw_batch_id.strip() if isinstance(raw_batch_id, str) and raw_batch_id.strip() else None
            raw_product_id = form.get("product_id")
            product_id = (
                raw_product_id.strip()
                if isinstance(raw_product_id, str) and raw_product_id.strip()
                else None
            )
            raw_include_rewrite = form.get("include_rewrite")
            include_rewrite = _parse_bool_form(
                raw_include_rewrite if isinstance(raw_include_rewrite, str) else None,
                default=True,
            )
            raw_variants = form.get("variants")
            if isinstance(raw_variants, str) and raw_variants.strip():
                try:
                    variants = int(raw_variants.strip())
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400,
                        detail="Поле variants должно быть целым числом.",
                    ) from exc
            else:
                variants = 3
            raw_feedback = form.get("user_feedback")
            feedback_list = _parse_user_feedback(
                raw_feedback if isinstance(raw_feedback, str) else None
            )

            prepared: _PreparedProductContext | None = None
            if auth_ctx is not None:
                async with _get_session_factory()() as prep_session:
                    prepared = await _load_product_context_for_check(
                        prep_session, auth_ctx.scope, product_id
                    )

            items: list[tuple[str, bytes]] = []
            total_bytes = 0
            for idx, upload in enumerate(uploads, start=1):
                remaining_total = parser_agent.MAX_BATCH_TOTAL_BYTES - total_bytes
                if remaining_total <= 0:
                    raise HTTPException(
                        status_code=413,
                        detail=_oversized_detail(parser_agent.MAX_BATCH_TOTAL_BYTES),
                    )
                per_file_cap = min(parser_agent.MAX_FILE_BYTES, remaining_total)
                data = await _read_upload_bounded(upload, max_bytes=per_file_cap)
                total_bytes += len(data)
                safe_name = Path(upload.filename or f"banner-{idx}.png").name
                items.append((safe_name, data))
        finally:
            await form.close()

        try:
            # Do not pass a single AsyncSession-backed HybridRetriever into concurrent batch tasks;
            # ProductContext already carries immutable active ОХЛП sections and stopwords.
            batch_kwargs: dict[str, Any] = {}
            if prepared is not None and prepared.product_context is not None:
                batch_kwargs["product_context"] = prepared.product_context
            if auth_ctx is not None:
                batch_kwargs["tenant_scope"] = auth_ctx.scope
            batch_report = await svc.check_batch(
                items,
                batch_id=batch_id,
                include_rewrite=include_rewrite,
                variants=variants,
                user_feedback=feedback_list,
                **batch_kwargs,
            )
            if auth_ctx is not None and prepared is not None:
                run = await _persist_check_run(
                    auth_ctx,
                    prepared,
                    source_kind="batch",
                    creative_sha256=_compute_batch_sha256(items),
                    is_compliant=batch_report.is_compliant,
                    critical_count=batch_report.total_critical,
                    report_json=batch_report.model_dump(mode="json"),
                    audit_action="check.batch",
                    audit_details={
                        "files_count": len(items),
                        "product_id": str(prepared.product_id) if prepared.product_id else None,
                        "is_compliant": batch_report.is_compliant,
                        "critical_count": batch_report.total_critical,
                    },
                )
                response.headers["X-Check-Run-Id"] = str(run.id)
            return batch_report
        except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
            status_code, detail = _map_exception(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc

    @application.post(
        "/api/v1/reports/approve",
        response_model=ApproveReportResponse,
        response_model_exclude_none=True,
    )
    async def approve_report(
        request: Request,
        payload: ApproveReportRequest,
    ) -> ApproveReportResponse:
        if resolved_auth_mode != "rbac":
            _require_bearer_token(request.headers.get("authorization"))
            try:
                saved_path, count = svc.approve(payload.report, payload.feedback)
            except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc
            return ApproveReportResponse(
                saved_path=str(saved_path),
                approved_reports_count=count,
            )

        ctx = await _resolve_auth_context(request)
        assert ctx is not None
        if not _has_any_min_role(ctx, "reviewer"):
            raise HTTPException(
                status_code=403,
                detail="Недостаточно прав: требуется роль 'reviewer' или выше.",
            )

        async with _get_session_factory()() as session:
            target_brand_id = payload.brand_id
            if payload.check_run_id is not None:
                run = await CheckRunRepository(session).get(ctx.scope, payload.check_run_id)
                if run is None:
                    raise HTTPException(status_code=404, detail="Проверка не найдена.")
                if target_brand_id is not None and run.brand_id != target_brand_id:
                    raise HTTPException(
                        status_code=400,
                        detail="brand_id не совпадает с брендом указанной проверки.",
                    )
                target_brand_id = run.brand_id

            reviewer_scope = _scope_for_min_role(ctx, "reviewer", brand_id=target_brand_id)
            party_name = ctx.org_name
            if target_brand_id is not None:
                brand = await BrandRepository(session).get(reviewer_scope, target_brand_id)
                if brand is None:
                    raise HTTPException(status_code=404, detail="Бренд не найден.")
                party_name = brand.name

        now = datetime.now(UTC)
        digest = _sha256_hex(payload.report.extracted_text.encode("utf-8"))[:8]
        case_id = f"approved-{now:%Y%m%d-%H%M%S}-{digest}-{uuid4().hex[:6]}"
        rule_ids = sorted({v.rule_id.value for v in payload.report.violations})
        rewritten = payload.report.rewritten_text or ""
        short_quote = (rewritten or payload.report.extracted_text)[:240]
        content_parts = [rewritten] if rewritten else []
        if payload.feedback:
            content_parts.append("Комментарии: " + "; ".join(payload.feedback))
        content = "\n".join(content_parts)
        embed_text = f"{short_quote}\n{content}\n{payload.report.extracted_text}".strip()
        emb = (
            await _compute_embeddings_best_effort(
                active_embed_fn, [embed_text], purpose="Approved report"
            )
        )[0]

        async with _get_session_factory()() as session:
            try:
                entry = await KnowledgeRepository(session).add_approved(
                    reviewer_scope,
                    case_id=case_id,
                    rule_ids=rule_ids,
                    brand_id=target_brand_id,
                    party=party_name,
                    case_date=now.date(),
                    short_quote=short_quote,
                    content=content,
                    original_text=payload.report.extracted_text,
                    embedding=emb,
                )
                await AuditRepository(session).record(
                    reviewer_scope,
                    action="report.approve",
                    resource_type="knowledge_entry",
                    resource_id=str(entry.id),
                    details={
                        "case_id": case_id,
                        "brand_id": str(target_brand_id) if target_brand_id else None,
                        "rule_ids": rule_ids,
                        "embedded": emb is not None,
                    },
                )
                count_stmt = (
                    select(func.count())
                    .select_from(KnowledgeEntry)
                    .where(
                        KnowledgeEntry.scope == "org",
                        KnowledgeEntry.org_id == ctx.org_id,
                        KnowledgeEntry.source == "approved",
                    )
                )
                total_count = int((await session.execute(count_stmt)).scalar_one())
                await session.commit()
            except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
                await session.rollback()
                status_code, detail = _map_exception(exc)
                raise HTTPException(status_code=status_code, detail=detail) from exc

        return ApproveReportResponse(
            saved_path=f"knowledge_entries/{entry.id}",
            approved_reports_count=total_count,
            entry_id=str(entry.id),
        )

    @application.post(
        "/api/v1/reports/export",
        dependencies=auth_deps,
    )
    def export_report(payload: ExportReportRequest) -> Response:
        return _build_export_response(payload)

    @application.post("/api/v1/reports/passport")
    async def export_passport(
        request: Request,
        payload: PassportRequest,
    ) -> Response:
        auth_ctx: _AuthContext | None = None
        if resolved_auth_mode == "rbac":
            auth_ctx = await _resolve_auth_context(request)
            if payload.check_run_id is None:
                raise HTTPException(
                    status_code=400,
                    detail="В режиме RBAC требуется check_run_id для формирования паспорта пре-чека.",
                )
        else:
            _require_bearer_token(request.headers.get("authorization"))

        target_report = payload.report
        org_name = payload.org_name
        brand_name = payload.brand_name
        product_name = payload.product_name
        ohlp_version = payload.ohlp_version
        creative_sha256 = payload.creative_sha256
        waiver_note = payload.waiver_note
        cleaned_payload_waiver = (
            payload.waiver_note.strip()
            if payload.waiver_note is not None and payload.waiver_note.strip()
            else None
        )
        authoritative_passport_id: str | None = None

        if payload.check_run_id is not None:
            if auth_ctx is None:
                raise HTTPException(
                    status_code=400,
                    detail="Поиск по check_run_id доступен только в режиме RBAC.",
                )
            async with _get_session_factory()() as session:
                run = await CheckRunRepository(session).get(auth_ctx.scope, payload.check_run_id)
                if run is None:
                    raise HTTPException(status_code=404, detail="Проверка не найдена.")
                if run.source_kind == "batch" or "items" in (run.report_json or {}):
                    target_report = BatchComplianceReport.model_validate(run.report_json)
                else:
                    target_report = ComplianceReport.model_validate(run.report_json)
                if payload.batch_item_index is not None:
                    if not isinstance(target_report, BatchComplianceReport):
                        raise HTTPException(
                            status_code=400,
                            detail="Параметр batch_item_index допустим только для пакетной проверки.",
                        )
                    if payload.batch_item_index >= len(target_report.items):
                        raise HTTPException(
                            status_code=404,
                            detail="Выбранный элемент пакета не найден.",
                        )
                    batch_item = target_report.items[payload.batch_item_index]
                    if batch_item.report is None:
                        raise HTTPException(
                            status_code=400,
                            detail="Для выбранного элемента пакета отсутствует отчёт о проверке.",
                        )
                    target_report = batch_item.report
                # Populate authoritative stamps strictly from DB; ignore spoofed client metadata.
                org_name = auth_ctx.org_name
                creative_sha256 = run.creative_sha256
                brand_name = None
                product_name = None
                ohlp_version = None
                authoritative_passport_id = (
                    f"PP-{run.created_at:%Y%m%d}-{str(run.id).split('-', 1)[0].upper()}"
                )
                waiver_note = (
                    cleaned_payload_waiver
                    if cleaned_payload_waiver is not None
                    else run.waiver_note
                )
                if run.brand_id is not None:
                    brand = await BrandRepository(session).get(auth_ctx.scope, run.brand_id)
                    if brand is not None:
                        brand_name = brand.name
                if run.product_id is not None:
                    product = await ProductRepository(session).get(auth_ctx.scope, run.product_id)
                    if product is not None:
                        product_name = product.name
                if run.ohlp_version_id is not None:
                    v_stmt = select(OhlpVersion.version_label).where(
                        OhlpVersion.id == run.ohlp_version_id,
                        OhlpVersion.org_id == auth_ctx.org_id,
                    )
                    ohlp_version = (await session.execute(v_stmt)).scalar_one_or_none()

        if target_report is None:
            raise HTTPException(
                status_code=400,
                detail="Передайте report или check_run_id для формирования паспорта пре-чека.",
            )

        now = datetime.now(UTC)
        resolved_passport_id = (
            authoritative_passport_id
            if authoritative_passport_id is not None
            else (
                payload.passport_id.strip()
                if payload.passport_id and payload.passport_id.strip()
                else f"PP-{now:%Y%m%d}-{uuid4().hex[:8].upper()}"
            )
        )
        safe_id = _sanitize_filename_token(resolved_passport_id)
        resolved_org_name = (
            org_name.strip()
            if org_name and org_name.strip()
            else (auth_ctx.org_name if auth_ctx is not None else "Локальная проверка")
        )
        resolved_sha = (
            creative_sha256.strip()
            if creative_sha256 and creative_sha256.strip()
            else _compute_report_sha256(target_report)
        )
        meta = PassportMeta(
            passport_id=resolved_passport_id,
            generated_at=now,
            creative_sha256=resolved_sha,
            org_name=resolved_org_name,
            brand_name=brand_name.strip() if brand_name and brand_name.strip() else None,
            product_name=product_name.strip() if product_name and product_name.strip() else None,
            ohlp_version=ohlp_version.strip() if ohlp_version and ohlp_version.strip() else None,
            waiver_note=waiver_note.strip() if waiver_note and waiver_note.strip() else None,
        )

        try:
            if payload.format == "pdf":
                content: bytes | str = await asyncio.to_thread(
                    render_passport_pdf, target_report, meta
                )
                media_type = "application/pdf"
                filename = f"passport-{safe_id}.pdf"
            else:
                content = render_passport_html(target_report, meta)
                media_type = "text/html; charset=utf-8"
                filename = f"passport-{safe_id}.html"
        except Exception as exc:  # noqa: BLE001 — mapped via _map_exception
            status_code, detail = _map_exception(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc

        if auth_ctx is not None:
            async with _get_session_factory()() as session:
                if payload.check_run_id is not None and cleaned_payload_waiver is not None:
                    run_to_update = await CheckRunRepository(session).get(
                        auth_ctx.scope, payload.check_run_id
                    )
                    if run_to_update is not None:
                        run_to_update.waiver_note = cleaned_payload_waiver
                audit_details: dict[str, Any] = {
                    "format": payload.format,
                    "has_waiver": bool(meta.waiver_note),
                }
                if payload.batch_item_index is not None:
                    audit_details["batch_item_index"] = payload.batch_item_index
                if meta.waiver_note:
                    audit_details["waiver_note"] = meta.waiver_note
                    audit_details["waiver_sha256"] = _sha256_hex(
                        meta.waiver_note.encode("utf-8")
                    )
                await AuditRepository(session).record(
                    auth_ctx.scope,
                    action="passport.export",
                    resource_type="check_run" if payload.check_run_id else "passport",
                    resource_id=str(payload.check_run_id or resolved_passport_id),
                    details=audit_details,
                )
                await session.commit()

        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/api/v1/history", response_model=list[CheckRunSummary])
    async def list_history(
        brand_id: UUID | None = Query(default=None),
        product_id: UUID | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> list[CheckRunSummary]:
        async with _get_session_factory()() as session:
            runs = await CheckRunRepository(session).list(
                ctx.scope,
                brand_id=brand_id,
                product_id=product_id,
                limit=limit,
                offset=offset,
            )
            return [_check_run_summary(r) for r in runs]

    @application.get("/api/v1/history/{check_run_id}", response_model=CheckRunDetail)
    async def get_history_item(
        check_run_id: UUID,
        ctx: _AuthContext = Depends(_require_rbac_context),
    ) -> CheckRunDetail:
        async with _get_session_factory()() as session:
            run = await CheckRunRepository(session).get(ctx.scope, check_run_id)
            if run is None:
                raise HTTPException(status_code=404, detail="Проверка не найдена.")
            return CheckRunDetail(
                **_check_run_summary(run).model_dump(),
                report_json=dict(run.report_json or {}),
            )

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
