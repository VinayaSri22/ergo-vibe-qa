from __future__ import annotations

import json
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urljoin, urlparse

import httpx

from .context import BINARY_OR_NOISE_EXTS, IGNORED_DIRS, IGNORED_FILENAMES, is_secret_file

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "toolSpec": {
            "name": "read_file",
            "description": (
                "Read lines from a file inside the target repository to inspect route handlers, "
                "middleware, database schemas, or frontend fetch/axios calls."
            ),
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative file path inside the repository (e.g. 'src/app/api/orders/route.ts').",
                        },
                        "start_line": {
                            "type": "integer",
                            "description": "1-based starting line number (default 1).",
                        },
                        "end_line": {
                            "type": "integer",
                            "description": "1-based ending line number (default 250).",
                        },
                    },
                    "required": ["path"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "search_repo",
            "description": "Search repository files using a regex pattern (e.g. 'fetch\\(', 'router\\.', 'Authorization').",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "Regular expression pattern to search across source files.",
                        }
                    },
                    "required": ["pattern"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "http_probe",
            "description": (
                "Send a live HTTP request against the running local application base URL. "
                "Use this to test happy baselines, missing auth headers, frontend/backend key drift, "
                "invalid types, empty payloads, and missing DB record IDs."
            ),
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "method": {
                            "type": "string",
                            "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                            "description": "HTTP method.",
                        },
                        "path": {
                            "type": "string",
                            "description": "Endpoint path starting with '/' (e.g. '/api/users/99999').",
                        },
                        "headers": {
                            "type": "object",
                            "description": "Optional request headers (e.g. {'Authorization': 'Bearer ...'}).",
                        },
                        "query": {
                            "type": "object",
                            "description": "Optional URL query parameters.",
                        },
                        "json_body": {
                            "description": "Optional JSON request payload (object, array, or primitive).",
                        },
                        "raw_body": {
                            "type": "string",
                            "description": "Optional raw string payload (for malformed JSON or empty body tests).",
                        },
                        "note": {
                            "type": "string",
                            "description": "Short 5-10 word reason for this probe (shown in live CLI output).",
                        },
                    },
                    "required": ["method", "path"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "record_finding",
            "description": (
                "Record a confirmed APPLICATION BUG (never log wrong URLs you guessed or normal 400/401/404 validation responses). "
                "The harness automatically replays your repro request once to verify reproducibility."
            ),
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "severity": {
                            "type": "string",
                            "enum": ["CRITICAL", "HIGH", "MEDIUM", "LOW"],
                        },
                        "category": {
                            "type": "string",
                            "enum": [
                                "UNHANDLED_500",
                                "AUTH_BYPASS",
                                "CONTRACT_DRIFT",
                                "VALIDATION_GAP",
                                "LOGIC_BUG",
                            ],
                        },
                        "title": {
                            "type": "string",
                            "description": "Concise bug title.",
                        },
                        "endpoint": {
                            "type": "string",
                            "description": "Method + route, e.g. 'POST /api/checkout'.",
                        },
                        "root_cause_file": {
                            "type": "string",
                            "description": "Repo file path (and approximate line) responsible for the bug.",
                        },
                        "expected": {
                            "type": "string",
                            "description": "What a resilient application should have returned or done.",
                        },
                        "actual": {
                            "type": "string",
                            "description": "What actually happened (status code, error message, leaked data, mismatch).",
                        },
                        "repro_method": {
                            "type": "string",
                            "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                        },
                        "repro_path": {
                            "type": "string",
                            "description": "Exact path starting with '/' that reproduces the bug.",
                        },
                        "repro_headers": {
                            "type": "object",
                            "description": "Optional headers used to reproduce.",
                        },
                        "repro_json_body": {
                            "description": "Optional JSON body used to reproduce.",
                        },
                        "repro_raw_body": {
                            "type": "string",
                            "description": "Optional raw string body used to reproduce.",
                        },
                    },
                    "required": [
                        "severity",
                        "category",
                        "title",
                        "endpoint",
                        "root_cause_file",
                        "expected",
                        "actual",
                        "repro_method",
                        "repro_path",
                    ],
                }
            },
        }
    },
]


