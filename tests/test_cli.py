"""CLI smoke tests — never touch the LLM, just exercise Typer wiring."""
from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.console import Console
from sqlalchemy import func, select
from typer.testing import CliRunner

from pharma_ad_compliance import cli as cli_mod
from pharma_ad_compliance.agents.parser_agent import ParserInputError
from pharma_ad_compliance.auth import verify_password
from pharma_ad_compliance.cli import app
from pharma_ad_compliance.db.models import KnowledgeEntry, Membership, Organization, User
from pharma_ad_compliance.db.session import create_db_engine, create_session_factory
from pharma_ad_compliance.rag import embeddings as rag_embeddings
from pharma_ad_compliance.schemas import (
    ComplianceReport,
    DrugClass,
    PipelineEvent,
    RewriteScore,
    RewriteVariant,
    RuleId,
    Severity,
    Violation,
)
from pharma_ad_compliance.service import CheckResult, ComplianceService

# Typer's Rich-formatted --help can split flags with ANSI sequences
# (e.g. "--variants" → "-" + ESC[...] + "-variants"), which breaks naive
# substring asserts on result.stdout. Local terminals where Rich detects
# no TTY may skip coloring entirely; CI runners typically do not. Strip
# ANSI before substring checks so the tests behave the same in both.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def _plain(s: str) -> str:
    return _ANSI_RE.sub("", s)


def _fake_report() -> ComplianceReport:
    return ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="заглушка",
        violations=[],
        generated_at=datetime.now(UTC),
    )


def _valid_breakdown(total: int = 75) -> dict[str, int]:
    base, rem = divmod(total, 5)
    return {
        "concreteness": base + (1 if rem > 0 else 0),
        "mechanism": base + (1 if rem > 1 else 0),
        "jtbd": base + (1 if rem > 2 else 0),
        "voice_and_structure": base + (1 if rem > 3 else 0),
        "register": base,
    }


def _fake_report_with_variants(frames: tuple[str, ...]) -> ComplianceReport:
    variants = tuple(
        RewriteVariant(
            text=f"{frame}-rewrite",
            frame=frame,  # type: ignore[arg-type]
            compliance_passed=True,
            quality_score=RewriteScore(
                total=sum(_valid_breakdown(75).values()),
                breakdown=_valid_breakdown(75),
                notes="",
            ),
        )
        for frame in frames
    )
    return ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="заглушка",
        violations=[],
        rewrite_variants=variants,
        generated_at=datetime.now(UTC),
    )


def _fake_check_result(report: ComplianceReport) -> CheckResult:
    return CheckResult(
        report=report,
        elapsed_s=0.1,
        annotated_segments=[],
        variant_diffs={},
    )


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_root_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    out = _plain(result.stdout).lower()
    assert "compliance" in out or "usage" in out


