"""The graph trace files can be generated and show each required path."""

import json

from src.make_graph_traces import PATHS, write_all


def test_trace_files_for_every_path(tmp_path):
    write_all(tmp_path)
    traces = {}
    for name in PATHS:
        lines = [json.loads(l) for l in
                 (tmp_path / f"m2_{name}.jsonl").read_text(encoding="utf-8").splitlines()]
        assert lines and all(l["path"] == name for l in lines)
        assert (tmp_path / f"m2_{name}.md").read_text(encoding="utf-8").startswith("# Graph trace")
        traces[name] = [t for l in lines for t in l.get("trace", [])]

    assert "FINISH_RUN:DONE" in traces["success"]
    clarify = (tmp_path / "m2_clarification.jsonl").read_text(encoding="utf-8")
    assert '"event": "INTERRUPT"' in clarify and "ASK_USER:USER_REPLIED" in traces["clarification"]
    assert '"next": ["ask_user"]' in clarify
    assert "RUN_TOOL:RETRY(attempt 2, ok)" in traces["transient"]
    assert "RUN_TOOL:TOOL_FAILED" in traces["transient"]
    assert "DECIDE:BUDGET_EXHAUSTED" in traces["step_budget"]
    assert "STOPPED_RUN_BUDGET:STOPPED_RUN_BUDGET" in traces["step_budget"]
    timeline_md = (tmp_path / "m2_timeline.md").read_text(encoding="utf-8")
    assert "(check_timeline)" in timeline_md and "(update_timeline, done)" in timeline_md
    assert "2027-01-25 (sources: e003, e005)" in timeline_md
    threads = [json.loads(l)["thread_id"] for l in
               (tmp_path / "m2_threads.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {"user_a:conv", "user_b:conv"} <= set(threads)
