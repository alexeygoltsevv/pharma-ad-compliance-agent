"""HTML and PDF renderer for the official corporate «Паспорт пре-чека».

Uses pure-Python `pymupdf.Story` with an embedded Cyrillic-capable TTF font
(no WeasyPrint/Cairo/Pango system dependencies required in slim Docker images).
All dynamic fields are escaped via `html.escape(..., quote=True)`.
"""
from __future__ import annotations

import io
import logging
import os
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

import pymupdf
from pydantic import BaseModel, ConfigDict

from pharma_ad_compliance.schemas import (
    BannerGeometryMetrics,
    BatchComplianceReport,
    BatchItemReport,
    ComplianceReport,
    RewriteVariant,
    RuleId,
    Severity,
    Violation,
)

from ._shared import (
    DRUG_CLASS_LABELS,
    FRAME_LABELS,
    RULE_ARTICLE_REFS,
    RULE_LABELS,
    sort_violations_by_priority,
    summary_counts,
)

logger = logging.getLogger(__name__)

LEGAL_DISCLAIMER = (
    "Предварительная автоматизированная проверка; "
    "не заменяет финальное согласование MLR и юридическую экспертизу."
)

_MAX_EXCERPT_CHARS = 12_000
_ALLOWED_URL_SCHEMES = ("https://", "http://")

_SEVERITY_TEXT: dict[Severity, str] = {
    Severity.CRITICAL: "КРИТИЧНО",
    Severity.WARNING: "ПРЕДУПРЕЖДЕНИЕ",
    Severity.RECOMMENDATION: "РЕКОМЕНДАЦИЯ",
}

_SEVERITY_CLASS: dict[Severity, str] = {
    Severity.CRITICAL: "sev-critical",
    Severity.WARNING: "sev-warning",
    Severity.RECOMMENDATION: "sev-rec",
}

_BUNDLED_FONT_DIR = Path(__file__).resolve().parent.parent / "web" / "fonts"

