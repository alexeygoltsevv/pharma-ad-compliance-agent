"""Unit tests for pure-Python export formatters, inline annotations, and word diff."""
from __future__ import annotations

from pharma_ad_compliance.renderers import (
    AnnotatedSegment,
    DiffToken,
    build_annotated_segments,
    build_word_diff,
    export,
    format_html_report,
    format_markdown_report,
    format_plain_text_report,
)
from pharma_ad_compliance.schemas import (
    CaseRef,
    ComplianceReport,
    DrugClass,
    RewriteScore,
    RewriteVariant,
    RuleId,
    Severity,
    Violation,
)

# ─── helpers ──────────────────────────────────────────────────────────────────


def _score(total: int, notes: str = "Хорошая конкретика.") -> RewriteScore:
    keys = ["concreteness", "jtbd", "mechanism", "register", "voice_and_structure"]
    per = total // 5
    breakdown = dict.fromkeys(keys, per)
    breakdown["voice_and_structure"] = per + (total - per * 5)
    return RewriteScore(total=total, breakdown=breakdown, notes=notes)


def _v(
    severity: Severity = Severity.CRITICAL,
    rule_id: RuleId = RuleId.ART24_P3_NO_SIDE_EFFECTS,
    quote: str | None = "полностью безопасен",
    explanation: str = "Гарантия безопасности запрещена.",
    suggested_fix: str | None = "хорошо переносится по данным КИ",
    intent: str | None = "Снять страх побочных эффектов.",
    precedents: tuple[CaseRef, ...] = (),
) -> Violation:
    return Violation(
        rule_id=rule_id,
        severity=severity,
        quote=quote,
        explanation=explanation,
        suggested_fix=suggested_fix,
        intent_hypothesis=intent,
        precedents=precedents,
    )


def _report(
    *violations: Violation,
    extracted_text: str = "Препарат полностью безопасен для детей.",
    variants: tuple[RewriteVariant, ...] = (),
    rewritten_text: str | None = None,
    diagnostics: dict[str, object] | None = None,
) -> ComplianceReport:
    return ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text=extracted_text,
        violations=list(violations),
        rewrite_variants=variants,
        rewritten_text=rewritten_text,
        diagnostics=diagnostics or {},
    )


# ─── export surface ───────────────────────────────────────────────────────────


def test_telegram_formatter_removed():
    assert not hasattr(export, "format_telegram_chunks")


# ─── build_annotated_segments ─────────────────────────────────────────────────


def test_build_annotated_segments_highlights_quotes_and_preserves_full_text():
    text = "Новый препарат   ПОЛНОСТЬЮ\nбезопасен! Спросите у врача."
    violations = [
        _v(Severity.CRITICAL, quote=None, rule_id=RuleId.ART24_P5_MANDATORY_DISCLAIMER),
        _v(Severity.CRITICAL, quote="полностью безопасен", rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS),
    ]

    segments = build_annotated_segments(text, violations)

    assert all(isinstance(s, AnnotatedSegment) for s in segments)
    assert "".join(s.text for s in segments) == text
    highlighted = [s for s in segments if s.severity is not None]
    assert len(highlighted) == 1
    assert highlighted[0].text == "ПОЛНОСТЬЮ\nбезопасен"
    assert highlighted[0].severity == Severity.CRITICAL
    assert highlighted[0].violation_index == 1
    assert highlighted[0].rule_id == RuleId.ART24_P3_NO_SIDE_EFFECTS.value


def test_build_annotated_segments_resolves_overlapping_quotes_by_highest_severity():
    text = "Гарантия: препарат полностью безопасен всегда."
    violations = [
        _v(
            Severity.WARNING,
            rule_id=RuleId.ART24_OTHER,
            quote="препарат полностью безопасен",
        ),
        _v(
            Severity.CRITICAL,
            rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
            quote="полностью безопасен",
        ),
    ]

    segments = build_annotated_segments(text, violations)

    assert "".join(s.text for s in segments) == text
    by_text = {s.text: s for s in segments if s.severity is not None}
    assert by_text["препарат "].severity == Severity.WARNING
    assert by_text["препарат "].violation_index == 0
    assert by_text["полностью безопасен"].severity == Severity.CRITICAL
    assert by_text["полностью безопасен"].violation_index == 1


def test_build_annotated_segments_handles_repeated_quotes_and_regex_chars():
    text = "100% (эффект) и снова 100% (эффект)!"
    violations = [_v(Severity.CRITICAL, quote="100% (эффект)")]

    segments = build_annotated_segments(text, violations)

    assert "".join(s.text for s in segments) == text
    highlighted = [s for s in segments if s.severity == Severity.CRITICAL]
    assert [s.text for s in highlighted] == ["100% (эффект)", "100% (эффект)"]


def test_build_annotated_segments_empty_and_no_matches():
    assert build_annotated_segments("", [_v()]) == []
    text = "Обычный текст без нарушений."
    segments = build_annotated_segments(text, [_v(quote="несуществующая фраза"), _v(quote="   ")])
    assert segments == [
        AnnotatedSegment(text=text, severity=None, violation_index=None, rule_id=None)
    ]


# ─── build_word_diff ──────────────────────────────────────────────────────────


