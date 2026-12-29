"""Проверка креатива на стоп-слова бренда и соответствие ОХЛП / ИМП (ГРЛС).

- Стоп-слова бренда (`ProductContext.stopwords`) проверяются детерминированно
  без вызова LLM и возвращаются с `RuleId.BRAND_STOPWORD`.
- Смысловое сопоставление утверждений креатива с разделами ОХЛП/ИМП выполняется
  через `check_rule` с `RuleId.OHLP_MISMATCH` и передачей ОХЛП внутри
  изолированного блока `<reference_context>`.
"""
from __future__ import annotations

import logging
import re

from ...schemas import DrugClass, ParsedCreative, ProductContext, RuleId, Severity, Violation
from ._base import _MAX_OHLP_CONTEXT_CHARS, check_rule

logger = logging.getLogger(__name__)
RULE_ID = RuleId.OHLP_MISMATCH
_TRUNCATION_SUFFIX = "\n[...усечено...]"

FOCUS = """\
Проверь соответствие утверждений рекламного креатива утверждённым разделам ОХЛП / ИМП
из блока `<reference_context>` (ГРЛС).

Признаки нарушения (`OHLP_MISMATCH`):
- Утверждения о показаниях к применению, отсутствующих в разделе 4.1 ОХЛП (off-label).
- Расхождение по возрасту, дозировке, кратности или длительности приёма с разделом 4.2
  (например, креатив заявляет «для детей с 2 лет», а в ОХЛП разрешено с 12 лет).
- Отрицание или искажение противопоказаний (раздел 4.3) или особых указаний (раздел 4.4),
  в том числе при беременности, лактации, хронических заболеваниях.
- Заявления о механизме или скорости действия, противоречащие разделу 5.1 или не
  подтверждённые ОХЛП.
- Любые иные фактические противоречия утверждённой инструкции / ОХЛП.

Severity:
- CRITICAL — прямое противоречие ОХЛП (off-label показание, неверный возраст/дозировка,
  игнорирование противопоказаний).
- WARNING — формулировка расширяет или двусмысленно трактует ОХЛП и требует
  проверки медицинского отдела.
- RECOMMENDATION — незначительная терминологическая неточность без искажения смысла.

Если утверждения креатива не противоречат переданным разделам ОХЛП — верни пустой список.
"""


def _fold_yo(text: str) -> str:
    """1:1 length-preserving lowercase + `ё -> е` normalization for verbatim slicing."""
    return text.lower().replace("ё", "е")


def _scan_stopwords(text: str, product_context: ProductContext) -> list[Violation]:
    if not text or not product_context.stopwords:
        return []
    folded = _fold_yo(text)
    violations: list[Violation] = []
    seen: set[str] = set()
    for raw_sw in product_context.stopwords:
        sw = raw_sw.strip()
        if not sw:
            continue
        sw_key = _fold_yo(sw)
        if sw_key in seen:
            continue
        tokens = sw_key.split()
        if not tokens:
            continue
        pattern = r"(?<!\w)" + r"\s+".join(re.escape(tok) for tok in tokens) + r"(?!\w)"
        match = re.search(pattern, folded)
        if match is None:
            continue
        seen.add(sw_key)
        quote = text[match.start() : match.end()]
        violations.append(
            Violation(
                rule_id=RuleId.BRAND_STOPWORD,
                severity=Severity.CRITICAL,
                quote=quote,
                explanation=(
                    f"Использовано запрещённое стоп-слово / формулировка бренда «{sw}» "
                    f"(продукт: {product_context.name})."
                ),
                suggested_fix=(
                    f"Удалите или замените формулировку «{quote}» на согласованный вариант бренда."
                ),
                intent_hypothesis=(
                    "Бренд использовал маркетинговую формулировку из внутреннего стоп-листа MLR."
                ),
            )
        )
    return violations


def _allocate_section_budgets(lengths: list[int], budget: int) -> list[int]:
    """Water-fill budget so short ОХЛП sections stay intact and only long ones trim."""
    if budget <= 0 or not lengths:
        return [0] * len(lengths)
    allocations = [0] * len(lengths)
    remaining = budget
    pending = list(range(len(lengths)))
    while pending:
        share = remaining // len(pending)
        if share <= 0:
            for idx in pending[:remaining]:
                allocations[idx] = 1
            break
        fitted = [idx for idx in pending if lengths[idx] <= share]
        if not fitted:
            extra = remaining - share * len(pending)
            for pos, idx in enumerate(pending):
                allocations[idx] = share + (1 if pos < extra else 0)
            break
        for idx in fitted:
            allocations[idx] = lengths[idx]
            remaining -= lengths[idx]
        fitted_set = set(fitted)
        pending = [idx for idx in pending if idx not in fitted_set]
    return allocations


def _format_ohlp_context(
    product_context: ProductContext,
    *,
    max_chars: int = _MAX_OHLP_CONTEXT_CHARS,
) -> str:
    header_parts = [f"Препарат: {product_context.name}"]
    if product_context.inn:
        header_parts.append(f"МНН: {product_context.inn}")
    if product_context.ohlp_version_label:
        header_parts.append(f"Версия ОХЛП: {product_context.ohlp_version_label}")
    header_line = " | ".join(header_parts)

    section_headers = [
        f"\n\n[{section.code}] {section.title}\n"
        for section in product_context.ohlp_sections
    ]
    section_contents = [section.content for section in product_context.ohlp_sections]
    full_text = header_line + "".join(
        sh + sc for sh, sc in zip(section_headers, section_contents, strict=True)
    )
    if len(full_text) <= max_chars:
        return full_text

    logger.warning(
        "%s: ОХЛП context for %s truncated from %d to %d chars across %d section(s)",
        RULE_ID.value,
        product_context.name,
        len(full_text),
        max_chars,
        len(section_contents),
    )
    overhead = len(header_line) + sum(len(sh) for sh in section_headers)
    content_budget = max(0, max_chars - overhead)
    lengths = [len(sc) for sc in section_contents]
    allocations = _allocate_section_budgets(lengths, content_budget)
    parts = [header_line]
    for sh, content, limit in zip(section_headers, section_contents, allocations, strict=True):
        if limit >= len(content):
            trimmed = content
        elif limit > len(_TRUNCATION_SUFFIX):
            trimmed = content[: limit - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
        else:
            trimmed = content[:limit]
        parts.append(sh + trimmed)
    return "".join(parts)


async def check(
    parsed: ParsedCreative,
    drug_class: DrugClass,
    *,
    product_context: ProductContext | None = None,
    user_feedback: list[str] | None = None,
    rag_context: str | None = None,
) -> list[Violation]:
    if product_context is None:
        return []

    violations = _scan_stopwords(parsed.extracted_text, product_context)
    if not product_context.ohlp_sections:
        return violations

    ohlp_block = _format_ohlp_context(product_context)
    ohlp_violations = await check_rule(
        parsed=parsed,
        drug_class=drug_class,
        rule_id=RULE_ID,
        focus_instruction=FOCUS,
        user_feedback=user_feedback,
        rag_context=rag_context,
        ohlp_context=ohlp_block,
    )
    return violations + ohlp_violations


__all__ = ["RULE_ID", "check"]
