"""Tests for batch rewrite compliance recheck agent (`agents.recheck_agent`)."""
from __future__ import annotations

from unittest.mock import AsyncMock

from pharma_ad_compliance.agents import recheck_agent
from pharma_ad_compliance.schemas import DrugClass, RuleId, Severity, Violation

_RUN_JSON_PATH = "pharma_ad_compliance.agents.recheck_agent.run_json"


def _sample_violation() -> Violation:
    return Violation(
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        severity=Severity.CRITICAL,
        quote="гарантирует полное излечение",
        explanation="Гарантия эффекта запрещена ч. 1 п. 8 ст. 24.",
        suggested_fix="способствует облегчению симптомов",
    )


async def test_recheck_rewrite_returns_residual_violations_with_valid_rule_ids(monkeypatch):
    """Mocks run_json returning known and unknown rule IDs; asserts valid Violation list."""
    raw_output = recheck_agent._RecheckOutput(
        violations=[
            recheck_agent._RawResidualViolation(
                rule_id="ART24_P3_NO_SIDE_EFFECTS",
                severity=Severity.CRITICAL,
                quote="работает без побочных эффектов",
                explanation="Запрещено ч. 1 п. 8 ст. 24.",
                suggested_fix="хорошо переносится по данным КИ",
                intent_hypothesis="Снятие тревоги о побочных действиях.",
            ),
            recheck_agent._RawResidualViolation(
                rule_id="ART24_INVENTED_SUBRULE",
                severity=Severity.WARNING,
                quote="каждому здоровому человеку",
                explanation="Неизвестный sub-rule ID должен перейти в ART24_OTHER.",
            ),
        ]
    )
    mock_run_json = AsyncMock(return_value=raw_output)
    monkeypatch.setattr(_RUN_JSON_PATH, mock_run_json)

    violations = await recheck_agent.recheck_rewrite(
        text="Препарат работает без побочных эффектов. Нужен каждому здоровому человеку.",
        drug_class=DrugClass.OTC,
        original_violations=[_sample_violation()],
    )

    assert len(violations) == 2
    assert all(isinstance(v, Violation) for v in violations)
    assert violations[0].rule_id is RuleId.ART24_P3_NO_SIDE_EFFECTS
    assert violations[0].severity is Severity.CRITICAL
    assert violations[0].quote == "работает без побочных эффектов"
    assert violations[0].intent_hypothesis == "Снятие тревоги о побочных действиях."
    assert violations[1].rule_id is RuleId.ART24_OTHER
    assert violations[1].severity is Severity.WARNING
    mock_run_json.assert_awaited_once()
    call_kwargs = mock_run_json.call_args.kwargs
    assert call_kwargs["model"] == recheck_agent.FAST_MODEL


async def test_recheck_rewrite_returns_empty_when_compliant(monkeypatch):
    """Returns empty list when the model finds no residual violations."""
    mock_run_json = AsyncMock(return_value=recheck_agent._RecheckOutput(violations=[]))
    monkeypatch.setattr(_RUN_JSON_PATH, mock_run_json)

    violations = await recheck_agent.recheck_rewrite(
        text="Способствует облегчению симптомов. Имеются противопоказания, проконсультируйтесь со специалистом.",
        drug_class=DrugClass.OTC,
        original_violations=[_sample_violation()],
    )

    assert violations == []


async def test_recheck_rewrite_skips_disclaimer_rule_for_bad_in_prompt(monkeypatch):
    """Prompt includes drug_class, original violation summary, and skips disclaimer for BAD."""
    mock_run_json = AsyncMock(
        return_value=recheck_agent._RecheckOutput(
            violations=[
                recheck_agent._RawResidualViolation(
                    rule_id="ART24_P5_MANDATORY_DISCLAIMER",
                    severity=Severity.CRITICAL,
                    quote=None,
                    explanation="Нет дисклеймера.",
                )
            ]
        )
    )
    monkeypatch.setattr(_RUN_JSON_PATH, mock_run_json)

    orig = _sample_violation()
    violations = await recheck_agent.recheck_rewrite(
        text="БАД для поддержки иммунитета.",
        drug_class=DrugClass.BAD,
        original_violations=[orig],
        user_feedback=["Сохранить мягкий тон"],
    )

    assert violations == []
    call_kwargs = mock_run_json.call_args.kwargs
    prompt = call_kwargs["prompt"]
    system_prompt = call_kwargs["system_prompt"]
    assert DrugClass.BAD.value in prompt
    assert orig.rule_id.value in prompt
    assert orig.quote is not None and orig.quote in prompt
    assert "Сохранить мягкий тон" in prompt
    assert "ART24_P5_MANDATORY_DISCLAIMER" in prompt
    assert "НЕ требуется" in prompt or "пропускай" in prompt.lower()
    assert "24" in system_prompt
