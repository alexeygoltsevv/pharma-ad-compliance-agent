from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from pharma_ad_compliance.schemas import (
    BannerGeometryMetrics,
    BatchComplianceReport,
    BatchImageCreative,
    BatchItemReport,
    CaseRef,
    ComplianceReport,
    Creative,
    DocxCreative,
    DrugClass,
    ImageCreative,
    OcrBox,
    OhlpSection,
    ParsedCreative,
    PdfCreative,
    PptxCreative,
    ProductContext,
    RewriteScore,
    RewriteVariant,
    RuleId,
    Severity,
    TextCreative,
    UrlCreative,
    Violation,
)

CreativeAdapter: TypeAdapter[Creative] = TypeAdapter(Creative)


def test_text_creative_requires_non_empty_text():
    with pytest.raises(ValidationError):
        TextCreative(text="")


def test_creative_discriminator_dispatches_correctly():
    text = CreativeAdapter.validate_python({"kind": "text", "text": "hello"})
    img = CreativeAdapter.validate_python({"kind": "image", "image_path": "/tmp/x.png"})
    url = CreativeAdapter.validate_python({"kind": "url", "url": "https://example.com/ad"})
    pdf = CreativeAdapter.validate_python({"kind": "pdf", "pdf_path": "/tmp/x.pdf"})

    assert isinstance(text, TextCreative)
    assert isinstance(img, ImageCreative) and img.image_path == Path("/tmp/x.png")
    assert isinstance(url, UrlCreative) and str(url.url).startswith("https://")
    assert isinstance(pdf, PdfCreative) and pdf.pdf_path == Path("/tmp/x.pdf")


def test_unknown_kind_rejected():
    with pytest.raises(ValidationError):
        CreativeAdapter.validate_python({"kind": "video", "text": "x"})


def test_severity_rank_ordering():
    assert Severity.CRITICAL.rank < Severity.WARNING.rank < Severity.RECOMMENDATION.rank


def test_violation_minimal_payload():
    v = Violation(
        rule_id=RuleId.ART24_P5_MANDATORY_DISCLAIMER,
        severity=Severity.CRITICAL,
        explanation="Отсутствует обязательное предупреждение.",
    )
    assert v.quote is None
    assert v.suggested_fix is None


def test_compliance_report_is_compliant_flag():
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        violations=[
            Violation(
                rule_id=RuleId.ART24_OTHER,
                severity=Severity.RECOMMENDATION,
                explanation="Лучше переформулировать.",
            )
        ],
    )
    assert report.is_compliant is True


def test_compliance_report_critical_marks_noncompliant():
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        violations=[
            Violation(
                rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
                severity=Severity.CRITICAL,
                explanation="...",
            )
        ],
    )
    assert report.is_compliant is False
    assert report.by_severity(Severity.CRITICAL)


def test_violation_is_frozen():
    v = Violation(
        rule_id=RuleId.ART24_OTHER,
        severity=Severity.WARNING,
        explanation="...",
    )
    with pytest.raises(ValidationError):
        v.severity = Severity.CRITICAL  # type: ignore[misc]


def test_violation_is_hashable():
    """Aggregator dedupes by tuple keys derived from Violation — must hash cleanly."""
    v1 = Violation(
        rule_id=RuleId.ART24_OTHER,
        severity=Severity.WARNING,
        quote="x",
        explanation="...",
    )
    v2 = Violation(
        rule_id=RuleId.ART24_OTHER,
        severity=Severity.WARNING,
        quote="x",
        explanation="...",
    )
    # hash + put in dict/set without TypeError.
    assert hash(v1) == hash(v2)
    bucket = {v1: 1}
    bucket[v2] = 2  # same hash → may stay one or two slots, but must not raise
    assert {v1, v2}  # set construction


def test_violation_intent_hypothesis_defaults_to_none():
    """New `intent_hypothesis` field is optional — old payloads (without it) still validate."""
    v = Violation(
        rule_id=RuleId.ART24_OTHER,
        severity=Severity.WARNING,
        explanation="...",
    )
    assert v.intent_hypothesis is None


