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
from src.state import MAX_STEPS_PER_MESSAGE, MAX_STEPS_PER_RUN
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


def test_mock_search_uses_subject_and_thread_of_the_email():
    runner = CountingRunner()
    run_message(EMAIL, "user_a", MockModel(), tool_runner=runner)
    assert runner.calls[1] == ("search_emails",
                               {"subject": EMAIL["subject"], "thread_id": "t21"}, "user_a")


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


def test_run_budget_150_over_many_messages():
    emails = [{**EMAIL, "id": f"x{i:03d}"} for i in range(20)]   # 20 x 10 > 150
    runner = CountingRunner()
    results = run_mailbox(emails, "user_a", ScriptedModel([GET_CATS]), tool_runner=runner)

    total = sum(r.state.step for r in results)
    assert total == MAX_STEPS_PER_RUN
    assert len(runner.calls) <= MAX_STEPS_PER_RUN
    assert results[-1].state.error["type"] == "run_budget_exhausted"
    assert len(results) < len(emails)            # the rest were not touched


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
