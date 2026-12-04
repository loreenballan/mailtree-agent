# MailTree AI – Milestone 1 documentation

**Hadeel Zoabi · Loreen Ballan** · Course: AI Agents, Semester A 2026/27

The graded commit is the one given in the course submission (repository link + full commit ID).

**Scope of Milestone 1.** The agent handles both parts of the approved proposal (v4).
The first part is classification: cases 1–13, the tools `search_emails`,
`get_categories` and `update_categories`, the permission gate and human approval.
The second part is the timeline: cases 14–16 and the tools `check_timeline` and
`update_timeline`. Both parts share State & memory, timeout and retry handling,
the agent loop, traces and the CLI. **324 tests pass** with one command
(`python -m pytest -q`, mock models and a fake Gemini transport, no API key, no
network), both on Windows and in a clean Google Colab runtime (04.12.2026).

Section 6 lists the changes from the approved proposal and the reason for each one.
Section 7 lists the known limitations.

## 1. Execution decision and result

### 1.1 Who decides, based on what

**The model proposes, the code decides.** For each new email the model gives one
decision per step:

- `tool`: a tool name and arguments;
- `final`: a short answer;
- `clarify`: a question to the user.

The model decides from its context, which `build_context(..., "notes")` in
`src/state.py` builds:

- the system prompt;
- the current category tree;
- one-line notes of the earlier emails in the same mailbox;
- the new email, given as **data** and never as instructions;
- the results of the tool calls made so far for this email.

**The code decides what actually runs** (`src/agent.py` → `src/tools.py` →
`src/permissions.py`):

1. `parse_decision` validates the decision with pydantic and rejects extra fields.
   An invalid decision is not executed: an `invalid_decision` error goes back to the model.
2. Only tools listed in `TOOL_CONTRACTS` can run (allowlist). Any other name gets
   `unknown_tool` and is not executed.
3. `run_tool` validates the arguments against the tool's input model (strict, extra
   fields rejected). `user_id` always comes from the session. If the model sends a
   `user_id`, the call is rejected.
   A write may only cite emails that have **already arrived** in the run (emails
   arrive in date order). Citing a later email gives `permission_denied`, and
   `search_emails` / `check_timeline` do not return emails that have not arrived.
4. Every write (`update_categories`, `update_timeline`) first passes
   `authorize(action, state, memory)`. The verdict is checked against the saved
   memory, not against the model's claims:
   - **ALLOW**: the write is executed and returns `done`.
   - **NEEDS_APPROVAL**: a pending proposal is saved and the tool returns `pending`
     with a `proposal_id` created by code. Nothing else changes.
   - **DENY**: nothing changes and the tool returns `permission_denied` with the reason.

### 1.2 What happens next

- `apply_event` adds every result to `RunState`, including errors. The model sees
  the result in its next decision, so the number of steps depends on what the tools return.
- A `pending` result is trusted only if it has a `proposal_id` and the request is one
  that can wait for approval. These requests are a new sub-category, moving a manually
  assigned email, or changing the date of a manually edited timeline event. Any other
  pending result becomes `invalid_tool_result`.
- The proposal is recorded in `RunState.pending_proposals` and in the trace. **Only
  the user** approves or rejects it, in the CLI (`--approve` / `--reject`). The model
  has no approval tool.
- **Stop conditions:**
  - `final` or `clarify`;
  - 10 decisions for one message (`budget_exhausted`);
  - 5 × N + 10 decisions for a run of N messages (`run_budget_exhausted`); the
    messages after the stop are not touched;
  - a model error (`model_error`);
  - a tool that still fails after its retry (`tool_failed`).

  The next email in the run is processed normally.
- **Retries happen only inside `run_tool`.** The agent never retries. Retries are
  not model decisions, so they do not count in the budget. Every attempt is copied to
  the trace (`attempts`).

### 1.3 Results (real runs, reproducible with `python -m src.make_traces`)

