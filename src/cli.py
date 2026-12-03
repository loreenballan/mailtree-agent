
"""Command-line interface for MailTree AI."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from src.agent import load_emails, run_mailbox
from src.model import get_model
from src.permissions import approve_proposal, reject_proposal
from src.state import (
    MailboxMemory,
    RunState,
    RUNTIME_DIR,
    UNCLASSIFIED,
    ADS_ID,
    load_memory,
    save_memory
)
from src.tools import run_tool


def print_tree(memory: MailboxMemory) -> None:
    """Display the category tree and assigned messages."""

    print("\n=== CATEGORY TREE ===")

    def print_messages(category_id, indent):

        messages = sorted(
            (mid, assignment)
            for mid, assignment in memory.assignments.items()
            if assignment.category_id == category_id
        )

        if not messages:
            print(f"{indent}(empty)")
            return

        for mid, assignment in messages:
            manual = " [manual]" if assignment.manual else ""
            print(f"{indent}- {mid}{manual}")

    # Display main categories and their subcategories
    for category in memory.categories:

        if category.parent_id is not None:
            continue

        print(f"\n{category.name} ({category.id})")

        if category.id == ADS_ID:
            print_messages(category.id, "  ")
            continue

        print("  ללא תת־קטגוריה")
        print_messages(category.id, "    ")

        for subcategory in memory.categories:

            if subcategory.parent_id == category.id:

                print(
                    f"  {subcategory.name} "
                    f"({subcategory.id})"
                )

                print_messages(
                    subcategory.id,
                    "    "
                )

    # Display messages without a category
    print("\nטרם סווגו")

    emails = load_emails(memory.user_id)

    unclassified = [
        email["id"]
        for email in emails
        if (
            email["id"] not in memory.assignments
            or memory.assignments[email["id"]].category_id
            == UNCLASSIFIED
        )
    ]

    if not unclassified:
        print("  (empty)")

    for message_id in sorted(unclassified):
        print(f"  - {message_id}")


def print_timeline(memory: MailboxMemory) -> None:
    """Display timeline events in chronological order."""

    print("\n=== TIMELINE ===")

    if not memory.timeline:
        print("No timeline events.")
        return

    events = sorted(
        memory.timeline,
        key=lambda event: (
            event.date,
            event.course,
            event.title
        )
    )

    for event in events:

        manual = " [manual]" if event.manual else ""

        print(
            f"\n{event.date} | "
            f"{event.type.upper()} | "
            f"{event.course} | "
            f"{event.title}{manual}"
        )

        print(f"  Event ID: {event.event_id}")
        print(f"  Sources: {', '.join(event.sources)}")


def print_pending(memory: MailboxMemory) -> None:
    """Display pending category and timeline proposals."""

    print("\n=== PENDING PROPOSALS ===")

    pending = [
        proposal
        for proposal in memory.proposals
        if proposal.status == "pending"
    ]

    if not pending:
        print("No pending proposals.")
        return

    category_names = {
        category.id: category.name
        for category in memory.categories
    }

    for proposal in pending:

        print(f"\nProposal ID: {proposal.id}")
        print(f"  Tool: {proposal.tool}")

        if proposal.tool == "update_timeline":

            change = proposal.timeline

            event = next(
                (
                    item
                    for item in memory.timeline
                    if item.event_id == proposal.target_id
                ),
                None
            )

            print(f"  Course: {change.course}")
            print(f"  Event: {change.title}")
            print(f"  Type: {change.type}")

            if event is not None:
                print(f"  Current date: {event.date}")

            print(f"  Proposed date: {change.date}")
            print(f"  Sources: {', '.join(change.sources)}")

        else:

            print(f"  Action: {proposal.action}")

            target = category_names.get(
                proposal.target_id,
                proposal.target_id
            )

            print(f"  Target: {target}")

            if proposal.name is not None:
                print(f"  Name: {proposal.name}")

            print(
                f"  Messages: "
                f"{', '.join(proposal.message_ids)}"
            )


def print_mailbox(memory: MailboxMemory) -> None:
    """Display the saved mailbox state."""

    print(f"\nMailbox: {memory.user_id}")

    print_tree(memory)
    print_timeline(memory)
    print_pending(memory)


def decide_proposal(
    user_id: str,
    proposal_id: str,
    decision: str,
    base_dir=RUNTIME_DIR
) -> None:

    """Apply an explicit user decision and persist it."""

    memory = load_memory(user_id, base_dir)

    proposal = next(
        (
            item
            for item in memory.proposals
            if item.id == proposal_id
        ),
        None
    )

    if proposal is None:
        raise ValueError(
            "The requested proposal does not exist."
        )

    state = RunState(
        thread_id=f"{user_id}:approval",
        user_id=user_id,
        message_id=proposal.message_ids[0]
    )

    if decision == "approve":

        updated_memory, approval_id = approve_proposal(
            proposal_id,
            state,
            memory
        )

        save_memory(updated_memory, base_dir)

        print(f"Approved proposal: {proposal_id}")
        print(f"Approval ID: {approval_id}")

    elif decision == "reject":

        updated_memory = reject_proposal(
            proposal_id,
            state,
            memory
        )

        save_memory(updated_memory, base_dir)

        print(f"Rejected proposal: {proposal_id}")

    else:
        raise ValueError("Unsupported user decision.")


def run_agent(
    user_id: str,
    model_name: str = "mock",
    base_dir=RUNTIME_DIR
) -> None:

    """Process the mailbox using the selected model."""

    emails = load_emails(user_id)

    if not emails:
        raise ValueError("No emails found for this mailbox.")

    # Process emails in chronological arrival order
    emails = sorted(
        emails,
        key=lambda email: email["date"]
    )

    model = get_model(
        model_name,
        base_dir=base_dir
    )

    def runner(name, args, state):

        return run_tool(
            name,
            args,
            state,
            base_dir=base_dir
        )

    results = run_mailbox(
        emails,
        user_id,
        model,
        tool_runner=runner
    )

    print("\n=== AGENT RUN ===")

    for result in results:

        print(
            f"{result.state.message_id}: "
            f"{result.outcome} | "
            f"{result.state.step} decisions | "
            f"{result.text}"
        )

    print(
        f"\nProcessed: {len(results)}/{len(emails)}"
    )

    print(
        f"Total decisions: "
        f"{sum(result.state.step for result in results)}"
    )

    print_mailbox(
        load_memory(user_id, base_dir)
    )

def run_timeline_demo(base_dir) -> None:
    """Demonstrate timeline writes and explicit user decisions."""

    print("\n=== TIMELINE DEMO ===")
    print("Scenario: scripted tool requests")
    print("Tools: Real local tools")

    user_id = "user_a"

    state = RunState(
        thread_id="demo:e003",
        user_id=user_id,
        message_id="e003"
    )

    common = {
        "course": "מבני נתונים",
        "type": "exam",
        "title": "Final exam"
    }

    # 1. Verify the date in the original source
    checked = run_tool(
        "check_timeline",
        {
            **common,
            "date_text": "20.01.2027",
            "source_id": "e003"
        },
        state,
        base_dir=base_dir
    )

    print("\n1. Verify date evidence")
    print(checked)

    if (
        checked["status"] != "ok"
        or checked["data"]["date_in_source"] is not True
    ):
        raise RuntimeError("Demo date verification failed.")

    # 2. Create the event using the real write tool
    created = run_tool(
        "update_timeline",
        {
            **common,
            "action": "create",
            "date": "2027-01-20",
            "sources": ["e003"]
        },
        state,
        base_dir=base_dir
    )

    print("\n2. Create exam event")
    print(created)

    if (
        created["status"] != "ok"
        or created["data"]["result"] != "done"
    ):
        raise RuntimeError("Demo event creation failed.")

    memory = load_memory(user_id, base_dir)

    event = memory.find_event(
        common["course"],
        common["type"],
        common["title"]
    )

    if event is None:
        raise RuntimeError("Demo event was not saved.")

    print_timeline(memory)

    # 3. Simulate an event previously edited by the user
    print("\n3. Simulate a manually controlled event")

    event.manual = True

    save_memory(memory, base_dir)

    # 4. Request a change using the newer email
    state = RunState(
        thread_id="demo:e005",
        user_id=user_id,
        message_id="e005"
    )

    pending = run_tool(
        "update_timeline",
        {
            **common,
            "action": "update",
            "event_id": event.event_id,
            "date": "2027-01-25",
            "sources": ["e005"]
        },
        state,
        base_dir=base_dir
    )

    print("\n4. Request a change to the manual event")
    print(pending)

    if (
        pending["status"] != "ok"
        or pending["data"]["result"] != "pending"
    ):
        raise RuntimeError("Expected a pending timeline proposal.")

    proposal_id = pending["data"]["proposal_id"]

    memory = load_memory(user_id, base_dir)

    print_timeline(memory)
    print_pending(memory)

    # 5. Reject the proposal in separate temporary memory
    print("\n5. Simulated user rejection")

    with TemporaryDirectory() as reject_dir:

        save_memory(memory, reject_dir)

        decide_proposal(
            user_id,
            proposal_id,
            "reject",
            reject_dir
        )

        rejected = load_memory(
            user_id,
            reject_dir
        )

        print_timeline(rejected)
        print_pending(rejected)

    # 6. Approve the original proposal
    print("\n6. Simulated user approval")

    decide_proposal(
        user_id,
        proposal_id,
        "approve",
        base_dir
    )

    approved = load_memory(
        user_id,
        base_dir
    )

    print_timeline(approved)
    print_pending(approved)

    print("\nTimeline demo completed.")

def run_demo(
    user_id: str = "user_a"
) -> None:

    """Run repeatable demos in isolated temporary memory."""

    print("=== MAILTREE AI DEMO ===")
    print("Model: MockModel for classification")
    print("Tools: Real local tools")
    print("Memory: Temporary directory")

    with TemporaryDirectory() as temp_dir:

        run_agent(
            user_id=user_id,
            model_name="mock",
            base_dir=Path(temp_dir)
        )

    # The timeline scenario uses known emails from user_a
    if user_id == "user_a":

        with TemporaryDirectory() as timeline_dir:

            run_timeline_demo(
                Path(timeline_dir)
            )

    else:
        print(
            "\nTimeline demo is available for user_a only."
        )

    print("\nDemo completed.")
    print("Persistent mailbox memory was not modified.")


def main(argv=None) -> int:
    """Parse and execute a command-line request."""

    parser = argparse.ArgumentParser(
        description="MailTree AI command-line interface"
    )

    parser.add_argument(
        "--user",
        default="user_a",
        help="Mailbox user ID"
    )

    parser.add_argument(
        "--model",
        choices=["mock", "gemini"],
        default="mock",
        help="Model adapter used by --run"
    )

    parser.add_argument(
        "--data-dir",
        type=Path,
        default=RUNTIME_DIR,
        help="Directory for persistent mailbox memory"
    )

    actions = parser.add_mutually_exclusive_group(
        required=True
    )

    actions.add_argument(
        "--run",
        action="store_true",
        help="Run the agent on the mailbox"
    )

    actions.add_argument(
        "--tree",
        action="store_true",
        help="Display the category tree"
    )

    actions.add_argument(
        "--timeline",
        action="store_true",
        help="Display saved timeline events"
    )

    actions.add_argument(
        "--pending",
        action="store_true",
        help="Display pending proposals"
    )

    actions.add_argument(
        "--show",
        action="store_true",
        help="Display the complete mailbox state"
    )

    actions.add_argument(
        "--approve",
        metavar="PROPOSAL_ID",
        help="Approve a pending proposal"
    )

    actions.add_argument(
        "--reject",
        metavar="PROPOSAL_ID",
        help="Reject a pending proposal"
    )

    actions.add_argument(
        "--demo",
        action="store_true",
        help="Run an isolated classification demo"
    )

    args = parser.parse_args(argv)

    try:

        if args.demo:
            run_demo(args.user)

        elif args.run:

            run_agent(
                args.user,
                args.model,
                args.data_dir
            )

        elif args.approve:

            decide_proposal(
                args.user,
                args.approve,
                "approve",
                args.data_dir
            )

        elif args.reject:

            decide_proposal(
                args.user,
                args.reject,
                "reject",
                args.data_dir
            )

        else:

            memory = load_memory(
                args.user,
                args.data_dir
            )

            if args.tree:
                print_tree(memory)

            elif args.timeline:
                print_timeline(memory)

            elif args.pending:
                print_pending(memory)

            elif args.show:
                print_mailbox(memory)

        return 0

    except (OSError, ValueError, RuntimeError) as exc:

        print(f"Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
