"""The two timeline tools (check_timeline, update_timeline) through the graph.

MockModel has no timeline rules, so the decisions are scripted (ScriptedModel);
everything after a decision is real: the graph, run_tool, input validation,
the permission gate, memory and the approval flow. Case 14 of data/labels.json:
e003 sets the exam date (20.01.2027), e005 moves it (25.01.2027).
"""

from src.agent import load_emails
from src.graph import build_graph, start_run
from src.graph_state import OUTCOME_DONE, STATUS_DONE, new_run
from src.model import ScriptedModel
from src.state import MailboxMemory, TimelineEvent, load_memory, new_event_id, save_memory
from src.tools import run_tool

COURSE, TITLE = "מבני נתונים", "Final exam"


def _check(date_text, source_id):
    return {"kind": "tool", "name": "check_timeline", "args": {
        "course": COURSE, "type": "exam", "title": TITLE,
        "date_text": date_text, "source_id": source_id}}


def _write(action, date, sources, event_id=None):
    return {"kind": "tool", "name": "update_timeline", "args": {
        "action": action, "event_id": event_id, "course": COURSE, "type": "exam",
        "title": TITLE, "date": date, "sources": sources}}


def _update_found_event(date, sources):
    """Update the event that check_timeline returned (the id comes from code)."""
    def decide(state, email):
        found = [r for r in state.tool_results if r["tool"] == "check_timeline"][-1]
        event_id = found["result"]["data"]["events"][0]["event_id"]
        return _write("update", date, sources, event_id)
    return decide


def _final(text):
    return {"kind": "final", "answer": text}


def _run(tmp_path, inbox, decisions, run_id):
    def runner(name, args, state):
        return run_tool(name, args, state, base_dir=tmp_path)
    graph = build_graph(load_emails("user_a"), ScriptedModel(decisions), tool_runner=runner)
    out, _ = start_run(graph, new_run("user_a", inbox, run_id=run_id))
    return out


def _tools(out):
    return [(r["tool"], r["result"]["status"]) for r in out["tool_results"]]


def test_timeline_tools_create_then_update_through_the_graph(tmp_path):
    out = _run(tmp_path, ["e003", "e005"], [
        _check("20.01.2027", "e003"), _write("create", "2027-01-20", ["e003"]),
        _final("e003: exam on 20.01.2027 added"),
        _check("25.01.2027", "e005"), _update_found_event("2027-01-25", ["e005"]),
        _final("e005: exam moved to 25.01.2027"),
    ], run_id="timeline")

    assert out["status"] == STATUS_DONE
    assert [o["outcome"] for o in out["outcomes"]] == [OUTCOME_DONE, OUTCOME_DONE]
    assert out["trace"].count("RUN_TOOL:TOOL_DONE") == 4
    assert _tools(out) == [("check_timeline", "ok"), ("update_timeline", "ok")]   # e005
    assert out["tool_results"][1]["result"]["data"]["result"] == "done"
    [event] = load_memory("user_a", tmp_path).timeline
    assert (event.course, event.type, event.title) == (COURSE, "exam", TITLE)
    assert event.date == "2027-01-25" and event.sources == ["e003", "e005"]   # one event, updated
    found_before_update = out["tool_results"][0]["result"]["data"]["events"][0]["event_id"]
    assert event.event_id == found_before_update          # the update kept the event's identity


def test_timeline_date_not_in_source_is_denied_through_the_graph(tmp_path):
    out = _run(tmp_path, ["e003"], [
        _check("27.01.2027", "e003"), _write("create", "2027-01-27", ["e003"]),
        _final("e003: date not confirmed; no event added"),
    ], run_id="denied")

    check, write = out["tool_results"]
    assert check["result"]["data"]["date_in_source"] is False
    assert write["result"]["error"]["type"] == "permission_denied"
    # a denial is data for the model, not a tool failure: the email ends normally
    assert "RUN_TOOL:TOOL_FAILED" not in out["trace"]
    assert out["outcomes"][0]["outcome"] == OUTCOME_DONE
    assert load_memory("user_a", tmp_path).timeline == []


def test_manual_event_change_waits_for_approval_through_the_graph(tmp_path):
    event = TimelineEvent(event_id=new_event_id(), course=COURSE, type="exam",
                          title=TITLE, date="2027-01-20", sources=["e003"], manual=True)
    save_memory(MailboxMemory(user_id="user_a", timeline=[event]), tmp_path)
    out = _run(tmp_path, ["e005"], [
        _check("25.01.2027", "e005"), _update_found_event("2027-01-25", ["e005"]),
        _final("e005: date change waits for approval"),
    ], run_id="manual")

    assert out["tool_results"][1]["result"]["data"]["result"] == "pending"
    [proposal] = out["pending_proposals"]
    assert proposal["tool"] == "update_timeline" and proposal["email_id"] == "e005"
    assert proposal["target_id"] == event.event_id
    assert out["outcomes"][0]["pending"] == [proposal["id"]]
    memory = load_memory("user_a", tmp_path)
    assert memory.timeline[0].date == "2027-01-20"          # not changed without the user
    assert [p.id for p in memory.proposals if p.status == "pending"] == [proposal["id"]]
