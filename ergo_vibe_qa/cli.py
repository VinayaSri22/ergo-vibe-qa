from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import httpx
import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .agent import TurnStat, check_connection, run_ergo_qa_loop
from .backends import (
    DEFAULT_BEDROCK_MODEL,
    DEFAULT_LOCAL_BASE_URL,
    PROVIDER_BEDROCK,
    PROVIDER_LOCAL,
    BedrockBackend,
    LocalOpenAIBackend,
    ModelBackend,
)
from .context import build_repo_snapshot
from .report import render_html_report, render_markdown_report, save_report
from .tools import Finding, ProbeRecord, QAWorkspace

# Load .env from the current directory before Typer reads envvar defaults.
# Real shell environment variables still win over .env values.
load_dotenv(override=False)

app = typer.Typer(
    name="ergo-vibe-qa",
    help="Autonomous full-stack seam & API breaker. Model: Amazon Ergo-1.0 on Bedrock, or any local OpenAI-compatible server.",
    add_completion=False,
)
console = Console()


def _status_style(code: int) -> str:
    if code >= 500:
        return "bold white on red"
    if code >= 400:
        return "yellow"
    if 200 <= code < 300:
        return "green"
    return "cyan"


def _severity_style(sev: str) -> str:
    return {
        "CRITICAL": "bold white on red",
        "HIGH": "bold red",
        "MEDIUM": "bold yellow",
        "LOW": "cyan",
    }.get(sev.upper(), "white")


def _resolve_backend(provider: str, model: str | None, region: str, local_base_url: str) -> ModelBackend:
    provider = provider.strip().lower()

    if provider == PROVIDER_LOCAL:
        model_id = model or os.environ.get("ERGO_VIBE_QA_LOCAL_MODEL")
        if not model_id:
            raise typer.BadParameter(
                "Local provider needs a model name: pass --model or set ERGO_VIBE_QA_LOCAL_MODEL "
                "(e.g. qwen2.5-coder:14b for Ollama)."
            )
        return LocalOpenAIBackend(model=model_id, base_url=local_base_url or DEFAULT_LOCAL_BASE_URL)

    if provider == PROVIDER_BEDROCK:
        model_id = model or os.environ.get("ERGO_VIBE_QA_MODEL") or DEFAULT_BEDROCK_MODEL
        if model_id == "amazon.ergo-1.0":
            raise typer.BadParameter(
                "Use the cross-Region inference profile 'global.amazon.ergo-1.0' or 'us.amazon.ergo-1.0', "
                "not the base model ID 'amazon.ergo-1.0'."
            )
        return BedrockBackend(model_id=model_id, region=region)

    raise typer.BadParameter(f"Unknown provider '{provider}'. Use 'bedrock' or 'local'.")


