"""The four required paths of the graph, plus checkpointer behaviour.

(a) success           - existing data, the email is handled (MockModel, real tools)
(b) missing info      - clarification: interrupt, nothing written, resume continues
(c) transient failure - retry then success, or a controlled stop of one email
(d) step budget       - 10 decisions per email, 5 x N + 10 per run
Plus: stop & resume on the same thread_id (also from a new graph object),
two separate threads (user_a / user_b), the full transitions table, the
recursion_limit safety net and a full user_a run that matches the M1 loop.

All runs use a temporary memory directory, the MockModel or ScriptedModel,
no key and no network.
"""

import re
from collections import Counter

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from src import tools
from src.agent import load_emails, run_mailbox
from src.graph import (
    AFTER_DECIDE,
    AFTER_NEXT,
    AFTER_TOOL,
    EDGES,
    build_graph,
    paused_question,
    resume_run,
    run_config,
    start_run,
)
from src.graph_state import (
    OUTCOME_CLARIFIED,
    OUTCOME_DONE,
    OUTCOME_STOPPED,
    STATUS_DONE,
    STATUS_STOPPED_RUN_BUDGET,
    new_run,
)
from src.make_traces import by_arrival
from src.model import MockModel, ScriptedModel
from src.state import UNCLASSIFIED, load_memory
from src.tools import run_tool

ALL_EMAILS = load_emails("user_a") + load_emails("user_b")
READ_FOREVER = {"kind": "tool", "name": "get_categories", "args": {}}


def _runner(base_dir):
    def runner(name, args, state):
        return run_tool(name, args, state, base_dir=base_dir)
    return runner


def _graph(base_dir, model=None, checkpointer=None):
    return build_graph(ALL_EMAILS, model or MockModel(base_dir=base_dir),
                       tool_runner=_runner(base_dir), checkpointer=checkpointer)


def _inbox_until(user_id, last_id):
    ids = [e["id"] for e in by_arrival(user_id)]
    return ids[: ids.index(last_id) + 1]


def _outcome(out, email_id):
    return next(o for o in out["outcomes"] if o["email_id"] == email_id)


def _email_trace(out, email_id):
    """The trace items of one email: from its NEXT_EMAIL:EMAIL_READY up to
    its ...:EMAIL_DONE (the end-of-run items are not part of the email)."""
    items, current = [], None
    order = iter(out["inbox"])
    for item in out["trace"]:
        if item == "NEXT_EMAIL:EMAIL_READY":
            current = next(order)
        if current == email_id:
            items.append(item)
        if item.endswith(":EMAIL_DONE"):
            current = None
    return items


# ---------------------------------------------------------------------------
# (a) success
# ---------------------------------------------------------------------------
def test_success_path_e003_opens_main_and_proposes_sub(tmp_path):
    inbox = _inbox_until("user_a", "e003")
    inbox.remove("e033")   # e033 needs a clarification; covered by path (b)
    out, _ = start_run(_graph(tmp_path), new_run("user_a", inbox, run_id="ok"))

    assert out["status"] == STATUS_DONE
    e003 = _outcome(out, "e003")
    assert e003["outcome"] == OUTCOME_DONE and len(e003["pending"]) == 1
    assert _email_trace(out, "e003") == [
        "NEXT_EMAIL:EMAIL_READY",
        "DECIDE:TOOL_CALL", "RUN_TOOL:TOOL_DONE",   # get_categories
        "DECIDE:TOOL_CALL", "RUN_TOOL:TOOL_DONE",   # search_emails
        "DECIDE:TOOL_CALL", "RUN_TOOL:TOOL_DONE",   # update_categories open_main
        "DECIDE:TOOL_CALL", "RUN_TOOL:TOOL_DONE",   # get_categories
        "DECIDE:TOOL_CALL", "RUN_TOOL:TOOL_DONE",   # update_categories propose_sub
        "DECIDE:FINAL", "FINISH_EMAIL:EMAIL_DONE",
    ]
    memory = load_memory("user_a", tmp_path)
    courses = next(c for c in memory.categories if c.name == "קורסים")
    assert {m: a.category_id for m, a in memory.assignments.items()
            if m in ("e001", "e002", "e003")} == dict.fromkeys(("e001", "e002", "e003"), courses.id)
    # the sub-category was only proposed: nothing created without approval
    assert not [c for c in memory.categories if c.parent_id is not None]
    assert [p.status for p in memory.proposals] == ["pending"]
    assert [p.name for p in memory.proposals] == ["מבני נתונים"]     # no duplicate proposal
    assert [c.name for c in memory.categories].count("קורסים") == 1  # no duplicate main


