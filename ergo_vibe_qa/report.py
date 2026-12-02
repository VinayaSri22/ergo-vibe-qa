from __future__ import annotations

import html as _html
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


_HTML_CSS = """
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--text:#e6edf3;--muted:#8b949e;
--ok:#3fb950;--warn:#d29922;--bad:#f85149;--accent:#58a6ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1100px;margin:0 auto;padding:32px 20px 64px}
h1{margin:0 0 4px;font-size:24px}
h2{margin:36px 0 12px;font-size:17px;border-bottom:1px solid var(--line);padding-bottom:6px}
.sub{color:var(--muted);font-size:13px}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px}
pre{background:#010409;border:1px solid var(--line);border-radius:6px;padding:12px;
overflow-x:auto;white-space:pre-wrap;word-break:break-all;margin:8px 0 0}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-top:20px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.card .v{font-size:20px;font-weight:600}
.card .k{color:var(--muted);font-size:12px;margin-top:2px}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.finding{background:var(--panel);border:1px solid var(--line);border-left-width:4px;
border-radius:8px;padding:14px 16px;margin-bottom:12px}
.finding.sev-critical,.finding.sev-high{border-left-color:var(--bad)}
.finding.sev-medium{border-left-color:var(--warn)}
.finding.sev-low{border-left-color:var(--accent)}
.finding h3{margin:0 0 6px;font-size:15px}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;font-weight:600;
margin-right:6px;border:1px solid var(--line);color:var(--muted)}
.tag.sev-critical{background:var(--bad);color:#fff;border-color:var(--bad)}
.tag.sev-high{color:var(--bad);border-color:var(--bad)}
.tag.sev-medium{color:var(--warn);border-color:var(--warn)}
.tag.sev-low{color:var(--accent);border-color:var(--accent)}
.kv{margin:4px 0}.kv b{color:var(--muted);font-weight:600}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
border-radius:8px;overflow:hidden}
th,td{text-align:left;padding:7px 12px;border-bottom:1px solid var(--line);font-size:13px}
th{color:var(--muted);font-weight:600;background:#0d1117}
tr:last-child td{border-bottom:none}
.st{font-weight:700;font-family:ui-monospace,Menlo,monospace}
.s2{color:var(--ok)}.s3{color:var(--accent)}.s4{color:var(--warn)}.s5{color:var(--bad)}
.empty{color:var(--muted);font-style:italic}
footer{margin-top:40px;color:var(--muted);font-size:12px}
"""


def _e(value: object) -> str:
    return _html.escape(str(value), quote=True)


def _status_class(code: int) -> str:
    if code >= 500:
        return "s5"
    if code >= 400:
        return "s4"
    if 200 <= code < 300:
        return "s2"
    return "s3"


def render_html_report(
    repo_name: str,
    base_url: str,
    snapshot: RepoSnapshot,
    workspace: QAWorkspace,
    result: AgentResult,
) -> str:
    """Self-contained HTML report (inline CSS, no external assets)."""
    m = result.metrics
    unique_routes = len({f"{p.method} {p.path.split('?')[0]}" for p in workspace.probes})
    status_5xx = sum(1 for p in workspace.probes if p.status_code >= 500)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    total_in = m.input_tokens + m.cache_read_tokens + m.cache_write_tokens

    cards: list[tuple[str, str, str]] = [
        ("Bugs logged", str(len(workspace.findings)), "bad" if workspace.findings else "ok"),
        ("HTTP probes", str(len(workspace.probes)), ""),
        ("Endpoints probed", str(unique_routes), ""),
        ("5xx responses", str(status_5xx), "bad" if status_5xx else "ok"),
        ("Throughput", f"{m.avg_output_tok_per_s:.0f} tok/s", ""),
        ("Wall-clock", f"{m.wall_clock_s:.1f}s", ""),
        (m.cost_label, f"${m.total_cost_usd:.4f}", ""),
        ("Prompt cache hit", f"{m.cache_hit_ratio:.0f}%", ""),
        ("Agent turns", str(m.turns), ""),
        ("Tokens in / out", f"{total_in:,} / {m.output_tokens:,}", ""),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="v {cls}">{_e(v)}</div><div class="k">{_e(k)}</div></div>'
        for k, v, cls in cards
    )

    if workspace.findings:
        parts: list[str] = []
        for idx, f in enumerate(workspace.findings, start=1):
            sev = f.severity.lower()
            replay = f"HTTP {f.replay_status}" if f.replay_status is not None else "replay failed"
            parts.append(
                f'<div class="finding sev-{_e(sev)}">'
                f'<h3>{idx}. {_e(f.title)}</h3>'
                f'<div><span class="tag sev-{_e(sev)}">{_e(f.severity)}</span>'
                f'<span class="tag">{_e(f.category)}</span>'
                f'<span class="tag">replay: {_e(replay)}</span></div>'
                f'<div class="kv"><b>Endpoint:</b> <code>{_e(f.endpoint)}</code></div>'
                f'<div class="kv"><b>Root cause:</b> <code>{_e(f.root_cause_file)}</code></div>'
                f'<div class="kv"><b>Expected:</b> {_e(f.expected)}</div>'
                f'<div class="kv"><b>Actual:</b> {_e(f.actual)}</div>'
                f'<pre>{_e(f.curl_repro)}</pre>'
                "</div>"
            )
        findings_html = "".join(parts)
    else:
        findings_html = '<p class="empty">No application bugs were logged during this run.</p>'

    if workspace.probes:
        rows = "".join(
            f"<tr><td>{i}</td>"
            f'<td class="st {_status_class(p.status_code)}">{p.status_code}</td>'
            f"<td><code>{_e(p.method)}</code></td><td><code>{_e(p.path)}</code></td>"
            f"<td>{p.elapsed_ms:.0f} ms</td><td>{_e(p.note)}</td></tr>"
            for i, p in enumerate(workspace.probes, start=1)
        )
        probes_html = (
            "<table><thead><tr><th>#</th><th>Status</th><th>Method</th><th>Path</th>"
            f"<th>Time</th><th>Why</th></tr></thead><tbody>{rows}</tbody></table>"
        )
    else:
        probes_html = '<p class="empty">No HTTP probes were executed.</p>'

    summary = result.summary_markdown.strip()
    summary_html = f"<pre>{_e(summary)}</pre>" if summary else '<p class="empty">No summary produced.</p>'

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Ergo-Vibe-QA report: {_e(repo_name)}</title><style>{_HTML_CSS}</style></head>"
        '<body><div class="wrap">'
        f"<h1>Ergo-Vibe-QA audit: {_e(repo_name)}</h1>"
        f'<div class="sub">{_e(ts)} &middot; model <code>{_e(m.model_id)}</code> '
        f"({_e(m.provider_label)}) &middot; target <code>{_e(base_url)}</code> "
        f"&middot; stack: {_e(snapshot.stack_summary)} &middot; "
        f"{snapshot.packed_files}/{snapshot.total_files} files in context</div>"
        f'<div class="cards">{cards_html}</div>'
        f"<h2>Findings ({len(workspace.findings)})</h2>{findings_html}"
        f"<h2>HTTP probe log ({len(workspace.probes)})</h2>{probes_html}"
        f"<h2>Agent summary</h2>{summary_html}"
        "<footer>Generated by ergo-vibe-qa. Replay status is the HTTP status returned when the "
        "harness re-sent the reproducer once; review each finding before filing it.</footer>"
        "</div></body></html>"
    )