def test_cli_help_lists_check_eval_and_serve(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    out = _plain(result.stdout)
    for cmd in ("check", "eval", "serve"):
        assert cmd in out


def test_check_help_lists_input_options(runner: CliRunner) -> None:
    result = runner.invoke(app, ["check", "--help"])
    assert result.exit_code == 0
    out = _plain(result.stdout)
    for flag in ("--text", "--image", "--url", "--pdf"):
        assert flag in out


def test_check_with_no_input_fails(runner: CliRunner) -> None:
    # `check` with no source flags should be rejected by the BadParameter raise.
    result = runner.invoke(app, ["check"])
    assert result.exit_code != 0


def test_check_with_text_invokes_service_and_writes_out(
    runner: CliRunner, tmp_path: Path, monkeypatch
) -> None:
    """Stub ComplianceService.check_text to dodge the LLM; verify JSON is written."""
    captured: dict[str, object] = {}

    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        captured["text"] = text
        captured["include_rewrite"] = kwargs.get("include_rewrite")
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)

    out_path = tmp_path / "report.json"
    result = runner.invoke(
        app,
        [
            "check",
            "--text",
            "Какой-то текст",
            "--no-rewrite",
            "--out",
            str(out_path),
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["text"] == "Какой-то текст"
    assert captured["include_rewrite"] is False
    assert out_path.exists()
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["source_kind"] == "text"
    assert payload["drug_class"] == "OTC"


def test_cli_check_exports_markdown_when_format_md(
    runner: CliRunner, tmp_path: Path, monkeypatch
) -> None:
    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)

    out_path = tmp_path / "report.md"
    result = runner.invoke(
        app,
        [
            "check",
            "--text",
            "Какой-то текст",
            "--out",
            str(out_path),
            "--format",
            "md",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert out_path.exists()
    content = out_path.read_text(encoding="utf-8")
    assert "# Отчёт о комплаенс-проверке" in content


@pytest.mark.parametrize(
    ("fmt", "needle"),
    [
        ("json", '"source_kind": "text"'),
        ("md", "# Отчёт о комплаенс-проверке"),
        ("html", "<!DOCTYPE html>"),
        ("txt", "ОТЧЁТ О КОМПЛАЕНС-ПРОВЕРКЕ"),
    ],
)
def test_cli_check_exports_all_formats(
    runner: CliRunner, tmp_path: Path, monkeypatch, fmt: str, needle: str
) -> None:
    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)

    out_path = tmp_path / f"report.{fmt}"
    result = runner.invoke(
        app,
        ["check", "--text", "Какой-то текст", "--out", str(out_path), "--format", fmt],
    )
    assert result.exit_code == 0, result.stdout
    assert needle in out_path.read_text(encoding="utf-8")


def test_cli_check_format_non_json_without_out_prints_export(
    runner: CliRunner, monkeypatch
) -> None:
    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)

    result = runner.invoke(
        app,
        ["check", "--text", "Какой-то текст", "--format", "md"],
    )
    assert result.exit_code == 0, result.stdout
    assert "# Отчёт о комплаенс-проверке" in result.stdout


def test_cli_check_rejects_invalid_format(runner: CliRunner, monkeypatch) -> None:
    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)

    result = runner.invoke(app, ["check", "--text", "x", "--format", "xml"])
    assert result.exit_code == 2
    combined = _plain(result.stdout + getattr(result, "stderr", "")).lower()
    assert "xml" in combined and "format" in combined


@pytest.mark.parametrize(
    ("flag", "filename", "expected_kind"),
    [
        ("--image", "banner.png", "image"),
        ("--pdf", "deck.pdf", "pdf"),
    ],
)
def test_cli_check_file_inputs_call_check_bytes(
    runner: CliRunner, tmp_path: Path, monkeypatch, flag: str, filename: str, expected_kind: str
) -> None:
    captured: dict[str, object] = {}

    async def fake_check_bytes(self, data: bytes, **kwargs) -> CheckResult:
        captured["data"] = data
        captured["filename"] = kwargs.get("filename")
        captured["kind"] = kwargs.get("kind")
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_bytes", fake_check_bytes)

    file_path = tmp_path / filename
    file_path.write_bytes(b"fake-bytes")
    result = runner.invoke(app, ["check", flag, str(file_path)])
    assert result.exit_code == 0, result.stdout
    assert captured == {"data": b"fake-bytes", "filename": filename, "kind": expected_kind}


def test_cli_check_surfaces_parser_input_error_and_exits_1(
    runner: CliRunner, tmp_path: Path, monkeypatch
) -> None:
    async def fake_check_bytes(self, data: bytes, **kwargs) -> CheckResult:
        raise ParserInputError("Неподдерживаемый формат файла.")

    monkeypatch.setattr(ComplianceService, "check_bytes", fake_check_bytes)

    bad_file = tmp_path / "notes.bmp"
    bad_file.write_bytes(b"bad")
    result = runner.invoke(app, ["check", "--image", str(bad_file)])
    assert result.exit_code == 1
    combined = _plain(result.stdout + getattr(result, "stderr", ""))
    assert "Неподдерживаемый формат файла." in combined


