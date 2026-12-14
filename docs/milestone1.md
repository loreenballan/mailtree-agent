# MailTree AI – Milestone 1 documentation

**Hadeel Zoabi · Loreen Ballan** · AI Agents, Semester A 2026/27

Scope: classification (cases 1–13), timeline (14–16). Baseline `6366e91` (`milestone-1`): 324 tests passed on Windows and clean Colab (04.12.2026), with mock/scripted models and fake Gemini transport; no API key.

**Changes from proposal:** All five tools moved to M1 (feedback 01.12); LangGraph and external sender hint deferred to M2. Budget: 150 → 5 × N + 10 (scales with mailbox size). Timeline adds title/code-generated ID; search adds thread ID and allows empty results; recovery covers both writes. Cases 14–16 use equivalent dataset examples.

## 1. Execution decision and result

**The model proposes; the code decides.** Decisions (`tool`, `final`, `clarify`) use the prompt, tree, history notes, current email (data, not instructions) and tool results. Code validates decisions/arguments, enforces the tool allowlist, session user ID and arrived evidence. `authorize()` returns ALLOW (done), NEEDS_APPROVAL (pending proposal ID) or DENY (no write).

Results enter `RunState` for the next decision. Only the CLI user approves/rejects; pending is not an applied change. Stops: final, clarify, 10 decisions/email, 5 × N + 10/run, model error or exhausted retry. Internal `run_tool` retries consume no decisions.

**Normal trace:** 36/36 emails (`user_a`), 142/190 decisions, 0 stopped, 23 completed writes, 9 pending results (4 distinct proposals), 0 errors. Three mains opened at the third distinct email; 5 ads; e033 clarification; e023 duplicate; e019 missing information; no unapproved subs. **Failure trace:** e021 read retry succeeds; e024 write retry succeeds after state check; e026 stops unchanged after two failures; next emails continue (`docs/traces/`).

**Timeline:** ScriptedModel + real tools: e003 creates exam (20.01.2027), e005 updates it (25.01.2027); manual events require approval. Cases 15–16 test missing date/invalid type. Labels hold 16 expected cases, never read by the agent.

## 2. State schema and rationale

**RunState:** Per email: thread/user/message IDs, step, retries, results, pending proposals, error. Frozen; updates via `apply_event`.
**MailboxMemory:** Per-user JSON: user ID, categories, assignments (manual flag), proposals, timeline. Survives runs/approvals; session IDs, atomic saves and validation protect it. Isolation tested (runs, memory, timeline, approvals). Fingerprints detect duplicates; bodies not saved.

## 3. Full vs reduced context

Is e023 a duplicate of e021? Actual mock run (`python -m src.compare_context`):

| Strategy | Emails / chars | Answer (correct?) | Lost |
|---|---|---|---|
| Full | 3 / 2089 | e021 (yes) | Nothing |
| Last N (2) | 2 / 1713 | Not duplicate (no) | e021 |
| Notes | 3 / 1574 | e021 (yes) | Bodies only |

Notes keep fingerprints and the correct answer with ~25% less text. One Gemini run (30.11.2026) matched; not a general accuracy evaluation.

## 4. Tools, validation and permissions

All five tools have input/output contracts, strict Pydantic validation, structured JSON, ordered `attempts`, and valid/invalid/transient-failure tests. Reads: `search_emails`, `get_categories`, `check_timeline`; writes: `update_categories`, `update_timeline`.

Gate: ownership, arrived evidence (date/file order), 6 mains/3 subs each (none under ads), 3 distinct emails for new categories; approval for subs/manual changes. Timeline: exams/submissions only, explicit source date, newer evidence for updates, preserved identity/sources, no duplicates. CLI revalidates approvals; records one-time ID and decision time.

10-second result timeout; one transient retry. Reads: threads; writes: processes. State checks recover saved writes/proposals, retry only if unchanged, stop further writes if uncertain. All attempts traced.

## 5. Known limitations

MockModel uses subject keywords; timeline uses ScriptedModel. Cases 15–16 verify safeguards, not model accuracy. Real-model evaluation (14/16, three runs/case) not performed. Arrival filtering uses dataset order (unknown fixtures unrestricted); re-proposal checks unused distinct emails, not arrival after rejection; reused proposals retain original scope. Clarification ends the email (no resume). Semantic relevance/conflicting dates depend on the model; same-day sources cannot establish newer evidence. No locking/rollback; timed-out reads may continue. CLI lacks authentication/manual timeline editing and reprocesses the mailbox.

## 6. Contribution

| Hadeel Zoabi | Loreen Ballan |
|---|---|
| Tools, permissions, timeline utilities, retry/recovery, CLI; related tests and part of Gemini tests; emails e001–e020. | State, memory, models, context, agent, budgets, traces, labels, notebook; related integration tests; emails e021–e040. |

Shared: proposal, interfaces, tests, docs, PR reviews, verification. AI: `docs/ai_usage.md`.