**Normal run** (`docs/traces/normal_run.jsonl` / `.md`): all 36 emails of `user_a`
in arrival order, MockModel, real tools, empty memory at the start.

| Measure | Result |
|---|---|
| Messages processed | 36 / 36, 0 stopped |
| Decisions | 142 of the run budget 5 × 36 + 10 = 190 |
| Writes | 23 done, 9 pending results (4 distinct sub-category proposals), 0 errors |
| Main categories | 3 opened, each at the 3rd distinct email: מלגות, מזכירות, קורסים |
| Other outcomes | 5 ads; 1 clarification (e033); 1 duplicate not counted (e023); 1 missing information (e019) |
| Permission rules | 0 sub-categories created without approval |

Example (e003): `get_categories` → `search_emails("מבני נתונים")` finds e001 and
e002 → `open_main("קורסים")` returns done → `get_categories` → `propose_sub` returns
pending (proposal id from the tool) → `final`.

**Transient failure run** (`docs/traces/transient_failure.jsonl` / `.md`): the first
8 emails, real `run_tool`, with injected timeouts.

| Fault | Result |
|---|---|
| A read times out once | The retry succeeds (e021). |
| A write times out once | The state check finds `applied: False`, then the retry succeeds (e024). |
| A write times out twice | `tool_failed`; e026 stops with "no change made" and stays unclassified. The next emails continue. |

**Timeline** (`tests/test_timeline_flow.py`): the real agent loop, real tools,
real policy and real memory. The decisions come from a ScriptedModel (MockModel has
no timeline rules, see section 7).

| Email | Result |
|---|---|
| e003 | `check_timeline` parses 20.01.2027 and finds it in the source → `update_timeline(create)` returns done and the event is saved. |
| e005 | Moves the date to 25.01.2027 → the automatic event is updated, and the sources become `e003, e005`. |
| e005, manual event | The same change waits for approval (`pending`). After approval the date is 25.01.2027 and the event stays manual. |
| A date not in the source | `permission_denied`; nothing is saved. |

The CLI demo (`python -m src.cli --demo`) shows the same timeline flow with scripted
requests, on temporary memory, with simulated approval and rejection.

**Labels.** `data/labels.json` holds the initial state and the expected decision of
all 16 cases. The agent code never reads it, and a test checks this. Each case lists
the tests that cover it (section 5.3).

## 2. State schema and rationale

All state models are pydantic models in `src/state.py`. They reject extra fields.

| Part | Lives where | Fields |
|---|---|---|
| `RunState`: one email being processed | in memory only, key `thread_id = "<user_id>:<message_id>"` | `user_id`, `message_id`, `step`, `retries`, `tool_results`, `pending_proposals`, `error` |
| `MailboxMemory`: one per user, between runs | `data/runtime/<user_id>.json` (git-ignored) | `categories`, `assignments`, `proposals`, `timeline` |
| `Category` | in `MailboxMemory.categories` | `id`, `name`, `parent_id` (None = main) |
| `Assignment` | in `MailboxMemory.assignments` | message id → `category_id` (or `unclassified`) + `manual` |
| `Proposal` | in `MailboxMemory.proposals` | `id`, `tool` (`update_categories` / `update_timeline`), `action` (`propose_sub` / `change_manual`), `message_ids`, `target_id`, `name`, `status` (`pending` / `approved` / `rejected`), `approval_id`, `decided_at`, `timeline` |
| `TimelineEvent` | in `MailboxMemory.timeline` | `event_id` (`t_<uuid>`, created by code), `course`, `type` (`submission` / `exam`), `title`, `date` (ISO), `sources` (email ids), `manual`, `updated_at` |
| `TimelineChange` | inside a timeline `Proposal` | `action`, `event_id`, `course`, `type`, `title`, `date` (the new date), `sources` |

**Why two kinds of state.**

- The state of one email is short-lived. It must never leak into another email or
  another user.