def test_cli_check_missing_file_exits_1(runner: CliRunner, tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.png"
    result = runner.invoke(app, ["check", "--image", str(missing)])
    assert result.exit_code == 1
    combined = _plain(result.stdout + getattr(result, "stderr", ""))
    assert "Не удалось прочитать файл" in combined


def test_cli_check_wires_on_progress_callback(runner: CliRunner, monkeypatch) -> None:
    received_callback = False

    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        nonlocal received_callback
        cb = kwargs.get("on_progress")
        if cb is not None:
            received_callback = True
            cb(
                PipelineEvent(
                    stage="checkers",
                    status="progress",
                    message="Running [art24_other] checker",
                    progress_pct=50,
                    elapsed_s=1.2,
                )
            )
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)

    result = runner.invoke(app, ["check", "--text", "Какой-то текст"])
    assert result.exit_code == 0, result.stdout
    assert received_callback is True


def test_cli_render_shows_partial_results_warning_when_failed_checkers_present(
    monkeypatch,
) -> None:
    buf = io.StringIO()
    test_console = Console(file=buf, width=120, no_color=True)
    monkeypatch.setattr(cli_mod, "console", test_console)

    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="заглушка",
        violations=[],
        diagnostics={"failed_checkers": ["art24_other"]},
        generated_at=datetime.now(UTC),
    )
    cli_mod._render(report)
    rendered = buf.getvalue()
    assert "art24_other" in rendered
    assert "Частичный результат" in rendered


def test_cli_render_escapes_rich_markup_in_untrusted_text(monkeypatch) -> None:
    buf = io.StringIO()
    test_console = Console(file=buf, width=200, no_color=True)
    monkeypatch.setattr(cli_mod, "console", test_console)

    report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="заглушка",
        violations=[
            Violation(
                rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
                severity=Severity.CRITICAL,
                quote="[red]danger[/red]",
                explanation="bad [bold]claim[/bold]",
                suggested_fix="use [italic]safe[/italic]",
            ),
            Violation(
                rule_id=RuleId.ART24_P5_MANDATORY_DISCLAIMER,
                severity=Severity.CRITICAL,
                quote=None,
                explanation="missing disclaimer",
            ),
        ],
        rewrite_variants=(
            RewriteVariant(
                text="Rewrite with [red]danger[/red] and [bold]tag[/bold]",
                frame="mechanism",
                compliance_passed=True,
            ),
        ),
        generated_at=datetime.now(UTC),
    )
    cli_mod._render(report)
    rendered = buf.getvalue()
    assert "[red]danger[/red]" in rendered
    assert "bad [bold]claim[/bold]" in rendered
    assert "use [italic]safe[/italic]" in rendered
    assert "Rewrite with [red]danger[/red] and [bold]tag[/bold]" in rendered
    assert "(absence)" in rendered
    assert "[dim]" not in rendered

    # Also verify legacy rewritten_text fallback is escaped.
    buf2 = io.StringIO()
    monkeypatch.setattr(cli_mod, "console", Console(file=buf2, width=200, no_color=True))
    fallback_report = ComplianceReport(
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text="заглушка",
        violations=[],
        rewritten_text="Fallback [red]danger[/red] text",
        generated_at=datetime.now(UTC),
    )
    cli_mod._render(fallback_report)
    assert "Fallback [red]danger[/red] text" in buf2.getvalue()


