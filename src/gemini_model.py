"""Gemini adapter: the real model (milestone 1, optional; default is the mock).

- Context: build_context(..., "notes") through NotesContext, the same context
  the comparison chose. The system part goes to systemInstruction, the rest
  (tree, notes of earlier emails, the new email as data, tool results of this
  run) is one user message. Every call is built fresh from RunState, so the
  model sees the tool results of the earlier steps.
- Function calling: the 3 tool contracts + 2 helper functions
  (final_answer, ask_clarification), mode ANY -> every reply is one call.
- The reply is turned into a plain decision dict; agent.py still validates it.
  Text instead of a function call is returned as-is and is rejected there.
- temperature = 0. Key from env GEMINI_API_KEY (Colab: Secrets). The key is
  sent in a header, never in the URL, never written to the trace.
- Standard library only (urllib): no new dependency.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.model import ContextSource, NotesContext
from src.state import RUNTIME_DIR, RunState
from src.tools import TOOL_CONTRACTS

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"   # override with env GEMINI_MODEL
# Tried in Colab (free tier, 30.11.2026): gemini-3.5-flash-lite answered;
# gemini-3.8-flash returned HTTP 503 / read timeouts at that time.
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

Transport = Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]]

HELPER_FUNCTIONS = [
    {"name": "final_answer",
     "description": "Stop: the message is handled. Give a one-line summary of what was done.",
     "parameters": {"type": "object", "properties": {"answer": {"type": "string"}},
                    "required": ["answer"]}},
    {"name": "ask_clarification",
     "description": "Stop and ask the user one question (e.g. two main categories fit equally). No write.",
     "parameters": {"type": "object", "properties": {"question": {"type": "string"}},
                    "required": ["question"]}},
]

_KEEP = {"type", "description", "enum", "items", "properties", "required",
         "nullable", "minItems", "maxItems"}


def to_gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema of a contract -> the OpenAPI subset Gemini accepts.
    ["string", "null"] becomes type string + nullable; unsupported keys are dropped."""
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key not in _KEEP:
            continue
        if key == "type" and isinstance(value, list):
            types = [t for t in value if t != "null"]
            out["type"] = types[0] if types else "string"
            if "null" in value:
                out["nullable"] = True
        elif key == "properties":
            out[key] = {k: to_gemini_schema(v) for k, v in value.items()}
        elif key == "items":
            out[key] = to_gemini_schema(value)
        elif key == "required" and not value:
            continue
        else:
            out[key] = value
    return out


def function_declarations() -> list[dict[str, Any]]:
    tools = [{"name": c["name"], "description": c["description"],
              "parameters": to_gemini_schema(c["input_schema"])}
             for c in TOOL_CONTRACTS.values()]
    return tools + HELPER_FUNCTIONS


def _http_post(url: str, body: dict[str, Any], headers: dict[str, str],
               timeout: float = 30) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:   # errors -> model_error
        return json.loads(resp.read().decode("utf-8"))


def _key_from_environment() -> str | None:
    key = os.environ.get("GEMINI_API_KEY")
    if key:
        return key
    try:   # Colab Secrets (only inside Colab, only if notebook access is on)
        from google.colab import userdata  # type: ignore[import-not-found]
        return userdata.get("GEMINI_API_KEY")
    except Exception:
        return None


def parse_reply(reply: dict[str, Any]) -> Any:
    """Gemini reply -> raw decision (still untrusted; agent.py validates it)."""
    candidates = reply.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"no candidates in Gemini reply: {reply.get('promptFeedback')}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    for part in parts:
        call = part.get("functionCall")
        if call:
            name, args = call.get("name"), call.get("args") or {}
            if name == "final_answer":
                return {"kind": "final", "answer": args.get("answer", "")}
            if name == "ask_clarification":
                return {"kind": "clarify", "question": args.get("question", "")}
            return {"kind": "tool", "name": name, "args": args}
    return " ".join(p.get("text", "") for p in parts).strip()   # not a decision -> rejected


class GeminiModel:
    def __init__(self, api_key: str | None = None, model: str | None = None, *,
                 context_source: ContextSource | None = None,
                 base_dir: Path | str = RUNTIME_DIR,
                 transport: Transport | None = None):
        key = api_key or _key_from_environment()
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set (Colab: Secrets). "
                               "Use the mock model instead: get_model('mock').")
        self._key = key
        self.model = model or os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        self.context_source = context_source or NotesContext(base_dir=base_dir)
        self.transport = transport or _http_post
        self.declarations = function_declarations()

    def request_body(self, state: RunState, email: dict[str, Any]) -> dict[str, Any]:
        ctx = self.context_source(state, email)
        system = "\n\n".join(p.text for p in ctx.parts if p.kind == "system")
        rest = "\n\n".join(p.text for p in ctx.parts if p.kind != "system")
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": rest}]}],
            "tools": [{"functionDeclarations": self.declarations}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
            "generationConfig": {"temperature": 0},
        }

    def decide(self, state: RunState, email: dict[str, Any]) -> Any:
        body = self.request_body(state, email)
        headers = {"Content-Type": "application/json", "x-goog-api-key": self._key}
        reply = self.transport(API_URL.format(model=self.model), body, headers)
        return parse_reply(reply)