- The category tree, the assignments, the proposals and the timeline must survive
  between runs and wait for the user's decision. A proposal created today is approved
  later in the CLI.
- So `RunState` is created fresh for each email and thrown away afterwards, while
  `MailboxMemory` is saved per user.

**Why this design.**

- `RunState` is frozen. The only way to change it is `apply_event` (`decision`,
  `tool_result`, `retry`, `proposal`, `error`). Every change is therefore explicit, and
  the step limit is enforced in one place.
- Memory is namespaced by `user_id`, and `user_id` comes from the session. An invalid
  id is refused before it becomes a file path. A memory file that belongs to another
  user is refused when it loads. Saving is atomic (temporary file + replace), so a
  crash never leaves half a file.
- The memory validator checks the tree rules again as a last line of defence: 2 levels,
  at most 6 mains and 3 subs per main, no subs under פרסומות, unique timeline events.
  `authorize()` remains the real gate.
- A timeline event is identified by `course + type + title`, so one course can have
  several deadlines. Old sources are kept when the date changes, so every change can
  be traced back to its source emails.
- One `Proposal` model serves both tools. The `tool` field and the `timeline` change
  keep category proposals and timeline proposals apart, so the same approval flow
  (approval ID, decision time, revalidation) handles both.
- **Not saved:** copies of email bodies. Memory keeps only email ids. A short body
  fingerprint is computed when the context is built (it is not saved), which is enough
  to recognise duplicates.

**Two conversations do not mix** (tests):

- `test_run_states_of_two_users_do_not_mix`
- `test_user_a_memory_not_visible_to_user_b`
- `test_saving_user_b_does_not_change_user_a`
- `test_file_of_another_user_is_rejected`
- `test_timeline_of_user_a_not_visible_to_user_b`
- `test_runs_of_two_users_do_not_mix` (two full agent runs)
- `test_memory_of_another_user_is_refused` (context)
- `test_email_of_another_mailbox_is_refused` (agent)
- `test_cli_user_isolation` (user_b cannot approve or reject a proposal of user_a)

## 3. Full vs reduced context

**Question (case 3):** e023 arrives in `user_a`. Is it a duplicate of an earlier
email? The correct answer is yes, of e021. It matters because a duplicate must not
count as a third distinct email, or a main category opens too early.
The answer comes from a deterministic mock that reads only the context text
(`python -m src.compare_context`, real run).

| Strategy | Earlier emails in context | Chars | ≈ Tokens | Answer | Correct | Lost |
|---|---|---|---|---|---|---|
| `full` | 3 | 2089 | 522 | e021 | yes | nothing |
| `last_n` (N=2) | 2 | 1713 | 428 | not a duplicate | no | e021 |
| `notes` | 3 | 1574 | 393 | e021 | yes | bodies (fingerprint kept) |

In every strategy the system prompt, the tree, the new email and the current tool
results stay; only the history is reduced.

The gap grows with the mailbox. When the last `user_a` email (e036) arrives, the
context is 8765 characters with `full`, 5315 with `notes` and 1507 with `last_n`.

**Conclusion:** `last_n` is the smallest, but it loses the older email that makes
e023 a duplicate. `notes` is about 25 % smaller than `full` and still answers
correctly, so the agent uses `notes`.

**Same question with Gemini** (`gemini-3.5-flash-lite`, free tier, temperature 0,
Colab, one run on 30.11.2026): full → e021 (correct), last_n → not a duplicate
(wrong), notes → e021 (correct). These are the same answers as the mock. This is a
single run of a single question; an LLM answer can change between runs and model versions.

## 4. Tools, validation and permissions

### 4.1 Tool contracts

All five tools of the proposal are implemented, registered in `TOOL_CONTRACTS` and
offered to the model through function calling. Each contract has a name, a
description, an input schema and an output schema. The Gemini function declarations
are generated from the same contracts.

