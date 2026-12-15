"""MailTree agent as a LangGraph StateGraph (milestone 2).

Same logic as the M1 agent loop (src/agent.py), split into nodes with one
role each and connected by conditional edges (lesson 5):

    next_email  -> takes the next email of the inbox, or ends the run
    decide      -> the model node: budget first, then one model decision
    run_tool    -> runs the chosen tool through run_tool + the permission gate
    ask_user    -> pauses the run with interrupt() until the user answers
    finish_email / email_stopped -> record the outcome of the email
    finish_run / stopped_run_budget -> terminal nodes

Every node writes one event into state["event"]; route_by_event() reads it
and the path maps (AFTER_NEXT, AFTER_DECIDE, AFTER_TOOL) say where to go.
decide -> run_tool -> decide is the model-tools loop.

Budgets (policy, clean stop with a reason):
- 10 decisions per email      -> BUDGET_EXHAUSTED -> email_stopped
- 5 x N + 10 decisions per run -> RUN_BUDGET_EXHAUSTED -> stopped_run_budget
recursion_limit (run_config) is only the framework's safety net.

Kept from M1 unchanged: the 5 tools, run_tool (validation, timeout, one
retry, write state check), authorize(), MailboxMemory, the model adapters
and parse_decision. Retries stay inside run_tool; every attempt is copied to
the tool result and shown in the trace (RUN_TOOL:RETRY / RUN_TOOL:STATE_CHECK).

user_id comes from the session (new_run), never from the model.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from src.agent import (
    WRITE_TOOLS,
    ToolRunner,
    _check_write_result,
    _error_type,
    _pending_id,
    _proposal,
    _short,
)
from src.graph_state import (
    BUDGET_EXHAUSTED,
    CLARIFY,
    DONE,
    EMAIL_DONE,
    EMAIL_READY,
    FINAL,
    INVALID_DECISION,
    MODEL_ERROR,
    OUTCOME_CLARIFIED,
    OUTCOME_DONE,
    OUTCOME_STOPPED,
    RUN_BUDGET_EXHAUSTED,
    RUN_DONE,
    STATUS_DONE,
    STATUS_STOPPED_RUN_BUDGET,
    STOPPED_RUN_BUDGET,
    TOOL_CALL,
    TOOL_DONE,
    TOOL_FAILED,
    USER_REPLIED,
    GraphState,
    email_budget_left,
    run_budget_left,
    thread_config,
    to_run_state,
)
from src.model import Clarify, Final, Model, ToolCall, parse_decision
from src.state import MAX_STEPS_PER_MESSAGE
from src.tools import TOOL_CONTRACTS, err, run_tool

# ---------------------------------------------------------------------------
# Path maps: event -> next node (the conditional edges)
# ---------------------------------------------------------------------------
AFTER_NEXT = {
    EMAIL_READY: "decide",
    RUN_DONE: "finish_run",
    RUN_BUDGET_EXHAUSTED: "stopped_run_budget",
}
AFTER_DECIDE = {
    TOOL_CALL: "run_tool",
    INVALID_DECISION: "decide",
    FINAL: "finish_email",
    CLARIFY: "ask_user",
    BUDGET_EXHAUSTED: "email_stopped",
    MODEL_ERROR: "email_stopped",
    RUN_BUDGET_EXHAUSTED: "stopped_run_budget",
}
AFTER_TOOL = {
    TOOL_DONE: "decide",
    TOOL_FAILED: "email_stopped",
}
# Fixed edges
EDGES = [
    (START, "next_email"),
    ("ask_user", "decide"),
    ("finish_email", "next_email"),
    ("email_stopped", "next_email"),
    ("finish_run", END),
    ("stopped_run_budget", END),
]

# Why an email stopped, by the event that sent it to email_stopped
STOP_REASONS = {
    BUDGET_EXHAUSTED: "budget_exhausted",
    MODEL_ERROR: "model_error",
    TOOL_FAILED: "tool_failed",
}


def route_by_event(state: GraphState) -> str:
    """Router for every conditional edge: the event the last node wrote."""
    return state["event"]


def traced(name: str) -> Callable:
    """Append "NAME:EVENT" to the trace after the node ran (lesson 5).

    A node may return its own trace items first (e.g. retry attempts); the
    "NAME:EVENT" line always comes last.
    """
    def wrap(fn: Callable[[GraphState], dict[str, Any]]) -> Callable:
        @functools.wraps(fn)
        def node(state: GraphState) -> dict[str, Any]:
            update = fn(state)
            update["trace"] = [*update.get("trace", []), f"{name}:{update['event']}"]
            return update
        return node
    return wrap


def attempt_trace(result: dict[str, Any]) -> list[str]:
    """Trace items for the retries inside run_tool (attempt 2+, state checks)."""
    items = []
    for a in result.get("attempts", []):
        if "state_check" in a:
            items.append(f"RUN_TOOL:STATE_CHECK({a['state_check']}, applied={a.get('applied')})")
        elif a.get("attempt", 1) > 1:
            items.append(f"RUN_TOOL:RETRY(attempt {a['attempt']}, {a['status']})")
        elif a.get("status") == "error":
            items.append(f"RUN_TOOL:ATTEMPT_FAILED({a.get('code')})")
    return items


def writes_of_email(state: GraphState) -> tuple[list[str], list[str]]:
    """Writes of the current email that succeeded: (done, pending approval)."""
    done, pending = [], []
    for r in state["tool_results"]:
        if r["tool"] not in WRITE_TOOLS or r["result"].get("status") != "ok":
            continue
        result = (r["result"].get("data") or {}).get("result")
        label = f"{r['tool']} {(r.get('args') or {}).get('action')}"
        if result == "done":
            done.append(label)
        elif result == "pending":
            pending.append(label)
    return done, pending


def stop_outcome(state: GraphState, reason: str, message: str) -> dict[str, Any]:
    """Outcome of an email that stopped. The text says what really happened:
    "no change made" only if no write of this email succeeded before the stop;
    otherwise it lists the writes that are kept (done / pending approval)."""
    done, pending = writes_of_email(state)
    message = message.rstrip(". ")
    if done or pending:
        if message.endswith("no change made"):      # the failed call itself changed nothing
            message = message[: -len("no change made")] + "this call made no change"
        kept = [f"{w} (done)" for w in done] + [f"{w} (pending approval)" for w in pending]
        text = f"{reason}: {message}; earlier in this email: {', '.join(kept)}"
    else:
        text = f"{reason}: {message}"
        if not text.endswith("no change made"):
            text += "; no change made"
    email_id = state["email_id"]
    return {"email_id": email_id, "outcome": OUTCOME_STOPPED, "text": text,
            "reason": reason, "steps": state["step"], "writes_done": done,
            "pending": [p["id"] for p in state["pending_proposals"]
                        if p.get("email_id") == email_id]}


def _email_in_progress(state: GraphState) -> bool:
    email_id = state["email_id"]
    return bool(email_id) and all(o["email_id"] != email_id for o in state["outcomes"])


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------
def build_graph(
    emails: list[dict[str, Any]],
    model: Model,
    *,
    tool_runner: ToolRunner = run_tool,
    checkpointer: Any = None,
):
    """Compile the MailTree graph.

    emails: the emails the run may process (looked up by id; the order of the
    run is the inbox order given to new_run). model: MockModel (default in
    the CLI / notebook), ScriptedModel (tests) or the Gemini adapter.
    checkpointer: InMemorySaver() if None (needed for interrupt / resume).
    """
    by_id = {e["id"]: e for e in emails}

    @traced("NEXT_EMAIL")
    def next_email(state: GraphState) -> dict[str, Any]:
        if state["cursor"] >= len(state["inbox"]):
            return {"event": RUN_DONE}
        if not run_budget_left(state):
            return {"event": RUN_BUDGET_EXHAUSTED}
        email_id = state["inbox"][state["cursor"]]
        email = by_id[email_id]
        if email.get("mailbox") != state["user_id"]:
            # session error, not a model error: never process another user's mail
            raise ValueError(f"email {email_id} is not in mailbox {state['user_id']}")
        return {"event": EMAIL_READY, "email_id": email_id, "cursor": state["cursor"] + 1,
                "step": 0, "decision": {}, "question": "",
                "tool_results": None, "replies": None}   # None = reset (append_or_reset)

    @traced("DECIDE")
    def decide(state: GraphState) -> dict[str, Any]:
        # budget first, before any model call
        if not email_budget_left(state):
            return {"event": BUDGET_EXHAUSTED, "decision": {
                "kind": "stopped", "message": f"reached {MAX_STEPS_PER_MESSAGE} decisions "
                                              f"for email {state['email_id']}"}}
        if not run_budget_left(state):
            return {"event": RUN_BUDGET_EXHAUSTED, "decision": {
                "kind": "stopped", "message": f"run budget used up after {state['run_steps']} "
                                              f"decisions"}}
        counted = {"step": state["step"] + 1, "run_steps": state["run_steps"] + 1}
        view = to_run_state({**state, **counted})
        try:
            raw = model.decide(view, by_id[state["email_id"]])
        except Exception as exc:  # the model adapter failed (network, bad reply...)
            return {**counted, "event": MODEL_ERROR, "decision": {
                "kind": "stopped", "message": f"{type(exc).__name__}: {exc}"}}
        try:
            decision = parse_decision(raw)
        except ValidationError as exc:
            # the error goes back to the model as a result; it counts as a decision
            result = err("invalid_decision", _short(exc))
            return {**counted, "event": INVALID_DECISION, "decision": {"kind": "invalid"},
                    "tool_results": [{"tool": None, "args": None, "result": result}]}
        if isinstance(decision, Final):
            return {**counted, "event": FINAL, "decision": decision.model_dump()}
        if isinstance(decision, Clarify):
            return {**counted, "event": CLARIFY, "decision": decision.model_dump(),
                    "question": decision.question}
        assert isinstance(decision, ToolCall)
        return {**counted, "event": TOOL_CALL, "decision": decision.model_dump()}

    @traced("RUN_TOOL")
    def run_tool_node(state: GraphState) -> dict[str, Any]:
        name, args = state["decision"]["name"], state["decision"]["args"]
        if name not in TOOL_CONTRACTS:   # allowlist; never executed
            result = err("unknown_tool", f"tool {name!r} is not allowed")
        else:
            result = tool_runner(name, args, to_run_state(state))
            if name in WRITE_TOOLS:
                result = _check_write_result(name, result, args)
        update: dict[str, Any] = {
            "tool_results": [{"tool": name, "args": args, "result": result}],
            "trace": attempt_trace(result),
        }
        proposal_id = _pending_id(name, result)
        if proposal_id is not None:
            # the write was NOT done; it waits for the user (CLI approval)
            update["pending_proposals"] = [
                {**_proposal(name, proposal_id, args), "email_id": state["email_id"]}]
        update["event"] = TOOL_FAILED if _error_type(result) == "tool_failed" else TOOL_DONE
        return update

    @traced("ASK_USER")
    def ask_user(state: GraphState) -> dict[str, Any]:
        # Nothing with a side effect before interrupt(): after resume the node
        # runs again from the start, and interrupt() returns the answer.
        answer = interrupt({"email_id": state["email_id"], "question": state["question"]})
        answer = str(answer)
        return {
            "event": USER_REPLIED,
            "replies": [answer],
            "question": "",
            # recorded like a tool result, so every model adapter sees the answer
            "tool_results": [{"tool": "ask_user", "args": {"question": state["question"]},
                              "result": {"status": "ok", "data": {
                                  "question": state["question"], "answer": answer}}}],
        }

    @traced("FINISH_EMAIL")
    def finish_email(state: GraphState) -> dict[str, Any]:
        email_id = state["email_id"]
        return {"event": EMAIL_DONE, "outcomes": [{
            "email_id": email_id,
            "outcome": OUTCOME_CLARIFIED if state["replies"] else OUTCOME_DONE,
            "text": state["decision"].get("answer", ""),
            "steps": state["step"],
            "pending": [p["id"] for p in state["pending_proposals"]
                        if p.get("email_id") == email_id],
        }]}

    @traced("EMAIL_STOPPED")
    def email_stopped(state: GraphState) -> dict[str, Any]:
        reason = STOP_REASONS[state["event"]]
        if state["event"] == TOOL_FAILED:
            last = state["tool_results"][-1]
            message = f"{last['tool']}: {last['result']['error']['message']}"
        else:
            message = state["decision"].get("message", "")
        return {"event": EMAIL_DONE, "outcomes": [stop_outcome(state, reason, message)]}

    @traced("FINISH_RUN")
    def finish_run(state: GraphState) -> dict[str, Any]:
        return {"event": DONE, "status": STATUS_DONE}

    @traced("STOPPED_RUN_BUDGET")
    def stopped_run_budget(state: GraphState) -> dict[str, Any]:
        update: dict[str, Any] = {"event": STOPPED_RUN_BUDGET,
                                  "status": STATUS_STOPPED_RUN_BUDGET}
        if _email_in_progress(state):   # stopped in the middle of an email
            update["outcomes"] = [stop_outcome(state, "run_budget_exhausted",
                                               state["decision"].get("message", ""))]
        return update

    g = StateGraph(GraphState)
    g.add_node("next_email", next_email)
    g.add_node("decide", decide)
    g.add_node("run_tool", run_tool_node)
    g.add_node("ask_user", ask_user)
    g.add_node("finish_email", finish_email)
    g.add_node("email_stopped", email_stopped)
    g.add_node("finish_run", finish_run)
    g.add_node("stopped_run_budget", stopped_run_budget)
    for a, b in EDGES:
        g.add_edge(a, b)
    g.add_conditional_edges("next_email", route_by_event, AFTER_NEXT)
    g.add_conditional_edges("decide", route_by_event, AFTER_DECIDE)
    g.add_conditional_edges("run_tool", route_by_event, AFTER_TOOL)
    return g.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------
def run_config(state: GraphState) -> dict[str, Any]:
    """thread_id config + recursion_limit as a safety net only.

    Each decision is at most 2 node runs (decide + run_tool / ask_user) and
    each email adds next_email + finish; the policy budgets stop the run long
    before this limit.
    """
    config = thread_config(state["user_id"], state["run_id"])
    config["recursion_limit"] = 2 * state["run_budget"] + 2 * len(state["inbox"]) + 10
    return config


def start_run(graph, state: GraphState) -> tuple[dict[str, Any], dict[str, Any]]:
    """Start a run; returns (output, config). Output has "__interrupt__" if paused."""
    config = run_config(state)
    return graph.invoke(state, config), config


def resume_run(graph, config: dict[str, Any], answer: str) -> dict[str, Any]:
    """Continue a paused run on the same thread with the user's answer."""
    return graph.invoke(Command(resume=answer), config)


def paused_question(output: dict[str, Any]) -> dict[str, Any] | None:
    """The interrupt payload ({"email_id", "question"}) if the run is paused."""
    interrupts = output.get("__interrupt__") or []
    return interrupts[0].value if interrupts else None
