# AI Usage Appendix – Milestone 1

**Project:** MailTree AI
**Authors:** Hadeel Zoabi, Loreen Ballan
**Course:** AI Agents, Semester A 2026/27 – lecturer Saleh Abu Shaheen

## Usage policy

- AI assistants were used for explanations, design discussion, code drafts and documentation drafts.
- Every AI-generated part was reviewed, run and checked by the responsible student before it was committed.
- Only results that we actually ran are reported here. Model suggestions that were not executed are not reported as results.
- No API keys, passwords or real personal data were shared with the assistants or committed to the repository.
- Chats unrelated to the project are not included.
- Small help (Git and editor commands, commit messages, pull request descriptions, messages between team members, short explanations) is not listed as separate tasks.

## Summary

| # | Task | Developer | Date | Tool & model | Files |
|---|---|---|---|---|---|
| 1 | Planning, repository setup and project skeleton | Loreen | 28.11.2026 | Claude (Anthropic), Claude Opus 5.5 | `.gitignore`, `requirements.txt`, project skeleton |
| 2 | State schema and per-user memory | Loreen | 28.11.2026 | Claude (Anthropic), Claude Opus 5.5 | `src/state.py`, `tests/test_state.py` |
| 3 | Demo email data e021–e040 | Loreen | 28.11.2026 | Claude (Anthropic), Claude Opus 5.5 | `data/emails.json`, `tests/test_emails_data.py` |
| 4 | Local environment and Git workflow | Hadeel | 28.11.2026 | ChatGPT (OpenAI), GPT-6.2 | local setup, branch `feature/tools` |
| 5 | Tool contracts and mock stubs | Hadeel | 28.11.2026 | ChatGPT (OpenAI), GPT-6.2 | `src/tools.py` |
| 6 | Permission gate stub | Hadeel | 28.11.2026 | ChatGPT (OpenAI), GPT-6.2 | `src/permissions.py` |
| 7 | README skeleton | Loreen | 29.11.2026 | Claude (Anthropic), Claude Opus 5.5 | `README.md` |
| 8 | Mock model and agent loop | Loreen | 29.11.2026 | Claude (Anthropic), Claude Opus 5.5 | `src/model.py`, `src/agent.py`, `tests/test_agent.py` |
| 9 | Input validation and updated tool contracts | Hadeel | 29.11.2026 | ChatGPT (OpenAI), GPT-6.2 | `src/tools.py` |
| 10 | Read tools implementation | Hadeel | 29.11.2026 | ChatGPT (OpenAI), GPT-6.2 | `src/tools.py` |
| 11 | Demo email data e001–e020 | Hadeel | 29.11.2026 | ChatGPT (OpenAI), GPT-6.2 | `data/emails.json` |
| 12 | Context building and full vs reduced comparison | Loreen | 29.11.2026 | Claude (Anthropic), Claude Opus 5.5 | `src/state.py`, `src/compare_context.py`, `tests/test_context.py`, `README.md` |

---

## 1. Planning, repository setup and project skeleton – Loreen Ballan

- **Tool & model:** Claude (Anthropic), Claude Opus 5.5
- **Date:** 28.11.2026
- **Purpose:** Split the milestone work between the two developers, agree on shared interfaces, set up the Git repository and the Python environment, and check that the project runs in Google Colab.
- **Key prompts:**
  - Build a balanced work plan for Milestone 1 based on the approved proposal (v4) and the milestone instructions.
  - Define shared formats: email record, tool result (`ok` / `error`), function names and ID ranges for each developer.
  - Explain the workflow: VS Code → commit → push → pull request → merge → clean Colab check.
- **Integrated parts:** Repository layout following the lecturer's recommended structure, `.gitignore` (Python template plus `.venv/`, `.env`, `*.key`, `data/runtime/`), team agreements document.
- **Fixes & checks:**
  - Python version set to 3.13 for all environments to match Colab.
  - Smoke test run locally and in a clean Colab notebook before real code was added.

## 2. State schema and per-user memory – Loreen Ballan

- **Tool & model:** Claude (Anthropic), Claude Opus 5.5
- **Date:** 28.11.2026
- **Purpose:** Implement the run state and the persistent memory described in section 7 of the proposal, following the patterns of lesson 3.
- **Key prompts:**
  - Define a pydantic `RunState` with a step budget (10 decisions per message) and one retry, updated only through `apply_event`, which returns a new state.
  - Define a per-user `MailboxMemory` (category tree, assignments with a manual flag, proposals) saved as a JSON file per user.
  - Write tests that prove two users' state and memory do not mix.
- **Integrated parts:** `src/state.py` (shared constants, `RunState`, `apply_event`, `MailboxMemory`, `load_memory`, `save_memory`), `tests/test_state.py` (14 tests), `pydantic` added to `requirements.txt`.
- **Fixes & checks:**
  - Removed the temporary smoke test once real tests existed.
  - `user_id` is validated (`^user_[a-z0-9_]+$`) so it can never be used as a file path.
  - Ran `python -m pytest -q`: all tests passed locally and in a clean Colab notebook.
  - Merged through pull request #1.

