# ergo-vibe-qa

Autonomous full-stack **seam & API breaker** for vibe-coded apps. It maps your repo's routes, schemas, and frontend calls, fires live adversarial HTTP probes at your running app, and verifies every bug it reports with a replayable `curl`.

The model is pluggable:

- **`bedrock`** (default): Amazon Ergo-1.0 via AWS Bedrock Converse API.
- **`local`**: any OpenAI-compatible server (Ollama, LM Studio, vLLM). Use this for development while you wait for Ergo access, then switch with one env var.

## Quickstart

```bash
uv sync
```

### Option A: Local model (Ollama / LM Studio)

```bash
export ERGO_VIBE_QA_PROVIDER=local
export ERGO_VIBE_QA_LOCAL_BASE_URL=http://localhost:11434/v1   # Ollama; LM Studio is http://localhost:1234/v1
export ERGO_VIBE_QA_LOCAL_MODEL=qwen2.5-coder:14b               # must support tool calling

uv run ergo-vibe-qa --check                                     # verify the model responds
uv run ergo-vibe-qa --repo ../my-vibe-app --url http://localhost:3000
```

Make sure the model's context window is large enough for the repo snapshot (default packs up to ~180k chars). Ollama defaults to a small context and will silently truncate it. Raise it with `OLLAMA_CONTEXT_LENGTH=32768` when starting `ollama serve`. In LM Studio, set the context length when loading the model.

### Option B: Amazon Ergo-1.0 on Bedrock

```bash
export ERGO_VIBE_QA_PROVIDER=bedrock          # default, can be omitted
export ERGO_VIBE_QA_MODEL=global.amazon.ergo-1.0
export AWS_PROFILE=your-profile               # or: export AWS_BEARER_TOKEN_BEDROCK=...

uv run ergo-vibe-qa --check --region us-west-2
uv run ergo-vibe-qa --repo ../my-vibe-app --url http://localhost:3000 --region us-west-2
```

Switching later is just changing `ERGO_VIBE_QA_PROVIDER` back to `bedrock`. Flags override env vars: `--provider`, `--model`, `--local-base-url`.

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `ERGO_VIBE_QA_PROVIDER` | `bedrock` | `bedrock` or `local` |
| `ERGO_VIBE_QA_MODEL` | `global.amazon.ergo-1.0` | Bedrock inference profile ID |
| `ERGO_VIBE_QA_LOCAL_MODEL` | _(required for local)_ | Model name on your local server |
| `ERGO_VIBE_QA_LOCAL_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible base URL |
| `ERGO_VIBE_QA_LOCAL_API_KEY` | `not-needed` | Only if your local server requires a key |

## What It Catches

- **`UNHANDLED_500`**: empty JSON bodies, `null` fields, wrong types, malformed payloads, or missing DB IDs that cause crashes.
- **`AUTH_BYPASS`**: state-changing endpoints that skip auth or allow access to other users' data.
- **`CONTRACT_DRIFT`**: frontend and backend disagree on field names or shapes.
- **`VALIDATION_GAP` / `LOGIC_BUG`**: negative amounts, empty required fields, unsafe state transitions.

Only findings confirmed by a replayed request are marked `VERIFIED` in the report.
