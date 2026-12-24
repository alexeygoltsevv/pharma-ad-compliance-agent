"""Shared async ComplianceService facade for Web UI and CLI."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter, ValidationError

from . import __version__, pipeline, storage
from .agents import _llm, parser_agent
from .agents.editor_agent import DEFAULT_FRAMES
from .agents.parser_agent import ParserInputError
from .renderers.export import (
    AnnotatedSegment,
    DiffToken,
    build_annotated_segments,
    build_word_diff,
)
from .schemas import (
    BatchComplianceReport,
    ComplianceReport,
    Creative,
    DocxCreative,
    ImageCreative,
    PdfCreative,
    PptxCreative,
    ProductContext,
    ProgressCallback,
    RewriteFrame,
    TextCreative,
    UrlCreative,
)

if TYPE_CHECKING:
    from .auth import TenantScope
    from .rag.retriever import HybridRetriever

_ALLOWED_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_PORT_RE = re.compile(r"^\d+(?:[/?#]|$)")
_HTTP_URL_ADAPTER = TypeAdapter(HttpUrl)


class DemoPreset(BaseModel):
    """Built-in demo creative exposed to Web UI, CLI, and bot menus."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    description: str
    kind: Literal["text", "image"]
    text: str | None = None
    image_filename: str | None = None