def test_violation_intent_hypothesis_roundtrips():
    """When set, intent_hypothesis survives JSON dump → load and stays on the model."""
    v = Violation(
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        severity=Severity.CRITICAL,
        quote="полностью безопасен",
        explanation="Гарантия безопасности запрещена ч. 1 п. 8 ст. 24.",
        suggested_fix="хорошо переносится по данным КИ",
        intent_hypothesis=(
            "Бренд снимал страх побочки — дал абсолютное утверждение вместо описания "
            "профиля переносимости."
        ),
    )
    assert v.intent_hypothesis is not None
    assert v.intent_hypothesis.startswith("Бренд снимал страх")
    restored = Violation.model_validate_json(v.model_dump_json())
    assert restored.intent_hypothesis == v.intent_hypothesis
    # Round-trip via dict too (the pipeline frequently goes through model_dump).
    restored2 = Violation.model_validate(v.model_dump())
    assert restored2 == v


def test_compliance_report_diagnostics_default_empty():
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
    )
    assert report.diagnostics == {}


def test_compliance_report_with_failed_checkers_roundtrips():
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        diagnostics={"failed_checkers": ["art24_p1_minors", "art24_other"]},
    )
    payload = report.model_dump_json()
    restored = ComplianceReport.model_validate_json(payload)
    assert restored.diagnostics == {
        "failed_checkers": ["art24_p1_minors", "art24_other"]
    }


def test_case_ref_minimal_payload():
    ref = CaseRef(
        case_id="2020-09-07-bionorica-canephron",
        date="2020-09-07",
        party="Бионорика",
        source="fas",
    )
    assert ref.fine_rub is None
    assert ref.url is None
    assert ref.short_quote is None


def test_case_ref_full_payload_roundtrips():
    ref = CaseRef(
        case_id="2020-09-07-bionorica-canephron",
        date="2020-09-07",
        party="Бионорика",
        fine_rub=200000,
        source="fas",
        url="https://example.com/x",
        short_quote="Канефрон Н — гарантия эффекта",
    )
    restored = CaseRef.model_validate_json(ref.model_dump_json())
    assert restored == ref


def test_case_ref_source_literal_validated():
    with pytest.raises(ValidationError):
        CaseRef(
            case_id="x", date="2020-01-01", party="x",
            source="invalid-source",  # type: ignore[arg-type]
        )


def test_case_ref_is_frozen():
    ref = CaseRef(case_id="x", date="2020-01-01", party="x", source="approved")
    with pytest.raises(ValidationError):
        ref.party = "y"  # type: ignore[misc]


def test_violation_precedents_default_empty():
    """Existing payloads (without `precedents`) still validate cleanly.

    Stored as a tuple (not list) so Violation stays hashable for aggregator
    dedup; old payloads emit `[]` in JSON and pydantic coerces transparently.
    """
    v = Violation(
        rule_id=RuleId.ART24_OTHER,
        severity=Severity.WARNING,
        explanation="...",
    )
    assert v.precedents == ()
    # JSON-shape stays array — pydantic serializes tuples as JSON arrays.
    import json as _json
    payload = _json.loads(v.model_dump_json())
    assert payload["precedents"] == []


def test_violation_precedents_roundtrip():
    ref = CaseRef(
        case_id="2024-05-07-nizhfarm-artra",
        date="2024-05-07",
        party="Нижфарм",
        fine_rub=None,
        source="fas",
    )
    v = Violation(
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        severity=Severity.CRITICAL,
        explanation="...",
        precedents=[ref],
    )
    restored = Violation.model_validate_json(v.model_dump_json())
    assert len(restored.precedents) == 1
    assert restored.precedents[0] == ref


# ─── RewriteScore / RewriteVariant / report auto-populate ────────────────────


