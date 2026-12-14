"""A stopped email reports what really happened.

"no change made" only when no write of that email succeeded before the stop;
after a successful write the outcome lists the write that is kept.
"""

import pytest

from src import tools
from src.agent import load_emails
from src.graph import build_graph, start_run
from src.graph_state import OUTCOME_STOPPED, STATUS_STOPPED_RUN_BUDGET, new_run
from src.model import ScriptedModel
from src.state import MailboxMemory, TimelineEvent, load_memory, new_event_id, save_memory
from src.tools import run_tool

ADS = ["e026", "e028", "e027"]          # three ads of user_a, in arrival order
KEPT = "earlier in this email: update_categories assign (done)"


def _assign_then(next_decision):
    """1st decision of each email: assign it to ads (allowed); then next_decision."""
    def decide(state, email):
        if state.step == 1:
            return {"kind": "tool", "name": "update_categories", "args": {
                "action": "assign", "message_ids": [email["id"]], "name": None,
                "target_id": "ads"}}
        return next_decision(state, email) if callable(next_decision) else next_decision
    return decide


def _run(tmp_path, inbox, decide, run_id, runner=None):
    def real_runner(name, args, state):
        return run_tool(name, args, state, base_dir=tmp_path)
    model = ScriptedModel(decide if isinstance(decide, list) else [decide])
    graph = build_graph(load_emails("user_a"), model, tool_runner=runner or real_runner)
    out, _ = start_run(graph, new_run("user_a", inbox, run_id=run_id))
    return out


def _category(tmp_path, email_id):
    a = load_memory("user_a", tmp_path).assignments.get(email_id)
    return a.category_id if a else None


def test_budget_stop_after_a_write_reports_the_write(tmp_path):
    read = {"kind": "tool", "name": "get_categories", "args": {}}
    out = _run(tmp_path, ["e026"], _assign_then(read), "budget-write")

    [o] = out["outcomes"]
    assert o["outcome"] == OUTCOME_STOPPED and o["reason"] == "budget_exhausted"
    assert o["writes_done"] == ["update_categories assign"]
    assert o["text"].endswith(KEPT) and "no change made" not in o["text"]
    assert _category(tmp_path, "e026") == "ads"        # the text matches memory


def test_model_error_after_a_write_reports_the_write(tmp_path):
    def broken(state, email):
        raise RuntimeError("model unavailable")
    out = _run(tmp_path, ["e026"], _assign_then(broken), "error-write")

    [o] = out["outcomes"]
    assert o["reason"] == "model_error" and "RuntimeError: model unavailable" in o["text"]
    assert o["writes_done"] == ["update_categories assign"] and o["text"].endswith(KEPT)
    assert _category(tmp_path, "e026") == "ads"


def test_run_budget_stop_after_a_write_reports_the_write(tmp_path):
    read = {"kind": "tool", "name": "get_categories", "args": {}}
    out = _run(tmp_path, ADS, _assign_then(read), "run-budget-write")   # budget 25

    assert out["status"] == STATUS_STOPPED_RUN_BUDGET
    last = out["outcomes"][-1]
    assert last["email_id"] == "e027" and last["reason"] == "run_budget_exhausted"
    assert last["steps"] == 5 and last["text"].endswith(KEPT)
    assert all(_category(tmp_path, e) == "ads" for e in ADS)


def test_stop_without_a_write_still_says_no_change_made(tmp_path):
    read = {"kind": "tool", "name": "get_categories", "args": {}}
    out = _run(tmp_path, ["e026"], read, "budget-read")

    [o] = out["outcomes"]
    assert o["writes_done"] == [] and o["text"].endswith("no change made")
    assert _category(tmp_path, "e026") is None


COURSE = "מבני נתונים"
READ = {"kind": "tool", "name": "get_categories", "args": {}}


def _exam(title):
    return {"kind": "tool", "name": "update_timeline", "args": {
        "action": "create", "event_id": None, "course": COURSE, "type": "exam",
        "title": title, "date": "2027-01-20", "sources": ["e003"]}}


def test_tool_failed_after_a_successful_write(tmp_path, monkeypatch):
    # 1st write of e003 is saved; the 2nd write times out twice -> tool_failed
    calls = {"n": 0}
    fails_left = {"n": 0}
    real_execute = tools._execute_with_timeout

    def execute(name, args, state, base_dir):
        if fails_left["n"] > 0:
            fails_left["n"] -= 1
            return tools.err("timeout", "Injected timeout (test).", retryable=True)
        return real_execute(name, args, state, base_dir)

    def runner(name, args, state):
        if name == "update_timeline":
            calls["n"] += 1
            fails_left["n"] = 2 if calls["n"] == 2 else 0
        return run_tool(name, args, state, base_dir=tmp_path)

    monkeypatch.setattr(tools, "_execute_with_timeout", execute)
    out = _run(tmp_path, ["e003"], [_exam("Final exam"), _exam("Exam second sitting"), READ],
               "failed-after-write", runner=runner)

    [o] = out["outcomes"]
    assert o["reason"] == "tool_failed" and o["writes_done"] == ["update_timeline create"]
    assert "this call made no change" in o["text"]
    assert o["text"].endswith("earlier in this email: update_timeline create (done)")
    assert [e.title for e in load_memory("user_a", tmp_path).timeline] == ["Final exam"]


@pytest.mark.parametrize("stop", ["budget", "model_error"])
def test_pending_proposal_then_stop_keeps_the_proposal(tmp_path, stop):
    event = TimelineEvent(event_id=new_event_id(), course=COURSE, type="exam",
                          title="Final exam", date="2027-01-20", sources=["e003"], manual=True)
    save_memory(MailboxMemory(user_id="user_a", timeline=[event]), tmp_path)
    change = {"kind": "tool", "name": "update_timeline", "args": {
        "action": "update", "event_id": event.event_id, "course": COURSE, "type": "exam",
        "title": "Final exam", "date": "2027-01-25", "sources": ["e005"]}}

    def broken(state, email):
        raise RuntimeError("model unavailable")

    out = _run(tmp_path, ["e005"], [change, READ if stop == "budget" else broken],
               f"pending-{stop}")

    [o] = out["outcomes"]
    assert o["reason"] == ("budget_exhausted" if stop == "budget" else "model_error")
    [proposal] = out["pending_proposals"]
    assert o["pending"] == [proposal["id"]] and o["writes_done"] == []
    assert o["text"].endswith("earlier in this email: update_timeline update (pending approval)")
    memory = load_memory("user_a", tmp_path)
    assert [(p.id, p.status) for p in memory.proposals] == [(proposal["id"], "pending")]
    assert memory.timeline[0].date == "2027-01-20"        # still waits for the user
