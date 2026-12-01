"""Tests for src/state.py: memory isolation between users + run-state rules + timeline.

Every test uses pytest's tmp_path, so nothing is written to the real data/runtime/.
"""

import shutil

import pytest
from pydantic import ValidationError

from src.state import (
    ADS_ID,
    MAX_STEPS_PER_MESSAGE,
    UNCLASSIFIED,
    Assignment,
    Category,
    MailboxMemory,
    Proposal,
    RunState,
    TimelineChange,
    TimelineEvent,
    apply_event,
    load_memory,
    new_event_id,
    save_memory,
)


def _memory_of_user_a() -> MailboxMemory:
    return MailboxMemory(
        user_id="user_a",
        categories=[
            Category(id=ADS_ID, name="פרסומות"),
            Category(id="c1", name="מלגות"),
        ],
        assignments={
            "e021": Assignment(category_id="c1"),
            "e022": Assignment(category_id=UNCLASSIFIED),
        },
    )


# ---------------------------------------------------------------------------
# Memory isolation (the main test of this file)
# ---------------------------------------------------------------------------
def test_user_a_memory_not_visible_to_user_b(tmp_path):
    save_memory(_memory_of_user_a(), tmp_path)

    b = load_memory("user_b", tmp_path)

    assert b.user_id == "user_b"
    assert [c.id for c in b.categories] == [ADS_ID]  # only the fixed category
    assert b.assignments == {}
    assert b.proposals == []


def test_saving_user_b_does_not_change_user_a(tmp_path):
    save_memory(_memory_of_user_a(), tmp_path)
    before = (tmp_path / "user_a.json").read_text(encoding="utf-8")

    b = load_memory("user_b", tmp_path)
    b = b.model_copy(update={"assignments": {"e030": Assignment(category_id=ADS_ID)}})
    save_memory(b, tmp_path)

    assert (tmp_path / "user_a.json").read_text(encoding="utf-8") == before
    assert "e030" not in load_memory("user_a", tmp_path).assignments
    assert "e021" not in load_memory("user_b", tmp_path).assignments
    assert sorted(p.name for p in tmp_path.iterdir()) == ["user_a.json", "user_b.json"]


def test_file_of_another_user_is_rejected(tmp_path):
    save_memory(_memory_of_user_a(), tmp_path)
    shutil.copy(tmp_path / "user_a.json", tmp_path / "user_b.json")

    with pytest.raises(ValueError, match="belongs to user_a"):
        load_memory("user_b", tmp_path)


@pytest.mark.parametrize("bad_id", ["../user_a", "user_a/x", "User_A", "", "admin"])
def test_invalid_user_id_never_becomes_a_path(tmp_path, bad_id):
    with pytest.raises(ValidationError):
        load_memory(bad_id, tmp_path)


def test_save_and_load_round_trip_keeps_hebrew(tmp_path):
    a = _memory_of_user_a()
    path = save_memory(a, tmp_path)

    assert load_memory("user_a", tmp_path) == a
    assert "מלגות" in path.read_text(encoding="utf-8")  # readable, not מ...


# ---------------------------------------------------------------------------
# Run state
# ---------------------------------------------------------------------------
def test_run_states_of_two_users_do_not_mix():
    a = RunState(thread_id="t21", user_id="user_a", message_id="e021")
    b = RunState(thread_id="t30", user_id="user_b", message_id="e030")

    a2 = apply_event(a, "tool_result", {"tool": "search_emails", "args": {},
                                        "result": {"status": "ok", "data": {}}})

    assert len(a2.tool_results) == 1
    assert b.tool_results == []


def test_apply_event_returns_new_state_and_keeps_old():
    s0 = RunState(thread_id="t21", user_id="user_a", message_id="e021")
    s1 = apply_event(s0, "decision")

    assert (s0.step, s1.step) == (0, 1)
    with pytest.raises(ValidationError):
        s0.step = 5  # frozen: only apply_event may change state