def _valid_breakdown(total: int = 80) -> dict[str, int]:
    base, rem = divmod(total, 5)
    return {
        "concreteness": base + (1 if rem > 0 else 0),
        "mechanism": base + (1 if rem > 1 else 0),
        "jtbd": base + (1 if rem > 2 else 0),
        "voice_and_structure": base + (1 if rem > 3 else 0),
        "register": base,
    }


def test_rewrite_score_happy_path():
    bd = _valid_breakdown(80)
    score = RewriteScore(total=sum(bd.values()), breakdown=bd, notes="ok")
    assert score.total == 80
    assert set(score.breakdown.keys()) == {
        "concreteness", "mechanism", "jtbd", "voice_and_structure", "register"
    }


def test_rewrite_score_rejects_total_sum_mismatch():
    bd = _valid_breakdown(60)
    with pytest.raises(ValidationError):
        RewriteScore(total=90, breakdown=bd, notes="")  # 60 != 90


def test_rewrite_score_rejects_missing_key():
    bd = _valid_breakdown(60)
    bd.pop("register")
    with pytest.raises(ValidationError):
        RewriteScore(total=sum(bd.values()), breakdown=bd, notes="")


def test_rewrite_score_rejects_extra_key():
    bd = _valid_breakdown(60)
    bd["extra_key"] = 5
    with pytest.raises(ValidationError):
        RewriteScore(total=sum(bd.values()), breakdown=bd, notes="")


def test_rewrite_score_rejects_out_of_range_subscore():
    bd = _valid_breakdown(60)
    bd["concreteness"] = 25  # > 20
    with pytest.raises(ValidationError):
        RewriteScore(total=sum(bd.values()), breakdown=bd, notes="")


def test_rewrite_score_rejects_negative_subscore():
    bd = _valid_breakdown(60)
    bd["jtbd"] = -1
    with pytest.raises(ValidationError):
        RewriteScore(total=sum(bd.values()), breakdown=bd, notes="")


def test_rewrite_score_is_frozen():
    bd = _valid_breakdown(50)
    score = RewriteScore(total=sum(bd.values()), breakdown=bd, notes="")
    with pytest.raises(ValidationError):
        score.total = 10  # type: ignore[misc]


def test_rewrite_variant_roundtrip():
    bd = _valid_breakdown(70)
    score = RewriteScore(total=sum(bd.values()), breakdown=bd, notes="solid")
    variant = RewriteVariant(
        text="Переписанный текст",
        frame="mechanism",
        compliance_passed=True,
        recheck_violations=(),
        quality_score=score,
    )
    restored = RewriteVariant.model_validate_json(variant.model_dump_json())
    assert restored == variant
    assert restored.quality_score is not None
    assert restored.quality_score.total == 70


def test_rewrite_variant_with_recheck_violations_roundtrip():
    rv = Violation(
        rule_id=RuleId.ART24_OTHER,
        severity=Severity.WARNING,
        explanation="осталась мелочь",
    )
    variant = RewriteVariant(
        text="x",
        frame="jtbd",
        compliance_passed=False,
        recheck_violations=(rv,),
    )
    restored = RewriteVariant.model_validate_json(variant.model_dump_json())
    assert restored.compliance_passed is False
    assert len(restored.recheck_violations) == 1
    assert restored.recheck_violations[0].rule_id is RuleId.ART24_OTHER


def test_rewrite_variant_rejects_unknown_frame():
    with pytest.raises(ValidationError):
        RewriteVariant(text="x", frame="random-frame", compliance_passed=True)  # type: ignore[arg-type]


