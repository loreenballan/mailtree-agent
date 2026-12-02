"""Tests for MailTree AI permission rules.

Permission checks must not modify mailbox memory
or execute category updates.
"""
import json
from datetime import datetime, timezone

import pytest
import src.permissions as permissions

from src.state import (
    RunState,
    MailboxMemory,
    Category,
    Assignment,
    Proposal,
    ADS_ID,
    UNCLASSIFIED,
    MAX_MAINS,
    MAX_SUBS_PER_MAIN,
    load_memory,
    save_memory,
    TimelineEvent,
    TimelineChange
)

from src.permissions import (
    authorize,
    approve_proposal,
    reject_proposal,
    ALLOW,
    NEEDS_APPROVAL,
    DENY,
)


def _make_state() -> RunState:
    """Create a test run state for user_a."""
    return RunState(
        thread_id="test_thread",
        user_id="user_a",
        message_id="e001"
    )


def _make_memory() -> MailboxMemory:
    """Create a fresh mailbox memory for user_a."""
    return MailboxMemory(
        user_id="user_a"
    )

@pytest.fixture
def mock_emails(tmp_path, monkeypatch):
    """Provide isolated email data for permission tests."""

    emails = [
        {
            "id": "e001",
            "mailbox": "user_a",
            "subject": "Python course introduction",
            "body": "Introduction to the Python course."
        },
        {
            "id": "e002",
            "mailbox": "user_a",
            "subject": "Python course assignment",
            "body": "Submit the first Python assignment."
        },
        {
            "id": "e003",
            "mailbox": "user_a",
            "subject": "Python course exam",
            "body": "The Python exam date has been announced."
        },
        {
            "id": "e004",
            "mailbox": "user_a",
            "subject": "Python course introduction",
            "body": "Introduction to the Python course."
        },
        {
            "id": "e005",
            "mailbox": "user_b",
            "subject": "Python course update",
            "body": "An update for another user."
        }
    ]

    emails_path = tmp_path / "emails.json"

    emails_path.write_text(
        json.dumps(emails),
        encoding="utf-8"
    )

    monkeypatch.setattr(
        permissions,
        "EMAILS_PATH",
        emails_path
    )

    return emails

def test_open_main_allowed(mock_emails):
    """Allow a valid main category creation request."""

    state = _make_state()
    memory = _make_memory()

    action = {
        "action": "open_main",
        "message_ids": ["e001", "e002", "e003"],
        "name": "Python",
        "target_id": None
    }

    # Keep a copy of memory before authorization
    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == ALLOW

    # Authorization must not modify memory
    assert memory.model_dump() == before

