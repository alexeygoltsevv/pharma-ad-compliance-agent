"""Tests for pipeline optimization: batch recheck, parallel verify+score, and progress events."""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image

from pharma_ad_compliance import pipeline as pipeline_mod
from pharma_ad_compliance.agents.parser_agent import MAX_BATCH_FILES, ParserInputError
from pharma_ad_compliance.auth import TenantScope
from pharma_ad_compliance.rag.retriever import RetrievedContext
from pharma_ad_compliance.schemas import (
    CaseRef,
    DrugClass,
    ImageCreative,
    OcrBox,
    OhlpSection,
    ParsedCreative,
    ProductContext,
    RewriteScore,
    RuleId,
    Severity,
    TextCreative,
    Violation,
)
from pharma_ad_compliance.schemas.events import PipelineEvent


def _parsed(text: str = "Оригинальный креатив") -> ParsedCreative:
    return ParsedCreative(source_kind="text", extracted_text=text)


def _violation(quote: str = "гарантирует результат") -> Violation:
    return Violation(
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        severity=Severity.CRITICAL,
        quote=quote,
        explanation="Гарантия эффекта запрещена ч. 1 п. 8 ст. 24.",
        suggested_fix="способствует улучшению состояния",
    )


def _score(total: int = 80) -> RewriteScore:
    base, rem = divmod(total, 5)
    breakdown = {
        "concreteness": base + (1 if rem > 0 else 0),
        "mechanism": base + (1 if rem > 1 else 0),
        "jtbd": base + (1 if rem > 2 else 0),
        "voice_and_structure": base + (1 if rem > 3 else 0),
        "register": base,
    }
    return RewriteScore(
        total=sum(breakdown.values()),
        breakdown=breakdown,
        notes="ok",
    )


def _install_base_stubs(monkeypatch, *, checkers=None, variants=None) -> None:
    async def fake_parse(_creative):
        return _parsed("Оригинальный креатив")

    async def fake_classify(_parsed_arg):
        return DrugClass.OTC

    async def fake_rewrite_variants(*, frames, **_kwargs):
        if variants is not None:
            return variants
        return [(f"{frame.upper()} rewrite", frame) for frame in frames]

    if checkers is None:
        async def fake_checker(_parsed_arg, _drug_class, **_kwargs):
            return [_violation()]

        checkers = (fake_checker,)

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse)
    monkeypatch.setattr(pipeline_mod.drug_classifier_agent, "classify", fake_classify)
    monkeypatch.setattr(pipeline_mod, "ALL_CHECKERS", checkers)
    monkeypatch.setattr(pipeline_mod.editor_agent, "rewrite_variants", fake_rewrite_variants)


async def test_run_compliance_runs_recheck_and_scoring_concurrently(monkeypatch):
    """Both recheck_rewrite and score_rewrite must start before either finishes."""
    _install_base_stubs(monkeypatch, variants=[("MECHANISM rewrite", "mechanism")])

    recheck_started = asyncio.Event()
    score_started = asyncio.Event()

    async def barrier_recheck(**_kwargs):
        recheck_started.set()
        await asyncio.wait_for(score_started.wait(), timeout=2.0)
        return []

    async def barrier_score(**_kwargs):
        score_started.set()
        await asyncio.wait_for(recheck_started.wait(), timeout=2.0)
        return _score(85)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", barrier_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", barrier_score)

    report = await pipeline_mod.run_compliance(TextCreative(text="Тест"))
    assert len(report.rewrite_variants) == 1
    assert report.rewrite_variants[0].compliance_passed is True
    assert report.rewrite_variants[0].quality_score is not None
    assert report.rewrite_variants[0].quality_score.total == 85


