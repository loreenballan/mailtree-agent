# MailTree AI – Milestone 2 progress report

**Hadeel Zoabi · Loreen Ballan** · AI Agents · Draft 14.12.2026

## Progress against the approved proposal
M1: classification, timeline, permissions, JSON memory and retries (324 tests passed). M2: StateGraph, TypedDict/reducers, conditional model–tools loop, budgets, interrupt/resume, isolated threads and four tested paths with traces. All five tools integrated, including timeline tests. Stop reporting corrected to preserve earlier writes and pending proposals. Independent Colab: 360 passed in 80.72s (`55db9b2`); latest reported: 364 passed. Final review and merge pending.

| Tool | Status | Function |
|---|---|---|
| `search_emails` | Implemented | Find related arrived emails |
| `get_categories` | Implemented | Read tree and assignments |
| `update_categories` | Implemented | Classify / propose categories |
| `check_timeline` | Implemented | Check events and source dates |
| `update_timeline` | Implemented | Create / update events |

Real local tools, synthetic emails; MockModel default, scripted timeline tests, Gemini optional. No live mailbox integration.

## Next steps and success metric
- Lesson 6: evaluate retrieval; add RAG only if beneficial. Address rejection tracking and external-sender hint.
- Lesson 7: real-model evaluation: 16 cases, three runs; target ≥14/16 per run, zero unauthorized writes. Not yet measured.
- Lesson 8: deployment/demo, durable checkpoints, graph CLI resume; verify isolation and secrets.
- Lesson 9: final evaluation, regression and delivery; multiple agents only if justified.

## Risks, feedback and changes
Risks: model errors (validation/approval/clarification); volatile checkpoints and M1 CLI; dependency drift (exact pins and clean Colab). No course pin found; lecturer contacted 14.12. M1 feedback (95): documentation shortened to two pages at 12 pt.

## Contribution
| Hadeel Zoabi | Loreen Ballan |
|---|---|
| Version inquiry, path specs, M1 revision, progress report, AI appendix, code review and independent Colab. | Graph/state, resume, tests, traces, dependencies, notebook, technical documentation and regression fixes. |

Shared: design and final review.
