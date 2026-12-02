from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .agent import AgentResult
from .context import RepoSnapshot
from .tools import QAWorkspace


def render_markdown_report(
    repo_name: str,
    base_url: str,
    snapshot: RepoSnapshot,
    workspace: QAWorkspace,
    result: AgentResult,
) -> str:
    m = result.metrics
    unique_routes = len({f"{p.method} {p.path.split('?')[0]}" for p in workspace.probes})
    confirmed = sum(1 for f in workspace.findings if f.verified)
    status_5xx = sum(1 for p in workspace.probes if p.status_code >= 500)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines: list[str] = [
        f"# Ergo-Vibe-QA Audit Report — `{repo_name}`",
        f"_Generated {ts} using `{m.model_id}` ({m.provider_label}, region: {m.region}) against `{base_url}`_",
        "",
        "## Benchmark Scorecard",
        f"- **Detected Stack:** {snapshot.stack_summary}",
        f"- **Repo Context Packed:** {snapshot.packed_files} / {snapshot.total_files} files",
        f"- **Live HTTP Probes Executed:** {len(workspace.probes)} ({unique_routes} unique method+path endpoints, {status_5xx} returned `5xx`)",
        f"- **Application Bugs Logged:** {len(workspace.findings)} ({confirmed} verified via deterministic replay)",
        f"- **Agent Turns:** {m.turns}",
        f"- **Model Throughput:** **{m.avg_output_tok_per_s:.1f} tok/s** avg (**{m.peak_output_tok_per_s:.1f} tok/s** peak)",
        f"- **Wall-Clock Runtime:** {m.wall_clock_s:.1f}s",
        f"- **Tokens:** {m.input_tokens:,} uncached in | {m.cache_read_tokens:,} cache read ({m.cache_hit_ratio:.0f}% hit) | {m.output_tokens:,} out",
        f"- **{m.cost_label}:** **${m.total_cost_usd:.4f}** (saved ${m.cache_savings_usd:.4f} via prompt caching)",
        "",
    ]

    if workspace.findings:
        lines.append("## Confirmed Seam & API Findings")
        lines.append("")
        for idx, f in enumerate(workspace.findings, start=1):
            badge = "VERIFIED" if f.verified else "UNVERIFIED_REPLAY"
            lines.extend(
                [
                    f"### {idx}. [{f.severity}] [{f.category}] {f.title} ({badge})",
                    f"- **Endpoint:** `{f.endpoint}`",
                    f"- **Root Cause File:** `{f.root_cause_file}`",
                    f"- **Expected:** {f.expected}",
                    f"- **Actual:** {f.actual}",
                    "- **Reproduce with `curl`:**",
                    "```bash",
                    f.curl_repro,
                    "```",
                    "",
                ]
            )
    else:
        lines.extend(
            [
                "## Findings",
                "No application bugs were logged during this run.",
                "",
            ]
        )

    if result.summary_markdown.strip():
        lines.extend(
            [
                "## Agent Executive Summary",
                result.summary_markdown.strip(),
                "",
            ]
        )

    lines.extend(
        [
            "---",
            "## Ready-to-Share Benchmark Snippet",
            "```text",
            f"Target App: {repo_name} ({snapshot.stack_summary})",
            f"Model: {m.model_id} via {m.provider_label}",
            f"Probes Fired: {len(workspace.probes)} across {unique_routes} endpoints in {m.wall_clock_s:.1f}s",
            f"Throughput: {m.avg_output_tok_per_s:.0f} tok/s avg ({m.peak_output_tok_per_s:.0f} tok/s peak)",
            f"Bugs Caught: {len(workspace.findings)} ({confirmed} replay-verified)",
            f"{m.cost_label}: ${m.total_cost_usd:.4f} ({m.cache_hit_ratio:.0f}% prompt cache hit)",
            "```",
            "",
        ]
    )

    return "\n".join(lines)


def save_report(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path
