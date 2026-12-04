
"""Tests for the MailTree AI command-line interface."""

import pytest

from src.cli import main, run_timeline_demo
from src.state import (
    Assignment,
    Category,
    MailboxMemory,
    Proposal,
    TimelineEvent,
    TimelineChange,
    load_memory,
    save_memory
)


def _timeline_memory():
    """Create a manual event with a pending date change."""

    return MailboxMemory(
        user_id="user_a",
        timeline=[
            TimelineEvent(
                event_id="t_exam",
                course="מבני נתונים",
                type="exam",
                title="Final exam",
                date="2027-01-20",
                sources=["e003"],
                manual=True
            )
        ],
        proposals=[
            Proposal(
                id="p_exam",
                tool="update_timeline",
                action="change_manual",
                target_id="t_exam",
                message_ids=["e005"],
                status="pending",
                timeline=TimelineChange(
                    action="update",
                    event_id="t_exam",
                    course="מבני נתונים",
                    type="exam",
                    title="Final exam",
                    date="2027-01-25",
                    sources=["e005"]
                )
            )
        ]
    )


def _invoke(tmp_path, *args, user="user_a"):
    """Execute a CLI command using isolated memory."""

    return main([
        "--user", user,
        "--data-dir", str(tmp_path),
        *args
    ])


def test_cli_help(capsys):
    """Display command-line usage."""

    with pytest.raises(SystemExit) as exc:
        main(["--help"])

    assert exc.value.code == 0

    output = capsys.readouterr().out

    for command in (
        "--run",
        "--tree",
        "--timeline",
        "--pending",
        "--show",
        "--approve",
        "--reject",
        "--demo"
    ):
        assert command in output


def test_cli_empty_memory(tmp_path, capsys):
    """Display an empty mailbox without creating a memory file."""

    result = _invoke(tmp_path, "--show")

    assert result == 0

    output = capsys.readouterr().out

    assert "Mailbox: user_a" in output
    assert "CATEGORY TREE" in output
    assert "No timeline events." in output
    assert "No pending proposals." in output

    assert list(tmp_path.iterdir()) == []


def test_cli_tree_display(tmp_path, capsys):
    """Display category hierarchy and manual assignments."""

    memory = MailboxMemory(
        user_id="user_a"
    )

    memory.categories.extend([
        Category(
            id="c_courses",
            name="Courses"
        ),
        Category(
            id="c_python",
            name="Python",
            parent_id="c_courses"
        )
    ])

    memory.assignments["e001"] = Assignment(
        category_id="c_courses"
    )

    memory.assignments["e002"] = Assignment(
        category_id="c_python",
        manual=True
    )

    save_memory(memory, tmp_path)

    assert _invoke(tmp_path, "--tree") == 0

    output = capsys.readouterr().out

    assert "Courses (c_courses)" in output
    assert "Python (c_python)" in output
    assert "e001" in output
    assert "e002 [manual]" in output
    assert "טרם סווגו" in output


def test_cli_timeline_display(tmp_path, capsys):
    """Display timeline events in chronological order."""

    memory = _timeline_memory()

    memory.timeline.append(
        TimelineEvent(
            event_id="t_submission",
            course="Python",
            type="submission",
            title="HW3",
            date="2027-01-10",
            sources=["e001"]
        )
    )

    save_memory(memory, tmp_path)

    assert _invoke(tmp_path, "--timeline") == 0

    output = capsys.readouterr().out

    assert "SUBMISSION" in output
    assert "EXAM" in output
    assert "Final exam [manual]" in output
    assert "Sources: e003" in output

    assert (
        output.index("2027-01-10")
        < output.index("2027-01-20")
    )


def test_cli_pending_timeline_display(tmp_path, capsys):
    """Show current and proposed dates before approval."""

    memory = _timeline_memory()

    save_memory(memory, tmp_path)

    assert _invoke(tmp_path, "--pending") == 0

    output = capsys.readouterr().out

    assert "Proposal ID: p_exam" in output
    assert "Tool: update_timeline" in output
    assert "Current date: 2027-01-20" in output
    assert "Proposed date: 2027-01-25" in output
    assert "Sources: e005" in output