def test_cli_serve_invokes_uvicorn(runner: CliRunner, monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_run(target: str, **kwargs) -> None:
        calls.append({"target": target, **kwargs})

    fake_uvicorn = types.SimpleNamespace(run=fake_run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.stdout
    assert calls == [
        {
            "target": "pharma_ad_compliance.server:app",
            "host": "127.0.0.1",
            "port": 8501,
            "reload": False,
        }
    ]

    calls.clear()
    result = runner.invoke(app, ["serve", "--host", "0.0.0.0", "--port", "9000", "--reload"])
    assert result.exit_code == 0, result.stdout
    assert calls == [
        {
            "target": "pharma_ad_compliance.server:app",
            "host": "0.0.0.0",
            "port": 9000,
            "reload": True,
        }
    ]


def test_eval_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["eval", "--help"])
    assert result.exit_code == 0
    assert "dataset" in _plain(result.stdout).lower()


def test_check_help_lists_variants_option(runner: CliRunner) -> None:
    result = runner.invoke(app, ["check", "--help"])
    assert result.exit_code == 0
    assert "--variants" in _plain(result.stdout)


def test_check_with_variants_1_passes_single_frame(
    runner: CliRunner, tmp_path: Path, monkeypatch
) -> None:
    captured: dict[str, object] = {}

    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        captured["variants"] = kwargs.get("variants")
        return _fake_check_result(_fake_report_with_variants(("mechanism",)))

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)
    out_path = tmp_path / "report.json"
    result = runner.invoke(
        app,
        [
            "check", "--text", "x",
            "--variants", "1",
            "--out", str(out_path),
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["variants"] == 1
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert isinstance(payload["rewrite_variants"], list)
    assert len(payload["rewrite_variants"]) == 1
    assert payload["rewrite_variants"][0]["frame"] == "mechanism"


def test_check_with_variants_3_passes_all_frames(
    runner: CliRunner, tmp_path: Path, monkeypatch
) -> None:
    captured: dict[str, object] = {}

    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        captured["variants"] = kwargs.get("variants")
        return _fake_check_result(_fake_report_with_variants(("mechanism", "jtbd", "benefit")))

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)
    out_path = tmp_path / "report.json"
    result = runner.invoke(
        app,
        [
            "check", "--text", "x",
            "--variants", "3",
            "--out", str(out_path),
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["variants"] == 3
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(payload["rewrite_variants"]) == 3
    assert {v["frame"] for v in payload["rewrite_variants"]} == {
        "mechanism", "jtbd", "benefit"
    }


def test_check_with_variants_out_of_range_rejected(
    runner: CliRunner, monkeypatch
) -> None:
    """Typer min/max validators must reject 0 and 4."""
    async def fake_check_text(self, text: str, **kwargs) -> CheckResult:
        return _fake_check_result(_fake_report())

    monkeypatch.setattr(ComplianceService, "check_text", fake_check_text)
    for bad in ("0", "4"):
        result = runner.invoke(app, ["check", "--text", "x", "--variants", bad])
        assert result.exit_code != 0, f"--variants {bad} should be rejected"


def test_cli_help_lists_init_admin_and_seed_fas(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    out = _plain(result.stdout)
    for cmd in ("init-admin", "seed-fas"):
        assert cmd in out


def test_init_admin_creates_org_user_membership_and_is_idempotent(
    runner: CliRunner, tmp_path: Path
) -> None:
    db_path = tmp_path / "bootstrap.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    secret_pw = "S3cure-Bootstrap-Pass!"

    first = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "ФармаПлюс",
            "--email",
            "Admin@Pharma.RU",
            "--password",
            secret_pw,
            "--full-name",
            "Иван Петров",
            "--database-url",
            db_url,
        ],
    )
    assert first.exit_code == 0, _plain(first.stdout + getattr(first, "stderr", ""))
    assert secret_pw not in (first.stdout + getattr(first, "stderr", ""))

    second = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "ФармаПлюс",
            "--email",
            "admin@pharma.ru",
            "--password",
            secret_pw,
            "--database-url",
            db_url,
        ],
    )
    assert second.exit_code == 0, _plain(second.stdout + getattr(second, "stderr", ""))
    assert secret_pw not in (second.stdout + getattr(second, "stderr", ""))

    async def _inspect() -> None:
        engine = create_db_engine(db_url)
        session_factory = create_session_factory(engine)
        try:
            async with session_factory() as session:
                orgs = (await session.execute(select(Organization))).scalars().all()
                users = (await session.execute(select(User))).scalars().all()
                memberships = (await session.execute(select(Membership))).scalars().all()

                assert len(orgs) == 1
                assert orgs[0].name == "ФармаПлюс"
                assert orgs[0].slug
                assert orgs[0].slug.isascii()

                assert len(users) == 1
                assert users[0].email == "admin@pharma.ru"
                assert users[0].full_name == "Иван Петров"
                assert users[0].org_id == orgs[0].id
                assert users[0].password_hash != secret_pw
                assert verify_password(secret_pw, users[0].password_hash) is True

                assert len(memberships) == 1
                assert memberships[0].user_id == users[0].id
                assert memberships[0].org_id == orgs[0].id
                assert memberships[0].brand_id is None
                assert memberships[0].role == "admin"
        finally:
            await engine.dispose()

    asyncio.run(_inspect())


