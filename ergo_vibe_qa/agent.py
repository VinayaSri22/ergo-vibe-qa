from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .backends import PROVIDER_BEDROCK, PROVIDER_LOCAL, ModelBackend
from .context import RepoSnapshot
from .tools import TOOL_SPECS, QAWorkspace

SYSTEM_PROMPT = """You are Ergo-Vibe-QA, an autonomous full-stack seam & API security/reliability breaker.
You are auditing a running "vibe-coded" application by cross-referencing its actual source code against live HTTP behavior.

## What Vibe-Coded Apps Get Wrong (Focus Here)
1. **Frontend-Backend Contract Drift (`CONTRACT_DRIFT`):**
   - UI `fetch`/`axios` sends `{ userId: "12" }` or camelCase keys while backend expects `{ user_id: 12 }` or crashes/silently drops fields.
   - Frontend assumes response field `data.items.map(...)` while error responses omit `items`.
2. **Unhandled 500s & Crashes (`UNHANDLED_500`):**
   - Empty `{}` JSON body, `null` fields, wrong primitive types (`{"amount": "abc"}`), negative numbers, malformed JSON (`raw_body="{bad"`), or non-existent DB IDs (`/api/items/999999` or invalid UUID) trigger uncaught exceptions / `500 Internal Server Error` / stack trace leaks instead of clean `400`/`404`/`422`.
3. **Missing Auth / Broken Access Control (`AUTH_BYPASS`):**
   - Frontend hides a button behind login, or other routes check auth, while a sensitive GET/POST/PUT/DELETE endpoint forgets middleware and returns `2xx` without credentials or allows modifying another user's resource (IDOR).
4. **Dangerous Validation / Logic Gaps (`VALIDATION_GAP` / `LOGIC_BUG`):**
   - Accepting negative quantities/prices, empty required strings creating corrupt DB rows, or duplicate/race-prone state transitions.

## Strict Triage Rule: `TEST_ISSUE` vs `APP_BUG`
- **NEVER report a `TEST_ISSUE` as a bug:**
  - If you guessed a route that doesn't exist and got `404`, that is NOT a bug. Check the repo files first!
  - If you sent invalid input or omitted auth and the server cleanly returned `400`, `401`, `403`, `404`, or `422` with a safe error message, the app PASSED that check—do NOT call `record_finding`.
- **ONLY call `record_finding` for real `APP_BUG`s** backed by both code inspection and a live `http_probe` response.

## Execution Workflow
1. Inspect the provided repository snapshot. Use `read_file` or `search_repo` ONLY if an important route/frontend file was truncated or omitted.
2. Build a quick mental map of exposed HTTP endpoints, expected payloads, auth checks, and how frontend code calls them.
3. Probe endpoints systematically with `http_probe` (batch multiple `http_probe` tool calls in a single turn whenever independent to move fast!):
   - Baseline valid request (or seed a test item if needed to test downstream routes).
   - Unauthenticated / missing-header access on state-changing or private routes.
   - Adversarial seam probes: empty `{}` body, `null` values, wrong types, negative/zero numbers, missing DB row IDs, and frontend-vs-backend field mismatches.
4. Immediately call `record_finding` for each real bug you uncover.
5. Finish with a crisp executive summary of routes tested, seams verified healthy, and bugs uncovered.
"""


@dataclass
class TurnStat:
    turn: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latency_ms: float

    @property
    def output_tok_per_s(self) -> float:
        if self.latency_ms <= 0:
            return 0.0
        return self.output_tokens / (self.latency_ms / 1000.0)


@dataclass
class RunMetrics:
    model_id: str
    region: str
    provider: str = PROVIDER_BEDROCK
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    bedrock_latency_ms: float = 0.0
    wall_clock_s: float = 0.0
    turn_stats: list[TurnStat] = field(default_factory=list)

    @property
    def is_local(self) -> bool:
        return self.provider == PROVIDER_LOCAL

    @property
    def provider_label(self) -> str:
        return "local OpenAI-compatible endpoint" if self.is_local else "Amazon Bedrock"

    @property
    def cost_label(self) -> str:
        return "Local Model Cost" if self.is_local else "Bedrock Cost"

    def _rates(self) -> tuple[float, float, float, float]:
        if self.is_local:
            return (0.0, 0.0, 0.0, 0.0)
        # Official Amazon Ergo-1.0 Bedrock rates per 1M tokens (Global vs US CRIS)
        if self.model_id.startswith("us."):
            return (1.10, 3.30, 0.033, 1.375)
        return (1.00, 3.00, 0.03, 1.25)

    @property
    def avg_output_tok_per_s(self) -> float:
        if self.bedrock_latency_ms <= 0:
            return 0.0
        return self.output_tokens / (self.bedrock_latency_ms / 1000.0)

    @property
    def peak_output_tok_per_s(self) -> float:
        return max((t.output_tok_per_s for t in self.turn_stats), default=0.0)

    @property
    def total_cost_usd(self) -> float:
        in_r, out_r, cr_r, cw_r = self._rates()
        return (
            self.input_tokens * in_r
            + self.output_tokens * out_r
            + self.cache_read_tokens * cr_r
            + self.cache_write_tokens * cw_r
        ) / 1_000_000.0

    @property
    def cache_savings_usd(self) -> float:
        in_r, _, cr_r, _ = self._rates()
        return max(0.0, self.cache_read_tokens * (in_r - cr_r) / 1_000_000.0)

    @property
    def cache_hit_ratio(self) -> float:
        denom = self.input_tokens + self.cache_read_tokens + self.cache_write_tokens
        if denom <= 0:
            return 0.0
        return (self.cache_read_tokens / denom) * 100.0