# ---------------------------------------------------------------------------
# (b) missing info -> interrupt -> resume
# ---------------------------------------------------------------------------
def test_missing_info_pauses_with_interrupt_and_writes_nothing(tmp_path):
    graph = _graph(tmp_path)
    inbox = _inbox_until("user_a", "e033")
    out, config = start_run(graph, new_run("user_a", inbox, run_id="ask"))

    assert paused_question(out) == {
        "email_id": "e033",
        "question": "e033 fits קורסים and מלגות equally. Which category should it go to?"}
    snapshot = graph.get_state(config)
    assert snapshot.next == ("ask_user",)
    assert snapshot.values["trace"][-1] == "DECIDE:CLARIFY"
    assert all(o["email_id"] != "e033" for o in snapshot.values["outcomes"])
    steps_at_pause = snapshot.values["step"]
    done_before = snapshot.values["outcomes"]
    # nothing was written for e033 before the user answered
    before = load_memory("user_a", tmp_path)
    assert before.assignments.get("e033") is None or \
        before.assignments["e033"].category_id == UNCLASSIFIED

    final = resume_run(graph, config, "מלגות")

    assert final["status"] == STATUS_DONE
    e033 = _outcome(final, "e033")
    assert e033["outcome"] == OUTCOME_CLARIFIED
    assert final["replies"] == ["מלגות"]
    trace = _email_trace(final, "e033")
    assert trace[trace.index("DECIDE:CLARIFY") + 1] == "ASK_USER:USER_REPLIED"
    assert trace.count("DECIDE:CLARIFY") == 1                  # asked once, not again
    assert e033["steps"] > steps_at_pause                      # budget not reset on resume
    assert final["outcomes"][:len(done_before)] == done_before  # run not restarted
    assert final["trace"].count("NEXT_EMAIL:EMAIL_READY") == len(inbox)
    answers = [r for r in final["tool_results"] if r["tool"] == "ask_user"]
    assert [a["result"]["data"]["answer"] for a in answers] == ["מלגות"]  # in the context
    # the decision after the reply used it: e033 is now in מלגות
    after = load_memory("user_a", tmp_path)
    scholarships = next(c for c in after.categories if c.name == "מלגות")
    assert after.assignments["e033"].category_id == scholarships.id


def test_reply_that_names_no_category_changes_nothing(tmp_path):
    graph = _graph(tmp_path)
    out, config = start_run(graph, new_run("user_a", _inbox_until("user_a", "e033"),
                                           run_id="ask2"))
    assert paused_question(out)["email_id"] == "e033"
    final = resume_run(graph, config, "not sure")
    e033 = _outcome(final, "e033")
    assert e033["outcome"] == OUTCOME_CLARIFIED and "stays in unclassified" in e033["text"]
    memory = load_memory("user_a", tmp_path)
    assert memory.assignments.get("e033") is None or \
        memory.assignments["e033"].category_id == UNCLASSIFIED


def test_stopped_run_resumes_from_a_new_graph_object(tmp_path):
    saver = InMemorySaver()
    inbox = _inbox_until("user_a", "e033") + ["e003"]
    out, config = start_run(_graph(tmp_path, checkpointer=saver),
                            new_run("user_a", inbox, run_id="restart"))
    assert paused_question(out) is not None

    # a new graph (e.g. after a restart) with the same checkpointer and thread_id
    graph2 = _graph(tmp_path, checkpointer=saver)
    assert graph2.get_state(config).next == ("ask_user",)
    final = resume_run(graph2, config, "מלגות")
    assert final["status"] == STATUS_DONE
    assert [o["email_id"] for o in final["outcomes"]] == inbox
    history = list(graph2.get_state_history(config))
    assert any(s.next == ("ask_user",) for s in history)


