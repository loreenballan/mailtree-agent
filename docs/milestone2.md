# MailTree AI – Milestone 2: LangGraph orchestration

**Loreen Ballan · Hadeel Zoabi** · AI Agents, Semester A 2026/27 · the graded commit ID is given in the course submission.

The Milestone 1 agent loop now runs as a LangGraph `StateGraph` (`src/graph.py`, state in `src/graph_state.py`). Everything else is the tested Milestone 1 code: the five tools and `run_tool` (validation, 10 s timeout, one retry, write state check), the permission gate `authorize()`, `MailboxMemory`, and the models (MockModel by default, ScriptedModel in tests, optional Gemini). Only two small additions were made to the models: the MockModel uses the user's answer to a clarification, and ScriptedModel accepts a function as a decision (for an id that only a tool result gives). The graph calls them through one adapter, `to_run_state()`. The Milestone 1 loop (`src/agent.py`) stays in the repo for the comparison in section 6.

## 1. Graph

```mermaid
flowchart TD
  START([START]) --> next_email
  next_email -- EMAIL_READY --> decide
  next_email -- RUN_DONE --> finish_run
  next_email -- RUN_BUDGET_EXHAUSTED --> stopped_run_budget
  decide -- TOOL_CALL --> run_tool
  decide -- INVALID_DECISION --> decide
  decide -- FINAL --> finish_email
  decide -- CLARIFY --> ask_user
  decide -- BUDGET_EXHAUSTED / MODEL_ERROR --> email_stopped
  decide -- RUN_BUDGET_EXHAUSTED --> stopped_run_budget
  run_tool -- TOOL_DONE --> decide
  run_tool -- TOOL_FAILED --> email_stopped
  ask_user -- USER_REPLIED --> decide
  finish_email -- EMAIL_DONE --> next_email
  email_stopped -- EMAIL_DONE --> next_email
  finish_run --> END([END])
  stopped_run_budget --> END
```

| Node | Role | Events it writes |
|---|---|---|
| `next_email` | takes the next email of the inbox, resets the per-email fields | `EMAIL_READY`, `RUN_DONE`, `RUN_BUDGET_EXHAUSTED` |
| `decide` | model node: checks both budgets first, then one model decision, validated by `parse_decision` | `TOOL_CALL`, `FINAL`, `CLARIFY`, `INVALID_DECISION`, `BUDGET_EXHAUSTED`, `RUN_BUDGET_EXHAUSTED`, `MODEL_ERROR` |
| `run_tool` | tool node: allowlist, `run_tool` + `authorize()` for all five tools, pending proposals | `TOOL_DONE` (also denied / invalid / pending results, which go back to the model), `TOOL_FAILED` |
| `ask_user` | `interrupt({"email_id", "question"})`; the answer is stored as a result the model sees | `USER_REPLIED` |
| `finish_email` / `email_stopped` | record the outcome of the email (done, clarified, or stopped with the reason and what really happened: "no change made", or the earlier writes of the email that are kept) | `EMAIL_DONE` |
| `finish_run` / `stopped_run_budget` | terminal nodes, set the run status | `DONE`, `STOPPED_RUN_BUDGET` |

Each node writes one event; `route_by_event()` reads it and the path maps `AFTER_NEXT`, `AFTER_DECIDE`, `AFTER_TOOL` choose the next node (`add_conditional_edges`). `decide → run_tool → decide` is the model–tools loop. The `@traced` decorator appends `"NODE:EVENT"` to the trace.

## 2. State

`GraphState` is a `TypedDict` of plain JSON-like values, so the checkpointer can save it after every step and during an interrupt.

| Fields | Update rule | Why |
|---|---|---|
| `user_id`, `run_id`, `inbox`, `run_budget` | set once by `new_run()` | `user_id` comes from the session, never from the model |
| `cursor`, `email_id`, `step`, `run_steps`, `decision`, `question`, `event`, `status` | overwritten | current position, budgets and routing |
| `tool_results`, `replies` | reducer `append_or_reset`: append new items; `None` empties the list | they belong to one email: they grow inside the email and are reset by `next_email` |
| `pending_proposals`, `outcomes`, `trace` | reducer `operator.add` | they grow over the whole run |

Nodes return partial updates, and for reducer fields only the new items. Long-term memory (category tree, assignments, proposals, timeline) stays in `MailboxMemory`, one JSON file per user; the checkpointer holds only the state of one run.

## 3. Control flow, budgets and termination

- **Step budget (policy):** at most 10 model decisions per email and 5 × N + 10 per run of N emails. `decide` checks both **before** calling the model; an email that uses its 10 decisions ends in `email_stopped` and the run continues; when the run budget is used up the run ends in `stopped_run_budget` and the remaining emails are not touched.
- **Termination:** every email ends in `finish_email` or `email_stopped`; the run ends in `finish_run` (inbox done) or `stopped_run_budget`. `recursion_limit` (`run_config`: 2 × run budget + 2 × N + 10) is only LangGraph's safety net.
- **Errors:** an invalid decision goes back to the model as an error result and counts as a decision; an unknown tool is rejected, never executed; a model failure stops the email (`model_error`).
- **Retry:** stays inside `run_tool` (one retry after a transient error; for a write only after a saved-state check). Every attempt is copied to the tool result and shown in the trace as `RUN_TOOL:ATTEMPT_FAILED(…)`, `RUN_TOOL:STATE_CHECK(…)`, `RUN_TOOL:RETRY(…)`. Retries are not model decisions.
- **Approval:** as in Milestone 1, a write that needs approval returns `pending` with a proposal id; the email finishes, and the user approves or rejects later in the CLI. The model cannot approve.

