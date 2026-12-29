"""End-to-end pipeline: Creative → parser → classifier → 9 checkers (+ ОХЛП/geometry) → aggregator → editor → verify+score."""
from __future__ import annotations

import asyncio
import inspect
import io
import logging
import os
import tempfile
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from PIL import Image

from .agents import (
    aggregator_agent,
    drug_classifier_agent,
    editor_agent,
    parser_agent,
    quality_agent,
    recheck_agent,
)
from .agents._llm import _TIMING
from .agents.rule_checkers import ALL_CHECKERS, banner_geometry, ohlp_matcher
from .case_law_matcher import enrich_with_precedents
from .schemas import (
    BannerGeometryMetrics,
    BatchComplianceReport,
    BatchItemReport,
    ComplianceReport,
    Creative,
    DrugClass,
    ImageCreative,
    ParsedCreative,
    PipelineEvent,
    ProductContext,
    ProgressCallback,
    RewriteFrame,
    RewriteScore,
    RewriteVariant,
    Severity,
    Violation,
)

if TYPE_CHECKING:
    from .auth import TenantScope
    from .rag.retriever import HybridRetriever, RetrievedContext

logger = logging.getLogger(__name__)

_CHECKER_LABELS_RU: dict[str, str] = {
    "art24_p1_minors": "обращение к несовершеннолетним (ст. 24)",
    "art24_p2_specific_cases": "случаи излечения (ст. 24)",
    "art24_p3_no_side_effects": "гарантии безопасности (ст. 24)",
    "art24_p4_doctor_recommendation": "рекомендации врачей (ст. 24)",
    "art24_p5_mandatory_disclaimer": "обязательное предупреждение (ст. 24)",
    "art24_other": "прочие нормы ст. 24 ФЗ-38",
    "art5_comparisons": "сравнения и превосходство (ст. 5)",
    "art25_supplements": "правила рекламы БАД (ст. 25)",
    "art18_1_erir": "маркировка рекламы / ЕРИР (ст. 18.1)",
    "ohlp_matcher": "сверка с ОХЛП и стоп-словами",
    "banner_geometry": "площадь и контраст дисклеймера",
}

_FRAME_LABELS_RU: dict[str, str] = {
    "mechanism": "«Механизм действия»",
    "jtbd": "«Сценарий применения»",
    "benefit": "«Польза для пациента»",
}

_TEXT_SKIPPED_CHECKERS: frozenset[str] = frozenset(
    {"art18_1_erir", "art24_p5_mandatory_disclaimer"}
)

_DRUG_CLASS_LABELS_RU: dict[DrugClass, str] = {
    DrugClass.RX: "Рецептурный (Rx)",
    DrugClass.OTC: "Безрецептурный (OTC)",
    DrugClass.BAD: "БАД",
    DrugClass.UNKNOWN: "Не определена",
}

_BATCH_CONCURRENCY = 4
_ALLOWED_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})


def _parse_product_uuid(product_id: str | None) -> UUID | None:
    if not product_id:
        return None
    try:
        return UUID(product_id)
    except ValueError:
        logger.warning(
            "Invalid product_context.product_id %r for RAG lookup — omitting product_id",
            product_id,
        )
        return None


def _format_rag_context(retrieved: RetrievedContext) -> str | None:
    """Format tenant-scoped ОХЛП sections, FAS precedents, and approved examples for checkers."""
    sections: list[str] = []
    if retrieved.ohlp_sections:
        lines = [
            f"[{sec.code}] {sec.title}: {sec.content}" if sec.title else f"[{sec.code}] {sec.content}"
            for sec in retrieved.ohlp_sections
        ]
        sections.append("Релевантные разделы ОХЛП:\n" + "\n".join(lines))
    if retrieved.fas_precedents:
        lines = []
        for ref in retrieved.fas_precedents:
            fine = f", штраф {ref.fine_rub:,} ₽".replace(",", " ") if ref.fine_rub else ""
            quote = f": «{ref.short_quote}»" if ref.short_quote else ""
            lines.append(f"- {ref.case_id} ({ref.party}, {ref.date}{fine}){quote}")
        sections.append("Похожие решения ФАС:\n" + "\n".join(lines))
    if retrieved.approved_examples:
        lines = []
        for ref in retrieved.approved_examples:
            quote = f": «{ref.short_quote}»" if ref.short_quote else ""
            lines.append(f"- {ref.case_id} ({ref.party}, {ref.date}){quote}")
        sections.append("Одобренные примеры организации:\n" + "\n".join(lines))
    return "\n\n".join(sections) if sections else None


