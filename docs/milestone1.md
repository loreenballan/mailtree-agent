# MailTree AI – Milestone 1 documentation

**Hadeel Zoabi · Loreen Ballan** · Submitted commit: `<TODO 02.12: full commit ID>`

Milestone 1 = classification (proposal v4, cases 1–13) and timeline management: tools `search_emails`, `get_categories`, `update_categories`, `check_timeline`, `update_timeline`, the permission gate, State & memory, human approval, and timeout & retry handling.

## 1. Execution decision and result

**Who decides.** The model only *proposes* one decision per step:
`tool` (name + args), `final` (answer) or `clarify` (question). It decides from
its context, built by `build_context(..., "notes")`: system prompt, category
tree, one-line notes of earlier emails, the new email (as data) and the tool
results of this run. The **code decides what actually runs** (`src/agent.py`):

1. `parse_decision` validates the decision (pydantic, extra fields rejected).
2. Only tools in `TOOL_CONTRACTS` run (allowlist); other names → `unknown_tool`.
3. `run_tool` validates the arguments; `user_id` comes from the session, never
   from the model.
4. Writes pass `authorize()` inside `update_categories` → ALLOW (done),
   NEEDS_APPROVAL (`pending` + `proposal_id`), DENY (`permission_denied`).

**What follows.** Every result (also an error) is added to `RunState` with
`apply_event` and the model sees it in the next decision. A `pending` result
is recorded in `RunState.pending_proposals` and in the trace; the write is not
done, and only the user can approve (there is no approve tool for the model).
A pending result without a `proposal_id` is rejected (`invalid_tool_result`).
**Stop conditions:** final, clarify, 10 decisions per message, 5 × N + 10 per run of N messages,
model error. Retries happen only inside `run_tool`; the agent never retries.

**Result (normal run, `docs/traces/normal_run.jsonl`).** All 36 emails of
`user_a` in arrival order, MockModel, real tools, empty memory at the start
(`python -m src.make_traces`): 142 decisions (run budget 5 × 36 + 10 = 190), 0 stopped,
23 writes done, 9 pending results (4 proposals), 0 errors. 3 main categories opened at the 3rd
distinct message (מלגות, מזכירות, קורסים), 5 ads, 1 clarification (e033),
1 duplicate not counted (e023), sub-category proposals for the 4 courses
waiting for the user, 0 sub-categories created without approval. Example (e003):
`get_categories` → `search_emails("מבני נתונים")` finds e001, e002 →
`open_main("קורסים")` done → `get_categories` → `propose_sub` → pending
(proposal id from the tool) → final.

**Transient failure (`docs/traces/transient_failure.jsonl`).** First 8 emails,
real `run_tool`, injected timeouts: a read times out once → retry ok; a write
times out once → state check (`applied: False`) → retry ok; a write times out
twice → `tool_failed`, e026 stops with "no change made" and stays unclassified;
the next emails are processed as usual.

## 2. State schema and rationale

| Part | Where | Fields |
|---|---|---|
| `RunState` – one message being processed | memory only, key `thread_id = "<user_id>:<message_id>"` | `user_id`, `message_id`, `step`, `retries`, `tool_results`, `pending_proposals`, `error` |
| `MailboxMemory` – between runs, one per user | `data/runtime/<user_id>.json` (gitignored) | `categories` (id, name, parent_id), `assignments` (message → category + `manual`), `proposals` (id, action, messages, target, name, status) |

**Why this way.**
- `RunState` is frozen; the only way to change it is `apply_event`
  (decision / tool_result / retry / proposal / error). The 11th decision of a
  message → `budget_exhausted` (tested there); the run budget is checked in
  `agent.py`. Tool retries are inside `run_tool` (one retry, a 2nd failure →
  `tool_failed`), so the agent does not use the `retry` event.
- Memory is namespaced by `user_id`, and `user_id` comes from the session.
  A file of another user, or an invalid id, is refused before it becomes a path.
  Saving is atomic (temp file + replace).
- The memory validator checks the tree rules (2 levels, ≤ 6 mains, ≤ 3 subs,
  no subs under פרסומות) as a last line of defence; `authorize()` is the gate.
- Not saved: copies of email bodies (only ids and fingerprints).

