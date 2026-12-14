# MailTree AI – Milestone 2 progress report

**Hadeel Zoabi · Loreen Ballan** · AI Agents · Draft 14.12.2026

## Progress against the approved proposal
M1: classification, timeline, permissions, JSON memory and retries (324 tests passed). M2 code branch: StateGraph, TypedDict/reducers, conditional model–tools loop, budgets, interrupt/resume, isolated threads and four tested paths with traces. Existing tools/approval retained. Reported: 356 tests passed; independent Colab count/time: TBD. Review/merge pending.

| Tool | Status | Function |
|---|---|---|
| `search_emails` | Implemented | Find related arrived emails |
| `get_categories` | Implemented | Read tree and assignments |
| `update_categories` | Implemented | Classify / propose categories |
| `check_timeline` | Implemented | Check events and source dates |
| `update_timeline` | Implemented | Create / update events |

Real local tools, synthetic emails; MockModel default, Gemini optional. No live mailbox integration.

## Next steps and success metric
- Lesson 6: evaluate retrieval; add RAG only if better than search/notes. Address arrival/rejection tracking and external-sender hint.
- Lesson 7: real-model evaluation: 16 cases, three runs; target ≥14/16 per run, zero unauthorized writes. Not yet measured.
- Lesson 8: deployment/demo, durable checkpoints, graph CLI resume; verify isolation and secrets.
- Lesson 9: final evaluation, regression and delivery; one agent unless multiple agents are justified.

## Risks, feedback and changes
Risks: model errors (validation/approval/clarification); volatile checkpoints and M1 CLI (upgrade in lesson 8); dependency drift (exact pins and clean Colab). No course pin found; lecturer contacted 14.12. M1 feedback (95): documentation shortened to two pages at 12 pt; length limits are hard.

## Contribution
| Hadeel Zoabi | Loreen Ballan |
|---|---|
| Version inquiry, path specs, M1 revision, report draft; appendix and Colab review pending. | Graph/state, model resume, tests, traces, dependencies, notebook and technical documentation. |

Shared: design and final review.
