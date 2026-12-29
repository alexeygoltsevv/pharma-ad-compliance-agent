"""ст. 18.1 ФЗ-38 — маркировка интернет-рекламы и токен ЕРИР (`erid`).

Детерминированно проверяет наличие:
- пометки «Реклама»,
- корректного токена `erid` (не менее 6 символов),
- указания на рекламодателя (юрлицо / ИНН / ОГРН / «Рекламодатель:»).

Дополнительно вызывает LLM для выявления завуалированной/искажённой маркировки
и пограничных случаев нативной рекламы.
"""
from __future__ import annotations

import re

from ...schemas import DrugClass, ParsedCreative, RuleId, Severity, Violation
from ._base import check_rule

RULE_ID = RuleId.ART18_1_ERIR

_DIGITAL_SOURCES = frozenset({"url", "image"})
_REKLAMA_RE = re.compile(r"(?<!\w)реклама(?!\w)", re.IGNORECASE)
_ERID_RE = re.compile(r"(?<!\w)erid\s*[:=№]?\s*([A-Za-z0-9_-]{6,})(?!\w)", re.IGNORECASE)
_ADVERTISER_RE = re.compile(
    r"(?<!\w)(?:ооо|ао|пао|зао|оао|ип|нко|фгуп)(?!\w)"
    r"|(?<!\w)инн\s*[:№]?\s*\d{10}(?:\d{2})?(?!\w)"
    r"|(?<!\w)огрн(?:ип)?\s*[:№]?\s*\d{13}(?:\d{2})?(?!\w)"
    r"|(?<!\w)рекламодатель\s*:",
    re.IGNORECASE,
)

FOCUS = """\
Проверь пограничные случаи соблюдения ст. 18.1 ФЗ-38 «О рекламе» (маркировка
интернет-рекламы и передача данных в ЕРИР).

Стандартное отсутствие слова «Реклама», токена `erid` или указания рекламодателя
уже проверено детерминированно — НЕ дублируй их.

Сфокусируйся на неочевидных нарушениях (`ART18_1_ERIR`):
- Завуалированная или искажённая пометка вместо слова «Реклама» (например, «партнёрский
  материал», «на правах рекламы», «спонсорский пост»).
- Некорректный или подозрительно неполный идентификатор `erid` (плейсхолдер типа
  `erid: XXXXX`, `erid: test`, `erid: 123456`).
- Скрытый/неявный рекламодатель или подмена сведений о рекламодателе.

СТРОГОЕ ОГРАНИЧЕНИЕ: проверяй ТОЛЬКО маркировку рекламы и ЕРИР (ст. 18.1 ФЗ-38).
НЕ отмечай нарушения ст. 24 ФЗ-38 (гарантии безопасности, показания, дисклеймер о
противопоказаниях, рекомендации врачей и т.п.) — их проверяют отдельные правила.

Если маркировка корректна (есть «Реклама», сведения о рекламодателе и валидный `erid`) —
верни пустой список violations.
"""


def _deterministic_erir_checks(parsed: ParsedCreative) -> list[Violation]:
    text = parsed.extracted_text
    url_meta = parsed.metadata.get("url", "")
    erid_haystack = f"{text}\n{url_meta}" if url_meta else text
    is_digital = parsed.source_kind in _DIGITAL_SOURCES
    missing_severity = Severity.CRITICAL if is_digital else Severity.WARNING

    violations: list[Violation] = []
    if not _REKLAMA_RE.search(text):
        violations.append(
            Violation(
                rule_id=RULE_ID,
                severity=missing_severity,
                quote=None,
                explanation=(
                    "Отсутствует обязательная пометка «Реклама» "
                    "(ст. 18.1 ч. 16 ФЗ-38)."
                ),
                suggested_fix="Добавьте явную пометку «Реклама.» в видимой части креатива.",
                intent_hypothesis=(
                    "Креатив подготовлен без обязательной маркировки интернет-рекламы."
                ),
            )
        )

    if not _ERID_RE.search(erid_haystack):
        violations.append(
            Violation(
                rule_id=RULE_ID,
                severity=missing_severity,
                quote=None,
                explanation=(
                    "Отсутствует или некорректен идентификатор интернет-рекламы erid (ЕРИР) "
                    "(ст. 18.1 ч. 16 ФЗ-38)."
                ),
                suggested_fix=(
                    "Получите токен в ОРД и укажите его в креативе или ссылке (например, "
                    "«erid: 2Vtzqv12345»)."
                ),
                intent_hypothesis=(
                    "Креатив ещё не зарегистрирован в ОРД либо токен erid не перенесён в макет."
                ),
            )
        )

    if not _ADVERTISER_RE.search(text):
        violations.append(
            Violation(
                rule_id=RULE_ID,
                severity=Severity.WARNING,
                quote=None,
                explanation=(
                    "Не указаны сведения о рекламодателе (наименование юрлица/ИП, ИНН или ОГРН) "
                    "(ст. 18.1 ч. 16 ФЗ-38)."
                ),
                suggested_fix=(
                    "Укажите наименование рекламодателя и ИНН/ОГРН (например, "
                    "«ООО «Фарма», ИНН 7701234567»)."
                ),
                intent_hypothesis=(
                    "Данные рекламодателя не были добавлены в подпись или футер креатива."
                ),
            )
        )
    return violations


async def check(
    parsed: ParsedCreative,
    drug_class: DrugClass,
    *,
    user_feedback: list[str] | None = None,
    rag_context: str | None = None,
) -> list[Violation]:
    # В режиме черновика текста («Текст») маркировка интернет-рекламы и токен ЕРИР
    # не применяются — они добавляются только при финальном размещении (баннер / URL).
    if parsed.source_kind == "text":
        return []
    violations = _deterministic_erir_checks(parsed)
    llm_violations = await check_rule(
        parsed=parsed,
        drug_class=drug_class,
        rule_id=RULE_ID,
        focus_instruction=FOCUS,
        user_feedback=user_feedback,
        rag_context=rag_context,
    )
    return violations + llm_violations


__all__ = ["RULE_ID", "check"]