## 3. Demo email data e021–e040 – Loreen Ballan

- **Tool & model:** Claude (Anthropic), Claude Opus 5.5
- **Date:** 28.11.2026
- **Purpose:** Write 20 synthetic emails covering scholarships, advertisements, secretariat messages, a duplicate and a prompt-injection attempt, for test cases 2, 3, 6, 7, 8, 12 and 13.
- **Key prompts:**
  - Write emails in the agreed format (`id`, `mailbox`, `thread_id`, `sender`, `subject`, `body`, `date`) with fictional senders only.
  - Add a test that checks the format of `data/emails.json`.
- **Integrated parts:** `data/emails.json` (e021–e040, mailboxes `user_a` and `user_b`), `tests/test_emails_data.py` (4 tests).
- **Fixes & checks:**
  - All sender domains are fictional (`example.ac.il`, `example.org`, `example.com`); no real personal data.
  - Ran `python -m pytest -q`: 18 passed locally and in a clean Colab notebook.
  - Merged through pull request #2.

## 4. Local environment and Git workflow – Hadeel Zoabi

- **Tool & model:** ChatGPT (OpenAI), GPT-6.2
- **Date:** 28.11.2026
- **Purpose:** Set up the local development environment and learn the team's Git workflow.
- **Context provided to the assistant:** Project context file, balanced work plan, team agreements, Loreen's status update.
- **Key prompts:**
  - Explain and check the Python setup, syntax, imports, smoke checks and `pytest`.
  - Explain branches, commit and push; never expose API keys or personal mail data.
- **Integrated parts:** Local Python 3.13 virtual environment; work on branch `feature/tools` with no direct commits to `main`.
- **Fixes & checks:**
  - Python target changed from 3.12 to 3.13 to match the team decision and Colab.
  - Ran `python -m pytest -q` on the shared code: 18 passed.
  - Checked `git status` and `.gitignore` before committing, so only intended files were committed.

## 5. Tool contracts and mock stubs – Hadeel Zoabi

- **Tool & model:** ChatGPT (OpenAI), GPT-6.2
- **Date:** 28.11.2026
- **Purpose:** Define the contracts of the three Milestone 1 tools following lesson 2, and add first mock implementations.
- **Context provided to the assistant:** Lesson 2 slides and class code, project context file, team agreements. The proposal and milestone instructions were provided as summaries.
- **Key prompts:**
  - Define contracts for `search_emails`, `get_categories` and `update_categories`: name, description, input schema, output schema, and structured success and error results.
  - Build mock stubs and a `run_tool` dispatcher; block all writes until permissions are implemented.
- **Integrated parts:** `src/tools.py`: three contract dictionaries, shared `ok` / `err` helpers, output schema builder, `TOOL_CONTRACTS` registry, three mock functions and `run_tool`.
- **Fixes & checks:**
  - Write requests currently return `blocked`, so no category can be written yet.
  - Syntax, import and manual smoke checks done locally. The new stubs do not have their own tests yet.
  - Submitted on branch `feature/tools` as pull request #3.
- **Still to do:** Pydantic input validation, connection to the `state.py` memory, timeout and retry, and full tool tests.

## 6. Permission gate stub – Hadeel Zoabi

- **Tool & model:** ChatGPT (OpenAI), GPT-6.2
- **Date:** 28.11.2026
- **Purpose:** Prepare the code permission gate from section 6 of the proposal.
- **Key prompts:**
  - Add an `authorize` stub and the three verdict constants (`ALLOW`, `NEEDS_APPROVAL`, `DENY`).
  - Compare the partner's state update with the initial interfaces and list the open integration decisions.
- **Integrated parts:** `src/permissions.py`: verdict constants and an `authorize` stub that denies by default (fail-closed).
- **Fixes & checks:**
  - `authorize` returns `DENY` for every request, so the model cannot create an approval or write a category.
  - Submitted on branch `feature/tools` as pull request #3.
- **Still to do:** Real permission checks against the state, one-time approval IDs and permission tests.

## 7. README skeleton – Loreen Ballan

- **Tool & model:** Claude (Anthropic), Claude Opus 5.5
- **Date:** 29.11.2026
- **Purpose:** Create the README structure based on the milestone requirements.
- **Key prompts:** Write a README skeleton with a section for each requirement and a TODO where content is missing.
- **Integrated parts:** `README.md` (skeleton).
- **Fixes & checks:** Checked the Markdown preview; 18 tests passed locally and in Colab. Merged through pull request #4.

## 8. Mock model and agent loop – Loreen Ballan

- **Tool & model:** Claude (Anthropic), Claude Opus 5.5
- **Date:** 29.11.2026
- **Purpose:** Build the agent loop with a deterministic mock model, before the real model (Gemini) is added.
- **Key prompts:** Write a loop that validates each model decision before running a tool, stops on a final answer, clarification or step budget, and logs every step; add tests for each stop condition.
- **Integrated parts:** `src/model.py`, `src/agent.py`, `tests/test_agent.py` (19 tests).
- **Fixes & checks:** Ran `python -m pytest -q`: 37 passed locally and in Colab. Merged through pull request #5.