async def test_run_compliance_uses_batch_recheck_by_default_and_strict_mode_when_env_set(
    monkeypatch,
):
    """Default calls batch recheck once per variant; PHARMA_AD_STRICT_RECHECK=1 uses ALL_CHECKERS."""
    checker_calls: list[str] = []

    def _make_checker(name: str):
        async def _checker(parsed_arg, _drug_class, **_kwargs):
            checker_calls.append(f"{name}:{parsed_arg.extracted_text}")
            if parsed_arg.extracted_text == "Оригинальный креатив" and name == "c0":
                return [_violation()]
            return []

        _checker.__module__ = f"pharma_ad_compliance.agents.rule_checkers.{name}"
        _checker.__qualname__ = f"{name}.check"
        return _checker

    six_checkers = tuple(_make_checker(f"c{i}") for i in range(6))
    _install_base_stubs(monkeypatch, checkers=six_checkers)

    batch_calls = 0

    async def fake_batch_recheck(**_kwargs):
        nonlocal batch_calls
        batch_calls += 1
        return []

    async def fake_score(**_kwargs):
        return _score(75)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", fake_batch_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", fake_score)

    # Default mode: 6 initial checker calls + 3 batch recheck calls (not 18).
    monkeypatch.delenv("PHARMA_AD_STRICT_RECHECK", raising=False)
    await pipeline_mod.run_compliance(TextCreative(text="Тест"))
    assert batch_calls == 3
    assert len(checker_calls) == 6

    # Strict mode: 0 batch recheck calls + 6 initial + 18 recheck checker calls.
    batch_calls = 0
    checker_calls.clear()
    monkeypatch.setenv("PHARMA_AD_STRICT_RECHECK", "1")
    await pipeline_mod.run_compliance(TextCreative(text="Тест"))
    assert batch_calls == 0
    assert len(checker_calls) == 6 + 3 * 6


async def test_run_compliance_emits_ordered_progress_events(monkeypatch):
    """on_progress receives monotonic progress_pct ending at done/100 with per-checker updates."""
    def _make_checker(name: str):
        async def _checker(_parsed_arg, _drug_class, **_kwargs):
            return [_violation()] if name == "c0" else []

        _checker.__module__ = f"pharma_ad_compliance.agents.rule_checkers.{name}"
        _checker.__qualname__ = f"{name}.check"
        return _checker

    _install_base_stubs(
        monkeypatch,
        checkers=tuple(_make_checker(f"c{i}") for i in range(6)),
    )

    async def fake_recheck(**_kwargs):
        return []

    async def fake_score(**_kwargs):
        return _score(80)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", fake_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", fake_score)

    events: list[PipelineEvent] = []

    async def collect(event: PipelineEvent) -> None:
        events.append(event)

    await pipeline_mod.run_compliance(TextCreative(text="Тест"), on_progress=collect)

    assert len(events) > 0
    assert all(isinstance(e, PipelineEvent) for e in events)
    pcts = [e.progress_pct for e in events]
    assert pcts == sorted(pcts)
    assert pcts[0] >= 0
    assert events[-1].stage == "done"
    assert events[-1].status == "completed"
    assert events[-1].progress_pct == 100

    checker_progress = [
        e for e in events if e.stage == "checkers" and e.status == "progress"
    ]
    assert len(checker_progress) == 6
    assert [e.detail["completed"] for e in checker_progress] == [1, 2, 3, 4, 5, 6]
    assert all(e.detail["total"] == 6 for e in checker_progress)

    vs_events = [e for e in events if e.stage == "verify_and_score"]
    assert any(e.status == "progress" for e in vs_events)
    assert any(e.status == "completed" for e in vs_events)


