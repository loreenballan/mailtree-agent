"""The trace script (src/make_traces.py) writes one JSON line per decision
(real tools, memory in tmp_path)."""

import json

from src import tools
from src.agent import save_trace
from src.make_traces import normal_run, summary, transient_run, transient_summary
from src.state import load_memory


def test_normal_run_trace_has_every_decision(tmp_path):
    results = normal_run("user_a", tmp_path / "mem", "real")
    path = save_trace(results, tmp_path / "normal_run.jsonl")
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]

    assert len(lines) == sum(r.state.step for r in results)       # one line per decision
    assert {l["decision"] for l in lines} <= {"executed", "rejected", "final", "clarify", "stopped"}
    searches = [l for l in lines if l.get("tool") == "search_emails"]
    assert searches and all("found" in l["observation"] for l in searches)
    pending = [l for l in lines if l.get("write") == "pending"]
    assert pending and all(l["proposal_id"].startswith("p_") for l in pending)

    text = summary(results, "user_a", tmp_path / "mem", "real")
    assert "decisions: 142" in text and "Pending proposals" in text


def test_transient_run_trace_shows_retry_and_stop(tmp_path):
    results = transient_run("user_a", tmp_path / "mem")
    by_id = {r.state.message_id: r for r in results}
    retried = [t for r in results for t in r.trace if len(t.get("attempts", [])) > 1]

    # read timeout -> retry ok; write timeout -> state check -> retry ok
    assert retried[0]["tool"] == "get_categories" and retried[0]["status"] == "ok"
    assert retried[1]["tool"] == "update_categories" and retried[1]["status"] == "ok"
    assert {"state_check": "get_categories", "applied": False} in retried[1]["attempts"]

    # write times out twice -> the message stops, nothing written
    stopped = [r for r in results if r.outcome == "stopped"]
    assert len(stopped) == 1 and stopped[0].state.error["type"] == "tool_failed"
    mid = stopped[0].state.message_id
    assert mid not in load_memory("user_a", tmp_path / "mem").assignments
    assert by_id[mid].trace[-2]["error_type"] == "tool_failed"
    assert by_id[mid].trace[-1]["decision"] == "stopped"
    assert "no change made" in by_id[mid].trace[-1]["message"]

    # the next messages are processed as usual, the injected fault is removed
    assert results[-1].outcome == "final"
    assert tools._execute_with_timeout.__name__ == "_execute_with_timeout"

    text = transient_summary(results, "user_a", tmp_path / "mem")
    assert "no change made" in text
