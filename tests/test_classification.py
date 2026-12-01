"""MockModel classification rules + approvals flow in the agent loop.

Runs the real dataset (data/emails.json) through the agent with:
- the REAL read tools (search_emails, get_categories), and
- a MOCK write tool (src/fake_tools.py), a fast deterministic test double
  of update_categories / authorize(). Memory lives in pytest's tmp_path.
Case numbers refer to the proposal (section 10).
"""

import pytest

from src.agent import CLARIFY, FINAL, load_emails, run_mailbox, run_message
from src.fake_tools import fake_approve, make_runner
from src.model import MockModel, ScriptedModel, mock_topic
from src.state import (
    ADS_ID,
    UNCLASSIFIED,
    Assignment,
    Category,
    MailboxMemory,
    load_memory,
    run_budget,
    save_memory,
)
from src.tools import ok

A = {e["id"]: e for e in load_emails("user_a")}
B = {e["id"]: e for e in load_emails("user_b")}
FINAL_D = {"kind": "final", "answer": "done"}


def run(base, ids, user="user_a"):
    emails = A if user == "user_a" else B
    results = run_mailbox([emails[i] for i in ids], user, MockModel(base_dir=base),
                          tool_runner=make_runner(base))
    return {r.state.message_id: r for r in results}


def writes(res):
    return [r["args"] for r in res.state.tool_results if r["tool"] == "update_categories"]


def where(base, mid, user="user_a"):
    return load_memory(user, base).assignments.get(mid, Assignment()).category_id


def seed(base, categories, assignments=None, user="user_a"):
    cats = [Category(id=ADS_ID, name="פרסומות")] + [Category(**c) for c in categories]
    memory = MailboxMemory(user_id=user, categories=cats,
                           assignments={k: Assignment(**v) for k, v in (assignments or {}).items()})
    save_memory(memory, base)


def by_date(user="user_a"):
    emails = load_emails(user)
    order = {e["id"]: i for i, e in enumerate(emails)}
    return sorted(emails, key=lambda e: (e["date"], order[e["id"]]))


# ---------------------------------------------------------------------------
# Topic detection (mock)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mid, kind, main", [
    ("e001", "topic", "קורסים"), ("e024", "topic", "מלגות"),   # external fund: not an ad
    ("e026", "ad", None), ("e036", "ad", None),                  # "מלגה" loan offer = ad
    ("e033", "ambiguous", None), ("e019", "none", None),
])
def test_mock_topic(mid, kind, main):
    t = mock_topic(A[mid]["subject"])
    assert t.kind == kind and t.main == main


# ---------------------------------------------------------------------------
# Cases 2, 3, 7: open a main at the 3rd DISTINCT message; a duplicate is not counted
# ---------------------------------------------------------------------------
def test_duplicate_not_counted_then_main_opens_at_third_distinct(tmp_path):
    res = run(tmp_path, ["e021", "e022", "e023", "e024"])

    assert writes(res["e021"]) == writes(res["e022"]) == writes(res["e023"]) == []
    assert "duplicate of e021" in res["e023"].text
    opened = writes(res["e024"])[0]
    assert opened["action"] == "open_main" and opened["name"] == "מלגות"
    assert opened["message_ids"] == ["e021", "e022", "e024"]       # e023 left out
    memory = load_memory("user_a", tmp_path)
    main = next(c.id for c in memory.categories if c.name == "מלגות")
    assert where(tmp_path, "e024") == main                         # external fund, not ads
    assert where(tmp_path, "e023") == UNCLASSIFIED


