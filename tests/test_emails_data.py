"""Checks the format of data/emails.json (for both developers' emails)."""

import json
import re
from datetime import date
from pathlib import Path

EMAILS_PATH = Path(__file__).resolve().parent.parent / "data" / "emails.json"
FIELDS = {"id", "mailbox", "thread_id", "sender", "subject", "body", "date"}


def _emails():
    return json.loads(EMAILS_PATH.read_text(encoding="utf-8"))


def test_every_email_has_exactly_the_agreed_fields():
    for e in _emails():
        assert set(e) == FIELDS, e.get("id")
        assert all(isinstance(e[f], str) and e[f].strip() for f in FIELDS), e["id"]


def test_ids_unique_and_well_formed():
    emails = _emails()
    ids = [e["id"] for e in emails]
    assert len(ids) == len(set(ids))
    for e in emails:
        assert re.fullmatch(r"e\d{3}", e["id"])
        assert re.fullmatch(r"t\d{2}", e["thread_id"])
        assert e["mailbox"] in ("user_a", "user_b")
        assert "@" in e["sender"]
        date.fromisoformat(e["date"])  # YYYY-MM-DD


def test_loreen_range_e021_to_e040():
    mine = [e for e in _emails() if 21 <= int(e["id"][1:]) <= 40]
    assert [e["id"] for e in mine] == [f"e{n:03d}" for n in range(21, 41)]
    assert all(21 <= int(e["thread_id"][1:]) <= 40 for e in mine)


def test_both_mailboxes_have_emails():
    boxes = {e["mailbox"] for e in _emails()}
    assert boxes == {"user_a", "user_b"}
