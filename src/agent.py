"""The agent loop: decision -> validation -> tool -> observation -> next decision.

Lesson 1/2 rules applied here:
- The model proposes; this code validates and executes. A request is not permission.
- Only tools in TOOL_CONTRACTS can run (allowlist). Anything else is rejected,
  never executed, and the structured error goes back to the model.
- Every decision is written to the trace (executed / rejected and why).
- Stop conditions: final, clarify, step budget per message (10, enforced by
  apply_event), step budget per run (150), model failure.
- user_id comes from the session (CLI / test), never from the model.

Retries after a transient tool failure are done inside run_tool (tools.py,
Hadeel), so the agent does not retry a second time.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from src.model import Clarify, Final, Model, ToolCall, parse_decision
from src.state import MAX_STEPS_PER_RUN, RunState, apply_event
from src.tools import TOOL_CONTRACTS, err, run_tool

EMAILS_PATH = Path(__file__).resolve().parent.parent / "data" / "emails.json"

ToolRunner = Callable[[str, Any, RunState], dict[str, Any]]

# Outcomes of one message
FINAL = "final"
CLARIFY = "clarify"
STOPPED = "stopped"  # state.error says why (budget_exhausted, model_error, ...)


class MessageResult(BaseModel):
    """What happened to one message: final state, outcome and the trace."""

    state: RunState
    outcome: str                      # final / clarify / stopped
    text: str = ""                    # answer, question or stop reason
    trace: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Emails
# ---------------------------------------------------------------------------
def load_emails(user_id: str, path: Path | str = EMAILS_PATH) -> list[dict[str, Any]]:
    """Emails of ONE mailbox, in file order. Other mailboxes are never returned."""
    emails = json.loads(Path(path).read_text(encoding="utf-8"))
    return [e for e in emails if e.get("mailbox") == user_id]


# ---------------------------------------------------------------------------
# One message
# ---------------------------------------------------------------------------
def run_message(
    email: dict[str, Any],
    user_id: str,
    model: Model,
    *,
    tool_runner: ToolRunner = run_tool,
    run_steps_left: int = MAX_STEPS_PER_RUN,
) -> MessageResult:
    """Run the loop for one new message until a stop condition."""
    if email.get("mailbox") != user_id:
        # Session error, not a model error: never process another user's mail.
        raise ValueError(f"email {email.get('id')} is not in mailbox {user_id}")

    state = RunState(thread_id=f"{user_id}:{email['id']}", user_id=user_id,
                     message_id=email["id"])
    trace: list[dict[str, Any]] = []

    while True:
        if state.step >= run_steps_left:
            state = apply_event(state, "error", {
                "type": "run_budget_exhausted",
                "message": f"reached {MAX_STEPS_PER_RUN} decisions in this run"})
            return _stopped(state, trace)

        state = apply_event(state, "decision")  # step += 1, or budget_exhausted
        if state.error is not None:
            return _stopped(state, trace)

        # 1. the model proposes
        try:
            raw = model.decide(state, email)
        except Exception as exc:  # the model adapter failed (network, bad reply...)
            state = apply_event(state, "error", {
                "type": "model_error", "message": f"{type(exc).__name__}: {exc}"})
            return _stopped(state, trace)

        # 2. the application validates the decision itself
        try:
            decision = parse_decision(raw)
        except ValidationError as exc:
            result = err("invalid_decision", _short(exc))
            state = apply_event(state, "tool_result",
                                {"tool": None, "args": None, "result": result})
            trace.append(_record(state, "rejected", raw=raw, result=result))
            continue

        if isinstance(decision, Final):
            trace.append(_record(state, "final", text=decision.answer))
            return MessageResult(state=state, outcome=FINAL, text=decision.answer, trace=trace)

        if isinstance(decision, Clarify):
            trace.append(_record(state, "clarify", text=decision.question))
            return MessageResult(state=state, outcome=CLARIFY, text=decision.question, trace=trace)

        # 3. tool call: allowlist first, then execute through run_tool
        assert isinstance(decision, ToolCall)
        if decision.name not in TOOL_CONTRACTS:
            result = err("unknown_tool", f"tool {decision.name!r} is not allowed")
            status, latency_ms = "rejected", 0
        else:
            started = time.perf_counter()
            result = tool_runner(decision.name, decision.args, state)
            latency_ms = round((time.perf_counter() - started) * 1000)
            status = "executed"

        state = apply_event(state, "tool_result",
                            {"tool": decision.name, "args": decision.args, "result": result})
        trace.append(_record(state, status, tool=decision.name, args=decision.args,
                             result=result, latency_ms=latency_ms))


def _stopped(state: RunState, trace: list[dict[str, Any]]) -> MessageResult:
    error = state.error or {}
    trace.append({"step": state.step, "decision": "stopped",
                  "reason": error.get("type"), "message": error.get("message")})
    return MessageResult(state=state, outcome=STOPPED,
                         text=str(error.get("type")), trace=trace)


def _record(state: RunState, decision: str, **fields: Any) -> dict[str, Any]:
    """One trace line, like the lesson 2 execution log."""
    record: dict[str, Any] = {"step": state.step, "decision": decision}
    result = fields.pop("result", None)
    record.update({k: v for k, v in fields.items() if v is not None})
    if result is not None:
        record["status"] = result["status"]
        if result["status"] == "error":
            record["error_type"] = result["error"]["type"]
    return record


def _short(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"]) or "decision"
    return f"invalid decision at {where}: {first['msg']}"


# ---------------------------------------------------------------------------
# A whole run (many messages, one user)
# ---------------------------------------------------------------------------
def run_mailbox(
    emails: list[dict[str, Any]],
    user_id: str,
    model: Model,
    *,
    tool_runner: ToolRunner = run_tool,
) -> list[MessageResult]:
    """Process new messages one by one; stop when the run budget (150) is used."""
    results: list[MessageResult] = []
    used = 0
    for email in emails:
        if used >= MAX_STEPS_PER_RUN:
            break
        res = run_message(email, user_id, model, tool_runner=tool_runner,
                          run_steps_left=MAX_STEPS_PER_RUN - used)
        used += res.state.step
        results.append(res)
        if res.state.error and res.state.error.get("type") == "run_budget_exhausted":
            break
    return results


def save_trace(results: list[MessageResult], path: Path | str) -> Path:
    """Write the traces as JSON Lines (one line per step) for docs/traces/."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for res in results:
            for rec in res.trace:
                line = {"message_id": res.state.message_id, **rec}
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return path