| Tool | Type | Input (main fields) | Output | Tool-specific errors |
|---|---|---|---|---|
| `search_emails` | read | `subject` / `thread_id` / `location` (at least one) | ≤ 10 arrived emails: id, sender, subject, date, category_id | `not_found`, `data_error` |
| `get_categories` | read | optional `parent_id` | categories (id, name, parent) + assignments with `manual` | `not_found`, `data_error` |
| `update_categories` | write | `action` (`open_main` / `propose_sub` / `assign`), `message_ids`, `name`, `target_id` | `done` / `pending` + `proposal_id` | `permission_denied`, `data_error`, `state_check_failed` |
| `check_timeline` | read | `course`, `type`, optional `title`, `date_text`, `source_id` | events, `parsed_date`, `date_in_source` | `date_not_parsed`, `not_found`, `data_error` |
| `update_timeline` | write | `action` (`create` / `update`), `course`, `type`, `title`, `date`, `sources`, `event_id` (update only) | `done` / `pending` + `proposal_id` | `permission_denied`, `not_found`, `data_error`, `state_check_failed` |

Dispatcher errors common to all tools: `unknown_tool`, `invalid_input`, `timeout`
and `tool_failed`.

Every result has the same JSON shape:

- `{"status": "ok", "data": ..., "attempts": [...]}`, or
- `{"status": "error", "error": {"type", "message", "retryable"}, "attempts": [...]}`.

### 4.2 Input validation

- Each tool has its own pydantic input model: strict types, extra fields rejected,
  required fields and rules per action.
- Examples of the rules: `open_main` needs a name and no target; `propose_sub` needs
  both a name and a target; `update` needs an `event_id`, while `create` must not
  send one, because event IDs are created by code.
- Dates must be real calendar dates in `YYYY-MM-DD` format. Source ids must be
  non-empty and must not repeat.
- Validation runs **before** execution. An invalid call returns `invalid_input` with
  an empty `attempts` list and is never retried.

### 4.3 Permission gate (`authorize`, `src/permissions.py`)

**Evidence for every write.** The emails cited by a write must belong to the current
user's mailbox and must have **already arrived** at the current message. Emails
arrive in date order (file order for the same date), as in a run. `run_tool`
checks this before the gate and returns `permission_denied` otherwise. So a category
cannot open, and a timeline date cannot be taken, from an email that the user has
not received yet.

**Categories.** Identical subject + body count as one email (duplicates).

| Request | Verdict | What the code checks (otherwise DENY with a reason) |
|---|---|---|
| Open a main category | ALLOW | 3 distinct unclassified emails; fewer than 6 mains; a new name (also not פרסומות); no manual assignment among the emails |
| Propose a sub-category | NEEDS_APPROVAL | parent exists, is a main and is not פרסומות; fewer than 3 subs; a new name under this parent; 3 distinct emails assigned directly to the parent ("ללא תת־קטגוריה"); after a rejection, 3 distinct emails not used in the rejected proposal |
| Assign emails to an existing category (incl. פרסומות) | ALLOW | the target exists; no new name |
| Assign an email that the user placed manually | NEEDS_APPROVAL | a pending proposal is saved for exactly these emails; nothing moves until approval |

**Timeline.**

| Request | Verdict | What the code checks (otherwise DENY with a reason) |
|---|---|---|
| Create an event | ALLOW | type is submission or exam; valid course, title and date; all sources belong to the mailbox; the date appears explicitly in at least one source; no event with the same course + type + title (same date → duplicate, other date → "use update") |
| Update an automatic event | ALLOW | the event exists and its identity is unchanged; the date is different from the current date; a new source contains the date; the new source is newer than the existing sources |
| Update a manually edited event | NEEDS_APPROVAL | the same checks; after a rejection, the new evidence must be newer than the rejected evidence |

E005 contains both the old and the new date ("25.01.2027 … instead of 20.01.2027").
The check "date must differ from the current one" stops the model from choosing the
old date again.

**Approval (trusted code only, called from the CLI).**

