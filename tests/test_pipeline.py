"""Tests for pipeline optimization: batch recheck, parallel verify+score, and progress events."""
from __future__ import annotations

import asyncio

from pharma_ad_compliance import pipeline as pipeline_mod
from pharma_ad_compliance.schemas import (
    DrugClass,
    ParsedCreative,
    RewriteScore,
    RuleId,
    Severity,
    TextCreative,
    Violation,
)
from pharma_ad_compliance.schemas.events import PipelineEvent


def _parsed(text: str = "Оригинальный креатив") -> ParsedCreative:
    return ParsedCreative(source_kind="text", extracted_text=text)


def _violation(quote: str = "гарантирует результат") -> Violation:
    return Violation(
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        severity=Severity.CRITICAL,
        quote=quote,
        explanation="Гарантия эффекта запрещена ч. 1 п. 8 ст. 24.",
        suggested_fix="способствует улучшению состояния",
    )


def _score(total: int = 80) -> RewriteScore:
    base, rem = divmod(total, 5)
    breakdown = {
        "concreteness": base + (1 if rem > 0 else 0),
        "mechanism": base + (1 if rem > 1 else 0),
        "jtbd": base + (1 if rem > 2 else 0),
        "voice_and_structure": base + (1 if rem > 3 else 0),
        "register": base,
    }
    return RewriteScore(
        total=sum(breakdown.values()),
        breakdown=breakdown,
        notes="ok",
    )


def _install_base_stubs(monkeypatch, *, checkers=None, variants=None) -> None:
    async def fake_parse(_creative):
        return _parsed("Оригинальный креатив")

    async def fake_classify(_parsed_arg):
        return DrugClass.OTC

    async def fake_rewrite_variants(*, frames, **_kwargs):
        if variants is not None:
            return variants
        return [(f"{frame.upper()} rewrite", frame) for frame in frames]

    if checkers is None:
        async def fake_checker(_parsed_arg, _drug_class, **_kwargs):
            return [_violation()]

        checkers = (fake_checker,)

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse)
    monkeypatch.setattr(pipeline_mod.drug_classifier_agent, "classify", fake_classify)
    monkeypatch.setattr(pipeline_mod, "ALL_CHECKERS", checkers)
    monkeypatch.setattr(pipeline_mod.editor_agent, "rewrite_variants", fake_rewrite_variants)


async def test_run_compliance_runs_recheck_and_scoring_concurrently(monkeypatch):
    """Both recheck_rewrite and score_rewrite must start before either finishes."""
    _install_base_stubs(monkeypatch, variants=[("MECHANISM rewrite", "mechanism")])

    recheck_started = asyncio.Event()
    score_started = asyncio.Event()

    async def barrier_recheck(**_kwargs):
        recheck_started.set()
        await asyncio.wait_for(score_started.wait(), timeout=2.0)
        return []

    async def barrier_score(**_kwargs):
        score_started.set()
        await asyncio.wait_for(recheck_started.wait(), timeout=2.0)
        return _score(85)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", barrier_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", barrier_score)

    report = await pipeline_mod.run_compliance(TextCreative(text="Тест"))
    assert len(report.rewrite_variants) == 1
    assert report.rewrite_variants[0].compliance_passed is True
    assert report.rewrite_variants[0].quality_score is not None
    assert report.rewrite_variants[0].quality_score.total == 85


