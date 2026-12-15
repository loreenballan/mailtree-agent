# MailTree AI – Milestone 2 progress report

**Hadeel Zoabi · Loreen Ballan** · AI Agents · 15.12.2026

## Progress against the approved proposal
M1: classification, timeline, permissions, memory and retries (324 tests). M2: StateGraph, reducers, routing, budgets, interrupt/resume, thread isolation and four tested paths with traces. 367 passed (Windows 70.20s; clean Colab 79.90s, `4cb5ad6`).

| Tool | Status | Function |
|---|---|---|
| `search_emails` | Implemented | Find related emails |
| `get_categories` | Implemented | Read category tree |
| `update_categories` | Implemented | Classify / propose |
| `check_timeline` | Implemented | Verify events |
| `update_timeline` | Implemented | Create / update events |

All five tools are integrated and unchanged in M2; M1 changes are in `milestone1.md`. Synthetic emails, real tools, MockModel default. One Gemini graph run matched mock decisions; not an accuracy evaluation.

## Remaining work
- Lesson 6: retrieval evaluation, RAG if justified, rejection tracking, external-sender hint.
- Lesson 7: real-model evaluation.
- Lesson 8: deployment, durable checkpoints, graph CLI resume.
- Lesson 9: final evaluation and delivery; multi-agent only if justified.

**Updated success metric:** ≥14/16 cases per run over three real-model runs, zero unauthorized writes, all graph paths passing in clean Colab.

## Risks and feedback
Model errors: validation and approval. Volatile checkpoints: durable storage. Dependency drift: pinned to the versions Colab ships; lecturer contacted 14.12. M1 feedback (95): documentation shortened to two pages.

## Contribution
| Hadeel Zoabi | Loreen Ballan |
|---|---|
| Path specs, version inquiry, documentation, AI appendix, code review, Colab verification. | Graph, tests, traces, dependencies, notebook, technical docs, Gemini run. |

Shared: design and final review.