def test_compliance_report_autopopulates_rewritten_text_from_best_variant():
    """Best = compliance_passed first, then highest quality_score.total."""
    low_bd = _valid_breakdown(40)
    high_bd = _valid_breakdown(85)
    low = RewriteVariant(
        text="LOW quality, passed",
        frame="mechanism",
        compliance_passed=True,
        quality_score=RewriteScore(total=40, breakdown=low_bd, notes=""),
    )
    high_failed = RewriteVariant(
        text="HIGH quality but failed",
        frame="jtbd",
        compliance_passed=False,
        recheck_violations=(
            Violation(
                rule_id=RuleId.ART24_OTHER,
                severity=Severity.WARNING,
                explanation="x",
            ),
        ),
        quality_score=RewriteScore(total=85, breakdown=high_bd, notes=""),
    )
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        rewrite_variants=(low, high_failed),
    )
    # Passing variant wins over failed-with-higher-score one.
    assert report.rewritten_text == "LOW quality, passed"


def test_compliance_report_autopopulate_uses_highest_score_among_passers():
    mid = RewriteVariant(
        text="MID",
        frame="mechanism",
        compliance_passed=True,
        quality_score=RewriteScore(
            total=sum(_valid_breakdown(60).values()),
            breakdown=_valid_breakdown(60),
            notes="",
        ),
    )
    top = RewriteVariant(
        text="TOP",
        frame="jtbd",
        compliance_passed=True,
        quality_score=RewriteScore(
            total=sum(_valid_breakdown(90).values()),
            breakdown=_valid_breakdown(90),
            notes="",
        ),
    )
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        rewrite_variants=(mid, top),
    )
    assert report.rewritten_text == "TOP"


def test_compliance_report_does_not_overwrite_explicit_rewritten_text():
    bd = _valid_breakdown(80)
    variant = RewriteVariant(
        text="auto-populated",
        frame="mechanism",
        compliance_passed=True,
        quality_score=RewriteScore(total=sum(bd.values()), breakdown=bd, notes=""),
    )
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        rewritten_text="manually set",
        rewrite_variants=(variant,),
    )
    assert report.rewritten_text == "manually set"


def test_compliance_report_with_no_variants_keeps_rewritten_text_none():
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        rewrite_variants=(),
    )
    assert report.rewritten_text is None


def test_compliance_report_rewrite_variants_roundtrip():
    bd = _valid_breakdown(75)
    variant = RewriteVariant(
        text="x",
        frame="benefit",
        compliance_passed=True,
        quality_score=RewriteScore(total=sum(bd.values()), breakdown=bd, notes="ok"),
    )
    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="...",
        rewrite_variants=(variant,),
    )
    restored = ComplianceReport.model_validate_json(report.model_dump_json())
    assert len(restored.rewrite_variants) == 1
    assert restored.rewrite_variants[0].frame == "benefit"
    assert restored.rewrite_variants[0].quality_score is not None
    assert restored.rewrite_variants[0].quality_score.total == 75
    assert restored.rewritten_text == "x"


# ─── Release 1 expanded creatives, product context, rules, batch/banner ──────


def test_new_creative_kinds_dispatch_correctly():
    docx_c = CreativeAdapter.validate_python({"kind": "docx", "docx_path": "/tmp/a.docx"})
    pptx_c = CreativeAdapter.validate_python({"kind": "pptx", "pptx_path": "/tmp/b.pptx"})
    batch_c = CreativeAdapter.validate_python(
        {"kind": "batch_images", "image_paths": ["/tmp/1.png", "/tmp/2.png"]}
    )

    assert isinstance(docx_c, DocxCreative) and docx_c.docx_path == Path("/tmp/a.docx")
    assert isinstance(pptx_c, PptxCreative) and pptx_c.pptx_path == Path("/tmp/b.pptx")
    assert isinstance(batch_c, BatchImageCreative)
    assert batch_c.image_paths == (Path("/tmp/1.png"), Path("/tmp/2.png"))


def test_batch_image_creative_rejects_empty_paths():
    with pytest.raises(ValidationError):
        BatchImageCreative(image_paths=())


def test_parsed_creative_accepts_docx_and_pptx_source_kinds():
    assert ParsedCreative(source_kind="docx", extracted_text="ok").source_kind == "docx"
    assert ParsedCreative(source_kind="pptx", extracted_text="ok").source_kind == "pptx"