**Two conversations do not mix** (tests): `test_run_states_of_two_users_do_not_mix`,
`test_user_a_memory_not_visible_to_user_b`, `test_saving_user_b_does_not_change_user_a`,
`test_runs_of_two_users_do_not_mix`, `test_memory_of_another_user_is_refused`.

## 3. Full vs reduced context

Question (case 3): e023 arrives in `user_a`. Is it a duplicate of an earlier
message? Correct: yes, of e021. Answered by a deterministic mock that reads only
the context text (`python -m src.compare_context`).

| Strategy | Earlier emails | Chars | ≈ Tokens | Answer | Correct | Lost |
|---|---|---|---|---|---|---|
| full | 3 | 2089 | 522 | e021 | yes | nothing |
| last_n (N=2) | 2 | 1713 | 428 | not a duplicate | no | e021 |
| notes | 3 | 1574 | 393 | e021 | yes | bodies (fingerprint kept) |

The gap grows with the mailbox: at the last `user_a` email (e036) the context
is 8765 chars (full), 5315 (notes), 1507 (last_n). **Conclusion:** `last_n`
loses the older message that makes e023 a duplicate; `notes` is the smallest
context that still answers correctly, so the agent uses `notes`.

**Gemini run** (Colab, `gemini-3.5-flash-lite`, free tier, temperature 0, one
run on 30.11.2026): same question, same contexts → full `e021` (yes), last_n
`not a duplicate` (no), notes `e021` (yes) – the same answers as the mock.
The agent with Gemini on the first 3 `user_a` emails (empty memory) reached the
same final decisions as the mock (all stay in unclassified, fewer than 3
distinct messages), but in more steps (4 / 6 / 9 vs 3 / 6 / 3) because it
repeated identical tool calls. `gemini-3.8-flash` failed at that time (HTTP 503
and read timeouts); the agent stopped those messages with `model_error` and
continued.

## 4. Tools, validation and permissions

### 4.1 Tool contracts

Each tool has a name, description, input schema and structured output schema. Only implemented tools are registered in `TOOL_CONTRACTS`.

| Tool | Type | Purpose |
|---|---|---|
| `search_emails` | Read | Search the current user's emails by subject, thread ID or category location. Returns up to 10 matching messages. |
| `get_categories` | Read | Retrieve the current category tree and email assignments, including manual assignment flags. |
| `update_categories` | Write | Create main categories, propose subcategories and assign emails to existing categories. |

The contracts for `check_timeline` and `update_timeline` have also been prepared, including strict input validation models. They are not registered or available to the model until their implementations and permission checks are complete.

### 4.2 Input validation

Each registered tool has a dedicated Pydantic input model. Arguments are validated before execution, including required fields, supported actions, field types and action-specific constraints.

Extra fields are rejected. The model cannot supply `user_id`; it is obtained exclusively from the trusted session state.

All results returned by `run_tool` follow a structured success or error format and include an ordered `attempts` list.

### 4.3 Permission gate

Every category write must pass `authorize(action, state, memory)` before modifying persistent memory.

| Verdict | Meaning |
|---|---|
| `ALLOW` | The operation satisfies the permission rules and may be executed. |
| `NEEDS_APPROVAL` | The operation requires an explicit user decision. A pending proposal is saved instead of executing the requested change. |
| `DENY` | The operation is forbidden and must not modify memory. |

The permission gate enforces mailbox ownership, valid category targets, distinct email evidence, category limits and protection of manual assignments.

Main category creation requires at least three distinct related emails and an available main category slot. Subcategory creation requires human approval. Changing a manual assignment also requires human approval.

The model cannot approve its own proposals. Trusted approval and rejection functions record the user's decision. Approved proposals receive an `approval_id`, while both approved and rejected proposals receive a UTC `decided_at` timestamp.

Pending subcategory proposals are deduplicated by parent category and normalized name, preserving the original proposal scope. Manual assignment proposals additionally require matching message IDs.

Category proposal matching and recovery explicitly check `tool == "update_categories"` to prevent mixing category proposals with timeline proposals.

### 4.4 Timeout and retry policy

Each tool attempt has a configured 10-second result timeout. At most one additional attempt is allowed following a transient failure.

