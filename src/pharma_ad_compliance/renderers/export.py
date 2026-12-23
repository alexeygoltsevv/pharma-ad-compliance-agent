"""Pure-Python export formatters, inline annotations, word diff, and Telegram chunks.

UI-framework-free helpers consumed by the service layer, FastAPI server / Web UI,
CLI, and Telegram bot. All dynamic content in HTML and Telegram outputs is escaped
with ``html.escape(..., quote=True)``.
"""
from __future__ import annotations

import difflib
import re
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict

from pharma_ad_compliance.schemas import (
    CaseRef,
    ComplianceReport,
    RewriteVariant,
    Severity,
    Violation,
)

from ._shared import (
    DRUG_CLASS_LABELS,
    FRAME_LABELS,
    RULE_ARTICLE_REFS,
    RULE_LABELS,
    format_precedent_full,
    format_precedents_line,
    format_severity_badge,
    score_badge,
    severity_emoji,
    sort_violations_by_priority,
    summary_counts,
)

_WORD_DIFF_TOKEN_RE = re.compile(r"\S+|\s+")
_TG_TOKEN_RE = re.compile(
    r"(</?(?:b|i|code|blockquote)>|&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);|[^\n<&]+|[<&])"
)
_TG_OPEN_TAG_RE = re.compile(r"^<(b|i|code|blockquote)>$")
_TG_CLOSE_TAG_RE = re.compile(r"^</(b|i|code|blockquote)>$")
_EMPTY_TG_TAG_RE = re.compile(r"<(b|i|code|blockquote)></\1>")
_ALLOWED_URL_SCHEMES = ("https://", "http://")

_SEVERITY_CSS_CLASS: dict[Severity, str] = {
    Severity.CRITICAL: "sev-critical",
    Severity.WARNING: "sev-warning",
    Severity.RECOMMENDATION: "sev-recommendation",
}


class AnnotatedSegment(BaseModel):
    """Contiguous slice of extracted creative text with optional violation tag."""

    model_config = ConfigDict(frozen=True)

    text: str
    severity: Severity | None = None
    violation_index: int | None = None
    rule_id: str | None = None


class DiffToken(BaseModel):
    """Coalesced token produced by ``build_word_diff``."""

    model_config = ConfigDict(frozen=True)

    op: Literal["equal", "delete", "insert"]
    text: str


# ─── Annotation & diff helpers ────────────────────────────────────────────────


def build_annotated_segments(text: str, violations: list[Violation]) -> list[AnnotatedSegment]:
    """Split ``text`` into contiguous segments tagged with the highest-severity violation.

    ``violation_index`` always refers to the violation's index in the input
    ``violations`` list. Concatenating ``seg.text`` across the returned list
    reproduces ``text`` verbatim.
    """
    if not text:
        return []

    owners: list[int | None] = [None] * len(text)
    candidates = [
        (idx, v)
        for idx, v in enumerate(violations)
        if v.quote is not None and v.quote.strip()
    ]
    # Highest severity claims overlapping characters first; earlier index breaks ties.
    candidates.sort(key=lambda item: (item[1].severity.rank, item[0]))

    for idx, v in candidates:
        assert v.quote is not None
        parts = v.quote.strip().split()
        pattern = re.compile(r"\s+".join(re.escape(part) for part in parts), re.IGNORECASE)
        for match in pattern.finditer(text):
            for pos in range(match.start(), match.end()):
                if owners[pos] is None:
                    owners[pos] = idx

    segments: list[AnnotatedSegment] = []
    start = 0
    current_owner = owners[0]
    for pos in range(1, len(text)):
        if owners[pos] != current_owner:
            segments.append(_make_segment(text[start:pos], current_owner, violations))
            start = pos
            current_owner = owners[pos]
    segments.append(_make_segment(text[start:], current_owner, violations))
    return segments


def _make_segment(
    chunk: str,
    owner: int | None,
    violations: list[Violation],
) -> AnnotatedSegment:
    if owner is None:
        return AnnotatedSegment(text=chunk, severity=None, violation_index=None, rule_id=None)
    violation = violations[owner]
    return AnnotatedSegment(
        text=chunk,
        severity=violation.severity,
        violation_index=owner,
        rule_id=violation.rule_id.value,
    )