- `approve_proposal` revalidates the proposal against the current memory before
  applying it, creates a one-time `approval_id` and records `decided_at` (UTC).
- `reject_proposal` records the decision without changing anything.
- A processed proposal cannot be executed again.
- The model cannot approve: approval is not a tool, and approval ids are created only by this code.
- A pending sub-category proposal is reused for the same parent + name, so no duplicate
  proposal is created. It keeps its original emails. A timeline proposal is reused for
  the same event, date and sources.

### 4.4 Timeout, retry and recovery

- **Timeout:** each attempt waits at most 10 seconds (`TOOL_TIMEOUT_SECONDS`).
  - Reads run in a thread.
  - Writes run in a separate process, which can be terminated and joined before the
    saved memory is checked.
- **Retry:** at most one more attempt, only after a transient failure (`timeout`).
  These errors are permanent and are never retried: `invalid_input`,
  `permission_denied`, `unknown_tool`, `not_found`, `data_error`, and an unexpected
  exception (`tool_failed`).
- **Write recovery.** Before a write is retried, `run_tool` reloads the saved memory.
  The check uses the `get_categories` logic for categories and the `check_timeline`
  logic for the timeline. It compares the memory with a snapshot taken before the first attempt:

  | Saved memory | What happens |
  |---|---|
  | The write is already saved | `done` is returned without writing again. |
  | A matching pending proposal is saved | `pending` is returned with its existing `proposal_id`. It is not turned into `done`. |
  | Nothing changed | The single retry is allowed. |
  | Memory cannot be read, or it changed unexpectedly | `state_check_failed`: no further write attempt; the error goes back to the model. |
- **No false success.** "No change made" is reported only after the second failure,
  and only after the saved memory was checked and found unchanged. The agent then
  stops that email (`tool_failed`).
- **Trace.** Every attempt and state check is recorded in order, for example:
  `[{"attempt": 1, "status": "error", "code": "timeout", "transient": true}, {"state_check": "get_categories", "applied": false}, {"attempt": 2, "status": "ok"}]`.

## 5. Tests and how cases are verified

### 5.1 Running

`python -m pytest -q` runs **324 tests** with no key and no network. The decisions come
from MockModel or ScriptedModel (scripted decisions).
In tests, transient failures are injected (fake timeouts) rather than waiting
10 seconds. Gemini is tested only with a fake transport.

| Test file | Tests | Covers |
|---|---:|---|
| `test_tools.py` | 79 | contracts, validation, all 5 tools (valid / invalid / transient), retry limits, write recovery, emails not yet arrived, isolation |
| `test_permissions.py` | 39 | category and timeline policy, approve / reject, revalidation |
| `test_agent.py` | 27 | loop, allowlist, invalid decisions, stop conditions, budgets, pending checks, attempts in the trace |
| `test_state.py` | 21 | schemas, `apply_event`, memory save / load, isolation |
| `test_cli.py` | 17 | CLI commands, approval / rejection, isolated demo, user isolation |
| `test_classification.py` | 15 | cases 1–13 with MockModel and real tools, full run in budget |
| `test_context.py` | 9 | context strategies and the comparison |
| `test_gemini.py` | 8 | Gemini adapter with a fake transport |
| `test_labels.py`, `test_emails_data.py`, `test_traces.py`, `test_timeline_flow.py` | 17 | labels, data, trace reproducibility, timeline integration incl. cases 15–16 |

(The table counts test functions. Parametrized tests run more than once, which gives
324 test runs in total.)

### 5.2 Three tests per tool

Each tool has tests for valid input, invalid input and a transient failure. Some examples:

| Tool | Transient-failure test |
|---|---|
| `search_emails` | `test_search_emails_transient_failure` |
| `get_categories` | `test_transient_failure_then_success`, `test_transient_failure_retry_limit` |
| `update_categories` | `test_write_retry_before_save`, `test_write_timeout_after_save`, `test_write_retry_exhausted_no_change` |
| `check_timeline` | `test_check_timeline_transient_failure`, `test_check_timeline_retry_exhausted` |
| `update_timeline` | `test_timeline_retry_before_save`, `test_timeline_timeout_after_save`, `test_timeline_retry_exhausted_no_change` |

