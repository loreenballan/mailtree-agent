"""Write the graph trace files of docs/traces/ (milestone 2, component 4).

One file pair per path (m2_<path>.jsonl + m2_<path>.md):
  success        e001, e002, e003: e003 opens a main category and proposes a
                 sub-category (pending, waits for the user)
  clarification  e033 fits two categories: the run pauses with interrupt(),
                 nothing is written, then Command(resume=...) continues it
  transient      the first 8 emails with injected timeouts (as in M1): retry
                 then success, and one email that stops after a failed retry
  step_budget    a model that never finishes: 10 decisions per email, then
                 the run budget (5 x N + 10) stops the run
  timeline       the two timeline tools through the graph (scripted decisions):
                 e003 creates the exam event, e005 moves its date
  threads        two separate conversations (user_a, user_b) in one
                 checkpointer; user_a is paused and resumed from a new graph
                 object while user_b runs

Each .jsonl line is one stream update (stream_mode="updates"): the node, the
event, the trace items it added and a short summary of the state changes.
Every run starts from an EMPTY memory in a temporary directory, so the files
are reproducible except for generated ids. MockModel / ScriptedModel, no key.

Run:  python -m src.make_graph_traces
"""

from __future__ import annotations

import argparse
import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from src import tools
from src.agent import load_emails
from src.graph import build_graph, run_config
from src.graph_state import new_run
from src.make_traces import by_arrival
from src.model import MockModel, ScriptedModel
from src.state import load_memory
from src.tools import run_tool

TRACES_DIR = Path(__file__).resolve().parent.parent / "docs" / "traces"
ALL_EMAILS = load_emails("user_a") + load_emails("user_b")
READ_FOREVER = {"kind": "tool", "name": "get_categories", "args": {}}
FAULTS = {   # (tool, n-th call in the run) -> how many executions time out
    ("get_categories", 1): 1,      # read: timeout, retry ok
    ("update_categories", 1): 1,   # write: timeout, state check, retry ok
    ("update_categories", 2): 2,   # write: timeout twice -> tool_failed
}


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------
def _tool_summary(item: dict[str, Any]) -> dict[str, Any]:
    result = item["result"]
    summary: dict[str, Any] = {"tool": item["tool"], "status": result["status"]}
    if item.get("args"):
        summary["args"] = item["args"]
    if result["status"] == "error":
        summary["error"] = result["error"]["type"]
    elif item["tool"] == "ask_user":
        summary["answer"] = result["data"]["answer"]
    else:
        data = result.get("data") or {}
        if "result" in data:
            summary["write"] = data["result"]
    if len(result.get("attempts", [])) > 1:
        summary["attempts"] = result["attempts"]
    return summary


def _changes(update: dict[str, Any]) -> dict[str, Any]:
    """Short, readable summary of one node's state update."""
    changes: dict[str, Any] = {}
    for key, value in update.items():
        if key in ("trace", "event"):
            continue
        if key in ("tool_results", "replies") and value is None:
            changes[key] = "reset"
        elif key == "tool_results":
            changes[key] = [_tool_summary(i) for i in value]
        elif key == "pending_proposals":
            changes[key] = [{"id": p["id"], "action": p["action"], "name": p.get("name"),
                             "email_id": p["email_id"]} for p in value]
        else:
            changes[key] = value
    return changes


