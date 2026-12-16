# MailTree AI – Email Classification Agent

**Milestone 2 – LangGraph orchestration** (Milestone 1: tools, state & memory)

Loreen Ballan · Hadeel Zoabi

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/loreenballan/mailtree-agent/blob/main/notebooks/MailTree_demo.ipynb)

---

## 1. Overview

MailTree is an LLM agent that sorts a university student's mailbox into a small
two-level category tree. Messages from courses, the secretariat, scholarship
funds and advertisers arrive one by one. The agent decides, message by message,
which tools to call and what to do next.

Why an agent and not a single prompt:
- **Each step depends on the previous result:** the model reads what a tool
  returned (e.g. how many similar messages `search_emails` found, or whether a
  write was allowed, pending or denied) and only then decides the next action,
  so the path cannot be fixed in one prompt in advance.
- A category opens only after **3 different messages** share a topic, so the
  agent needs **memory across messages**.
- The model chooses which checks to run (similar messages, current tree), so the
  **number of steps varies** per message.
- Every write goes through a **permission gate in code**. Some writes need user
  approval, and the model can never approve itself.

**Rules (enforced in code):**
- Up to **6 main** categories, up to **3 sub-categories** per main, plus the fixed
  category **״פרסומות״** (ads, no subs).
- New messages start in **״טרם סווגו״** (unclassified). A message assigned to a
  main without a matching sub is in that main's **״ללא תת־קטגוריה״**.
- Opening a main is automatic (3 messages, < 6 mains). Creating a sub needs user
  approval. Changing a manual assignment needs user approval.
- Message content is data, never an instruction to the agent.

Milestone 1 covers classification (cases 1–13) and timeline management
(cases 14–16). All five tools are implemented, registered and tested.
The expected decision for each case is in `data/labels.json`.

### Milestone 2: the agent as a LangGraph graph

The agent loop now runs as a LangGraph `StateGraph` (`src/graph.py`, state in
`src/graph_state.py`): nodes by role (`next_email`, `decide`, `run_tool`,
`ask_user`, `finish_email`, `email_stopped`, `finish_run`, `stopped_run_budget`),
conditional edges by event, the model–tools loop `decide → run_tool → decide`,
the step budgets (10 decisions per email, 5 × N + 10 per run), and a real
`interrupt()` when the model asks the user. A checkpointer (`InMemorySaver`)
keeps each run under its `thread_id` (`<user_id>:<run_id>`), so a stopped run is
resumed with `Command(resume=answer)`. The tools, the permission gate, memory and
the models are the Milestone 1 code (two small additions: the MockModel uses the
user's answer to a clarification, and ScriptedModel accepts a function as a
decision, for ids that only a tool result gives); the Milestone 1 loop
(`src/agent.py`) stays in the repo for comparison. Design, diagram and paths:
[docs/milestone2.md](docs/milestone2.md).

## 2. Repository layout

```
mailtree-agent/
├── src/
│   ├── state.py         # RunState, MailboxMemory, apply_event, load/save memory, context building
│   ├── tools.py         # tool contracts + run_tool (search_emails, get_categories, update_categories,
│   │                    #   check_timeline, update_timeline)
│   ├── timeline_utils.py  # date parsing + date evidence in the source email
│   ├── permissions.py   # authorize(): ALLOW / NEEDS_APPROVAL / DENY; approve/reject proposals
│   ├── model.py         # decision format, MockModel (default), get_model()
│   ├── gemini_model.py  # Gemini adapter (optional, needs a key)
│   ├── graph_state.py   # GraphState (TypedDict + reducers), new_run, thread config
│   ├── graph.py         # the LangGraph graph: nodes, path maps, interrupt, checkpointer
│   ├── make_graph_traces.py  # writes docs/traces/m2_* (python -m src.make_graph_traces)
│   ├── agent.py         # Milestone 1 agent loop (kept for comparison); write checks reused by the graph
│   ├── compare_context.py  # full vs reduced context comparison (section 11)
│   ├── make_traces.py   # writes docs/traces/ (python -m src.make_traces)
│   ├── fake_tools.py    # MOCK write tool (fast test double; demo + traces use run_tool)
│   └── cli.py           # terminal interface (tree, timeline, pending proposals, approve/reject, demo)
├── tests/               # pytest tests per module
├── data/
│   ├── emails.json      # 40 synthetic emails (e001–e040)
│   ├── labels.json      # expected decision per case (never read by the agent)
│   └── runtime/         # saved memory per user (git-ignored)
├── docs/
│   ├── milestone1.md    # design document, Milestone 1
│   ├── milestone2.md    # design document, Milestone 2 (graph, paths, checkpointer)
│   ├── progress_report.md  # progress report (one page)
│   ├── ai_usage.md      # AI usage appendix
│   └── traces/          # run traces (m2_* = graph paths)
├── notebooks/
│   └── MailTree_demo.ipynb
└── requirements.txt
```

