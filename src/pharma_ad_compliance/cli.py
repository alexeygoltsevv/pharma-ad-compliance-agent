"""CLI entrypoint — `compliance check|serve|eval ...` after `pip install -e .`."""
from __future__ import annotations

import asyncio
import json
from enum import Enum
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from .agents._llm import LLMOutputError, LLMUnavailableError
from .agents.parser_agent import ParserInputError
from .pipeline import run_compliance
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


@app.command("eval")
def eval_cmd(
    dataset: Path = typer.Option(
        Path("case_law/regression_dataset"),
        "--dataset",
        help="Directory with .jsonl files of {input, expected_rule_ids}",
    ),
) -> None:
    """Run the regression dataset (LLM calls, GEMINI_API_KEY or Vertex ADC required)."""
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
