"""Unit tests for pure-Python export formatters, inline annotations, word diff, and Telegram chunks."""
from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest

from pharma_ad_compliance.renderers import (
    AnnotatedSegment,
    DiffToken,
    build_annotated_segments,
    build_word_diff,
    format_html_report,
    format_markdown_report,
    format_plain_text_report,
    format_telegram_chunks,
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


class _TelegramTagValidator(HTMLParser):
    """Verify Telegram chunks only use allowed tags and balance them cleanly."""

    ALLOWED = {"b", "i", "code", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.ALLOWED:
            self.errors.append(f"unexpected start tag <{tag}>")
        if attrs:
            self.errors.append(f"unexpected attrs on <{tag}>: {attrs}")
        self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag not in self.ALLOWED:
            self.errors.append(f"unexpected end tag </{tag}>")
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"mismatched </{tag}> with stack {self.stack}")
            return
        self.stack.pop()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.errors.append(f"unexpected self-closing tag <{tag}/>")


def _assert_valid_telegram_html(chunk: str) -> None:
    validator = _TelegramTagValidator()
    validator.feed(chunk)
    validator.close()
    assert not validator.errors, f"Telegram HTML errors: {validator.errors} in {chunk!r}"
    assert not validator.stack, f"Unclosed tags {validator.stack} in {chunk!r}"
    # No truncated HTML entity at chunk boundary or bare '&' not starting a valid entity.
    assert not re.search(r"&(?!(?:lt|gt|amp|quot|#\d+|#x[0-9a-fA-F]+);)", chunk), (
        f"Broken or unescaped '&' in Telegram chunk: {chunk!r}"
    )
    assert not re.search(r"<(b|i|code|blockquote)></\1>", chunk), (
        f"Empty tag pair in Telegram chunk: {chunk!r}"
    )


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


# ─── telegram chunks ──────────────────────────────────────────────────────────


def test_format_telegram_chunks_escapes_html_and_respects_max_len():
    long_violations = [
        _v(
            Severity.CRITICAL if i % 3 == 0 else Severity.WARNING,
            quote=f"Фрагмент #{i} <script>alert({i})</script> & <tags> " + ("очень длинный текст " * 12),
            explanation=f"Подробное объяснение #{i} <img src=x onerror=alert(1)> " + ("нарушение закона " * 10),
            suggested_fix=f"Безопасная замена #{i} <tag> " + ("формулировка " * 8),
        )
        for i in range(15)
    ]
    best_variant = RewriteVariant(
        text="Лучший compliant-текст с <tags> & примерами.",
        frame="jtbd",
        compliance_passed=True,
        quality_score=_score(90),
    )
    report = _report(
        *long_violations,
        variants=(
            RewriteVariant(
                text="Запасной вариант.",
                frame="benefit",
                compliance_passed=True,
                quality_score=_score(65),
            ),
            best_variant,
        ),
        diagnostics={"failed_checkers": ["art24_other"]},
    )

    chunks = format_telegram_chunks(report, max_len=4000)

    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk) <= 4000
        assert "<script>" not in chunk
        assert "<img" not in chunk
        assert "<tags>" not in chunk
        _assert_valid_telegram_html(chunk)

    joined = "\n\n".join(chunks)
    assert "art24_other" in joined
    assert "частич" in joined.lower()
    assert "Не соответствует" in joined
    assert "Лучший compliant-текст" in joined
    assert "90/100" in joined


def test_format_telegram_chunks_handles_oversized_single_line_without_breaking_tags():
    huge_quote = "<script>" + ("ДлинноеСловоБезПробелов" * 40) + "&<>\"'"
    report = _report(
        _v(Severity.CRITICAL, quote=huge_quote, explanation="Объяснение."),
        rewritten_text="Готовый безопасный вариант.",
    )

    chunks = format_telegram_chunks(report, max_len=160)

    assert len(chunks) > 2
    for chunk in chunks:
        assert len(chunk) <= 160
        assert "<script>" not in chunk
        _assert_valid_telegram_html(chunk)
    joined = "".join(chunks)
    assert "&amp;&lt;&gt;&quot;&#x27;" in joined


def test_format_telegram_chunks_splits_multiline_blockquote_with_balanced_tags():
    multiline_quote = "\n".join(f"Строка {i}: <tag> описание нарушения" for i in range(12))
    report = _report(
        _v(Severity.CRITICAL, quote=multiline_quote, explanation="Объяснение."),
        rewritten_text="Безопасный вариант.",
    )

    chunks = format_telegram_chunks(report, max_len=180)

    assert len(chunks) >= 3
    for chunk in chunks:
        assert len(chunk) <= 180
        assert "<tag>" not in chunk
        _assert_valid_telegram_html(chunk)
    assert "Строка 11" in "\n".join(chunks)


def test_format_telegram_chunks_empty_compliant_report():
    report = _report(extracted_text="Нейтральный текст.")
    chunks = format_telegram_chunks(report)
    assert len(chunks) == 1
    assert len(chunks[0]) <= 4000
    assert "Соответствует" in chunks[0]
    _assert_valid_telegram_html(chunks[0])


def test_format_telegram_chunks_rejects_non_positive_max_len():
    with pytest.raises(ValueError):
        format_telegram_chunks(_report(), max_len=0)