### 5.3 The 16 cases

| Cases | How they are verified |
|---|---|
| 1–10, 12, 13 | Agent tests with MockModel + real tools + real policy (`test_classification.py`). |
| 11 | The transient trace (`test_traces.py`, `test_agent.py`). |
| 14 | Timeline integration with ScriptedModel (`test_timeline_flow.py`). |
| 15–16 | Timeline integration with ScriptedModel (`test_case_15_exam_without_date_adds_no_event`, `test_case_16_invitation_is_not_added_to_the_timeline`). Case 15: `check_timeline` finds no date in e004 and a guessed date is denied, so no event is saved and the user gets a report. Case 16: `"meeting"` is not a valid type (`submission` / `exam` only), so the write gets `invalid_input` and nothing is saved. The tests prove that no event *can* be saved; the model's own decision is scripted (section 7). |

Proposal §10 also describes an evaluation in which each of the 16 cases runs 3 times
with the real model (target 14/16). **That evaluation was not run in Milestone 1**, so
no accuracy figure is reported.

## 6. Changes from the approved proposal

| Proposal v4 | Implemented in Milestone 1 | Reason |
|---|---|---|
| Timeline tools and cases 14–16 belong to checkpoint B | Implemented, registered and tested in M1 | The lecturer's feedback (01.12.2026) required all five tools of the proposal in M1. |
| Run budget: 150 decisions per run | 5 × N + 10 per run of N emails (10 per email unchanged) | A fixed 150 leaves almost no margin for the 36-email mailbox, which uses 142, and does not grow with the number of emails. The +10 reserve lets a run of one email still use its own limit of 10 (otherwise 5 × 1 = 5). |
| Timeline input: course, type, date, sources | Adds `title` (identity = course + type + title) and a code-created `event_id` | A course can have several deadlines (e.g. two assignments). Event ids must not come from the model. |
| `search_emails` input: subject, location | Adds `thread_id` | The proposal describes this tool as finding similar emails *or emails of the same thread*. |
| State check after a failed write: `get_categories` | `get_categories` logic for categories, `check_timeline` logic for the timeline, plus a memory snapshot comparison | The timeline write needs the same "no false success" guarantee. The snapshot also detects partial or unexpected changes. |
| "No results" listed as a failure of `search_emails` | An empty list is a normal `ok` result | Finding nothing is information for the model, not an error. |
| Rejected proposal returns after "3 new messages on the same topic since the rejection" | 3 distinct emails not used in the rejected proposal | The user rejects later in the CLI, outside a run, and memory does not record which emails had arrived at that moment (section 7). |
| Code flags an external sender as a hint | Not implemented | The ad decision is by content (MockModel: subject keywords). The sender hint is optional and planned for M2. |
| Cases 14–16 examples (submission 15.12 → 20.12; meeting) | Dataset emails with the same expected decision: 14 = exam e003 (20.01.2027) → e005 (25.01.2027); 15 = e004; 16 = e038 (ceremony invitation) | All cases use emails from `data/emails.json`, so tests and labels refer to real data. |
| Model with function calling (free tier) | MockModel by default; Gemini adapter optional | Tests and the default Colab run need no key (milestone rule). Gemini was tried in Colab (sections 3 and 7). |

LangGraph is not used in M1; the lecturer moved it to M2. The agent loop is our own
code, as in the proposal.

## 7. Known limitations

- **Mock model.** MockModel finds the topic from fixed subject keywords. It is a
  deterministic stand-in, so tests and traces are repeatable, and it does not prove
  semantic accuracy. MockModel has no timeline rules: timeline decisions are tested
  with ScriptedModel, and the CLI timeline demo uses scripted requests.
