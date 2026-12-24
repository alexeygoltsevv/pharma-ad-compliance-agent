"""Centralized case-law storage and managed temporary-file utilities."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .schemas import ComplianceReport

logger = logging.getLogger(__name__)


def resolve_case_law_root() -> Path | None:
    """Locate the `case_law/` tree.

    Resolution order (first match wins):
      1. `PHARMA_AD_CASE_LAW_DIR` env var — explicit override.
      2. `<repo>/case_law/` — dev-checkout default.
      3. `<cwd>/case_law/` — packaged install / arbitrary working dir.
    """
    env = os.environ.get("PHARMA_AD_CASE_LAW_DIR", "").strip()
    if env:
        return Path(env)
    # src/pharma_ad_compliance/storage.py -> repo/case_law/
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / "case_law"
    if candidate.exists():
        return candidate
    cwd_candidate = Path.cwd() / "case_law"
    if cwd_candidate.exists():
        return cwd_candidate
    return None


def resolve_approved_dir() -> Path:
    """Locate the `case_law/approved_reports/` directory.

    Resolution order (first match wins):
      1. `PHARMA_AD_APPROVED_DIR` env var — explicit override.
      2. `<resolve_case_law_root()>/approved_reports/` — follows case-law root.
      3. `<cwd>/case_law/approved_reports/` — fallback when no root exists yet.
    """
    env = os.environ.get("PHARMA_AD_APPROVED_DIR", "").strip()
    if env:
        return Path(env)
    case_law_root = resolve_case_law_root()
    if case_law_root is not None:
        return case_law_root / "approved_reports"
    return Path.cwd() / "case_law" / "approved_reports"


def save_approved_report(
    report: ComplianceReport,
    feedback: list[str],
    *,
    approved_dir: Path | None = None,
) -> Path:
    """Atomically write an approved report JSON and invalidate precedent cache."""
    target_dir = approved_dir if approved_dir is not None else resolve_approved_dir()
    target_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC)
    timestamp = now.strftime("%Y-%m-%d_%H%M%S")
    digest = hashlib.sha1(report.extracted_text.encode("utf-8")).hexdigest()[:8]
    report_id = f"approved-{timestamp}-{digest}"
    out_path = target_dir / f"{report_id}.json"

    payload: dict[str, Any] = {
        "id": report_id,
        "approved_at": now.isoformat(),
        "input": report.extracted_text,
        "drug_class": report.drug_class.value,
        "source_kind": report.source_kind,
        "violations": [v.model_dump(mode="json") for v in report.violations],
        "rewritten_text": report.rewritten_text,
        "user_feedback_history": list(feedback),
        "iterations": len(feedback),
    }

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
            prefix=f".{report_id}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(payload, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, out_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    # Lazy import avoids a module-level cycle (case_law_matcher imports storage).
    from . import case_law_matcher

    case_law_matcher.clear_cache()
    return out_path


def count_approved_reports(*, approved_dir: Path | None = None) -> int:
    """Count `approved-*.json` files in the approved-reports directory."""
    target_dir = approved_dir if approved_dir is not None else resolve_approved_dir()
    if not target_dir.exists():
        return 0
    return sum(1 for p in target_dir.glob("approved-*.json") if p.is_file())


def list_approved_reports(
    *,
    limit: int = 20,
    approved_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Load approved-report JSON objects sorted newest first."""
    if limit <= 0:
        return []
    target_dir = approved_dir if approved_dir is not None else resolve_approved_dir()
    if not target_dir.exists():
        return []

    records: list[tuple[str, str, dict[str, Any]]] = []
    for path in target_dir.glob("approved-*.json"):
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 — degrade gracefully
            logger.warning("approved_report %s: skipped (%s)", path.name, exc)
            continue
        if not isinstance(payload, dict):
            logger.warning("approved_report %s: skipped (expected JSON object)", path.name)
            continue
        approved_at = payload.get("approved_at")
        sort_ts = approved_at if isinstance(approved_at, str) else ""
        records.append((sort_ts, path.name, payload))

    records.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [payload for _, _, payload in records[:limit]]


@contextmanager
def managed_temp_file(data: bytes, suffix: str) -> Iterator[Path]:
    """Write `data` to a temporary file and delete it on context exit."""
    path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            path = Path(tmp.name)
            tmp.write(data)
        yield path
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