Retries are handled exclusively inside `run_tool` and do not consume additional model decisions.

| Failure | Retry policy |
|---|---|
| `timeout` | Retryable, subject to state verification for writes. |
| `invalid_input` | Not retryable. |
| `permission_denied` | Not retryable. |
| `unknown_tool` | Not retryable. |
| `not_found` | Not retryable. |
| `data_error` | Not retryable in the current implementation. |
| `state_check_failed` | Stop without another write attempt. |

Read-only tools execute using `ThreadPoolExecutor` to reduce execution overhead. Write tools execute in separate processes using `multiprocessing`, allowing the worker to be terminated and joined before persistent state is checked.

### 4.5 Persistent state verification

Before retrying a failed write, the tool dispatcher reloads the user's saved memory and checks whether the requested operation has already been applied.

- If the requested update is already saved, return `done` without another write.
- If a matching pending proposal is saved, return `pending` with its existing proposal ID.
- If the requested result is absent and the memory snapshot is unchanged, allow the remaining retry.
- If the memory cannot be verified or has changed unexpectedly, stop without retrying.

The message `no change made` is returned after exhausted transient write attempts only when persistent memory has been checked and found unchanged.

### 4.6 Attempts tracking

Every result from `run_tool` contains an ordered `attempts` list. For example, a transient write failure followed by successful recovery through a second execution:

```json
[
    {
        "attempt": 1,
        "status": "error",
        "code": "timeout",
        "transient": true
    },
    {
        "state_check": "get_categories",
        "applied": false
    },
    {
        "attempt": 2,
        "status": "ok"
    }
]
```

Invalid requests rejected before tool execution have an empty attempts list.

### 4.7 Testing and performance

Transient failures are simulated in automated tests using short timeouts and injected failures rather than waiting for the full production timeout.

Tests cover retry limits, permanent failures, persistent write recovery, pending proposal recovery, unchanged memory verification, execution routing and proposal type separation.

| Verification stage | Passed tests | Duration |
|---|---:|---:|
| Windows before execution optimization | 162 | 140.87s |
| Windows after execution optimization | 164 | 22.24s |
| Google Colab after execution optimization | 164 | 16.30s |
| Windows after slow-write termination test | 165 | 25.65s |
| Windows after timeline contract preparation | 190 | 26.73s |

The initial execution optimization reduced Windows test execution time by approximately 84.2%.

Timeline tests currently cover contracts, input validation, registration restrictions and proposal type separation, not complete timeline execution.

## 5. Known limitations

- The MockModel finds the topic from fixed subject keywords (deterministic
  stand-in for the real model). Gemini is used only when a key is set.
- `search_emails` searches the whole mock dataset, including emails that have
  not arrived yet in a run; the model counts only emails in its notes.
- A later message of a course that already has a pending sub-category
  proposal gets the same proposal back (no duplicate: 9 pending results, 4
  proposals in the normal run), but it is not added to that proposal, so on
  approval only the original messages move to the new sub-category.
- A rejected proposal may return with 3 distinct emails not used in it; the
  mock emails have fixed dates, so "arrived after the rejection" is not checked.
<!-- TODO (Hadeel): tool limitations; TODO 02.12: final check of this list. -->

- Semantic relatedness between emails remains the model's responsibility; the permission gate verifies structural rules, ownership and distinct evidence.
- A timed-out read thread may continue running after the caller receives a timeout. Current read tools do not modify persistent memory.
- The configured timeout limits result waiting; process startup and cleanup may add execution time.
- Persistent memory uses atomic JSON writes but does not provide locking for concurrent independent writers.
- The slow-write termination test verifies termination before a delayed save, not interruption during the atomic save itself.
- The timeline data models and tool contracts are prepared, but timeline execution and permission checks are not yet implemented.

## 6. Contribution

<!-- TODO (both, 02.12): final table. -->

| Part | Hadeel | Loreen |
|---|---|---|
| Tools, contracts, validation, permissions, CLI | ✔ | |
| State, memory, context, comparison | | ✔ |
| Model adapters, agent loop, traces | | ✔ |
| Emails | e001–e020 | e021–e040 |
| Cases 1–13, docs, review | shared | shared |
