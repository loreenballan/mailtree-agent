"""Tests for src/graph.py: structure of the graph, a normal run, the reply rule
of the MockModel. The four required paths are in tests/test_graph_paths.py."""

import pytest

from src.graph import (
    AFTER_DECIDE,
    AFTER_NEXT,
    AFTER_TOOL,
    EDGES,
    attempt_trace,
    build_graph,
    run_config,
    start_run,
)
from src.graph_state import (
    OUTCOME_DONE,
    STATUS_DONE,
    new_run,
)
from src.make_traces import by_arrival
from src.model import MockModel, ScriptedModel, resolve_reply, user_reply
from src.tools import run_tool

NODES = {"next_email", "decide", "run_tool", "ask_user", "finish_email",
         "email_stopped", "finish_run", "stopped_run_budget"}


def _graph(tmp_path, emails, model=None):
    def runner(name, args, state):
        return run_tool(name, args, state, base_dir=tmp_path)
    return build_graph(emails, model or MockModel(base_dir=tmp_path), tool_runner=runner)


def test_graph_has_all_nodes_and_path_maps_point_to_them(tmp_path):
    graph = _graph(tmp_path, [])
    assert NODES <= set(graph.get_graph().nodes)
    for path_map in (AFTER_NEXT, AFTER_DECIDE, AFTER_TOOL):
        assert set(path_map.values()) <= NODES
    assert {b for _, b in EDGES} <= NODES | {"__end__"}


def test_model_tools_loop_and_budget_edges():
    assert AFTER_DECIDE["TOOL_CALL"] == "run_tool" and AFTER_TOOL["TOOL_DONE"] == "decide"
    assert AFTER_DECIDE["BUDGET_EXHAUSTED"] == "email_stopped"
    assert AFTER_DECIDE["RUN_BUDGET_EXHAUSTED"] == "stopped_run_budget"
    assert AFTER_NEXT["RUN_BUDGET_EXHAUSTED"] == "stopped_run_budget"


def test_mermaid_diagram_lists_the_nodes(tmp_path):
    text = _graph(tmp_path, []).get_graph().draw_mermaid()
    for node in NODES:
        assert node in text


def test_empty_inbox_finishes_at_once(tmp_path):
    out, _ = start_run(_graph(tmp_path, []), new_run("user_a", [], run_id="r0"))
    assert out["trace"] == ["NEXT_EMAIL:RUN_DONE", "FINISH_RUN:DONE"]
    assert out["status"] == STATUS_DONE


def test_short_run_with_mock_model(tmp_path):
    emails = by_arrival("user_a")[:3]
    state = new_run("user_a", [e["id"] for e in emails], run_id="r1")
    out, config = start_run(_graph(tmp_path, emails), state)
    assert out["status"] == STATUS_DONE
    assert [o["email_id"] for o in out["outcomes"]] == state["inbox"]
    assert all(o["outcome"] == OUTCOME_DONE for o in out["outcomes"])
    assert out["trace"][0] == "NEXT_EMAIL:EMAIL_READY"
    assert out["trace"][-1] == "FINISH_RUN:DONE"
    assert "DECIDE:TOOL_CALL" in out["trace"] and "RUN_TOOL:TOOL_DONE" in out["trace"]
    assert out["run_steps"] == sum(o["steps"] for o in out["outcomes"])
    assert config["configurable"]["thread_id"] == "user_a:r1"


def test_unknown_tool_is_rejected_and_goes_back_to_the_model(tmp_path):
    emails = by_arrival("user_a")[:1]
    model = ScriptedModel([{"kind": "tool", "name": "delete_everything", "args": {}},
                           {"kind": "final", "answer": "done"}])
    out, _ = start_run(_graph(tmp_path, emails, model),
                       new_run("user_a", [emails[0]["id"]], run_id="r2"))
    assert out["tool_results"][0]["result"]["error"]["type"] == "unknown_tool"
    assert out["outcomes"][0]["outcome"] == OUTCOME_DONE


def test_invalid_decision_counts_and_returns_to_decide(tmp_path):
    emails = by_arrival("user_a")[:1]
    model = ScriptedModel([{"kind": "nonsense"}, {"kind": "final", "answer": "ok"}])
    out, _ = start_run(_graph(tmp_path, emails, model),
                       new_run("user_a", [emails[0]["id"]], run_id="r3"))
    assert "DECIDE:INVALID_DECISION" in out["trace"]
    assert out["outcomes"][0]["steps"] == 2


def test_recursion_limit_is_above_the_policy_budget():
    state = new_run("user_a", ["e001", "e002"], run_id="r4")
    assert run_config(state)["recursion_limit"] > 2 * state["run_budget"]


def test_other_users_email_is_a_session_error(tmp_path):
    email = next(e for e in by_arrival("user_b"))
    with pytest.raises(ValueError):
        start_run(_graph(tmp_path, [email]), new_run("user_a", [email["id"]], run_id="r5"))


def test_attempt_trace_shows_retries_and_state_checks():
    result = {"attempts": [{"attempt": 1, "status": "error", "code": "timeout", "transient": True},
                           {"state_check": "categories", "applied": False},
                           {"attempt": 2, "status": "ok"}]}
    assert attempt_trace(result) == [
        "RUN_TOOL:ATTEMPT_FAILED(timeout)",
        "RUN_TOOL:STATE_CHECK(categories, applied=False)",
        "RUN_TOOL:RETRY(attempt 2, ok)",
    ]
    assert attempt_trace({"attempts": [{"attempt": 1, "status": "ok"}]}) == []


def test_mock_reply_rules():
    subject = "דרושים עוזרי הוראה לקורס מבני נתונים – כולל מלגה"
    assert resolve_reply(subject, "מלגות").main == "מלגות"
    courses = resolve_reply(subject, "קורסים")
    assert courses.main == "קורסים" and courses.sub == "מבני נתונים"
    assert resolve_reply(subject, "") is None
    assert resolve_reply(subject, "מלגות או קורסים") is None
    assert user_reply([]) is None
    assert user_reply([{"tool": "ask_user", "result": {"status": "ok",
                                                       "data": {"answer": "מלגות"}}}]) == "מלגות"
