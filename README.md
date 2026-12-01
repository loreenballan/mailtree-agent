# MailTree AI – Email Classification Agent

**Milestone 1 – Tools, State & Memory**

Loreen Ballan · Hadeel Zoabi

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/loreenballan/mailtree-agent/blob/main/notebooks/MailTree_demo.ipynb)

---

## 1. Overview

MailTree is an LLM agent that sorts a university student's mailbox into a small
two-level category tree. Messages from courses, the secretariat, scholarship
funds and advertisers arrive one by one. The agent decides, message by message,
which tools to call and what to do next.

Why an agent and not a single prompt:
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

Milestone 1 covers classification only (cases 1–13). The timeline extension is
planned for Milestone 2.

## 2. Repository layout

```
mailtree-agent/
├── src/
│   ├── state.py         # RunState, MailboxMemory, apply_event, load/save memory, context building
│   ├── tools.py         # tool contracts + run_tool (search_emails, get_categories, update_categories)
│   ├── permissions.py   # authorize(): ALLOW / NEEDS_APPROVAL / DENY
│   ├── model.py         # decision format, MockModel (default), get_model()
│   ├── gemini_model.py  # Gemini adapter (optional, needs a key)
│   ├── agent.py         # agent loop, approvals (pending), stop conditions, traces
│   ├── compare_context.py  # full vs reduced context comparison (section 11)
│   ├── make_traces.py   # writes docs/traces/ (python -m src.make_traces)
│   ├── fake_tools.py    # MOCK write tool (fast test double; demo + traces use run_tool)
│   └── cli.py           # terminal interface (tree, pending proposals, approve/reject)
├── tests/               # pytest tests per module
├── data/
│   ├── emails.json      # 40 synthetic emails (e001–e040)
│   ├── labels.json      # expected decision per case (never read by the agent)
│   └── runtime/         # saved memory per user (git-ignored)
├── docs/
│   ├── milestone1.md    # design document
│   ├── ai_usage.md      # AI usage appendix
│   └── traces/          # example run traces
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

No library versions were published for the course; `requirements.txt` pins the
versions we tested (local + Colab).

## 4. Running the tests

```bash
python -m pytest -q
```

All tests run with the **mock model** and need no API key and no network.
<!-- TODO (Hadeel): mention slow tests or special setup, if any -->

## 5. Running in Colab

1. Open the demo notebook ([`notebooks/MailTree_demo.ipynb`](notebooks/MailTree_demo.ipynb),
   or the **Open in Colab** badge at the top).
2. Runtime → Run all. The notebook clones the repo, installs the requirements,
   runs `pytest`, runs the agent on mailbox `user_a` with the mock model
   (from an empty memory) and prints the full vs reduced context comparison.
3. Optional: the last two cells run Gemini – 5a: the agent on the first 3
   `user_a` emails, 5b: the context comparison question (section 11). They are
   off by default (`USE_GEMINI = False`) and need the Colab Secret
   `GEMINI_API_KEY` (section 6).

## 6. Model: mock vs Gemini

- **Default: `MockModel`.** Deterministic classification rules (topic from fixed
  subject keywords), no key, used by all tests. `get_model("mock")`.
- **Gemini (optional):** `get_model("gemini")` (`src/gemini_model.py`).
  - Key: environment variable / Colab Secret `GEMINI_API_KEY`.
    Turn on "Notebook access" for this secret in the demo notebook only.
  - Model: `gemini-3.5-flash-lite` by default; change with env `GEMINI_MODEL`.
    Tried in Colab on 30.11.2026 (free tier): `gemini-3.5-flash-lite` answered;
    `gemini-3.8-flash` returned HTTP 503 (overloaded) and read timeouts.
  - Free tier only; temperature = 0; function calling with the 3 tool
    contracts (+ `final_answer`, `ask_clarification`).
  - Context: `build_context(..., "notes")` (section 11).
  - Standard library HTTP (`urllib`), so no extra package is needed.
  - Without a key, `get_model("gemini")` stops with a clear error; use the mock.

## 7. Tools

<!-- TODO (Hadeel): one-line description per tool, error types, retryable or not -->

| Tool | Type | Purpose | Errors |
|---|---|---|---|
| `search_emails` | read | find similar messages / same thread (≤ 10 results) | TODO |
| `get_categories` | read | current tree + assignments (also after a failed write) | TODO |
| `update_categories` | write | open main / propose sub / assign | TODO |

Result format:
```json
{"status": "ok", "data": {...}}
{"status": "error", "error": {"type": "...", "message": "...", "retryable": false}}
```

## 8. Permissions & approvals

<!-- TODO (Hadeel): authorize() rules for ALLOW / NEEDS_APPROVAL / DENY + one-time approval-id flow -->

## 9. CLI usage

<!-- TODO (Hadeel): command, approve/reject usage, sample output -->

```bash
python -m src.cli --demo
```

## 10. State & memory

Full details: [docs/milestone1.md §2](docs/milestone1.md#2-state-schema-and-rationale).

| | `RunState` (short-term) | `MailboxMemory` (long-term) |
|---|---|---|
| Scope | one message being processed | one user (`user_id`) |
| Key | `thread_id = "<user_id>:<message_id>"` | `user_id` → `data/runtime/<user_id>.json` (git-ignored) |
| Lives | in memory, only during the run of that message | saved between runs (atomic write) |
| Fields | `step`, `retries`, `tool_results`, `pending_proposals`, `error` | `categories` (id, name, parent), `assignments` (message → category + `manual`), `proposals` (status, `approval_id`, `decided_at`) |
| Changed by | `apply_event()` only (frozen model) | tools (after `authorize()`) and the user (CLI approve/reject) |

- **Limits** (constants in `src/state.py`, enforced in `apply_event` / `agent.py`):
  ≤ 10 decisions per message (`budget_exhausted`), ≤ 5 × N + 10 per run of
  N messages, shared by the messages (`run_budget_exhausted`; the messages
  after the stop are not touched), 1 retry per tool call (`retry_exhausted`).
- **Isolation:** `user_id` comes from the session, never from the model. An
  invalid id or a memory file of another user is refused; two users' runs and
  memories never mix (tests in `tests/test_state.py`, `tests/test_context.py`,
  `tests/test_classification.py`).
- **Tree rules** are checked again by the memory validator (2 levels, ≤ 6 mains,
  ≤ 3 subs, no subs under פרסומות) as a last line of defence; `authorize()` is the gate.
- **Not saved:** email bodies (only ids and body fingerprints).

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

<!-- First version (Loreen, 30.11). TODO (Hadeel, 02.12): tool / CLI limitations; TODO (both, 02.12): final check. -->

- **Mock model:** the topic comes from fixed subject keywords – a deterministic
  stand-in for the real model, so tests and traces are repeatable. Gemini is
  used only when a key is set.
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
- **Mock dataset:** `search_emails` searches all 40 emails, including emails that
  have not arrived yet in a run; the model counts only emails in its notes.
- **Re-offer after rejection:** a rejected proposal may come back once there are
  3 distinct emails not used in it; "arrived after the rejection" is not checked
  (fixed dates in the mock emails).
- **Context comparison** (section 11) is answered by a deterministic mock that
  reads the context text; one Gemini run gave the same answers.
- **Memory** is one JSON file per user with no locking: one process at a time.
- **Scope:** classification only (cases 1–13); the timeline is Milestone 2.

## 13. Documentation

- [Design document – Milestone 1](docs/milestone1.md)
- [AI usage appendix](docs/ai_usage.md)
- [Example traces](docs/traces/)