async def test_run_compliance_tolerates_failing_checker_and_failing_progress_callback(
    monkeypatch,
):
    """Raising on_progress and a raising checker must not abort run_compliance."""
    async def good_checker(_parsed_arg, _drug_class, **_kwargs):
        return [_violation()]

    good_checker.__module__ = "pharma_ad_compliance.agents.rule_checkers.art24_p3_no_side_effects"
    good_checker.__qualname__ = "art24_p3_no_side_effects.check"

    async def bad_checker(_parsed_arg, _drug_class, **_kwargs):
        raise RuntimeError("boom checker")

    bad_checker.__module__ = "pharma_ad_compliance.agents.rule_checkers.art24_p1_minors"
    bad_checker.__qualname__ = "art24_p1_minors.check"

    _install_base_stubs(monkeypatch, checkers=(good_checker, bad_checker))

    async def fake_recheck(**_kwargs):
        return []

    async def fake_score(**_kwargs):
        return _score(90)

    monkeypatch.setattr(pipeline_mod.recheck_agent, "recheck_rewrite", fake_recheck)
    monkeypatch.setattr(pipeline_mod.quality_agent, "score_rewrite", fake_score)

    def broken_callback(_event: PipelineEvent) -> None:
        raise RuntimeError("ui socket closed")

    report = await pipeline_mod.run_compliance(
        TextCreative(text="Тест"),
        on_progress=broken_callback,
    )

    assert len(report.violations) == 1
    assert report.diagnostics["failed_checkers"] == ["art24_p1_minors"]
    assert len(report.rewrite_variants) == 3
    assert all(v.compliance_passed for v in report.rewrite_variants)


def _tiny_png_bytes(width: int = 200, height: int = 100) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), (255, 255, 255))
    img.save(buf, format="PNG")
    return buf.getvalue()


async def test_run_compliance_with_product_context_uses_product_drug_class_and_runs_ohlp_checker(
    monkeypatch,
):
    """When product_context sets a known drug_class, skip classifier and run ohlp_matcher."""
    classify_called = False
    ohlp_calls: list[dict[str, object]] = []

    async def fake_parse(_creative):
        return _parsed("Чудо-БАД для детей с 2 лет")

    async def fail_classify(_parsed_arg):
        nonlocal classify_called
        classify_called = True
        raise AssertionError("classifier must be skipped when product_context sets drug_class")

    async def empty_checker(_parsed_arg, _drug_class, **_kwargs):
        return []

    async def fake_ohlp_check(parsed_arg, drug_class, **kwargs):
        ohlp_calls.append(
            {
                "text": parsed_arg.extracted_text,
                "drug_class": drug_class,
                "product_context": kwargs.get("product_context"),
                "rag_context": kwargs.get("rag_context"),
            }
        )
        return [
            Violation(
                rule_id=RuleId.OHLP_MISMATCH,
                severity=Severity.CRITICAL,
                quote="для детей с 2 лет",
                explanation="По ОХЛП препарат разрешён с 12 лет.",
                suggested_fix="для взрослых и детей старше 12 лет",
            )
        ]

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse)
    monkeypatch.setattr(pipeline_mod.drug_classifier_agent, "classify", fail_classify)
    monkeypatch.setattr(pipeline_mod, "ALL_CHECKERS", (empty_checker,))
    monkeypatch.setattr(pipeline_mod.ohlp_matcher, "check", fake_ohlp_check)

    product_ctx = ProductContext(
        product_id=str(uuid4()),
        name="ТестПреп",
        drug_class=DrugClass.BAD,
        ohlp_version_label="v2.1",
        ohlp_sections=(
            OhlpSection(code="4.2", title="Дозировка", content="С 12 лет."),
        ),
        stopwords=("чудо-БАД",),
    )

    report = await pipeline_mod.run_compliance(
        TextCreative(text="Чудо-БАД для детей с 2 лет"),
        include_rewrite=False,
        product_context=product_ctx,
    )

    assert not classify_called
    assert report.drug_class == DrugClass.BAD
    assert len(ohlp_calls) == 1
    assert ohlp_calls[0]["drug_class"] == DrugClass.BAD
    assert ohlp_calls[0]["product_context"] == product_ctx
    assert any(v.rule_id == RuleId.OHLP_MISMATCH for v in report.violations)


