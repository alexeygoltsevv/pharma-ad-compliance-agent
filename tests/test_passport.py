"""Tests for HTML and PDF «Паспорт пре-чека» renderers."""
from __future__ import annotations

from datetime import UTC, datetime

import pymupdf

from pharma_ad_compliance.renderers.passport import (
    PassportMeta,
    render_passport_html,
    render_passport_pdf,
)
from pharma_ad_compliance.schemas import (
    BannerGeometryMetrics,
    BatchComplianceReport,
    BatchItemReport,
    CaseRef,
    ComplianceReport,
    DrugClass,
    OcrBox,
    RuleId,
    Severity,
    Violation,
)

_LEGAL_NOTICE = (
    "Предварительная автоматизированная проверка; "
    "не заменяет финальное согласование MLR и юридическую экспертизу"
)


def _meta(**overrides: object) -> PassportMeta:
    defaults: dict[str, object] = {
        "passport_id": "PASS-2026-0001",
        "generated_at": datetime(2026, 12, 24, 15, 30, tzinfo=UTC),
        "creative_sha256": "a" * 64,
        "org_name": "АО Фарма-Тест",
        "brand_name": "КардиоПлюс",
        "product_name": "КардиоПлюс Форте",
        "ohlp_version": "ОХЛП v3.4 (ГРЛС 2026-10-01)",
        "waiver_note": "Согласовано временное размещение до обновления макета",
    }
    defaults.update(overrides)
    return PassportMeta(**defaults)  # type: ignore[arg-type]


def _sample_report(num_violations: int = 2) -> ComplianceReport:
    violations: list[Violation] = [
        Violation(
            rule_id=RuleId.BRAND_STOPWORD,
            severity=Severity.CRITICAL,
            quote="чудо-таблетка",
            explanation="Слово входит во внутренний стоп-лист бренда.",
            suggested_fix="Удалите запрещённую формулировку.",
            intent_hypothesis="Усилить эмоциональный отклик аудитории.",
        ),
    ]
    for i in range(max(0, num_violations - 1)):
        violations.append(
            Violation(
                rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
                severity=Severity.CRITICAL if i == 0 else Severity.WARNING,
                quote=f"гарантирует эффект #{i + 1}",
                explanation=(
                    "Запрещено гарантировать положительное действие, безопасность и эффективность "
                    f"лекарственного препарата (проверка #{i + 1}, ст. 24 ч. 1 п. 8 ФЗ-38)."
                ),
                suggested_fix="способствует поддержанию нормального состояния",
                intent_hypothesis="Подчеркнуть выраженность эффекта препарата.",
                precedents=(
                    CaseRef(
                        case_id=f"fas-test-{i + 1}",
                        date="2024-05-10",
                        party="ООО ТестФарма",
                        fine_rub=200000,
                        source="fas",
                        url="javascript:alert(1)" if i == 0 else "https://fas.gov.ru/case",
                        short_quote="Гарантированное действие без побочных эффектов",
                    ),
                ),
            )
        )
    geometry = BannerGeometryMetrics(
        disclaimer_found=True,
        disclaimer_area_pct=3.2,
        required_area_pct=5.0,
        min_contrast_ratio=2.4,
        passed=False,
        disclaimer_boxes=(
            OcrBox(
                text="Имеются противопоказания",
                x1=10,
                y1=80,
                x2=190,
                y2=96,
                confidence=0.95,
            ),
        ),
    )
    return ComplianceReport(
        creative_id="cr-42",
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="КардиоПлюс Форте — чудо-таблетка, гарантирует эффект #1.",
        violations=violations,
        banner_geometry=geometry,
    )


def test_render_passport_html_includes_stamp_ohlp_geometry_waiver_and_escapes_xss() -> None:
    meta = _meta(
        org_name='<script>alert("org")</script>',
        brand_name='<img src=x onerror="alert(1)">',
        product_name="<b>Препарат</b>",
        ohlp_version="ОХЛП v3.4 <script>bad()</script>",
        waiver_note='Waiver <svg onload="alert(2)"> разрешён',
    )
    report = _sample_report(num_violations=2)
    report.extracted_text = 'Текст <script>alert("creative")</script> чудо-таблетка'

    html = render_passport_html(report, meta)

    assert meta.creative_sha256 in html
    assert "ОХЛП v3.4" in html
    assert "3.2%" in html
    assert "2.40:1" in html
    assert "Waiver" in html
    assert "разрешён" in html
    assert _LEGAL_NOTICE in html
    # BRAND_STOPWORD is internal MLR policy, not FZ-38.
    assert "редполитика бренда (MLR) ФЗ-38" not in html
    assert "редполитика бренда (MLR)" in html
    # All raw HTML/JS payloads must be escaped or stripped.
    assert "<script>" not in html
    assert "<img src=x" not in html
    assert "<svg onload" not in html
    assert 'href="javascript:' not in html
    assert "&lt;script&gt;alert(&quot;org&quot;)&lt;/script&gt;" in html
    assert "&lt;script&gt;alert(&quot;creative&quot;)&lt;/script&gt;" in html


def test_render_passport_pdf_produces_valid_multipage_pdf_bytes() -> None:
    meta = _meta()
    report = _sample_report(num_violations=18)

    pdf_bytes = render_passport_pdf(report, meta)

    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF-")

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        assert doc.page_count >= 2
        extracted = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()

    assert "\ufffd" not in extracted
    assert "Паспорт пре-чека" in extracted
    assert "ТРЕБУЕТ ДОРАБОТКИ" in extracted
    assert meta.creative_sha256 in extracted
    assert "ОХЛП v3.4" in extracted
    assert "Предварительная автоматизированная проверка" in extracted
    assert "не заменяет финальное согласование MLR" in extracted