## 4. The four paths

All paths have automated tests in `tests/test_graph_paths.py` (mock or scripted model, temporary memory, no key) and a trace in `docs/traces/` (`python -m src.make_graph_traces`; `.md` = node sequence and outcomes, `.jsonl` = one line per node update with the state changes, `stream_mode="updates"`).

| Path | Data | What happens | Trace |
|---|---|---|---|
| (a) Success | e001, e002, e003 (`user_a`) | e001–e002 wait (1/3, 2/3); e003: `get_categories → search_emails → open_main “קורסים” → get_categories → propose_sub “מבני נתונים”` (pending) → `FINAL`. No sub-category without approval | `m2_success` |
| (b) Missing information | e033 (fits קורסים and מלגות) | `DECIDE:CLARIFY` → `ask_user` calls `interrupt()`: the run stops, `get_state(config).next == ("ask_user",)`, nothing is written. `Command(resume="מלגות")` on the same thread continues: the model uses the answer and e033 is assigned to מלגות. One question, the budget is not reset, earlier work is kept | `m2_clarification` |
| (c) Transient failure | first 8 `user_a` emails, injected timeouts | read: timeout → retry ok; write: timeout → state check → retry ok (the main is created once); a write that fails twice → `TOOL_FAILED` → `email_stopped`, e026 unchanged, the next emails continue | `m2_transient` |
| (d) Step budget | ScriptedModel that never finishes | e001: 10 decisions → `DECIDE:BUDGET_EXHAUSTED` → `email_stopped`; e001–e003: 10 + 10 + 5 = 25 decisions → `DECIDE:RUN_BUDGET_EXHAUSTED` → `stopped_run_budget`. No write | `m2_step_budget` |

**All five tools run through the graph.** The paths above use the three classification tools; the two timeline tools are shown in `tests/test_graph_timeline.py` and the trace `m2_timeline` (ScriptedModel, because MockModel has no timeline rules; tools and gate are real): e003 creates the exam event (20.01.2027) with `check_timeline` + `update_timeline`, e005 moves it to 25.01.2027 using the event id returned by `check_timeline`; a date that is not in the source is denied, and changing a manual event waits for the user's approval.

The tests also check the full transitions table against the path maps, the `recursion_limit` safety net, and a full `user_a` run (36 emails) that gives the same outcomes, steps and memory as the Milestone 1 loop.

## 5. Checkpointer and threads

`build_graph()` compiles with an `InMemorySaver`. One run is one thread, `thread_id = "<user_id>:<run_id>"`. A paused run is resumed with `Command(resume=answer)` on the same `thread_id` (`resume_run()`); `ask_user` has no side effect before `interrupt()`, because the node runs again from its start after the resume. Shown in `m2_threads` and tested: thread `user_a:conv` pauses at e033, thread `user_b:conv` runs to the end meanwhile, then `user_a` is resumed from a **new graph object** with the same checkpointer; the two threads' state, outcomes and memory do not mix.

## 6. Comparison to the lesson-4 implementation

Our Milestone 1 loop (`src/agent.py`) was a lesson-4 style state machine written as one `while` loop with the transitions inside `if` branches. In the graph the transitions are an explicit table (path maps), which is easier to read, to test against the design and to draw as a diagram; budgets and stops became edges to named nodes, pausing for the user became a real `interrupt` with resume instead of ending the email, and traces come from `stream` without extra logging code. It became more complex in three places: the state must be plain serializable data (the M1 models and tools still use the frozen `RunState`, so the graph builds it with `to_run_state()`); reducers need care (return only new items; a custom reducer to reset per-email lists); and a node runs again after resume, so nothing with a side effect may happen before `interrupt()`. LangGraph is also a new, fast-changing dependency that must be pinned.

## 7. Tests, reproducibility, limitations

`python -m pytest -q`: 367 passed on Windows (70.20 s) and in clean Colab (79.90 s, commit `4cb5ad6`), Python 3.13, LangGraph 1.2.25, the version preinstalled in Google Colab (all versions pinned in `requirements.txt`). The notebook runs the graph with the mock model, stops and resumes a run and shows the traces of all paths.

- Gemini is optional. One Colab run of the graph with `gemini-3.5-flash-lite` (14.12.2026, first 3 `user_a` emails) reached the same final decisions as the mock in more decisions (8 / 9 / 8 instead of 3 / 6 / 3); its early write attempts were denied by the permission gate and returned to the model. This is one run, not an accuracy evaluation.
- `InMemorySaver` keeps checkpoints only while the Python process runs; a durable checkpointer (e.g. SQLite) is not used.
- The CLI `--run` command still uses the Milestone 1 loop; a clarification is answered in the notebook or from Python (`resume_run`).
- The MockModel accepts an answer only if it names exactly one of the candidate categories; otherwise the email stays unclassified.
- Approval is not an `interrupt`: pending proposals wait for the user in the CLI, as in Milestone 1.