@dataclass
class AgentResult:
    summary_markdown: str
    metrics: RunMetrics


def check_connection(backend: ModelBackend) -> tuple[bool, str, float]:
    """Smoke-test the model backend. Returns (ok, reply_or_error, output_tok_per_s)."""
    t0 = time.perf_counter()
    resp = backend.converse(
        system=[],
        messages=[{"role": "user", "content": [{"text": "Reply with exactly: ERGO_READY"}]}],
        tools=[],
        max_tokens=8192,
    )
    elapsed_ms = float(resp.get("metrics", {}).get("latencyMs") or (time.perf_counter() - t0) * 1000)
    out_toks = int(resp.get("usage", {}).get("outputTokens", 0))
    tok_s = out_toks / (elapsed_ms / 1000.0) if elapsed_ms > 0 else 0.0
    blocks = resp.get("output", {}).get("message", {}).get("content", [])
    text = " ".join(b["text"] for b in blocks if "text" in b).strip()
    return True, text, tok_s


def run_ergo_qa_loop(
    snapshot: RepoSnapshot,
    workspace: QAWorkspace,
    backend: ModelBackend,
    max_turns: int = 12,
    max_tokens: int = 16384,
    extra_focus: str = "",
    on_turn: Callable[[TurnStat, str], None] | None = None,
) -> AgentResult:
    # Ergo-1.0 needs >= 8192 output tokens because it reasons before answering.
    effective_max_tokens = max(8192, max_tokens) if backend.provider == PROVIDER_BEDROCK else max_tokens

    user_goal = (
        f"Audit the running application at `{workspace.base_url}` against its source code.\n"
        "Find all real full-stack seam bugs (unhandled 500s, missing auth, contract drift, validation/logic bugs). "
        "Batch independent `http_probe` calls in parallel where possible, verify findings via `record_finding`, "
        "and provide a concise final QA summary."
    )
    if extra_focus.strip():
        user_goal += f"\n\nExtra focus / auth hints from user:\n{extra_focus.strip()}"

    messages: list[dict[str, Any]] = [{"role": "user", "content": [{"text": user_goal}]}]
    metrics = RunMetrics(provider=backend.provider, model_id=backend.model_id, region=backend.region)
    final_text = ""
    wall_t0 = time.perf_counter()

    for turn in range(1, max_turns + 1):
        call_t0 = time.perf_counter()
        response = backend.converse(
            system=[SYSTEM_PROMPT, snapshot.context_text],
            messages=messages,
            tools=TOOL_SPECS,
            max_tokens=effective_max_tokens,
        )
        wall_call_ms = (time.perf_counter() - call_t0) * 1000.0

        usage = response.get("usage", {})
        in_tok = int(usage.get("inputTokens", 0))
        out_tok = int(usage.get("outputTokens", 0))
        cr_tok = int(usage.get("cacheReadInputTokens", 0))
        cw_tok = int(usage.get("cacheWriteInputTokens", 0))
        latency_ms = float(response.get("metrics", {}).get("latencyMs") or wall_call_ms)

        t_stat = TurnStat(
            turn=turn,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cr_tok,
            cache_write_tokens=cw_tok,
            latency_ms=latency_ms,
        )
        metrics.turns = turn
        metrics.input_tokens += in_tok
        metrics.output_tokens += out_tok
        metrics.cache_read_tokens += cr_tok
        metrics.cache_write_tokens += cw_tok
        metrics.bedrock_latency_ms += latency_ms
        metrics.turn_stats.append(t_stat)

        assistant_msg = response["output"]["message"]
        messages.append(assistant_msg)
        content_blocks = assistant_msg.get("content", [])

        text_parts = [b["text"] for b in content_blocks if "text" in b and b["text"].strip()]
        turn_note = text_parts[-1].strip() if text_parts else ""
        if on_turn:
            on_turn(t_stat, turn_note)

        tool_uses = [b["toolUse"] for b in content_blocks if "toolUse" in b]
        stop_reason = response.get("stopReason", "")

        if stop_reason == "tool_use" and tool_uses:
            tool_results: list[dict[str, Any]] = []
            for tu in tool_uses:
                result_payload, status = workspace.execute(tu["name"], tu.get("input") or {})
                tool_results.append(
                    {
                        "toolResult": {
                            "toolUseId": tu["toolUseId"],
                            "content": [{"json": result_payload}],
                            "status": status,
                        }
                    }
                )
            messages.append({"role": "user", "content": tool_results})
            continue

        if text_parts:
            final_text = "\n\n".join(text_parts)
        break

    metrics.wall_clock_s = time.perf_counter() - wall_t0
    return AgentResult(summary_markdown=final_text, metrics=metrics)
