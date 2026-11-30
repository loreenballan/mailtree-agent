"""The trace script (src/make_traces.py) writes one JSON line per decision
(real tools, memory in tmp_path)."""

import json

from src.agent import save_trace
from src.make_traces import normal_run, summary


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