def test_step_budget_stops_the_run():
    s = RunState(thread_id="t21", user_id="user_a", message_id="e021")
    for _ in range(MAX_STEPS_PER_MESSAGE):
        s = apply_event(s, "decision")
    assert s.error is None

    s = apply_event(s, "decision")  # decision number 11
    assert s.step == MAX_STEPS_PER_MESSAGE
    assert s.error["type"] == "budget_exhausted"
    with pytest.raises(ValueError, match="already stopped"):
        apply_event(s, "decision")


def test_only_one_retry_per_tool_call():
    s = RunState(thread_id="t21", user_id="user_a", message_id="e021")
    s = apply_event(s, "retry")
    assert s.retries == 1 and s.error is None

    s = apply_event(s, "retry")
    assert s.error["type"] == "retry_exhausted"


def test_memory_rejects_sub_category_under_ads():
    with pytest.raises(ValidationError, match="cannot have sub-categories"):
        MailboxMemory(user_id="user_a", categories=[
            Category(id=ADS_ID, name="פרסומות"),
            Category(id="s1", name="מבצעים", parent_id=ADS_ID),
        ])


def test_proposal_decision_fields_are_optional_and_consistent(tmp_path):
    from src.state import Proposal
    p = Proposal(id="p1", action="propose_sub", message_ids=["e001"], target_id="c", name="x")
    assert p.approval_id is None and p.decided_at is None          # old files still load

    done = p.model_copy(update={"status": "approved", "approval_id": "a1",
                                "decided_at": "2026-11-30T17:40:00+02:00"})
    memory = MailboxMemory(user_id="user_a", proposals=[Proposal.model_validate(done.model_dump())])
    save_memory(memory, tmp_path)
    assert load_memory("user_a", tmp_path).proposals[0].approval_id == "a1"

    with pytest.raises(ValueError):          # approval id on a pending proposal
        Proposal(id="p2", action="propose_sub", message_ids=["e001"], target_id="c",
                 name="x", approval_id="a2")
    with pytest.raises(ValueError):          # approval id on a rejected proposal
        Proposal(id="p3", action="propose_sub", message_ids=["e001"], target_id="c",
                 name="x", status="rejected", approval_id="a3")


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------
def _event(**kw) -> TimelineEvent:
    data = dict(event_id="t_hw3", course="Data Structures", type="submission",
                title="HW3", date="2026-12-15", sources=["e014"])
    data.update(kw)
    return TimelineEvent(**data)


def _timeline_proposal(**kw) -> Proposal:
    change = TimelineChange(action="update", event_id="t_hw3", course="Data Structures",
                            type="submission", title="HW3", date="2026-12-20",
                            sources=["e014", "e019"])
    data = dict(id="p_t1", action="change_manual", message_ids=["e019"], target_id="t_hw3",
                tool="update_timeline", timeline=change)
    data.update(kw)
    return Proposal(**data)


def test_timeline_saved_and_loaded(tmp_path):
    a = _memory_of_user_a().model_copy(update={"timeline": [
        _event(manual=True, updated_at="2026-12-01T15:00:00+02:00"),
        _event(event_id="t_final", type="exam", title="Final exam", date="2027-02-10"),
    ]})
    a = MailboxMemory.model_validate(a.model_dump())   # run the validators
    save_memory(a, tmp_path)

    loaded = load_memory("user_a", tmp_path)
    assert loaded == a
    assert loaded.find_event("data structures", "submission", " HW3 ").event_id == "t_hw3"
    assert loaded.find_event("Data Structures", "exam", "HW3") is None


def test_timeline_of_user_a_not_visible_to_user_b(tmp_path):
    a = MailboxMemory(user_id="user_a", timeline=[_event()])
    save_memory(a, tmp_path)

    b = load_memory("user_b", tmp_path)
    assert b.timeline == []
    b = MailboxMemory(user_id="user_b", timeline=[_event(event_id="t_b1", date="2026-12-31")])
    save_memory(b, tmp_path)

    assert [e.date for e in load_memory("user_a", tmp_path).timeline] == ["2026-12-15"]
    assert [e.event_id for e in load_memory("user_b", tmp_path).timeline] == ["t_b1"]


