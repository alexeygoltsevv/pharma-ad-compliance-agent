"""Детерминированная проверка площади и контраста дисклеймера на баннере.

Нормы ФЗ-38:
- ЛС (ст. 24 ч. 7): предупреждение о противопоказаниях не менее 5% рекламной площади.
- БАД (ст. 25 ч. 1.1): предупреждение «Не является лекарственным средством» не менее 10%.
- Читаемость: контрастность по WCAG (относительная яркость) не ниже 3.0; при меньшем
  значении формируется WARNING `ART24_DISCLAIMER_AREA`.
"""
from __future__ import annotations

import io
import logging
import re

from PIL import Image

from ...schemas import (
    BannerGeometryMetrics,
    DrugClass,
    OcrBox,
    ParsedCreative,
    RuleId,
    Severity,
    Violation,
)

logger = logging.getLogger(__name__)

_MIN_AREA_PCT_DRUG = 5.0
_MIN_AREA_PCT_BAD = 10.0
_MIN_CONTRAST_RATIO = 3.0
_MAX_CONTRAST_SAMPLES = 100_000

_DISCLAIMER_SUBSTRINGS = (
    "противопоказан",
    "специалист",
    "врач",
    "не является лекарств",
    "лекарственным средством",
)
_BAD_WORD_RE = re.compile(r"\bбад\b", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")

_SRGB_LUT: tuple[float, ...] = tuple(
    (v / 255.0) / 12.92
    if (v / 255.0) <= 0.04045
    else (((v / 255.0) + 0.055) / 1.055) ** 2.4
    for v in range(256)
)


def _normalize_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text.lower().replace("ё", "е")).strip()


def _is_disclaimer_box(box: OcrBox) -> bool:
    normalized = _normalize_text(box.text)
    if not normalized:
        return False
    if any(phrase in normalized for phrase in _DISCLAIMER_SUBSTRINGS):
        return True
    return bool(_BAD_WORD_RE.search(normalized))


def _clamp_box(box: OcrBox, width: int, height: int) -> tuple[int, int, int, int] | None:
    x1 = max(0, min(width, min(box.x1, box.x2)))
    x2 = max(0, min(width, max(box.x1, box.x2)))
    y1 = max(0, min(height, min(box.y1, box.y2)))
    y2 = max(0, min(height, max(box.y1, box.y2)))
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _union_area_px(rects: list[tuple[int, int, int, int]]) -> int:
    """Compute exact union area of axis-aligned rectangles via x-sweep line."""
    if not rects:
        return 0
    xs = sorted({x for x1, _, x2, _ in rects for x in (x1, x2)})
    total = 0
    for left, right in zip(xs, xs[1:], strict=False):
        if right <= left:
            continue
        intervals = sorted((y1, y2) for x1, y1, x2, y2 in rects if x1 <= left and x2 >= right)
        if not intervals:
            continue
        cur_y1, cur_y2 = intervals[0]
        covered_y = 0
        for y1, y2 in intervals[1:]:
            if y1 <= cur_y2:
                cur_y2 = max(cur_y2, y2)
            else:
                covered_y += cur_y2 - cur_y1
                cur_y1, cur_y2 = y1, y2
        covered_y += cur_y2 - cur_y1
        total += (right - left) * covered_y
    return total


def _to_rgb_white_bg(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba).convert("RGB")
    return img.convert("RGB")