# ---------------------------------------------------------------------------
# (c) transient failure
# ---------------------------------------------------------------------------
FAULTS = {   # (tool, n-th call in the run) -> how many executions time out
    ("get_categories", 1): 1,      # read: timeout, retry ok
    ("update_categories", 1): 1,   # write: timeout, state check, retry ok
    ("update_categories", 2): 2,   # write: timeout twice -> tool_failed
}


def test_transient_failures_retry_or_stop_one_email(tmp_path, monkeypatch):
    calls: Counter = Counter()
    fails_left = {"n": 0}
    real_execute = tools._execute_with_timeout

    def execute(name, args, state, base_dir):
        if fails_left["n"] > 0:
            fails_left["n"] -= 1
            return tools.err("timeout", "Injected timeout (test).", retryable=True)
        return real_execute(name, args, state, base_dir)

    def runner(name, args, state):
        calls[name] += 1
        fails_left["n"] = FAULTS.get((name, calls[name]), 0)
        return run_tool(name, args, state, base_dir=tmp_path)

    monkeypatch.setattr(tools, "_execute_with_timeout", execute)
    graph = build_graph(ALL_EMAILS, MockModel(base_dir=tmp_path), tool_runner=runner)
    inbox = [e["id"] for e in by_arrival("user_a")[:8]]
    out, _ = start_run(graph, new_run("user_a", inbox, run_id="faults"))

    assert out["status"] == STATUS_DONE
    # read retry -> success, visible in the trace
    assert _email_trace(out, "e021")[1:4] == [
        "DECIDE:TOOL_CALL", "RUN_TOOL:ATTEMPT_FAILED(timeout)", "RUN_TOOL:RETRY(attempt 2, ok)"]
    # write: timeout -> state check -> retry ok
    e024 = _email_trace(out, "e024")
    assert any(i.startswith("RUN_TOOL:STATE_CHECK(") for i in e024)
    assert "RUN_TOOL:RETRY(attempt 2, ok)" in e024
    assert _outcome(out, "e024")["outcome"] == OUTCOME_DONE
    # write fails twice -> this email stops, no change, the next one goes on
    e026 = _outcome(out, "e026")
    assert e026["outcome"] == OUTCOME_STOPPED and e026["reason"] == "tool_failed"
    assert e026["text"].endswith("no change made")
    assert "RUN_TOOL:TOOL_FAILED" in _email_trace(out, "e026")
    assert _email_trace(out, "e026")[-1] == "EMAIL_STOPPED:EMAIL_DONE"
    assert any(i.startswith("RUN_TOOL:STATE_CHECK(") for i in _email_trace(out, "e026"))
    assert _outcome(out, "e021")["steps"] == 3     # the retry is not a model decision
    after = inbox[inbox.index("e026") + 1:]
    assert [o["email_id"] for o in out["outcomes"]][-len(after):] == after
    memory = load_memory("user_a", tmp_path)
    assert memory.assignments.get("e026") is None or \
        memory.assignments["e026"].category_id == UNCLASSIFIED
    scholarships = [c for c in memory.categories if c.name == "מלגות"]
    assert len(scholarships) == 1                  # the recovered write applied once
    members = {m for m, a in memory.assignments.items() if a.category_id == scholarships[0].id}
    assert members == {"e021", "e022", "e024"}     # duplicate e023 not counted


# ---------------------------------------------------------------------------
# (d) step budget
# ---------------------------------------------------------------------------
def _assert_no_write(base_dir):
    memory = load_memory("user_a", base_dir)
    assert [c.name for c in memory.categories] == ["פרסומות"]
    assert not memory.assignments and not memory.proposals and not memory.timeline