def _safe_image_suffix(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext in _ALLOWED_IMAGE_SUFFIXES:
        return ext
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    return ".png"


def _read_image_size(data: bytes) -> tuple[int, int] | None:
    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
            return (int(w), int(h)) if w > 0 and h > 0 else None
    except Exception:  # noqa: BLE001 — invalid image bytes still flow to per-item error handling
        return None


def _strict_recheck_enabled() -> bool:
    """Read PHARMA_AD_STRICT_RECHECK dynamically so runtime/test env overrides apply."""
    raw = os.environ.get("PHARMA_AD_STRICT_RECHECK", "")
    return raw.strip().lower() not in ("", "0", "false", "no", "off")


@contextmanager
def _stage(name: str):
    """Log wall-clock time for a pipeline stage when PHARMA_AD_TIMING is set."""
    started = time.perf_counter()
    try:
        yield
    finally:
        if _TIMING:
            logger.info("stage %s: %.1fs", name, time.perf_counter() - started)


async def _emit(on_progress: ProgressCallback | None, event: PipelineEvent) -> None:
    """Invoke a sync or async progress callback without letting failures abort the run."""
    if on_progress is None:
        return
    try:
        maybe_awaitable = on_progress(event)
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable
    except Exception as exc:  # noqa: BLE001 — UI/transport errors must never abort analysis
        logger.warning(
            "progress callback failed at stage=%s status=%s: %s",
            event.stage,
            event.status,
            exc,
        )


async def _recheck_one_variant(
    *,
    text: str,
    drug_class: DrugClass,
    user_feedback: list[str] | None,
    original_violations: list[Violation] | None = None,
    skip_erir: bool = False,
    skip_disclaimer: bool = False,
) -> tuple[Violation, ...]:
    """Recheck one rewrite variant via batch `recheck_agent` (or `ALL_CHECKERS` in strict mode).

    When `PHARMA_AD_STRICT_RECHECK` is enabled, runs all 6 rule checkers in
    parallel and swallows per-checker failures so a single transient error
    doesn't knock the whole recheck out. By default, performs one structured
    `FAST_MODEL` call via `recheck_agent.recheck_rewrite`.
    """
    if not _strict_recheck_enabled():
        residual = await recheck_agent.recheck_rewrite(
            text=text,
            drug_class=drug_class,
            original_violations=original_violations or [],
            user_feedback=user_feedback,
            skip_erir=skip_erir,
            skip_disclaimer=skip_disclaimer,
        )
        return tuple(residual)

    # source_kind is a Literal of the original input kinds — the rewrite is
    # plain text from our editor, so "text" is the honest label.
    fake_parsed = ParsedCreative(source_kind="text", extracted_text=text)
    coros = [c(fake_parsed, drug_class, user_feedback=user_feedback) for c in ALL_CHECKERS]
    results = await asyncio.gather(*coros, return_exceptions=True)
    flat: list[Violation] = []
    for c, res in zip(ALL_CHECKERS, results, strict=True):
        if isinstance(res, BaseException):
            logger.warning(
                "recheck: checker %s failed: %s — treating as no findings",
                c.__qualname__, res,
            )
            continue
        flat.extend(res)
    return tuple(flat)


async def _score_one_variant(
    *, original: str, rewrite: str, frame: RewriteFrame
) -> RewriteScore | None:
    """Best-effort rewrite-quality score. Returns None on any failure."""
    try:
        return await quality_agent.score_rewrite(
            original=original, rewrite=rewrite, frame=frame
        )
    except Exception as exc:  # noqa: BLE001 — scoring is non-essential
        logger.warning(
            "quality_agent: scoring failed for frame=%s: %s — leaving quality_score=None",
            frame, exc,
        )
        return None


async def run_compliance(
    creative: Creative,
    *,
    include_rewrite: bool = True,
    user_feedback: list[str] | None = None,
    rewrite_frames: tuple[RewriteFrame, ...] | None = None,
    on_progress: ProgressCallback | None = None,
    product_context: ProductContext | None = None,
    retriever: HybridRetriever | None = None,
    tenant_scope: TenantScope | None = None,
) -> ComplianceReport:
    """Run the full compliance pipeline.

    `user_feedback` — комментарии от пользователя из предыдущих итераций UI ("Доработать
    с учётом комментария"). Они подмешиваются и в чекеры, и в редактор как
    дополнительный контекст, чтобы каждая следующая итерация уточняла отчёт.

    `rewrite_frames` — какие framing-варианты переписки сгенерировать. None →
    дефолтный набор `editor_agent.DEFAULT_FRAMES` (mechanism / jtbd / benefit).

    `on_progress` — опциональный sync/async колбэк для получения `PipelineEvent`.
    Ошибки внутри колбэка перехватываются и логируются, не прерывая проверку.

    `product_context` — утверждённая карточка препарата (ОХЛП/ИМП, стоп-слова,
    категория). Если `drug_class != UNKNOWN`, этап LLM-классификации пропускается.

    `retriever` и `tenant_scope` — опциональный tenant-isolated hybrid RAG;
    ошибки retrieval логируются и не прерывают проверку.
    """
    run_started = time.perf_counter()

    def _event(
        stage: Any,
        status: Any,
        message: str,
        progress_pct: int,
        detail: dict[str, Any] | None = None,
    ) -> PipelineEvent:
        return PipelineEvent(
            stage=stage,
            status=status,
            message=message,
            progress_pct=progress_pct,
            elapsed_s=time.perf_counter() - run_started,
            detail=detail or {},
        )

    await _emit(on_progress, _event("parser", "started", "Извлечение текста из креатива", 0))
    with _stage("parser"):
        parsed = await parser_agent.parse(creative)
    await _emit(on_progress, _event("parser", "completed", "Текст креатива извлечён", 10))

    await _emit(on_progress, _event("classifier", "started", "Определение категории препарата", 10))
    drug_class: DrugClass
    with _stage("classifier"):
        if product_context is not None and product_context.drug_class != DrugClass.UNKNOWN:
            drug_class = product_context.drug_class
            classifier_detail: dict[str, Any] = {
                "drug_class": drug_class.value,
                "source": "product_context",
            }
        else:
            drug_class = await drug_classifier_agent.classify(parsed)
            classifier_detail = {"drug_class": drug_class.value}
    await _emit(
        on_progress,
        _event(
            "classifier",
            "completed",
            f"Категория определена: {_DRUG_CLASS_LABELS_RU.get(drug_class, drug_class.value)}",
            18,
            classifier_detail,
        ),
    )

    rag_context: str | None = None
    if retriever is not None and tenant_scope is not None:
        with _stage("rag"):
            try:
                retrieved = await retriever.retrieve(
                    scope=tenant_scope,
                    query_text=parsed.extracted_text,
                    product_id=_parse_product_uuid(
                        product_context.product_id if product_context is not None else None
                    ),
                )
                rag_context = _format_rag_context(retrieved)
            except Exception as exc:  # noqa: BLE001 — transient RAG failure must not abort check
                logger.warning("RAG retrieval failed: %s — proceeding without RAG context", exc)

    def _bind_checker(checker_fn: Any) -> Callable[[], Awaitable[list[Violation]]]:
        async def _invoke() -> list[Violation]:
            return await checker_fn(
                parsed,
                drug_class,
                user_feedback=user_feedback,
                rag_context=rag_context,
            )

        return _invoke

    checker_tasks: list[tuple[str, str, Callable[[], Awaitable[list[Violation]]]]] = [
        (
            checker.__module__.rsplit(".", 1)[-1],
            checker.__qualname__,
            _bind_checker(checker),
        )
        for checker in ALL_CHECKERS
        if not (
            parsed.source_kind == "text"
            and checker.__module__.rsplit(".", 1)[-1] in _TEXT_SKIPPED_CHECKERS
        )
    ]
    if product_context is not None:
        async def _invoke_ohlp() -> list[Violation]:
            return await ohlp_matcher.check(
                parsed,
                drug_class,
                product_context=product_context,
                user_feedback=user_feedback,
                rag_context=rag_context,
            )

        checker_tasks.append(("ohlp_matcher", "ohlp_matcher.check", _invoke_ohlp))

    total_checkers = len(checker_tasks)
    completed_checkers = 0
    await _emit(
        on_progress,
        _event(
            "checkers",
            "started",
            f"Запуск проверки по правилам (0/{total_checkers})",
            18,
            {"completed": 0, "total": total_checkers},
        ),
    )

    async def _run_checker(
        slug: str,
        coro_factory: Callable[[], Awaitable[list[Violation]]],
    ) -> list[Violation]:
        nonlocal completed_checkers
        failed = False
        try:
            return await coro_factory()
        except Exception:
            failed = True
            raise
        finally:
            completed_checkers += 1
            done = completed_checkers
            pct = 18 + round((done / total_checkers) * 32) if total_checkers else 50
            checker_label = _CHECKER_LABELS_RU.get(slug, f"правило №{done}")
            await _emit(
                on_progress,
                _event(
                    "checkers",
                    "progress",
                    f"Проверено: {checker_label} ({done}/{total_checkers})",
                    pct,
                    {
                        "checker": slug,
                        "completed": done,
                        "total": total_checkers,
                        "failed": failed,
                    },
                ),
            )

    with _stage("checkers"):
        # return_exceptions=True so a single checker crashing (transient LLM error,
        # bad JSON, etc.) doesn't abort the whole report — partial results are
        # more useful to the reviewer than nothing. We surface which checkers
        # failed via ComplianceReport.diagnostics for the UI to warn on.
        results = await asyncio.gather(
            *(_run_checker(slug, factory) for slug, _qual, factory in checker_tasks),
            return_exceptions=True,
        )
    flat: list[Violation] = []
    failed_checkers: list[str] = []
    for (slug, qualname, _factory), res in zip(checker_tasks, results, strict=True):
        if isinstance(res, BaseException):
            logger.error("checker %s failed: %s", qualname, res)
            failed_checkers.append(slug)
        else:
            flat.extend(res)
    if failed_checkers:
        logger.info(
            "checkers stage: %d/%d failed (partial results): %s",
            len(failed_checkers),
            total_checkers,
            ", ".join(failed_checkers),
        )

    banner_geometry_metrics: BannerGeometryMetrics | None = None
    banner_contrast_unavailable = False
    if parsed.image_size is not None:
        image_bytes: bytes | None = None
        if isinstance(creative, ImageCreative) and parsed.ocr_boxes:
            try:
                image_bytes = await asyncio.to_thread(creative.image_path.read_bytes)
            except OSError as exc:
                banner_contrast_unavailable = True
                logger.warning(
                    "banner_geometry: failed to read %s: %s",
                    creative.image_path,
                    exc,
                )
        try:
            banner_geometry_metrics, geo_violations = banner_geometry.evaluate_banner_geometry(
                parsed,
                drug_class,
                image_bytes=image_bytes,
            )
            flat.extend(geo_violations)
        except Exception as exc:  # noqa: BLE001 — geometry error must not abort report
            logger.warning("banner_geometry check failed: %s", exc)
            failed_checkers.append("banner_geometry")

    await _emit(
        on_progress,
        _event(
            "checkers",
            "completed",
            f"Проверка по правилам завершена ({total_checkers}/{total_checkers})",
            50,
            {
                "completed": total_checkers,
                "total": total_checkers,
                "failed_checkers": list(failed_checkers),
            },
        ),
    )

    await _emit(
        on_progress,
        _event("aggregator", "started", "Сведение и сортировка замечаний", 50),
    )
    violations = aggregator_agent.aggregate(flat)
    await _emit(
        on_progress,
        _event(
            "aggregator",
            "completed",
            f"Найдено нарушений: {len(violations)}",
            54,
            {"violations_count": len(violations)},
        ),
    )

    # Attach FAS / approved-report precedents to CRITICAL findings. Best-effort:
    # if the matcher raises (malformed frontmatter in any one file), it logs a
    # warning per failing file and returns the violations unchanged.
    await _emit(on_progress, _event("precedents", "started", "Подбор похожих дел ФАС", 54))
    with _stage("precedents"):
        try:
            violations = enrich_with_precedents(
                violations,
                creative_text=parsed.extracted_text,
                severity_floor=Severity.CRITICAL,
            )
        except Exception as exc:  # noqa: BLE001 — precedents are non-essential
            logger.warning("precedent enrichment failed: %s — proceeding without", exc)
    await _emit(on_progress, _event("precedents", "completed", "Прецеденты обработаны", 60))

    rewrite_variants: tuple[RewriteVariant, ...] = ()
    if include_rewrite and violations:
        frames = rewrite_frames if rewrite_frames is not None else editor_agent.DEFAULT_FRAMES
        await _emit(
            on_progress,
            _event(
                "editor",
                "started",
                "Генерация вариантов переписки",
                60,
                {"frames": list(frames)},
            ),
        )
        with _stage("editor-variants"):
            variant_pairs = await editor_agent.rewrite_variants(
                parsed=parsed,
                drug_class=drug_class,
                violations=violations,
                user_feedback=user_feedback,
                frames=frames,
            )
        await _emit(
            on_progress,
            _event(
                "editor",
                "completed",
                f"Сгенерировано вариантов: {len(variant_pairs)}",
                75,
                {"variants_count": len(variant_pairs)},
            ),
        )

        # Compliance recheck + quality scoring per variant — all concurrent in one gather.
        total_vs = len(variant_pairs) * 2
        done_vs = 0
        await _emit(
            on_progress,
            _event(
                "verify_and_score",
                "started",
                "Параллельная проверка и оценка вариантов",
                75,
                {"completed": 0, "total": total_vs},
            ),
        )

        async def _tracked_recheck(
            idx: int, text: str, frame: RewriteFrame
        ) -> tuple[Violation, ...]:
            nonlocal done_vs
            try:
                return await _recheck_one_variant(
                    text=text,
                    drug_class=drug_class,
                    user_feedback=user_feedback,
                    original_violations=violations,
                    skip_erir=(parsed.source_kind == "text"),
                    skip_disclaimer=(parsed.source_kind == "text"),
                )
            finally:
                done_vs += 1
                done = done_vs
                pct = 75 + round((done / total_vs) * 23) if total_vs else 98
                frame_label = _FRAME_LABELS_RU.get(frame, f"№{idx + 1}")
                await _emit(
                    on_progress,
                    _event(
                        "verify_and_score",
                        "progress",
                        f"Перепроверка варианта {frame_label} ({done}/{total_vs})",
                        pct,
                        {
                            "task": "recheck",
                            "frame": frame,
                            "index": idx,
                            "completed": done,
                            "total": total_vs,
                        },
                    ),
                )

        async def _tracked_score(
            idx: int, text: str, frame: RewriteFrame
        ) -> RewriteScore | None:
            nonlocal done_vs
            try:
                return await _score_one_variant(
                    original=parsed.extracted_text, rewrite=text, frame=frame
                )
            finally:
                done_vs += 1
                done = done_vs
                pct = 75 + round((done / total_vs) * 23) if total_vs else 98
                frame_label = _FRAME_LABELS_RU.get(frame, f"№{idx + 1}")
                await _emit(
                    on_progress,
                    _event(
                        "verify_and_score",
                        "progress",
                        f"Оценка варианта {frame_label} ({done}/{total_vs})",
                        pct,
                        {
                            "task": "score",
                            "frame": frame,
                            "index": idx,
                            "completed": done,
                            "total": total_vs,
                        },
                    ),
                )

        with _stage("verify_and_score"):
            recheck_coros = [
                _tracked_recheck(i, text, frame)
                for i, (text, frame) in enumerate(variant_pairs)
            ]
            score_coros = [
                _tracked_score(i, text, frame)
                for i, (text, frame) in enumerate(variant_pairs)
            ]
            # Inner gathers preserve homogeneous element types while the outer
            # gather runs all recheck and scoring tasks concurrently.
            recheck_results, score_results = await asyncio.gather(
                asyncio.gather(*recheck_coros, return_exceptions=True),
                asyncio.gather(*score_coros, return_exceptions=True),
            )

        built: list[RewriteVariant] = []
        for (text, frame), recheck_res, score_res in zip(
            variant_pairs, recheck_results, score_results, strict=True
        ):
            if isinstance(recheck_res, BaseException):
                logger.warning(
                    "recheck: variant frame=%s raised — defaulting to compliance_passed=False (no recorded violations)",
                    frame,
                )
                rv: tuple[Violation, ...] = ()
                passed = False
            else:
                rv = recheck_res
                passed = len(rv) == 0
            score: RewriteScore | None
            if isinstance(score_res, BaseException):
                logger.warning(
                    "scoring: variant frame=%s raised — leaving quality_score=None",
                    frame,
                )
                score = None
            else:
                score = score_res
            built.append(
                RewriteVariant(
                    text=text,
                    frame=frame,
                    compliance_passed=passed,
                    recheck_violations=rv,
                    quality_score=score,
                )
            )
        rewrite_variants = tuple(built)
        await _emit(
            on_progress,
            _event(
                "verify_and_score",
                "completed",
                "Проверка и оценка вариантов завершены",
                98,
                {"variants_count": len(rewrite_variants)},
            ),
        )

    diagnostics: dict[str, object] = {}
    if failed_checkers:
        diagnostics["failed_checkers"] = failed_checkers
    if banner_contrast_unavailable:
        diagnostics["banner_contrast_unavailable"] = True

    report = ComplianceReport(
        creative_id=parsed.creative_id,
        source_kind=parsed.source_kind,
        drug_class=drug_class,
        extracted_text=parsed.extracted_text,
        violations=violations,
        rewrite_variants=rewrite_variants,
        # rewritten_text auto-populated by the ComplianceReport model_validator
        # from the best-scoring variant; passing None lets that logic run.
        rewritten_text=None,
        metadata=parsed.metadata,
        diagnostics=diagnostics,
        banner_geometry=banner_geometry_metrics,
    )
    await _emit(
        on_progress,
        _event(
            "done",
            "completed",
            "Анализ креатива завершён",
            100,
            {"violations_count": len(violations), "variants_count": len(rewrite_variants)},
        ),
    )
    return report


async def run_batch_compliance(
    items: list[tuple[str, bytes]],
    *,
    batch_id: str | None = None,
    include_rewrite: bool = True,
    user_feedback: list[str] | None = None,
    rewrite_frames: tuple[RewriteFrame, ...] | None = None,
    on_progress: ProgressCallback | None = None,
    product_context: ProductContext | None = None,
    retriever: HybridRetriever | None = None,
    tenant_scope: TenantScope | None = None,
) -> BatchComplianceReport:
    """Validate batch limits upfront and analyze banner images with bounded concurrency."""
    parser_agent.validate_batch_limits([len(data) for _, data in items])

    semaphore = asyncio.Semaphore(_BATCH_CONCURRENCY)

    def _stage_temp_image(suffix: str, data: bytes) -> Path:
        with tempfile.NamedTemporaryFile(
            prefix="pharma_batch_",
            suffix=suffix,
            delete=False,
        ) as tmp_file:
            tmp_file.write(data)
            return Path(tmp_file.name)

    async def _process_one(filename: str, data: bytes) -> BatchItemReport:
        image_size = _read_image_size(data)
        suffix = _safe_image_suffix(filename, data)
        tmp_path: Path | None = None
        async with semaphore:
            try:
                tmp_path = await asyncio.to_thread(_stage_temp_image, suffix, data)
                creative = ImageCreative(image_path=tmp_path, creative_id=batch_id)
                report = await run_compliance(
                    creative,
                    include_rewrite=include_rewrite,
                    user_feedback=user_feedback,
                    rewrite_frames=rewrite_frames,
                    on_progress=on_progress,
                    product_context=product_context,
                    retriever=retriever,
                    tenant_scope=tenant_scope,
                )
                return BatchItemReport(
                    filename=filename,
                    image_size=image_size,
                    report=report,
                )
            except Exception as exc:  # noqa: BLE001 — isolate per-banner failures
                logger.warning("batch compliance item %r failed: %s", filename, exc)
                return BatchItemReport(
                    filename=filename,
                    image_size=image_size,
                    report=None,
                    error=str(exc),
                )
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)

    results = await asyncio.gather(*(_process_one(name, data) for name, data in items))
    return BatchComplianceReport(batch_id=batch_id, items=tuple(results))