def test_init_admin_rejects_same_email_in_different_org(
    runner: CliRunner, tmp_path: Path
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'conflict.db'}"
    first = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Alpha Pharma",
            "--email",
            "admin@example.com",
            "--password",
            "AlphaPass-123!",
            "--database-url",
            db_url,
        ],
    )
    assert first.exit_code == 0, _plain(first.stdout + getattr(first, "stderr", ""))

    second = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Beta Pharma",
            "--email",
            "admin@example.com",
            "--password",
            "BetaPass-123!",
            "--database-url",
            db_url,
        ],
    )
    assert second.exit_code == 1
    assert "AlphaPass-123!" not in (second.stdout + getattr(second, "stderr", ""))
    assert "BetaPass-123!" not in (second.stdout + getattr(second, "stderr", ""))

    async def _inspect() -> None:
        engine = create_db_engine(db_url)
        session_factory = create_session_factory(engine)
        try:
            async with session_factory() as session:
                memberships = (await session.execute(select(Membership))).scalars().all()
                assert len(memberships) == 1
        finally:
            await engine.dispose()

    asyncio.run(_inspect())


def test_init_admin_requires_database_url_and_nonblank_password(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PHARMA_AD_DATABASE_URL", raising=False)
    missing_db = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Acme",
            "--email",
            "admin@acme.ru",
            "--password",
            "Pass-123!",
        ],
    )
    assert missing_db.exit_code == 1

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'blank-pw.db'}"
    blank_pw = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Acme",
            "--email",
            "admin@acme.ru",
            "--password",
            "   ",
            "--database-url",
            db_url,
        ],
    )
    assert blank_pw.exit_code == 1


def test_init_admin_applies_and_validates_retention_days(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'retention.db'}"
    monkeypatch.setenv("PHARMA_AD_RETENTION_DAYS", "14")
    created = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Retention Pharma",
            "--email",
            "admin@retention.ru",
            "--password",
            "RetPass-123!",
            "--database-url",
            db_url,
        ],
    )
    assert created.exit_code == 0, _plain(created.stdout + getattr(created, "stderr", ""))

    # Re-running init-admin on an existing org must preserve its stored retention_days.
    monkeypatch.setenv("PHARMA_AD_RETENTION_DAYS", "7")
    rerun = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Retention Pharma",
            "--email",
            "admin@retention.ru",
            "--password",
            "RetPass-123!",
            "--database-url",
            db_url,
        ],
    )
    assert rerun.exit_code == 0, _plain(rerun.stdout + getattr(rerun, "stderr", ""))

    async def _fetch_retention() -> int:
        engine = create_db_engine(db_url)
        session_factory = create_session_factory(engine)
        try:
            async with session_factory() as session:
                org = (await session.execute(select(Organization))).scalar_one()
                return int(org.retention_days)
        finally:
            await engine.dispose()

    assert asyncio.run(_fetch_retention()) == 14

    for bad_val in ("0", "-5", "abc"):
        monkeypatch.setenv("PHARMA_AD_RETENTION_DAYS", bad_val)
        bad = runner.invoke(
            app,
            [
                "init-admin",
                "--org",
                "Bad Retention Org",
                "--email",
                "bad@retention.ru",
                "--password",
                "BadPass-123!",
                "--database-url",
                db_url,
            ],
        )
        assert bad.exit_code == 1, f"expected exit 1 for PHARMA_AD_RETENTION_DAYS={bad_val!r}"
        assert "PHARMA_AD_RETENTION_DAYS" in _plain(bad.stdout + getattr(bad, "stderr", ""))