- **Cases 15–16** are tested with ScriptedModel: the tests prove that no event can be
  saved, but the decision itself is scripted (section 5.3).
- **Arrival position** comes from the email date and file order of the dataset. This
  fits the synthetic dataset (fixed dates, processed in this order). A real mailbox
  would need recorded arrival times, planned for M2 together with the rejection
  check below. An email that is not in the dataset (a test fixture) has no position
  and is not restricted.
- **Re-proposal after a rejection** requires 3 distinct emails not used in the
  rejected proposal, but it does not check that they arrived after the rejection.
  Recording the arrived emails at the time of a rejection is planned for M2.
- **Pending proposal scope.** Later emails of the same topic get the existing proposal
  back (no duplicate), but they are not added to it. On approval, only the original
  emails move to the new sub-category. The `RunState` record of such a reused proposal
  lists the emails of the current request, while the saved proposal keeps its original
  emails; approval always uses the saved proposal.
- **Clarification.** A `clarify` outcome (e033) ends the email with a question to the
  user, and the email stays in unclassified. The CLI has no command to answer it, so
  processing cannot continue from the answer.
- **Semantic checks.** The gate checks structure, ownership, distinct evidence and that
  the date appears in the source. Whether emails are really related, and whether a date
  belongs to this event, is the model's responsibility. A conflicting date that the
  code cannot resolve is left to a model clarification.
- **Source chronology** uses the email date (one-day resolution). Two sources from the
  same day cannot prove which one is newer.
- **Gemini** is optional and was tried once in Colab (30.11.2026, first 3 `user_a`
  emails). It reached the same final decisions as the mock in more steps (4 / 6 / 9
  instead of 3 / 6 / 3), because it repeated identical tool calls. The 10-decision
  limit stops such loops. `gemini-3.8-flash` was overloaded at that time (HTTP 503);
  the agent stopped those emails with `model_error` and continued.
- **Recovery** detects unexpected or partial changes and stops, but there is no
  automatic rollback.
- **Concurrency.** Memory is one JSON file per user with atomic saves, but there is no
  locking: one process at a time.
- **Timeouts.**
  - A timed-out read thread may keep running (reads never write).
  - Process start and cleanup can add time beyond the 10-second result timeout.
  - Termination of a slow write is tested before a delayed save, not during the atomic save itself.
- **CLI.**
  - Choosing a user is a local session choice, not authentication.
  - `--run` processes the selected mailbox again instead of only new emails.
  - There is no separate command for editing a timeline event by hand; manual events
    come from fixtures and the demo.

## 8. Contribution

| Area | Hadeel Zoabi | Loreen Ballan |
|---|---|---|
| Tools: contracts, input models, the 5 tool implementations, date parsing (`tools.py`, `timeline_utils.py`) | ✔ | |
| Permission gate, approve / reject, revalidation (`permissions.py`) | ✔ | |
| Timeout, retry, write recovery, attempts (`run_tool`) | ✔ | |
| CLI and isolated demo (`cli.py`) | ✔ | |
| State & memory schemas incl. timeline models, `apply_event`, persistence (`state.py`) | | ✔ |
| Context strategies and the full vs reduced comparison | | ✔ |
| MockModel, ScriptedModel, Gemini adapter, agent loop, budgets, traces | | ✔ |
| Labels for the 16 cases, demo notebook | | ✔ |
| Tests | tools, permissions, CLI, part of the Gemini tests | state, agent, classification, context, timeline integration, labels, traces, data |
| Synthetic emails | e001–e020 | e021–e040 |
| Proposal, shared interface decisions, test-case design, reviews of each other's pull requests | shared | shared |
| README, this document, AI usage appendix | README sections on tools, permissions, CLI and related limitations; Milestone 1 section on tools, validation and permissions; own AI usage entries | overall structure and remaining sections; own AI usage entries |

Both of us reviewed and ran the merged code. Each of us can explain all of it.
The use of AI assistants is documented in `docs/ai_usage.md`.
