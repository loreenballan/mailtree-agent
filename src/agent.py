"""The agent loop: decision -> validation -> tool -> observation -> next decision.

Lesson 1/2 rules applied here:
- The model proposes; this code validates and executes. A request is not permission.
- Only tools in TOOL_CONTRACTS can run (allowlist). Anything else is rejected,
  never executed, and the structured error goes back to the model.
- Every decision is written to the trace (executed / rejected and why).
- Stop conditions: final, clarify, step budget per message (10, enforced by
  apply_event), step budget per run (5 x number of messages + 10, shared by
  all messages of the run), model failure.
- user_id comes from the session (CLI / test), never from the model.

Approvals: when a write tool (update_categories or update_timeline) returns
ok + "pending" + proposal_id, the write was NOT done. The agent records the
proposal in RunState (pending_proposals) and the trace, and the model goes
on (usually to final). Only the user approves (CLI); there is no tool for
the model to approve.

Retries after a transient tool failure are done inside run_tool (tools.py),
so the agent does not retry a second time:
- run_tool returns an "attempts" list with every result; the agent copies it
  to the trace step as is. Attempts are not model decisions, so they do not
  count in the step budget.
- "tool_failed" (the retry failed too) stops the message: outcome "stopped",
  with the tool and the reason ("... no change made") in the trace.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from src.model import Clarify, Final, Model, ToolCall, parse_decision
from src.state import RunState, apply_event, run_budget
from src.tools import TOOL_CONTRACTS, err, run_tool

EMAILS_PATH = Path(__file__).resolve().parent.parent / "data" / "emails.json"

ToolRunner = Callable[[str, Any, RunState], dict[str, Any]]

# Outcomes of one message
FINAL = "final"
CLARIFY = "clarify"
STOPPED = "stopped"  # state.error says why (budget_exhausted, model_error, ...)

TOOL_FAILED = "tool_failed"  # run_tool error after the retry


class MessageResult(BaseModel):
    """What happened to one message: final state, outcome and the trace."""

    state: RunState
    outcome: str                      # final / clarify / stopped
    text: str = ""                    # answer, question or stop reason
    trace: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def pending(self) -> list[str]:
        """Proposal ids that wait for the user after this message."""
        return [p.id for p in self.state.pending_proposals]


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
    run_steps_left: int | None = None,
) -> MessageResult:
    """Run the loop for one new message until a stop condition.

    run_steps_left: decisions still left in the run budget (run_mailbox passes
    it). None = a single message outside a run: only its own limit (10) holds.
    """
    if email.get("mailbox") != user_id:
        # Session error, not a model error: never process another user's mail.
        raise ValueError(f"email {email.get('id')} is not in mailbox {user_id}")

    state = RunState(thread_id=f"{user_id}:{email['id']}", user_id=user_id,
                     message_id=email["id"])
    trace: list[dict[str, Any]] = []

    while True:
        if run_steps_left is not None and state.step >= run_steps_left:
            state = apply_event(state, "error", {
                "type": "run_budget_exhausted",
                "message": f"run budget used up after {state.step} decisions "
                           f"of message {state.message_id}"})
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

        if decision.name in WRITE_TOOLS and status == "executed":
            result = _check_write_result(decision.name, result, decision.args)

        state = apply_event(state, "tool_result",
                            {"tool": decision.name, "args": decision.args, "result": result})
        proposal_id = _pending_id(decision.name, result)
        if proposal_id is not None:
            # Approvals flow: the write was NOT done; it waits for the user.
            # The id comes from the tool (code), never from the model.
            state = apply_event(state, "proposal",
                                _proposal(decision.name, proposal_id, decision.args))
        trace.append(_record(state, status, tool=decision.name, args=decision.args,
                             result=result, latency_ms=latency_ms))

        if _error_type(result) == TOOL_FAILED:
            # the retry inside run_tool failed too -> stop this message.
            state = apply_event(state, "error", {
                "type": TOOL_FAILED,
                "message": f"{decision.name}: {result['error']['message']}"})
            return _stopped(state, trace)


# ---------------------------------------------------------------------------
# Approvals flow (write tool -> pending + proposal_id)
# ---------------------------------------------------------------------------
WRITE_TOOLS = ("update_categories", "update_timeline")
_PROPOSAL_ACTION = {"propose_sub": "propose_sub", "assign": "change_manual"}


def _can_wait(tool: str, args: dict[str, Any]) -> bool:
    """Which write requests may wait for the user.

    Categories: a new sub-category, or moving a manually placed message.
    Timeline: only a date change of an existing event (the policy asks the
    user when that event was edited by hand); a new event is never pending.
    """
    if tool == "update_timeline":
        return args.get("action") == "update" and bool(args.get("event_id"))
    return args.get("action") in _PROPOSAL_ACTION


def _check_write_result(tool: str, result: dict[str, Any],
                        args: dict[str, Any]) -> dict[str, Any]:
    """A "pending" write must carry a proposal_id from the tool and be a request
    that can wait for approval. Anything else is not trusted."""
    if result.get("status") != "ok":
        return result
    data = result.get("data") or {}
    if data.get("result") != "pending":
        return result
    pid = data.get("proposal_id")
    if not isinstance(pid, str) or not pid:
        return _keep_attempts(
            err("invalid_tool_result", "pending result without a proposal_id"), result)
    if not _can_wait(tool, args):
        return _keep_attempts(
            err("invalid_tool_result", f"action {args.get('action')!r} cannot be pending"),
            result)
    return result


def _keep_attempts(new: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    """A replaced result keeps the attempts of the real tool call."""
    return {**new, "attempts": old["attempts"]} if "attempts" in old else new


def _error_type(result: dict[str, Any]) -> str | None:
    if result.get("status") != "error":
        return None
    return (result.get("error") or {}).get("type")


def _pending_id(tool: str, result: dict[str, Any]) -> str | None:
    if tool not in WRITE_TOOLS or result.get("status") != "ok":
        return None
    data = result.get("data") or {}
    return data.get("proposal_id") if data.get("result") == "pending" else None


def _proposal(tool: str, proposal_id: str, args: dict[str, Any]) -> dict[str, Any]:
    if tool == "update_timeline":
        # Stored like a category proposal so one approval flow handles both:
        # target = the event, messages = the new sources, the change itself
        # (new date, sources) in `timeline`.
        change = {k: args.get(k) for k in
                  ("action", "event_id", "course", "type", "title", "date", "sources")}
        return {"id": proposal_id, "action": "change_manual",
                "message_ids": list(args["sources"]), "target_id": args["event_id"],
                "status": "pending", "tool": "update_timeline", "timeline": change}
    return {"id": proposal_id, "action": _PROPOSAL_ACTION[args["action"]],
            "message_ids": list(args["message_ids"]), "target_id": args["target_id"],
            "name": args.get("name") if args["action"] == "propose_sub" else None,
            "status": "pending"}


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
        if "attempts" in result:
            # copied as is from run_tool (attempt, status, code, transient,
            # state_check / applied). Not counted in the step budget.
            record["attempts"] = list(result["attempts"])
        if result["status"] == "error":
            record["error_type"] = result["error"]["type"]
            record["error_message"] = result["error"]["message"]
        elif fields.get("tool") in ("search_emails", "get_categories", "check_timeline"):
            record["observation"] = _observation(fields["tool"], result.get("data") or {})
        elif fields.get("tool") in WRITE_TOOLS:
            data = result.get("data") or {}
            record["write"] = data.get("result")          # done / pending
            if data.get("proposal_id"):
                record["proposal_id"] = data["proposal_id"]
            if data.get("reason"):
                record["reason"] = data["reason"]
    return record


def _observation(tool: str, data: dict[str, Any]) -> dict[str, Any]:
    """Short summary of what a read tool returned (the full result is in RunState)."""
    if tool == "search_emails":
        return {"found": [e.get("id") for e in data.get("emails", [])]}
    if tool == "check_timeline":
        return {"events": [e.get("event_id") for e in data.get("events", [])],
                "parsed_date": data.get("parsed_date"),
                "date_in_source": data.get("date_in_source")}
    assigned = [a for a in data.get("assignments", []) if a.get("category_id") != "unclassified"]
    return {"categories": [c.get("id") for c in data.get("categories", [])],
            "assigned_messages": len(assigned)}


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
    """Process new messages one by one; stop when the run budget is used.

    Run budget = 5 x len(emails) + 10 decisions, shared by all messages: a
    message that finishes early leaves more for the others. When the budget
    is used up, the current message stops ("run_budget_exhausted") and the
    messages after it are not touched (they are not in the results and stay
    as they were, so the next run can take them).
    """
    budget = run_budget(len(emails))
    results: list[MessageResult] = []
    used = 0
    for email in emails:
        if used >= budget:
            break
        res = run_message(email, user_id, model, tool_runner=tool_runner,
                          run_steps_left=budget - used)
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
