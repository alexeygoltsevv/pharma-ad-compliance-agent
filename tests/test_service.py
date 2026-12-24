"""Unit tests for the shared ComplianceService facade."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from pharma_ad_compliance import __version__, pipeline, storage
from pharma_ad_compliance.agents import _llm, parser_agent
from pharma_ad_compliance.agents.editor_agent import DEFAULT_FRAMES
from pharma_ad_compliance.agents.parser_agent import ParserInputError
from pharma_ad_compliance.schemas import (
    BatchComplianceReport,
    BatchItemReport,
    ComplianceReport,
    Creative,
    DocxCreative,
    DrugClass,
    ImageCreative,
    PdfCreative,
    PipelineEvent,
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
from pharma_ad_compliance.service import (
    CheckResult,
    ComplianceService,
    DemoPreset,
    HealthStatus,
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
    return RewriteScore(total=total, breakdown=breakdown, notes="Хорошая формулировка.")


def _sample_report(
    *,
    creative_id: str | None = None,
    source_kind: str = "text",
    extracted_text: str = "Препарат полностью безопасен для ежедневного применения.",
    with_violation: bool = True,
    with_variant: bool = True,
) -> ComplianceReport:
    violations: list[Violation] = []
    if with_violation:
        violations.append(
            Violation(
                rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
                severity=Severity.CRITICAL,
                quote="полностью безопасен",
                explanation="Гарантия безопасности запрещена ч. 1 п. 8 ст. 24.",
                suggested_fix="хорошо переносится по данным клинических исследований",
            )
        )
    variants: tuple[RewriteVariant, ...] = ()
    if with_variant:
        variants = (
            RewriteVariant(
                text=(
                    "Препарат способствует снижению симптомов при ежедневном применении. "
                    "Имеются противопоказания, проконсультируйтесь со специалистом."
                ),
                frame="mechanism",
                compliance_passed=True,
                recheck_violations=(),
                quality_score=_score(85),
            ),
        )
    return ComplianceReport(
        creative_id=creative_id,
        source_kind=source_kind,
        drug_class=DrugClass.OTC,
        extracted_text=extracted_text,
        violations=violations,
        rewrite_variants=variants,
    )


def _spy_managed_temp_file(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, str, Path]]:
    calls: list[tuple[bytes, str, Path]] = []
    real_managed = storage.managed_temp_file

    @contextmanager
    def spy(data: bytes, suffix: str):
        with real_managed(data, suffix) as path:
            calls.append((data, suffix, path))
            yield path

    monkeypatch.setattr(storage, "managed_temp_file", spy)
    return calls


async def test_check_bytes_rejects_oversized_upload_before_writing_temp_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parser_agent, "MAX_FILE_BYTES", 16)
    temp_calls = _spy_managed_temp_file(monkeypatch)

    service = ComplianceService()
    with pytest.raises(ParserInputError):
        await service.check_bytes(b"x" * 32, filename="banner.png", kind="image")

    assert temp_calls == []


async def test_check_bytes_rejects_empty_upload_before_writing_temp_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temp_calls = _spy_managed_temp_file(monkeypatch)

    service = ComplianceService()
    with pytest.raises(ParserInputError):
        await service.check_bytes(b"", filename="banner.png", kind="image")

    assert temp_calls == []


async def test_check_bytes_rejects_invalid_kind_and_suffix_without_temp_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temp_calls = _spy_managed_temp_file(monkeypatch)
    service = ComplianceService()

    with pytest.raises(ParserInputError):
        await service.check_bytes(b"abc", filename="clip.mp4", kind="video")  # type: ignore[arg-type]

    with pytest.raises(ParserInputError):
        await service.check_bytes(b"abc", filename="payload.exe", kind="image")

    with pytest.raises(ParserInputError):
        await service.check_bytes(b"abc", filename="banner.png", kind="pdf")

    assert temp_calls == []


async def test_check_bytes_cleans_up_temp_file_on_success_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temp_calls = _spy_managed_temp_file(monkeypatch)
    seen: list[Creative] = []

    async def fake_run(creative: Creative, **_kwargs: Any) -> ComplianceReport:
        seen.append(creative)
        assert isinstance(creative, ImageCreative)
        assert creative.image_path.exists()
        assert creative.image_path.suffix == ".jpg"
        assert creative.image_path.read_bytes() == b"img-bytes"
        return _sample_report(source_kind="image")

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)
    service = ComplianceService()

    result = await service.check_bytes(
        b"img-bytes",
        filename="../../evil.jpg",
        kind="image",
        creative_id="img-1",
    )
    assert isinstance(result, CheckResult)
    assert len(temp_calls) == 1
    assert not temp_calls[0][2].exists()
    assert seen[0].creative_id == "img-1"

    async def failing_run(creative: Creative, **_kwargs: Any) -> ComplianceReport:
        assert isinstance(creative, PdfCreative)
        assert creative.pdf_path.exists()
        assert creative.pdf_path.suffix == ".pdf"
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "run_compliance", failing_run)
    with pytest.raises(RuntimeError, match="boom"):
        await service.check_bytes(b"%PDF-1.4", filename="deck", kind="pdf")

    assert len(temp_calls) == 2
    assert not temp_calls[1][2].exists()


async def test_check_text_rejects_blank_input() -> None:
    service = ComplianceService()
    with pytest.raises(ParserInputError):
        await service.check_text("   ")
    with pytest.raises(ParserInputError):
        await service.check_text("")


async def test_check_text_returns_enriched_check_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    events: list[PipelineEvent] = []

    async def fake_run(creative: Creative, **kwargs: Any) -> ComplianceReport:
        captured["creative"] = creative
        captured["kwargs"] = kwargs
        return _sample_report(creative_id=creative.creative_id)

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)

    service = ComplianceService()
    on_progress = events.append
    result = await service.check_text(
        "Препарат полностью безопасен для ежедневного применения.",
        creative_id="txt-1",
        include_rewrite=True,
        variants=2,
        user_feedback=["Сохраните дозировку"],
        on_progress=on_progress,
    )

    assert isinstance(result, CheckResult)
    assert isinstance(captured["creative"], TextCreative)
    assert captured["creative"].creative_id == "txt-1"
    assert captured["kwargs"]["include_rewrite"] is True
    assert captured["kwargs"]["rewrite_frames"] == DEFAULT_FRAMES[:2]
    assert captured["kwargs"]["user_feedback"] == ["Сохраните дозировку"]
    assert captured["kwargs"]["on_progress"] is on_progress

    assert result.elapsed_s >= 0.0
    assert "".join(seg.text for seg in result.annotated_segments) == result.report.extracted_text
    assert any(
        seg.severity == Severity.CRITICAL
        and seg.violation_index == 0
        and seg.text == "полностью безопасен"
        for seg in result.annotated_segments
    )
    assert "mechanism" in result.variant_diffs
    assert any(tok.op == "delete" for tok in result.variant_diffs["mechanism"])
    assert any(tok.op == "insert" for tok in result.variant_diffs["mechanism"])


@pytest.mark.parametrize("bad_variants", [0, -1, 4, True, False])
async def test_check_text_validates_variants(bad_variants: Any) -> None:
    service = ComplianceService()
    with pytest.raises(ValueError, match="variants"):
        await service.check_text("Корректный текст объявления.", variants=bad_variants)


async def test_check_url_prepends_https_when_scheme_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[Creative] = []

    async def fake_run(creative: Creative, **_kwargs: Any) -> ComplianceReport:
        captured.append(creative)
        return _sample_report(source_kind="url")

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)
    service = ComplianceService()

    await service.check_url("example.com/ad")
    await service.check_url("example.com:8443/landing")
    await service.check_url("http://example.com/plain")

    assert all(isinstance(c, UrlCreative) for c in captured)
    assert str(captured[0].url) == "https://example.com/ad"  # type: ignore[union-attr]
    assert str(captured[1].url) == "https://example.com:8443/landing"  # type: ignore[union-attr]
    assert str(captured[2].url) == "http://example.com/plain"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "ftp://example.com/ad",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "tel:12345",
        "//example.com/ad",
        "http:example.com",
        "ht!tp://example.com",
    ],
)
async def test_check_url_rejects_non_http_schemes(
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
) -> None:
    called = False

    async def fake_run(_creative: Creative, **_kwargs: Any) -> ComplianceReport:
        nonlocal called
        called = True
        return _sample_report(source_kind="url")

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)
    service = ComplianceService()

    with pytest.raises(ParserInputError):
        await service.check_url(bad_url)

    assert not called


def test_list_presets_and_health(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    approved_dir = tmp_path / "approved_reports"
    monkeypatch.setenv("PHARMA_AD_APPROVED_DIR", str(approved_dir))
    monkeypatch.setattr(
        _llm,
        "auth_summary",
        lambda: {"mode": "api_key", "configured": True, "vertex": False},
    )

    service = ComplianceService()
    presets = service.list_presets()
    assert len(presets) == 3
    assert all(isinstance(p, DemoPreset) for p in presets)
    assert [p.kind for p in presets] == ["text", "text", "image"]
    assert presets[0].text
    assert presets[1].text
    assert "Имеются противопоказания, проконсультируйтесь со специалистом" in presets[1].text
    assert presets[2].image_filename == "sample-banner.png"

    status = service.health()
    assert isinstance(status, HealthStatus)
    assert status.status == "ok"
    assert status.version == __version__
    assert status.model == _llm.DEFAULT_MODEL
    assert status.fast_model == _llm.FAST_MODEL
    assert status.auth_mode == "api_key"
    assert status.approved_reports_count == 0
    dumped = status.model_dump()
    assert set(dumped.keys()) == {
        "status",
        "version",
        "model",
        "fast_model",
        "auth_mode",
        "approved_reports_count",
    }


async def test_check_preset_dispatches_text_and_image_and_rejects_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[Creative] = []

    async def fake_run(creative: Creative, **_kwargs: Any) -> ComplianceReport:
        captured.append(creative)
        return _sample_report(
            creative_id=creative.creative_id,
            source_kind=creative.kind,
        )

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)
    service = ComplianceService()
    presets = service.list_presets()

    await service.check_preset(presets[0].id)
    assert isinstance(captured[0], TextCreative)
    assert captured[0].text == presets[0].text

    await service.check_preset(presets[2].id)
    assert isinstance(captured[1], ImageCreative)
    assert captured[1].image_path.name == "sample-banner.png"
    assert captured[1].image_path.is_file()

    with pytest.raises(KeyError):
        await service.check_preset("does-not-exist")


def test_approve_saves_report_and_returns_path_and_count(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    approved_dir = tmp_path / "approved_reports"
    monkeypatch.setenv("PHARMA_AD_APPROVED_DIR", str(approved_dir))

    service = ComplianceService()
    report = _sample_report()

    saved_path, count = service.approve(report, feedback=["Учтено"])
    assert saved_path.is_file()
    assert saved_path.parent == approved_dir
    assert count == 1
    assert service.health().approved_reports_count == 1


async def test_check_bytes_supports_docx_and_pptx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temp_calls = _spy_managed_temp_file(monkeypatch)
    seen: list[Creative] = []

    async def fake_run(creative: Creative, **_kwargs: Any) -> ComplianceReport:
        seen.append(creative)
        return _sample_report(source_kind=creative.kind)

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)
    service = ComplianceService()

    r_docx = await service.check_bytes(b"PK-docx", filename="press.docx", kind="docx")
    assert r_docx.report.source_kind == "docx"
    assert isinstance(seen[0], DocxCreative)

    r_pptx = await service.check_bytes(b"PK-pptx", filename="deck", kind="pptx")
    assert r_pptx.report.source_kind == "pptx"
    assert isinstance(seen[1], PptxCreative)
    assert all(not path.exists() for _, _, path in temp_calls)

    with pytest.raises(ParserInputError):
        await service.check_bytes(b"abc", filename="wrong.pdf", kind="docx")
    with pytest.raises(ParserInputError):
        await service.check_bytes(b"abc", filename="wrong.docx", kind="pptx")


async def test_check_text_forwards_product_context_retriever_and_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_run(creative: Creative, **kwargs: Any) -> ComplianceReport:
        captured["kwargs"] = kwargs
        return _sample_report(creative_id=creative.creative_id)

    monkeypatch.setattr(pipeline, "run_compliance", fake_run)
    ctx = ProductContext(name="ТераФарм", drug_class=DrugClass.OTC, stopwords=("панацея",))
    sentinel_retriever = object()
    sentinel_scope = object()

    service = ComplianceService()
    await service.check_text(
        "Корректный текст.",
        product_context=ctx,
        retriever=sentinel_retriever,  # type: ignore[arg-type]
        tenant_scope=sentinel_scope,  # type: ignore[arg-type]
    )

    assert captured["kwargs"]["product_context"] is ctx
    assert captured["kwargs"]["retriever"] is sentinel_retriever
    assert captured["kwargs"]["tenant_scope"] is sentinel_scope


async def test_check_batch_validates_and_delegates_to_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_batch(items: list[tuple[str, bytes]], **kwargs: Any) -> BatchComplianceReport:
        captured["items"] = items
        captured["kwargs"] = kwargs
        return BatchComplianceReport(
            batch_id=kwargs.get("batch_id"),
            items=tuple(
                BatchItemReport(filename=name, image_size=(100, 100), report=_sample_report())
                for name, _ in items
            ),
        )

    monkeypatch.setattr(pipeline, "run_batch_compliance", fake_batch)
    service = ComplianceService()
    ctx = ProductContext(name="ТераФарм", drug_class=DrugClass.OTC)

    result = await service.check_batch(
        [("a.png", b"\x89PNG-1"), ("b.png", b"\x89PNG-2")],
        batch_id="batch-1",
        variants=2,
        product_context=ctx,
    )
    assert isinstance(result, BatchComplianceReport)
    assert result.batch_id == "batch-1"
    assert len(captured["items"]) == 2
    assert captured["kwargs"]["rewrite_frames"] == DEFAULT_FRAMES[:2]
    assert captured["kwargs"]["product_context"] is ctx

    with pytest.raises(ParserInputError):
        await service.check_batch([])

