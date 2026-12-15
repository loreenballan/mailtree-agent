"""Tests for src/graph_state.py: reducers, a new run, budgets, the RunState view."""

import operator
from typing import get_type_hints

import pytest

from src.graph_state import (
    STATUS_RUNNING,
    GraphState,
    append_or_reset,
    email_budget_left,
    new_run,
    run_budget_left,
    thread_config,
    to_run_state,
)
from src.state import MAX_STEPS_PER_MESSAGE, RunState, run_budget


def test_append_or_reset_appends_only_new_items():
    assert append_or_reset([{"a": 1}], [{"b": 2}]) == [{"a": 1}, {"b": 2}]
    assert append_or_reset(None, ["x"]) == ["x"]


def test_append_or_reset_none_empties_the_list():
    assert append_or_reset([{"a": 1}, {"b": 2}], None) == []


def test_growing_fields_have_reducers_and_plain_fields_do_not():
    hints = get_type_hints(GraphState, include_extras=True)
    reducers = {name: hint.__metadata__[0] for name, hint in hints.items()
                if hasattr(hint, "__metadata__")}
    assert reducers == {
        "tool_results": append_or_reset,
        "replies": append_or_reset,
        "pending_proposals": operator.add,
        "outcomes": operator.add,
        "trace": operator.add,
    }


def test_new_run_starts_empty_with_the_run_budget():
    state = new_run("user_a", ["e001", "e002", "e003"], run_id="r1")
    assert state["inbox"] == ["e001", "e002", "e003"]
    assert state["run_budget"] == run_budget(3) == 25
    assert state["cursor"] == 0 and state["step"] == 0 and state["run_steps"] == 0
    assert state["trace"] == [] and state["outcomes"] == [] and state["tool_results"] == []
    assert state["status"] == STATUS_RUNNING
    assert set(state) == set(get_type_hints(GraphState))


def test_new_run_rejects_missing_user_and_duplicate_ids():
    with pytest.raises(ValueError):
        new_run("", ["e001"])
    with pytest.raises(ValueError):
        new_run("user_a", ["e001", "e001"])


def test_thread_config_is_one_thread_per_user_and_run():
    a = thread_config("user_a", "r1")["configurable"]["thread_id"]
    b = thread_config("user_b", "r1")["configurable"]["thread_id"]
    assert a == "user_a:r1" and b == "user_b:r1" and a != b


def test_budgets():
    state = new_run("user_a", ["e001"], run_id="r1")
    assert email_budget_left(state) and run_budget_left(state)
    assert not email_budget_left({**state, "step": MAX_STEPS_PER_MESSAGE})
    assert not run_budget_left({**state, "run_steps": state["run_budget"]})


def test_to_run_state_shows_only_the_current_email():
    proposal = {"id": "p1", "action": "propose_sub", "message_ids": ["e001"],
                "target_id": "c1", "name": "sub", "status": "pending"}
    state = {
        **new_run("user_a", ["e001", "e002"], run_id="r1"),
        "email_id": "e002",
        "step": 3,
        "tool_results": [{"tool": "get_categories", "args": {},
                          "result": {"status": "ok", "data": {}}}],
        "pending_proposals": [{**proposal, "email_id": "e001"},
                              {**proposal, "id": "p2", "email_id": "e002"}],
    }
    view = to_run_state(state)
    assert isinstance(view, RunState)
    assert view.thread_id == "user_a:e002" and view.message_id == "e002"
    assert view.step == 3 and len(view.tool_results) == 1
    assert [p.id for p in view.pending_proposals] == ["p2"]
