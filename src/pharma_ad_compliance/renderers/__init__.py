"""Pure-Python report renderers and export formatters for `ComplianceReport`.

UI-framework-free helpers shared by the FastAPI Web UI and CLI:
- `_shared`  — label tables, severity badges, precedent formatting, table rows
- `export`   — inline annotation segments, word diffs, and plain-text/Markdown/HTML
               report formatters
- `passport` — downloadable HTML/PDF «Паспорт пре-чека» for single and batch reports
"""
from __future__ import annotations

from ._shared import (
    DRUG_CLASS_LABELS,
    FRAME_LABELS,
    RULE_ARTICLE_REFS,
    RULE_LABELS,
    SEVERITY_BADGE,
    SEVERITY_LABELS,
    format_precedent_full,
    format_precedents_line,
    format_rule_source,
    format_severity_badge,
    format_table_rows,
    render_violations_table_html,
    score_badge,
    severity_emoji,
    sort_violations_by_priority,
    summary_counts,
)
from .export import (
    AnnotatedSegment,
    DiffToken,
    build_annotated_segments,
    build_word_diff,
    format_html_report,
    format_markdown_report,
    format_plain_text_report,
)
from .passport import (
    PassportMeta,
    render_passport_html,
    render_passport_pdf,
)

__all__ = [
    "AnnotatedSegment",
    "DRUG_CLASS_LABELS",
    "DiffToken",
    "FRAME_LABELS",
    "PassportMeta",
    "RULE_ARTICLE_REFS",
    "RULE_LABELS",
    "SEVERITY_BADGE",
    "SEVERITY_LABELS",
    "build_annotated_segments",
    "build_word_diff",
    "format_html_report",
    "format_markdown_report",
    "format_plain_text_report",
    "format_precedent_full",
    "format_precedents_line",
    "format_rule_source",
    "format_severity_badge",
    "format_table_rows",
    "render_passport_html",
    "render_passport_pdf",
    "render_violations_table_html",
    "score_badge",
    "severity_emoji",
    "sort_violations_by_priority",
    "summary_counts",
]
