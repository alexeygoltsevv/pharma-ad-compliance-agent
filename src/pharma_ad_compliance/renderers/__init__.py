"""Pure-Python report renderers and export formatters for `ComplianceReport`.

UI-framework-free helpers shared by the FastAPI Web UI, CLI, and Telegram bot:
- `_shared` — label tables, severity badges, precedent formatting, table rows
- `export`  — inline annotation segments, word diffs, plain-text/Markdown/HTML
              report formatters, and Telegram HTML chunks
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
    format_telegram_chunks,
)

__all__ = [
    "AnnotatedSegment",
    "DRUG_CLASS_LABELS",
    "DiffToken",
    "FRAME_LABELS",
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
    "format_severity_badge",
    "format_table_rows",
    "format_telegram_chunks",
    "render_violations_table_html",
    "score_badge",
    "severity_emoji",
    "sort_violations_by_priority",
    "summary_counts",
]
