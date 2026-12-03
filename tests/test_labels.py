"""Checks data/labels.json: the expected decision for each of the 16 test cases
(proposal section 10). The agent never reads this file; these tests only make
sure it is complete and matches data/emails.json and the existing tests."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LABELS = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
EMAILS = {e["id"]: e for e in json.loads((ROOT / "data" / "emails.json").read_text(encoding="utf-8"))}

KEYS = {"case", "checkpoint", "title", "mailbox", "email_ids", "focus_id",
        "initial_state", "expected_decision", "expected", "covered_by"}
RESULTS = {"done", "pending", "denied", "failed"}
DATE = re.compile(r"\b\d{2}\.\d{2}\.\d{4}\b")


def test_sixteen_cases_with_all_fields():
    assert [c["case"] for c in LABELS] == list(range(1, 17))
    for c in LABELS:
        assert set(c) == KEYS, c["case"]
        assert c["checkpoint"] == ("A" if c["case"] <= 13 else "B")
        assert c["expected"]["outcome"] in {"final", "clarify", "stopped"}
        for w in c["expected"]["writes"]:
            assert w["result"] in RESULTS, c["case"]


def test_every_email_id_exists_in_the_case_mailbox():
    for c in LABELS:
        assert c["email_ids"] and c["focus_id"] in c["email_ids"], c["case"]
        for mid in c["email_ids"]:
            assert mid in EMAILS, (c["case"], mid)
            assert EMAILS[mid]["mailbox"] == c["mailbox"], (c["case"], mid)


def test_referenced_tests_exist():
    for c in LABELS:
        for ref in c["covered_by"]:
            path, name = ref.split("::")
            assert f"def {name}(" in (ROOT / path).read_text(encoding="utf-8"), ref


def test_timeline_dates_come_from_the_source():
    case14 = LABELS[13]
    for mid, date_text in case14["expected"]["dates"].items():
        assert date_text in EMAILS[mid]["body"], mid
    # case 15: the email talks about the exam but has no date
    e = EMAILS[LABELS[14]["focus_id"]]
    assert "מבחן" in e["body"] and not DATE.search(e["body"])


def test_agent_code_never_reads_the_labels():
    for path in (ROOT / "src").glob("*.py"):
        assert "labels" not in path.read_text(encoding="utf-8"), path.name
