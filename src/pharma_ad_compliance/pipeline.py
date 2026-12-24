"""End-to-end pipeline: Creative → parser → classifier → 6 checkers → aggregator → editor → verify+score."""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
from contextlib import contextmanager
from typing import Any

from .agents import (
    aggregator_agent,
    drug_classifier_agent,
    editor_agent,
    parser_agent,
    quality_agent,
    recheck_agent,
)
from .agents._llm import _TIMING
from .agents.rule_checkers import ALL_CHECKERS
from .case_law_matcher import enrich_with_precedents
from .schemas import (
    ComplianceReport,
    Creative,
    DrugClass,
    ParsedCreative,
    PipelineEvent,
    ProgressCallback,
    RewriteFrame,
    RewriteScore,
    RewriteVariant,
    Severity,
    Violation,
)

logger = logging.getLogger(__name__)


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
) -> ComplianceReport:
    """Run the full compliance pipeline.

    `user_feedback` — комментарии от пользователя из предыдущих итераций UI ("Доработать
    с учётом комментария"). Они подмешиваются и в чекеры, и в редактор как
    дополнительный контекст, чтобы каждая следующая итерация уточняла отчёт.

    `rewrite_frames` — какие framing-варианты переписки сгенерировать. None →
    дефолтный набор `editor_agent.DEFAULT_FRAMES` (mechanism / jtbd / benefit).

    `on_progress` — опциональный sync/async колбэк для получения `PipelineEvent`.
    Ошибки внутри колбэка перехватываются и логируются, не прерывая проверку.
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
    with _stage("classifier"):
        drug_class = await drug_classifier_agent.classify(parsed)
    await _emit(
        on_progress,
        _event(
            "classifier",
            "completed",
            f"Категория определена: {drug_class.value}",
            18,
            {"drug_class": drug_class.value},
        ),
    )

    total_checkers = len(ALL_CHECKERS)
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

    async def _run_checker(checker: Any) -> list[Violation]:
        nonlocal completed_checkers
        slug = checker.__module__.rsplit(".", 1)[-1]
        failed = False
        try:
            return await checker(parsed, drug_class, user_feedback=user_feedback)
        except Exception:
            failed = True
            raise
        finally:
            completed_checkers += 1
            done = completed_checkers
            pct = 18 + round((done / total_checkers) * 32) if total_checkers else 50
            await _emit(
                on_progress,
                _event(
                    "checkers",
                    "progress",
                    f"Завершён чекер {slug} ({done}/{total_checkers})",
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
            *(_run_checker(checker) for checker in ALL_CHECKERS),
            return_exceptions=True,
        )
    flat: list[Violation] = []
    failed_checkers: list[str] = []
    for checker, res in zip(ALL_CHECKERS, results, strict=True):
        if isinstance(res, BaseException):
            logger.error("checker %s failed: %s", checker.__qualname__, res)
            failed_checkers.append(checker.__module__.rsplit(".", 1)[-1])
        else:
            flat.extend(res)
    if failed_checkers:
        logger.info(
            "checkers stage: %d/%d failed (partial results): %s",
            len(failed_checkers),
            len(ALL_CHECKERS),
            ", ".join(failed_checkers),
        )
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
        _event("aggregator", "started", "Дедупликация и приоритизация нарушений", 50),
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
                )
            finally:
                done_vs += 1
                done = done_vs
                pct = 75 + round((done / total_vs) * 23) if total_vs else 98
                await _emit(
                    on_progress,
                    _event(
                        "verify_and_score",
                        "progress",
                        f"Перепроверка варианта {frame} ({done}/{total_vs})",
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
                await _emit(
                    on_progress,
                    _event(
                        "verify_and_score",
                        "progress",
                        f"Оценка варианта {frame} ({done}/{total_vs})",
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