def build_word_diff(original: str, rewritten: str) -> list[DiffToken]:
    """Compute a whitespace-preserving word diff between ``original`` and ``rewritten``."""
    orig_tokens = _WORD_DIFF_TOKEN_RE.findall(original)
    new_tokens = _WORD_DIFF_TOKEN_RE.findall(rewritten)
    matcher = difflib.SequenceMatcher(None, orig_tokens, new_tokens, autojunk=False)

    out: list[DiffToken] = []

    def push(op: Literal["equal", "delete", "insert"], chunk: str) -> None:
        if not chunk:
            return
        if out and out[-1].op == op:
            out[-1] = DiffToken(op=op, text=out[-1].text + chunk)
        else:
            out.append(DiffToken(op=op, text=chunk))

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            push("equal", "".join(orig_tokens[i1:i2]))
        elif tag == "delete":
            push("delete", "".join(orig_tokens[i1:i2]))
        elif tag == "insert":
            push("insert", "".join(new_tokens[j1:j2]))
        elif tag == "replace":
            push("delete", "".join(orig_tokens[i1:i2]))
            push("insert", "".join(new_tokens[j1:j2]))
    return out


# ─── Shared report helpers ────────────────────────────────────────────────────


def _failed_checkers(report: ComplianceReport) -> list[str]:
    raw = report.diagnostics.get("failed_checkers")
    if isinstance(raw, list | tuple):
        return [str(item) for item in raw if str(item).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _drug_class_label(report: ComplianceReport) -> str:
    return DRUG_CLASS_LABELS.get(report.drug_class.value, report.drug_class.value)


def _rule_label(v: Violation) -> str:
    return RULE_LABELS.get(v.rule_id.value, v.rule_id.value)


def _rule_article_ref(v: Violation) -> str:
    return RULE_ARTICLE_REFS.get(v.rule_id.value, "")


def _verdict_text(report: ComplianceReport) -> str:
    counts = summary_counts(report)
    if report.is_compliant and not report.violations:
        return "Соответствует ст. 24 ФЗ-38 (нарушений не выявлено)"
    if report.is_compliant:
        return "Критических нарушений нет (есть предупреждения / рекомендации)"
    return f"Не соответствует ст. 24 ФЗ-38 (критичных нарушений: {counts['CRITICAL']})"


def _best_rewrite_variant(report: ComplianceReport) -> RewriteVariant | None:
    if not report.rewrite_variants:
        return None
    return max(
        enumerate(report.rewrite_variants),
        key=lambda iv: (
            1 if iv[1].compliance_passed else 0,
            iv[1].quality_score.total if iv[1].quality_score else -1,
            -iv[0],
        ),
    )[1]


def _format_fine_rub(fine_rub: int) -> str:
    return f"{fine_rub:,}".replace(",", " ") + " ₽"


def _format_precedent_plain(ref: CaseRef) -> str:
    parts = [ref.party]
    if ref.date:
        parts.append(ref.date)
    if ref.fine_rub:
        parts.append(f"штраф {_format_fine_rub(ref.fine_rub)}")
    if ref.short_quote:
        parts.append(f"«{ref.short_quote}»")
    line = " · ".join(parts)
    if ref.url:
        line += f" ({ref.url})"
    return line


def _variant_status_text(variant: RewriteVariant) -> str:
    if variant.compliance_passed:
        return "✅ Прошёл compliance-проверку"
    return f"⚠️ Остаточных нарушений: {len(variant.recheck_violations)}"


def _safe_http_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = url.strip()
    if cleaned.lower().startswith(_ALLOWED_URL_SCHEMES):
        return cleaned
    return None


def _esc(text: str) -> str:
    return escape(text, quote=True)


def _esc_multiline(text: str) -> str:
    return _esc(text).replace("\r\n", "\n").replace("\n", "<br>")


# ─── Plain-text formatter ─────────────────────────────────────────────────────


def format_plain_text_report(
    report: ComplianceReport,
    feedback: list[str] | None = None,
) -> str:
    """Format a ``ComplianceReport`` as plain UTF-8 text suitable for clipboard or email."""
    fb_list = feedback or []
    counts = summary_counts(report)
    sorted_violations = sort_violations_by_priority(report)
    failed = _failed_checkers(report)

    out: list[str] = [
        "ОТЧЁТ О КОМПЛАЕНС-ПРОВЕРКЕ",
        "=" * 60,
        f"Категория препарата: {_drug_class_label(report)}",
        (
            f"Нарушений найдено: {len(report.violations)} "
            f"(критичных: {counts['CRITICAL']}, "
            f"предупреждений: {counts['WARNING']}, "
            f"рекомендаций: {counts['RECOMMENDATION']})"
        ),
        f"Соответствует ст. 24 ФЗ-38: {'Да' if report.is_compliant else 'Нет'}",
        f"Вердикт: {_verdict_text(report)}",
    ]
    if fb_list:
        out.append(f"Итераций с комментариями: {len(fb_list)}")
    out.append("")

    if failed:
        out.extend(
            [
                "⚠️ ЧАСТИЧНЫЙ РЕЗУЛЬТАТ",
                "-" * 60,
                f"Не удалось выполнить чекеры: {', '.join(failed)}. Повторите проверку для полноты.",
                "",
            ]
        )

    if sorted_violations:
        out.extend(["НАЙДЕННЫЕ НАРУШЕНИЯ", "-" * 60])
        for i, v in enumerate(sorted_violations, 1):
            out.append(f"{i}. [{v.severity.value}] {_rule_label(v)}")
            art_ref = _rule_article_ref(v)
            if art_ref:
                out.append(f"   Источник: {art_ref} ФЗ-38")
            if v.quote:
                out.append(f"   Цитата: «{v.quote}»")
            out.append(f"   Почему: {v.explanation}")
            if v.intent_hypothesis:
                out.append(f"   Замысел бренда: {v.intent_hypothesis}")
            if v.suggested_fix:
                out.append(f"   Как исправить: {v.suggested_fix}")
            if v.precedents:
                prec_line = format_precedents_line(v)
                if prec_line:
                    out.append(f"   {prec_line}")
                for ref in v.precedents:
                    out.append(f"   - {_format_precedent_plain(ref)}")
            out.append("")

    if report.rewrite_variants:
        out.extend(["COMPLIANT-ПЕРЕПИСАННЫЕ ВАРИАНТЫ", "-" * 60])
        for i, variant in enumerate(report.rewrite_variants, 1):
            frame_label = FRAME_LABELS.get(variant.frame, variant.frame)
            out.append(f"{i}. {frame_label} · {score_badge(variant.quality_score)}")
            out.append(f"   Статус: {_variant_status_text(variant)}")
            if variant.quality_score is not None:
                breakdown = " · ".join(
                    f"{k}: {val}/20" for k, val in variant.quality_score.breakdown.items()
                )
                out.append(f"   Разбивка: {breakdown}")
                if variant.quality_score.notes:
                    out.append(f"   Комментарий: {variant.quality_score.notes}")
            out.append(variant.text)
            out.append("")
    elif report.rewritten_text:
        out.extend(["COMPLIANT-ПЕРЕПИСАННЫЙ ВАРИАНТ", "-" * 60, report.rewritten_text, ""])

    fixes = [v for v in sorted_violations if v.suggested_fix]
    if fixes:
        out.extend(["ТОЧЕЧНЫЕ ПРАВКИ (БЫЛО / СТАЛО)", "-" * 60])
        for i, v in enumerate(fixes, 1):
            original = v.quote or "(отсутствует в креативе)"
            out.append(f"{i}. Было: «{original}»")
            out.append(f"   Стало: {v.suggested_fix}")
            out.append("")

    if fb_list:
        out.extend(["КОММЕНТАРИИ ПОЛЬЗОВАТЕЛЯ", "-" * 60])
        for i, fb in enumerate(fb_list, 1):
            out.append(f"{i}. {fb}")

    return "\n".join(out).rstrip()


# ─── Markdown formatter ───────────────────────────────────────────────────────


def format_markdown_report(
    report: ComplianceReport,
    feedback: list[str] | None = None,
) -> str:
    """Format a ``ComplianceReport`` as GitHub-flavored Markdown."""
    fb_list = feedback or []
    counts = summary_counts(report)
    sorted_violations = sort_violations_by_priority(report)
    failed = _failed_checkers(report)

    out: list[str] = [
        "# Отчёт о комплаенс-проверке",
        "",
        f"- **Категория препарата:** {_drug_class_label(report)}",
        (
            f"- **Нарушений найдено:** {len(report.violations)} "
            f"(🔴 {counts['CRITICAL']} · 🟡 {counts['WARNING']} · 🔵 {counts['RECOMMENDATION']})"
        ),
        f"- **Соответствует ст. 24 ФЗ-38:** {'Да' if report.is_compliant else 'Нет'}",
        f"- **Вердикт:** {_verdict_text(report)}",
    ]
    if fb_list:
        out.append(f"- **Итераций с комментариями:** {len(fb_list)}")
    out.append("")

    if failed:
        checkers_md = ", ".join(f"`{name}`" for name in failed)
        out.extend(
            [
                f"> ⚠️ **Частичный результат:** не удалось выполнить чекеры: {checkers_md}. Повторите проверку для полноты.",
                "",
            ]
        )

    out.append("## Найденные нарушения")
    out.append("")
    if not sorted_violations:
        out.extend(["Нарушений по ст. 24 ФЗ-38 не выявлено.", ""])
    else:
        for i, v in enumerate(sorted_violations, 1):
            art_ref = _rule_article_ref(v)
            ref_suffix = f" ({art_ref} ФЗ-38)" if art_ref else ""
            out.append(
                f"### {i}. {format_severity_badge(v.severity)} — {_rule_label(v)}{ref_suffix}"
            )
            out.append("")
            if v.quote:
                quoted = "\n> ".join(v.quote.splitlines() or [v.quote])
                out.extend([f"> «{quoted}»", ""])
            out.append(f"- **Почему:** {v.explanation}")
            if v.intent_hypothesis:
                out.append(f"- **Замысел бренда:** {v.intent_hypothesis}")
            if v.suggested_fix:
                out.append(f"- **Как исправить:** {v.suggested_fix}")
            if v.precedents:
                out.append("- **Прецеденты ФАС:**")
                for ref in v.precedents:
                    out.append(f"  - {format_precedent_full(ref)}")
            out.append("")

    if report.rewrite_variants or report.rewritten_text:
        out.extend(["## Compliant-переписанные варианты", ""])
        if report.rewrite_variants:
            for variant in report.rewrite_variants:
                frame_label = FRAME_LABELS.get(variant.frame, variant.frame)
                out.append(f"### {frame_label} · {score_badge(variant.quality_score)}")
                out.append("")
                out.append(f"- **Статус:** {_variant_status_text(variant)}")
                if variant.quality_score is not None:
                    breakdown = " · ".join(
                        f"{k}: {val}/20" for k, val in variant.quality_score.breakdown.items()
                    )
                    out.append(f"- **Оценка по критериям:** {breakdown}")
                    if variant.quality_score.notes:
                        out.append(f"- **Комментарий:** {variant.quality_score.notes}")
                out.extend(["", variant.text, ""])
        elif report.rewritten_text:
            out.extend([report.rewritten_text, ""])

    if fb_list:
        out.extend(["## Комментарии пользователя", ""])
        for i, fb in enumerate(fb_list, 1):
            out.append(f"{i}. {fb}")
        out.append("")

    return "\n".join(out).rstrip()


# ─── HTML formatter ───────────────────────────────────────────────────────────


def format_html_report(
    report: ComplianceReport,
    feedback: list[str] | None = None,
) -> str:
    """Format a ``ComplianceReport`` as a self-contained, XSS-safe HTML document."""
    fb_list = feedback or []
    counts = summary_counts(report)
    sorted_violations = sort_violations_by_priority(report)
    failed = _failed_checkers(report)

    warning_html = ""
    if failed:
        checkers_html = ", ".join(f"<code>{_esc(name)}</code>" for name in failed)
        warning_html = (
            '<div class="alert alert-warning">'
            "<strong>⚠️ Частичный результат:</strong> "
            f"не удалось выполнить чекеры: {checkers_html}. "
            "Повторите проверку для полноты."
            "</div>"
        )

    annotated_html = _render_annotated_html(report.extracted_text, sorted_violations)

    if not sorted_violations:
        violations_html = '<p class="muted">Нарушений по ст. 24 ФЗ-38 не выявлено.</p>'
    else:
        cards: list[str] = []
        for i, v in enumerate(sorted_violations, 1):
            sev_class = _SEVERITY_CSS_CLASS[v.severity]
            art_ref = _rule_article_ref(v)
            art_html = f' <span class="muted">· {_esc(art_ref)} ФЗ-38</span>' if art_ref else ""
            parts = [
                '<article class="violation-card">',
                (
                    f'<div class="violation-head">'
                    f'<span class="badge {sev_class}">{_esc(format_severity_badge(v.severity))}</span> '
                    f"<strong>{i}. {_esc(_rule_label(v))}</strong>{art_html}"
                    f"</div>"
                ),
            ]
            if v.quote:
                parts.append(f"<blockquote>«{_esc_multiline(v.quote)}»</blockquote>")
            parts.append(f"<p><strong>Почему:</strong> {_esc_multiline(v.explanation)}</p>")
            if v.intent_hypothesis:
                parts.append(
                    f"<p><strong>Замысел бренда:</strong> {_esc_multiline(v.intent_hypothesis)}</p>"
                )
            if v.suggested_fix:
                parts.append(
                    f"<p><strong>Как исправить:</strong> {_esc_multiline(v.suggested_fix)}</p>"
                )
            if v.precedents:
                items: list[str] = []
                for ref in v.precedents:
                    meta = [_esc(ref.party)]
                    if ref.date:
                        meta.append(_esc(ref.date))
                    if ref.fine_rub:
                        meta.append(_esc(f"штраф {_format_fine_rub(ref.fine_rub)}"))
                    if ref.short_quote:
                        meta.append(f"«{_esc(ref.short_quote)}»")
                    safe_url = _safe_http_url(ref.url)
                    if safe_url:
                        meta.append(
                            f'<a href="{_esc(safe_url)}" rel="noopener noreferrer">Источник</a>'
                        )
                    items.append(f"<li>{' · '.join(meta)}</li>")
                parts.append(f"<p><strong>Прецеденты ФАС:</strong></p><ul>{''.join(items)}</ul>")
            parts.append("</article>")
            cards.append("\n".join(parts))
        violations_html = "\n".join(cards)

    rewrites_html = ""
    if report.rewrite_variants:
        v_cards: list[str] = []
        for variant in report.rewrite_variants:
            frame_label = FRAME_LABELS.get(variant.frame, variant.frame)
            score_html = _esc(score_badge(variant.quality_score))
            status_html = _esc(_variant_status_text(variant))
            score_meta = ""
            if variant.quality_score is not None:
                breakdown = " · ".join(
                    f"{k}: {val}/20" for k, val in variant.quality_score.breakdown.items()
                )
                score_meta = f'<p class="muted">{_esc(breakdown)}</p>'
                if variant.quality_score.notes:
                    score_meta += (
                        f'<p class="muted">{_esc_multiline(variant.quality_score.notes)}</p>'
                    )
            v_cards.append(
                "\n".join(
                    [
                        '<article class="variant-card">',
                        f'<div class="variant-head"><strong>{_esc(frame_label)}</strong>'
                        f'<span class="score">{score_html}</span></div>',
                        f'<p class="status">{status_html}</p>',
                        score_meta,
                        f'<div class="variant-text">{_esc_multiline(variant.text)}</div>',
                        "</article>",
                    ]
                )
            )
        rewrites_html = (
            "<section><h2>Compliant-переписанные варианты</h2>"
            + "\n".join(v_cards)
            + "</section>"
        )
    elif report.rewritten_text:
        rewrites_html = (
            "<section><h2>Compliant-переписанный вариант</h2>"
            f'<div class="variant-text">{_esc_multiline(report.rewritten_text)}</div>'
            "</section>"
        )

    feedback_html = ""
    if fb_list:
        items_html = "".join(f"<li>{_esc_multiline(fb)}</li>" for fb in fb_list)
        feedback_html = (
            f"<section><h2>Комментарии пользователя</h2><ol>{items_html}</ol></section>"
        )

    verdict_class = "alert-success" if report.is_compliant else "alert-error"
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Отчёт о комплаенс-проверке</title>
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.5;
    color: #1f2937;
    background: #f9fafb;
    margin: 0;
    padding: 2rem 1rem;
  }}
  main {{
    max-width: 920px;
    margin: 0 auto;
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 12px;
    padding: 2rem;
  }}
  h1 {{ margin-top: 0; font-size: 1.75rem; }}
  h2 {{ margin-top: 2rem; font-size: 1.25rem; border-bottom: 1px solid #e5e7eb; padding-bottom: 0.4rem; }}
  .summary-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
    gap: 0.75rem;
    margin: 1rem 0;
  }}
  .metric {{
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    padding: 0.75rem 1rem;
    background: #f9fafb;
  }}
  .metric-label {{ font-size: 0.8rem; color: #6b7280; }}
  .metric-value {{ font-size: 1.1rem; font-weight: 600; margin-top: 0.25rem; }}
  .alert {{ border-radius: 8px; padding: 0.85rem 1rem; margin: 1rem 0; border: 1px solid transparent; }}
  .alert-success {{ background: #ecfdf5; border-color: #a7f3d0; color: #065f46; }}
  .alert-error {{ background: #fef2f2; border-color: #fecaca; color: #991b1b; }}
  .alert-warning {{ background: #fffbeb; border-color: #fde68a; color: #92400e; }}
  .annotated-text {{
    background: #f9fafb;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    padding: 1rem;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  mark {{ border-radius: 3px; padding: 0 2px; }}
  mark.sev-critical {{ background: #fee2e2; color: #7f1d1d; }}
  mark.sev-warning {{ background: #fef3c7; color: #78350f; }}
  mark.sev-recommendation {{ background: #dbeafe; color: #1e3a8a; }}
  .violation-card, .variant-card {{
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    padding: 1rem;
    margin: 0.75rem 0;
  }}
  .violation-head, .variant-head {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 0.5rem;
    align-items: center;
    margin-bottom: 0.5rem;
  }}
  .badge {{
    display: inline-block;
    font-size: 0.78rem;
    font-weight: 600;
    padding: 0.15rem 0.5rem;
    border-radius: 999px;
  }}
  .badge.sev-critical {{ background: #fee2e2; color: #991b1b; }}
  .badge.sev-warning {{ background: #fef3c7; color: #92400e; }}
  .badge.sev-recommendation {{ background: #dbeafe; color: #1e40af; }}
  blockquote {{
    margin: 0.5rem 0;
    padding: 0.4rem 0.75rem;
    border-left: 3px solid #d1d5db;
    background: #f9fafb;
  }}
  .variant-text {{
    white-space: pre-wrap;
    word-break: break-word;
    background: #f9fafb;
    border: 1px solid #e5e7eb;
    border-radius: 6px;
    padding: 0.75rem;
  }}
  .muted {{ color: #6b7280; font-size: 0.9rem; }}
  .status {{ font-size: 0.9rem; margin: 0.25rem 0; }}
  .score {{ font-weight: 600; }}
</style>
</head>
<body>
<main>
  <h1>Отчёт о комплаенс-проверке</h1>
  <div class="summary-grid">
    <div class="metric">
      <div class="metric-label">Категория препарата</div>
      <div class="metric-value">{_esc(_drug_class_label(report))}</div>
    </div>
    <div class="metric">
      <div class="metric-label">Нарушений найдено</div>
      <div class="metric-value">{len(report.violations)}</div>
    </div>
    <div class="metric">
      <div class="metric-label">Критичных</div>
      <div class="metric-value">{counts['CRITICAL']}</div>
    </div>
    <div class="metric">
      <div class="metric-label">Соответствует ФЗ-38</div>
      <div class="metric-value">{'Да' if report.is_compliant else 'Нет'}</div>
    </div>
  </div>
  <div class="alert {verdict_class}">{_esc(_verdict_text(report))}</div>
  {warning_html}
  <section>
    <h2>Исходный текст с подсветкой нарушений</h2>
    <div class="annotated-text">{annotated_html}</div>
  </section>
  <section>
    <h2>Найденные нарушения</h2>
    {violations_html}
  </section>
  {rewrites_html}
  {feedback_html}
</main>
</body>
</html>"""


def _render_annotated_html(text: str, violations: list[Violation]) -> str:
    if not text:
        return '<span class="muted">(текст отсутствует)</span>'
    segments = build_annotated_segments(text, violations)
    parts: list[str] = []
    for seg in segments:
        escaped = _esc(seg.text)
        if seg.severity is None:
            parts.append(escaped)
        else:
            css = _SEVERITY_CSS_CLASS[seg.severity]
            title = _esc(seg.rule_id or seg.severity.value)
            parts.append(f'<mark class="{css}" title="{title}">{escaped}</mark>')
    return "".join(parts)


# ─── Telegram HTML chunk formatter ────────────────────────────────────────────


def format_telegram_chunks(
    report: ComplianceReport,
    *,
    max_len: int = 4000,
) -> list[str]:
    """Format a ``ComplianceReport`` into balanced Telegram Bot API HTML chunks.

    Uses only the Telegram HTML subset (``<b>``, ``<i>``, ``<code>``,
    ``<blockquote>``), escapes all dynamic content, and splits chunks cleanly
    so every chunk has ``len(chunk) <= max_len`` without splitting tags or entities.
    """
    if max_len < 1:
        raise ValueError(f"max_len must be positive, got {max_len}")

    counts = summary_counts(report)
    sorted_violations = sort_violations_by_priority(report)
    failed = _failed_checkers(report)

    blocks: list[str] = [
        "\n".join(
            [
                "<b>Отчёт о комплаенс-проверке</b>",
                f"<b>Категория:</b> {_esc(_drug_class_label(report))}",
                (
                    f"<b>Нарушений:</b> {len(report.violations)} "
                    f"(🔴 {counts['CRITICAL']} · 🟡 {counts['WARNING']} · 🔵 {counts['RECOMMENDATION']})"
                ),
                f"<b>Вердикт:</b> {_esc(_verdict_text(report))}",
            ]
        )
    ]

    if failed:
        checkers = ", ".join(f"<code>{_esc(name)}</code>" for name in failed)
        blocks.append(
            f"⚠️ <b>Частичный результат:</b> не удалось выполнить чекеры: {checkers}. "
            "Повторите проверку для полноты."
        )

    if sorted_violations:
        blocks.append("<b>Найденные нарушения</b>")
        for i, v in enumerate(sorted_violations, 1):
            art_ref = _rule_article_ref(v)
            art_suffix = f" ({_esc(art_ref)} ФЗ-38)" if art_ref else ""
            lines = [
                f"{severity_emoji(v.severity)} <b>{i}. {_esc(_rule_label(v))}</b>{art_suffix}",
            ]
            if v.quote:
                lines.append(f"<blockquote>«{_esc(v.quote)}»</blockquote>")
            lines.append(f"<b>Почему:</b> {_esc(v.explanation)}")
            if v.suggested_fix:
                lines.append(f"<b>Как исправить:</b> {_esc(v.suggested_fix)}")
            blocks.append("\n".join(lines))

    best_variant = _best_rewrite_variant(report)
    if best_variant is not None:
        frame_label = FRAME_LABELS.get(best_variant.frame, best_variant.frame)
        header = (
            f"✍️ <b>Лучший compliant-вариант</b> "
            f"({_esc(frame_label)} · {_esc(score_badge(best_variant.quality_score))})"
        )
        status = f"<i>{_esc(_variant_status_text(best_variant))}</i>"
        blocks.append(f"{header}\n{status}\n<blockquote>{_esc(best_variant.text)}</blockquote>")
    elif report.rewritten_text:
        blocks.append(
            f"✍️ <b>Compliant-вариант</b>\n<blockquote>{_esc(report.rewritten_text)}</blockquote>"
        )

    return _split_html_chunks(blocks, max_len)


def _close_suffix(open_tags: list[str]) -> str:
    return "".join(f"</{tag}>" for tag in reversed(open_tags))


def _open_prefix(open_tags: list[str]) -> str:
    return "".join(f"<{tag}>" for tag in open_tags)


def _advance_tags(open_tags: list[str], text: str) -> list[str]:
    tags = list(open_tags)
    for tok in _TG_TOKEN_RE.findall(text):
        open_match = _TG_OPEN_TAG_RE.match(tok)
        if open_match:
            tags.append(open_match.group(1))
            continue
        close_match = _TG_CLOSE_TAG_RE.match(tok)
        if close_match and tags and tags[-1] == close_match.group(1):
            tags.pop()
    return tags


def _split_html_chunks(blocks: list[str], max_len: int) -> list[str]:
    chunks: list[str] = []
    current = ""

    for block in blocks:
        if not block:
            continue
        if current and len(current) + 2 + len(block) <= max_len:
            current = f"{current}\n\n{block}"
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(block) <= max_len:
            current = block
        else:
            chunks.extend(_split_single_html_block(block, max_len))

    if current:
        chunks.append(current)
    return chunks


def _split_single_html_block(block: str, max_len: int) -> list[str]:
    chunks: list[str] = []
    open_tags: list[str] = []
    buf = ""
    has_payload = False

    def flush() -> None:
        nonlocal buf, has_payload
        if has_payload:
            piece = buf + _close_suffix(open_tags)
            while _EMPTY_TG_TAG_RE.search(piece):
                piece = _EMPTY_TG_TAG_RE.sub("", piece)
            if piece:
                chunks.append(piece)
        buf = _open_prefix(open_tags)
        has_payload = False

    for line in block.split("\n"):
        if not has_payload and not line:
            continue

        tokens = _TG_TOKEN_RE.findall(line)
        if not has_payload and tokens and all(_TG_CLOSE_TAG_RE.match(t) for t in tokens):
            open_tags = _advance_tags(open_tags, line)
            buf = _open_prefix(open_tags)
            continue

        end_tags = _advance_tags(open_tags, line)
        sep = "\n" if has_payload else ""
        projected = f"{buf}{sep}{line}"
        if len(projected) + len(_close_suffix(end_tags)) <= max_len:
            buf = projected
            open_tags = end_tags
            has_payload = True
            continue

        if has_payload:
            flush()
            end_tags = _advance_tags(open_tags, line)
            if len(buf) + len(line) + len(_close_suffix(end_tags)) <= max_len:
                buf = f"{buf}{line}"
                open_tags = end_tags
                has_payload = True
                continue

        for tok in tokens:
            open_match = _TG_OPEN_TAG_RE.match(tok)
            if open_match:
                tag = open_match.group(1)
                extra_close = len(f"</{tag}>")
                if (
                    has_payload
                    and len(buf) + len(tok) + 1 + extra_close + len(_close_suffix(open_tags))
                    > max_len
                ):
                    flush()
                if (
                    len(buf) + len(tok) + 1 + extra_close + len(_close_suffix(open_tags))
                    > max_len
                ):
                    raise ValueError(f"max_len={max_len} is too small for balanced Telegram HTML")
                open_tags.append(tag)
                buf += tok
                continue

            close_match = _TG_CLOSE_TAG_RE.match(tok)
            if close_match:
                tag = close_match.group(1)
                if open_tags and open_tags[-1] == tag:
                    open_tags.pop()
                    if has_payload:
                        buf += tok
                    else:
                        buf = _open_prefix(open_tags)
                continue

            if tok.startswith("&") and tok.endswith(";") and len(tok) > 2:
                suffix_len = len(_close_suffix(open_tags))
                if has_payload and len(buf) + len(tok) + suffix_len > max_len:
                    flush()
                if len(buf) + len(tok) + len(_close_suffix(open_tags)) > max_len:
                    raise ValueError(f"max_len={max_len} is too small for HTML entity {tok!r}")
                buf += tok
                has_payload = True
                continue

            remaining_tok = tok
            while remaining_tok:
                suffix_len = len(_close_suffix(open_tags))
                avail = max_len - len(buf) - suffix_len
                if len(remaining_tok) <= avail:
                    buf += remaining_tok
                    has_payload = True
                    break
                if avail <= 0:
                    if has_payload:
                        flush()
                        continue
                    raise ValueError(f"max_len={max_len} is too small for balanced Telegram HTML")
                cut = remaining_tok.rfind(" ", 0, avail + 1)
                if cut > 0:
                    buf += remaining_tok[:cut]
                    has_payload = True
                    flush()
                    remaining_tok = remaining_tok[cut:].lstrip(" ")
                elif has_payload:
                    flush()
                    remaining_tok = remaining_tok.lstrip(" ")
                else:
                    buf += remaining_tok[:avail]
                    has_payload = True
                    flush()
                    remaining_tok = remaining_tok[avail:]

    flush()
    return chunks