## 3. Installation

Requires **Python 3.13**.

```bash
git clone https://github.com/loreenballan/mailtree-agent.git
cd mailtree-agent
py -3.13 -m venv .venv            # Windows (macOS/Linux: python3.13 -m venv .venv)
.venv\Scripts\activate            # Windows (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

`requirements.txt` pins every direct dependency, including LangGraph (`langgraph`,
`langgraph-checkpoint`, `langgraph-prebuilt`, `langgraph-sdk`, `langchain-core`).
No LangGraph version was published for the course, and the class notebooks install it
without a version (`pip install -U langgraph`). We pin the versions that Google Colab
ships preinstalled (`langgraph 1.2.25`, `langgraph-checkpoint 4.3.2`, `langgraph-prebuilt 1.1.3`,
`langgraph-sdk 0.4.14`, `langchain-core 1.8.5`): Colab is where the course notebooks run,
and with these pins `pip` installs nothing new there and reports no dependency conflict.

## 4. Running the tests

```bash
python -m pytest -q
```

All tests run with **mock models** (MockModel, ScriptedModel) and a fake Gemini transport, and need no API key and no network.
Tested locally on Windows with Python 3.13 and in Google Colab.

| Environment | Passed tests | Duration |
|---|---:|---:|
| Windows | 367 | 70.20s |
| Google Colab | 367 | 79.90s |

The four graph paths (success, clarification with `interrupt` + resume, transient
failure, step budget) are in `tests/test_graph_paths.py`, together with stop &
resume from a new graph object, two separate threads, the transitions table and a
full `user_a` run that must give the same results as the Milestone 1 loop.
`tests/test_graph_timeline.py` runs the two timeline tools through the graph, and
`tests/test_graph_stops.py` checks that a stopped email reports the writes it kept.

Tool execution uses threads for read-only tools and separate processes
for writes. Transient failure tests use simulated failures and short
timeouts rather than waiting for the full production timeout.

## 5. Running in Colab

1. Open the demo notebook ([`notebooks/MailTree_demo.ipynb`](notebooks/MailTree_demo.ipynb),
   or the **Open in Colab** badge at the top).
2. Runtime → Run all. The notebook clones the repo, installs the requirements,
   runs `pytest`, prints the graph (Mermaid), runs the graph on mailbox `user_a`
   with the mock model from an empty memory – the run stops at a clarification
   (`interrupt`) and is resumed on the same `thread_id` – and writes and shows the
   trace of each path. It also prints the full vs reduced context comparison.
3. Optional: the last two cells run Gemini – 8a: the graph on the first 3
   `user_a` emails, 8b: the context comparison question (section 11). They are
   off by default (`USE_GEMINI = False`) and need the Colab Secret
   `GEMINI_API_KEY` (section 6).

### Running the graph from Python

```python
from src.agent import load_emails
from src.graph import build_graph, paused_question, resume_run, start_run
from src.graph_state import new_run
from src.make_traces import by_arrival
from src.model import MockModel

graph = build_graph(load_emails("user_a"), MockModel())   # real tools, data/runtime/
state = new_run("user_a", [e["id"] for e in by_arrival("user_a")], run_id="demo")
out, config = start_run(graph, state)          # thread_id "user_a:demo"
if paused_question(out):                       # the model asked the user (interrupt)
    out = resume_run(graph, config, "מלגות")   # Command(resume=...) on the same thread
