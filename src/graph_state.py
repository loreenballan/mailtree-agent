"""State of the MailTree LangGraph graph (one graph run = one thread).

One run processes a user's inbox, one email after the other. The graph state
holds the run: where we are in the inbox, the decisions used (per email and
per run), the tool results of the current email, the user's replies to a
clarification, the proposals that wait for approval, one outcome per email
and the node trace.

Rules (lesson 5):
- State is a TypedDict; nodes return partial updates.
- Fields that grow use a reducer, and a node returns ONLY the new items.
  Plain fields are overwritten.
- Everything is plain JSON-like data (dicts, lists, str, int), so the
  checkpointer can save it between steps and after an interrupt.

Long-term memory (category tree, assignments, proposals, timeline) stays in
MailboxMemory (src/state.py, one JSON file per user). The checkpointer only
holds the state of one run.

user_id always comes from the session (CLI / notebook / test), never from
the model.
"""

from __future__ import annotations

import operator
import uuid
from typing import Annotated, Any, TypedDict

from src.state import MAX_STEPS_PER_MESSAGE, Proposal, RunState, run_budget

# ---------------------------------------------------------------------------
# Events: each node writes one into state["event"]; the routers read it.
# ---------------------------------------------------------------------------
# next_email
EMAIL_READY = "EMAIL_READY"
RUN_DONE = "RUN_DONE"
RUN_BUDGET_EXHAUSTED = "RUN_BUDGET_EXHAUSTED"
# decide (the model node)
TOOL_CALL = "TOOL_CALL"
FINAL = "FINAL"
CLARIFY = "CLARIFY"
INVALID_DECISION = "INVALID_DECISION"
BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
MODEL_ERROR = "MODEL_ERROR"
# run_tool
TOOL_DONE = "TOOL_DONE"
TOOL_FAILED = "TOOL_FAILED"
# ask_user
USER_REPLIED = "USER_REPLIED"
# finish_email / email_stopped
EMAIL_DONE = "EMAIL_DONE"
# terminal nodes
DONE = "DONE"
STOPPED_RUN_BUDGET = "STOPPED_RUN_BUDGET"

# Outcome of one email (state["outcomes"])
OUTCOME_DONE = "done"            # final answer (also "waits for approval")
OUTCOME_CLARIFIED = "clarified"  # final answer after the user replied
OUTCOME_STOPPED = "stopped"      # budget / tool failure / model error; the text says
                                 # what was kept ("no change made" or earlier writes)

# Final run status (state["status"])
STATUS_RUNNING = "RUNNING"
STATUS_DONE = "DONE"
STATUS_STOPPED_RUN_BUDGET = "STOPPED_RUN_BUDGET"


# ---------------------------------------------------------------------------
# Reducers
# ---------------------------------------------------------------------------
def append_or_reset(old: list[Any] | None, new: list[Any] | None) -> list[Any]:
    """Reducer for lists that belong to ONE email (tool results, replies).

    - a list   -> its items are appended (the node returns only new items)
    - None     -> the list is emptied (next_email does this for a new email)
    """
    if new is None:
        return []
    return [*(old or []), *new]


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
class GraphState(TypedDict):
    # session
    user_id: str                 # from the session, never from the model
    run_id: str
    inbox: list[str]             # email ids, arrival order
    run_budget: int              # 5 x len(inbox) + 10 decisions
    # where we are
    cursor: int                  # index of the next email in inbox
    email_id: str                # current email ("" before the first one)
    step: int                    # decisions for the current email (limit 10)
    run_steps: int               # decisions in the whole run
    # current email (reset by next_email)
    decision: dict[str, Any]     # last decision of the model, as returned
    tool_results: Annotated[list[dict[str, Any]], append_or_reset]
    replies: Annotated[list[str], append_or_reset]
    question: str                # clarification question waiting for a reply
    # whole run (grow only)
    pending_proposals: Annotated[list[dict[str, Any]], operator.add]
    outcomes: Annotated[list[dict[str, Any]], operator.add]
    trace: Annotated[list[str], operator.add]   # "NODE:EVENT", see @traced
    # routing
    event: str                   # last event; the routers read it
    status: str                  # RUNNING / DONE / STOPPED_RUN_BUDGET


def new_run(user_id: str, inbox: list[str], run_id: str | None = None) -> GraphState:
    """Input state for a new run over the given emails (ids, arrival order)."""
    if not user_id:
        raise ValueError("user_id must come from the session")
    if len(set(inbox)) != len(inbox):
        raise ValueError("inbox has duplicate email ids")
    return GraphState(
        user_id=user_id,
        run_id=run_id or uuid.uuid4().hex[:8],
        inbox=list(inbox),
        run_budget=run_budget(len(inbox)),
        cursor=0,
        email_id="",
        step=0,
        run_steps=0,
        decision={},
        tool_results=[],
        replies=[],
        question="",
        pending_proposals=[],
        outcomes=[],
        trace=[],
        event="",
        status=STATUS_RUNNING,
    )


def thread_config(user_id: str, run_id: str) -> dict[str, Any]:
    """Checkpointer config: one thread per run, "<user_id>:<run_id>"."""
    return {"configurable": {"thread_id": f"{user_id}:{run_id}"}}


def email_budget_left(state: GraphState) -> bool:
    """True while the current email may still make a decision (limit 10)."""
    return state["step"] < MAX_STEPS_PER_MESSAGE


def run_budget_left(state: GraphState) -> bool:
    """True while the run may still make a decision (5 x N + 10)."""
    return state["run_steps"] < state["run_budget"]


def to_run_state(state: GraphState) -> RunState:
    """The current email as an M1 RunState.

    The model adapters (MockModel, ScriptedModel, Gemini) and run_tool were
    written for RunState; this view lets the graph reuse them unchanged.
    Only the proposals of the current email are included (each proposal in
    the graph state carries the "email_id" it came from).
    """
    email_id = state["email_id"]
    proposals = [
        Proposal.model_validate({k: v for k, v in p.items() if k != "email_id"})
        for p in state["pending_proposals"] if p.get("email_id") == email_id
    ]
    return RunState(
        thread_id=f"{state['user_id']}:{email_id}",
        user_id=state["user_id"],
        message_id=email_id,
        step=state["step"],
        tool_results=list(state["tool_results"]),
        pending_proposals=proposals,
    )
