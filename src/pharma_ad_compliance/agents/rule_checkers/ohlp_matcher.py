"""Проверка креатива на стоп-слова бренда и соответствие ОХЛП / ИМП (ГРЛС).

- Стоп-слова бренда (`ProductContext.stopwords`) проверяются детерминированно
  без вызова LLM и возвращаются с `RuleId.BRAND_STOPWORD`.
- Смысловое сопоставление утверждений креатива с разделами ОХЛП/ИМП выполняется
  через `check_rule` с `RuleId.OHLP_MISMATCH` и передачей ОХЛП внутри
  изолированного блока `<reference_context>`.
"""
from __future__ import annotations

import re

from ...schemas import DrugClass, ParsedCreative, ProductContext, RuleId, Severity, Violation
from ._base import check_rule

RULE_ID = RuleId.OHLP_MISMATCH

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


def _format_ohlp_context(product_context: ProductContext) -> str:
    header_parts = [f"Препарат: {product_context.name}"]
    if product_context.inn:
        header_parts.append(f"МНН: {product_context.inn}")
    if product_context.ohlp_version_label:
        header_parts.append(f"Версия ОХЛП: {product_context.ohlp_version_label}")
    lines = [" | ".join(header_parts)]
    for section in product_context.ohlp_sections:
        lines.append(f"\n[{section.code}] {section.title}\n{section.content}")
    return "\n".join(lines)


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
    combined_rag = (
        f"{ohlp_block}\n\n{rag_context.strip()}"
        if rag_context and rag_context.strip()
        else ohlp_block
    )
    ohlp_violations = await check_rule(
        parsed=parsed,
        drug_class=drug_class,
        rule_id=RULE_ID,
        focus_instruction=FOCUS,
        user_feedback=user_feedback,
        rag_context=combined_rag,
    )
    return violations + ohlp_violations


__all__ = ["RULE_ID", "check"]
