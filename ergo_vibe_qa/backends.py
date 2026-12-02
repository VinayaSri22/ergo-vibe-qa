"""Model backends.

Both backends expose the same `converse()` interface and return responses in
the Bedrock Converse shape, so the agent loop never needs to know which
provider it is talking to.

- `BedrockBackend`: Amazon Ergo-1.0 (or any Bedrock Converse model) via boto3.
- `LocalOpenAIBackend`: any OpenAI-compatible server (Ollama, LM Studio, vLLM)
  via `/v1/chat/completions` with native tool calling.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Protocol

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import ClientError

PROVIDER_BEDROCK = "bedrock"
PROVIDER_LOCAL = "local"
DEFAULT_BEDROCK_MODEL = "global.amazon.ergo-1.0"
DEFAULT_LOCAL_BASE_URL = "http://localhost:11434/v1"


class ModelBackend(Protocol):
    provider: str
    model_id: str
    region: str

    def converse(
        self,
        system: list[str],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Bedrock (Amazon Ergo-1.0)
# ---------------------------------------------------------------------------


class BedrockBackend:
    provider = PROVIDER_BEDROCK

    def __init__(self, model_id: str = DEFAULT_BEDROCK_MODEL, region: str = "us-west-2") -> None:
        self.model_id = model_id
        self.region = region
        self._use_cache_point = True
        self._client = boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(read_timeout=180, retries={"max_attempts": 3, "mode": "standard"}),
        )

    def converse(
        self,
        system: list[str],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> dict[str, Any]:
        system_blocks: list[dict[str, Any]] = [{"text": s} for s in system]
        if self._use_cache_point and system_blocks:
            system_blocks.append({"cachePoint": {"type": "default"}})

        kwargs: dict[str, Any] = {
            "modelId": self.model_id,
            "messages": messages,
            "inferenceConfig": {"maxTokens": max_tokens},
        }
        if system_blocks:
            kwargs["system"] = system_blocks
        if tools:
            kwargs["toolConfig"] = {"tools": tools}

        try:
            return self._client.converse(**kwargs)
        except ClientError as err:
            msg = str(err)
            if self._use_cache_point and "ValidationException" in msg and "cache" in msg.lower():
                # Some regions/profiles reject cachePoint: retry once without it.
                self._use_cache_point = False
                kwargs["system"] = [{"text": s} for s in system]
                return self._client.converse(**kwargs)
            raise


# ---------------------------------------------------------------------------
# Local / OpenAI-compatible (Ollama, LM Studio, vLLM, ...)
# ---------------------------------------------------------------------------


def _tools_to_openai(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in tools:
        ts = spec["toolSpec"]
        out.append(
            {
                "type": "function",
                "function": {
                    "name": ts["name"],
                    "description": ts["description"],
                    "parameters": ts["inputSchema"]["json"],
                },
            }
        )
    return out


def _converse_msg_to_openai(msg: dict[str, Any]) -> list[dict[str, Any]]:
    blocks = msg.get("content", [])

    if msg["role"] == "assistant":
        text = "\n".join(b["text"] for b in blocks if "text" in b and b["text"].strip())
        tool_calls = [
            {
                "id": b["toolUse"]["toolUseId"],
                "type": "function",
                "function": {
                    "name": b["toolUse"]["name"],
                    "arguments": json.dumps(b["toolUse"].get("input") or {}),
                },
            }
            for b in blocks
            if "toolUse" in b
        ]
        out: dict[str, Any] = {"role": "assistant", "content": text or None}
        if tool_calls:
            out["tool_calls"] = tool_calls
        return [out]

    # user role: tool results must come back as role="tool" messages
    out_msgs: list[dict[str, Any]] = []
    texts: list[str] = []
    for b in blocks:
        if "toolResult" in b:
            tr = b["toolResult"]
            parts: list[str] = []
            for c in tr.get("content", []):
                if "json" in c:
                    parts.append(json.dumps(c["json"], default=str))
                elif "text" in c:
                    parts.append(c["text"])
            out_msgs.append({"role": "tool", "tool_call_id": tr["toolUseId"], "content": "\n".join(parts)})
        elif "text" in b:
            texts.append(b["text"])
    if texts:
        out_msgs.append({"role": "user", "content": "\n".join(texts)})
    return out_msgs


class LocalOpenAIBackend:
    provider = PROVIDER_LOCAL

    def __init__(
        self,
        model: str,
        base_url: str = DEFAULT_LOCAL_BASE_URL,
        api_key: str | None = None,
        timeout_s: float = 900.0,
    ) -> None:
        self.model_id = model
        self.region = "local"
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key or os.environ.get("ERGO_VIBE_QA_LOCAL_API_KEY", "not-needed")
        self._http = httpx.Client(timeout=timeout_s)

    def converse(
        self,
        system: list[str],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> dict[str, Any]:
        oai_messages: list[dict[str, Any]] = []
        system_text = "\n\n".join(s for s in system if s)
        if system_text:
            oai_messages.append({"role": "system", "content": system_text})
        for msg in messages:
            oai_messages.extend(_converse_msg_to_openai(msg))

        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": oai_messages,
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
        if tools:
            payload["tools"] = _tools_to_openai(tools)

        t0 = time.perf_counter()
        try:
            resp = self._http.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=payload,
            )
        except httpx.ConnectError as exc:
            raise RuntimeError(
                f"Cannot reach local model server at {self.base_url}. "
                "Is Ollama / LM Studio running and serving this URL?"
            ) from exc
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if resp.status_code >= 400:
            raise RuntimeError(f"Local model server returned {resp.status_code}: {resp.text[:500]}")

        data = resp.json()
        choice = data["choices"][0]
        msg = choice.get("message") or {}

        content: list[dict[str, Any]] = []
        text = (msg.get("content") or "").strip()
        if text:
            content.append({"text": text})

        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                parsed = {"_unparsed_arguments": raw_args}
            if not isinstance(parsed, dict):
                parsed = {"value": parsed}
            content.append(
                {
                    "toolUse": {
                        "toolUseId": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                        "name": fn.get("name", ""),
                        "input": parsed,
                    }
                }
            )

        finish = choice.get("finish_reason") or "stop"
        stop_reason = {"tool_calls": "tool_use", "function_call": "tool_use", "length": "max_tokens"}.get(
            finish, "end_turn"
        )
        if any("toolUse" in b for b in content):
            stop_reason = "tool_use"

        usage = data.get("usage") or {}
        return {
            "output": {"message": {"role": "assistant", "content": content}},
            "stopReason": stop_reason,
            "usage": {
                "inputTokens": int(usage.get("prompt_tokens", 0)),
                "outputTokens": int(usage.get("completion_tokens", 0)),
                "cacheReadInputTokens": 0,
                "cacheWriteInputTokens": 0,
            },
            "metrics": {"latencyMs": elapsed_ms},
        }