def test_build_word_diff_identifies_deletions_and_insertions():
    original = "Препарат полностью безопасен."
    rewritten = "Препарат хорошо переносится."

    tokens = build_word_diff(original, rewritten)

    assert all(isinstance(t, DiffToken) for t in tokens)
    assert "".join(t.text for t in tokens if t.op in ("equal", "delete")) == original
    assert "".join(t.text for t in tokens if t.op in ("equal", "insert")) == rewritten
    ops = {t.op for t in tokens}
    assert ops == {"equal", "delete", "insert"}
    deleted = "".join(t.text for t in tokens if t.op == "delete")
    inserted = "".join(t.text for t in tokens if t.op == "insert")
    assert "полностью" in deleted
    assert "безопасен." in deleted
    assert "хорошо" in inserted
    assert "переносится." in inserted


def test_build_word_diff_empty_and_identical():
    assert build_word_diff("", "") == []
    assert build_word_diff("Привет мир", "Привет мир") == [
        DiffToken(op="equal", text="Привет мир")
    ]
    tokens = build_word_diff("", "Новый текст")
    assert tokens == [DiffToken(op="insert", text="Новый текст")]


# ─── plain-text and markdown reports ──────────────────────────────────────────


def test_format_plain_text_and_markdown_include_diagnostics_warning():
    case_ref = CaseRef(
        case_id="kanefron-2020",
        date="2020-06-15",
        party="Канефрон Н",
        fine_rub=200_000,
        source="fas",
        url="https://fas.gov.ru/case/123",
        short_quote="Гарантия безопасности",
    )
    variant_low = RewriteVariant(
        text="Вариант benefit",
        frame="benefit",
        compliance_passed=True,
        quality_score=_score(62),
    )
    variant_best = RewriteVariant(
        text="Вариант mechanism",
        frame="mechanism",
        compliance_passed=True,
        quality_score=_score(85, notes="Чёткий механизм действия."),
    )
    report = _report(
        _v(Severity.WARNING, quote="риск", intent="Подчеркнуть скорость."),
        _v(Severity.CRITICAL, quote="полностью безопасен", precedents=(case_ref,)),
        variants=(variant_low, variant_best),
        diagnostics={"failed_checkers": ["art24_other"]},
    )
    feedback = ["Сделайте формулировку мягче."]

    plain = format_plain_text_report(report, feedback=feedback)
    md = format_markdown_report(report, feedback=feedback)

    for out in (plain, md):
        assert "art24_other" in out
        assert "частич" in out.lower()
        assert "Канефрон Н" in out
        assert "200 000 ₽" in out
        assert "Снять страх побочных эффектов." in out
        assert "Вариант mechanism" in out
        assert "Вариант benefit" in out
        assert "85/100" in out
        assert "62/100" in out
        assert "Сделайте формулировку мягче." in out
        # CRITICAL sorted ahead of WARNING
        assert out.index("полностью безопасен") < out.index("риск")


# ─── html report ──────────────────────────────────────────────────────────────


def test_format_html_report_escapes_xss_in_quotes_and_feedback():
    xss = "<script>alert(1)</script>"
    bad_ref = CaseRef(
        case_id="xss-case",
        date="2025-01-01",
        party=f"Бренд {xss}",
        source="fas",
        url="javascript:alert(1)",
        short_quote=xss,
    )
    report = _report(
        _v(
            Severity.CRITICAL,
            quote=xss,
            explanation=f"Нарушение: {xss}",
            suggested_fix=f"Замена: {xss}",
            intent=f"Замысел: {xss}",
            precedents=(bad_ref,),
        ),
        extracted_text=f"Текст рекламы {xss}",
        variants=(
            RewriteVariant(
                text=f"Переписано {xss}",
                frame="mechanism",
                compliance_passed=True,
                quality_score=_score(78, notes=xss),
            ),
        ),
        diagnostics={"failed_checkers": [f"art24_other_{xss}"]},
    )

    html = format_html_report(report, feedback=[f"Комментарий {xss}"])

    assert html.startswith("<!DOCTYPE html>")
    assert "<script>" not in html
    assert "javascript:alert(1)" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "art24_other_" in html
    assert "частич" in html.lower()
    assert "</html>" in html


def test_exports_omit_fz38_for_brand_stopword_and_cite_art25_for_bad_disclaimer():
    report = ComplianceReport(
        source_kind="image",
        drug_class=DrugClass.BAD,
        extracted_text="БАД чудо-средство.",
        violations=[
            _v(
                Severity.WARNING,
                rule_id=RuleId.BRAND_STOPWORD,
                quote="чудо-средство",
                explanation="Запрещено редполитикой бренда.",
            ),
            _v(
                Severity.CRITICAL,
                rule_id=RuleId.ART24_DISCLAIMER_AREA,
                quote="БАД. Не является лекарственным средством.",
                explanation="Площадь дисклеймера меньше нормы для БАД.",
            ),
        ],
    )
    for out in (
        format_plain_text_report(report),
        format_markdown_report(report),
        format_html_report(report),
    ):
        assert "редполитика бренда (MLR) ФЗ-38" not in out
        assert "редполитика бренда (MLR)" in out
        assert "ст. 25 ч. 1.1 (площадь ≥ 10%) ФЗ-38" in out
        assert "ст. 24 ч. 7 (площадь ≥ 5%)" not in out