def test_email_budget_stops_after_ten_decisions(tmp_path):
    model = ScriptedModel([READ_FOREVER])
    inbox = ["e001", "e002"]
    out, _ = start_run(_graph(tmp_path, model), new_run("user_a", inbox, run_id="budget"))

    assert out["status"] == STATUS_DONE   # each email stops; the run itself ends normally
    for email_id in inbox:
        o = _outcome(out, email_id)
        assert o["outcome"] == OUTCOME_STOPPED and o["reason"] == "budget_exhausted"
        assert o["steps"] == 10
        trace = _email_trace(out, email_id)
        assert trace.count("DECIDE:TOOL_CALL") == 10
        assert trace[-2:] == ["DECIDE:BUDGET_EXHAUSTED", "EMAIL_STOPPED:EMAIL_DONE"]
    assert out["run_steps"] == 20 and model.calls == 20
    _assert_no_write(tmp_path)


def test_run_budget_stops_in_the_middle_of_an_email(tmp_path):
    model = ScriptedModel([READ_FOREVER])
    inbox = ["e001", "e002", "e003"]                      # budget 5 x 3 + 10 = 25
    out, _ = start_run(_graph(tmp_path, model), new_run("user_a", inbox, run_id="runbudget"))

    assert out["status"] == STATUS_STOPPED_RUN_BUDGET and out["run_steps"] == 25
    last = _outcome(out, inbox[2])
    assert last["reason"] == "run_budget_exhausted" and last["steps"] == 5
    assert out["trace"][-2:] == ["DECIDE:RUN_BUDGET_EXHAUSTED",
                                 "STOPPED_RUN_BUDGET:STOPPED_RUN_BUDGET"]
    assert model.calls == 25                              # no 26th decision
    _assert_no_write(tmp_path)


def test_run_budget_used_up_between_emails_leaves_the_rest_untouched(tmp_path):
    model = ScriptedModel([READ_FOREVER])
    inbox = [e["id"] for e in by_arrival("user_a")[:4]]   # budget 30 = 3 x 10
    out, _ = start_run(_graph(tmp_path, model), new_run("user_a", inbox, run_id="between"))

    assert out["status"] == STATUS_STOPPED_RUN_BUDGET
    assert [o["email_id"] for o in out["outcomes"]] == inbox[:3]
    assert out["trace"][-2:] == ["NEXT_EMAIL:RUN_BUDGET_EXHAUSTED",
                                 "STOPPED_RUN_BUDGET:STOPPED_RUN_BUDGET"]


def test_recursion_limit_is_only_a_safety_net(tmp_path):
    graph = _graph(tmp_path, ScriptedModel([READ_FOREVER]))
    state = new_run("user_a", [by_arrival("user_a")[0]["id"]], run_id="rl")
    config = {**run_config(state), "recursion_limit": 6}
    with pytest.raises(GraphRecursionError):
        graph.invoke(state, config)


# ---------------------------------------------------------------------------
# Threads and transitions
# ---------------------------------------------------------------------------
def test_two_threads_do_not_mix(tmp_path):
    graph = _graph(tmp_path)
    out_a, cfg_a = start_run(graph, new_run("user_a", _inbox_until("user_a", "e033"),
                                            run_id="t1"))
    inbox_b = [e["id"] for e in by_arrival("user_b")]
    out_b, cfg_b = start_run(graph, new_run("user_b", inbox_b, run_id="t1"))

    assert cfg_a["configurable"]["thread_id"] != cfg_b["configurable"]["thread_id"]
    assert paused_question(out_a) is not None and out_b["status"] == STATUS_DONE
    assert graph.get_state(cfg_a).next == ("ask_user",)     # user_a still waits
    assert {o["email_id"] for o in out_b["outcomes"]} == set(inbox_b)
    resume_run(graph, cfg_a, "מלגות")
    a, b = graph.get_state(cfg_a).values, graph.get_state(cfg_b).values
    assert set(a["inbox"]).isdisjoint(b["inbox"])
    assert {o["email_id"] for o in a["outcomes"]} == set(a["inbox"])
    assert b["outcomes"] == out_b["outcomes"]               # unchanged by user_a's resume
    assert load_memory("user_a", tmp_path).user_id == "user_a"
    assert not set(load_memory("user_b", tmp_path).assignments) & set(a["inbox"])


