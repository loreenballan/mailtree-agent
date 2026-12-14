"""A stopped email reports what really happened.

"no change made" only when no write of that email succeeded before the stop;
after a successful write the outcome lists the write that is kept.
"""

from src.agent import load_emails
from src.graph import build_graph, start_run
from src.graph_state import OUTCOME_STOPPED, STATUS_STOPPED_RUN_BUDGET, new_run
from src.model import ScriptedModel
from src.state import load_memory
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


def _run(tmp_path, inbox, decide, run_id):
    def runner(name, args, state):
        return run_tool(name, args, state, base_dir=tmp_path)
    graph = build_graph(load_emails("user_a"), ScriptedModel([decide]), tool_runner=runner)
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