class Recorder:
    def __init__(self, path_name: str):
        self.path_name = path_name
        self.lines: list[dict[str, Any]] = []

    def stream(self, graph, graph_input, config) -> None:
        thread_id = config["configurable"]["thread_id"]
        paused = None
        for chunk in graph.stream(graph_input, config, stream_mode="updates"):
            for node, update in chunk.items():
                if node == "__interrupt__":
                    paused = {"path": self.path_name, "thread_id": thread_id,
                              "node": node, "event": "INTERRUPT", "value": update[0].value}
                    self.lines.append(paused)
                    continue
                self.lines.append({"path": self.path_name, "thread_id": thread_id,
                                   "node": node, "event": update["event"],
                                   "trace": update["trace"], "changes": _changes(update)})
        if paused is not None:   # read after the stream: the checkpoint is saved by then
            paused["next"] = list(graph.get_state(config).next)

    def note(self, thread_id: str, text: str, **fields: Any) -> None:
        self.lines.append({"path": self.path_name, "thread_id": thread_id,
                           "node": "(note)", "event": text, **fields})

    def write_jsonl(self, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"m2_{self.path_name}.jsonl"
        with path.open("w", encoding="utf-8") as f:
            for i, line in enumerate(self.lines, 1):
                f.write(json.dumps({"seq": i, **line}, ensure_ascii=False) + "\n")
        return path


def _runner(base_dir: Path):
    def runner(name, args, state):
        return run_tool(name, args, state, base_dir=base_dir)
    return runner


def _graph(base_dir: Path, model=None, checkpointer=None, runner=None):
    return build_graph(ALL_EMAILS, model or MockModel(base_dir=base_dir),
                       tool_runner=runner or _runner(base_dir), checkpointer=checkpointer)


def _ids(user_id: str, n: int | None = None) -> list[str]:
    return [e["id"] for e in by_arrival(user_id)][:n]


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def _md(title: str, setup: str, rec: Recorder, finals: list[dict[str, Any]],
        extra: list[str]) -> str:
    lines = [f"# Graph trace – {title}", "",
             "Generated by `python -m src.make_graph_traces`. " + setup, "",
             f"Full stream (one line per node update): `m2_{rec.path_name}.jsonl`.", "",
             "## Node sequence", "", "```text"]
    for line in rec.lines:
        if line["node"] == "__interrupt__":
            lines.append(f"[{line['thread_id']}] -- INTERRUPT {line['value']} next={line['next']}")
        elif line["node"] == "(note)":
            lines.append(f"[{line['thread_id']}] -- {line['event']}")
        else:
            items = [f"[{line['thread_id']}] {t}" for t in line["trace"]]
            tools_run = line["changes"].get("tool_results")
            if line["node"] == "run_tool" and isinstance(tools_run, list):
                t = tools_run[-1]
                items[-1] += f"   ({t['tool']}" + (f", {t['write']}" if "write" in t else "") \
                    + (f", {t['error']}" if "error" in t else "") + ")"
            lines += items
    lines += ["```", ""]
    for final in finals:
        lines += [f"## Outcomes – thread `{final['thread_id']}` (status {final['status']}, "
                  f"{final['run_steps']}/{final['run_budget']} decisions)", "",
                  "| Email | Outcome | Steps | Text |", "|---|---|---|---|"]
        lines += [f"| {o['email_id']} | {o['outcome']} | {o['steps']} | {o['text']} |"
                  for o in final["outcomes"]]
        lines.append("")
    return "\n".join(lines + extra) + "\n"


def _final(graph, config) -> dict[str, Any]:
    values = graph.get_state(config).values
    return {"thread_id": config["configurable"]["thread_id"], **values}


def _tree(user_id: str, base_dir: Path) -> list[str]:
    memory = load_memory(user_id, base_dir)
    names = {c.id: c.name for c in memory.categories}
    lines = [f"Memory of `{user_id}` after the run:", ""]
    for c in memory.categories:
        members = sorted(m for m, a in memory.assignments.items() if a.category_id == c.id)
        parent = f" (under {names[c.parent_id]})" if c.parent_id else ""
        lines.append(f"- {c.name}{parent}: {', '.join(members) or '–'}")
    lines += [f"- proposal {p.action} “{p.name}”: {p.status}" for p in memory.proposals]
    return lines + [""]


# ---------------------------------------------------------------------------
# The paths
# ---------------------------------------------------------------------------
def success(base_dir: Path) -> tuple[Recorder, str]:
    rec = Recorder("success")
    graph = _graph(base_dir)
    state = new_run("user_a", ["e001", "e002", "e003"], run_id="success")
    config = run_config(state)
    rec.stream(graph, state, config)
    md = _md("success (existing data)",
             "MockModel, real tools, empty memory. Inbox: e001, e002, e003.",
             rec, [_final(graph, config)], _tree("user_a", base_dir))
    return rec, md


def clarification(base_dir: Path) -> tuple[Recorder, str]:
    rec = Recorder("clarification")
    graph = _graph(base_dir)
    state = new_run("user_a", ["e033"], run_id="clarify")
    config = run_config(state)
    rec.stream(graph, state, config)
    paused = load_memory("user_a", base_dir).assignments.get("e033")
    rec.note(config["configurable"]["thread_id"],
             "paused: e033 in memory = "
             f"{paused.category_id if paused else 'no assignment'} (nothing written)")
    rec.stream(graph, Command(resume="מלגות"), config)
    md = _md("missing information → interrupt → resume",
             "MockModel, real tools, empty memory. Inbox: e033 (fits קורסים and מלגות). "
             "The run pauses in `ask_user`; it is resumed on the same thread with "
             "`Command(resume=\"מלגות\")`.",
             rec, [_final(graph, config)], _tree("user_a", base_dir))
    return rec, md


def transient(base_dir: Path) -> tuple[Recorder, str]:
    rec = Recorder("transient")
    calls: Counter[str] = Counter()
    fails_left = {"n": 0}
    real_execute = tools._execute_with_timeout

    def execute(name, args, state, base):
        if fails_left["n"] > 0:
            fails_left["n"] -= 1
            return tools.err("timeout", "Injected timeout (trace demo).", retryable=True)
        return real_execute(name, args, state, base)

    def runner(name, args, state):
        calls[name] += 1
        fails_left["n"] = FAULTS.get((name, calls[name]), 0)
        return run_tool(name, args, state, base_dir=base_dir)

    tools._execute_with_timeout = execute
    try:
        graph = _graph(base_dir, runner=runner)
        state = new_run("user_a", _ids("user_a", 8), run_id="transient")
        config = run_config(state)
        rec.stream(graph, state, config)
    finally:
        tools._execute_with_timeout = real_execute
    md = _md("transient failure (retry / controlled stop)",
             "MockModel, real tools; only the low-level execution of some calls is "
             "replaced by an injected timeout: 1st `get_categories` once, 1st "
             "`update_categories` once, 2nd `update_categories` twice. Inbox: the first 8 "
             "emails of user_a. Retries happen inside run_tool and appear as "
             "`RUN_TOOL:ATTEMPT_FAILED` / `STATE_CHECK` / `RETRY` items.",
             rec, [_final(graph, config)], _tree("user_a", base_dir))
    return rec, md


def step_budget(base_dir: Path) -> tuple[Recorder, str]:
    rec = Recorder("step_budget")
    finals = []
    for run_id, inbox in (("email-budget", ["e001"]), ("run-budget", ["e001", "e002", "e003"])):
        graph = _graph(base_dir, model=ScriptedModel([READ_FOREVER]))
        state = new_run("user_a", inbox, run_id=run_id)
        config = run_config(state)
        rec.stream(graph, state, config)
        finals.append(_final(graph, config))
    md = _md("step budget exhausted",
             "ScriptedModel that calls `get_categories` forever, real tools. Run 1: one "
             "email (e001) → 10 decisions → `DECIDE:BUDGET_EXHAUSTED`. Run 2: e001, e002, e003, run "
             "budget 5 × 3 + 10 = 25 → the third email is stopped by the run budget.",
             rec, finals, [])
    return rec, md


def timeline(base_dir: Path) -> tuple[Recorder, str]:
    rec = Recorder("timeline")
    course, title = "מבני נתונים", "Final exam"

    def check(date_text, source_id):
        return {"kind": "tool", "name": "check_timeline", "args": {
            "course": course, "type": "exam", "title": title,
            "date_text": date_text, "source_id": source_id}}

    def write(action, date, sources, event_id=None):
        return {"kind": "tool", "name": "update_timeline", "args": {
            "action": action, "event_id": event_id, "course": course, "type": "exam",
            "title": title, "date": date, "sources": sources}}

    def update_found(state, email):   # the event id comes from check_timeline (code)
        found = [r for r in state.tool_results if r["tool"] == "check_timeline"][-1]
        return write("update", "2027-01-25", ["e005"],
                     found["result"]["data"]["events"][0]["event_id"])

    model = ScriptedModel([
        check("20.01.2027", "e003"), write("create", "2027-01-20", ["e003"]),
        {"kind": "final", "answer": "e003: exam on 20.01.2027 added to the timeline"},
        check("25.01.2027", "e005"), update_found,
        {"kind": "final", "answer": "e005: exam moved to 25.01.2027"},
    ])
    graph = _graph(base_dir, model=model)
    state = new_run("user_a", ["e003", "e005"], run_id="timeline")
    config = run_config(state)
    rec.stream(graph, state, config)
    memory = load_memory("user_a", base_dir)
    extra = ["Timeline of `user_a` after the run:", ""]
    extra += [f"- {e.course} – {e.type} “{e.title}”: {e.date} (sources: {', '.join(e.sources)})"
              for e in memory.timeline]
    md = _md("timeline tools through the graph",
             "ScriptedModel (MockModel has no timeline rules), real tools and permission "
             "gate, empty memory. Inbox: e003 (exam on 20.01.2027), e005 (the exam moved "
             "to 25.01.2027). The update uses the event id returned by `check_timeline`.",
             rec, [_final(graph, config)], extra + [""])
    return rec, md


def threads(base_dir: Path) -> tuple[Recorder, str]:
    rec = Recorder("threads")
    saver = InMemorySaver()
    graph = _graph(base_dir, checkpointer=saver)
    state_a = new_run("user_a", ["e033", "e003"], run_id="conv")
    state_b = new_run("user_b", _ids("user_b"), run_id="conv")
    cfg_a, cfg_b = run_config(state_a), run_config(state_b)
    rec.stream(graph, state_a, cfg_a)                 # user_a pauses at e033
    rec.stream(graph, state_b, cfg_b)                 # user_b runs to the end
    graph2 = _graph(base_dir, checkpointer=saver)     # "restart": new graph object
    rec.note(cfg_a["configurable"]["thread_id"],
             "new graph object, same checkpointer: next = "
             f"{list(graph2.get_state(cfg_a).next)}")
    rec.stream(graph2, Command(resume="מלגות"), cfg_a)
    md = _md("checkpointer: stop & resume and two separate conversations",
             "MockModel, real tools, one InMemorySaver. Thread `user_a:conv` (e033, e003) "
             "pauses at e033; thread `user_b:conv` (all user_b emails) runs meanwhile; "
             "then user_a is resumed from a NEW graph object with the same checkpointer.",
             rec, [_final(graph2, cfg_a), _final(graph2, cfg_b)],
             _tree("user_a", base_dir) + _tree("user_b", base_dir))
    return rec, md


PATHS = {"success": success, "clarification": clarification, "transient": transient,
         "step_budget": step_budget, "timeline": timeline, "threads": threads}


def write_all(out_dir: Path = TRACES_DIR) -> list[Path]:
    written = []
    for name, make in PATHS.items():
        with tempfile.TemporaryDirectory() as tmp:
            rec, md = make(Path(tmp))
        written.append(rec.write_jsonl(out_dir))
        md_path = out_dir / f"m2_{name}.md"
        md_path.write_text(md, encoding="utf-8")
        written.append(md_path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=TRACES_DIR)
    args = parser.parse_args()
    for path in write_all(args.out):
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
