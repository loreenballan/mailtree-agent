"""Tests for MailTree AI tool validation and execution.

Each test uses a temporary directory to keep runtime
data isolated from the real mailbox memory.
"""
from src.agent import run_message, FINAL
from src.model import ScriptedModel
import src.tools as tools
from threading import Event
import multiprocessing
import time
import pytest
from pydantic import ValidationError

from src.state import (
    RunState,
    ADS_ID,
    UNCLASSIFIED,
    Category,
    Assignment,
    MailboxMemory,
    load_memory,
    save_memory,
    Proposal,
    TimelineEvent,
    TimelineChange
)

from src.tools import run_tool, load_emails


def _make_state() -> RunState:
    """Create a test run state for user_a.

    e020 is the last user_a email to arrive, so every user_a email
    has arrived and can be used as evidence.
    """
    return RunState(
        thread_id="test_thread",
        user_id="user_a",
        message_id="e020"
    )

def _slow_write_worker(
    connection,
    name,
    args,
    state,
    base_dir
):
    """Simulate a worker that attempts a delayed persistent write."""

    try:
        # Notify the parent that execution has started
        connection.send("started")

        # Simulate a slow operation before saving
        time.sleep(1)

        memory = load_memory(state.user_id, base_dir)

        memory.categories.append(
            Category(id="c_late", name="Late Category")
        )

        save_memory(memory, base_dir)

    finally:
        connection.close()