def test_render_passport_supports_batch_banner_report() -> None:
    meta = _meta(waiver_note=None)
    ok_report = ComplianceReport(
        creative_id="b-1",
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="Имеются противопоказания, проконсультируйтесь со специалистом.",
        violations=[],
        banner_geometry=BannerGeometryMetrics(
            disclaimer_found=True,
            disclaimer_area_pct=6.5,
            required_area_pct=5.0,
            min_contrast_ratio=7.2,
            passed=True,
        ),
    )
    bad_report = _sample_report(num_violations=2)
    batch = BatchComplianceReport(
        batch_id="batch-2026-01",
        items=(
            BatchItemReport(
                filename="1080x1080.png",
                image_size=(1080, 1080),
                report=ok_report,
            ),
            BatchItemReport(
                filename="300x600.png",
                image_size=(300, 600),
                report=bad_report,
            ),
            BatchItemReport(
                filename="broken<script>.png",
                image_size=None,
                report=None,
                error="Corrupt image <img src=x onerror=alert(1)>",
            ),
        ),
    )

    html = render_passport_html(batch, meta)
    assert "1080x1080.png" in html
    assert "300x600.png" in html
    assert "broken&lt;script&gt;.png" in html
    assert "<script>" not in html
    assert "<img src=x" not in html
    assert "1080x1080" in html
    assert "300x600" in html
    assert "6.5%" in html
    assert "3.2%" in html
    assert _LEGAL_NOTICE in html

    pdf_bytes = render_passport_pdf(batch, meta)
    assert pdf_bytes.startswith(b"%PDF-")
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        extracted = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()

    assert "1080x1080.png" in extracted
    assert "300x600.png" in extracted
    assert "broken<script>.png" in extracted
    assert "1080x1080" in extracted
    assert "300x600" in extracted
    assert "Предварительная автоматизированная проверка" in extracted


def test_render_passport_incomplete_single_report_warns_in_html_and_pdf() -> None:
    meta = _meta(waiver_note=None)
    report = ComplianceReport(
        creative_id="inc-1",
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="Текст без критичных нарушений.",
        violations=[],
        diagnostics={
            "failed_checkers": ["ohlp_matcher", "banner_geometry<script>"],
            "banner_contrast_unavailable": True,
        },
    )

    html = render_passport_html(report, meta)
    assert "СООТВЕТСТВУЕТ" not in html
    assert "ПРОВЕРКА НЕПОЛНАЯ" in html
    assert "ohlp_matcher" in html
    assert "banner_geometry&lt;script&gt;" in html
    assert "<script>" not in html
    assert "verdict-warn" in html
    assert "контрастност" in html.lower()

    pdf_bytes = render_passport_pdf(report, meta)
    assert pdf_bytes.startswith(b"%PDF-")
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        extracted = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()

    assert "СООТВЕТСТВУЕТ" not in extracted
    assert "ПРОВЕРКА НЕПОЛНАЯ" in extracted
    assert "ohlp_matcher" in extracted
    assert "banner_geometry<script>" in extracted


def test_render_passport_incomplete_batch_report_warns_instead_of_compliant() -> None:
    meta = _meta(waiver_note=None)
    clean = ComplianceReport(
        creative_id="b-ok",
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="Имеются противопоказания.",
        violations=[],
    )
    incomplete = ComplianceReport(
        creative_id="b-inc",
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="Имеются противопоказания.",
        violations=[],
        diagnostics={"failed_checkers": ["ohlp_matcher"]},
    )
    batch = BatchComplianceReport(
        batch_id="batch-incomplete",
        items=(
            BatchItemReport(filename="ok.png", image_size=(1080, 1080), report=clean),
            BatchItemReport(filename="partial.png", image_size=(300, 600), report=incomplete),
        ),
    )

    html = render_passport_html(batch, meta)
    assert "СООТВЕТСТВУЕТ" not in html
    assert "ПРОВЕРКА НЕПОЛНАЯ" in html
    assert "НЕПОЛНАЯ" in html
    assert "ohlp_matcher" in html
    assert "verdict-warn" in html

    pdf_bytes = render_passport_pdf(batch, meta)
    assert pdf_bytes.startswith(b"%PDF-")
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        extracted = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()

    assert "СООТВЕТСТВУЕТ" not in extracted
    assert "ПРОВЕРКА НЕПОЛНАЯ" in extracted
    assert "ohlp_matcher" in extracted


def test_render_passport_cites_art25_for_bad_disclaimer_and_no_fz38_for_stopword() -> None:
    meta = _meta(waiver_note=None)
    report = ComplianceReport(
        creative_id="bad-1",
        source_kind="image",
        drug_class=DrugClass.BAD,
        extracted_text="БАД чудо-средство.",
        violations=[
            Violation(
                rule_id=RuleId.BRAND_STOPWORD,
                severity=Severity.WARNING,
                quote="чудо-средство",
                explanation="Внутренний стоп-лист бренда.",
            ),
            Violation(
                rule_id=RuleId.ART24_DISCLAIMER_AREA,
                severity=Severity.CRITICAL,
                quote="БАД. Не является лекарственным средством.",
                explanation="Площадь предупреждения недостаточна.",
            ),
        ],
    )
    html = render_passport_html(report, meta)
    assert "редполитика бренда (MLR) ФЗ-38" not in html
    assert "редполитика бренда (MLR)" in html
    assert "ст. 25 ч. 1.1 (площадь ≥ 10%) ФЗ-38" in html
    assert "ст. 24 ч. 7 (площадь ≥ 5%)" not in html

    pdf_bytes = render_passport_pdf(report, meta)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        extracted = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()
    assert "ст. 25 ч. 1.1" in extracted
    assert "10%" in extracted
    assert "редполитика бренда (MLR) ФЗ-38" not in extracted