# Candidates are ordered so open-licensed Linux fonts (Docker) and bundled fonts
# win first; on macOS, Georgia.ttf precedes Arial.ttf because MuPDF's Story
# reverse-ToUnicode map emits exact ASCII space/hyphen/semicolon glyphs for
# Georgia.ttf while Arial.ttf emits NBSP/soft-hyphen/Greek-question-mark.
_FONT_CANDIDATES: tuple[tuple[Path, Path | None], ...] = (
    (_BUNDLED_FONT_DIR / "DejaVuSans.ttf", _BUNDLED_FONT_DIR / "DejaVuSans-Bold.ttf"),
    (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ),
    (
        Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ),
    (
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ),
    (
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    ),
    (
        Path("/usr/share/fonts/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/noto/NotoSans-Bold.ttf"),
    ),
    (Path("/System/Library/Fonts/Supplemental/Georgia.ttf"), None),
    (Path("/System/Library/Fonts/Supplemental/Arial.ttf"), None),
    (Path("/Library/Fonts/Arial.ttf"), None),
    (Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"), None),
)

_COMMON_CSS = """
body {
    font-family: "PassportSans", "DejaVu Sans", "Liberation Sans", sans-serif;
    font-size: 9.5pt;
    line-height: 1.4;
    color: #1f2937;
    margin: 0;
    padding: 0;
}
.passport-shell {
    max-width: 960px;
    margin: 0 auto;
    padding: 20px 24px;
}
.passport-header {
    border-bottom: 2px solid #0f3d5e;
    padding-bottom: 10px;
    margin-bottom: 14px;
}
.passport-title {
    font-size: 16pt;
    font-weight: bold;
    color: #0f3d5e;
    margin: 0 0 4px 0;
}
.passport-subtitle {
    font-size: 8.5pt;
    color: #4b5563;
    margin: 0;
}
.verdict {
    display: block;
    padding: 8px 12px;
    margin: 10px 0 12px 0;
    border-left: 4px solid #15803d;
    background: #f0fdf4;
    color: #166534;
    font-weight: bold;
    font-size: 10pt;
}
.verdict-fail {
    border-left-color: #b91c1c;
    background: #fef2f2;
    color: #991b1b;
}
.verdict-warn {
    border-left-color: #d97706;
    background: #fffbeb;
    color: #92400e;
}
.warn-text {
    color: #92400e;
    font-weight: bold;
}
.meta-table, .data-table {
    width: 100%;
    border-collapse: collapse;
    margin: 8px 0 14px 0;
    font-size: 8.5pt;
}
.meta-table th, .meta-table td,
.data-table th, .data-table td {
    border: 1px solid #d1d5db;
    padding: 5px 7px;
    text-align: left;
    vertical-align: top;
}
.meta-table th {
    width: 28%;
    background: #f3f4f6;
    color: #374151;
    font-weight: bold;
}
.data-table th {
    background: #e5eef5;
    color: #0f3d5e;
    font-weight: bold;
}
.mono {
    font-family: "PassportSans", "DejaVu Sans", sans-serif;
    font-size: 7.5pt;
    word-break: break-all;
}
h2 {
    font-size: 11.5pt;
    color: #0f3d5e;
    border-bottom: 1px solid #cbd5e1;
    padding-bottom: 3px;
    margin: 14px 0 6px 0;
}
h3 {
    font-size: 10pt;
    color: #1e293b;
    margin: 10px 0 4px 0;
}
.waiver-box {
    border: 1px solid #d97706;
    background: #fffbeb;
    padding: 8px 10px;
    margin: 8px 0 12px 0;
    font-size: 8.5pt;
}
.waiver-title {
    font-weight: bold;
    color: #92400e;
    margin: 0 0 3px 0;
}
.sev-badge {
    font-weight: bold;
    font-size: 7.5pt;
    padding: 1px 4px;
    border: 1px solid #cbd5e1;
}
.sev-critical {
    color: #991b1b;
    background: #fee2e2;
    border-color: #fca5a5;
}
.sev-warning {
    color: #92400e;
    background: #fef3c7;
    border-color: #fcd34d;
}
.sev-rec {
    color: #1e40af;
    background: #dbeafe;
    border-color: #93c5fd;
}
.ok-text {
    color: #166534;
    font-weight: bold;
}
.fail-text {
    color: #991b1b;
    font-weight: bold;
}
.muted {
    color: #4b5563;
    font-size: 8pt;
}
.excerpt-box {
    border: 1px solid #e5e7eb;
    background: #f9fafb;
    padding: 8px 10px;
    font-size: 8.2pt;
    white-space: pre-wrap;
    word-break: break-word;
    margin: 6px 0 12px 0;
}
.legal-footer {
    margin-top: 18px;
    padding-top: 8px;
    border-top: 1.5px solid #9ca3af;
    font-size: 8pt;
    color: #374151;
}
.legal-footer strong {
    color: #111827;
}
"""


class PassportMeta(BaseModel):
    """Stamping and organizational metadata printed on the Pre-check Passport."""

    model_config = ConfigDict(frozen=True)

    passport_id: str
    generated_at: datetime
    creative_sha256: str
    org_name: str
    brand_name: str | None = None
    product_name: str | None = None
    ohlp_version: str | None = None
    waiver_note: str | None = None


def _esc(value: object) -> str:
    return escape(str(value), quote=True)


def _format_dt(dt: datetime) -> str:
    if dt.tzinfo is not None:
        return dt.strftime("%Y-%m-%d %H:%M:%S %Z").strip()
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _safe_url(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.lower().startswith(_ALLOWED_URL_SCHEMES):
        return cleaned
    return None


def _rule_source_label(rule_id: RuleId) -> str:
    article_ref = RULE_ARTICLE_REFS.get(rule_id.value, "")
    if not article_ref:
        return ""
    if rule_id == RuleId.BRAND_STOPWORD:
        return article_ref
    return f"{article_ref} ФЗ-38"


def _format_precedents_html(violation: Violation) -> str:
    if not violation.precedents:
        return ""
    items: list[str] = []
    for ref in violation.precedents[:3]:
        year = ref.date.split("-", 1)[0] if ref.date else ""
        label = f"{_esc(ref.party)} {_esc(year)}".strip()
        if ref.fine_rub:
            fine_fmt = f"{ref.fine_rub:,}".replace(",", " ")
            label += f" ({_esc(fine_fmt)} ₽)"
        safe_link = _safe_url(ref.url)
        if safe_link is not None:
            items.append(f'<a href="{_esc(safe_link)}">{label}</a>')
        else:
            items.append(label)
    return '<div class="muted">Прецеденты: ' + "; ".join(items) + "</div>"


def _render_meta_section(meta: PassportMeta, *, is_batch: bool) -> str:
    rows: list[tuple[str, str]] = [
        ("Номер паспорта", _esc(meta.passport_id)),
        ("Дата формирования", _esc(_format_dt(meta.generated_at))),
        ("Организация", _esc(meta.org_name)),
    ]
    if meta.brand_name:
        rows.append(("Бренд", _esc(meta.brand_name)))
    if meta.product_name:
        rows.append(("Препарат / продукт", _esc(meta.product_name)))
    if meta.ohlp_version:
        rows.append(("Версия ОХЛП / ИМП", _esc(meta.ohlp_version)))
    rows.append(("Режим проверки", "Пакет баннеров (ресайзы)" if is_batch else "Один креатив"))
    rows.append(("SHA-256 штамп креатива", f'<span class="mono">{_esc(meta.creative_sha256)}</span>'))

    body = "".join(f"<tr><th>{_esc(label)}</th><td>{val}</td></tr>" for label, val in rows)
    return f'<table class="meta-table"><tbody>{body}</tbody></table>'


def _render_waiver(meta: PassportMeta) -> str:
    if not meta.waiver_note or not meta.waiver_note.strip():
        return ""
    return (
        '<div class="waiver-box">'
        '<p class="waiver-title">Примечание об исключении (Waiver)</p>'
        f"<div>{_esc(meta.waiver_note.strip())}</div>"
        "</div>"
    )


def _render_geometry_section(metrics: BannerGeometryMetrics | None) -> str:
    if metrics is None:
        return ""
    found_text = "найден" if metrics.disclaimer_found else "не найден"
    status_html = (
        '<span class="ok-text">Пройдена</span>'
        if metrics.passed
        else '<span class="fail-text">Не пройдена</span>'
    )
    contrast_text = (
        f"{metrics.min_contrast_ratio:.2f}:1"
        if metrics.min_contrast_ratio is not None
        else "не измерялась"
    )
    return (
        "<h2>Геометрия обязательного предупреждения</h2>"
        '<table class="meta-table"><tbody>'
        f"<tr><th>Дисклеймер на макете</th><td>{found_text}</td></tr>"
        f"<tr><th>Площадь предупреждения</th><td>{metrics.disclaimer_area_pct:.1f}% "
        f"(требуется ≥ {metrics.required_area_pct:.0f}%)</td></tr>"
        f"<tr><th>Контрастность WCAG</th><td>{_esc(contrast_text)}</td></tr>"
        f"<tr><th>Итог геометрии</th><td>{status_html}</td></tr>"
        "</tbody></table>"
    )


def _render_violations_table(report: ComplianceReport) -> str:
    sorted_violations = sort_violations_by_priority(report)
    if not sorted_violations:
        return "<p>Критические, предупреждающие и рекомендательные нарушения не обнаружены.</p>"

    rows_html: list[str] = []
    for v in sorted_violations:
        sev_label = _SEVERITY_TEXT.get(v.severity, v.severity.value)
        sev_cls = _SEVERITY_CLASS.get(v.severity, "sev-rec")
        rule_label = RULE_LABELS.get(v.rule_id.value, v.rule_id.value)
        source_label = _rule_source_label(v.rule_id)
        source_html = f'<div class="muted">{_esc(source_label)}</div>' if source_label else ""
        quote_html = _esc(v.quote) if v.quote else '<span class="muted">(отсутствует в креативе)</span>'
        detail_parts = [f"<div>{_esc(v.explanation)}</div>"]
        if v.suggested_fix:
            detail_parts.append(
                f'<div class="muted"><strong>Рекомендация:</strong> {_esc(v.suggested_fix)}</div>'
            )
        if v.intent_hypothesis:
            detail_parts.append(
                f'<div class="muted">Замысел бренда: {_esc(v.intent_hypothesis)}</div>'
            )
        precedents_html = _format_precedents_html(v)
        if precedents_html:
            detail_parts.append(precedents_html)

        rows_html.append(
            "<tr>"
            f'<td><span class="sev-badge {sev_cls}">{_esc(sev_label)}</span></td>'
            f"<td><div><strong>{_esc(rule_label)}</strong></div>{source_html}</td>"
            f"<td>{quote_html}</td>"
            f"<td>{''.join(detail_parts)}</td>"
            "</tr>"
        )
    return (
        '<table class="data-table">'
        "<thead><tr>"
        '<th style="width:15%">Критичность</th>'
        '<th style="width:22%">Правило и норма</th>'
        '<th style="width:22%">Фрагмент</th>'
        '<th style="width:41%">Пояснение и рекомендация</th>'
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table>"
    )


def _render_rewrites_section(variants: tuple[RewriteVariant, ...]) -> str:
    if not variants:
        return ""
    rows: list[str] = []
    for variant in variants:
        frame = FRAME_LABELS.get(variant.frame, variant.frame)
        status_html = (
            '<span class="ok-text">Пройдена</span>'
            if variant.compliance_passed
            else '<span class="fail-text">Есть замечания</span>'
        )
        score = f"{variant.quality_score.total}/100" if variant.quality_score is not None else "—"
        rows.append(
            "<tr>"
            f"<td><strong>{_esc(frame)}</strong><div class='muted'>Оценка: {_esc(score)}</div>"
            f"<div>{status_html}</div></td>"
            f"<td>{_esc(variant.text)}</td>"
            "</tr>"
        )
    return (
        "<h2>Предложенные варианты переписки</h2>"
        '<table class="data-table">'
        '<thead><tr><th style="width:24%">Подход / статус</th><th>Текст</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _render_excerpt(text: str) -> str:
    if not text:
        return ""
    display = text
    note = ""
    if len(display) > _MAX_EXCERPT_CHARS:
        display = display[:_MAX_EXCERPT_CHARS] + "…"
        note = f'<div class="muted">Показаны первые {_MAX_EXCERPT_CHARS} символов.</div>'
    return (
        "<h2>Проверенный текст креатива</h2>"
        f'<div class="excerpt-box">{_esc(display)}</div>'
        f"{note}"
    )


def _extract_failed_checkers(report: ComplianceReport) -> tuple[str, ...]:
    raw = report.diagnostics.get("failed_checkers")
    if isinstance(raw, (list, tuple)):
        return tuple(str(name) for name in raw if str(name).strip())
    return ()


def _has_contrast_warning(report: ComplianceReport) -> bool:
    return bool(report.diagnostics.get("banner_contrast_unavailable"))


def _incomplete_verdict_reason(
    failed_checkers: tuple[str, ...],
    *,
    contrast_unavailable: bool,
) -> str:
    if failed_checkers and contrast_unavailable:
        return "СБОЙ ЧЕКЕРОВ И КОНТРАСТНОСТИ"
    if failed_checkers:
        return "СБОЙ ЧЕКЕРОВ"
    return "КОНТРАСТНОСТЬ БАННЕРА НЕ ИЗМЕРЕНА"


def _render_incomplete_warning(
    failed_checkers: tuple[str, ...],
    *,
    contrast_unavailable: bool = False,
) -> str:
    if not failed_checkers and not contrast_unavailable:
        return ""
    lines: list[str] = []
    if failed_checkers:
        joined = ", ".join(_esc(name) for name in failed_checkers)
        lines.append(f"<div>Не выполнились проверки: {joined}.</div>")
    if contrast_unavailable:
        lines.append(
            "<div>Не удалось прочитать изображение баннера для измерения контрастности дисклеймера.</div>"
        )
    return (
        '<div class="waiver-box">'
        '<p class="waiver-title">Внимание: проверка выполнена не полностью</p>'
        f"{''.join(lines)}"
        "</div>"
    )


def _render_single_body(report: ComplianceReport) -> str:
    counts = summary_counts(report)
    drug_label = DRUG_CLASS_LABELS.get(report.drug_class.value, report.drug_class.value)
    failed_checkers = _extract_failed_checkers(report)
    contrast_unavailable = _has_contrast_warning(report)
    is_incomplete = bool(failed_checkers or contrast_unavailable)
    if not report.is_compliant:
        verdict_cls = "verdict verdict-fail"
        verdict_text = "ИТОГ: ТРЕБУЕТ ДОРАБОТКИ (НАЙДЕНЫ КРИТИЧЕСКИЕ НАРУШЕНИЯ)"
    elif is_incomplete:
        verdict_cls = "verdict verdict-warn"
        reason = _incomplete_verdict_reason(
            failed_checkers, contrast_unavailable=contrast_unavailable
        )
        verdict_text = f"ИТОГ: ПРОВЕРКА НЕПОЛНАЯ ({reason})"
    else:
        verdict_cls = "verdict"
        verdict_text = "ИТОГ: СООТВЕТСТВУЕТ (КРИТИЧЕСКИХ НАРУШЕНИЙ НЕТ)"
    warning_html = _render_incomplete_warning(
        failed_checkers, contrast_unavailable=contrast_unavailable
    )
    summary_table = (
        '<table class="meta-table"><tbody>'
        f"<tr><th>Категория препарата</th><td>{_esc(drug_label)}</td></tr>"
        f"<tr><th>Источник креатива</th><td>{_esc(report.source_kind)}</td></tr>"
        f"<tr><th>Сводка нарушений</th><td>"
        f"Критичных: {counts['CRITICAL']} · Предупреждений: {counts['WARNING']} · "
        f"Рекомендаций: {counts['RECOMMENDATION']}</td></tr>"
        "</tbody></table>"
    )
    return (
        f'<div class="{verdict_cls}">{_esc(verdict_text)}</div>'
        f"{warning_html}"
        f"{summary_table}"
        f"{_render_geometry_section(report.banner_geometry)}"
        "<h2>Выявленные нарушения</h2>"
        f"{_render_violations_table(report)}"
        f"{_render_rewrites_section(report.rewrite_variants)}"
        f"{_render_excerpt(report.extracted_text)}"
    )


def _format_size(size: tuple[int, int] | None) -> str:
    if size is None:
        return "—"
    return f"{size[0]}x{size[1]}"


def _render_batch_row(item: BatchItemReport) -> str:
    size_text = _format_size(item.image_size)
    if item.error is not None or item.report is None:
        err_msg = item.error or "Не удалось обработать баннер"
        return (
            "<tr>"
            f"<td>{_esc(item.filename)}</td>"
            f"<td>{_esc(size_text)}</td>"
            '<td><span class="fail-text">ОШИБКА</span></td>'
            "<td>—</td><td>—</td><td>—</td>"
            f"<td>{_esc(err_msg)}</td>"
            "</tr>"
        )

    rep = item.report
    counts = summary_counts(rep)
    failed_checkers = _extract_failed_checkers(rep)
    contrast_unavailable = _has_contrast_warning(rep)
    is_incomplete = bool(failed_checkers or contrast_unavailable)
    if not rep.is_compliant:
        status_html = '<span class="fail-text">ТРЕБУЕТ ДОРАБОТКИ</span>'
    elif is_incomplete:
        status_html = '<span class="warn-text">НЕПОЛНАЯ</span>'
    else:
        status_html = '<span class="ok-text">ОК</span>'
    counts_text = f"{counts['CRITICAL']} / {counts['WARNING']} / {counts['RECOMMENDATION']}"
    if rep.banner_geometry is not None:
        area_text = f"{rep.banner_geometry.disclaimer_area_pct:.1f}%"
        contrast_text = (
            f"{rep.banner_geometry.min_contrast_ratio:.2f}:1"
            if rep.banner_geometry.min_contrast_ratio is not None
            else "—"
        )
    else:
        area_text = "—"
        contrast_text = "—"

    note_parts: list[str] = []
    if rep.violations:
        seen_rules: set[str] = set()
        for v in sort_violations_by_priority(rep):
            if v.rule_id.value in seen_rules:
                continue
            seen_rules.add(v.rule_id.value)
            note_parts.append(RULE_LABELS.get(v.rule_id.value, v.rule_id.value))
            if len(note_parts) >= 2:
                break
    if failed_checkers:
        note_parts.append("Сбой проверок: " + ", ".join(failed_checkers))
    if contrast_unavailable:
        note_parts.append("Контраст не измерен")
    note_text = "; ".join(note_parts) if note_parts else "Без замечаний"

    return (
        "<tr>"
        f"<td>{_esc(item.filename)}</td>"
        f"<td>{_esc(size_text)}</td>"
        f"<td>{status_html}</td>"
        f"<td>{_esc(counts_text)}</td>"
        f"<td>{_esc(area_text)}</td>"
        f"<td>{_esc(contrast_text)}</td>"
        f"<td>{_esc(note_text)}</td>"
        "</tr>"
    )


def _render_batch_incomplete_warning(incomplete_items: list[BatchItemReport]) -> str:
    if not incomplete_items:
        return ""
    lines: list[str] = []
    for item in incomplete_items:
        if item.report is None:
            continue
        failed = _extract_failed_checkers(item.report)
        parts: list[str] = []
        if failed:
            parts.append("сбой: " + ", ".join(_esc(name) for name in failed))
        if _has_contrast_warning(item.report):
            parts.append("контраст не измерен")
        lines.append(f"<div>{_esc(item.filename)} — {'; '.join(parts)}</div>")
    return (
        '<div class="waiver-box">'
        '<p class="waiver-title">Внимание: часть проверок в пакете не выполнена</p>'
        f"{''.join(lines)}"
        "</div>"
    )


def _render_batch_body(batch: BatchComplianceReport) -> str:
    incomplete_items = [
        item
        for item in batch.items
        if item.report is not None
        and (_extract_failed_checkers(item.report) or _has_contrast_warning(item.report))
    ]
    if not batch.is_compliant:
        verdict_cls = "verdict verdict-fail"
        verdict_text = "ИТОГ ПАКЕТА: ТРЕБУЕТ ДОРАБОТКИ"
    elif incomplete_items:
        verdict_cls = "verdict verdict-warn"
        verdict_text = "ИТОГ ПАКЕТА: ПРОВЕРКА НЕПОЛНАЯ"
    else:
        verdict_cls = "verdict"
        verdict_text = "ИТОГ ПАКЕТА: СООТВЕТСТВУЕТ (КРИТИЧЕСКИХ НАРУШЕНИЙ И ОШИБОК НЕТ)"
    warning_html = _render_batch_incomplete_warning(incomplete_items)
    summary_rows = [
        ("Файлов в пакете", str(len(batch.items))),
        ("Критических нарушений всего", str(batch.total_critical)),
        ("Ошибок обработки", str(batch.failed_items)),
    ]
    if incomplete_items:
        summary_rows.append(("Неполных проверок", str(len(incomplete_items))))
    if batch.batch_id:
        summary_rows.insert(0, ("Идентификатор пакета", _esc(batch.batch_id)))
    summary_table = (
        '<table class="meta-table"><tbody>'
        + "".join(f"<tr><th>{_esc(k)}</th><td>{v}</td></tr>" for k, v in summary_rows)
        + "</tbody></table>"
    )

    matrix_rows = "".join(_render_batch_row(item) for item in batch.items)
    matrix_html = (
        "<h2>Матрица ресайзов баннеров</h2>"
        '<table class="data-table">'
        "<thead><tr>"
        "<th>Файл</th>"
        "<th>Размер (px)</th>"
        "<th>Статус</th>"
        "<th>Крит. / Пред. / Рек.</th>"
        "<th>Дисклеймер (%)</th>"
        "<th>Контраст</th>"
        "<th>Комментарий / Ошибка</th>"
        "</tr></thead>"
        f"<tbody>{matrix_rows}</tbody>"
        "</table>"
    )

    detail_blocks: list[str] = []
    for item in batch.items:
        if item.report is None or not item.report.violations:
            continue
        detail_blocks.append(
            f"<h3>{_esc(item.filename)} ({_esc(_format_size(item.image_size))})</h3>"
            f"{_render_violations_table(item.report)}"
        )
    details_html = (
        "<h2>Детализация нарушений по баннерам</h2>" + "".join(detail_blocks)
        if detail_blocks
        else ""
    )

    return (
        f'<div class="{verdict_cls}">{_esc(verdict_text)}</div>'
        f"{warning_html}"
        f"{summary_table}"
        f"{matrix_html}"
        f"{details_html}"
    )


def _build_passport_document(
    report: ComplianceReport | BatchComplianceReport,
    meta: PassportMeta,
    *,
    extra_css: str = "",
) -> str:
    if isinstance(report, BatchComplianceReport):
        is_batch = True
        body_html = _render_batch_body(report)
    else:
        is_batch = False
        body_html = _render_single_body(report)
    css = _COMMON_CSS + extra_css
    return (
        "<!DOCTYPE html>"
        '<html lang="ru">'
        "<head>"
        '<meta charset="utf-8">'
        f"<title>Паспорт пре-чека — {_esc(meta.passport_id)}</title>"
        f"<style>{css}</style>"
        "</head>"
        "<body>"
        '<div class="passport-shell">'
        '<div class="passport-header">'
        '<p class="passport-title">Паспорт пре-чека рекламного материала</p>'
        '<p class="passport-subtitle">'
        "Корпоративный отчёт проверки соответствия (ФЗ-38 «О рекламе», ОХЛП/ИМП, MLR)"
        "</p>"
        "</div>"
        f"{_render_meta_section(meta, is_batch=is_batch)}"
        f"{_render_waiver(meta)}"
        f"{body_html}"
        '<div class="legal-footer">'
        f"<strong>Правовая оговорка:</strong> {_esc(LEGAL_DISCLAIMER)}"
        "</div>"
        "</div>"
        "</body>"
        "</html>"
    )


def render_passport_html(
    report: ComplianceReport | BatchComplianceReport,
    meta: PassportMeta,
) -> str:
    """Render a self-contained, XSS-escaped HTML «Паспорт пре-чека»."""
    return _build_passport_document(report, meta)


def _resolve_cyrillic_font() -> tuple[Path, Path | None]:
    """Locate a Cyrillic-capable TTF font pair across env, bundled, Linux, and macOS paths."""
    env_font = os.environ.get("PHARMA_AD_PDF_FONT_PATH", "").strip()
    if env_font:
        env_path = Path(env_font)
        if env_path.is_file():
            return env_path, None
        logger.warning("PHARMA_AD_PDF_FONT_PATH=%r not found — trying system defaults", env_font)

    for regular, bold in _FONT_CANDIDATES:
        if regular.is_file():
            bold_resolved = bold if bold is not None and bold.is_file() else None
            return regular, bold_resolved

    raise FileNotFoundError(
        "Cyrillic TTF font not found for PDF Pre-check Passport generation. "
        "Install fonts-dejavu-core or set PHARMA_AD_PDF_FONT_PATH."
    )


def render_passport_pdf(
    report: ComplianceReport | BatchComplianceReport,
    meta: PassportMeta,
) -> bytes:
    """Render a Cyrillic-safe multipage PDF «Паспорт пре-чека» via `pymupdf.Story`."""
    regular_path, bold_path = _resolve_cyrillic_font()
    archive = pymupdf.Archive()
    archive.add(regular_path.read_bytes(), "passport-regular.ttf")
    if bold_path is not None:
        archive.add(bold_path.read_bytes(), "passport-bold.ttf")
        bold_src = "passport-bold.ttf"
    else:
        bold_src = "passport-regular.ttf"

    font_css = (
        "@font-face {"
        ' font-family: "PassportSans";'
        ' src: url("passport-regular.ttf");'
        " font-weight: normal;"
        " font-style: normal;"
        "}\n"
        "@font-face {"
        ' font-family: "PassportSans";'
        f' src: url("{bold_src}");'
        " font-weight: bold;"
        " font-style: normal;"
        "}\n"
        ".passport-shell { padding: 0; }\n"
    )

    html = _build_passport_document(report, meta, extra_css=font_css)
    story = pymupdf.Story(html=html, user_css=font_css, archive=archive)

    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    mediabox = pymupdf.paper_rect("a4")
    content_rect = mediabox + (36, 36, -36, -42)

    def rectfn(_rect_num: int, _filled: Any) -> tuple[Any, Any, Any]:
        return mediabox, content_rect, None

    story.write(writer, rectfn)
    writer.close()

    doc = pymupdf.open(stream=buf.getvalue(), filetype="pdf")
    try:
        try:
            doc.subset_fonts()
        except Exception as exc:  # noqa: BLE001 — keep full embedded font if subsetting fails
            logger.debug("passport PDF font subsetting skipped: %s", exc)
        return bytes(doc.tobytes(deflate=True))
    finally:
        doc.close()


__all__ = [
    "LEGAL_DISCLAIMER",
    "PassportMeta",
    "render_passport_html",
    "render_passport_pdf",
]