def test_search_emails_valid_input(tmp_path):
    """Search returns unclassified emails from the current mailbox."""
    state = _make_state()

    result = run_tool(
        "search_emails",
        {"location": UNCLASSIFIED},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    emails = result["data"]["emails"]

    assert 1 <= len(emails) <= 10

    for email in emails:
        assert email["category_id"] == UNCLASSIFIED
        assert email["id"] in {
            item["id"]
            for item in load_emails()
            if item["mailbox"] == state.user_id
        }

def test_search_emails_invalid_input(tmp_path):
    """Reject a search request without any filters."""
    state = _make_state()

    result = run_tool(
        "search_emails",
        {},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "invalid_input"
    assert result["error"]["retryable"] is False

def test_get_categories_valid_input(tmp_path):
    """Return the category tree and assignments of the current user."""
    state = _make_state()

    result = run_tool(
        "get_categories",
        {},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    categories = result["data"]["categories"]
    assignments = result["data"]["assignments"]

    # Check that the fixed ads category exists
    assert any(
        category["id"] == ADS_ID
        for category in categories
    )

    # Get the expected email IDs for the current user
    expected_ids = {
        email["id"]
        for email in load_emails()
        if email["mailbox"] == state.user_id
    }

    actual_ids = {
        assignment["message_id"]
        for assignment in assignments
    }

    assert expected_ids
    assert actual_ids == expected_ids

    # Check default assignments in a fresh mailbox
    for assignment in assignments:
        assert assignment["category_id"] == UNCLASSIFIED
        assert assignment["manual"] is False

def test_get_categories_invalid_input(tmp_path):
    """Reject a category request with an invalid parent ID type."""
    state = _make_state()

    result = run_tool(
        "get_categories",
        {"parent_id": 123},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "invalid_input"
    assert result["error"]["retryable"] is False

def test_update_categories_invalid_input(tmp_path):
    """Reject an unsupported category update action."""
    state = _make_state()

    result = run_tool(
        "update_categories",
        {
            "action": "delete",
            "message_ids": ["e001"],
            "name": None,
            "target_id": "c1"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "invalid_input"
    assert result["error"]["retryable"] is False

def test_update_categories_valid_input(tmp_path):
    """Create a main category and persist its email assignments."""

    state = _make_state()

    message_ids = ["e001", "e002", "e003"]

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": message_ids,
            "name": "Courses",
            "target_id": None
        },
        state,
        base_dir=tmp_path
    )

    # Check the structured tool result
    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"
    assert result["data"]["proposal_id"] is None
    assert result["data"]["reason"] is None

    # Reload memory to verify that changes were saved
    memory = load_memory(state.user_id, tmp_path)

    # Find the newly created main category
    categories = [
        category
        for category in memory.categories
        if category.name == "Courses"
        and category.parent_id is None
    ]

    assert len(categories) == 1

    category = categories[0]

    # Check that the fixed ads category still exists
    assert any(
        item.id == ADS_ID
        for item in memory.categories
    )

    # Verify the saved email assignments
    for mid in message_ids:
        assert mid in memory.assignments
        assert memory.assignments[mid].category_id == category.id
        assert memory.assignments[mid].manual is False

    # Main category creation does not require approval
    assert memory.proposals == []

def test_update_categories_pending_proposal(tmp_path):
    """Save a subcategory proposal without executing it."""

    state = _make_state()

    message_ids = ["e001", "e002", "e003"]

    # Prepare mailbox memory
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    # Assign three emails to the main category
    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    save_memory(memory, tmp_path)

    # Keep the original categories and assignments
    before = memory.model_dump()

    # Request a new subcategory
    result = run_tool(
        "update_categories",
        {
            "action": "propose_sub",
            "message_ids": message_ids,
            "name": "Python",
            "target_id": "c1"
        },
        state,
        base_dir=tmp_path
    )

    # Check the structured tool result
    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"
    assert result["data"]["proposal_id"]
    assert result["data"]["reason"]

    # Reload the saved mailbox memory
    updated_memory = load_memory(
        state.user_id,
        tmp_path
    )

    # Check that the proposal was saved
    assert len(updated_memory.proposals) == 1

    proposal = updated_memory.proposals[0]

    assert proposal.id == result["data"]["proposal_id"]
    assert proposal.action == "propose_sub"
    assert proposal.status == "pending"
    assert proposal.name == "Python"
    assert proposal.target_id == "c1"
    assert proposal.message_ids == message_ids

    # Categories and assignments must remain unchanged
    after = updated_memory.model_dump()

    assert after["categories"] == before["categories"]
    assert after["assignments"] == before["assignments"]

def test_update_categories_manual_assignment_protection(tmp_path):
    """Require approval before modifying a manual assignment."""

    state = _make_state()

    # Prepare mailbox memory with two main categories
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    # Simulate a manual assignment made by the user
    memory.assignments["e001"] = Assignment(
        category_id="c1",
        manual=True
    )

    save_memory(memory, tmp_path)

    before = memory.model_dump()

    # Request a change to the manual assignment
    result = run_tool(
        "update_categories",
        {
            "action": "assign",
            "message_ids": ["e001"],
            "name": None,
            "target_id": "c2"
        },
        state,
        base_dir=tmp_path
    )

    # Verify that user approval is required
    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"
    assert result["data"]["proposal_id"]

    # Reload the saved memory
    updated_memory = load_memory(
        state.user_id,
        tmp_path
    )

    # Verify that the manual assignment remains unchanged
    assignment = updated_memory.assignments["e001"]

    assert assignment.category_id == "c1"
    assert assignment.manual is True

    # Verify that the proposal was saved
    assert len(updated_memory.proposals) == 1

    proposal = updated_memory.proposals[0]

    assert proposal.id == result["data"]["proposal_id"]
    assert proposal.action == "change_manual"
    assert proposal.status == "pending"
    assert proposal.target_id == "c2"
    assert proposal.message_ids == ["e001"]
    assert proposal.name is None

    # Verify that no categories or assignments were modified
    after = updated_memory.model_dump()

    assert after["categories"] == before["categories"]
    assert after["assignments"] == before["assignments"]


def test_duplicate_pending_proposal(tmp_path):
    """Reuse pending subcategory proposals even when message IDs differ."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    # Create a main category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]
    expanded_message_ids = ["e001", "e002", "e003", "e004"]

    # Assign all four emails to the main category
    for mid in expanded_message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    save_memory(memory, tmp_path)

    action = {
        "action": "propose_sub",
        "message_ids": message_ids,
        "name": "Python",
        "target_id": "c1"
    }

    # Submit the first proposal
    first_result = run_tool(
        "update_categories",
        action,
        state,
        base_dir=tmp_path
    )

    # Submit the same proposal again
    second_result = run_tool(
        "update_categories",
        action,
        state,
        base_dir=tmp_path
    )

    # Submit a matching proposal with an additional email
    expanded_action = {
        **action,
        "message_ids": expanded_message_ids
    }

    third_result = run_tool(
        "update_categories",
        expanded_action,
        state,
        base_dir=tmp_path
    )

    # All requests must succeed and return pending
    for result in (first_result, second_result, third_result):
        assert result["status"] == "ok"
        assert result["data"]["result"] == "pending"

    # All requests must return the same proposal ID
    assert (
        first_result["data"]["proposal_id"]
        == second_result["data"]["proposal_id"]
        == third_result["data"]["proposal_id"]
    )

    # Reload the saved mailbox memory
    updated_memory = load_memory(
        state.user_id,
        tmp_path
    )

    # Verify that only one proposal was saved
    assert len(updated_memory.proposals) == 1

    proposal = updated_memory.proposals[0]

    assert proposal.status == "pending"
    assert proposal.id == first_result["data"]["proposal_id"]
    assert proposal.action == "propose_sub"
    assert proposal.target_id == "c1"
    assert proposal.name == "Python"

    # Preserve the original proposal's message IDs
    assert proposal.message_ids == message_ids

    # Verify that categories and assignments remain unchanged
    assert updated_memory.categories == memory.categories
    assert updated_memory.assignments == memory.assignments


def test_manual_proposals_with_different_messages(tmp_path):
    """Keep manual assignment proposals separate for different emails."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    # Create two main categories
    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    # Simulate two manual assignments
    for mid in ["e001", "e002"]:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=True
        )

    save_memory(memory, tmp_path)

    # Request a manual assignment change for the first email
    first_action = {
        "action": "assign",
        "message_ids": ["e001"],
        "name": None,
        "target_id": "c2"
    }

    first_result = run_tool(
        "update_categories",
        first_action,
        state,
        base_dir=tmp_path
    )

    # Repeat the first request
    repeated_result = run_tool(
        "update_categories",
        first_action,
        state,
        base_dir=tmp_path
    )

    # Request the same target for a different email
    second_action = {
        **first_action,
        "message_ids": ["e002"]
    }

    second_result = run_tool(
        "update_categories",
        second_action,
        state,
        base_dir=tmp_path
    )

    # All requests must require user approval
    for result in (
        first_result,
        repeated_result,
        second_result
    ):
        assert result["status"] == "ok"
        assert result["data"]["result"] == "pending"

    # Identical requests must reuse the same proposal
    assert (
        first_result["data"]["proposal_id"]
        == repeated_result["data"]["proposal_id"]
    )

    # Different emails must have different proposals
    assert (
        first_result["data"]["proposal_id"]
        != second_result["data"]["proposal_id"]
    )

    # Reload the saved memory
    updated_memory = load_memory(
        state.user_id,
        tmp_path
    )

    # Verify that two separate proposals exist
    assert len(updated_memory.proposals) == 2

    assert all(
        proposal.action == "change_manual"
        and proposal.status == "pending"
        for proposal in updated_memory.proposals
    )

    # Verify that no assignments changed without approval
    assert updated_memory.assignments == memory.assignments
    assert updated_memory.categories == memory.categories


def test_agent_classification_integration(tmp_path):
    """Verify that the agent can execute and persist a category update."""

    # Select a real email from the local mock dataset
    email = next(
        item for item in load_emails()
        if item["id"] == "e003"
        and item["mailbox"] == "user_a"
    )

    message_ids = ["e001", "e002", "e003"]

    # Define a deterministic sequence of model decisions
    model = ScriptedModel([
        {
            "kind": "tool",
            "name": "get_categories",
            "args": {}
        },
        {
            "kind": "tool",
            "name": "search_emails",
            "args": {
                "location": UNCLASSIFIED
            }
        },
        {
            "kind": "tool",
            "name": "update_categories",
            "args": {
                "action": "open_main",
                "message_ids": message_ids,
                "name": "Courses",
                "target_id": None
            }
        },
        {
            "kind": "final",
            "answer": "Classification completed."
        }
    ])

    # Use real tools with isolated mailbox memory
    def isolated_tool_runner(name, args, state):
        return run_tool(
            name,
            args,
            state,
            base_dir=tmp_path
        )

    # Execute the agent loop
    result = run_message(
        email,
        "user_a",
        model,
        tool_runner=isolated_tool_runner
    )

    # Verify successful completion
    assert result.outcome == FINAL
    assert result.state.error is None
    assert result.state.step == 4

    # Verify the executed tools
    tool_results = result.state.tool_results

    assert [
        item["tool"] for item in tool_results
    ] == [
        "get_categories",
        "search_emails",
        "update_categories"
    ]

    assert all(
        item["result"]["status"] == "ok"
        for item in tool_results
    )

    assert tool_results[-1]["result"]["data"]["result"] == "done"

    # Verify that the changes were persisted
    memory = load_memory("user_a", tmp_path)

    category = next(
        item for item in memory.categories
        if item.name == "Courses"
    )

    for mid in message_ids:
        assert memory.assignments[mid].category_id == category.id

    # Verify the execution trace
    assert [
        item["decision"] for item in result.trace
    ] == [
        "executed",
        "executed",
        "executed",
        "final"
    ]



def test_tool_execution_timeout(tmp_path, monkeypatch):
    """Return a retryable timeout when a read tool is too slow."""

    state = _make_state()

    release_worker = Event()
    worker_finished = Event()

    def slow_read(name, args, state, base_dir):
        try:
            release_worker.wait(timeout=2)
            return tools.ok({})
        finally:
            worker_finished.set()

    monkeypatch.setattr(
        tools,
        "_execute_tool_once",
        slow_read
    )

    monkeypatch.setattr(
        tools,
        "TOOL_TIMEOUT_SECONDS",
        0.05
    )

    try:
        result = tools._execute_with_timeout(
            "get_categories",
            {"parent_id": None},
            state,
            tmp_path
        )

        assert result["status"] == "error"
        assert result["error"]["type"] == "timeout"
        assert result["error"]["retryable"] is True

    finally:
        release_worker.set()
        assert worker_finished.wait(timeout=2)



def test_state_check_main_already_applied(tmp_path):
    """Detect an already persisted main category update."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    save_memory(memory, tmp_path)
    before = load_memory(state.user_id, tmp_path).model_dump()

    result = tools._check_write_state(
        {
            "action": "open_main",
            "message_ids": message_ids,
            "name": "Courses",
            "target_id": None
        },
        state,
        tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"
    assert result["data"]["proposal_id"] is None

    # State verification must not modify memory
    assert load_memory(
        state.user_id, tmp_path
    ).model_dump() == before


def test_state_check_main_not_applied(tmp_path):
    """Detect a main category update that was not applied."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    save_memory(memory, tmp_path)
    before = load_memory(state.user_id, tmp_path).model_dump()

    result = tools._check_write_state(
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        tmp_path
    )

    assert result is None

    # State verification must not create a category
    assert load_memory(
        state.user_id, tmp_path
    ).model_dump() == before


def test_state_check_pending_subcategory(tmp_path):
    """Recover the ID of an already saved subcategory proposal."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    memory.proposals.append(
        Proposal(
            id="p_test_sub",
            action="propose_sub",
            message_ids=message_ids,
            target_id="c1",
            name="Python",
            status="pending"
        )
    )

    save_memory(memory, tmp_path)
    before = load_memory(state.user_id, tmp_path).model_dump()

    result = tools._check_write_state(
        {
            "action": "propose_sub",
            "message_ids": ["e001", "e002", "e003", "e004"],
            "name": " python ",
            "target_id": "c1"
        },
        state,
        tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"
    assert result["data"]["proposal_id"] == "p_test_sub"

    # No duplicate proposal or additional changes
    assert load_memory(
        state.user_id, tmp_path
    ).model_dump() == before


def test_state_check_pending_manual_assignment(tmp_path):
    """Recover a saved proposal without changing a manual assignment."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id="c2", name="Exams")
    ])

    memory.assignments["e001"] = Assignment(
        category_id="c1",
        manual=True
    )

    memory.proposals.append(
        Proposal(
            id="p_test_manual",
            action="change_manual",
            message_ids=["e001"],
            target_id="c2",
            name=None,
            status="pending"
        )
    )

    save_memory(memory, tmp_path)
    before = load_memory(state.user_id, tmp_path).model_dump()

    result = tools._check_write_state(
        {
            "action": "assign",
            "message_ids": ["e001"],
            "name": None,
            "target_id": "c2"
        },
        state,
        tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"
    assert result["data"]["proposal_id"] == "p_test_manual"

    # Manual assignment and proposal must remain unchanged
    assert load_memory(
        state.user_id, tmp_path
    ).model_dump() == before


def test_state_check_read_failure(tmp_path, monkeypatch):
    """Return a non-retryable error if memory cannot be verified."""

    state = _make_state()

    def failing_load_memory(*args, **kwargs):
        raise OSError("Simulated memory read failure.")

    monkeypatch.setattr(
        tools,
        "load_memory",
        failing_load_memory
    )

    result = tools._check_write_state(
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "state_check_failed"
    assert result["error"]["retryable"] is False


def test_successful_tool_attempt(tmp_path):
    """Record exactly one attempt when a tool succeeds."""

    state = _make_state()

    result = run_tool(
        "get_categories",
        {},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    assert result["attempts"] == [
        {"attempt": 1, "status": "ok"}
    ]


def test_transient_failure_then_success(tmp_path, monkeypatch):
    """Retry a transient failure once and record both attempts."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        if len(calls) == 1:
            return tools.err(
                "timeout",
                "Simulated timeout.",
                retryable=True
            )

        return tools._execute_tool_once(
            name, args, state, base_dir
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "get_categories",
        {},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert len(calls) == 2

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "attempt": 2,
            "status": "ok"
        }
    ]


def test_transient_failure_retry_limit(tmp_path, monkeypatch):
    """Stop after the initial attempt and one retry."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        return tools.err(
            "timeout",
            "Simulated timeout.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "get_categories",
        {},
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 2
    assert result["status"] == "error"
    assert result["error"]["type"] == "tool_failed"
    assert result["error"]["retryable"] is True

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "attempt": 2,
            "status": "error",
            "code": "timeout",
            "transient": True
        }
    ]


def test_permanent_failure_no_retry(tmp_path, monkeypatch):
    """Never retry a permanent tool failure."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        return tools.err(
            "permission_denied",
            "Simulated permission denial.",
            retryable=False
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "get_categories",
        {},
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "error"
    assert result["error"]["type"] == "permission_denied"

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "permission_denied",
            "transient": False
        }
    ]


def test_invalid_input_no_attempts(tmp_path, monkeypatch):
    """Reject invalid input without executing the tool."""

    state = _make_state()

    def unexpected_execution(*args, **kwargs):
        raise AssertionError(
            "Invalid input must not execute a tool."
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        unexpected_execution
    )

    result = run_tool(
        "search_emails",
        {},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "invalid_input"
    assert result["attempts"] == []


def test_write_retry_before_save(tmp_path, monkeypatch):
    """Retry a write only after confirming that memory is unchanged."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        if len(calls) == 1:
            return tools.err(
                "timeout",
                "Timeout before saving.",
                retryable=True
            )

        return tools._execute_tool_once(
            name, args, state, base_dir
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"
    assert len(calls) == 2

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "get_categories",
            "applied": False
        },
        {
            "attempt": 2,
            "status": "ok"
        }
    ]

    memory = load_memory(state.user_id, tmp_path)

    categories = [
        category for category in memory.categories
        if category.name == "Courses"
    ]

    assert len(categories) == 1

    for mid in ["e001", "e002", "e003"]:
        assert memory.assignments[mid].category_id == categories[0].id


def test_write_timeout_after_save(tmp_path, monkeypatch):
    """Recover a committed write without executing it again."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        saved_result = tools._execute_tool_once(
            name, args, state, base_dir
        )

        assert saved_result["status"] == "ok"

        return tools.err(
            "timeout",
            "Timeout after saving.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"
    assert len(calls) == 1

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "get_categories",
            "applied": True
        }
    ]

    memory = load_memory(state.user_id, tmp_path)

    categories = [
        category for category in memory.categories
        if category.name == "Courses"
    ]

    assert len(categories) == 1

    for mid in ["e001", "e002", "e003"]:
        assert memory.assignments[mid].category_id == categories[0].id


def test_pending_proposal_timeout_after_save(tmp_path, monkeypatch):
    """Recover a saved pending proposal without duplicating it."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c1",
            manual=False
        )

    save_memory(memory, tmp_path)

    calls = []
    saved_proposal_ids = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        saved_result = tools._execute_tool_once(
            name, args, state, base_dir
        )

        assert saved_result["status"] == "ok"
        assert saved_result["data"]["result"] == "pending"

        saved_proposal_ids.append(
            saved_result["data"]["proposal_id"]
        )

        return tools.err(
            "timeout",
            "Timeout after saving proposal.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_categories",
        {
            "action": "propose_sub",
            "message_ids": message_ids,
            "name": "Python",
            "target_id": "c1"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"
    assert result["data"]["proposal_id"] == saved_proposal_ids[0]
    assert len(calls) == 1

    assert result["attempts"][-1] == {
        "state_check": "get_categories",
        "applied": True
    }

    updated_memory = load_memory(state.user_id, tmp_path)

    assert len(updated_memory.proposals) == 1
    assert updated_memory.proposals[0].id == saved_proposal_ids[0]
    assert updated_memory.proposals[0].status == "pending"

    assert updated_memory.categories == memory.categories
    assert updated_memory.assignments == memory.assignments


def test_write_retry_exhausted_no_change(tmp_path, monkeypatch):
    """Confirm unchanged memory before reporting exhausted retries."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id, tmp_path
    ).model_dump(mode="json")

    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        return tools.err(
            "timeout",
            "Simulated timeout.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 2
    assert result["status"] == "error"
    assert result["error"]["type"] == "tool_failed"
    assert result["error"]["retryable"] is True
    assert "no change made" in result["error"]["message"]

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "get_categories",
            "applied": False
        },
        {
            "attempt": 2,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "get_categories",
            "applied": False
        }
    ]

    after = load_memory(
        state.user_id, tmp_path
    ).model_dump(mode="json")

    assert before == after


def test_write_retry_state_check_failure(tmp_path, monkeypatch):
    """Stop execution when persistent memory cannot be verified."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        return tools.err(
            "timeout",
            "Simulated timeout.",
            retryable=True
        )

    def failing_state_check(args, state, base_dir):
        return tools.err(
            "state_check_failed",
            "Unable to verify mailbox memory.",
            retryable=False
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    monkeypatch.setattr(
        tools,
        "_check_write_state",
        failing_state_check
    )

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "error"
    assert result["error"]["type"] == "state_check_failed"
    assert result["error"]["retryable"] is False

    assert result["attempts"][-1] == {
        "state_check": "get_categories",
        "applied": None
    }

    assert "no change made" not in result["error"]["message"]


def test_write_retry_partial_memory_change(tmp_path, monkeypatch):
    """Do not retry when memory changed but the update is incomplete."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        memory = load_memory(state.user_id, base_dir)

        # Simulate an incomplete persisted update
        memory.categories.append(
            Category(id="c_partial", name="Courses")
        )

        save_memory(memory, base_dir)

        return tools.err(
            "timeout",
            "Timeout after partial update.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "error"
    assert result["error"]["type"] == "state_check_failed"
    assert result["error"]["retryable"] is False

    assert result["attempts"][-1] == {
        "state_check": "get_categories",
        "applied": None
    }

    assert "no change made" not in result["error"]["message"]

    memory = load_memory(state.user_id, tmp_path)

    assert len([
        category for category in memory.categories
        if category.name == "Courses"
    ]) == 1


def test_assignment_timeout_after_save(tmp_path, monkeypatch):
    """Recover a saved automatic assignment without repeating the write."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    save_memory(memory, tmp_path)

    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        saved_result = tools._execute_tool_once(
            name, args, state, base_dir
        )

        assert saved_result["status"] == "ok"
        assert saved_result["data"]["result"] == "done"

        return tools.err(
            "timeout",
            "Timeout after saving assignment.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_categories",
        {
            "action": "assign",
            "message_ids": ["e001"],
            "name": None,
            "target_id": "c1"
        },
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "get_categories",
            "applied": True
        }
    ]

    updated_memory = load_memory(
        state.user_id, tmp_path
    )

    assignment = updated_memory.assignments["e001"]

    assert assignment.category_id == "c1"
    assert assignment.manual is False
    assert updated_memory.proposals == []


def test_attempts_in_all_tool_contracts():
    """Require execution history in every registered tool output."""

    for name, contract in tools.TOOL_CONTRACTS.items():

        output_schema = contract["output_schema"]

        success_schema, error_schema = output_schema["oneOf"]

        for schema in (success_schema, error_schema):

            assert "attempts" in schema["required"], name

            attempts_schema = schema["properties"]["attempts"]

            assert attempts_schema["type"] == "array"

            variants = attempts_schema["items"]["oneOf"]

            assert len(variants) == 3

            assert {
                "attempt", "status"
            } == set(variants[0]["required"])

            assert {
                "attempt", "status", "code", "transient"
            } == set(variants[1]["required"])

            assert {
                "state_check", "applied"
            } == set(variants[2]["required"])


def test_write_process_timeout(tmp_path, monkeypatch):
    """Verify that write execution supports process timeouts."""

    state = _make_state()

    monkeypatch.setattr(
        tools,
        "TOOL_TIMEOUT_SECONDS",
        0
    )

    result = tools._execute_write_with_timeout(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e001", "e002", "e003"],
            "name": "Courses",
            "target_id": None
        },
        state,
        tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "timeout"
    assert result["error"]["retryable"] is True


def test_tool_execution_routing(tmp_path, monkeypatch):
    """Route read tools to threads and write tools to processes."""

    state = _make_state()
    calls = []

    def fake_read(name, args, state, base_dir):
        calls.append(("read", name))
        return tools.ok({})

    def fake_write(name, args, state, base_dir):
        calls.append(("write", name))
        return tools.ok({})

    monkeypatch.setattr(
        tools,
        "_execute_read_with_timeout",
        fake_read
    )

    monkeypatch.setattr(
        tools,
        "_execute_write_with_timeout",
        fake_write
    )

    for name in (
        "search_emails",
        "get_categories",
        "update_categories",
        "check_timeline",
        "update_timeline"
    ):

        tools._execute_with_timeout(
            name,
            {},
            state,
            tmp_path
        )

    assert calls == [
        ("read", "search_emails"),
        ("read", "get_categories"),
        ("write", "update_categories"),
        ("read", "check_timeline"),
        ("write", "update_timeline")
    ]


def test_slow_write_process_cannot_save_after_termination(tmp_path):
    """Ensure a terminated worker cannot perform a late write."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id, tmp_path
    ).model_dump(mode="json")

    context = multiprocessing.get_context("spawn")

    parent_conn, child_conn = context.Pipe(duplex=False)

    process = context.Process(
        target=_slow_write_worker,
        args=(
            child_conn,
            "update_categories",
            {},
            state,
            tmp_path
        )
    )

    try:
        process.start()
        child_conn.close()

        # Confirm that the worker actually started
        assert parent_conn.poll(5)
        assert parent_conn.recv() == "started"

        # Simulate expiration of the execution deadline
        process.terminate()
        process.join(timeout=5)

        # Verify that execution has stopped
        assert not process.is_alive()
        assert process.exitcode is not None

        after = load_memory(
            state.user_id, tmp_path
        ).model_dump(mode="json")

        # Verify that no delayed write was persisted
        assert after == before

    finally:
        if process.pid is not None:
            if process.is_alive():
                process.kill()
                process.join()

            process.close()

        parent_conn.close()
        child_conn.close()

def test_check_timeline_valid_input():
    """Accept required fields and optional timeline filters."""

    result = tools.CheckTimelineInput(
        course="Python",
        type="submission"
    )

    assert result.course == "Python"
    assert result.type == "submission"
    assert result.title is None
    assert result.date_text is None
    assert result.source_id is None

    result = tools.CheckTimelineInput(
        course="Python",
        type="exam",
        title="Final Exam",
        date_text="2026-12-20",
        source_id="e001"
    )

    assert result.title == "Final Exam"
    assert result.date_text == "2026-12-20"
    assert result.source_id == "e001"

@pytest.mark.parametrize("args", [
    {"type": "exam"},
    {"course": "Python"},
    {"course": " ", "type": "exam"},
    {"course": "Python", "type": "meeting"},
    {"course": "Python", "type": "exam", "title": ""},
    {"course": "Python", "type": "exam", "user_id": "user_b"},
])
def test_check_timeline_invalid_input(args):
    """Reject invalid or unauthorized input fields."""

    with pytest.raises(ValidationError):
        tools.CheckTimelineInput.model_validate(args)

def test_update_timeline_valid_input():
    """Accept valid create and update requests."""

    args = {
        "course": "Python",
        "type": "submission",
        "title": "HW3",
        "date": "2026-12-20",
        "sources": ["e001"]
    }

    created = tools.UpdateTimelineInput(
        action="create",
        **args
    )

    assert created.action == "create"
    assert created.event_id is None

    updated = tools.UpdateTimelineInput(
        action="update",
        event_id="t_123",
        **args
    )

    assert updated.action == "update"
    assert updated.event_id == "t_123"
    assert updated.date == "2026-12-20"
    assert updated.sources == ["e001"]

@pytest.mark.parametrize("changes", [
    {"action": "delete"},
    {"type": "meeting"},
    {"course": ""},
    {"title": " "},
    {"date": "20/12/2026"},
    {"date": "2026-02-30"},
    {"sources": []},
    {"sources": [""]},
    {"sources": ["e001", "e001"]},
    {"action": "update"},
    {"event_id": "t_123"},
    {"action": "update", "event_id": "invalid"},
    {"user_id": "user_b"},
])
def test_update_timeline_invalid_input(changes):
    """Reject invalid timeline write requests."""

    args = {
        "action": "create",
        "course": "Python",
        "type": "submission",
        "title": "HW3",
        "date": "2026-12-20",
        "sources": ["e001"]
    }

    args.update(changes)

    with pytest.raises(ValidationError):
        tools.UpdateTimelineInput.model_validate(args)

def test_timeline_tool_registration(tmp_path):
    """Expose all implemented timeline tools."""

    state = _make_state()

    assert set(tools.TOOL_CONTRACTS) == {
        "search_emails",
        "get_categories",
        "update_categories",
        "check_timeline",
        "update_timeline"
    }

    assert set(tools.TOOL_INPUT_MODELS) == set(
        tools.TOOL_CONTRACTS
    )

    for name in (
        "check_timeline",
        "update_timeline"
    ):

        result = run_tool(
            name,
            {},
            state,
            base_dir=tmp_path
        )

        assert result["status"] == "error"
        assert result["error"]["type"] == "invalid_input"
        assert result["error"]["retryable"] is False
        assert result["attempts"] == []

def test_timeline_contract_fields():
    """Verify timeline contracts and structured output schemas."""

    check_contract = tools.CHECK_TIMELINE_CONTRACT
    update_contract = tools.UPDATE_TIMELINE_CONTRACT

    assert check_contract["name"] == "check_timeline"
    assert update_contract["name"] == "update_timeline"

    assert set(
        check_contract["input_schema"]["required"]
    ) == {
        "course",
        "type"
    }

    assert set(
        update_contract["input_schema"]["required"]
    ) == {
        "action",
        "course",
        "type",
        "title",
        "date",
        "sources"
    }

    # Verify the common success and error envelopes
    for contract in (
        check_contract,
        update_contract
    ):

        output = contract["output_schema"]["oneOf"]

        assert len(output) == 2

        success_schema = output[0]
        error_schema = output[1]

        assert (
            success_schema["properties"]["status"]["const"]
            == "ok"
        )

        assert set(success_schema["required"]) == {
            "status",
            "data",
            "attempts"
        }

        assert (
            error_schema["properties"]["status"]["const"]
            == "error"
        )

        assert set(error_schema["required"]) == {
            "status",
            "error",
            "attempts"
        }

        assert (
            contract["input_schema"]["additionalProperties"]
            is False
        )

    # Verify the timeline read result
    check_data = (
        check_contract["output_schema"]["oneOf"][0]
        ["properties"]["data"]
    )

    assert set(check_data["required"]) == {
        "events",
        "parsed_date",
        "date_in_source"
    }

    # Verify the timeline write result
    update_data = (
        update_contract["output_schema"]["oneOf"][0]
        ["properties"]["data"]["oneOf"]
    )

    assert len(update_data) == 2

    done_schema = update_data[0]
    pending_schema = update_data[1]

    assert (
        done_schema["properties"]["result"]["const"]
        == "done"
    )

    assert set(done_schema["required"]) == {
        "result"
    }

    assert (
        pending_schema["properties"]["result"]["const"]
        == "pending"
    )

    assert set(pending_schema["required"]) == {
        "result",
        "proposal_id"
    }


def test_category_dedupe_ignores_timeline_proposals(
    tmp_path, monkeypatch
):
    """Do not reuse timeline proposals for category updates."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    # Deliberately use the same ID in both namespaces
    shared_id = "t_shared"

    memory.categories.extend([
        Category(id="c1", name="Courses"),
        Category(id=shared_id, name="Exams")
    ])

    memory.assignments["e001"] = Assignment(
        category_id="c1",
        manual=True
    )

    memory.timeline.append(
        TimelineEvent(
            event_id=shared_id,
            course="Python",
            type="exam",
            title="Final Exam",
            date="2026-12-15",
            sources=["e002"],
            manual=True
        )
    )

    memory.proposals.append(
        Proposal(
            id="p_timeline",
            tool="update_timeline",
            action="change_manual",
            message_ids=["e001"],
            target_id=shared_id,
            timeline=TimelineChange(
                action="update",
                event_id=shared_id,
                course="Python",
                type="exam",
                title="Final Exam",
                date="2026-12-20",
                sources=["e001"]
            )
        )
    )

    save_memory(memory, tmp_path)

    # Isolate proposal matching from permission logic
    monkeypatch.setattr(
        tools,
        "authorize",
        lambda *args: (
            tools.NEEDS_APPROVAL,
            "Approval required."
        )
    )

    result = tools.update_categories(
        action="assign",
        message_ids=["e001"],
        name=None,
        target_id=shared_id,
        state=state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"
    assert result["data"]["proposal_id"] != "p_timeline"

    updated = load_memory(state.user_id, tmp_path)

    assert len(updated.proposals) == 2

    assert updated.proposals[0].tool == "update_timeline"
    assert updated.proposals[1].tool == "update_categories"

    # Existing timeline and assignments must remain unchanged
    assert updated.timeline == memory.timeline
    assert updated.assignments == memory.assignments


def test_category_state_check_ignores_timeline_proposals(
    tmp_path
):
    """Never recover a timeline proposal as a category proposal."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    shared_id = "t_shared"

    memory.categories.append(
        Category(id=shared_id, name="Exams")
    )

    memory.timeline.append(
        TimelineEvent(
            event_id=shared_id,
            course="Python",
            type="exam",
            title="Final Exam",
            date="2026-12-15",
            sources=["e002"],
            manual=True
        )
    )

    memory.proposals.append(
        Proposal(
            id="p_timeline",
            tool="update_timeline",
            action="change_manual",
            message_ids=["e001"],
            target_id=shared_id,
            timeline=TimelineChange(
                action="update",
                event_id=shared_id,
                course="Python",
                type="exam",
                title="Final Exam",
                date="2026-12-20",
                sources=["e001"]
            )
        )
    )

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id, tmp_path
    ).model_dump()

    result = tools._check_write_state(
        {
            "action": "assign",
            "message_ids": ["e001"],
            "name": None,
            "target_id": shared_id
        },
        state,
        tmp_path
    )

    assert result is None

    assert load_memory(
        state.user_id, tmp_path
    ).model_dump() == before

def test_check_timeline_valid_execution(tmp_path):
    """Return matching events and verify the source date."""

    state = _make_state()

    memory = MailboxMemory(
        user_id=state.user_id,
        timeline=[
            TimelineEvent(
                event_id="t_exam",
                course="מבני נתונים",
                type="exam",
                title="Final Exam",
                date="2027-01-20",
                sources=["e003"]
            ),
            TimelineEvent(
                event_id="t_hw1",
                course="מבני נתונים",
                type="submission",
                title="HW1",
                date="2026-12-03",
                sources=["e001"]
            ),
            TimelineEvent(
                event_id="t_other",
                course="בסיסי נתונים",
                type="exam",
                title="Final Exam",
                date="2027-01-28",
                sources=["e012"]
            )
        ]
    )

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id, tmp_path
    ).model_dump(mode="json")

    result = run_tool(
        "check_timeline",
        {
            "course": "מבני נתונים",
            "type": "exam",
            "title": " final exam ",
            "date_text": "25.01.2027",
            "source_id": "e005"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    data = result["data"]

    assert len(data["events"]) == 1
    assert data["events"][0]["event_id"] == "t_exam"
    assert data["events"][0]["date"] == "2027-01-20"

    assert data["parsed_date"] == "2027-01-25"
    assert data["date_in_source"] is True

    assert result["attempts"] == [
        {"attempt": 1, "status": "ok"}
    ]

    after = load_memory(
        state.user_id, tmp_path
    ).model_dump(mode="json")

    assert after == before

@pytest.mark.parametrize("args", [
    {"type": "exam"},
    {"course": "Python"},
    {"course": "Python", "type": "meeting"},
    {"course": "", "type": "exam"},
    {
        "course": "Python",
        "type": "exam",
        "user_id": "user_b"
    },
])
def test_check_timeline_invalid_execution(args, tmp_path):
    """Reject invalid arguments before tool execution."""

    state = _make_state()

    result = run_tool(
        "check_timeline",
        args,
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "invalid_input"
    assert result["error"]["retryable"] is False
    assert result["attempts"] == []

@pytest.mark.parametrize("date_text", [
    "31.02.2026",
    "next week",
    "15.12",
])
def test_check_timeline_unparseable_date(
    date_text, tmp_path
):
    """Reject invalid or incomplete calendar dates."""

    state = _make_state()

    result = run_tool(
        "check_timeline",
        {
            "course": "Python",
            "type": "exam",
            "date_text": date_text
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "date_not_parsed"
    assert result["error"]["retryable"] is False

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "date_not_parsed",
            "transient": False
        }
    ]

@pytest.mark.parametrize("date_text", [
    "30.01.2027",
    "25.11.2026",
])
def test_check_timeline_date_not_in_source(
    date_text, tmp_path
):
    """Do not treat missing dates or email metadata as evidence."""

    state = _make_state()

    result = run_tool(
        "check_timeline",
        {
            "course": "מבני נתונים",
            "type": "exam",
            "date_text": date_text,
            "source_id": "e005"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["date_in_source"] is False

def test_check_timeline_without_date(tmp_path):
    """Read events without requiring a date or source."""

    state = _make_state()

    result = run_tool(
        "check_timeline",
        {
            "course": "Python",
            "type": "exam"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    assert result["data"] == {
        "events": [],
        "parsed_date": None,
        "date_in_source": None
    }

@pytest.mark.parametrize("source_id", [
    "e040",
    "e999",
])
def test_check_timeline_invalid_source(
    source_id, tmp_path
):
    """Reject foreign or nonexistent email sources."""

    state = _make_state()

    result = run_tool(
        "check_timeline",
        {
            "course": "Python",
            "type": "exam",
            "date_text": "20.12.2026",
            "source_id": source_id
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "not_found"
    assert result["error"]["retryable"] is False
    assert len(result["attempts"]) == 1

def test_check_timeline_user_isolation(tmp_path):
    """Never expose another user's timeline events."""

    memory = MailboxMemory(
        user_id="user_b",
        timeline=[
            TimelineEvent(
                event_id="t_private",
                course="Python",
                type="exam",
                title="Final Exam",
                date="2026-12-20",
                sources=["e040"]
            )
        ]
    )

    save_memory(memory, tmp_path)

    state = _make_state()

    result = run_tool(
        "check_timeline",
        {
            "course": "Python",
            "type": "exam"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["events"] == []

    other_memory = load_memory("user_b", tmp_path)

    assert len(other_memory.timeline) == 1
    assert other_memory.timeline[0].event_id == "t_private"

def test_check_timeline_transient_failure(
    tmp_path, monkeypatch
):
    """Retry a temporary timeline read failure once."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        if len(calls) == 1:
            return tools.err(
                "timeout",
                "Simulated timeline timeout.",
                retryable=True
            )

        return tools._execute_tool_once(
            name, args, state, base_dir
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "check_timeline",
        {
            "course": "מבני נתונים",
            "type": "exam",
            "date_text": "25.01.2027",
            "source_id": "e005"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["date_in_source"] is True

    assert calls == [
        "check_timeline",
        "check_timeline"
    ]

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "attempt": 2,
            "status": "ok"
        }
    ]

def test_check_timeline_retry_exhausted(
    tmp_path, monkeypatch
):
    """Stop after the allowed timeline read attempts."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        return tools.err(
            "timeout",
            "Simulated persistent timeout.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "check_timeline",
        {
            "course": "Python",
            "type": "exam"
        },
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 2
    assert result["status"] == "error"
    assert result["error"]["type"] == "tool_failed"
    assert result["error"]["retryable"] is True

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "attempt": 2,
            "status": "error",
            "code": "timeout",
            "transient": True
        }
    ]

def _make_timeline_execution_memory(manual=False):
    """Create memory with an existing exam event."""

    return MailboxMemory(
        user_id="user_a",
        timeline=[
            TimelineEvent(
                event_id="t_exam",
                course="מבני נתונים",
                type="exam",
                title="Final Exam",
                date="2027-01-20",
                sources=["e003"],
                manual=manual
            )
        ]
    )


def _make_timeline_execution_create(**changes):
    """Build a valid timeline creation request."""

    args = {
        "action": "create",
        "course": "מבני נתונים",
        "type": "exam",
        "title": "Final Exam",
        "date": "2027-01-20",
        "sources": ["e003"]
    }

    args.update(changes)

    return args


def _make_timeline_execution_update(**changes):
    """Build a valid timeline update request."""

    args = {
        "action": "update",
        "event_id": "t_exam",
        "course": "מבני נתונים",
        "type": "exam",
        "title": "Final Exam",
        "date": "2027-01-25",
        "sources": ["e005"]
    }

    args.update(changes)

    return args

def test_update_timeline_create_execution(tmp_path):
    """Create and persist a new timeline event."""

    state = _make_state()
    args = _make_timeline_execution_create()

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result == {
        "status": "ok",
        "data": {
            "result": "done"
        }
    }

    memory = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(memory.timeline) == 1
    assert memory.proposals == []

    event = memory.timeline[0]

    assert event.event_id.startswith("t_")
    assert event.course == "מבני נתונים"
    assert event.type == "exam"
    assert event.title == "Final Exam"
    assert event.date == "2027-01-20"
    assert event.sources == ["e003"]
    assert event.manual is False
    assert event.updated_at is not None

def test_update_timeline_automatic_execution(tmp_path):
    """Update an automatic event without creating a duplicate."""

    state = _make_state()
    memory = _make_timeline_execution_memory()

    save_memory(memory, tmp_path)

    args = _make_timeline_execution_update()

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result == {
        "status": "ok",
        "data": {
            "result": "done"
        }
    }

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(saved.timeline) == 1
    assert saved.proposals == []

    event = saved.timeline[0]

    assert event.event_id == "t_exam"
    assert event.course == "מבני נתונים"
    assert event.type == "exam"
    assert event.title == "Final Exam"
    assert event.date == "2027-01-25"
    assert event.sources == ["e003", "e005"]
    assert event.manual is False
    assert event.updated_at is not None

def test_update_timeline_manual_execution(tmp_path):
    """Save a pending proposal without modifying a manual event."""

    state = _make_state()
    memory = _make_timeline_execution_memory(
        manual=True
    )

    save_memory(memory, tmp_path)

    before_event = memory.timeline[0].model_dump()

    args = _make_timeline_execution_update()

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(saved.timeline) == 1
    assert len(saved.proposals) == 1

    # The original event must remain unchanged
    assert saved.timeline[0].model_dump() == before_event

    proposal = saved.proposals[0]

    assert proposal.id == result["data"]["proposal_id"]
    assert proposal.id.startswith("p_")
    assert proposal.tool == "update_timeline"
    assert proposal.action == "change_manual"
    assert proposal.target_id == "t_exam"
    assert proposal.status == "pending"
    assert proposal.message_ids == ["e005"]
    assert proposal.approval_id is None
    assert proposal.decided_at is None

    assert proposal.timeline is not None
    assert proposal.timeline.action == "update"
    assert proposal.timeline.event_id == "t_exam"
    assert proposal.timeline.course == "מבני נתונים"
    assert proposal.timeline.type == "exam"
    assert proposal.timeline.title == "Final Exam"
    assert proposal.timeline.date == "2027-01-25"
    assert proposal.timeline.sources == ["e005"]

def test_update_timeline_duplicate_pending_proposal(tmp_path):
    """Reuse an identical pending timeline proposal."""

    state = _make_state()
    memory = _make_timeline_execution_memory(
        manual=True
    )

    save_memory(memory, tmp_path)

    args = _make_timeline_execution_update()

    first = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    before_second = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    second = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert first["status"] == "ok"
    assert second["status"] == "ok"

    assert first["data"]["result"] == "pending"
    assert second["data"]["result"] == "pending"

    assert (
        first["data"]["proposal_id"]
        == second["data"]["proposal_id"]
    )

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(saved.proposals) == 1
    assert saved.timeline[0].date == "2027-01-20"
    assert saved.model_dump() == before_second

@pytest.mark.parametrize("manual, changes", [
    (
        False,
        {"date": "2027-01-30"}
    ),
    (
        True,
        {"date": "2027-01-30"}
    ),
    (
        False,
        {"sources": ["e040"]}
    ),
    (
        False,
        {"event_id": "t_missing"}
    ),
    (
        False,
        {"date": "2027-01-20"}
    ),
    (
        False,
        {"course": "Java"}
    ),
])
def test_update_timeline_denied_execution(
    manual,
    changes,
    tmp_path
):
    """Reject forbidden changes without modifying memory."""

    state = _make_state()
    memory = _make_timeline_execution_memory(
        manual=manual
    )

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    args = _make_timeline_execution_update(
        **changes
    )

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "permission_denied"
    assert result["error"]["retryable"] is False

    after = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    assert after == before
    assert after["proposals"] == []

def test_update_timeline_duplicate_create_execution(tmp_path):
    """Reject duplicate event creation without changing memory."""

    state = _make_state()
    memory = _make_timeline_execution_memory()

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    args = _make_timeline_execution_create()

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "permission_denied"
    assert "duplicate" in result["error"]["message"]

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(saved.timeline) == 1
    assert saved.model_dump() == before

def test_update_timeline_execution_user_isolation(tmp_path):
    """A timeline write must not modify another user's memory."""

    state = _make_state()

    other_memory = MailboxMemory(
        user_id="user_b",
        timeline=[
            TimelineEvent(
                event_id="t_private",
                course="Python",
                type="exam",
                title="Final Exam",
                date="2027-02-01",
                sources=["e040"]
            )
        ]
    )

    save_memory(other_memory, tmp_path)

    before_other = load_memory(
        "user_b",
        tmp_path
    ).model_dump()

    args = _make_timeline_execution_create()

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"

    saved_a = load_memory(
        "user_a",
        tmp_path
    )

    saved_b = load_memory(
        "user_b",
        tmp_path
    )

    assert len(saved_a.timeline) == 1
    assert saved_a.timeline[0].sources == ["e003"]

    assert saved_b.model_dump() == before_other

def test_update_timeline_preserves_categories(tmp_path):
    """Timeline updates must preserve existing category data."""

    state = _make_state()

    memory = MailboxMemory(
        user_id=state.user_id
    )

    memory.categories.append(
        Category(
            id="c_courses",
            name="Courses"
        )
    )

    memory.assignments["e001"] = Assignment(
        category_id="c_courses",
        manual=True
    )

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    args = _make_timeline_execution_create()

    result = tools.update_timeline(
        **args,
        state=state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    after = saved.model_dump()

    assert len(saved.timeline) == 1

    assert after["categories"] == before["categories"]
    assert after["assignments"] == before["assignments"]
    assert after["proposals"] == before["proposals"]


def test_timeline_retry_before_save(
    tmp_path,
    monkeypatch,
):
    """Retry only after verifying unchanged timeline memory."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        if len(calls) == 1:

            return tools.err(
                "timeout",
                "Timeout before saving.",
                retryable=True
            )

        return tools._execute_tool_once(
            name,
            args,
            state,
            base_dir
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_create(),
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"] == {"result": "done"}
    assert len(calls) == 2

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "check_timeline",
            "applied": False
        },
        {
            "attempt": 2,
            "status": "ok"
        }
    ]

    saved = load_memory(state.user_id, tmp_path)

    assert len(saved.timeline) == 1
    assert saved.timeline[0].date == "2027-01-20"

@pytest.mark.parametrize("action", [
    "create",
    "update"
])
def test_timeline_timeout_after_save(
    action,
    tmp_path,
    monkeypatch
):
    """Recover an already saved event without repeating the write."""

    state = _make_state()
    calls = []

    if action == "create":

        args = _make_timeline_execution_create()

    else:

        memory = _make_timeline_execution_memory()

        save_memory(memory, tmp_path)

        args = _make_timeline_execution_update()

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        saved_result = tools._execute_tool_once(
            name,
            args,
            state,
            base_dir
        )

        assert saved_result["status"] == "ok"
        assert saved_result["data"]["result"] == "done"

        return tools.err(
            "timeout",
            "Timeout after saving.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_timeline",
        args,
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"] == {"result": "done"}
    assert len(calls) == 1

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "check_timeline",
            "applied": True
        }
    ]

    saved = load_memory(state.user_id, tmp_path)

    assert len(saved.timeline) == 1
    assert saved.timeline[0].date == args["date"]

    if action == "update":

        assert saved.timeline[0].event_id == "t_exam"
        assert saved.timeline[0].sources == [
            "e003",
            "e005"
        ]

def test_timeline_pending_proposal_timeout(
    tmp_path,
    monkeypatch
):
    """Recover a saved pending proposal without duplication."""

    state = _make_state()

    memory = _make_timeline_execution_memory(
        manual=True
    )

    save_memory(memory, tmp_path)

    calls = []
    proposal_ids = []

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        saved_result = tools._execute_tool_once(
            name,
            args,
            state,
            base_dir
        )

        assert saved_result["status"] == "ok"
        assert saved_result["data"]["result"] == "pending"

        proposal_ids.append(
            saved_result["data"]["proposal_id"]
        )

        return tools.err(
            "timeout",
            "Timeout after saving proposal.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_update(),
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    assert result["data"] == {
        "result": "pending",
        "proposal_id": proposal_ids[0]
    }

    assert len(calls) == 1

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "check_timeline",
            "applied": True
        }
    ]

    saved = load_memory(state.user_id, tmp_path)

    assert len(saved.proposals) == 1
    assert saved.proposals[0].id == proposal_ids[0]
    assert saved.proposals[0].status == "pending"

    assert saved.timeline[0].date == "2027-01-20"
    assert saved.timeline[0].manual is True

def test_timeline_retry_exhausted_no_change(
    tmp_path,
    monkeypatch
):
    """Report exhausted retries only after verifying no changes."""

    state = _make_state()
    memory = _make_timeline_execution_memory()

    save_memory(memory, tmp_path)

    before = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    calls = []

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        return tools.err(
            "timeout",
            "Simulated persistent timeout.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_update(),
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 2
    assert result["status"] == "error"
    assert result["error"]["type"] == "tool_failed"
    assert result["error"]["retryable"] is True
    assert "no change made" in result["error"]["message"]

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "check_timeline",
            "applied": False
        },
        {
            "attempt": 2,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "state_check": "check_timeline",
            "applied": False
        }
    ]

    after = load_memory(
        state.user_id,
        tmp_path
    ).model_dump()

    assert after == before

def test_timeline_retry_state_check_failure(
    tmp_path,
    monkeypatch
):
    """Do not retry when saved timeline memory cannot be verified."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        return tools.err(
            "timeout",
            "Simulated timeout.",
            retryable=True
        )

    def failing_state_check(
        args,
        state,
        base_dir,
        before_snapshot
    ):

        return tools.err(
            "state_check_failed",
            "Unable to verify saved timeline memory.",
            retryable=False
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    monkeypatch.setattr(
        tools,
        "_check_timeline_write_state",
        failing_state_check
    )

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_create(),
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "error"
    assert result["error"]["type"] == "state_check_failed"
    assert result["error"]["retryable"] is False

    assert result["attempts"][-1] == {
        "state_check": "check_timeline",
        "applied": None
    }

    assert "no change made" not in result["error"]["message"]

def test_timeline_retry_partial_memory_change(
    tmp_path,
    monkeypatch
):
    """Stop when persisted changes do not match the full request."""

    state = _make_state()
    memory = _make_timeline_execution_memory()

    save_memory(memory, tmp_path)

    calls = []

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        saved = load_memory(
            state.user_id,
            base_dir
        )

        # Simulate an incomplete update without source evidence
        saved.timeline[0].date = args["date"]

        save_memory(saved, base_dir)

        return tools.err(
            "timeout",
            "Timeout after an incomplete change.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_update(),
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "error"
    assert result["error"]["type"] == "state_check_failed"
    assert result["error"]["retryable"] is False

    assert result["attempts"][-1] == {
        "state_check": "check_timeline",
        "applied": None
    }

    assert "no change made" not in result["error"]["message"]

def test_timeline_retry_unauthorized_manual_change(
    tmp_path,
    monkeypatch
):
    """Never recover an unauthorized manual update as successful."""

    state = _make_state()

    memory = _make_timeline_execution_memory(
        manual=True
    )

    save_memory(memory, tmp_path)

    calls = []

    def fake_execute(name, args, state, base_dir):

        calls.append(name)

        saved = load_memory(
            state.user_id,
            base_dir
        )

        # Simulate an unauthorized persisted modification
        saved.timeline[0].date = args["date"]
        saved.timeline[0].sources = [
            "e003",
            "e005"
        ]

        save_memory(saved, base_dir)

        return tools.err(
            "timeout",
            "Timeout after unexpected manual change.",
            retryable=True
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_update(),
        state,
        base_dir=tmp_path
    )

    assert len(calls) == 1
    assert result["status"] == "error"
    assert result["error"]["type"] == "state_check_failed"

    assert result["attempts"][-1] == {
        "state_check": "check_timeline",
        "applied": None
    }

def test_update_timeline_dispatcher_create(tmp_path):
    """Execute and persist a timeline creation through run_tool."""

    state = _make_state()

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_create(),
        state,
        base_dir=tmp_path
    )

    assert result == {
        "status": "ok",
        "data": {
            "result": "done"
        },
        "attempts": [
            {
                "attempt": 1,
                "status": "ok"
            }
        ]
    }

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(saved.timeline) == 1
    assert saved.timeline[0].date == "2027-01-20"
    assert saved.timeline[0].sources == ["e003"]
    assert saved.timeline[0].manual is False

def test_update_timeline_dispatcher_update(tmp_path):
    """Execute an automatic timeline update through run_tool."""

    state = _make_state()
    memory = _make_timeline_execution_memory()

    save_memory(memory, tmp_path)

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_update(),
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"] == {"result": "done"}

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "ok"
        }
    ]

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(saved.timeline) == 1
    assert saved.timeline[0].event_id == "t_exam"
    assert saved.timeline[0].date == "2027-01-25"

    assert saved.timeline[0].sources == [
        "e003",
        "e005"
    ]

def test_update_timeline_dispatcher_pending(tmp_path):
    """Persist a pending proposal instead of changing a manual event."""

    state = _make_state()

    memory = _make_timeline_execution_memory(
        manual=True
    )

    save_memory(memory, tmp_path)

    before_event = memory.timeline[0].model_dump()

    result = run_tool(
        "update_timeline",
        _make_timeline_execution_update(),
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "pending"

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "ok"
        }
    ]

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert saved.timeline[0].model_dump() == before_event

    assert len(saved.proposals) == 1

    proposal = saved.proposals[0]

    assert proposal.id == result["data"]["proposal_id"]
    assert proposal.tool == "update_timeline"
    assert proposal.status == "pending"
    assert proposal.timeline.date == "2027-01-25"

