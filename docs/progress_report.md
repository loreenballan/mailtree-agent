# MailTree AI – Milestone 2 progress report

**Hadeel Zoabi · Loreen Ballan** · AI Agents · Draft 14.12.2026

## Progress against the approved proposal
M1: classification, timeline, permissions, JSON memory and retries (324 tests). M2: StateGraph, reducers, conditional routing, budgets, interrupt/resume, thread isolation and four tested paths with traces. Independent Colab: 360 passed (`55db9b2`); latest reported Colab: 367 passed in 81.81s (`d2529a2`). Final review and merge pending.

| Tool | Status | Function |
|---|---|---|
| `search_emails` | Implemented | Find related emails |
| `get_categories` | Implemented | Read category tree |
| `update_categories` | Implemented | Classify / propose |
| `check_timeline` | Implemented | Verify events and dates |
| `update_timeline` | Implemented | Create / update events |

All five tools are integrated and unchanged in M2; M1 changes are documented in `milestone1.md`. Synthetic emails, real local tools, MockModel default. Gemini optional; one real graph run matched mock decisions (not an accuracy evaluation).

## Remaining work
- Lesson 6: retrieval evaluation, RAG if justified, rejection tracking and external-sender hint.
- Lesson 7: real-model evaluation.
- Lesson 8: deployment, durable checkpoints and graph CLI resume.
- Lesson 9: final evaluation and delivery; multiple agents only if justified.

**Updated success metric:** ≥14/16 cases per run over three real-model runs, zero unauthorized writes, all graph paths passing in clean Colab.

## Risks and feedback
Model errors: validation and approval. Volatile checkpoints: durable storage. Dependency drift: exact pins; lecturer contacted 14.12. M1 feedback (95): documentation shortened to two pages.

## Contribution
| Hadeel Zoabi | Loreen Ballan |
|---|---|
| Path specs, version inquiry, documentation, AI appendix, code review and Colab verification. | Graph, tests, traces, dependencies, notebook, technical documentation and Gemini run. |

Shared: design and final review.