def test_old_memory_file_without_timeline_still_loads(tmp_path):
    # a file saved before the timeline existed: no "timeline", proposals without "tool"
    (tmp_path / "user_a.json").write_text(
        '{"user_id": "user_a", "categories": [{"id": "ads", "name": "פרסומות", "parent_id": null}],'
        ' "assignments": {}, "proposals": [{"id": "p1", "action": "propose_sub",'
        ' "message_ids": ["e001"], "target_id": "ads_x", "name": "x", "status": "rejected",'
        ' "approval_id": null, "decided_at": null}]}', encoding="utf-8")
    m = load_memory("user_a", tmp_path)
    assert m.timeline == []
    assert m.proposals[0].tool == "update_categories" and m.proposals[0].timeline is None


@pytest.mark.parametrize("bad", [
    {"type": "meeting"},            # only submission | exam
    {"date": "15.12.2026"},         # not ISO
    {"date": "20261215"},           # ISO without dashes is rejected too
    {"date": "2026-02-30"},         # not a real day
    {"sources": []},                # at least one source
    {"sources": ["e1", "e1"]},
    {"title": "  "},
    {"event_id": "hw3"},            # must start with t_
    {"updated_at": "yesterday"},
])
def test_invalid_timeline_event_is_rejected(bad):
    with pytest.raises(ValidationError):
        _event(**bad)


def test_memory_rejects_same_event_twice():
    with pytest.raises(ValidationError, match="same course"):
        MailboxMemory(user_id="user_a", timeline=[_event(), _event(event_id="t_x", title="hw3 ")])
    with pytest.raises(ValidationError, match="duplicate event_id"):
        MailboxMemory(user_id="user_a", timeline=[_event(), _event(title="HW4")])
    # same course + type, other title = another event (several deadlines in one course)
    MailboxMemory(user_id="user_a", timeline=[_event(), _event(event_id="t_hw4", title="HW4")])


def test_new_event_id_is_unique_and_valid():
    ids = {new_event_id() for _ in range(100)}
    assert len(ids) == 100
    _event(event_id=ids.pop())


def test_timeline_proposal_saved_and_loaded(tmp_path):
    m = MailboxMemory(user_id="user_a", timeline=[_event(manual=True)],
                      proposals=[_timeline_proposal()])
    save_memory(m, tmp_path)

    p = load_memory("user_a", tmp_path).proposals[0]
    assert p.tool == "update_timeline"
    assert p.timeline.date == "2026-12-20" and p.timeline.event_id == "t_hw3"
    # approval metadata (approval_id, decided_at) works the same for timeline proposals
    done = Proposal.model_validate({**p.model_dump(), "status": "approved", "approval_id": "a1",
                                    "decided_at": "2026-12-01T16:00:00+02:00"})
    assert done.timeline == p.timeline


@pytest.mark.parametrize("bad", [
    {"timeline": None},                                   # timeline tool without a change
    {"tool": "update_categories"},                        # category proposal with a timeline
    {"target_id": "t_other"},                             # target_id != event_id
    {"action": "propose_sub"},
    {"name": "x"},
])
def test_invalid_timeline_proposal_is_rejected(bad):
    with pytest.raises(ValidationError):
        _timeline_proposal(**bad)


def test_timeline_change_rules():
    with pytest.raises(ValidationError, match="event_id is required"):
        TimelineChange(action="update", course="c", type="exam", title="t",
                       date="2026-12-20", sources=["e1"])
    TimelineChange(action="create", course="c", type="exam", title="t",
                   date="2026-12-20", sources=["e1"])      # create: event_id made by code later


def test_pending_timeline_proposal_needs_existing_event():
    with pytest.raises(ValidationError, match="unknown event"):
        MailboxMemory(user_id="user_a", proposals=[_timeline_proposal()])
