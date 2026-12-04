"""Integration tests: agent loop + REAL run_tool + permission policy for the
timeline tools.

The model is a ScriptedModel (fixed decisions, no API key), but everything
after the decision is real: input validation, the permission gate, saving to
mailbox memory and the approval flow. Each test uses its own tmp_path memory.

Data (data/emails.json, mailbox user_a, course "מבני נתונים"):
- e003 (2026-11-22): exam on 20.01.2027
- e005 (2026-11-25): the exam moved to 25.01.2027
"""

import pytest

from src.agent import FINAL, load_emails, run_message
from src.model import ScriptedModel
from src.permissions import approve_proposal
from src.state import MailboxMemory, TimelineEvent, load_memory, new_event_id, save_memory
from src import tools

COURSE = "מבני נתונים"
TITLE = "Final exam"
FINAL_D = {"kind": "final", "answer": "done"}


@pytest.fixture(scope="module")
def emails():
    return {e["id"]: e for e in load_emails("user_a")}


def _real_runner(tmp_path):
    def runner(name, args, state):
        return tools.run_tool(name, args, state, base_dir=tmp_path)
    return runner


def _check(date_text, source_id):
    return {"kind": "tool", "name": "check_timeline", "args": {
        "course": COURSE, "type": "exam", "title": TITLE,
        "date_text": date_text, "source_id": source_id}}


def _write(action, date, sources, event_id=None):
    return {"kind": "tool", "name": "update_timeline", "args": {
        "action": action, "event_id": event_id, "course": COURSE, "type": "exam",
        "title": TITLE, "date": date, "sources": sources}}


def _seed_event(tmp_path, *, manual):
    """Memory that already has the exam from e003 (20.01.2027)."""
    event = TimelineEvent(event_id=new_event_id(), course=COURSE, type="exam",
                          title=TITLE, date="2027-01-20", sources=["e003"],
                          manual=manual, updated_at=None)
    save_memory(MailboxMemory(user_id="user_a", timeline=[event]), tmp_path)
    return event.event_id


def test_new_exam_date_from_source_is_saved(tmp_path, emails):
    model = ScriptedModel([_check("20.01.2027", "e003"),
                           _write("create", "2027-01-20", ["e003"]), FINAL_D])
    res = run_message(emails["e003"], "user_a", model, tool_runner=_real_runner(tmp_path))

    assert res.outcome == FINAL
    check, write = res.trace[0], res.trace[1]
    assert check["observation"] == {"events": [], "parsed_date": "2027-01-20",
                                    "date_in_source": True}
    assert write["status"] == "ok" and write["write"] == "done"
    assert res.state.pending_proposals == []

    [event] = load_memory("user_a", tmp_path).timeline
    assert (event.course, event.type, event.title) == (COURSE, "exam", TITLE)
    assert event.date == "2027-01-20" and event.sources == ["e003"]
    assert event.manual is False and event.event_id.startswith("t_")


def test_newer_email_updates_an_automatic_event(tmp_path, emails):
    event_id = _seed_event(tmp_path, manual=False)
    model = ScriptedModel([_check("25.01.2027", "e005"),
                           _write("update", "2027-01-25", ["e005"], event_id), FINAL_D])
    res = run_message(emails["e005"], "user_a", model, tool_runner=_real_runner(tmp_path))

    assert res.outcome == FINAL
    assert res.trace[0]["observation"]["events"] == [event_id]
    assert res.trace[1]["write"] == "done"

    [event] = load_memory("user_a", tmp_path).timeline
    assert event.date == "2027-01-25"
    assert event.sources == ["e003", "e005"]          # old evidence is kept, by email date


def test_date_change_of_manual_event_waits_for_approval(tmp_path, emails):
    event_id = _seed_event(tmp_path, manual=True)
    model = ScriptedModel([_check("25.01.2027", "e005"),
                           _write("update", "2027-01-25", ["e005"], event_id), FINAL_D])
    res = run_message(emails["e005"], "user_a", model, tool_runner=_real_runner(tmp_path))

    # pending: recorded in the run and in memory, but the event is NOT changed
    assert res.outcome == FINAL
    step = res.trace[1]
    assert step["write"] == "pending" and step["proposal_id"].startswith("p_")
    [p] = res.state.pending_proposals
    assert p.id == step["proposal_id"] and p.tool == "update_timeline"
    assert p.target_id == event_id and p.timeline.date == "2027-01-25"

    memory = load_memory("user_a", tmp_path)
    assert memory.timeline[0].date == "2027-01-20"
    assert [x.id for x in memory.proposals if x.status == "pending"] == [p.id]

    # only the user approves (code path the CLI uses); then the date changes
    memory, approval_id = approve_proposal(p.id, res.state, memory)
    assert approval_id.startswith("a_")
    assert memory.timeline[0].date == "2027-01-25"
    assert memory.timeline[0].manual is True          # still under the user's control


def test_date_not_in_source_is_denied_and_nothing_saved(tmp_path, emails):
    # e003 says 20.01.2027; the model asks for another date
    model = ScriptedModel([_check("27.01.2027", "e003"),
                           _write("create", "2027-01-27", ["e003"]), FINAL_D])
    res = run_message(emails["e003"], "user_a", model, tool_runner=_real_runner(tmp_path))

    assert res.trace[0]["observation"]["date_in_source"] is False
    write = res.trace[1]
    assert write["status"] == "error" and write["error_type"] == "permission_denied"
    assert "does not appear" in write["error_message"]
    assert res.outcome == FINAL                         # a denial does not stop the run
    assert load_memory("user_a", tmp_path).timeline == []


def test_case_15_exam_without_date_adds_no_event(tmp_path, emails):
    # e004 talks about the exam material but gives no date. Even if the model
    # guesses a date, the gate denies it; the user gets a report, no event.
    report = "e004: exam detected, no date in the email; no event added"
    model = ScriptedModel([
        {"kind": "tool", "name": "check_timeline", "args": {
            "course": COURSE, "type": "exam", "title": TITLE, "source_id": "e004"}},
        _write("create", "2027-01-20", ["e004"]),
        {"kind": "final", "answer": report}])
    res = run_message(emails["e004"], "user_a", model, tool_runner=_real_runner(tmp_path))

    assert res.trace[0]["observation"] == {"events": [], "parsed_date": None,
                                           "date_in_source": None}
    write = res.trace[1]
    assert write["status"] == "error" and write["error_type"] == "permission_denied"
    assert res.outcome == FINAL and res.text == report
    assert load_memory("user_a", tmp_path).timeline == []


def test_case_16_invitation_is_not_added_to_the_timeline(tmp_path):
    # e038 (user_b) is an invitation to a ceremony: not a submission or exam.
    email = next(e for e in load_emails("user_b") if e["id"] == "e038")
    model = ScriptedModel([
        {"kind": "tool", "name": "update_timeline", "args": {
            "action": "create", "course": "מדעי המחשב", "type": "meeting",
            "title": "Graduation ceremony", "date": "2027-01-10", "sources": ["e038"]}},
        {"kind": "final", "answer": "e038: invitation, out of scope; not added"}])
    res = run_message(email, "user_b", model, tool_runner=_real_runner(tmp_path))

    write = res.trace[0]
    assert write["status"] == "error" and write["error_type"] == "invalid_input"
    assert res.outcome == FINAL
    assert load_memory("user_b", tmp_path).timeline == []