def _box_contrast_ratio(
    rgb: Image.Image,
    rect: tuple[int, int, int, int],
    *,
    source_size: tuple[int, int],
) -> float | None:
    img_w, img_h = rgb.size
    src_w, src_h = source_size
    x1, y1, x2, y2 = rect
    if (img_w, img_h) != (src_w, src_h) and src_w > 0 and src_h > 0:
        sx = img_w / src_w
        sy = img_h / src_h
        x1 = max(0, min(img_w, int(round(x1 * sx))))
        x2 = max(0, min(img_w, int(round(x2 * sx))))
        y1 = max(0, min(img_h, int(round(y1 * sy))))
        y2 = max(0, min(img_h, int(round(y2 * sy))))
    else:
        x1 = max(0, min(img_w, x1))
        x2 = max(0, min(img_w, x2))
        y1 = max(0, min(img_h, y1))
        y2 = max(0, min(img_h, y2))
    if x2 <= x1 or y2 <= y1:
        return None

    raw = rgb.crop((x1, y1, x2, y2)).tobytes()
    total_px = len(raw) // 3
    if total_px == 0:
        return None

    step = max(1, total_px // _MAX_CONTRAST_SAMPLES)
    lut = _SRGB_LUT
    lums = [
        0.2126 * lut[raw[i]] + 0.7152 * lut[raw[i + 1]] + 0.0722 * lut[raw[i + 2]]
        for i in range(0, len(raw), 3 * step)
    ]
    lums.sort()
    n = len(lums)
    # 0.5th / 99.5th percentile ignores isolated compression specks while still
    # capturing thin disclaimer text strokes against the box background.
    idx_lo = int(0.005 * (n - 1))
    idx_hi = (n - 1) - idx_lo
    lum_dark = lums[idx_lo]
    lum_light = lums[idx_hi]
    ratio = (lum_light + 0.05) / (lum_dark + 0.05)
    return max(1.0, ratio)


def _compute_min_contrast(
    image_bytes: bytes,
    rects: list[tuple[int, int, int, int]],
    source_size: tuple[int, int],
) -> float | None:
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = _to_rgb_white_bg(img)
    except Exception as exc:  # noqa: BLE001 — unreadable bytes should not abort geometry check
        logger.warning("banner_geometry: failed to decode image for contrast check: %s", exc)
        return None

    ratios: list[float] = []
    for rect in rects:
        ratio = _box_contrast_ratio(rgb, rect, source_size=source_size)
        if ratio is not None:
            ratios.append(ratio)
    return min(ratios) if ratios else None


def evaluate_banner_geometry(
    parsed: ParsedCreative,
    drug_class: DrugClass,
    image_bytes: bytes | None = None,
) -> tuple[BannerGeometryMetrics | None, list[Violation]]:
    """Measure disclaimer area share and WCAG contrast ratio from OCR boxes + pixels."""
    if parsed.image_size is None or not parsed.ocr_boxes:
        return None, []
    width, height = parsed.image_size
    if width <= 0 or height <= 0:
        return None, []

    required_pct = _MIN_AREA_PCT_BAD if drug_class == DrugClass.BAD else _MIN_AREA_PCT_DRUG
    article_ref = "ст. 25 ч. 1.1 ФЗ-38" if drug_class == DrugClass.BAD else "ст. 24 ч. 7 ФЗ-38"
    category_label = "БАД" if drug_class == DrugClass.BAD else "ЛС"

    matched_boxes: list[OcrBox] = []
    clamped_rects: list[tuple[int, int, int, int]] = []
    for box in parsed.ocr_boxes:
        if not _is_disclaimer_box(box):
            continue
        rect = _clamp_box(box, width, height)
        if rect is None:
            continue
        matched_boxes.append(box)
        clamped_rects.append(rect)

    if not clamped_rects:
        metrics = BannerGeometryMetrics(
            disclaimer_found=False,
            disclaimer_area_pct=0.0,
            required_area_pct=required_pct,
            min_contrast_ratio=None,
            passed=False,
            disclaimer_boxes=(),
        )
        violation = Violation(
            rule_id=RuleId.ART24_DISCLAIMER_AREA,
            severity=Severity.CRITICAL,
            quote=None,
            explanation=(
                f"На баннере не обнаружено обязательное предупреждение для {category_label} "
                f"(требуется не менее {required_pct:.0f}% рекламной площади по {article_ref})."
            ),
            suggested_fix=(
                f"Разместите читаемое обязательное предупреждение площадью не менее "
                f"{required_pct:.0f}% площади баннера."
            ),
            intent_hypothesis=(
                "Дизайнер не вынес обязательный дисклеймер в видимую текстовую область макета."
            ),
        )
        return metrics, [violation]

    union_px = _union_area_px(clamped_rects)
    raw_area_pct = (union_px / (width * height)) * 100.0
    area_pct = min(100.0, max(0.0, raw_area_pct))

    raw_contrast: float | None = None
    if image_bytes is not None:
        raw_contrast = _compute_min_contrast(image_bytes, clamped_rects, (width, height))
    min_contrast = round(raw_contrast, 2) if raw_contrast is not None else None

    area_ok = raw_area_pct >= required_pct
    contrast_ok = raw_contrast is None or raw_contrast >= _MIN_CONTRAST_RATIO
    metrics = BannerGeometryMetrics(
        disclaimer_found=True,
        disclaimer_area_pct=round(area_pct, 4),
        required_area_pct=required_pct,
        min_contrast_ratio=min_contrast,
        passed=area_ok and contrast_ok,
        disclaimer_boxes=tuple(matched_boxes),
    )

    quote_text = " ".join(box.text.strip() for box in matched_boxes if box.text.strip()) or None
    violations: list[Violation] = []
    if not area_ok:
        violations.append(
            Violation(
                rule_id=RuleId.ART24_DISCLAIMER_AREA,
                severity=Severity.CRITICAL,
                quote=quote_text,
                explanation=(
                    f"Площадь обязательного предупреждения на баннере составляет "
                    f"{raw_area_pct:.1f}%, что меньше требуемых {required_pct:.0f}% "
                    f"для {category_label} ({article_ref})."
                ),
                suggested_fix=(
                    f"Увеличьте размер блока предупреждения минимум до {required_pct:.0f}% "
                    f"площади баннера (крупный читаемый шрифт)."
                ),
                intent_hypothesis=(
                    "Бренд минимизировал служебный текст, чтобы освободить место под основной визуал."
                ),
            )
        )
    if not contrast_ok and raw_contrast is not None:
        violations.append(
            Violation(
                rule_id=RuleId.ART24_DISCLAIMER_AREA,
                severity=Severity.WARNING,
                quote=quote_text,
                explanation=(
                    f"Низкая контрастность обязательного предупреждения на баннере "
                    f"({raw_contrast:.2f}:1 при минимуме {_MIN_CONTRAST_RATIO:.1f}:1 по WCAG) — "
                    f"текст может быть признан нечитаемым ({article_ref})."
                ),
                suggested_fix=(
                    "Увеличьте контраст между текстом предупреждения и фоном "
                    "(например, тёмный текст на светлой плашке с коэффициентом контрастности ≥ 3:1)."
                ),
                intent_hypothesis=(
                    "Дизайнер приглушил цвет дисклеймера, чтобы не отвлекать внимание от основного посыла."
                ),
            )
        )
    return metrics, violations


__all__ = ["evaluate_banner_geometry"]
