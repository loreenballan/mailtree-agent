"""Tests for build_context (src/state.py) and the full vs reduced comparison."""

import json

import pytest

from src.compare_context import (
    EMAILS_PATH,
    EXPECTED,
    history_before,
    mock_answer_duplicate,
    run_comparison,
)
from src.state import (
    SYSTEM_PROMPT,
    MailboxMemory,
    RunState,
    apply_event,
    build_context,
)


def _email(i, mailbox="user_a", body=None, subject=None):
    return {"id": f"m{i}", "mailbox": mailbox, "thread_id": f"t{i}", "sender": "a@univ.example.ac.il",
            "subject": subject or f"subject {i}", "body": body or f"body of message {i} " * 5,
            "date": f"2026-11-{10 + i:02d}"}


def _setup(n_history=5, user="user_a"):
    history = [_email(i, user) for i in range(1, n_history + 1)]
    current = _email(n_history + 1, user)
    state = RunState(thread_id=f"{user}:{current['id']}", user_id=user, message_id=current["id"])
    return state, current, MailboxMemory(user_id=user), history


def test_full_keeps_every_earlier_email_with_body():
    state, current, memory, history = _setup()
    ctx = build_context(state, current, memory, history, "full")
    assert ctx.history_ids == [e["id"] for e in history]
    assert all(e["body"] in ctx.text for e in history)
    assert ctx.dropped_ids == []


def test_last_n_keeps_only_the_newest():
    state, current, memory, history = _setup()
    ctx = build_context(state, current, memory, history, "last_n", last_n=2)
    assert ctx.history_ids == ["m4", "m5"]
    assert ctx.dropped_ids == ["m1", "m2", "m3"]


def test_reduced_contexts_are_smaller_but_keep_fixed_parts():
    state, current, memory, history = _setup()
    full = build_context(state, current, memory, history, "full")
    for ctx in (build_context(state, current, memory, history, "last_n", last_n=2),
                build_context(state, current, memory, history, "notes")):
        assert ctx.chars < full.chars
        assert ctx.parts[0].text == SYSTEM_PROMPT            # system prompt never cut
        assert current["body"] in ctx.text                    # current email never cut
        assert {"system", "memory", "current"} <= {p.kind for p in ctx.parts}


def test_budget_drops_oldest_history_first_and_never_fixed_parts():
    state, current, memory, history = _setup()
    state = apply_event(state, "tool_result",
                        {"tool": "get_categories", "args": {}, "result": {"status": "ok", "data": {}}})
    full = build_context(state, current, memory, history, "full")
    budget = full.chars - len(history[0]["body"])  # too small for all history
    ctx = build_context(state, current, memory, history, "full", budget_chars=budget)
    assert ctx.chars <= budget and not ctx.over_budget
    assert ctx.dropped_ids[0] == "m1" and ctx.history_ids[-1] == "m5"
    assert "tool get_categories" in ctx.text                  # tool results never cut

    tiny = build_context(state, current, memory, history, "full", budget_chars=10)
    assert tiny.history_ids == [] and tiny.over_budget         # fixed parts kept anyway
    assert current["body"] in tiny.text


def test_other_mailbox_history_is_refused():
    state, current, memory, history = _setup()
    with pytest.raises(ValueError):
        build_context(state, current, memory, [*history, _email(9, mailbox="user_b")], "full")


def test_memory_of_another_user_is_refused():
    state, current, _, history = _setup()
    with pytest.raises(ValueError):
        build_context(state, current, MailboxMemory(user_id="user_b"), history, "full")


def test_notes_keep_duplicate_detectable_without_bodies():
    state, current, memory, history = _setup()
    dup = {**history[0], "id": "m6", "date": "2026-11-16"}  # same subject + body as m1
    state = RunState(thread_id="user_a:m6", user_id="user_a", message_id="m6")
    ctx = build_context(state, dup, memory, history, "notes")
    assert history[0]["body"] not in "\n".join(p.text for p in ctx.parts if p.kind == "history")
    assert mock_answer_duplicate(ctx, dup) == "m1"


def test_history_before_uses_one_mailbox_and_date_order():
    emails = json.loads(EMAILS_PATH.read_text(encoding="utf-8"))
    e023 = next(e for e in emails if e["id"] == "e023")
    history = history_before(emails, e023)
    ids = [e["id"] for e in history]
    assert {"e021", "e030", "e022"} <= set(ids) and "e023" not in ids
    assert all(e["mailbox"] == "user_a" and e["date"] <= e023["date"] for e in history)
    assert [e["date"] for e in history] == sorted(e["date"] for e in history)


def test_comparison_full_and_notes_correct_last_n_loses_e021():
    emails = json.loads(EMAILS_PATH.read_text(encoding="utf-8"))
    rows = {r["strategy"].split(" ")[0]: r for r in run_comparison(emails, last_n=2)}
    assert rows["full"]["correct"] and rows["full"]["answer"] == EXPECTED
    assert rows["notes"]["correct"]
    assert not rows["last_n"]["correct"] and "e021" in rows["last_n"]["lost"]
    assert rows["notes"]["chars"] < rows["full"]["chars"]
    assert run_comparison(emails, last_n=2) == run_comparison(emails, last_n=2)  # deterministic