async def test_run_compliance_injects_rag_context_and_degrades_on_retriever_error(
    monkeypatch,
):
    """Retriever results flow into checkers as rag_context; errors degrade gracefully."""
    seen_rag: list[str | None] = []

    async def fake_checker(_parsed_arg, _drug_class, **kwargs):
        seen_rag.append(kwargs.get("rag_context"))
        return []

    _install_base_stubs(monkeypatch, checkers=(fake_checker,))

    scope = TenantScope(
        org_id=uuid4(),
        user_id=uuid4(),
        role="reviewer",
        allowed_brand_ids=None,
    )
    prod_id = uuid4()

    class GoodRetriever:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        async def retrieve(self, **kwargs):
            self.calls.append(kwargs)
            return RetrievedContext(
                ohlp_sections=[
                    OhlpSection(code="4.1", title="Показания", content="Симптоматическое лечение."),
                ],
                fas_precedents=[
                    CaseRef(
                        case_id="fas-kanefron-2020",
                        date="2020-03-01",
                        party="Канефрон Н",
                        fine_rub=200000,
                        source="fas",
                        short_quote="Положительное действие гарантировано",
                    ),
                ],
                approved_examples=[
                    CaseRef(
                        case_id="approved-brand-1",
                        date="2025-11-10",
                        party="ТестБренд",
                        source="approved",
                        short_quote="Способствует снижению дискомфорта",
                    ),
                ],
            )

    good_retriever = GoodRetriever()
    await pipeline_mod.run_compliance(
        TextCreative(text="Тестовый текст"),
        include_rewrite=False,
        product_context=ProductContext(
            product_id=str(prod_id),
            name="ТестПреп",
            drug_class=DrugClass.OTC,
        ),
        retriever=good_retriever,  # type: ignore[arg-type]
        tenant_scope=scope,
    )

    assert len(good_retriever.calls) == 1
    assert good_retriever.calls[0]["scope"] == scope
    assert good_retriever.calls[0]["product_id"] == prod_id
    assert len(seen_rag) == 1
    assert seen_rag[0] is not None
    assert "Симптоматическое лечение" in seen_rag[0]
    assert "Канефрон Н" in seen_rag[0]
    assert "Способствует снижению дискомфорта" in seen_rag[0]

    class BrokenRetriever:
        async def retrieve(self, **_kwargs):
            raise RuntimeError("embedding service unavailable")

    seen_rag.clear()
    report = await pipeline_mod.run_compliance(
        TextCreative(text="Тестовый текст"),
        include_rewrite=False,
        retriever=BrokenRetriever(),  # type: ignore[arg-type]
        tenant_scope=scope,
    )
    assert report.is_compliant is True
    assert seen_rag == [None]


async def test_run_compliance_attaches_banner_geometry_and_merges_violations(
    monkeypatch, tmp_path: Path
):
    """Image creatives run banner_geometry with image_bytes and merge geometry findings."""
    img_path = tmp_path / "banner.png"
    img_bytes = _tiny_png_bytes(200, 100)
    img_path.write_bytes(img_bytes)

    async def fake_parse(_creative):
        return ParsedCreative(
            source_kind="image",
            extracted_text="Реклама препарата. Имеются противопоказания.",
            ocr_boxes=(
                OcrBox(
                    text="Имеются противопоказания",
                    x1=0,
                    y1=97,
                    x2=200,
                    y2=100,
                    confidence=0.99,
                ),
            ),
            image_size=(200, 100),
        )

    async def fake_classify(_parsed_arg):
        return DrugClass.OTC

    async def empty_checker(_parsed_arg, _drug_class, **_kwargs):
        return []

    seen_image_bytes: list[bytes | None] = []
    orig_eval = pipeline_mod.banner_geometry.evaluate_banner_geometry

    def spy_eval(parsed_arg, drug_class, image_bytes=None):
        seen_image_bytes.append(image_bytes)
        return orig_eval(parsed_arg, drug_class, image_bytes=image_bytes)

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse)
    monkeypatch.setattr(pipeline_mod.drug_classifier_agent, "classify", fake_classify)
    monkeypatch.setattr(pipeline_mod, "ALL_CHECKERS", (empty_checker,))
    monkeypatch.setattr(pipeline_mod.banner_geometry, "evaluate_banner_geometry", spy_eval)

    report = await pipeline_mod.run_compliance(
        ImageCreative(image_path=img_path),
        include_rewrite=False,
    )

    assert seen_image_bytes == [img_bytes]
    assert report.banner_geometry is not None
    assert report.banner_geometry.passed is False
    assert report.banner_geometry.disclaimer_area_pct < 5.0
    assert any(v.rule_id == RuleId.ART24_DISCLAIMER_AREA for v in report.violations)