def test_cli_approve_timeline(tmp_path, capsys):
    """Approve and persist a manual timeline change."""

    save_memory(_timeline_memory(), tmp_path)

    result = _invoke(
        tmp_path,
        "--approve",
        "p_exam"
    )

    assert result == 0

    output = capsys.readouterr().out

    assert "Approved proposal: p_exam" in output
    assert "Approval ID: a_" in output

    saved = load_memory("user_a", tmp_path)

    assert saved.timeline[0].date == "2027-01-25"
    assert saved.timeline[0].sources == [
        "e003",
        "e005"
    ]
    assert saved.timeline[0].manual is True

    assert saved.proposals[0].status == "approved"
    assert saved.proposals[0].approval_id is not None


def test_cli_reject_timeline(tmp_path, capsys):
    """Reject without modifying the original event."""

    memory = _timeline_memory()

    save_memory(memory, tmp_path)

    before_event = memory.timeline[0].model_dump()

    result = _invoke(
        tmp_path,
        "--reject",
        "p_exam"
    )

    assert result == 0

    output = capsys.readouterr().out

    assert "Rejected proposal: p_exam" in output

    saved = load_memory("user_a", tmp_path)

    assert saved.timeline[0].model_dump() == before_event
    assert saved.proposals[0].status == "rejected"
    assert saved.proposals[0].approval_id is None
    assert saved.proposals[0].decided_at is not None


@pytest.mark.parametrize("decision", [
    "--approve",
    "--reject"
])
def test_cli_repeated_decision(
    tmp_path,
    capsys,
    decision
):
    """Prevent a proposal from being processed twice."""

    save_memory(_timeline_memory(), tmp_path)

    assert _invoke(
        tmp_path,
        decision,
        "p_exam"
    ) == 0

    before = load_memory(
        "user_a",
        tmp_path
    ).model_dump()

    assert _invoke(
        tmp_path,
        decision,
        "p_exam"
    ) == 1

    output = capsys.readouterr().out

    assert "already been processed" in output

    assert load_memory(
        "user_a",
        tmp_path
    ).model_dump() == before


@pytest.mark.parametrize("decision", [
    "--approve",
    "--reject"
])
def test_cli_unknown_proposal(
    tmp_path,
    capsys,
    decision
):
    """Reject unknown proposal IDs."""

    assert _invoke(
        tmp_path,
        decision,
        "p_missing"
    ) == 1

    output = capsys.readouterr().out

    assert "does not exist" in output

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("decision", [
    "--approve",
    "--reject"
])
def test_cli_user_isolation(tmp_path, capsys, decision):
    """Prevent another mailbox from deciding a proposal."""

    memory = _timeline_memory()

    save_memory(memory, tmp_path)

    before = memory.model_dump()

    result = _invoke(
        tmp_path,
        decision,
        "p_exam",
        user="user_b"
    )

    assert result == 1

    output = capsys.readouterr().out

    assert "does not exist" in output

    assert load_memory(
        "user_a",
        tmp_path
    ).model_dump() == before

    assert load_memory(
        "user_b",
        tmp_path
    ).proposals == []


def test_cli_revalidate_before_approval(
    tmp_path,
    capsys
):
    """Reject a proposal without valid date evidence."""

    memory = _timeline_memory()

    memory.proposals[0].timeline.date = "2027-01-30"

    save_memory(memory, tmp_path)

    before = memory.model_dump()

    result = _invoke(
        tmp_path,
        "--approve",
        "p_exam"
    )

    assert result == 1

    output = capsys.readouterr().out

    assert "does not appear" in output

    assert load_memory(
        "user_a",
        tmp_path
    ).model_dump() == before


def test_cli_timeline_demo(tmp_path, capsys):
    """Run the timeline demo using real tools."""

    run_timeline_demo(tmp_path)

    output = capsys.readouterr().out

    assert "TIMELINE DEMO" in output
    assert "Simulated user rejection" in output
    assert "Simulated user approval" in output
    assert "Timeline demo completed." in output

    saved = load_memory("user_a", tmp_path)

    assert len(saved.timeline) == 1
    assert saved.timeline[0].date == "2027-01-25"

    assert saved.timeline[0].sources == [
        "e003",
        "e005"
    ]

    assert saved.timeline[0].manual is True
    assert saved.proposals[0].status == "approved"

def _category_memory():
    """Create memory with a pending subcategory proposal."""

    memory = MailboxMemory(
        user_id="user_a"
    )

    memory.categories.append(
        Category(
            id="c_courses",
            name="קורסים"
        )
    )

    message_ids = ["e001", "e002", "e003"]

    for mid in message_ids:
        memory.assignments[mid] = Assignment(
            category_id="c_courses"
        )

    memory.proposals.append(
        Proposal(
            id="p_sub",
            tool="update_categories",
            action="propose_sub",
            message_ids=message_ids,
            target_id="c_courses",
            name="מבני נתונים",
            status="pending"
        )
    )

    return memory