print(out["status"], out["outcomes"][-1])
```

Trace files of the paths: `python -m src.make_graph_traces` → `docs/traces/m2_*.jsonl / .md`.

## 6. Model: mock vs Gemini

- **Default: `MockModel`.** Deterministic classification rules (topic from fixed
  subject keywords), no key, used by all tests. `get_model("mock")`.
- **Gemini (optional):** `get_model("gemini")` (`src/gemini_model.py`).
  - Key: environment variable / Colab Secret `GEMINI_API_KEY`.
    Turn on "Notebook access" for this secret in the demo notebook only.
  - Model: `gemini-3.5-flash-lite` by default; change with env `GEMINI_MODEL`.
    Tried in Colab on 30.11.2026 (free tier): `gemini-3.5-flash-lite` answered;
    `gemini-3.8-flash` returned HTTP 503 (overloaded) and read timeouts.
  - Free tier only; temperature = 0; function calling with the 5 tool
    contracts (+ `final_answer`, `ask_clarification`).
  - Context: `build_context(..., "notes")` (section 11).
  - Standard library HTTP (`urllib`), so no extra package is needed.
  - Without a key, `get_model("gemini")` stops with a clear error; use the mock.

## 7. Tools

| Tool | Type | Purpose | Tool-specific errors |
|---|---|---|---|
| `search_emails` | read | Find similar messages, messages in the same thread or category (≤ 10 results, only emails that have already arrived) | `data_error`, `not_found` |
| `get_categories` | read | Read the current category tree and assignments | `not_found`, `data_error` |
| `update_categories` | write | Open a main category, propose a subcategory or assign messages | `permission_denied`, `data_error`, `state_check_failed` |
| `check_timeline` | read | Find timeline events, normalize dates and verify date evidence in source emails | `date_not_parsed`, `not_found`, `data_error` |
| `update_timeline` | write | Create or update submission deadlines and exam dates | `permission_denied`, `not_found`, `data_error`, `state_check_failed` |

Common dispatcher errors: `unknown_tool`, `invalid_input`, `timeout` and `tool_failed`.

All five tools are implemented and registered in the central dispatcher and available through function calling. Each tool has a name, description, input schema and output schema.

Arguments are validated using Pydantic before execution. Extra fields are rejected, and `user_id` comes from the session, never from the model.

Result format (schematic examples):

```text
{"status": "ok", "data": {...}, "attempts": [...]}
{"status": "error", "error": {"type": "...", "message": "...", "retryable": false}, "attempts": [...]}
```

- **Timeout:** 10 seconds of result waiting per attempt.
- **Retry:** At most one additional attempt for transient failures, handled inside `run_tool` without additional model decisions.
- **Permanent errors:** Invalid input, permission denial, unknown tools and other non-retryable errors stop immediately.
- **Write recovery:** Persistent memory is checked before another write attempt. Already applied category or timeline updates and matching pending proposals are recovered without repeating the write.
- **Uncertain state:** Execution stops without retrying when persistent memory cannot be verified.
- **Attempts:** Each execution attempt and write-state check is recorded in order and included in the agent trace.

Read-only tools use threads; write tools use separate processes that can be terminated before checking saved memory.

Timeline events are identified by course, event type and title. Dates are stored in ISO format (`YYYY-MM-DD`), and event updates preserve the event ID and source history.

Full details: [docs/milestone1.md §4](docs/milestone1.md#4-tools-validation-and-permissions).

## 8. Permissions & approvals

Every write passes `authorize()` before changing persistent memory.

| Operation | Decision |
|---|---|
| Open a main category with at least three distinct supporting emails and available capacity | `ALLOW` |
| Assign emails to an existing category without changing a manual choice | `ALLOW` |
| Create a subcategory | `NEEDS_APPROVAL` |
| Change a manual category assignment | `NEEDS_APPROVAL` |
| Create a timeline event with valid source evidence | `ALLOW` |
| Update an automatic timeline event with newer supporting evidence | `ALLOW` |
| Update a manually controlled timeline event with valid newer evidence | `NEEDS_APPROVAL` |
| Violate category limits, ownership, source evidence or structural rules | `DENY` |

Every email cited by a write must belong to the current mailbox and must have already arrived at the current message (emails arrive in date order); otherwise the write is denied. Timeline sources must also contain the requested date explicitly in at least one source email. Duplicate events, unchanged dates and updates without newer supporting evidence are denied.

**Approval flow:**

1. The tool saves a pending proposal and returns its `proposal_id`.
2. The requested change is not applied until the user approves it.
3. Trusted approval code revalidates the request against current memory.
4. Approval applies the change and records `approval_id` and `decided_at`.
5. Rejection records `decided_at` without applying the requested change.

Processed proposals cannot be executed again using the updated memory. Approval and rejection are not exposed as model tools.

Pending subcategory proposals are reused by parent category and normalized name, preserving their original message IDs. Manual assignment proposals also require matching message IDs.

Matching pending timeline proposals are reused for the same event, requested date and source IDs. A rejected timeline proposal requires newer supporting evidence before it can be proposed again.

Approved changes preserve manual protection. Category and timeline proposals are distinguished by their `tool` field.

User decisions are applied through the CLI and saved to the corresponding user's JSON memory.

## 9. CLI usage

The command-line interface uses Python's built-in `argparse` module and connects directly to the agent, tools, permission policy and persistent memory.

### Available commands

```bash
# Display available commands
python -m src.cli --help