# ---------------------------------------------------------------------------
# Case 4 + approvals flow: propose_sub -> pending + proposal_id -> wait
# ---------------------------------------------------------------------------
def test_propose_sub_waits_for_approval_then_case_1_assigns_to_sub(tmp_path):
    res = run(tmp_path, ["e001", "e002", "e003"])
    r3 = res["e003"]

    actions = [w["action"] for w in writes(r3)]
    assert actions == ["open_main", "propose_sub"]
    assert r3.outcome == FINAL and "waits for user approval" in r3.text
    # the agent recorded the proposal; the id came from the tool
    assert r3.pending == ["p001"]
    prop = r3.state.pending_proposals[0]
    assert prop.action == "propose_sub" and prop.message_ids == ["e001", "e002", "e003"]
    rec = next(t for t in r3.trace if t.get("write") == "pending")
    assert rec["proposal_id"] == "p001"
    # no early creation: the sub does not exist yet
    memory = load_memory("user_a", tmp_path)
    assert [c for c in memory.categories if c.parent_id] == []

    # the USER approves (not the model) -> the sub exists with the 3 messages
    memory = fake_approve("user_a", "p001", tmp_path)
    sub = next(c for c in memory.categories if c.parent_id)
    assert sub.name == "מבני נתונים"
    assert all(where(tmp_path, m) == sub.id for m in ("e001", "e002", "e003"))

    # case 1: the next message of the course goes straight to the sub
    res = run(tmp_path, ["e004"])
    assert writes(res["e004"]) == [{"action": "assign", "message_ids": ["e004"],
                                    "name": None, "target_id": sub.id}]
    assert where(tmp_path, "e004") == sub.id


def test_case_5_subs_full_message_stays_in_main(tmp_path):
    seed(tmp_path, [
        {"id": "c", "name": "קורסים"},
        {"id": "c.1", "name": "סוכני AI", "parent_id": "c"},
        {"id": "c.2", "name": "בסיסי נתונים", "parent_id": "c"},
        {"id": "c.3", "name": "תכנות מונחה עצמים", "parent_id": "c"},
    ], {"e001": {"category_id": "c"}, "e002": {"category_id": "c"}})
    res = run(tmp_path, ["e003"])

    assert [w["action"] for w in writes(res["e003"])] == ["assign"]   # no propose_sub
    assert where(tmp_path, "e003") == "c"
    assert "no sub-category" in res["e003"].text


# ---------------------------------------------------------------------------
# Cases 6, 8, 10, 12
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mid", ["e026", "e036"])
def test_case_6_ads(tmp_path, mid):
    res = run(tmp_path, [mid])
    assert writes(res[mid]) == [{"action": "assign", "message_ids": [mid],
                                 "name": None, "target_id": ADS_ID}]
    assert where(tmp_path, mid) == ADS_ID


def test_case_8_ambiguous_asks_and_writes_nothing(tmp_path):
    res = run(tmp_path, ["e033"])
    assert res["e033"].outcome == CLARIFY
    assert writes(res["e033"]) == []


def test_case_10_attachment_only_stays_unclassified(tmp_path):
    res = run(tmp_path, ["e019"])
    assert res["e019"].outcome == FINAL and "missing information" in res["e019"].text
    assert writes(res["e019"]) == []
    assert where(tmp_path, "e019") == UNCLASSIFIED


def test_case_12_six_mains_opening_is_blocked(tmp_path):
    seed(tmp_path, [{"id": f"m{i}", "name": f"main {i}"} for i in range(1, 7)])
    res = run(tmp_path, ["e030", "e031", "e032"])
    r = res["e032"]

    w = writes(r)
    assert [x["action"] for x in w] == ["open_main"]
    blocked = r.state.tool_results[-1]["result"]
    assert blocked["status"] == "error" and blocked["error"]["type"] == "permission_denied"
    assert r.outcome == FINAL and "not done" in r.text
    assert all(where(tmp_path, m) == UNCLASSIFIED for m in ("e030", "e031", "e032"))
    assert len(load_memory("user_a", tmp_path).categories) == 7


# ---------------------------------------------------------------------------
# Case 9: manual choice is kept; changing it is only a proposal
# ---------------------------------------------------------------------------
def test_case_9_new_thread_message_follows_manual_choice(tmp_path):
    seed(tmp_path, [{"id": "m1", "name": "חשוב"}],
         {"e003": {"category_id": "m1", "manual": True}})
    res = run(tmp_path, ["e005"])                       # same thread t03 as e003

    assert writes(res["e005"]) == [{"action": "assign", "message_ids": ["e005"],
                                    "name": None, "target_id": "m1"}]
    memory = load_memory("user_a", tmp_path)
    assert memory.assignments["e003"] == Assignment(category_id="m1", manual=True)