def test_product_context_and_ohlp_section_identity_and_roundtrip():
    from pharma_ad_compliance.rag.ohlp_parser import OhlpSection as RagOhlpSection

    assert OhlpSection is RagOhlpSection
    sec = OhlpSection(code="4.1", title="Показания", content="Симптоматическая терапия")
    ctx = ProductContext(
        product_id="prod-1",
        name="ТестФарм",
        inn="ибупрофен",
        drug_class=DrugClass.OTC,
        ohlp_version_label="2026-01",
        ohlp_sections=(sec,),
        stopwords=("панацея", "100% гарантия"),
    )
    restored = ProductContext.model_validate_json(ctx.model_dump_json())
    assert restored == ctx
    assert hash(ctx) == hash(restored)
    with pytest.raises(ValidationError):
        ctx.name = "other"  # type: ignore[misc]


def test_expanded_rule_ids_present():
    expected = {
        "OHLP_MISMATCH",
        "BRAND_STOPWORD",
        "ART5_COMPARISON",
        "ART25_BAD",
        "ART18_1_ERIR",
        "ART24_DISCLAIMER_AREA",
    }
    assert expected.issubset({r.value for r in RuleId})


def test_banner_geometry_metrics_validation_and_report_default():
    box = OcrBox(text="Имеются противопоказания", x1=0, y1=90, x2=100, y2=100, confidence=0.98)
    metrics = BannerGeometryMetrics(
        disclaimer_found=True,
        disclaimer_area_pct=6.5,
        required_area_pct=5.0,
        min_contrast_ratio=4.8,
        passed=True,
        disclaimer_boxes=(box,),
    )
    report = ComplianceReport(
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="текст",
        banner_geometry=metrics,
    )
    restored = ComplianceReport.model_validate_json(report.model_dump_json())
    assert restored.banner_geometry == metrics
    assert (
        ComplianceReport(source_kind="text", drug_class=DrugClass.OTC, extracted_text="x")
        .banner_geometry
        is None
    )
    with pytest.raises(ValidationError):
        BannerGeometryMetrics(
            disclaimer_found=True,
            disclaimer_area_pct=120.0,
            required_area_pct=5.0,
            passed=True,
        )
    with pytest.raises(ValidationError):
        BannerGeometryMetrics(
            disclaimer_found=True,
            disclaimer_area_pct=6.0,
            required_area_pct=5.0,
            min_contrast_ratio=0.5,
            passed=False,
        )


def test_batch_compliance_report_rollups():
    ok_report = ComplianceReport(
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="ok",
    )
    bad_report = ComplianceReport(
        source_kind="image",
        drug_class=DrugClass.OTC,
        extracted_text="bad",
        violations=[
            Violation(
                rule_id=RuleId.ART24_DISCLAIMER_AREA,
                severity=Severity.CRITICAL,
                explanation="Дисклеймер меньше 5% площади",
            ),
            Violation(
                rule_id=RuleId.ART18_1_ERIR,
                severity=Severity.WARNING,
                explanation="Нет erid",
            ),
        ],
    )
    all_ok = BatchComplianceReport(
        batch_id="b-ok",
        items=(BatchItemReport(filename="1.png", image_size=(300, 250), report=ok_report),),
    )
    assert all_ok.is_compliant is True
    assert all_ok.total_critical == 0
    assert all_ok.failed_items == 0

    mixed = BatchComplianceReport(
        batch_id="b-mixed",
        items=(
            BatchItemReport(filename="1.png", image_size=(300, 250), report=ok_report),
            BatchItemReport(filename="2.png", image_size=(728, 90), report=bad_report),
            BatchItemReport(filename="3.png", error="Не удалось прочитать изображение"),
        ),
    )
    assert mixed.is_compliant is False
    assert mixed.total_critical == 1
    assert mixed.failed_items == 1
    restored = BatchComplianceReport.model_validate_json(mixed.model_dump_json())
    assert restored.batch_id == "b-mixed"
    assert len(restored.items) == 3