class HealthStatus(BaseModel):
    """Non-secret runtime health summary for API and CLI diagnostics."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok"] = "ok"
    version: str
    model: str
    fast_model: str
    auth_mode: str
    approved_reports_count: int


class CheckResult(BaseModel):
    """ComplianceReport enriched with UI-ready timing, highlights, and word diffs."""

    model_config = ConfigDict(frozen=True)

    report: ComplianceReport
    elapsed_s: float = Field(..., ge=0.0)
    annotated_segments: list[AnnotatedSegment]
    variant_diffs: dict[str, list[DiffToken]]


_BUILTIN_PRESETS: tuple[DemoPreset, ...] = (
    DemoPreset(
        id="otc-noncompliant",
        label="Неконформное объявление (3 нарушения)",
        description=(
            "Безрецептурный препарат: гарантия безопасности, ссылка на врачей "
            "и отсутствие обязательного дисклеймера."
        ),
        kind="text",
        text=(
            "Врачи рекомендуют! «ТераФарм» полностью безопасен и не имеет побочных эффектов — "
            "гарантированно снимет симптомы простуды за 1 день."
        ),
        image_filename=None,
    ),
    DemoPreset(
        id="otc-compliant",
        label="Комплаенс-эталон (OTC)",
        description="Корректный OTC-текст с описанием механизма действия и дисклеймером.",
        kind="text",
        text=(
            "«ТераФарм» (ибупрофен, 200 мг, таблетки) при первых признаках простуды "
            "способствует уменьшению головной боли и жара. "
            "Имеются противопоказания, проконсультируйтесь со специалистом."
        ),
        image_filename=None,
    ),
    DemoPreset(
        id="sample-banner",
        label="Пример баннера (PNG)",
        description="Демо-баннер из репозитория (docs/sample-banner.png) для проверки Vision OCR.",
        kind="image",
        text=None,
        image_filename="sample-banner.png",
    ),
)
_PRESETS_BY_ID: dict[str, DemoPreset] = {preset.id: preset for preset in _BUILTIN_PRESETS}


def _validate_variants(variants: int) -> tuple[RewriteFrame, ...]:
    max_variants = len(DEFAULT_FRAMES)
    if isinstance(variants, bool) or not isinstance(variants, int) or not 1 <= variants <= max_variants:
        raise ValueError(f"variants must be an integer between 1 and {max_variants}, got {variants!r}")
    return DEFAULT_FRAMES[:variants]


def _normalize_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        raise ParserInputError("Ссылка не может быть пустой.")
    if raw.startswith("//"):
        raise ParserInputError("Поддерживаются только http(s)-ссылки.")

    if "://" in raw:
        scheme = urlparse(raw).scheme.lower()
        if scheme not in ("http", "https"):
            raise ParserInputError(
                f"Поддерживаются только http(s)-ссылки (получено: {scheme or '—'})."
            )
        return raw

    scheme_match = _SCHEME_RE.match(raw)
    if scheme_match:
        prefix = scheme_match.group(1)
        remainder = raw[scheme_match.end() :]
        is_host_port = (
            ("." in prefix or prefix.lower() == "localhost")
            and _PORT_RE.match(remainder) is not None
        )
        if not is_host_port:
            raise ParserInputError(
                f"Поддерживаются только http(s)-ссылки (получено: {prefix.lower()})."
            )
    return f"https://{raw}"


def _resolve_upload_suffix(
    filename: str,
    kind: Literal["image", "pdf", "docx", "pptx"],
) -> str:
    if kind not in ("image", "pdf", "docx", "pptx"):
        raise ParserInputError(f"Неподдерживаемый тип файла: {kind!r}.")

    raw_suffix = Path(filename).suffix.lower()
    if kind == "image":
        if not raw_suffix:
            return ".png"
        if raw_suffix not in _ALLOWED_IMAGE_SUFFIXES:
            allowed = ", ".join(sorted(_ALLOWED_IMAGE_SUFFIXES))
            raise ParserInputError(
                f"Неподдерживаемый формат изображения: {raw_suffix!r} (допустимы: {allowed})."
            )
        return raw_suffix

    expected_suffix = f".{kind}"
    if not raw_suffix:
        return expected_suffix
    if raw_suffix != expected_suffix:
        raise ParserInputError(
            f"Ожидался файл {kind.upper()} ({expected_suffix}), получено: {raw_suffix!r}."
        )
    return expected_suffix


def _resolve_preset_image(image_filename: str) -> Path:
    safe_name = Path(image_filename).name
    candidates = (
        Path(__file__).resolve().parents[2] / "docs" / safe_name,
        Path.cwd() / "docs" / safe_name,
        Path(__file__).resolve().parent / "docs" / safe_name,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Файл пресета не найден: {safe_name}")


class ComplianceService:
    """Stateless async facade over the compliance pipeline, storage, and exporters."""

    async def _run(
        self,
        creative: Creative,
        *,
        include_rewrite: bool,
        frames: tuple[RewriteFrame, ...],
        user_feedback: list[str] | None,
        on_progress: ProgressCallback | None,
        product_context: ProductContext | None = None,
        retriever: HybridRetriever | None = None,
        tenant_scope: TenantScope | None = None,
    ) -> CheckResult:
        started = time.perf_counter()
        extra_kwargs: dict[str, Any] = {}
        if product_context is not None:
            extra_kwargs["product_context"] = product_context
        if retriever is not None:
            extra_kwargs["retriever"] = retriever
        if tenant_scope is not None:
            extra_kwargs["tenant_scope"] = tenant_scope
        report = await pipeline.run_compliance(
            creative,
            include_rewrite=include_rewrite,
            user_feedback=user_feedback,
            rewrite_frames=frames,
            on_progress=on_progress,
            **extra_kwargs,
        )
        elapsed_s = max(0.0, time.perf_counter() - started)
        annotated_segments = build_annotated_segments(report.extracted_text, report.violations)
        variant_diffs: dict[str, list[DiffToken]] = {
            str(variant.frame): build_word_diff(report.extracted_text, variant.text)
            for variant in report.rewrite_variants
        }
        return CheckResult(
            report=report,
            elapsed_s=elapsed_s,
            annotated_segments=annotated_segments,
            variant_diffs=variant_diffs,
        )

    async def check_text(
        self,
        text: str,
        *,
        creative_id: str | None = None,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: HybridRetriever | None = None,
        tenant_scope: TenantScope | None = None,
    ) -> CheckResult:
        """Analyze raw advertising copy and return an enriched CheckResult."""
        frames = _validate_variants(variants)
        cleaned = text.strip()
        if not cleaned:
            raise ParserInputError("Текст креатива не может быть пустым.")
        creative = TextCreative(text=cleaned, creative_id=creative_id)
        return await self._run(
            creative,
            include_rewrite=include_rewrite,
            frames=frames,
            user_feedback=user_feedback,
            on_progress=on_progress,
            product_context=product_context,
            retriever=retriever,
            tenant_scope=tenant_scope,
        )

    async def check_url(
        self,
        url: str,
        *,
        creative_id: str | None = None,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: HybridRetriever | None = None,
        tenant_scope: TenantScope | None = None,
    ) -> CheckResult:
        """Normalize an http(s) URL, validate it, and run compliance analysis."""
        frames = _validate_variants(variants)
        normalized = _normalize_url(url)
        try:
            validated_url = _HTTP_URL_ADAPTER.validate_python(normalized)
        except ValidationError as exc:
            msg = exc.errors()[0]["msg"] if exc.errors() else str(exc)
            raise ParserInputError(f"Некорректная ссылка: {msg}") from exc
        parsed = urlparse(str(validated_url))
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ParserInputError("Поддерживаются только корректные http(s)-ссылки.")
        creative = UrlCreative(url=validated_url, creative_id=creative_id)
        return await self._run(
            creative,
            include_rewrite=include_rewrite,
            frames=frames,
            user_feedback=user_feedback,
            on_progress=on_progress,
            product_context=product_context,
            retriever=retriever,
            tenant_scope=tenant_scope,
        )

    async def check_bytes(
        self,
        data: bytes,
        *,
        filename: str,
        kind: Literal["image", "pdf", "docx", "pptx"],
        creative_id: str | None = None,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: HybridRetriever | None = None,
        tenant_scope: TenantScope | None = None,
    ) -> CheckResult:
        """Validate uploaded image/PDF/DOCX/PPTX bytes before creating a managed temp file."""
        frames = _validate_variants(variants)
        suffix = _resolve_upload_suffix(filename, kind)
        if not data:
            raise ParserInputError("Загруженный файл пуст.")
        max_bytes = parser_agent.MAX_FILE_BYTES
        if len(data) > max_bytes:
            raise ParserInputError(
                f"Файл слишком большой: {len(data)} байт (лимит {max_bytes} байт)."
            )

        with storage.managed_temp_file(data, suffix) as tmp_path:
            creative: Creative
            if kind == "image":
                creative = ImageCreative(image_path=tmp_path, creative_id=creative_id)
            elif kind == "pdf":
                creative = PdfCreative(pdf_path=tmp_path, creative_id=creative_id)
            elif kind == "docx":
                creative = DocxCreative(docx_path=tmp_path, creative_id=creative_id)
            else:
                creative = PptxCreative(pptx_path=tmp_path, creative_id=creative_id)
            return await self._run(
                creative,
                include_rewrite=include_rewrite,
                frames=frames,
                user_feedback=user_feedback,
                on_progress=on_progress,
                product_context=product_context,
                retriever=retriever,
                tenant_scope=tenant_scope,
            )

    async def check_batch(
        self,
        items: list[tuple[str, bytes]],
        *,
        batch_id: str | None = None,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: HybridRetriever | None = None,
        tenant_scope: TenantScope | None = None,
    ) -> BatchComplianceReport:
        """Validate batch limits and analyze banner images via `pipeline.run_batch_compliance`."""
        frames = _validate_variants(variants)
        parser_agent.validate_batch_limits([len(data) for _, data in items])
        extra_kwargs: dict[str, Any] = {}
        if product_context is not None:
            extra_kwargs["product_context"] = product_context
        if retriever is not None:
            extra_kwargs["retriever"] = retriever
        if tenant_scope is not None:
            extra_kwargs["tenant_scope"] = tenant_scope
        return await pipeline.run_batch_compliance(
            items,
            batch_id=batch_id,
            include_rewrite=include_rewrite,
            user_feedback=user_feedback,
            rewrite_frames=frames,
            on_progress=on_progress,
            **extra_kwargs,
        )

    async def check_preset(
        self,
        preset_id: str,
        *,
        creative_id: str | None = None,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: HybridRetriever | None = None,
        tenant_scope: TenantScope | None = None,
    ) -> CheckResult:
        """Run compliance analysis for one of the built-in demo presets."""
        preset = _PRESETS_BY_ID.get(preset_id)
        if preset is None:
            raise KeyError(f"Unknown preset: {preset_id!r}")
        resolved_id = creative_id or preset.id
        if preset.kind == "text":
            if not preset.text:
                raise ParserInputError(f"Пресет {preset.id!r} не содержит текста.")
            return await self.check_text(
                preset.text,
                creative_id=resolved_id,
                include_rewrite=include_rewrite,
                variants=variants,
                user_feedback=user_feedback,
                on_progress=on_progress,
                product_context=product_context,
                retriever=retriever,
                tenant_scope=tenant_scope,
            )
        frames = _validate_variants(variants)
        if not preset.image_filename:
            raise ParserInputError(f"Пресет {preset.id!r} не содержит изображения.")
        image_path = _resolve_preset_image(preset.image_filename)
        creative = ImageCreative(image_path=image_path, creative_id=resolved_id)
        return await self._run(
            creative,
            include_rewrite=include_rewrite,
            frames=frames,
            user_feedback=user_feedback,
            on_progress=on_progress,
            product_context=product_context,
            retriever=retriever,
            tenant_scope=tenant_scope,
        )

    def approve(
        self,
        report: ComplianceReport,
        feedback: list[str] | None = None,
    ) -> tuple[Path, int]:
        """Persist an approved report and return ``(saved_path, total_approved_count)``."""
        saved_path = storage.save_approved_report(
            report,
            list(feedback) if feedback is not None else [],
        )
        return saved_path, storage.count_approved_reports()

    def list_presets(self) -> list[DemoPreset]:
        """Return the built-in demo presets."""
        return list(_BUILTIN_PRESETS)

    def health(self) -> HealthStatus:
        """Return non-secret service, model, auth-mode, and knowledge-base status."""
        summary = _llm.auth_summary()
        return HealthStatus(
            status="ok",
            version=__version__,
            model=_llm.DEFAULT_MODEL,
            fast_model=_llm.FAST_MODEL,
            auth_mode=str(summary.get("mode", "unconfigured")),
            approved_reports_count=storage.count_approved_reports(),
        )


__all__ = [
    "CheckResult",
    "ComplianceService",
    "DemoPreset",
    "HealthStatus",
]
