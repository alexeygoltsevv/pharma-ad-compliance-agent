"""CLI entrypoint — `compliance check|serve|eval|init-admin|seed-fas` after `pip install -e .`."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from enum import Enum
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from sqlalchemy import func, select

from .agents._llm import LLMOutputError, LLMUnavailableError
from .agents.parser_agent import ParserInputError
from .auth import hash_password
from .db.models import KnowledgeEntry, Membership, Organization, User
from .db.session import (
    create_db_engine,
    create_session_factory,
    get_database_url,
    init_schema,
)
from .pipeline import run_compliance
from .rag import embeddings as rag_embeddings
from .rag.retriever import EmbedFn, seed_fas_decisions
from .renderers.export import (
    format_html_report,
    format_markdown_report,
    format_plain_text_report,
)
from .schemas import (
    ComplianceReport,
    PipelineEvent,
    Severity,
    TextCreative,
)
from .service import CheckResult, ComplianceService

app = typer.Typer(
    name="compliance",
    help="Multi-agent FZ-38 art. 24 compliance checker for Russian pharma advertising.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)


class OutputFormat(str, Enum):
    """Supported serialization formats for `compliance check --format`."""

    JSON = "json"
    MD = "md"
    HTML = "html"
    TXT = "txt"


def _failed_checkers(report: ComplianceReport) -> list[str]:
    raw = report.diagnostics.get("failed_checkers")
    if isinstance(raw, list | tuple):
        return [str(item) for item in raw if str(item).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _format_report(report: ComplianceReport, output_format: OutputFormat) -> str:
    if output_format == OutputFormat.MD:
        return format_markdown_report(report)
    if output_format == OutputFormat.HTML:
        return format_html_report(report)
    if output_format == OutputFormat.TXT:
        return format_plain_text_report(report)
    return report.model_dump_json(indent=2)


def _read_input_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ParserInputError(f"Не удалось прочитать файл {path}: {exc}") from exc


@app.command()
def check(
    text: str | None = typer.Option(None, "--text", help="Inline ad text"),
    image: Path | None = typer.Option(None, "--image", help="Path to a banner image"),
    url: str | None = typer.Option(None, "--url", help="URL of a landing page"),
    pdf: Path | None = typer.Option(None, "--pdf", help="Path to a PDF (article, landing/email mockup)"),
    creative_id: str | None = typer.Option(None, "--id", help="Optional identifier for the creative"),
    no_rewrite: bool = typer.Option(False, "--no-rewrite", help="Skip the editor agent"),
    variants: int = typer.Option(
        3,
        "--variants",
        min=1,
        max=3,
        help=(
            "How many framing variants to generate (1-3). "
            "1=mechanism only, 2=+jtbd, 3=all three (mechanism, jtbd, benefit)."
        ),
    ),
    out: Path | None = typer.Option(None, "--out", help="Write the report to this path"),
    output_format: OutputFormat = typer.Option(
        OutputFormat.JSON,
        "--format",
        case_sensitive=False,
        help="Report export format: json (default), md, html, or txt.",
    ),
) -> None:
    """Run the compliance pipeline against a single creative."""
    sources = [s for s in (text, image, url, pdf) if s is not None]
    if len(sources) != 1:
        raise typer.BadParameter("Provide exactly one of --text, --image, --url, --pdf")

    service = ComplianceService()
    include_rewrite = not no_rewrite

    try:
        with err_console.status("[bold cyan]Starting compliance check...[/bold cyan]") as status:
            def on_progress(event: PipelineEvent) -> None:
                status.update(
                    f"[bold cyan][{event.progress_pct:3d}%][/bold cyan] "
                    f"{escape(event.stage)}: {escape(event.message)}"
                )

            result: CheckResult
            if text is not None:
                result = asyncio.run(
                    service.check_text(
                        text,
                        creative_id=creative_id,
                        include_rewrite=include_rewrite,
                        variants=variants,
                        on_progress=on_progress,
                    )
                )
            elif image is not None:
                data = _read_input_bytes(image)
                result = asyncio.run(
                    service.check_bytes(
                        data,
                        filename=image.name,
                        kind="image",
                        creative_id=creative_id,
                        include_rewrite=include_rewrite,
                        variants=variants,
                        on_progress=on_progress,
                    )
                )
            elif pdf is not None:
                data = _read_input_bytes(pdf)
                result = asyncio.run(
                    service.check_bytes(
                        data,
                        filename=pdf.name,
                        kind="pdf",
                        creative_id=creative_id,
                        include_rewrite=include_rewrite,
                        variants=variants,
                        on_progress=on_progress,
                    )
                )
            else:
                assert url is not None
                result = asyncio.run(
                    service.check_url(
                        url,
                        creative_id=creative_id,
                        include_rewrite=include_rewrite,
                        variants=variants,
                        on_progress=on_progress,
                    )
                )
    except (ParserInputError, ValueError, LLMUnavailableError, LLMOutputError) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    report = result.report
    if out is None and output_format != OutputFormat.JSON:
        typer.echo(_format_report(report, output_format))
        return

    _render(report)

    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_format_report(report, output_format), encoding="utf-8")
        console.print(f"\n[dim]Saved {output_format.value.upper()} to {out}[/dim]")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host for the FastAPI server."),
    port: int = typer.Option(8501, "--port", min=1, max=65535, help="Bind port."),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload for development."),
) -> None:
    """Run the local FastAPI server and Web UI."""
    import uvicorn

    console.print(f"[bold]Starting Pharma Ad Compliance server[/bold] at http://{host}:{port}")
    uvicorn.run(
        "pharma_ad_compliance.server:app",
        host=host,
        port=port,
        reload=reload,
    )


_CYRILLIC_TRANSLIT: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify_org(name: str) -> str:
    transliterated = "".join(_CYRILLIC_TRANSLIT.get(ch, ch) for ch in name.strip().lower())
    slug = _NON_SLUG_RE.sub("-", transliterated).strip("-")[:120]
    if slug:
        return slug
    digest = hashlib.sha256(name.strip().encode("utf-8")).hexdigest()[:12]
    return f"org-{digest}"


def _resolve_database_url(database_url: str | None) -> str:
    if database_url is not None and database_url.strip():
        return database_url.strip()
    alt_url = os.environ.get("PHARMA_AD_DATABASE_URL", "").strip()
    if alt_url:
        return alt_url
    return get_database_url()


_DEFAULT_RETENTION_DAYS = 30


def _resolve_retention_days() -> int:
    raw = os.environ.get("PHARMA_AD_RETENTION_DAYS", "").strip()
    if not raw:
        return _DEFAULT_RETENTION_DAYS
    try:
        days = int(raw)
    except ValueError as exc:
        raise ValueError(
            "PHARMA_AD_RETENTION_DAYS должен быть целым положительным числом (>= 1)."
        ) from exc
    if days < 1:
        raise ValueError(
            "PHARMA_AD_RETENTION_DAYS должен быть целым положительным числом (>= 1)."
        )
    return days


async def _bootstrap_admin(
    *,
    db_url: str,
    org_name: str,
    email: str,
    password: str,
    full_name: str,
) -> dict[str, str]:
    clean_org = org_name.strip()
    clean_email = email.strip().lower()
    clean_full_name = full_name.strip()
    if not clean_org:
        raise ValueError("Название организации (--org) не может быть пустым.")
    if not clean_email or "@" not in clean_email:
        raise ValueError("Укажите корректный email (--email).")
    if not password.strip():
        raise ValueError("Пароль (--password) не может быть пустым.")
    retention_days = _resolve_retention_days()

    slug = _slugify_org(clean_org)
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    try:
        if db_url.startswith("sqlite"):
            await init_schema(engine)
        async with session_factory() as session:
            org_row = (
                await session.execute(select(Organization).where(Organization.slug == slug))
            ).scalar_one_or_none()
            org_status = "existing"
            if org_row is None:
                org_row = Organization(
                    name=clean_org,
                    slug=slug,
                    retention_days=retention_days,
                )
                session.add(org_row)
                await session.flush()
                org_status = "created"

            user_row = (
                await session.execute(select(User).where(User.email == clean_email))
            ).scalar_one_or_none()
            user_status = "existing"
            if user_row is not None:
                if user_row.org_id != org_row.id:
                    raise ValueError(
                        f"Пользователь {clean_email} уже привязан к другой организации."
                    )
            else:
                user_row = User(
                    org_id=org_row.id,
                    email=clean_email,
                    full_name=clean_full_name,
                    password_hash=hash_password(password),
                    is_active=True,
                )
                session.add(user_row)
                await session.flush()
                user_status = "created"

            membership = (
                await session.execute(
                    select(Membership).where(
                        Membership.user_id == user_row.id,
                        Membership.org_id == org_row.id,
                        Membership.brand_id.is_(None),
                    )
                )
            ).scalar_one_or_none()
            membership_status = "existing"
            if membership is None:
                membership = Membership(
                    user_id=user_row.id,
                    org_id=org_row.id,
                    brand_id=None,
                    role="admin",
                )
                session.add(membership)
                await session.flush()
                membership_status = "created"
            elif membership.role != "admin":
                membership.role = "admin"
                await session.flush()
                membership_status = "upgraded"

            await session.commit()
            return {
                "org_id": str(org_row.id),
                "org_name": org_row.name,
                "org_slug": org_row.slug,
                "org_status": org_status,
                "user_id": str(user_row.id),
                "email": user_row.email,
                "user_status": user_status,
                "membership_status": membership_status,
            }
    finally:
        await engine.dispose()


async def _seed_fas(
    *,
    db_url: str,
    case_law_dir: Path | None,
    no_embed: bool,
) -> tuple[int, int, str]:
    embed_configured = bool(
        os.environ.get("PHARMA_AD_EMBED_BASE_URL", "").strip()
        or os.environ.get("PHARMA_AD_LLM_BASE_URL", "").strip()
    )
    embed_fn: EmbedFn | None
    if no_embed:
        embed_fn = None
        embed_mode = "disabled (--no-embed)"
    elif embed_configured:
        embed_fn = rag_embeddings.embed_texts
        embed_mode = "enabled"
    else:
        embed_fn = None
        embed_mode = "skipped (no PHARMA_AD_EMBED_BASE_URL / PHARMA_AD_LLM_BASE_URL)"

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    try:
        if db_url.startswith("sqlite"):
            await init_schema(engine)
        async with session_factory() as session:
            inserted = await seed_fas_decisions(
                session,
                root=case_law_dir,
                embed_fn=embed_fn,
            )
            await session.commit()
            total = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(KnowledgeEntry)
                        .where(
                            KnowledgeEntry.scope == "global",
                            KnowledgeEntry.source == "fas",
                        )
                    )
                ).scalar_one()
            )
            return inserted, total, embed_mode
    finally:
        await engine.dispose()


@app.command("init-admin")
def init_admin(
    org: str = typer.Option(..., "--org", help="Organization display name."),
    email: str = typer.Option(..., "--email", help="Initial admin email address."),
    password: str = typer.Option(
        ...,
        "--password",
        hide_input=True,
        help="Initial admin password (stored as Argon2id hash; never echoed).",
    ),
    full_name: str = typer.Option("", "--full-name", help="Optional admin full name."),
    database_url: str | None = typer.Option(
        None,
        "--database-url",
        help="Database URL override (defaults to PHARMA_AD_DATABASE_URL / DATABASE_URL).",
    ),
) -> None:
    """Idempotently create the initial organization, admin user, and org-wide admin membership."""
    try:
        db_url = _resolve_database_url(database_url)
        summary = asyncio.run(
            _bootstrap_admin(
                db_url=db_url,
                org_name=org,
                email=email,
                password=password,
                full_name=full_name,
            )
        )
    except (RuntimeError, ValueError) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Admin bootstrap OK[/green]\n"
        f"Organization: {escape(summary['org_name'])} "
        f"(slug={escape(summary['org_slug'])}, status={summary['org_status']})\n"
        f"Admin user: {escape(summary['email'])} "
        f"(status={summary['user_status']}, role=admin, membership={summary['membership_status']})"
    )


@app.command("seed-fas")
def seed_fas(
    database_url: str | None = typer.Option(
        None,
        "--database-url",
        help="Database URL override (defaults to PHARMA_AD_DATABASE_URL / DATABASE_URL).",
    ),
    case_law_dir: Path | None = typer.Option(
        None,
        "--case-law-dir",
        help="Optional path to the case_law directory containing fas_decisions/*.md.",
    ),
    no_embed: bool = typer.Option(
        False,
        "--no-embed",
        help="Skip embedding generation and store FAS decisions lexically only.",
    ),
) -> None:
    """Idempotently index `case_law/fas_decisions/*.md` into global `knowledge_entries`."""
    try:
        db_url = _resolve_database_url(database_url)
        inserted, total, embed_mode = asyncio.run(
            _seed_fas(
                db_url=db_url,
                case_law_dir=case_law_dir,
                no_embed=no_embed,
            )
        )
    except (RuntimeError, ValueError) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]FAS seed OK[/green]: inserted={inserted}, total_global_fas={total}, "
        f"embeddings={escape(embed_mode)}"
    )


@app.command("eval")
def eval_cmd(
    dataset: Path = typer.Option(
        Path("case_law/regression_dataset"),
        "--dataset",
        help="Directory with .jsonl files of {input, expected_rule_ids}",
    ),
) -> None:
    """Run the regression dataset (LLM calls, PHARMA_AD_LLM_BASE_URL / PHARMA_AD_LLM_API_KEY required)."""
    files = sorted(dataset.glob("*.jsonl"))
    if not files:
        console.print(f"[yellow]No .jsonl files in {dataset}[/yellow]")
        raise typer.Exit(code=1)

    cases: list[dict] = []
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                cases.append(json.loads(line))

    console.print(f"Loaded {len(cases)} regression cases from {len(files)} file(s).")
    passed = 0
    errored = 0
    for i, case in enumerate(cases, 1):
        creative = TextCreative(text=case["input"], creative_id=case.get("id", f"case-{i}"))
        try:
            report = asyncio.run(run_compliance(creative, include_rewrite=False))
        except (LLMUnavailableError, LLMOutputError) as e:
            errored += 1
            console.print(
                f"  [magenta]ERROR[/magenta] case-{i}: pipeline aborted — "
                f"{type(e).__name__}: {e}"
            )
            continue
        found = {v.rule_id.value for v in report.violations}
        expected = set(case["expected_rule_ids"])
        # Recall: every expected rule must be found. Precision: a "clean" case
        # (no expected rules) must produce zero findings — that is how we catch
        # false positives, since `issubset` is trivially true for an empty set.
        recall_ok = expected.issubset(found)
        is_clean = not expected
        ok = recall_ok and (not is_clean or not found)
        unexpected = found - expected
        passed += int(ok)
        status = "[green]PASS[/green]" if ok else "[red]FAIL[/red]"
        line = f"  {status} case-{i}: expected={expected or '∅ (clean)'}, got={found or '∅'}"
        if unexpected:
            line += f" [yellow](extra: {unexpected})[/yellow]"
        console.print(line)

    summary = f"\n[bold]{passed}/{len(cases)} cases passed"
    if errored:
        summary += f", {errored} errored (infrastructure)"
    summary += ".[/bold]"
    console.print(summary)
    if passed != len(cases):
        raise typer.Exit(code=1)


_SEV_COLORS = {
    Severity.CRITICAL: "red",
    Severity.WARNING: "yellow",
    Severity.RECOMMENDATION: "blue",
}


def _render(report: ComplianceReport) -> None:
    header = (
        f"[bold]Compliance Report[/bold]\n"
        f"Source: {report.source_kind} | Drug class: {report.drug_class.value} | "
        f"Compliant: {'[green]YES[/green]' if report.is_compliant else '[red]NO[/red]'}"
    )
    console.print(Panel(header, expand=False))

    failed = _failed_checkers(report)
    if failed:
        checkers_text = ", ".join(escape(name) for name in failed)
        console.print(
            Panel(
                f"Не удалось выполнить чекеры: [bold]{checkers_text}[/bold]. "
                "Отчёт содержит частичные результаты — повторите проверку для полноты.",
                title="[bold yellow]⚠ Частичный результат[/bold yellow]",
                border_style="yellow",
                expand=False,
            )
        )

    if not report.violations:
        console.print("[green]No violations found.[/green]")
    else:
        table = Table(title=f"{len(report.violations)} finding(s)", show_lines=True)
        table.add_column("Severity")
        table.add_column("Rule")
        table.add_column("Quote", overflow="fold")
        table.add_column("Why / Fix", overflow="fold")
        for v in report.violations:
            colour = _SEV_COLORS.get(v.severity, "white")
            why = v.explanation + (f"\n→ {v.suggested_fix}" if v.suggested_fix else "")
            table.add_row(
                f"[{colour}]{v.severity.value}[/{colour}]",
                v.rule_id.value,
                escape(v.quote) if v.quote else "[dim](absence)[/dim]",
                escape(why),
            )
        console.print(table)

    # Prefer the per-variant view when available; fall back to the legacy
    # single rewritten_text field for backwards-compat (--no-rewrite, etc.).
    if report.rewrite_variants:
        for variant in report.rewrite_variants:
            score = (
                f" · {variant.quality_score.total}/100"
                if variant.quality_score is not None
                else ""
            )
            status = (
                "[green]compliance OK[/green]"
                if variant.compliance_passed
                else f"[red]{len(variant.recheck_violations)} residual issue(s)[/red]"
            )
            title = f"Rewrite — {variant.frame}-led{score} · {status}"
            console.print(Panel(escape(variant.text), title=title, expand=False))
    elif report.rewritten_text:
        console.print(
            Panel(escape(report.rewritten_text), title="Rewritten (compliant)", expand=False)
        )


if __name__ == "__main__":
    app()