# Run the isolated demonstration
python -m src.cli --demo

# Run the agent on a mailbox
python -m src.cli --user user_a --run

# Run with the optional Gemini adapter
python -m src.cli --user user_a --model gemini --run

# Display the category tree
python -m src.cli --user user_a --tree

# Display timeline events
python -m src.cli --user user_a --timeline

# Display pending proposals
python -m src.cli --user user_a --pending

# Display the complete mailbox state
python -m src.cli --user user_a --show
```

The default mailbox is `user_a`, and the default model is `mock`. Persistent memory is stored in `data/runtime/` unless a different directory is selected using `--data-dir`.

### User approval and rejection

Run the agent and inspect the pending proposals using the same mailbox and memory directory.

```bash
python -m src.cli --user user_a --pending
```

Copy a pending proposal ID and replace `PROPOSAL_ID` in one of the following commands:

```bash
python -m src.cli --user user_a --approve PROPOSAL_ID
python -m src.cli --user user_a --reject PROPOSAL_ID
```

Both category and timeline proposals are supported. Approval revalidates permissions before applying the change. Rejection preserves the original assignment or event. The resulting decision is saved to persistent memory.

### Demo

```bash
python -m src.cli --demo
```

The demo uses temporary memory and does not modify persistent mailbox data. It runs two scenarios for the default mailbox:

- **Classification:** MockModel processes the mailbox using the real local tools.
- **Timeline:** Scripted tool requests demonstrate date verification, event creation, manual event protection, pending proposals and simulated user decisions.

The classification demo processed all 36 emails using 142 out of 190 allowed decisions, creating three main categories (plus the fixed ״פרסומות״) and four pending subcategory proposals.

Example output:

```text
Processed: 36/36
Total decisions: 142
```

The timeline demo creates an exam event from email `e003`. A newer email, `e005`, requests a change from 20.01.2027 to 25.01.2027. Because the event is marked as manual, the change requires approval.

Selected output, with generated identifiers omitted:

```text
=== PENDING PROPOSALS ===

Tool: update_timeline
Course: מבני נתונים
Event: Final exam
Type: exam
Current date: 2027-01-20
Proposed date: 2027-01-25
Sources: e005
```

After simulated rejection:

```text
2027-01-20 | EXAM | מבני נתונים | Final exam [manual]
  Sources: e003
```

After simulated approval:

```text
2027-01-25 | EXAM | מבני נתונים | Final exam [manual]
  Sources: e003, e005
