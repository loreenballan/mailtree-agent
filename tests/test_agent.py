"""Tests for src/agent.py and src/model.py (mock model + agent loop).

Fake tool runners are used where we need to count calls or force results,
so these tests do not depend on how tools.py is implemented.
"""

import json

import pytest

from src.agent import (
    CLARIFY,
    FINAL,
    STOPPED,
    load_emails,
    run_mailbox,
    run_message,
    save_trace,
)
from src.model import MockModel, ScriptedModel, get_model
from src import tools
from src.state import MAX_STEPS_PER_MESSAGE, load_memory, run_budget
from src.tools import ok

EMAIL = {
    "id": "e021", "mailbox": "user_a", "thread_id": "t21",
    "sender": "dean.students@univ.example.ac.il",
    "subject": "מלגת הצטיינות", "body": "...", "date": "2026-11-10",
}

GET_CATS = {"kind": "tool", "name": "get_categories", "args": {}}
FINAL_D = {"kind": "final", "answer": "done"}


class CountingRunner:
    """Fake run_tool: records every call, returns a fixed ok result."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or ok({"categories": [], "assignments": []})

    def __call__(self, name, args, state):
        self.calls.append((name, args, state.user_id))
        return self.result


# ---------------------------------------------------------------------------
# Happy path with the real tool stubs
# ---------------------------------------------------------------------------
def test_mock_model_runs_to_final_with_real_stubs():
    res = run_message(EMAIL, "user_a", MockModel())

    assert res.outcome == FINAL
    assert res.state.step == 3                      # 2 tools + final
    assert [r["tool"] for r in res.state.tool_results] == ["get_categories", "search_emails"]
    assert all(r["result"]["status"] == "ok" for r in res.state.tool_results)
    assert [t["decision"] for t in res.trace] == ["executed", "executed", "final"]
    assert res.state.error is None


def test_mock_model_is_deterministic():
    a = run_message(EMAIL, "user_a", MockModel())
    b = run_message(EMAIL, "user_a", MockModel())

    def strip(trace):  # latency changes between runs; everything else must not
        return [{k: v for k, v in t.items() if k != "latency_ms"} for t in trace]

    assert strip(a.trace) == strip(b.trace)


def test_mock_search_uses_the_topic_keyword():
    runner = CountingRunner()
    run_message(EMAIL, "user_a", MockModel(), tool_runner=runner)
    assert runner.calls[1] == ("search_emails", {"subject": "מלג"}, "user_a")


# ---------------------------------------------------------------------------
# Stop conditions
# ---------------------------------------------------------------------------
def test_step_budget_stops_a_model_that_never_finishes():
    runner = CountingRunner()
    res = run_message(EMAIL, "user_a", ScriptedModel([GET_CATS]), tool_runner=runner)

    assert res.outcome == STOPPED
    assert res.state.error["type"] == "budget_exhausted"
    assert res.state.step == MAX_STEPS_PER_MESSAGE
    assert len(runner.calls) == MAX_STEPS_PER_MESSAGE
    assert res.trace[-1]["decision"] == "stopped"


def test_clarify_stops_without_tool_calls():
    runner = CountingRunner()
    model = ScriptedModel([{"kind": "clarify", "question": "which date is right?"}])
    res = run_message(EMAIL, "user_a", model, tool_runner=runner)

    assert res.outcome == CLARIFY
    assert res.text == "which date is right?"
    assert runner.calls == []


def test_model_exception_stops_the_run_cleanly():
    class Broken:
        def decide(self, state, email):
            raise RuntimeError("network down")

    res = run_message(EMAIL, "user_a", Broken())
    assert res.outcome == STOPPED
    assert res.state.error["type"] == "model_error"


def test_run_budget_is_5_per_message_plus_10():
    assert run_budget(1) == 15          # one message can always use its own 10
    assert run_budget(3) == 25
    assert run_budget(36) == 190        # the full mailbox of user_a
    with pytest.raises(ValueError):
        run_budget(-1)


def test_run_budget_stops_the_run_and_leaves_the_rest_untouched():
    # 7 messages -> budget 45. A model that never finishes uses 10 per message:
    # messages 1-4 use 40, message 5 gets the last 5 and is stopped by the run
    # budget, messages 6-7 are never started.
    emails = [{**EMAIL, "id": f"x{i:03d}"} for i in range(7)]
    runner = CountingRunner()
    results = run_mailbox(emails, "user_a", ScriptedModel([GET_CATS]), tool_runner=runner)

    assert [r.state.step for r in results] == [10, 10, 10, 10, 5]
    assert sum(r.state.step for r in results) == run_budget(7) == 45
    assert [r.state.error["type"] for r in results] == \
        ["budget_exhausted"] * 4 + ["run_budget_exhausted"]
    assert all(r.outcome == STOPPED for r in results)
    assert results[-1].trace[-1]["decision"] == "stopped"
    assert "x004" in results[-1].state.error["message"]

    # no tool call after the budget is used up, none for the untouched messages
    assert len(runner.calls) == 45
    assert [r.state.message_id for r in results] == ["x000", "x001", "x002", "x003", "x004"]


def test_run_budget_is_shared_between_messages():
    # 2 messages -> budget 20. Both need 10 decisions (more than 5 each) and
    # may use them, because the run in total stays within the budget.
    script = ([GET_CATS] * 9 + [FINAL_D]) * 2
    emails = [{**EMAIL, "id": f"x{i:03d}"} for i in range(2)]
    results = run_mailbox(emails, "user_a", ScriptedModel(script), tool_runner=CountingRunner())

    assert [r.state.step for r in results] == [10, 10]
    assert [r.outcome for r in results] == [FINAL, FINAL]
    assert all(r.state.error is None for r in results)


def test_run_budget_used_up_exactly_at_the_end_of_a_message():
    # 4 messages -> budget 30. Messages 1-3 use 10 each (9 tools + final), so
    # message 4 is not started at all (no result, no model call).
    model = ScriptedModel(([GET_CATS] * 9 + [FINAL_D]) * 3)
    emails = [{**EMAIL, "id": f"x{i:03d}"} for i in range(4)]
    results = run_mailbox(emails, "user_a", model, tool_runner=CountingRunner())

    assert [r.outcome for r in results] == [FINAL, FINAL, FINAL]
    assert model.calls == 30


# ---------------------------------------------------------------------------
# The application validates; the model only proposes
# ---------------------------------------------------------------------------
def test_unknown_tool_is_rejected_and_not_executed():
    runner = CountingRunner()
    model = ScriptedModel([{"kind": "tool", "name": "delete_all", "args": {}}, FINAL_D])
    res = run_message(EMAIL, "user_a", model, tool_runner=runner)

    assert runner.calls == []
    assert res.trace[0]["decision"] == "rejected"
    assert res.trace[0]["error_type"] == "unknown_tool"
    assert res.state.tool_results[0]["result"]["status"] == "error"   # model sees it
    assert res.outcome == FINAL


@pytest.mark.parametrize("bad", [
    {"kind": "tool"},                                    # no name
    {"kind": "tool", "name": "get_categories", "args": "x"},   # args not a dict
    {"kind": "dance"},                                   # unknown kind
    {"kind": "final", "answer": "ok", "user_id": "user_b"},    # extra field
    "just text",                                         # not a dict
])
def test_malformed_decision_is_rejected(bad):
    runner = CountingRunner()
    res = run_message(EMAIL, "user_a", ScriptedModel([bad, FINAL_D]), tool_runner=runner)

    assert runner.calls == []
    assert res.trace[0]["decision"] == "rejected"
    assert res.trace[0]["error_type"] == "invalid_decision"
    assert res.outcome == FINAL


def test_tool_error_goes_back_to_the_model():
    seen = []

    class Watcher:
        def decide(self, state, email):
            seen.append(list(state.tool_results))
            return GET_CATS if state.step == 1 else FINAL_D

    failing = CountingRunner(result={"status": "error", "error": {
        "type": "not_found", "message": "no such category", "retryable": False}})
    res = run_message(EMAIL, "user_a", Watcher(), tool_runner=failing)

    assert res.outcome == FINAL
    assert seen[1][0]["result"]["error"]["type"] == "not_found"
    assert res.trace[0]["error_type"] == "not_found"


# ---------------------------------------------------------------------------
# Isolation: identity from the session
# ---------------------------------------------------------------------------
def test_email_of_another_mailbox_is_refused():
    with pytest.raises(ValueError):
        run_message({**EMAIL, "mailbox": "user_b"}, "user_a", MockModel())


def test_tools_get_the_session_user():
    runner = CountingRunner()
    run_message({**EMAIL, "mailbox": "user_b"}, "user_b", MockModel(), tool_runner=runner)
    assert {c[2] for c in runner.calls} == {"user_b"}


def test_load_emails_returns_only_one_mailbox():
    a = load_emails("user_a")
    b = load_emails("user_b")
    assert a and b
    assert {e["mailbox"] for e in a} == {"user_a"}
    assert not {e["id"] for e in a} & {e["id"] for e in b}


# ---------------------------------------------------------------------------
# Model factory + trace file
# ---------------------------------------------------------------------------
def test_get_model_default_is_mock():
    assert isinstance(get_model(), MockModel)
    with pytest.raises(ValueError):
        get_model("gpt-unknown")


def test_save_trace_writes_one_json_line_per_step(tmp_path):
    res = run_message(EMAIL, "user_a", MockModel())
    path = save_trace([res], tmp_path / "trace.jsonl")

    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == len(res.trace) == 3
    assert lines[0]["message_id"] == "e021"
    assert lines[-1]["decision"] == "final"


# ---------------------------------------------------------------------------
# Retries inside run_tool -> "attempts" in the trace; tool_failed stops
# These use the REAL run_tool; only the low-level execution is faked.
# ---------------------------------------------------------------------------
TIMEOUT = {"attempt": 1, "status": "error", "code": "timeout", "transient": True}
OPEN_MAIN = {"kind": "tool", "name": "update_categories", "args": {
    "action": "open_main", "message_ids": ["e001", "e002", "e003"],
    "name": "Courses", "target_id": None}}
EMAIL_A = {**EMAIL, "id": "e003"}  # e001-e003 have all arrived when e003 is processed


def _real_runner(tmp_path):
    def runner(name, args, state):
        return tools.run_tool(name, args, state, base_dir=tmp_path)
    return runner


def _fail_first(n_fails, monkeypatch):
    """Fake low-level execution: the first n_fails calls time out."""
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)
        if len(calls) <= n_fails:
            return tools.err("timeout", "Simulated timeout.", retryable=True)
        return tools._execute_tool_once(name, args, state, base_dir)

    monkeypatch.setattr(tools, "_execute_with_timeout", fake_execute)
    return calls


def test_trace_has_attempts_on_normal_tool_call(tmp_path):
    res = run_message(EMAIL, "user_a", MockModel(base_dir=tmp_path),
                      tool_runner=_real_runner(tmp_path))

    executed = [t for t in res.trace if t["decision"] == "executed"]
    assert executed
    assert all(t["attempts"] == [{"attempt": 1, "status": "ok"}] for t in executed)


def test_transient_failure_then_ok_is_in_trace_and_not_in_budget(tmp_path, monkeypatch):
    calls = _fail_first(1, monkeypatch)
    res = run_message(EMAIL, "user_a", ScriptedModel([GET_CATS, FINAL_D]),
                      tool_runner=_real_runner(tmp_path))

    assert len(calls) == 2                       # one retry inside run_tool
    assert res.outcome == FINAL
    assert res.state.step == 2                   # retry is not a model decision
    assert res.trace[0]["status"] == "ok"
    assert res.trace[0]["attempts"] == [TIMEOUT, {"attempt": 2, "status": "ok"}]


def test_tool_failed_stops_the_message(tmp_path, monkeypatch):
    calls = _fail_first(99, monkeypatch)
    model = ScriptedModel([GET_CATS, FINAL_D])
    res = run_message(EMAIL, "user_a", model, tool_runner=_real_runner(tmp_path))

    assert len(calls) == 2
    assert res.outcome == STOPPED
    assert res.state.step == 1                   # the model was not asked again
    assert res.state.error["type"] == "tool_failed"
    step, stop = res.trace
    assert step["error_type"] == "tool_failed"
    assert [a["attempt"] for a in step["attempts"]] == [1, 2]
    assert stop == {"step": 1, "decision": "stopped", "reason": "tool_failed",
                    "message": res.state.error["message"]}
    assert stop["message"].startswith("get_categories:")


def test_write_tool_failed_stops_with_no_change_made(tmp_path, monkeypatch):
    _fail_first(99, monkeypatch)
    res = run_message(EMAIL_A, "user_a", ScriptedModel([OPEN_MAIN, FINAL_D]),
                      tool_runner=_real_runner(tmp_path))

    assert res.outcome == STOPPED
    assert "no change made" in res.trace[-1]["message"]
    checks = [a for a in res.trace[0]["attempts"] if "state_check" in a]
    assert checks and all(a["applied"] is False for a in checks)
    names = [c.name for c in load_memory("user_a", tmp_path).categories]
    assert "Courses" not in names                              # really no change


def test_save_trace_keeps_attempts(tmp_path, monkeypatch):
    _fail_first(1, monkeypatch)
    res = run_message(EMAIL, "user_a", ScriptedModel([GET_CATS, FINAL_D]),
                      tool_runner=_real_runner(tmp_path))
    path = save_trace([res], tmp_path / "trace.jsonl")

    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["attempts"][0] == TIMEOUT


# ---------------------------------------------------------------------------
# Timeline tools in the agent loop (fake runner: only the agent side is tested
# here; tools.py and the permission policy have their own tests)
# ---------------------------------------------------------------------------
TIMELINE_UPDATE = {"kind": "tool", "name": "update_timeline", "args": {
    "action": "update", "event_id": "t_ml_hw3", "course": "Machine Learning",
    "type": "submission", "title": "HW3", "date": "2026-12-20",
    "sources": ["e030"]}}


@pytest.fixture
def timeline_tools(monkeypatch):
    """Make sure both timeline tools are on the allowlist for these tests."""
    monkeypatch.setitem(tools.TOOL_CONTRACTS, "check_timeline", tools.CHECK_TIMELINE_CONTRACT)
    monkeypatch.setitem(tools.TOOL_CONTRACTS, "update_timeline", tools.UPDATE_TIMELINE_CONTRACT)


def test_pending_timeline_change_is_recorded_as_a_proposal(timeline_tools):
    runner = CountingRunner(ok({"result": "pending", "proposal_id": "p_t1"}))
    res = run_message(EMAIL, "user_a", ScriptedModel([TIMELINE_UPDATE, FINAL_D]),
                      tool_runner=runner)

    assert res.outcome == FINAL
    [p] = res.state.pending_proposals
    assert p.id == "p_t1" and p.tool == "update_timeline" and p.status == "pending"
    assert p.action == "change_manual" and p.target_id == "t_ml_hw3"
    assert p.message_ids == ["e030"]
    assert p.timeline.date == "2026-12-20" and p.timeline.event_id == "t_ml_hw3"
    step = res.trace[0]
    assert step["write"] == "pending" and step["proposal_id"] == "p_t1"


def test_done_timeline_write_has_no_proposal(timeline_tools):
    create = {"kind": "tool", "name": "update_timeline", "args": {
        **TIMELINE_UPDATE["args"], "action": "create", "event_id": None}}
    runner = CountingRunner(ok({"result": "done"}))
    res = run_message(EMAIL, "user_a", ScriptedModel([create, FINAL_D]), tool_runner=runner)

    assert res.state.pending_proposals == []
    assert res.trace[0]["write"] == "done"


def test_pending_for_a_new_timeline_event_is_not_trusted(timeline_tools):
    # creating an event never waits for the user, so "pending" here is a bad result
    create = {"kind": "tool", "name": "update_timeline", "args": {
        **TIMELINE_UPDATE["args"], "action": "create", "event_id": None}}
    runner = CountingRunner(ok({"result": "pending", "proposal_id": "p_bad"}))
    res = run_message(EMAIL, "user_a", ScriptedModel([create, FINAL_D]), tool_runner=runner)

    assert res.state.pending_proposals == []
    assert res.trace[0]["error_type"] == "invalid_tool_result"


def test_check_timeline_observation_in_trace(timeline_tools):
    check = {"kind": "tool", "name": "check_timeline", "args": {
        "course": "Machine Learning", "type": "submission",
        "date_text": "20.12.2026", "source_id": "e030"}}
    event = {"event_id": "t_ml_hw3", "course": "Machine Learning", "type": "submission",
             "title": "HW3", "date": "2026-12-13", "sources": ["e025"],
             "manual": True, "updated_at": None}
    runner = CountingRunner(ok({"events": [event], "parsed_date": "2026-12-20",
                                "date_in_source": True}))
    res = run_message(EMAIL, "user_a", ScriptedModel([check, FINAL_D]), tool_runner=runner)

    assert res.trace[0]["observation"] == {
        "events": ["t_ml_hw3"], "parsed_date": "2026-12-20", "date_in_source": True}