async def test_run_batch_compliance_validates_limits_preserves_order_and_isolates_errors(
    monkeypatch,
):
    """Batch compliance validates limits upfront, preserves order, cleans tmp files, isolates errors."""
    run_calls = 0

    async def fail_if_called(*_args, **_kwargs):
        nonlocal run_calls
        run_calls += 1
        raise AssertionError("run_compliance must not be called when limits fail")

    monkeypatch.setattr(pipeline_mod, "run_compliance", fail_if_called)

    with pytest.raises(ParserInputError):
        await pipeline_mod.run_batch_compliance([])

    oversized_batch = [(f"b{i}.png", b"x") for i in range(MAX_BATCH_FILES + 1)]
    with pytest.raises(ParserInputError):
        await pipeline_mod.run_batch_compliance(oversized_batch)
    assert run_calls == 0

    staged_paths: list[Path] = []
    png_1 = _tiny_png_bytes(1080, 1080)
    png_3 = _tiny_png_bytes(300, 600)

    async def fake_run(creative, **_kwargs):
        staged_paths.append(creative.image_path)
        assert creative.image_path.exists()
        raw = creative.image_path.read_bytes()
        if raw == b"broken-image":
            raise RuntimeError("OCR failure on banner 2")
        return pipeline_mod.ComplianceReport(
            creative_id=creative.creative_id,
            source_kind="image",
            drug_class=DrugClass.OTC,
            extracted_text=f"size={len(raw)}",
            violations=[],
        )

    monkeypatch.setattr(pipeline_mod, "run_compliance", fake_run)

    batch = await pipeline_mod.run_batch_compliance(
        [
            ("first.png", png_1),
            ("broken.jpg", b"broken-image"),
            ("third.png", png_3),
        ],
        batch_id="batch-42",
        include_rewrite=False,
    )

    assert batch.batch_id == "batch-42"
    assert [item.filename for item in batch.items] == ["first.png", "broken.jpg", "third.png"]
    assert batch.items[0].report is not None
    assert batch.items[0].image_size == (1080, 1080)
    assert batch.items[0].error is None
    assert batch.items[1].report is None
    assert batch.items[1].error == "OCR failure on banner 2"
    assert batch.items[2].report is not None
    assert batch.items[2].image_size == (300, 600)
    assert batch.items[2].error is None
    assert batch.failed_items == 1
    assert batch.is_compliant is False
    assert all(not p.exists() for p in staged_paths)


async def test_run_compliance_records_banner_geometry_error_in_failed_checkers(
    monkeypatch, tmp_path: Path
):
    """Exceptions from banner_geometry must land in diagnostics['failed_checkers']."""
    img_path = tmp_path / "banner.png"
    img_path.write_bytes(_tiny_png_bytes(200, 100))

    async def fake_parse(_creative):
        return ParsedCreative(
            source_kind="image",
            extracted_text="Имеются противопоказания",
            ocr_boxes=(
                OcrBox(
                    text="Имеются противопоказания",
                    x1=0,
                    y1=80,
                    x2=200,
                    y2=100,
                    confidence=0.95,
                ),
            ),
            image_size=(200, 100),
        )

    async def fake_classify(_parsed_arg):
        return DrugClass.OTC

    async def empty_checker(_parsed_arg, _drug_class, **_kwargs):
        return []

    def broken_geometry(_parsed_arg, _drug_class, image_bytes=None):
        raise RuntimeError("geometry crash")

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse)
    monkeypatch.setattr(pipeline_mod.drug_classifier_agent, "classify", fake_classify)
    monkeypatch.setattr(pipeline_mod, "ALL_CHECKERS", (empty_checker,))
    monkeypatch.setattr(
        pipeline_mod.banner_geometry, "evaluate_banner_geometry", broken_geometry
    )

    report = await pipeline_mod.run_compliance(
        ImageCreative(image_path=img_path),
        include_rewrite=False,
    )

    assert report.banner_geometry is None
    assert "banner_geometry" in report.diagnostics["failed_checkers"]