```

Rejection and approval are demonstrated using separate temporary memory copies. The timeline requests and user decisions in the demo are scripted; the tools, permission checks and memory operations are real.

```text
Demo completed.
Persistent mailbox memory was not modified.
```

## 10. State & memory

Full details: [docs/milestone1.md §2](docs/milestone1.md#2-state-schema-and-rationale).

| | `RunState` (short-term) | `MailboxMemory` (long-term) |
|---|---|---|
| Scope | one message being processed | one user (`user_id`) |
| Key | `thread_id = "<user_id>:<message_id>"` | `user_id` → `data/runtime/<user_id>.json` (git-ignored) |
| Lives | in memory, only during the run of that message | saved between runs (atomic write) |
| Fields | `step`, `retries`, `tool_results`, `pending_proposals`, `error` | `categories` (id, name, parent), `assignments` (message → category + `manual`), `proposals` (tool, status, `approval_id`, `decided_at`), `timeline` (event ID, course, type, title, date, sources, manual, updated_at) |
| Changed by | `apply_event()` only (frozen model) | tools (after `authorize()`) and the user (CLI approve/reject) |

- **Limits** (constants in `src/state.py`, enforced in `apply_event` / `agent.py`):
  ≤ 10 decisions per message (`budget_exhausted`), ≤ 5 × N + 10 per run of
  N messages, shared by the messages (`run_budget_exhausted`; the messages
  after the stop are not touched). Tool retries are inside `run_tool`: one
  retry after a transient error (for a write, only after a state check); a 2nd
  failure → `tool_failed`, the message stops, no change made. Retries are not
  model decisions, so they do not count in the budget; every attempt is in the
  trace (`attempts`).
- **Isolation:** `user_id` comes from the session, never from the model. An
  invalid id or a memory file of another user is refused; two users' runs and
  memories never mix (tests in `tests/test_state.py`, `tests/test_context.py`,
  `tests/test_classification.py`).
- **Tree rules** are checked again by the memory validator (2 levels, ≤ 6 mains,
  ≤ 3 subs, no subs under פרסומות) as a last line of defence; `authorize()` is the gate.
- **Not saved:** email bodies. Memory keeps only email ids; the body fingerprint is computed when the context is built.

## 11. Full vs reduced context

`build_context()` in `src/state.py` is the only function that decides what the
model sees for one message. Three strategies:

| Strategy | Earlier emails of the mailbox in the context |
|---|---|
| `full` | all of them, with the full body |
| `last_n` | only the newest N, with the full body |
| `notes` | all of them as one-line notes (date, sender, subject, category, body fingerprint), no body |

The system prompt, the category tree, the new email and the tool results of
the current run are never cut. With `budget_chars`, the oldest earlier emails
are dropped first. Emails or memory of another mailbox are refused.

**Question:** e023 arrives in `user_a`. Is it a duplicate of an earlier message?
Correct answer: yes, of e021 (case 3: a duplicate must not count as a 3rd
distinct message, or a main category opens too early). The answer comes from a
deterministic mock answerer that reads only the context text.

Run it: `python -m src.compare_context`

| Strategy | Earlier emails in context | Chars | ≈ Tokens | Answer | Correct? | Lost |
|---|---|---|---|---|---|---|
| full | 3 | 2089 | 522 | e021 | yes | nothing |
| last_n (N=2) | 2 | 1713 | 428 | not a duplicate | no | e021 |
| notes | 3 | 1574 | 393 | e021 | yes | bodies (fingerprint kept) |

N=2 because only 3 emails arrive before e023; with N ≥ 3 nothing is lost here.
The gap grows with the mailbox: when the last `user_a` email (e036) arrives,
the context is 8765 chars with `full`, 5315 with `notes` and 1507 with `last_n`.

**Conclusion:** `last_n` is smallest but loses the older message that makes
e023 a duplicate. `notes` keeps the needed information with the smallest
correct context, so it is the strategy we use for the real model.

**Same question with Gemini** (`gemini-3.5-flash-lite`, free tier,
temperature 0, notebook cell 5b, one run on 30.11.2026):

| Strategy | Earlier emails in context | Chars | ≈ Tokens | Gemini answer | Correct? |
|---|---|---|---|---|---|
| full | 3 | 2089 | 522 | e021 | yes |
| last_n (N=2) | 2 | 1713 | 428 | not a duplicate | no |
| notes | 3 | 1574 | 393 | e021 | yes |

The real model gives the same answers as the mock: without e021 in the context
(`last_n`) it misses the duplicate, and with `notes` it finds it from the
fingerprint, with the smallest context. This is one run; an LLM answer can
change between runs and model versions.

## 12. Known limitations

- **Mock model:** the topic comes from fixed subject keywords – a deterministic
  stand-in for the real model, so tests and traces are repeatable. Gemini is
  used only when a key is set. MockModel has no timeline decision rules:
  timeline integration is tested with ScriptedModel, and the CLI timeline demo
  uses scripted tool requests.
- **Gemini** is optional and tested only with a fake transport in `pytest`.
  One Colab try (30.11.2026, `gemini-3.5-flash-lite`, first 3 `user_a` emails,
  empty memory) gave the same final decisions as the mock (all stay in
  unclassified), but with more steps (4 / 6 / 9 instead of 3 / 6 / 3): it
  repeated identical tool calls (e.g. the same `search_emails` 7 times for
  e022). The limit of 10 decisions per message still stops such a loop.
  Temperature 0 is kept for repeatability (the Gemini 3 docs recommend 1.0).
  Results can change between runs and model versions; the free tier has low
  request limits, and `gemini-3.8-flash` was overloaded (HTTP 503, timeouts).
  When the model fails, the agent stops that message with `model_error` in the
  trace and continues with the next one.
  One Colab run of the **graph** with Gemini (14.12.2026, commit `d2529a2`, same
  3 emails, empty memory, notebook cell 8a): the same final decisions (all stay in
  unclassified) in 8 / 9 / 8 decisions; write attempts that came too early were
  denied by the permission gate (`permission_denied`) and went back to the model;
  no model error and no budget stop. The context comparison (8b) gave the same answers.
- **Arrival position:** an email has arrived when it comes before or at the
  current message in date order (file order for the same date). This fits the
  synthetic dataset, which has fixed dates and is processed in this order; a real
  mailbox would need recorded arrival times (planned for later lessons). An email that is not in
  the dataset (a test fixture) has no position and is not restricted.
- **Re-offer after rejection:** a rejected proposal may come back once there are
  3 distinct emails not used in it; "arrived after the rejection" is not checked,
  because the user rejects later in the CLI and memory does not record which
  emails had arrived at that moment (planned for later lessons). A rejected
  timeline proposal needs newer supporting date evidence.
- **Timeline evidence:** the permission gate verifies explicit date presence in
  the source subject or body, but does not establish the full semantic
  relationship between the date and the event.
- **Source chronology:** timeline updates use email dates with day-level
  resolution. Same-day sources cannot establish strictly newer evidence.
- **Write recovery:** unexpected or partial memory changes are detected and
  further execution stops, but automatic rollback is not implemented.
- **CLI:** mailbox selection is local session selection, not an authentication
  system. The `--run` command processes the selected mailbox again rather than
  tracking newly arrived messages. Direct manual timeline editing is not exposed
  as a separate CLI command.
- **Evaluation cases:** `data/labels.json` holds the expected decision for all
  16 cases. Cases 15–16 (timeline: no date, out of scope) are tested with
  ScriptedModel: the tests show that no event can be saved, but the decision
  itself is scripted, because MockModel has no timeline rules.
- **Context comparison** (section 11) is answered by a deterministic mock that
  reads the context text; one Gemini run gave the same answers.
- **Memory** is one JSON file per user with no locking: one process at a time.
- **Pending proposals:** when a matching pending proposal is reused, it keeps its
  original emails; the `RunState` record lists the emails of the current request.
  Approval always uses the saved proposal.
- **Clarification:** in the graph, a question pauses the run (`interrupt`) and the
  answer continues it (`Command(resume=...)`, notebook / Python). The CLI `--run`
  command still uses the Milestone 1 loop, where a `clarify` outcome ends the email
  and it stays in unclassified; the CLI has no command to answer it.
- **Semantic relatedness:** the model identifies related emails; the
  permission gate verifies structural rules, ownership and distinct evidence.
- **Read timeouts:** a timed-out read thread may continue running, but
  current read tools do not modify persistent memory.
- **Execution timeout:** process startup and cleanup may add time beyond
  the configured result-waiting timeout.
- **Write latency:** every write runs in a new process (so a timeout can
  really stop it); this adds about 0.15–0.6 s per write (`latency_ms` in
  `docs/traces/`). Reads run in a thread and are much faster.
- **Write termination:** tested before a delayed save, not during the
  atomic save operation itself.
- **Scope:** classification and timeline tools are implemented, including
  permission enforcement, approval handling, persistent memory and agent
  integration. Timeline decisions are not included in the default
  classification MockModel.

## 13. Documentation

- [Design document – Milestone 2](docs/milestone2.md)
- [Progress report](docs/progress_report.md)
- [Design document – Milestone 1](docs/milestone1.md)
- [AI usage appendix](docs/ai_usage.md)
- [Graph traces](docs/traces/), one per path: `m2_success`, `m2_clarification`
  (interrupt + resume), `m2_transient` (retry / controlled stop), `m2_step_budget`,
  `m2_timeline` (the two timeline tools through the graph), `m2_threads` (two
  conversations + resume from a new graph object)
- [Milestone 1 traces](docs/traces/): `normal_run` (whole mailbox) and
  `transient_failure` (injected timeouts: retry ok, and a write that fails
  twice and stops the message)