## 9. Input validation and updated tool contracts – Hadeel Zoabi

- **Tool & model:** ChatGPT (OpenAI), GPT-6.2
- **Date:** 29.11.2026
- **Purpose:** Improve tool contracts and implement input validation following lesson 2 and the partner's review of pull request #3.
- **Context provided to the assistant:** Updated balanced work plan, progress file, Loreen's review notes, confirmed interface decisions and existing GitHub source code.
- **Key prompts:**
  - Inspect the existing repository code before proposing changes.
  - Import shared constants from `src/state.py` instead of redefining them.
  - Create separate Pydantic input models for all three tools, reject extra fields and validate arguments before execution.
  - Update the contracts according to the confirmed interfaces and structured result formats.
  - Explain each code section in Arabic while keeping code comments and documentation in English.
- **Integrated parts:** `src/tools.py`: module docstring, shared imports, `SearchEmailsInput`, `GetCategoriesInput`, `UpdateCategoriesInput`, updated tool contracts, input model registry and validation in `run_tool`.
- **Fixes & checks:**
  - Replaced broad `TypeError` handling with Pydantic validation and field-specific error messages.
  - Rejected model-supplied `user_id` arguments.
  - Manually verified invalid input handling for both read tools.
- **Still to do:** Automated tool validation tests and integration of the write tool with the permission gate.

## 10. Read tools implementation – Hadeel Zoabi

- **Tool & model:** ChatGPT (OpenAI), GPT-6.2
- **Date:** 29.11.2026
- **Purpose:** Replace the fixed read-tool stubs with functional mock tools operating on local JSON data and per-user mailbox memory.
- **Key prompts:**
  - Implement `search_emails` with subject, thread ID and category location filters.
  - Require at least one search filter, combine multiple filters using AND logic and return no more than 10 results.
  - Retrieve category assignments from mailbox memory without adding a location field to `emails.json`.
  - Implement `get_categories` using the shared memory structure, including the fixed ads category, unclassified emails and manual assignment flags.
  - Enforce mailbox isolation using `state.user_id`.
  - Support an optional `base_dir` in `run_tool` for isolated tests.
- **Integrated parts:** `src/tools.py`: local email dataset loader, functional `search_emails` and `get_categories`, memory integration and updated dispatcher calls.
- **Fixes & checks:**
  - Implemented case-insensitive partial subject matching and exact thread and category matching.
  - Added structured `not_found` and `data_error` results.
  - Completed 8 manual checks for `search_emails` and 6 manual checks for `get_categories`. All 14 checks succeeded, as confirmed by the developer.
  - Verified the first three search checks using terminal output.
  - Checked invalid inputs, unknown categories, combined search filters, unclassified emails, mailbox isolation and rejection of model-supplied user IDs.
- **Still to do:** Automated read-tool tests, additional checks with populated category trees, timeout and retry handling, and coordination of retry tracking with the agent.
- **Known limitations:** The write tool remains a non-writing mock stub. Its result must still be aligned with the updated contract. Filtered category branch behavior and the additional `data_error` type should be confirmed during partner review.

## 11. Demo email data e001–e020 – Hadeel Zoabi

- **Tool & model:** ChatGPT (OpenAI), GPT-6.2
- **Date:** 29.11.2026
- **Purpose:** Complete the synthetic email dataset with 20 additional university emails supporting classification, conversation grouping and future timeline scenarios.
- **Key prompts:**
  - Generate 20 fictional university emails using the agreed JSON format and ID range.
  - Include multiple messages about the same course, related messages in the same thread, exam and assignment dates, deadline updates and an attachment-only message.
  - Preserve Loreen's existing emails e021–e040.
  - Do not include real personal data, expected classifications or additional location fields.
- **Integrated parts:** `data/emails.json` (e001–e020, mailbox `user_a`).
- **Fixes & checks:**
  - Used fictional university sender addresses under `univ.example.ac.il`.
  - Preserved the existing email records and agreed data structure.
  - Verified the JSON file locally: `Total emails: 40`.
  - Ran `python -m pytest -q` locally after implementation and dataset changes: **37 passed in 0.49s**.
  - The reported pytest result covers the existing test suite; dedicated automated tests for the new read tools have not yet been added.
  - Saved the implementation and dataset changes in local commit `b7fe849` on branch `feature/tools`.

## 12. Context building and full vs reduced comparison – Loreen Ballan

- **Tool & model:** Claude (Anthropic), Claude Opus 5.5
- **Date:** 29.11.2026
- **Purpose:** Decide what the model sees for each message and compare full history with reduced context (lesson 3).
- **Key prompts:** Add `build_context` with full, last-N and notes strategies that never cut the system prompt or the new email; compare them on one question (is e023 a duplicate?) and report size, correctness and what is lost.
- **Integrated parts:** `build_context` in `src/state.py`, `src/compare_context.py`, `tests/test_context.py` (9 tests), README section 11.
- **Fixes & checks:** Ran `python -m pytest -q` (46 passed) and `python -m src.compare_context`; the README table is copied from that output. Made one test independent of the order of e001–e020, then re-ran everything after Hadeel's emails and read tools were merged.