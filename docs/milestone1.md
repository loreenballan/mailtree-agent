# MailTree AI – Milestone 1 documentation

**Hadeel Zoabi · Loreen Ballan** · Submitted commit: `<TODO 02.12: full commit ID>`

Milestone 1 = classification only (proposal v4, checkpoint A): tools
`search_emails`, `get_categories`, `update_categories`, the permission gate,
State & memory, and cases 1–13.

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
23 writes done, 9 pending, 0 errors. 3 main categories opened at the 3rd
distinct message (מלגות, מזכירות, קורסים), 5 ads, 1 clarification (e033),
1 duplicate not counted (e023), sub-category proposals for the 4 courses
waiting for the user, 0 sub-categories created without approval. Example (e003):
`get_categories` → `search_emails("מבני נתונים")` finds e001, e002 →
`open_main("קורסים")` done → `get_categories` → `propose_sub` → pending
(proposal id from the tool) → final.

## 2. State schema and rationale

| Part | Where | Fields |
|---|---|---|
| `RunState` – one message being processed | memory only, key `thread_id = "<user_id>:<message_id>"` | `user_id`, `message_id`, `step`, `retries`, `tool_results`, `pending_proposals`, `error` |
| `MailboxMemory` – between runs, one per user | `data/runtime/<user_id>.json` (gitignored) | `categories` (id, name, parent_id), `assignments` (message → category + `manual`), `proposals` (id, action, messages, target, name, status) |

**Why this way.**
- `RunState` is frozen; the only way to change it is `apply_event`
  (decision / tool_result / retry / proposal / error). The limits live in one
  place and are tested there: the 11th decision → `budget_exhausted`, a 2nd
  retry → `retry_exhausted`.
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

<!-- TODO (Hadeel): contracts, validation, transient vs permanent errors,
timeout + one retry inside run_tool, authorize() rules. -->

## 5. Known limitations

- The MockModel finds the topic from fixed subject keywords (deterministic
  stand-in for the real model). Gemini is used only when a key is set.
- `search_emails` searches the whole mock dataset, including emails that have
  not arrived yet in a run; the model counts only emails in its notes.
- A pending sub-category proposal is reused only for the same set of messages;
  a later message of the same course creates another pending proposal
  (9 instead of 4 in the normal run). <!-- TODO: fix (dedupe by target + name) -->
- A rejected proposal may return with 3 distinct emails not used in it; the
  mock emails have fixed dates, so "arrived after the rejection" is not checked.
<!-- TODO (Hadeel): tool limitations; TODO 02.12: final check of this list. -->

## 6. Contribution

<!-- TODO (both, 02.12): final table. -->

| Part | Hadeel | Loreen |
|---|---|---|
| Tools, contracts, validation, permissions, CLI | ✔ | |
| State, memory, context, comparison | | ✔ |
| Model adapters, agent loop, traces | | ✔ |
| Emails | e001–e020 | e021–e040 |
| Cases 1–13, docs, review | shared | shared |