@pytest.mark.parametrize("changes", [
    {"type": "meeting"},
    {"date": "2027-02-30"},
    {"sources": []},
    {"event_id": "t_invalid"},
    {"user_id": "user_b"},
])
def test_update_timeline_dispatcher_invalid_input(
    changes,
    tmp_path
):
    """Reject invalid timeline arguments before execution."""

    state = _make_state()

    args = _make_timeline_execution_create(
        **changes
    )

    result = run_tool(
        "update_timeline",
        args,
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "invalid_input"
    assert result["error"]["retryable"] is False
    assert result["attempts"] == []

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert saved.timeline == []
    assert saved.proposals == []

def test_update_timeline_dispatcher_denied(tmp_path):
    """Prevent unauthorized writes through the real dispatcher."""

    state = _make_state()

    memory = _make_timeline_execution_memory(
        manual=True
    )

    save_memory(memory, tmp_path)

    before = memory.model_dump()

    args = _make_timeline_execution_update(
        date="2027-01-30"
    )

    result = run_tool(
        "update_timeline",
        args,
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "permission_denied"
    assert result["error"]["retryable"] is False

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "permission_denied",
            "transient": False
        }
    ]

    saved = load_memory(
        state.user_id,
        tmp_path
    )

    assert saved.model_dump() == before