async def test_run_compliance_uses_batch_recheck_by_default_and_strict_mode_when_env_set(
    monkeypatch,
):
    """Default calls batch recheck once per variant; PHARMA_AD_STRICT_RECHECK=1 uses ALL_CHECKERS."""
    checker_calls: list[str] = []

    def _make_checker(name: str):
        async def _checker(parsed_arg, _drug_class, **_kwargs):
            checker_calls.append(f"{name}:{parsed_arg.extracted_text}")
            if parsed_arg.extracted_text == "Оригинальный креатив" and name == "c0":
                return [_violation()]
            return []

        _checker.__module__ = f"pharma_ad_compliance.agents.rule_checkers.{name}"
        _checker.__qualname__ = f"{name}.check"
        return _checker

    six_checkers = tuple(_make_checker(f"c{i}") for i in range(6))
    _install_base_stubs(monkeypatch, checkers=six_checkers)

    batch_calls = 0

    async def fake_batch_recheck(**_kwargs):
        nonlocal batch_calls
        batch_calls += 1
        return []

    async def fake_score(**_kwargs):
        return _score(75)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", fake_batch_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", fake_score)

    # Default mode: 6 initial checker calls + 3 batch recheck calls (not 18).
    monkeypatch.delenv("PHARMA_AD_STRICT_RECHECK", raising=False)
    await pipeline_mod.run_compliance(TextCreative(text="Тест"))
    assert batch_calls == 3
    assert len(checker_calls) == 6

    # Strict mode: 0 batch recheck calls + 6 initial + 18 recheck checker calls.
    batch_calls = 0
    checker_calls.clear()
    monkeypatch.setenv("PHARMA_AD_STRICT_RECHECK", "1")
    await pipeline_mod.run_compliance(TextCreative(text="Тест"))
    assert batch_calls == 0
    assert len(checker_calls) == 6 + 3 * 6


async def test_run_compliance_emits_ordered_progress_events(monkeypatch):
    """on_progress receives monotonic progress_pct ending at done/100 with per-checker updates."""
    def _make_checker(name: str):
        async def _checker(_parsed_arg, _drug_class, **_kwargs):
            return [_violation()] if name == "c0" else []

        _checker.__module__ = f"pharma_ad_compliance.agents.rule_checkers.{name}"
        _checker.__qualname__ = f"{name}.check"
        return _checker

    _install_base_stubs(
        monkeypatch,
        checkers=tuple(_make_checker(f"c{i}") for i in range(6)),
    )

    async def fake_recheck(**_kwargs):
        return []

    async def fake_score(**_kwargs):
        return _score(80)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", fake_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", fake_score)

    events: list[PipelineEvent] = []

    async def collect(event: PipelineEvent) -> None:
        events.append(event)

    await pipeline_mod.run_compliance(TextCreative(text="Тест"), on_progress=collect)

    assert len(events) > 0
    assert all(isinstance(e, PipelineEvent) for e in events)
    pcts = [e.progress_pct for e in events]
    assert pcts == sorted(pcts)
    assert pcts[0] >= 0
    assert events[-1].stage == "done"
    assert events[-1].status == "completed"
    assert events[-1].progress_pct == 100

    checker_progress = [
        e for e in events if e.stage == "checkers" and e.status == "progress"
    ]
    assert len(checker_progress) == 6
    assert [e.detail["completed"] for e in checker_progress] == [1, 2, 3, 4, 5, 6]
    assert all(e.detail["total"] == 6 for e in checker_progress)

    vs_events = [e for e in events if e.stage == "verify_and_score"]
    assert any(e.status == "progress" for e in vs_events)
    assert any(e.status == "completed" for e in vs_events)


async def test_run_compliance_tolerates_failing_checker_and_failing_progress_callback(
    monkeypatch,
):
    """Raising on_progress and a raising checker must not abort run_compliance."""
    async def good_checker(_parsed_arg, _drug_class, **_kwargs):
        return [_violation()]

    good_checker.__module__ = "pharma_ad_compliance.agents.rule_checkers.art24_p3_no_side_effects"
    good_checker.__qualname__ = "art24_p3_no_side_effects.check"

    async def bad_checker(_parsed_arg, _drug_class, **_kwargs):
        raise RuntimeError("boom checker")

    bad_checker.__module__ = "pharma_ad_compliance.agents.rule_checkers.art24_p1_minors"
    bad_checker.__qualname__ = "art24_p1_minors.check"

    _install_base_stubs(monkeypatch, checkers=(good_checker, bad_checker))

    async def fake_recheck(**_kwargs):
        return []

    async def fake_score(**_kwargs):
        return _score(90)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", fake_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", fake_score)

    def broken_callback(_event: PipelineEvent) -> None:
        raise RuntimeError("ui socket closed")

    report = await pipeline_mod.run_compliance(
        TextCreative(text="Тест"),
        on_progress=broken_callback,
    )

    assert len(report.violations) == 1
    assert report.diagnostics["failed_checkers"] == ["art24_p1_minors"]
    assert len(report.rewrite_variants) == 3
    assert all(v.compliance_passed for v in report.rewrite_variants)