@dataclass
class ProbeRecord:
    method: str
    path: str
    status_code: int
    elapsed_ms: float
    note: str = ""
    response_preview: str = ""


@dataclass
class Finding:
    severity: str
    category: str
    title: str
    endpoint: str
    root_cause_file: str
    expected: str
    actual: str
    curl_repro: str
    verified: bool
    replay_status: int | None = None
    replay_preview: str = ""


def _build_curl(
    full_url: str,
    method: str,
    headers: dict[str, Any] | None,
    json_body: Any,
    raw_body: str | None,
) -> str:
    parts = ["curl", "-i", "-X", method.upper(), shlex.quote(full_url)]
    merged_headers = dict(headers or {})
    if json_body is not None and not any(k.lower() == "content-type" for k in merged_headers):
        merged_headers["Content-Type"] = "application/json"
    for k, v in merged_headers.items():
        parts.extend(["-H", shlex.quote(f"{k}: {v}")])
    if json_body is not None:
        parts.extend(["-d", shlex.quote(json.dumps(json_body))])
    elif raw_body is not None:
        parts.extend(["-d", shlex.quote(raw_body)])
    return " ".join(parts)


@dataclass
class QAWorkspace:
    repo_root: Path
    base_url: str
    http_timeout_s: float = 10.0
    on_probe: Callable[[ProbeRecord], None] | None = None
    on_finding: Callable[[Finding], None] | None = None
    probes: list[ProbeRecord] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.repo_root = self.repo_root.resolve()
        self.base_url = self.base_url.rstrip("/")
        parsed = urlparse(self.base_url)
        self._allowed_netloc = parsed.netloc
        self._client = httpx.Client(follow_redirects=False, timeout=self.http_timeout_s)

    def close(self) -> None:
        self._client.close()

    def execute(self, name: str, tool_input: dict[str, Any]) -> tuple[dict[str, Any], str]:
        try:
            if name == "read_file":
                return self._read_file(tool_input), "success"
            if name == "search_repo":
                return self._search_repo(tool_input), "success"
            if name == "http_probe":
                return self._http_probe(tool_input), "success"
            if name == "record_finding":
                return self._record_finding(tool_input), "success"
            return {"error": f"Unknown tool: {name}"}, "error"
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"}, "error"

    def _read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        rel = str(args.get("path", "")).lstrip("/")
        if is_secret_file(rel):
            return {"error": f"Refusing to read secret file '{rel}'."}
        target = (self.repo_root / rel).resolve()
        if not str(target).startswith(str(self.repo_root)):
            return {"error": "Path escapes repository root."}
        if not target.is_file():
            return {"error": f"File not found: {rel}"}

        lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = min(len(lines), int(args.get("end_line", start + 249)))
        numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))
        if len(numbered) > 20_000:
            numbered = numbered[:20_000] + "\n... [truncated]"
        return {
            "path": rel,
            "total_lines": len(lines),
            "shown_range": f"{start}-{end}",
            "content": numbered,
        }

    def _search_repo(self, args: dict[str, Any]) -> dict[str, Any]:
        pattern = str(args.get("pattern", ""))
        regex = re.compile(pattern, re.I)
        matches: list[dict[str, Any]] = []

        for path in self.repo_root.rglob("*"):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(self.repo_root).parts
            if any(part in IGNORED_DIRS for part in rel_parts):
                continue
            if path.name in IGNORED_FILENAMES or path.suffix.lower() in BINARY_OR_NOISE_EXTS:
                continue
            rel = path.relative_to(self.repo_root).as_posix()
            if is_secret_file(rel):
                continue
            try:
                if path.stat().st_size > 150_000:
                    continue
                for line_no, line in enumerate(
                    path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1
                ):
                    if regex.search(line):
                        matches.append(
                            {"file": rel, "line": line_no, "text": line.strip()[:220]}
                        )
                        if len(matches) >= 60:
                            return {"matches": matches, "truncated": True}
            except OSError:
                continue

        return {"matches": matches, "truncated": False}

    def _send_request(
        self,
        method: str,
        path: str,
        headers: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        json_body: Any = None,
        raw_body: str | None = None,
    ) -> tuple[str, int, float, dict[str, str], str]:
        clean_path = path if path.startswith("/") else f"/{path}"
        full_url = urljoin(f"{self.base_url}/", clean_path.lstrip("/"))
        if query:
            sep = "&" if "?" in full_url else "?"
            full_url = f"{full_url}{sep}{urlencode(query, doseq=True)}"

        parsed = urlparse(full_url)
        if parsed.netloc != self._allowed_netloc:
            raise ValueError(
                f"Blocked request to '{parsed.netloc}'; only '{self._allowed_netloc}' is permitted."
            )

        req_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        kwargs: dict[str, Any] = {"headers": req_headers}
        if json_body is not None:
            kwargs["json"] = json_body
        elif raw_body is not None:
            kwargs["content"] = raw_body.encode("utf-8")

        t0 = time.perf_counter()
        resp = self._client.request(method.upper(), full_url, **kwargs)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        interesting_headers = {
            k: v
            for k, v in resp.headers.items()
            if k.lower() in {"content-type", "location", "set-cookie", "www-authenticate"}
        }
        body_preview = resp.text[:2500]
        if len(resp.text) > 2500:
            body_preview += f"\n... [truncated {len(resp.text) - 2500} chars]"

        return full_url, resp.status_code, elapsed_ms, interesting_headers, body_preview

    def _http_probe(self, args: dict[str, Any]) -> dict[str, Any]:
        method = str(args.get("method", "GET")).upper()
        path = str(args.get("path", "/"))
        note = str(args.get("note", ""))
        full_url, status, elapsed_ms, resp_headers, preview = self._send_request(
            method=method,
            path=path,
            headers=args.get("headers"),
            query=args.get("query"),
            json_body=args.get("json_body"),
            raw_body=args.get("raw_body"),
        )
        rec = ProbeRecord(
            method=method,
            path=path if path.startswith("/") else f"/{path}",
            status_code=status,
            elapsed_ms=round(elapsed_ms, 1),
            note=note,
            response_preview=preview[:500],
        )
        self.probes.append(rec)
        if self.on_probe:
            self.on_probe(rec)

        return {
            "url": full_url,
            "status_code": status,
            "elapsed_ms": round(elapsed_ms, 1),
            "headers": resp_headers,
            "body": preview,
        }

    def _record_finding(self, args: dict[str, Any]) -> dict[str, Any]:
        endpoint = str(args["endpoint"]).strip()
        category = str(args["category"]).strip()
        title = str(args["title"]).strip()

        for existing in self.findings:
            if existing.endpoint == endpoint and existing.category == category and existing.title == title:
                return {"status": "duplicate_ignored", "title": title}

        repro_method = str(args["repro_method"]).upper()
        repro_path = str(args["repro_path"])
        repro_headers = args.get("repro_headers")
        repro_json = args.get("repro_json_body")
        repro_raw = args.get("repro_raw_body")

        clean_path = repro_path if repro_path.startswith("/") else f"/{repro_path}"
        full_url = urljoin(f"{self.base_url}/", clean_path.lstrip("/"))
        curl_cmd = _build_curl(full_url, repro_method, repro_headers, repro_json, repro_raw)

        replay_status: int | None = None
        replay_preview = ""
        verified = False
        try:
            _, replay_status, _, _, replay_preview = self._send_request(
                method=repro_method,
                path=clean_path,
                headers=repro_headers,
                json_body=repro_json,
                raw_body=repro_raw,
            )
            if category == "UNHANDLED_500":
                verified = replay_status >= 500
            elif category == "AUTH_BYPASS":
                verified = 200 <= replay_status < 300
            else:
                verified = replay_status is not None
        except Exception as exc:  # noqa: BLE001
            replay_preview = f"Replay error: {exc}"

        finding = Finding(
            severity=str(args["severity"]).upper(),
            category=category,
            title=title,
            endpoint=endpoint,
            root_cause_file=str(args["root_cause_file"]),
            expected=str(args["expected"]),
            actual=str(args["actual"]),
            curl_repro=curl_cmd,
            verified=verified,
            replay_status=replay_status,
            replay_preview=replay_preview[:400],
        )
        self.findings.append(finding)
        if self.on_finding:
            self.on_finding(finding)

        return {
            "recorded": True,
            "verified_by_replay": verified,
            "replay_status": replay_status,
            "curl_repro": curl_cmd,
        }
