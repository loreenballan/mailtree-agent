"""Permission checks for MailTree AI category updates.

Every category update must pass the permission gate.
The gate checks permissions without modifying mailbox memory.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from src.state import (
    RunState,
    MailboxMemory,
    Proposal,
    Category,
    Assignment,
    ADS_ID,
    UNCLASSIFIED,
    MAX_MAINS,
    MAX_SUBS_PER_MAIN,
    OPEN_THRESHOLD,
)

from uuid import uuid4

# Path to the local mock email dataset
EMAILS_PATH = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "emails.json"
)


# Permission verdicts
ALLOW = "ALLOW"
NEEDS_APPROVAL = "NEEDS_APPROVAL"
DENY = "DENY"


def authorize(
    action: dict,
    state: RunState,
    memory: MailboxMemory
) -> tuple[str, str]:

    # Ensure that memory belongs to the current user
    if memory.user_id != state.user_id:
        return (
            DENY,
            "Mailbox memory does not belong to the current user."
        )

    # Extract the requested action and message IDs
    action_type = action.get("action")
    message_ids = action.get("message_ids")

    # Reject unsupported actions
    if action_type not in (
        "open_main",
        "propose_sub",
        "assign"
    ):
        return (
            DENY,
            "Unsupported category update action."
        )

    # Validate the message ID list
    if (
        not isinstance(message_ids, list)
        or not message_ids
        or any(
            not isinstance(mid, str) or not mid.strip()
            for mid in message_ids
        )
    ):
        return (
            DENY,
            "Valid message IDs are required."
        )

    # Reject repeated message IDs
    if len(message_ids) != len(set(message_ids)):
        return (
            DENY,
            "Duplicate message IDs are not allowed."
        )

    # Load the local mock email dataset
    with EMAILS_PATH.open("r", encoding="utf-8") as file:
        emails = json.load(file)

    # Build a lookup containing only the current user's emails
    mailbox_emails = {
        email["id"]: email
        for email in emails
        if email["mailbox"] == state.user_id
    }

    # Reject unknown emails and emails from another mailbox
    if any(mid not in mailbox_emails for mid in message_ids):
        return (
            DENY,
            "One or more emails do not belong to the current mailbox."
        )

    # Check the distinct message threshold for new categories
    if action_type in ("open_main", "propose_sub"):

        # Identical subjects and bodies count as one message
        distinct_messages = {
            (
                mailbox_emails[mid]["subject"],
                mailbox_emails[mid]["body"]
            )
            for mid in message_ids
        }

        if len(distinct_messages) < OPEN_THRESHOLD:
            return (
                DENY,
                f"At least {OPEN_THRESHOLD} distinct emails are required."
            )

    # Permission rules for opening a main category
    if action_type == "open_main":

        name = action.get("name")

        # Require a valid category name
        if not isinstance(name, str) or not name.strip():
            return (
                DENY,
                "A valid category name is required."
            )

        # Opening a main category must not specify a parent
        if action.get("target_id") is not None:
            return (
                DENY,
                "A main category cannot have a parent."
            )

        # Collect main categories, excluding the fixed ads category
        main_categories = [
            category
            for category in memory.categories
            if category.parent_id is None
            and category.id != ADS_ID
        ]

        # Enforce the maximum number of main categories
        if len(main_categories) >= MAX_MAINS:
            return (
                DENY,
                "The main category limit has been reached."
            )

        # Reject duplicate main category names, including ads
        if any(
            category.name.strip().casefold()
            == name.strip().casefold()
            for category in memory.categories
            if category.parent_id is None
        ):
            return (
                DENY,
                "A main category with this name already exists."
            )

        # Only unclassified emails can open a new main category
        for mid in message_ids:
            assignment = memory.assignments.get(mid)

            if assignment is not None:

                # Protect manual assignments
                if assignment.manual:
                    return (
                        DENY,
                        "A manual assignment cannot be changed automatically."
                    )

                if assignment.category_id != UNCLASSIFIED:
                    return (
                        DENY,
                        "Only unclassified emails can open a main category."
                    )

        return (
            ALLOW,
            "Main category creation is permitted."
        )

    # Permission rules for proposing a subcategory
    elif action_type == "propose_sub":

        name = action.get("name")
        target_id = action.get("target_id")

        # Require a valid subcategory name
        if not isinstance(name, str) or not name.strip():
            return (
                DENY,
                "A valid subcategory name is required."
            )

        # Require a valid parent category ID
        if not isinstance(target_id, str) or not target_id.strip():
            return (
                DENY,
                "A valid parent category ID is required."
            )

        # Find the requested parent category
        parent = next(
            (
                category
                for category in memory.categories
                if category.id == target_id
            ),
            None
        )

        # Reject a parent category that does not exist
        if parent is None:
            return (
                DENY,
                "The parent category does not exist."
            )

        # Prevent subcategories under the fixed ads category
        if parent.id == ADS_ID:
            return (
                DENY,
                "The ads category cannot have subcategories."
            )

        # Enforce the two-level category hierarchy
        if parent.parent_id is not None:
            return (
                DENY,
                "A subcategory cannot have its own subcategories."
            )

        # Collect existing subcategories of this parent
        subcategories = [
            category
            for category in memory.categories
            if category.parent_id == target_id
        ]

        # Enforce the maximum number of subcategories
        if len(subcategories) >= MAX_SUBS_PER_MAIN:
            return (
                DENY,
                "The subcategory limit has been reached."
            )

        # Reject duplicate names under the same parent
        if any(
            category.name.strip().casefold()
            == name.strip().casefold()
            for category in subcategories
        ):
            return (
                DENY,
                "A subcategory with this name already exists."
            )

        # Require emails to belong directly to the parent category
        for mid in message_ids:
            assignment = memory.assignments.get(mid)

            if (
                assignment is None
                or assignment.category_id != target_id
            ):
                return (
                    DENY,
                    "All emails must belong directly to the parent category."
                )

                # Check previous proposals for the same subcategory
        matching_proposals = [
            proposal
            for proposal in memory.proposals
            if proposal.action == "propose_sub"
            and proposal.target_id == target_id
            and proposal.name is not None
            and proposal.name.strip().casefold()
            == name.strip().casefold()
        ]

        # Prevent reopening a previously rejected proposal
        rejected_proposals = [
            proposal
            for proposal in matching_proposals
            if proposal.status == "rejected"
        ]

        if rejected_proposals:

            previous_ids = {
                mid
                for proposal in rejected_proposals
                for mid in proposal.message_ids
            }

            # Exclude content already used in rejected proposals
            previous_messages = {
                (
                    mailbox_emails[mid]["subject"],
                    mailbox_emails[mid]["body"]
                )
                for mid in previous_ids
                if mid in mailbox_emails
            }

            # Count distinct new evidence
            new_messages = {
                (
                    mailbox_emails[mid]["subject"],
                    mailbox_emails[mid]["body"]
                )
                for mid in message_ids
                if mid not in previous_ids
            } - previous_messages

            if len(new_messages) < OPEN_THRESHOLD:
                return (
                    DENY,
                    "A rejected proposal requires three new distinct emails."
                )

        # Subcategory creation always requires human approval
        return (
            NEEDS_APPROVAL,
            "Subcategory creation requires user approval."
        )

    # Permission rules for assigning emails
    elif action_type == "assign":

        target_id = action.get("target_id")

        # Assignment must not create a new category
        if action.get("name") is not None:
            return (
                DENY,
                "Assignment cannot specify a new category name."
            )

        # Require a valid target category ID
        if not isinstance(target_id, str) or not target_id.strip():
            return (
                DENY,
                "A valid target category ID is required."
            )

        # Check that the target category exists
        if not any(
            category.id == target_id
            for category in memory.categories
        ):
            return (
                DENY,
                "The target category does not exist."
            )

        # Protect manually assigned emails
        for mid in message_ids:
            assignment = memory.assignments.get(mid)

            if (
                assignment is not None
                and assignment.manual
                and assignment.category_id != target_id
            ):
                return (
                    NEEDS_APPROVAL,
                    "Changing a manual assignment requires user approval."
                )

        return (
            ALLOW,
            "Email assignment is permitted."
        )

    # Fail closed for any unexpected action
    return (
        DENY,
        "Unsupported category update action."
    )

def _get_pending_proposal(
    proposal_id: str,
    state: RunState,
    memory: MailboxMemory
) -> Proposal:

    """Find a pending proposal belonging to the current user."""

    # Verify mailbox ownership
    if memory.user_id != state.user_id:
        raise ValueError(
            "Mailbox memory does not belong to the current user."
        )

    # Validate the proposal ID
    if not isinstance(proposal_id, str) or not proposal_id.strip():
        raise ValueError(
            "A valid proposal ID is required."
        )

    # Find the requested proposal
    proposal = next(
        (
            item
            for item in memory.proposals
            if item.id == proposal_id
        ),
        None
    )

    # Reject unknown proposals
    if proposal is None:
        raise ValueError(
            "The requested proposal does not exist."
        )

    # Prevent repeated approval or rejection
    if proposal.status != "pending":
        raise ValueError(
            "The proposal has already been processed."
        )

    return proposal


def reject_proposal(
    proposal_id: str,
    state: RunState,
    memory: MailboxMemory
) -> MailboxMemory:

    """Reject a pending proposal without changing category assignments."""

    # Work on a copy to preserve the original memory
    updated_memory = memory.model_copy(deep=True)

    # Validate the pending proposal
    proposal = _get_pending_proposal(
        proposal_id,
        state,
        updated_memory
    )

    # Mark the proposal as rejected
    proposal.status = "rejected"

    # Store the rejection timestamp
    proposal.decided_at = datetime.now(timezone.utc).isoformat()

    # Validate and return the updated memory
    return MailboxMemory.model_validate(
        updated_memory.model_dump()
    )


def _revalidate_proposal(
    proposal: Proposal,
    state: RunState,
    memory: MailboxMemory
) -> None:

    """Recheck permission rules before applying an approved proposal."""

    # Convert the stored proposal into a category update request
    if proposal.action == "propose_sub":
        action_type = "propose_sub"

    elif proposal.action == "change_manual":
        action_type = "assign"

    else:
        raise ValueError(
            "Unsupported proposal action."
        )

    action = {
        "action": action_type,
        "message_ids": proposal.message_ids,
        "name": proposal.name,
        "target_id": proposal.target_id
    }

    # Recheck the request against the current mailbox memory
    verdict, reason = authorize(
        action,
        state,
        memory
    )

    # Reject proposals that no longer satisfy the permission rules
    if verdict == DENY:
        raise ValueError(
            f"Proposal can no longer be executed: {reason}"
        )

    # Fail closed if an unexpected verdict is returned
    if verdict not in (ALLOW, NEEDS_APPROVAL):
        raise ValueError(
            "Unexpected permission verdict."
        )


def approve_proposal(
    proposal_id: str,
    state: RunState,
    memory: MailboxMemory
) -> tuple[MailboxMemory, str]:

    """Apply a pending proposal after explicit human approval.

    This function must only be called by the trusted user interface,
    never by the model or the tool dispatcher.
    """

    # Work on an independent copy of mailbox memory
    updated_memory = memory.model_copy(deep=True)

    # Verify that the proposal is still pending
    proposal = _get_pending_proposal(
        proposal_id,
        state,
        updated_memory
    )

    # Revalidate the proposal against the current memory
    _revalidate_proposal(
        proposal,
        state,
        updated_memory
    )

    # Generate an approval ID in trusted code
    approval_id = f"a_{uuid4().hex}"

    # Apply an approved subcategory proposal
    if proposal.action == "propose_sub":

        category = Category(
            id=f"c_{uuid4().hex}",
            name=proposal.name,
            parent_id=proposal.target_id
        )

        updated_memory.categories.append(category)

        for mid in proposal.message_ids:
            updated_memory.assignments[mid] = Assignment(
                category_id=category.id,
                manual=True
            )

    # Apply an approved manual assignment change
    elif proposal.action == "change_manual":

        for mid in proposal.message_ids:
            current = updated_memory.assignments.get(mid)

            if (
                current is not None
                and current.category_id == proposal.target_id
            ):
                continue

            updated_memory.assignments[mid] = Assignment(
                category_id=proposal.target_id,
                manual=True
            )

    else:
        raise ValueError(
            "Unsupported proposal action."
        )

    # Mark the proposal as processed to prevent repeated execution
    proposal.status = "approved"

    # Store the approval ID and decision timestamp
    proposal.approval_id = approval_id
    proposal.decided_at = datetime.now(timezone.utc).isoformat()

    # Validate the final mailbox memory
    validated_memory = MailboxMemory.model_validate(
        updated_memory.model_dump()
    )

    return validated_memory, approval_id