def test_open_main_insufficient_emails(mock_emails):
    """Deny main category creation with fewer than three emails."""

    state = _make_state()
    memory = _make_memory()

    action = {
        "action": "open_main",
        "message_ids": ["e001", "e002"],
        "name": "Python",
        "target_id": None
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "distinct emails" in reason
    assert memory.model_dump() == before

def test_open_main_duplicate_emails(mock_emails):
    """Deny category creation when duplicate emails reduce the count."""

    state = _make_state()
    memory = _make_memory()

    action = {
        "action": "open_main",
        "message_ids": ["e001", "e002", "e004"],
        "name": "Python",
        "target_id": None
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "distinct emails" in reason
    assert memory.model_dump() == before

def test_open_main_category_limit(mock_emails):
    """Deny main category creation when the limit is reached."""

    state = _make_state()
    memory = _make_memory()

    # Fill the mailbox with the maximum number of main categories
    for i in range(MAX_MAINS):
        memory.categories.append(
            Category(
                id=f"c{i + 1}",
                name=f"Category {i + 1}"
            )
        )

    action = {
        "action": "open_main",
        "message_ids": ["e001", "e002", "e003"],
        "name": "Python",
        "target_id": None
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "main category limit" in reason
    assert memory.model_dump() == before

def test_propose_sub_category_limit(mock_emails):
    """Deny a subcategory proposal when the parent limit is reached."""

    state = _make_state()
    memory = _make_memory()

    # Create a main category
    memory.categories.append(
        Category(
            id="c1",
            name="Courses"
        )
    )

    # Fill the main category with the maximum number of subcategories
    for i in range(MAX_SUBS_PER_MAIN):
        memory.categories.append(
            Category(
                id=f"s{i + 1}",
                name=f"Subcategory {i + 1}",
                parent_id="c1"
            )
        )

    # Assign three distinct emails directly to the main category
    for mid in ["e001", "e002", "e003"]:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    action = {
        "action": "propose_sub",
        "message_ids": ["e001", "e002", "e003"],
        "name": "Python",
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "subcategory limit" in reason
    assert memory.model_dump() == before

def test_propose_sub_needs_approval(mock_emails):
    """Require human approval for a valid subcategory proposal."""

    state = _make_state()
    memory = _make_memory()

    # Create a main category
    memory.categories.append(
        Category(
            id="c1",
            name="Courses"
        )
    )

    # Assign three distinct emails to the main category
    for mid in ["e001", "e002", "e003"]:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    action = {
        "action": "propose_sub",
        "message_ids": ["e001", "e002", "e003"],
        "name": "Python",
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == NEEDS_APPROVAL
    assert "requires user approval" in reason
    assert memory.model_dump() == before

def test_propose_sub_under_ads_denied(mock_emails):
    """Deny subcategory proposals under the fixed ads category."""

    state = _make_state()
    memory = _make_memory()

    # Assign three distinct emails to the fixed ads category
    for mid in ["e001", "e002", "e003"]:
        memory.assignments[mid] = Assignment(
            category_id=ADS_ID,
            manual=False
        )

    action = {
        "action": "propose_sub",
        "message_ids": ["e001", "e002", "e003"],
        "name": "Promotions",
        "target_id": ADS_ID
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "ads category cannot have subcategories" in reason
    assert memory.model_dump() == before

def test_assign_allowed(mock_emails):
    """Allow automatic assignment to an existing category."""

    state = _make_state()
    memory = _make_memory()

    # Create an existing main category
    memory.categories.append(
        Category(
            id="c1",
            name="Courses"
        )
    )

    action = {
        "action": "assign",
        "message_ids": ["e001"],
        "name": None,
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == ALLOW
    assert "assignment is permitted" in reason
    assert memory.model_dump() == before

def test_assign_manual_needs_approval(mock_emails):
    """Require approval before changing a manual assignment."""

    state = _make_state()
    memory = _make_memory()

    # Create two existing main categories
    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    # Simulate a manual assignment made by the user
    memory.assignments["e001"] = Assignment(
        category_id="c1",
        manual=True
    )

    action = {
        "action": "assign",
        "message_ids": ["e001"],
        "name": None,
        "target_id": "c2"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == NEEDS_APPROVAL
    assert "manual assignment requires user approval" in reason
    assert memory.model_dump() == before

def test_assign_unknown_category_denied(mock_emails):
    """Deny assignment to a category that does not exist."""

    state = _make_state()
    memory = _make_memory()

    action = {
        "action": "assign",
        "message_ids": ["e001"],
        "name": None,
        "target_id": "c999"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "target category does not exist" in reason
    assert memory.model_dump() == before

def test_assign_other_user_email_denied(mock_emails):
    """Deny assignment of an email from another user's mailbox."""

    state = _make_state()
    memory = _make_memory()

    # Create a valid target category
    memory.categories.append(
        Category(
            id="c1",
            name="Courses"
        )
    )

    action = {
        "action": "assign",
        "message_ids": ["e005"],
        "name": None,
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "do not belong to the current mailbox" in reason
    assert memory.model_dump() == before

def test_other_user_memory_denied(mock_emails):
    """Deny category updates using another user's memory."""

    state = _make_state()

    # Create memory belonging to another user
    memory = MailboxMemory(
        user_id="user_b"
    )

    memory.categories.append(
        Category(
            id="c1",
            name="Courses"
        )
    )

    action = {
        "action": "assign",
        "message_ids": ["e001"],
        "name": None,
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "memory does not belong to the current user" in reason
    assert memory.model_dump() == before


def test_approve_subcategory_proposal(mock_emails):
    """Apply a subcategory proposal after human approval."""

    state = _make_state()
    memory = _make_memory()

    # Create the parent category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    # Assign the emails to the parent category
    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    # Create a pending subcategory proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="propose_sub",
            message_ids=message_ids,
            target_id="c1",
            name="Python",
            status="pending"
        )
    )

    before = memory.model_dump()

    # Simulate explicit human approval
    updated_memory, approval_id = approve_proposal(
        "p1",
        state,
        memory
    )

    # Verify that trusted code generated an approval ID
    assert approval_id.startswith("a_")

    # Find the newly created subcategory
    subcategories = [
        category
        for category in updated_memory.categories
        if category.name == "Python"
        and category.parent_id == "c1"
    ]

    assert len(subcategories) == 1

    subcategory = subcategories[0]

    # Verify the approved email assignments
    for mid in message_ids:
        assignment = updated_memory.assignments[mid]

        assert assignment.category_id == subcategory.id
        assert assignment.manual is True

    # Verify the approved proposal and its metadata
    proposal = updated_memory.proposals[0]

    assert proposal.status == "approved"
    assert proposal.approval_id == approval_id
    assert proposal.decided_at is not None

    # Verify that the decision timestamp is valid and uses UTC
    decision_time = datetime.fromisoformat(
        proposal.decided_at
    )

    assert decision_time.tzinfo == timezone.utc

    # The original memory must remain unchanged
    assert memory.model_dump() == before



def test_approve_manual_assignment_change(mock_emails):
    """Apply a manual assignment change after human approval."""

    state = _make_state()
    memory = _make_memory()

    # Create two existing main categories
    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    # Simulate an existing manual assignment
    memory.assignments["e001"] = Assignment(
        category_id="c1",
        manual=True
    )

    # Create a pending proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="change_manual",
            message_ids=["e001"],
            target_id="c2",
            name=None,
            status="pending"
        )
    )

    before = memory.model_dump()

    # Simulate explicit human approval
    updated_memory, approval_id = approve_proposal(
        "p1",
        state,
        memory
    )

    # Verify the generated approval ID
    assert approval_id.startswith("a_")

    # Verify the new assignment
    assignment = updated_memory.assignments["e001"]

    assert assignment.category_id == "c2"
    assert assignment.manual is True

    # Verify the approved proposal and its metadata
    proposal = updated_memory.proposals[0]

    assert proposal.status == "approved"
    assert proposal.approval_id == approval_id
    assert proposal.decided_at is not None

    # Verify that the decision timestamp is valid and uses UTC
    decision_time = datetime.fromisoformat(
        proposal.decided_at
    )

    assert decision_time.tzinfo == timezone.utc

    # No new categories should be created
    assert updated_memory.model_dump()["categories"] == before["categories"]

    # The original memory must remain unchanged
    assert memory.model_dump() == before



def test_reject_proposal(mock_emails):
    """Reject a proposal without modifying categories or assignments."""

    state = _make_state()
    memory = _make_memory()

    # Create a main category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    # Assign emails to the main category
    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    # Create a pending subcategory proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="propose_sub",
            message_ids=message_ids,
            target_id="c1",
            name="Python",
            status="pending"
        )
    )

    before = memory.model_dump()

    # Simulate explicit human rejection
    updated_memory = reject_proposal(
        "p1",
        state,
        memory
    )

    # Verify the rejected proposal and its metadata
    proposal = updated_memory.proposals[0]

    assert proposal.status == "rejected"
    assert proposal.approval_id is None
    assert proposal.decided_at is not None

    # Verify that the rejection timestamp is valid and uses UTC
    decision_time = datetime.fromisoformat(
        proposal.decided_at
    )

    assert decision_time.tzinfo == timezone.utc

    # Verify that categories and assignments remain unchanged
    after = updated_memory.model_dump()

    assert after["categories"] == before["categories"]
    assert after["assignments"] == before["assignments"]

    # The original memory must remain unchanged
    assert memory.model_dump() == before


def test_proposal_decisions_persist(mock_emails, tmp_path):
    """Preserve approval and rejection metadata after saving and reloading."""

    state = _make_state()
    memory = _make_memory()

    # Create two main categories
    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    # Simulate existing manual assignments
    for mid in ["e001", "e002"]:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=True
        )

    # Create two pending proposals
    memory.proposals.extend([
        Proposal(
            id="p1",
            action="change_manual",
            message_ids=["e001"],
            target_id="c2",
            name=None,
            status="pending"
        ),
        Proposal(
            id="p2",
            action="change_manual",
            message_ids=["e002"],
            target_id="c2",
            name=None,
            status="pending"
        )
    ])

    # Verify that pending proposals have no decision metadata
    for proposal in memory.proposals:
        assert proposal.approval_id is None
        assert proposal.decided_at is None

    # Approve the first proposal
    updated_memory, approval_id = approve_proposal(
        "p1",
        state,
        memory
    )

    # Reject the second proposal
    updated_memory = reject_proposal(
        "p2",
        state,
        updated_memory
    )

    # Save the updated memory to a temporary JSON file
    saved_path = save_memory(
        updated_memory,
        tmp_path
    )

    assert saved_path.is_file()

    # Reload memory from disk
    restored_memory = load_memory(
        state.user_id,
        tmp_path
    )

    # Verify that all memory data survived the round trip
    assert (
        restored_memory.model_dump()
        == updated_memory.model_dump()
    )

    # Find the restored proposals
    proposals = {
        proposal.id: proposal
        for proposal in restored_memory.proposals
    }

    approved = proposals["p1"]
    rejected = proposals["p2"]

    # Verify persisted approval metadata
    assert approved.status == "approved"
    assert approved.approval_id == approval_id
    assert approved.decided_at is not None

    # Verify persisted rejection metadata
    assert rejected.status == "rejected"
    assert rejected.approval_id is None
    assert rejected.decided_at is not None

    # Verify that both timestamps use UTC
    assert (
        datetime.fromisoformat(approved.decided_at).tzinfo
        == timezone.utc
    )

    assert (
        datetime.fromisoformat(rejected.decided_at).tzinfo
        == timezone.utc
    )

    # Only the approved assignment should have changed
    assert restored_memory.assignments["e001"].category_id == "c2"
    assert restored_memory.assignments["e002"].category_id == "c1"

    # Prevent executing a previously approved proposal after reloading
    with pytest.raises(
        ValueError,
        match="already been processed"
    ):
        approve_proposal(
            "p1",
            state,
            restored_memory
        )


def test_proposal_cannot_be_approved_twice(mock_emails):
    """Prevent repeated execution of an approved proposal."""

    state = _make_state()
    memory = _make_memory()

    # Create two existing categories
    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    # Create a manual assignment
    memory.assignments["e001"] = Assignment(
        category_id="c1",
        manual=True
    )

    # Create a pending proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="change_manual",
            message_ids=["e001"],
            target_id="c2",
            name=None,
            status="pending"
        )
    )

    # Approve the proposal for the first time
    updated_memory, approval_id = approve_proposal(
        "p1",
        state,
        memory
    )

    assert updated_memory.proposals[0].status == "approved"

    before = updated_memory.model_dump()

    # Attempt to approve the same proposal again
    with pytest.raises(
        ValueError,
        match="already been processed"
    ):
        approve_proposal(
            "p1",
            state,
            updated_memory
        )

    # Verify that the second attempt changed nothing
    assert updated_memory.model_dump() == before

def test_approval_revalidates_category_limit(mock_emails):
    """Reject approval when the subcategory limit has been reached."""

    state = _make_state()
    memory = _make_memory()

    # Create a main category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    # Assign emails to the main category
    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    # Create a pending proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="propose_sub",
            message_ids=message_ids,
            target_id="c1",
            name="Python",
            status="pending"
        )
    )

    # Simulate changes made after the proposal was created
    for i in range(MAX_SUBS_PER_MAIN):
        memory.categories.append(
            Category(
                id=f"s{i + 1}",
                name=f"Subcategory {i + 1}",
                parent_id="c1"
            )
        )

    before = memory.model_dump()

    # Approval must not bypass the current category limit
    with pytest.raises(
        ValueError,
        match="subcategory limit"
    ):
        approve_proposal(
            "p1",
            state,
            memory
        )

    # Verify that nothing was changed
    assert memory.model_dump() == before
    assert memory.proposals[0].status == "pending"

