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