TRANSITIONS = {   # (node, event) -> next node: the whole control flow in one table
    ("next_email", "EMAIL_READY"): "decide",
    ("next_email", "RUN_DONE"): "finish_run",
    ("next_email", "RUN_BUDGET_EXHAUSTED"): "stopped_run_budget",
    ("decide", "TOOL_CALL"): "run_tool",
    ("decide", "INVALID_DECISION"): "decide",
    ("decide", "FINAL"): "finish_email",
    ("decide", "CLARIFY"): "ask_user",
    ("decide", "BUDGET_EXHAUSTED"): "email_stopped",
    ("decide", "MODEL_ERROR"): "email_stopped",
    ("decide", "RUN_BUDGET_EXHAUSTED"): "stopped_run_budget",
    ("run_tool", "TOOL_DONE"): "decide",
    ("run_tool", "TOOL_FAILED"): "email_stopped",
    ("ask_user", "USER_REPLIED"): "decide",
    ("finish_email", "EMAIL_DONE"): "next_email",
    ("email_stopped", "EMAIL_DONE"): "next_email",
}


def test_path_maps_match_the_transitions_table():
    built = {("next_email", e): n for e, n in AFTER_NEXT.items()}
    built |= {("decide", e): n for e, n in AFTER_DECIDE.items()}
    built |= {("run_tool", e): n for e, n in AFTER_TOOL.items()}
    fixed = {a: b for a, b in EDGES}
    built[("ask_user", "USER_REPLIED")] = fixed["ask_user"]
    built[("finish_email", "EMAIL_DONE")] = fixed["finish_email"]
    built[("email_stopped", "EMAIL_DONE")] = fixed["email_stopped"]
    assert built == TRANSITIONS


# ---------------------------------------------------------------------------
# Regression: the graph does what the M1 loop did
# ---------------------------------------------------------------------------
_IDS = re.compile(r"\b[pc]_[0-9a-f]{32}\b")


def test_full_user_a_run_matches_the_m1_loop(tmp_path):
    emails = by_arrival("user_a")
    m1_dir, graph_dir = tmp_path / "m1", tmp_path / "graph"
    m1 = run_mailbox(emails, "user_a", MockModel(base_dir=m1_dir),
                     tool_runner=_runner(m1_dir))

    graph = _graph(graph_dir)
    out, config = start_run(graph, new_run("user_a", [e["id"] for e in emails], run_id="all"))
    assert paused_question(out)["email_id"] == "e033"
    out = resume_run(graph, config, "")      # no answer: e033 stays unclassified, as in M1

    assert out["status"] == STATUS_DONE
    assert [o["email_id"] for o in out["outcomes"]] == [r.state.message_id for r in m1]
    for r, o in zip(m1, out["outcomes"]):
        if r.state.message_id == "e033":     # M1 stopped at the question
            assert r.outcome == "clarify" and o["outcome"] == OUTCOME_CLARIFIED
            continue
        assert o["outcome"] == {"final": OUTCOME_DONE, "stopped": OUTCOME_STOPPED}[r.outcome]
        assert o["steps"] == r.state.step
        if r.outcome == "final":
            assert _IDS.sub("<id>", o["text"]) == _IDS.sub("<id>", r.text)
        assert len(o["pending"]) == len(r.pending)
    m1_mem, graph_mem = load_memory("user_a", m1_dir), load_memory("user_a", graph_dir)
    names = lambda mem: {c.id: c.name for c in mem.categories}  # noqa: E731
    where = lambda mem: {m: names(mem).get(a.category_id, a.category_id)  # noqa: E731
                         for m, a in mem.assignments.items()}
    assert where(graph_mem) == where(m1_mem)
    assert sorted(p.name for p in graph_mem.proposals) == sorted(p.name for p in m1_mem.proposals)