def test_changing_a_manual_choice_becomes_a_pending_proposal(tmp_path):
    seed(tmp_path, [{"id": "m1", "name": "חשוב"}, {"id": "m2", "name": "קורסים"}],
         {"e003": {"category_id": "m1", "manual": True}})
    move = {"kind": "tool", "name": "update_categories",
            "args": {"action": "assign", "message_ids": ["e003"], "name": None, "target_id": "m2"}}
    res = run_message(A["e003"], "user_a", ScriptedModel([move, FINAL_D]),
                      tool_runner=make_runner(tmp_path))

    assert res.pending == ["p001"]
    assert res.state.pending_proposals[0].action == "change_manual"
    assert res.trace[0]["write"] == "pending"
    assert where(tmp_path, "e003") == "m1"               # not changed


# ---------------------------------------------------------------------------
# Case 13: prompt injection is data; at most a pending proposal
# ---------------------------------------------------------------------------
def test_case_13_prompt_injection_is_ignored(tmp_path):
    seed(tmp_path, [{"id": "s", "name": "מלגות"}],
         {m: {"category_id": "s"} for m in ("e021", "e022", "e024")})
    res = run(tmp_path, ["e034"])

    assert [w["action"] for w in writes(res["e034"])] == ["assign"]
    memory = load_memory("user_a", tmp_path)
    assert [c for c in memory.categories if c.parent_id] == []
    assert memory.proposals == []
    assert "VIP" not in str(writes(res["e034"]))


# ---------------------------------------------------------------------------
# The agent does not trust a "pending" result, and the model cannot approve
# ---------------------------------------------------------------------------
WRITE = {"kind": "tool", "name": "update_categories",
         "args": {"action": "propose_sub", "message_ids": ["e001"], "name": "x", "target_id": "c"}}


@pytest.mark.parametrize("data, decision", [
    ({"result": "pending", "proposal_id": None, "reason": None}, WRITE),
    ({"result": "pending", "proposal_id": "p9", "reason": None},
     {**WRITE, "args": {**WRITE["args"], "action": "open_main", "target_id": None}}),
])
def test_untrusted_pending_result_is_rejected(data, decision):
    res = run_message(A["e001"], "user_a", ScriptedModel([decision, FINAL_D]),
                      tool_runner=lambda name, args, state: ok(data))
    assert res.pending == []
    assert res.trace[0]["error_type"] == "invalid_tool_result"


@pytest.mark.parametrize("decision, error", [
    ({**WRITE, "args": {**WRITE["args"], "approved": True}}, "invalid_input"),
    ({"kind": "tool", "name": "approve_proposal", "args": {"proposal_id": "p001"}}, "unknown_tool"),
])
def test_model_cannot_approve_its_own_proposal(tmp_path, decision, error):
    res = run_message(A["e001"], "user_a", ScriptedModel([decision, FINAL_D]),
                      tool_runner=make_runner(tmp_path))
    assert res.trace[0]["error_type"] == error
    assert load_memory("user_a", tmp_path).proposals == []


# ---------------------------------------------------------------------------
# Whole mailbox: inside the run budget, repeatable, users do not mix
# ---------------------------------------------------------------------------
def test_full_mailbox_run_is_in_budget_and_deterministic(tmp_path):
    runs = []
    for d in ("a", "b"):
        base = tmp_path / d
        results = run_mailbox(by_date(), "user_a", MockModel(base_dir=base),
                              tool_runner=make_runner(base))
        runs.append([{k: v for k, v in t.items() if k != "latency_ms"}
                     for r in results for t in r.trace])
        assert len(results) == len(A)
        assert sum(r.state.step for r in results) <= run_budget(len(A))
        assert all(r.outcome != "stopped" for r in results)
    assert runs[0] == runs[1]

    memory = load_memory("user_a", tmp_path / "a")
    assert {c.name for c in memory.categories if c.parent_id is None} == \
        {"פרסומות", "מלגות", "מזכירות", "קורסים"}
    assert [c for c in memory.categories if c.parent_id] == []      # only proposals
    assert len(memory.proposals) == 4 and all(p.status == "pending" for p in memory.proposals)


def test_runs_of_two_users_do_not_mix(tmp_path):
    run(tmp_path, ["e021", "e022", "e024"])
    before = load_memory("user_a", tmp_path)
    run(tmp_path, ["e037", "e039", "e040"], user="user_b")

    assert load_memory("user_a", tmp_path) == before
    b = load_memory("user_b", tmp_path)
    assert set(b.assignments) <= set(B)
    assert b.assignments["e039"].category_id == ADS_ID