def test_cli_pending_category_display(tmp_path, capsys):
    """Display the details of a pending category proposal."""

    save_memory(
        _category_memory(),
        tmp_path
    )

    assert _invoke(
        tmp_path,
        "--pending"
    ) == 0

    output = capsys.readouterr().out

    assert "Proposal ID: p_sub" in output
    assert "Tool: update_categories" in output
    assert "Action: propose_sub" in output
    assert "Target: קורסים" in output
    assert "Name: מבני נתונים" in output
    assert "Messages: e001, e002, e003" in output

def test_cli_approve_category(tmp_path, capsys):
    """Approve a subcategory proposal and persist its assignments."""

    save_memory(
        _category_memory(),
        tmp_path
    )

    result = _invoke(
        tmp_path,
        "--approve",
        "p_sub"
    )

    assert result == 0

    output = capsys.readouterr().out

    assert "Approved proposal: p_sub" in output
    assert "Approval ID: a_" in output

    saved = load_memory(
        "user_a",
        tmp_path
    )

    subcategories = [
        category
        for category in saved.categories
        if category.parent_id == "c_courses"
        and category.name == "מבני נתונים"
    ]

    assert len(subcategories) == 1

    subcategory = subcategories[0]

    for mid in ["e001", "e002", "e003"]:

        assert (
            saved.assignments[mid].category_id
            == subcategory.id
        )

        assert saved.assignments[mid].manual is True

    assert saved.proposals[0].status == "approved"
    assert saved.proposals[0].approval_id is not None
    assert saved.proposals[0].decided_at is not None

def test_cli_reject_category(tmp_path, capsys):
    """Reject a subcategory proposal without changing assignments."""

    memory = _category_memory()

    save_memory(memory, tmp_path)

    result = _invoke(
        tmp_path,
        "--reject",
        "p_sub"
    )

    assert result == 0

    output = capsys.readouterr().out

    assert "Rejected proposal: p_sub" in output

    saved = load_memory(
        "user_a",
        tmp_path
    )

    assert saved.categories == memory.categories
    assert saved.assignments == memory.assignments
    assert saved.timeline == memory.timeline

    assert saved.proposals[0].status == "rejected"
    assert saved.proposals[0].approval_id is None
    assert saved.proposals[0].decided_at is not None

def test_cli_approve_manual_assignment(tmp_path, capsys):
    """Approve a change to a manually assigned email."""

    memory = MailboxMemory(
        user_id="user_a"
    )

    memory.categories.extend([
        Category(
            id="c_courses",
            name="Courses"
        ),
        Category(
            id="c_exams",
            name="Exams"
        )
    ])

    memory.assignments["e001"] = Assignment(
        category_id="c_courses",
        manual=True
    )

    memory.proposals.append(
        Proposal(
            id="p_manual",
            tool="update_categories",
            action="change_manual",
            message_ids=["e001"],
            target_id="c_exams",
            status="pending"
        )
    )

    save_memory(memory, tmp_path)

    result = _invoke(
        tmp_path,
        "--approve",
        "p_manual"
    )

    assert result == 0

    saved = load_memory(
        "user_a",
        tmp_path
    )

    assert (
        saved.assignments["e001"].category_id
        == "c_exams"
    )

    assert saved.assignments["e001"].manual is True
    assert saved.proposals[0].status == "approved"
    assert saved.proposals[0].approval_id is not None

def test_cli_demo_preserves_memory(tmp_path, capsys):
    """Run the full demo without modifying existing memory."""

    memory = _category_memory()

    save_memory(memory, tmp_path)

    before_files = {
        file.name: file.read_bytes()
        for file in tmp_path.iterdir()
        if file.is_file()
    }

    result = _invoke(
        tmp_path,
        "--demo"
    )

    assert result == 0

    output = capsys.readouterr().out

    assert "MAILTREE AI DEMO" in output
    assert "TIMELINE DEMO" in output
    assert "Demo completed." in output
    assert "Persistent mailbox memory was not modified." in output

    after_files = {
        file.name: file.read_bytes()
        for file in tmp_path.iterdir()
        if file.is_file()
    }

    assert before_files == after_files

    saved = load_memory(
        "user_a",
        tmp_path
    )

    assert saved.model_dump() == memory.model_dump()
