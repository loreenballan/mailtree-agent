"""Full vs reduced context comparison (milestone 1, component 4).

Question (case 3 of the proposal): a new email e023 arrives in user_a.
"Is e023 a duplicate of an earlier message? If yes, of which one?"
Correct answer: yes, of e021 (same subject and body). A duplicate must not be
counted as a 3rd distinct message, otherwise a main category opens too early.

The same question is answered once per context strategy (full / last_n /
notes). The answerer is a deterministic MOCK: it reads ONLY the context text,
so it can answer correctly only if the needed information reached the context.
A real Gemini run can be added later with the same contexts (TODO 01.12).

Run:  python -m src.compare_context
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.state import (
    Context,
    MailboxMemory,
    RunState,
    body_fingerprint,
    build_context,
)

EMAILS_PATH = Path(__file__).resolve().parent.parent / "data" / "emails.json"

QUESTION_ID = "e023"
EXPECTED = "e021"
USER = "user_a"


def history_before(emails: list[dict[str, Any]], email: dict[str, Any]) -> list[dict[str, Any]]:
    """Earlier emails of the same mailbox (by date, then file order), oldest first."""
    order = {e["id"]: i for i, e in enumerate(emails)}
    earlier = [e for e in emails
               if e["mailbox"] == email["mailbox"] and e["id"] != email["id"]
               and (e["date"], order[e["id"]]) < (email["date"], order[email["id"]])]
    return sorted(earlier, key=lambda e: (e["date"], order[e["id"]]))


def mock_answer_duplicate(context: Context, email: dict[str, Any]) -> str | None:
    """MOCK answerer: id of an earlier message in the context that has the same
    subject and the same body (or body fingerprint), else None."""
    fingerprint = f"body#{body_fingerprint(email['body'])}"
    for part in context.parts:
        if part.kind != "history":
            continue
        same_subject = f"subject: {email['subject']} |" in part.text
        same_body = email["body"] in part.text or fingerprint in part.text
        if same_subject and same_body:
            return part.message_id
    return None


def run_comparison(emails: list[dict[str, Any]], *, last_n: int = 2) -> list[dict[str, Any]]:
    """One row per strategy: size, answer, correct?, what was lost."""
    email = next(e for e in emails if e["id"] == QUESTION_ID)
    history = history_before(emails, email)
    state = RunState(thread_id=f"{USER}:{QUESTION_ID}", user_id=USER, message_id=QUESTION_ID)
    memory = MailboxMemory(user_id=USER)  # e021, e030, e022 still unclassified

    rows = []
    for strategy in ("full", "last_n", "notes"):
        ctx = build_context(state, email, memory, history, strategy, last_n=last_n)
        answer = mock_answer_duplicate(ctx, email)
        rows.append({
            "strategy": f"last_n (N={last_n})" if strategy == "last_n" else strategy,
            "history_messages": len(ctx.history_ids),
            "chars": ctx.chars,
            "approx_tokens": ctx.approx_tokens,
            "answer": answer or "not a duplicate",
            "correct": answer == EXPECTED,
            "lost": ", ".join(ctx.dropped_ids) if ctx.dropped_ids
                    else ("bodies (fingerprint kept)" if strategy == "notes" else "nothing"),
        })
    return rows


def sizes_at(emails: list[dict[str, Any]], message_id: str, *, last_n: int = 2) -> dict[str, int]:
    """Context size (chars) per strategy when message_id arrives: shows how
    full history grows with the mailbox while notes grow slowly."""
    email = next(e for e in emails if e["id"] == message_id)
    user = email["mailbox"]
    state = RunState(thread_id=f"{user}:{message_id}", user_id=user, message_id=message_id)
    history = history_before(emails, email)
    memory = MailboxMemory(user_id=user)
    return {s: build_context(state, email, memory, history, s, last_n=last_n).chars
            for s in ("full", "last_n", "notes")}


def to_markdown(rows: list[dict[str, Any]]) -> str:
    head = ("| Strategy | Earlier emails in context | Chars | ≈ Tokens | Answer | Correct? | Lost |\n"
            "|---|---|---|---|---|---|---|\n")
    body = "".join(
        f"| {r['strategy']} | {r['history_messages']} | {r['chars']} | {r['approx_tokens']} | "
        f"{r['answer']} | {'yes' if r['correct'] else 'no'} | {r['lost']} |\n" for r in rows)
    return head + body


if __name__ == "__main__":
    import json

    all_emails = json.loads(EMAILS_PATH.read_text(encoding="utf-8"))
    print(f"Question: is {QUESTION_ID} a duplicate of an earlier message? (expected: {EXPECTED})\n")
    print(to_markdown(run_comparison(all_emails)))
    last = [e for e in all_emails if e["mailbox"] == USER][-1]["id"]
    print(f"Context size (chars) when the last {USER} email ({last}) arrives:",
          sizes_at(all_emails, last))