def test_rejected_proposal_without_new_emails_denied(mock_emails):
    """Prevent repeated proposals without new email evidence."""

    state = _make_state()
    memory = _make_memory()

    # Create a main category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    # Assign emails to the main category
    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    # Store a previously rejected proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="propose_sub",
            message_ids=message_ids,
            target_id="c1",
            name="Python",
            status="rejected"
        )
    )

    # Attempt to propose the same subcategory again
    action = {
        "action": "propose_sub",
        "message_ids": message_ids,
        "name": "Python",
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "three new distinct emails" in reason
    assert memory.model_dump() == before

def test_rejected_proposal_with_new_emails_allowed(
    mock_emails,
    tmp_path
):
    """Allow a new proposal when three distinct new emails exist."""

    state = _make_state()
    memory = _make_memory()

    # Add three new distinct emails to the test dataset
    new_emails = [
        {
            "id": "e006",
            "mailbox": "user_a",
            "subject": "Python workshop",
            "body": "Register for the Python workshop."
        },
        {
            "id": "e007",
            "mailbox": "user_a",
            "subject": "Python project",
            "body": "The Python project instructions are available."
        },
        {
            "id": "e008",
            "mailbox": "user_a",
            "subject": "Python tutorial",
            "body": "A new Python tutorial has been uploaded."
        }
    ]

    emails_path = tmp_path / "emails.json"

    emails_path.write_text(
        json.dumps(mock_emails + new_emails),
        encoding="utf-8"
    )

    # Create a main category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    previous_ids = ["e001", "e002", "e003"]
    new_ids = ["e006", "e007", "e008"]

    # Assign all relevant emails to the parent category
    for mid in previous_ids + new_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    # Store the previously rejected proposal
    memory.proposals.append(
        Proposal(
            id="p1",
            action="propose_sub",
            message_ids=previous_ids,
            target_id="c1",
            name="Python",
            status="rejected"
        )
    )

    # Request a new proposal using new evidence
    action = {
        "action": "propose_sub",
        "message_ids": new_ids,
        "name": "Python",
        "target_id": "c1"
    }

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == NEEDS_APPROVAL
    assert memory.model_dump() == before

@pytest.fixture
def timeline_emails(tmp_path, monkeypatch):
    """Provide isolated email evidence for timeline permissions."""

    emails = [
        {
            "id": "e101",
            "mailbox": "user_a",
            "subject": "Python exam",
            "body": "The exam is scheduled for 20.01.2027.",
            "date": "2026-11-22"
        },
        {
            "id": "e102",
            "mailbox": "user_a",
            "subject": "Python exam update",
            "body": "The exam moved to 25.01.2027 instead of 20.01.2027.",
            "date": "2026-11-25"
        },
        {
            "id": "e103",
            "mailbox": "user_a",
            "subject": "Old Python exam announcement",
            "body": "The exam is scheduled for 15.01.2027.",
            "date": "2026-11-20"
        },
        {
            "id": "e104",
            "mailbox": "user_b",
            "subject": "Python exam",
            "body": "The exam is scheduled for 30.01.2027.",
            "date": "2026-11-26"
        },
        {
            "id": "e105",
            "mailbox": "user_a",
            "subject": "Python course materials",
            "body": "New study materials are available.",
            "date": "2026-11-27"
        },
        {
            "id": "e106",
            "mailbox": "user_a",
            "subject": "Python exam announcement",
            "body": "The exam is scheduled for 22.01.2027.",
            "date": "2026-11-22"
        }
    ]

    emails_path = tmp_path / "emails.json"

    emails_path.write_text(
        json.dumps(emails),
        encoding="utf-8"
    )

    monkeypatch.setattr(
        permissions,
        "EMAILS_PATH",
        emails_path
    )

    return emails

def _make_timeline_memory(manual=False):
    """Create memory containing one existing timeline event."""

    return MailboxMemory(
        user_id="user_a",
        timeline=[
            TimelineEvent(
                event_id="t_exam",
                course="Python",
                type="exam",
                title="Final Exam",
                date="2027-01-20",
                sources=["e101"],
                manual=manual
            )
        ]
    )


def _make_timeline_create_action(**changes):
    """Create a valid timeline creation request."""

    action = {
        "action": "create",
        "course": "Python",
        "type": "exam",
        "title": "Final Exam",
        "date": "2027-01-20",
        "sources": ["e101"]
    }

    action.update(changes)

    return action


def _make_timeline_update_action(**changes):
    """Create a valid timeline update request."""

    action = {
        "action": "update",
        "event_id": "t_exam",
        "course": "Python",
        "type": "exam",
        "title": "Final Exam",
        "date": "2027-01-25",
        "sources": ["e102"]
    }

    action.update(changes)

    return action

def test_timeline_create_allowed(timeline_emails):
    """Allow a new event supported by explicit email evidence."""

    state = _make_state()
    memory = _make_memory()
    action = _make_timeline_create_action()

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == ALLOW
    assert memory.model_dump() == before

@pytest.mark.parametrize("changes, expected_reason", [
    (
        {"date": "2027-01-30"},
        "does not appear"
    ),
    (
        {"sources": ["e104"], "date": "2027-01-30"},
        "current mailbox"
    ),
    (
        {"sources": ["e999"]},
        "current mailbox"
    ),
    (
        {"sources": ["e101", "e104"]},
        "current mailbox"
    ),
    (
        {"sources": []},
        "Valid source email IDs"
    ),
    (
        {"sources": ["e101", "e101"]},
        "Duplicate source IDs"
    ),
    (
        {"type": "meeting"},
        "Only submissions and exams"
    ),
    (
        {"date": "2027-02-30"},
        "valid calendar date"
    ),
    (
        {"date": "20.01.2027"},
        "YYYY-MM-DD"
    ),
    (
        {"event_id": "t_fake"},
        "must not specify an event ID"
    ),
    (
        {"course": " "},
        "valid course and event title"
    ),
    (
        {"sources": ["e105"], "date": "2026-11-27"},
        "does not appear"
    ),
])
def test_timeline_create_denied(
    timeline_emails,
    changes,
    expected_reason
):
    """Reject invalid or unauthorized timeline creation requests."""

    state = _make_state()
    memory = _make_memory()

    action = _make_timeline_create_action(**changes)

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert expected_reason in reason
    assert memory.model_dump() == before

def test_timeline_duplicate_event_denied(timeline_emails):
    """Reject creation of the same event with the same date."""

    state = _make_state()
    memory = _make_timeline_memory()

    action = _make_timeline_create_action(
        course=" python ",
        title=" final exam "
    )

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "duplicate" in reason
    assert memory.model_dump() == before

def test_timeline_create_requires_update(timeline_emails):
    """Require update when the event identity already exists."""

    state = _make_state()
    memory = _make_timeline_memory()

    action = _make_timeline_create_action(
        date="2027-01-25",
        sources=["e102"]
    )

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "use update" in reason
    assert memory.model_dump() == before

def test_timeline_update_allowed(timeline_emails):
    """Allow a date change supported by newer evidence."""

    state = _make_state()
    memory = _make_timeline_memory(manual=False)
    action = _make_timeline_update_action()

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == ALLOW
    assert memory.model_dump() == before

def test_timeline_manual_update_requires_approval(
    timeline_emails
):
    """Require user approval before changing a manual event."""

    state = _make_state()
    memory = _make_timeline_memory(manual=True)
    action = _make_timeline_update_action()

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == NEEDS_APPROVAL
    assert "user approval" in reason
    assert memory.model_dump() == before

    assert memory.timeline[0].date == "2027-01-20"
    assert memory.timeline[0].manual is True

@pytest.mark.parametrize("changes, expected_reason", [
    (
        {"event_id": None},
        "valid event ID"
    ),
    (
        {"event_id": "t_missing"},
        "does not exist"
    ),
    (
        {"course": "Java"},
        "identity does not match"
    ),
    (
        {"title": "HW3"},
        "identity does not match"
    ),
    (
        {"type": "submission"},
        "identity does not match"
    ),
    (
        {"date": "2027-01-20"},
        "no_change"
    ),
    (
        {"date": "2027-01-15", "sources": ["e103"]},
        "newer email"
    ),
    (
        {"date": "2027-01-22", "sources": ["e106"]},
        "newer email"
    ),
    (
        {"date": "2027-01-30", "sources": ["e104"]},
        "current mailbox"
    ),
    (
        {"date": "2027-01-30"},
        "does not appear"
    ),
    (
        {
            "date": "2027-01-15",
            "sources": ["e103", "e105"]
        },
        "newer email"
    ),
])
def test_timeline_update_denied(
    timeline_emails,
    changes,
    expected_reason
):
    """Reject updates that violate timeline permission rules."""

    state = _make_state()
    memory = _make_timeline_memory()

    action = _make_timeline_update_action(**changes)

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert expected_reason in reason
    assert memory.model_dump() == before

def test_timeline_manual_update_invalid_evidence(
    timeline_emails
):
    """Manual events still require valid source evidence."""

    state = _make_state()
    memory = _make_timeline_memory(manual=True)

    action = _make_timeline_update_action(
        date="2027-01-30"
    )

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "does not appear" in reason
    assert memory.model_dump() == before

def test_timeline_update_without_new_evidence(
    timeline_emails
):
    """Reject a date change based only on an already used source."""

    state = _make_state()
    memory = _make_timeline_memory()

    memory.timeline[0].sources = [
        "e101",
        "e102"
    ]

    action = _make_timeline_update_action(
        sources=["e102"]
    )

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "new source evidence" in reason
    assert memory.model_dump() == before

def test_timeline_permission_wrong_mailbox(
    timeline_emails
):
    """Deny timeline requests using another user's memory."""

    state = _make_state()

    memory = MailboxMemory(
        user_id="user_b"
    )

    action = _make_timeline_create_action()

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "current user" in reason
    assert memory.model_dump() == before

def _make_pending_timeline_memory():
    """Create a manual timeline event with a pending change."""

    memory = _make_timeline_memory(manual=True)

    memory.proposals.append(
        Proposal(
            id="p_timeline",
            tool="update_timeline",
            action="change_manual",
            message_ids=["e102"],
            target_id="t_exam",
            status="pending",
            timeline=TimelineChange(
                action="update",
                event_id="t_exam",
                course="Python",
                type="exam",
                title="Final Exam",
                date="2027-01-25",
                sources=["e102"]
            )
        )
    )

    return memory

def test_timeline_approve_proposal(timeline_emails):
    """Apply a manual date change after explicit approval."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    before = memory.model_dump()

    updated, approval_id = approve_proposal(
        "p_timeline",
        state,
        memory
    )

    event = updated.timeline[0]
    proposal = updated.proposals[0]

    assert event.event_id == "t_exam"
    assert event.date == "2027-01-25"
    assert event.sources == ["e101", "e102"]
    assert event.manual is True
    assert event.updated_at is not None

    assert proposal.status == "approved"
    assert proposal.approval_id == approval_id
    assert approval_id.startswith("a_")
    assert proposal.decided_at is not None
    assert event.updated_at == proposal.decided_at

    assert memory.model_dump() == before
    assert updated.categories == memory.categories
    assert updated.assignments == memory.assignments

def test_timeline_reject_proposal(timeline_emails):
    """Reject a proposal without changing the timeline event."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    before = memory.model_dump()
    original_event = memory.timeline[0].model_dump()

    updated = reject_proposal(
        "p_timeline",
        state,
        memory
    )

    proposal = updated.proposals[0]

    assert proposal.status == "rejected"
    assert proposal.approval_id is None
    assert proposal.decided_at is not None

    assert updated.timeline[0].model_dump() == original_event
    assert memory.model_dump() == before

@pytest.mark.parametrize("decision", [
    "approve",
    "reject"
])
def test_timeline_proposal_cannot_be_processed_twice(
    timeline_emails,
    decision
):
    """Prevent repeated approval or rejection."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    if decision == "approve":
        updated, _ = approve_proposal(
            "p_timeline",
            state,
            memory
        )

    else:
        updated = reject_proposal(
            "p_timeline",
            state,
            memory
        )

    before = updated.model_dump()

    with pytest.raises(
        ValueError,
        match="already been processed"
    ):
        approve_proposal(
            "p_timeline",
            state,
            updated
        )

    with pytest.raises(
        ValueError,
        match="already been processed"
    ):
        reject_proposal(
            "p_timeline",
            state,
            updated
        )

    assert updated.model_dump() == before

def test_timeline_approve_outdated_proposal(
    timeline_emails
):
    """Reject approval when the requested change is outdated."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    # Simulate a date change after the proposal was created
    memory.timeline[0].date = "2027-01-25"

    before = memory.model_dump()

    with pytest.raises(
        ValueError,
        match="no_change"
    ):
        approve_proposal(
            "p_timeline",
            state,
            memory
        )

    assert memory.model_dump() == before
    assert memory.proposals[0].status == "pending"

def test_timeline_approve_invalid_evidence(
    timeline_emails
):
    """Reject approval when the proposed date lacks evidence."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    memory.proposals[0].timeline.date = "2027-01-30"

    before = memory.model_dump()

    with pytest.raises(
        ValueError,
        match="does not appear"
    ):
        approve_proposal(
            "p_timeline",
            state,
            memory
        )

    assert memory.model_dump() == before

@pytest.mark.parametrize("decision", [
    "approve",
    "reject"
])
def test_timeline_proposal_wrong_mailbox(
    timeline_emails,
    decision
):
    """Prevent decisions on another user's timeline proposal."""

    state = RunState(
        user_id="user_b",
        thread_id="test_thread",
        message_id="e104"
    )

    memory = _make_pending_timeline_memory()

    before = memory.model_dump()

    operation = (
        approve_proposal
        if decision == "approve"
        else reject_proposal
    )

    with pytest.raises(
        ValueError,
        match="current user"
    ):
        operation(
            "p_timeline",
            state,
            memory
        )

    assert memory.model_dump() == before

def test_timeline_rejected_proposal_without_new_evidence(
    timeline_emails
):
    """Prevent repeating a rejected change with the same sources."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    memory = reject_proposal(
        "p_timeline",
        state,
        memory
    )

    action = _make_timeline_update_action()

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == DENY
    assert "new source evidence" in reason
    assert memory.model_dump() == before

def test_timeline_rejected_proposal_with_newer_evidence(
    timeline_emails,
    tmp_path
):
    """Allow a new proposal when newer evidence becomes available."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    memory = reject_proposal(
        "p_timeline",
        state,
        memory
    )

    new_email = {
        "id": "e107",
        "mailbox": "user_a",
        "subject": "Confirmed Python exam date",
        "body": "The confirmed exam date is 25.01.2027.",
        "date": "2026-11-29"
    }

    emails_path = tmp_path / "emails.json"

    emails_path.write_text(
        json.dumps(timeline_emails + [new_email]),
        encoding="utf-8"
    )

    action = _make_timeline_update_action(
        sources=["e107"]
    )

    before = memory.model_dump()

    verdict, reason = authorize(
        action,
        state,
        memory
    )

    assert verdict == NEEDS_APPROVAL
    assert memory.model_dump() == before

def test_timeline_approval_persistence(
    timeline_emails,
    tmp_path
):
    """Persist and reload the approved timeline change."""

    state = _make_state()
    memory = _make_pending_timeline_memory()

    updated, approval_id = approve_proposal(
        "p_timeline",
        state,
        memory
    )

    save_memory(updated, tmp_path)

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert saved.timeline[0].date == "2027-01-25"
    assert saved.timeline[0].manual is True

    assert saved.proposals[0].status == "approved"
    assert saved.proposals[0].approval_id == approval_id

    assert saved.model_dump() == updated.model_dump()