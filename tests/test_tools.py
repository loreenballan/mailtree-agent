"""Tests for MailTree AI tool validation and execution.

Each test uses a temporary directory to keep runtime
data isolated from the real mailbox memory.
"""
from src.agent import run_message, FINAL
from src.model import ScriptedModel

from src.state import (
    RunState,
    ADS_ID,
    UNCLASSIFIED,
    Category,
    Assignment,
    MailboxMemory,
    load_memory,
    save_memory,
)

from src.tools import run_tool, load_emails


def _make_state() -> RunState:
    """Create a test run state for user_a."""
    return RunState(
        thread_id="test_thread",
        user_id="user_a",
        message_id="e001"
    )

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
    """Reuse an identical pending proposal instead of creating another."""

    state = _make_state()
    memory = MailboxMemory(user_id=state.user_id)

    # Create a main category
    memory.categories.append(
        Category(id="c1", name="Courses")
    )

    message_ids = ["e001", "e002", "e003"]

    # Assign three emails to the main category
    for mid in message_ids:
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

    # Both requests must return pending
    assert first_result["status"] == "ok"
    assert second_result["status"] == "ok"

    assert first_result["data"]["result"] == "pending"
    assert second_result["data"]["result"] == "pending"

    # Both requests must return the same proposal ID
    assert (
        first_result["data"]["proposal_id"]
        == second_result["data"]["proposal_id"]
    )

    # Verify that only one proposal was saved
    updated_memory = load_memory(
        state.user_id,
        tmp_path
    )

    assert len(updated_memory.proposals) == 1
    assert updated_memory.proposals[0].status == "pending"

    # Verify that categories and assignments remain unchanged
    assert updated_memory.categories == memory.categories
    assert updated_memory.assignments == memory.assignments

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