async def test_run_compliance_records_banner_contrast_read_error_in_diagnostics(
    monkeypatch, tmp_path: Path
):
    """OSError reading image bytes for contrast must be recorded in diagnostics."""
    missing_path = tmp_path / "missing_banner.png"

    async def fake_parse(_creative):
        return ParsedCreative(
            source_kind="image",
            extracted_text="Имеются противопоказания",
            ocr_boxes=(
                OcrBox(
                    text="Имеются противопоказания",
                    x1=0,
                    y1=80,
                    x2=200,
                    y2=100,
                    confidence=0.95,
                ),
            ),
            image_size=(200, 100),
        )

    async def fake_classify(_parsed_arg):
        return DrugClass.OTC

    async def empty_checker(_parsed_arg, _drug_class, **_kwargs):
        return []

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse)
    monkeypatch.setattr(pipeline_mod.drug_classifier_agent, "classify", fake_classify)
    monkeypatch.setattr(pipeline_mod, "ALL_CHECKERS", (empty_checker,))

    report = await pipeline_mod.run_compliance(
        ImageCreative(image_path=missing_path),
        include_rewrite=False,
    )

    assert report.banner_geometry is not None
    assert report.banner_geometry.min_contrast_ratio is None
    assert report.diagnostics.get("banner_contrast_unavailable") is True


async def test_run_compliance_skips_erir_and_disclaimer_checkers_for_text_mode_only(
    monkeypatch,
) -> None:
    """Text mode omits art18_1_erir & art24_p5_mandatory_disclaimer; URL mode runs all."""
    called_slugs: list[str] = []

    async def fake_art24(_parsed, _drug_class, **_kwargs):
        called_slugs.append("art24_other")
        return []

    fake_art24.__module__ = "pharma_ad_compliance.agents.rule_checkers.art24_other"
    fake_art24.__qualname__ = "art24_other.check"

    async def fake_erir(_parsed, _drug_class, **_kwargs):
        called_slugs.append("art18_1_erir")
        return []

    fake_erir.__module__ = "pharma_ad_compliance.agents.rule_checkers.art18_1_erir"
    fake_erir.__qualname__ = "art18_1_erir.check"

    async def fake_disclaimer(_parsed, _drug_class, **_kwargs):
        called_slugs.append("art24_p5_mandatory_disclaimer")
        return []

    fake_disclaimer.__module__ = (
        "pharma_ad_compliance.agents.rule_checkers.art24_p5_mandatory_disclaimer"
    )
    fake_disclaimer.__qualname__ = "art24_p5_mandatory_disclaimer.check"

    _install_base_stubs(monkeypatch, checkers=(fake_art24, fake_erir, fake_disclaimer))

    await pipeline_mod.run_compliance(
        TextCreative(text="Кагоцел подходит для всей семьи."),
        include_rewrite=False,
    )
    assert called_slugs == ["art24_other"]

    called_slugs.clear()

    async def fake_parse_url(_creative):
        return ParsedCreative(
            source_kind="url",
            extracted_text="Кагоцел — рекламный лендинг.",
            metadata={"url": "https://example.ru/promo"},
        )

    monkeypatch.setattr(pipeline_mod.parser_agent, "parse", fake_parse_url)
    await pipeline_mod.run_compliance(
        TextCreative(text="ignored"),
        include_rewrite=False,
    )
    assert called_slugs == ["art24_other", "art18_1_erir", "art24_p5_mandatory_disclaimer"]
