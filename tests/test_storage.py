"""Unit tests for centralized case-law storage and managed temp files."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pharma_ad_compliance import case_law_matcher, storage
from pharma_ad_compliance.schemas import (
    ComplianceReport,
    DrugClass,
    RuleId,
    Severity,
    Violation,
)


def _make_report(extracted_text: str, *, rule_id: RuleId = RuleId.ART24_P3_NO_SIDE_EFFECTS) -> ComplianceReport:
    return ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text=extracted_text,
        violations=[
            Violation(
                rule_id=rule_id,
                severity=Severity.CRITICAL,
                quote="полностью безопасен",
                explanation="Запрещено гарантировать безопасность препарата.",
                suggested_fix="Убрать гарантию безопасности.",
            )
        ],
        rewritten_text="Перед применением проконсультируйтесь со специалистом.",
    )


@pytest.fixture(autouse=True)
def _clear_matcher_cache():
    case_law_matcher.clear_cache()
    yield
    case_law_matcher.clear_cache()


def test_save_approved_report_writes_json_and_invalidates_precedent_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saving an approved report persists JSON, invalidates cache, and excludes self-refs."""
    monkeypatch.setenv("PHARMA_AD_CASE_LAW_DIR", str(tmp_path))
    monkeypatch.delenv("PHARMA_AD_APPROVED_DIR", raising=False)

    assert storage.resolve_case_law_root() == tmp_path
    assert storage.resolve_approved_dir() == tmp_path / "approved_reports"

    original_text = "Средство от простуды: полностью безопасен для всей семьи."
    other_text = "Другой рекламный текст с обещанием отсутствия побочных действий."
    violation = Violation(
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        severity=Severity.CRITICAL,
        quote="полностью безопасен",
        explanation="Гарантия безопасности.",
    )

    # Pre-warm the precedent cache before saving anything.
    assert case_law_matcher.find_precedents(violation, creative_text=other_text) == []

    report = _make_report(original_text)
    out_path = storage.save_approved_report(report, ["Учесть тон бренда"])

    assert out_path.exists()
    assert out_path.parent == tmp_path / "approved_reports"
    assert out_path.name.startswith("approved-")
    assert out_path.suffix == ".json"
    # Ensure no leftover atomic temp files remain.
    assert list(out_path.parent.glob("*.tmp")) == []

    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["id"] == out_path.stem
    assert saved["input"] == original_text
    assert saved["drug_class"] == "OTC"
    assert saved["source_kind"] == "text"
    assert saved["user_feedback_history"] == ["Учесть тон бренда"]
    assert saved["iterations"] == 1
    assert saved["rewritten_text"] == report.rewritten_text
    assert len(saved["violations"]) == 1
    assert saved["violations"][0]["rule_id"] == "ART24_P3_NO_SIDE_EFFECTS"

    # Very next lookup for a different creative MUST see the newly approved report
    # without calling clear_cache() manually.
    refs_other = case_law_matcher.find_precedents(violation, creative_text=other_text)
    assert len(refs_other) == 1
    assert refs_other[0].source == "approved"
    assert refs_other[0].case_id == out_path.stem

    # Re-checking the same creative MUST exclude it as a self-reference.
    refs_self = case_law_matcher.find_precedents(violation, creative_text=original_text)
    assert refs_self == []


def test_count_and_list_approved_reports_sorted_newest_first(tmp_path: Path) -> None:
    approved_dir = tmp_path / "approved_reports"
    assert storage.count_approved_reports(approved_dir=approved_dir) == 0
    assert storage.list_approved_reports(approved_dir=approved_dir) == []

    approved_dir.mkdir(parents=True, exist_ok=True)
    older = {
        "id": "approved-2026-05-01_100000-11111111",
        "approved_at": "2026-05-01T10:00:00+00:00",
        "input": "Старый отчёт",
        "drug_class": "OTC",
        "source_kind": "text",
        "violations": [],
    }
    newer = {
        "id": "approved-2026-05-20_153000-22222222",
        "approved_at": "2026-05-20T15:30:00+00:00",
        "input": "Новый отчёт",
        "drug_class": "RX",
        "source_kind": "pdf",
        "violations": [],
    }
    (approved_dir / f"{older['id']}.json").write_text(
        json.dumps(older, ensure_ascii=False), encoding="utf-8",
    )
    (approved_dir / f"{newer['id']}.json").write_text(
        json.dumps(newer, ensure_ascii=False), encoding="utf-8",
    )

    assert storage.count_approved_reports(approved_dir=approved_dir) == 2
    listed = storage.list_approved_reports(approved_dir=approved_dir)
    assert [item["id"] for item in listed] == [newer["id"], older["id"]]

    limited = storage.list_approved_reports(limit=1, approved_dir=approved_dir)
    assert [item["id"] for item in limited] == [newer["id"]]


def test_managed_temp_file_cleans_up_after_exit() -> None:
    created_paths: list[Path] = []

    with storage.managed_temp_file(b"hello bytes", ".bin") as path:
        created_paths.append(path)
        assert path.exists()
        assert path.suffix == ".bin"
        assert path.read_bytes() == b"hello bytes"

    assert not created_paths[0].exists()

    with pytest.raises(RuntimeError, match="boom"), storage.managed_temp_file(b"err", ".txt") as err_path:
        created_paths.append(err_path)
        assert err_path.exists()
        raise RuntimeError("boom")

    assert not created_paths[1].exists()