def test_seed_fas_indexes_real_decisions_and_is_idempotent(
    runner: CliRunner, tmp_path: Path
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'fas.db'}"
    expected_indexed = 27  # all 27 verified decisions have non-empty rule_ids

    first = runner.invoke(
        app,
        ["seed-fas", "--database-url", db_url, "--no-embed"],
    )
    assert first.exit_code == 0, _plain(first.stdout + getattr(first, "stderr", ""))
    assert f"inserted={expected_indexed}" in _plain(first.stdout)

    second = runner.invoke(
        app,
        ["seed-fas", "--database-url", db_url, "--no-embed"],
    )
    assert second.exit_code == 0, _plain(second.stdout + getattr(second, "stderr", ""))
    assert "inserted=0" in _plain(second.stdout)

    async def _count() -> tuple[int, list[KnowledgeEntry]]:
        engine = create_db_engine(db_url)
        session_factory = create_session_factory(engine)
        try:
            async with session_factory() as session:
                total = (
                    await session.execute(
                        select(func.count())
                        .select_from(KnowledgeEntry)
                        .where(
                            KnowledgeEntry.scope == "global",
                            KnowledgeEntry.source == "fas",
                        )
                    )
                ).scalar_one()
                entries = (
                    await session.execute(
                        select(KnowledgeEntry).where(KnowledgeEntry.scope == "global")
                    )
                ).scalars().all()
                return int(total), list(entries)
        finally:
            await engine.dispose()

    total, entries = asyncio.run(_count())
    assert total == expected_indexed
    assert all(entry.org_id is None for entry in entries)
    assert all(entry.embedding is None for entry in entries)


def test_seed_fas_embeds_when_configured_and_degrades_offline(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_dir = tmp_path / "case_law"
    fas_dir = case_dir / "fas_decisions"
    fas_dir.mkdir(parents=True)
    (fas_dir / "2024-01-10-sample.md").write_text(
        "---\n"
        "case_id: 2024-01-10-sample\n"
        "date: 2024-01-10\n"
        "party: ООО Тест\n"
        "rule_ids: [ART24_P3_NO_SIDE_EFFECTS]\n"
        "short_quote: Полностью безопасен\n"
        "---\n"
        "Тестовое решение ФАС.\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "http://127.0.0.1:9999/v1")

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        return [[0.25] * 1024 for _ in texts]

    monkeypatch.setattr(rag_embeddings, "embed_texts", fake_embed)
    db_embedded = f"sqlite+aiosqlite:///{tmp_path / 'fas-embed.db'}"
    res_ok = runner.invoke(
        app,
        ["seed-fas", "--database-url", db_embedded, "--case-law-dir", str(case_dir)],
    )
    assert res_ok.exit_code == 0, _plain(res_ok.stdout + getattr(res_ok, "stderr", ""))

    async def failing_embed(texts: list[str]) -> list[list[float]]:
        raise rag_embeddings.EmbeddingError("embedding service offline")

    monkeypatch.setattr(rag_embeddings, "embed_texts", failing_embed)
    db_offline = f"sqlite+aiosqlite:///{tmp_path / 'fas-offline.db'}"
    res_off = runner.invoke(
        app,
        ["seed-fas", "--database-url", db_offline, "--case-law-dir", str(case_dir)],
    )
    assert res_off.exit_code == 0, _plain(res_off.stdout + getattr(res_off, "stderr", ""))

    async def _fetch_embedding(db_url: str) -> list[float] | None:
        engine = create_db_engine(db_url)
        session_factory = create_session_factory(engine)
        try:
            async with session_factory() as session:
                entry = (await session.execute(select(KnowledgeEntry))).scalar_one()
                return entry.embedding
        finally:
            await engine.dispose()

    emb = asyncio.run(_fetch_embedding(db_embedded))
    assert emb is not None and len(emb) == 1024
    assert asyncio.run(_fetch_embedding(db_offline)) is None


def test_init_admin_uses_pharma_ad_database_url_env(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "env-alias.db"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PHARMA_AD_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")

    res = runner.invoke(
        app,
        [
            "init-admin",
            "--org",
            "Alias Org",
            "--email",
            "alias@example.com",
            "--password",
            "AliasPass-123!",
        ],
    )
    assert res.exit_code == 0, _plain(res.stdout + getattr(res, "stderr", ""))
    assert db_path.exists()