def test_timeline_read_after_write(tmp_path):
    """Read a persisted event using the registered timeline tools."""

    state = _make_state()

    created = run_tool(
        "update_timeline",
        _make_timeline_execution_create(),
        state,
        base_dir=tmp_path
    )

    assert created["status"] == "ok"
    assert created["data"]["result"] == "done"

    result = run_tool(
        "check_timeline",
        {
            "course": "מבני נתונים",
            "type": "exam",
            "title": "Final Exam",
            "date_text": "20.01.2027",
            "source_id": "e003"
        },
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    data = result["data"]

    assert len(data["events"]) == 1
    assert data["events"][0]["date"] == "2027-01-20"
    assert data["events"][0]["sources"] == ["e003"]
    assert data["parsed_date"] == "2027-01-20"
    assert data["date_in_source"] is True

def test_search_emails_transient_failure(tmp_path, monkeypatch):
    """Retry a temporary email search failure once."""

    state = _make_state()
    calls = []

    def fake_execute(name, args, state, base_dir):
        calls.append(name)

        if len(calls) == 1:
            return tools.err(
                "timeout",
                "Simulated email search timeout.",
                retryable=True
            )

        return tools._execute_tool_once(
            name,
            args,
            state,
            base_dir
        )

    monkeypatch.setattr(
        tools,
        "_execute_with_timeout",
        fake_execute
    )

    result = run_tool(
        "search_emails",
        {"location": UNCLASSIFIED},
        state,
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    assert calls == [
        "search_emails",
        "search_emails"
    ]

    emails = result["data"]["emails"]

    assert 1 <= len(emails) <= 10

    expected_ids = {
        email["id"]
        for email in load_emails()
        if email["mailbox"] == state.user_id
    }

    for email in emails:
        assert email["id"] in expected_ids
        assert email["category_id"] == UNCLASSIFIED

    assert result["attempts"] == [
        {
            "attempt": 1,
            "status": "error",
            "code": "timeout",
            "transient": True
        },
        {
            "attempt": 2,
            "status": "ok"
        }
    ]


def _state_at(message_id: str) -> RunState:
    """Run state while processing one user_a email (arrival position)."""
    return RunState(
        thread_id=f"user_a:{message_id}",
        user_id="user_a",
        message_id=message_id
    )


def test_arrived_ids_follow_date_then_file_order():
    """Emails arrive by date, and by file order on the same date."""

    emails = load_emails()

    # e021 is the first user_a email to arrive
    assert tools.arrived_ids(_state_at("e021"), emails) == {"e021"}

    # e030 has the same date as e021 and comes later in the file
    assert tools.arrived_ids(_state_at("e030"), emails) == {"e021", "e030"}

    # e020 is the last user_a email: every user_a email has arrived
    all_user_a = {
        email["id"]
        for email in emails
        if email["mailbox"] == "user_a"
    }
    assert tools.arrived_ids(_state_at("e020"), emails) == all_user_a

    # A message outside the dataset has no arrival position
    assert tools.arrived_ids(_state_at("x999"), emails) is None


def test_search_emails_returns_only_arrived_emails(tmp_path):
    """Emails that have not arrived yet are not found."""

    result = run_tool(
        "search_emails",
        {"location": UNCLASSIFIED},
        _state_at("e022"),
        base_dir=tmp_path
    )

    assert result["status"] == "ok"

    found = {email["id"] for email in result["data"]["emails"]}

    assert found == {"e021", "e030", "e022"}


def test_write_with_emails_not_arrived_is_rejected(tmp_path):
    """A main category cannot open from emails that have not arrived."""

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e021", "e022", "e025"],
            "name": "מלגות",
            "target_id": None
        },
        _state_at("e021"),
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "permission_denied"
    assert "e022" in result["error"]["message"]
    assert "e025" in result["error"]["message"]
    assert result["error"]["retryable"] is False
    assert result["attempts"] == []

    # Nothing was written
    memory = load_memory("user_a", tmp_path)
    assert [c.id for c in memory.categories] == [ADS_ID]
    assert memory.assignments == {}


def test_write_with_arrived_emails_is_allowed(tmp_path):
    """The same request is allowed once the third email has arrived."""

    result = run_tool(
        "update_categories",
        {
            "action": "open_main",
            "message_ids": ["e021", "e022", "e024"],
            "name": "מלגות",
            "target_id": None
        },
        _state_at("e024"),
        base_dir=tmp_path
    )

    assert result["status"] == "ok"
    assert result["data"]["result"] == "done"


def test_timeline_write_with_source_not_arrived_is_rejected(tmp_path):
    """A timeline date cannot come from an email that has not arrived."""

    result = run_tool(
        "update_timeline",
        {
            "action": "create",
            "course": "מבני נתונים",
            "type": "exam",
            "title": "Final exam",
            "date": "2027-01-25",
            "sources": ["e005"]
        },
        _state_at("e003"),
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "permission_denied"
    assert load_memory("user_a", tmp_path).timeline == []


def test_check_timeline_source_not_arrived_is_not_found(tmp_path):
    """check_timeline cannot read a source that has not arrived."""

    result = run_tool(
        "check_timeline",
        {
            "course": "מבני נתונים",
            "type": "exam",
            "date_text": "25.01.2027",
            "source_id": "e005"
        },
        _state_at("e003"),
        base_dir=tmp_path
    )

    assert result["status"] == "error"
    assert result["error"]["type"] == "not_found"


def test_agent_cannot_open_category_from_future_emails(tmp_path):
    """Through the agent loop: the denial goes back to the model and
    nothing is written."""

    email = next(
        item for item in load_emails()
        if item["id"] == "e021"
    )

    model = ScriptedModel([
        {
            "kind": "tool",
            "name": "update_categories",
            "args": {
                "action": "open_main",
                "message_ids": ["e021", "e022", "e025"],
                "name": "מלגות",
                "target_id": None
            }
        },
        {
            "kind": "final",
            "answer": "Not enough arrived emails."
        }
    ])

    def isolated_tool_runner(name, args, state):
        return run_tool(name, args, state, base_dir=tmp_path)

    result = run_message(
        email,
        "user_a",
        model,
        tool_runner=isolated_tool_runner
    )

    assert result.outcome == FINAL
    assert result.trace[0]["error_type"] == "permission_denied"
    assert load_memory("user_a", tmp_path).assignments == {}