@app.command()
def main(
    repo: Annotated[
        Path | None,
        typer.Option("--repo", "-r", help="Path to the target full-stack repository."),
    ] = None,
    url: Annotated[
        str,
        typer.Option("--url", "-u", help="Running local base URL of the target app (e.g. http://localhost:3000)."),
    ] = "http://localhost:3000",
    provider: Annotated[
        str,
        typer.Option(
            "--provider",
            "-p",
            envvar="ERGO_VIBE_QA_PROVIDER",
            help="Model backend: 'bedrock' (Amazon Ergo-1.0) or 'local' (OpenAI-compatible server).",
        ),
    ] = PROVIDER_BEDROCK,
    model: Annotated[
        str | None,
        typer.Option(
            "--model",
            "-m",
            help="Model ID. Bedrock: env ERGO_VIBE_QA_MODEL (default global.amazon.ergo-1.0). "
            "Local: env ERGO_VIBE_QA_LOCAL_MODEL (e.g. qwen2.5-coder:14b).",
        ),
    ] = None,
    local_base_url: Annotated[
        str,
        typer.Option(
            "--local-base-url",
            envvar="ERGO_VIBE_QA_LOCAL_BASE_URL",
            help="OpenAI-compatible base URL for the local provider. Ollama: http://localhost:11434/v1, LM Studio: http://localhost:1234/v1",
        ),
    ] = DEFAULT_LOCAL_BASE_URL,
    region: Annotated[
        str,
        typer.Option("--region", help="AWS Bedrock region (e.g. us-west-2, us-east-1). Bedrock only."),
    ] = "us-west-2",
    max_turns: Annotated[
        int,
        typer.Option("--max-turns", help="Maximum agent tool-use turns."),
    ] = 12,
    max_tokens: Annotated[
        int,
        typer.Option("--max-tokens", help="Max output+reasoning tokens per turn."),
    ] = 16384,
    focus: Annotated[
        str,
        typer.Option(
            "--focus",
            "-f",
            help="Optional test hint, e.g. a sample Bearer token, test credentials, or specific routes to focus on.",
        ),
    ] = "",
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Markdown report output file."),
    ] = Path("ergo-report.md"),
    html_report: Annotated[
        bool,
        typer.Option("--html/--no-html", help="Also write a self-contained HTML report next to the Markdown one."),
    ] = True,
    check: Annotated[
        bool,
        typer.Option("--check", help="Verify the selected model backend is reachable, then exit."),
    ] = False,
) -> None:
    backend = _resolve_backend(provider, model, region, local_base_url)

    console.print(
        Panel.fit(
            Text.assemble(
                ("ERGO-VIBE-QA ", "bold bright_cyan"),
                ("v0.2", "dim"),
                ("  |  ", "dim"),
                (backend.model_id, "bold yellow"),
                (f"  [{backend.provider}]", "dim"),
            ),
            border_style="bright_cyan",
        )
    )

    if check:
        with console.status(f"[cyan]Testing {backend.provider} model {backend.model_id}..."):
            try:
                ok, reply, tok_s = check_connection(backend)
            except Exception as exc:  # noqa: BLE001
                console.print(f"[bold red]Model check failed:[/bold red] {exc}")
                raise typer.Exit(code=1) from exc
        if not ok:
            console.print(f"[bold red]{reply}[/bold red]")
            raise typer.Exit(code=1)
        console.print(
            f"[bold green]Model connected![/bold green] Response: [bold]{reply}[/bold] "
            f"([cyan]{tok_s:.0f} output tok/s[/cyan])"
        )
        raise typer.Exit(code=0)

    if repo is None:
        console.print("[bold red]Missing required option:[/bold red] --repo ./path/to/app (or use --check)")
        raise typer.Exit(code=2)

    repo_path = repo.expanduser().resolve()
    if not repo_path.is_dir():
        console.print(f"[bold red]Repository directory not found:[/bold red] {repo_path}")
        raise typer.Exit(code=2)

    # 1. Verify target server is reachable before spending tokens
    base_url = url.rstrip("/")
    try:
        httpx.get(base_url, timeout=4.0, follow_redirects=True)
    except httpx.RequestError as exc:
        console.print(
            f"[bold red]Target app is not reachable at {base_url}:[/bold red] {exc}\n"
            "[dim]Start your local dev server first (e.g. `npm run dev`), then re-run ergo-vibe-qa.[/dim]"
        )
        raise typer.Exit(code=1) from exc

    # 2. Snapshot repository seams
    with console.status(f"[cyan]Scanning repository seams in {repo_path.name}..."):
        snapshot = build_repo_snapshot(repo_path)

    console.print(
        f"[green]Repo mapped:[/green] [bold]{repo_path.name}[/bold] "
        f"([cyan]{snapshot.stack_summary}[/cyan]) — packed [bold]{snapshot.packed_files}[/bold]/{snapshot.total_files} "
        f"seam files ({len(snapshot.context_text):,} chars of context)."
    )

    def handle_turn(stat: TurnStat, note: str) -> None:
        cache_info = (
            f"cache_read={stat.cache_read_tokens:,}"
            if stat.cache_read_tokens
            else f"in={stat.input_tokens + stat.cache_write_tokens:,}"
        )
        console.print(
            f"\n[bold magenta]Turn {stat.turn}[/bold magenta] "
            f"[dim]({stat.output_tok_per_s:.0f} tok/s | out={stat.output_tokens:,} | {cache_info})[/dim]"
        )
        if note:
            first_line = note.splitlines()[0][:140]
            console.print(f"  [italic dim]{first_line}[/italic dim]")

    def handle_probe(rec: ProbeRecord) -> None:
        style = _status_style(rec.status_code)
        suffix = f" [dim]— {rec.note}[/dim]" if rec.note else ""
        console.print(
            f"  [{style}] {rec.status_code} [/{style}] [bold]{rec.method:6}[/bold] {rec.path} "
            f"[dim]({rec.elapsed_ms:.0f}ms)[/dim]{suffix}"
        )

    def handle_finding(f: Finding) -> None:
        v_tag = "[bold green]VERIFIED[/bold green]" if f.verified else "[yellow]LOGGED[/yellow]"
        sev_style = _severity_style(f.severity)
        console.print(
            f"  [bold red]BUG![/bold red] [{sev_style}]{f.severity}[/{sev_style}] [{f.category}] "
            f"[bold]{f.title}[/bold] on `{f.endpoint}` ({v_tag})"
        )

    workspace = QAWorkspace(
        repo_root=repo_path,
        base_url=base_url,
        on_probe=handle_probe,
        on_finding=handle_finding,
    )

    try:
        result = run_ergo_qa_loop(
            snapshot=snapshot,
            workspace=workspace,
            backend=backend,
            max_turns=max_turns,
            max_tokens=max_tokens,
            extra_focus=focus,
            on_turn=handle_turn,
        )
    finally:
        workspace.close()

    # 3. Benchmark scorecard (screenshot-friendly for LinkedIn)
    m = result.metrics
    unique_routes = len({f"{p.method} {p.path.split('?')[0]}" for p in workspace.probes})
    confirmed = sum(1 for f in workspace.findings if f.verified)

    score = Table.grid(padding=(0, 3))
    score.add_column(style="bold cyan")
    score.add_column()
    score.add_column(style="bold cyan")
    score.add_column()

    score.add_row("Target App", f"{repo_path.name} ({snapshot.stack_summary})", "Model", f"{m.model_id} [{m.provider}]")
    score.add_row(
        "HTTP Probes",
        f"{len(workspace.probes)} ({unique_routes} endpoints)",
        "Throughput",
        f"[bold green]{m.avg_output_tok_per_s:.0f} tok/s[/bold green] avg ({m.peak_output_tok_per_s:.0f} peak)",
    )
    score.add_row(
        "Bugs Found",
        f"[bold red]{len(workspace.findings)}[/bold red] ({confirmed} replay-verified)",
        "Wall Runtime",
        f"{m.wall_clock_s:.1f}s ({m.turns} turns)",
    )
    score.add_row(
        "Cache Hit",
        f"{m.cache_hit_ratio:.0f}% ({m.cache_read_tokens:,} tok read)",
        m.cost_label,
        f"[bold yellow]${m.total_cost_usd:.4f}[/bold yellow] (saved ${m.cache_savings_usd:.4f})",
    )

    console.print()
    console.print(
        Panel(
            score,
            title="[bold bright_cyan]Ergo-Vibe-QA Benchmark Scorecard[/bold bright_cyan]",
            border_style="bright_cyan",
        )
    )

    if workspace.findings:
        bug_table = Table(title="Confirmed Full-Stack Seam Bugs", show_lines=True)
        bug_table.add_column("Severity", no_wrap=True)
        bug_table.add_column("Category", no_wrap=True)
        bug_table.add_column("Endpoint", style="bold")
        bug_table.add_column("Bug & Root Cause")
        for f in workspace.findings:
            sev_style = _severity_style(f.severity)
            bug_table.add_row(
                f"[{sev_style}]{f.severity}[/{sev_style}]",
                f.category,
                f.endpoint,
                f"{f.title}\n[dim]{f.root_cause_file}[/dim]",
            )
        console.print(bug_table)

    md_content = render_markdown_report(
        repo_name=repo_path.name,
        base_url=base_url,
        snapshot=snapshot,
        workspace=workspace,
        result=result,
    )
    saved = save_report(output, md_content)
    console.print(f"\n[green]Markdown report + curl reproducers saved to:[/green] [bold]{saved}[/bold]")

    if html_report:
        html_path = save_report(
            output.with_suffix(".html"),
            render_html_report(
                repo_name=repo_path.name,
                base_url=base_url,
                snapshot=snapshot,
                workspace=workspace,
                result=result,
            ),
        )
        console.print(f"[green]HTML report saved to:[/green] [bold]{html_path.resolve()}[/bold]")


if __name__ == "__main__":
    app()
