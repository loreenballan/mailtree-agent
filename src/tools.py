"""Tool contracts, input validation, and execution for MailTree AI.

Tools operate on local mock email data and per-user mailbox memory.
All tool results follow a structured success or error format.
"""

import json
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from src.state import (
    ADS_ID,
    UNCLASSIFIED,
    RUNTIME_DIR,
    RunState,
    Category,
    Assignment,
    Proposal,
    MailboxMemory,
    load_memory,
    save_memory,
)

from src.permissions import (
    authorize,
    ALLOW,
    NEEDS_APPROVAL,
    DENY,
)

from uuid import uuid4


# Path to the local mock email dataset
EMAILS_PATH = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "emails.json"
)


# Input validation model for searching emails
class SearchEmailsInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True
    )

    subject: str | None = Field(default=None, min_length=1)
    thread_id: str | None = Field(default=None, min_length=1)
    location: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def check_search_filters(self):
        # Require at least one search filter
        if all(value is None for value in (
            self.subject,
            self.thread_id,
            self.location
        )):
            raise ValueError(
                "At least one of subject, thread_id or location is required."
            )

        return self


# Input validation model for reading categories
class GetCategoriesInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True
    )

    parent_id: str | None = Field(default=None, min_length=1)


# Input validation model for updating categories
class UpdateCategoriesInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True
    )

    action: Literal["open_main", "propose_sub", "assign"]
    message_ids: list[str] = Field(min_length=1)
    name: str | None = Field(min_length=1)
    target_id: str | None = Field(min_length=1)

    @model_validator(mode="after")
    def check_action_fields(self):
        # Reject empty message IDs
        if any(not message_id for message_id in self.message_ids):
            raise ValueError("message_ids cannot contain empty IDs.")

        # Validate fields according to the requested action
        if self.action == "open_main":
            if self.name is None or self.target_id is not None:
                raise ValueError(
                    "open_main requires name and target_id=None."
                )

        elif self.action == "propose_sub":
            if self.name is None or self.target_id is None:
                raise ValueError(
                    "propose_sub requires name and target_id."
                )

        elif self.action == "assign":
            if self.target_id is None or self.name is not None:
                raise ValueError(
                    "assign requires target_id and name=None."
                )

        return self


# Tool contract for searching emails
SEARCH_EMAILS_CONTRACT = {
    "name": "search_emails",
    "description": (
        "Search emails in the current user's mailbox by subject, "
        "thread ID or category location. "
        "At least one search filter is required. "
        "When multiple filters are provided, all must match. "
        "Subject matching is case-insensitive and partial. "
        "Location matches the exact category assignment. "
        "Use 'unclassified' for emails without a category. "
        "Return up to 10 matching emails with their category IDs. "
        "Do not use this tool to modify emails or categories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "subject": {
                "type": "string",
                "minLength": 1
            },
            "thread_id": {
                "type": "string",
                "minLength": 1
            },
            "location": {
                "type": "string",
                "minLength": 1
            }
        },
        "required": [],
        "minProperties": 1,
        "additionalProperties": False
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "emails": {
                "type": "array",
                "maxItems": 10,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "sender": {"type": "string"},
                        "subject": {"type": "string"},
                        "date": {"type": "string"},
                        "category_id": {"type": "string"}
                    },
                    "required": [
                        "id",
                        "sender",
                        "subject",
                        "date",
                        "category_id"
                    ]
                }
            }
        },
        "required": ["emails"]
    }
}



# Tool contract for reading categories
GET_CATEGORIES_CONTRACT = {
    "name": "get_categories",
    "description": (
        "Read the category tree and email assignments "
        "of the current user. "
        "If parent_id is not provided, return the full tree. "
        "If parent_id is provided, return the relevant category branch. "
        "Always include the fixed ads category in successful results. "
        "Use 'unclassified' for emails without a category. "
        "Return a not_found error if parent_id does not exist. "
        "Use this tool before classification or to check "
        "the current state after a failed category update. "
        "Do not use this tool to modify categories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "parent_id": {
                "type": ["string", "null"],
                "minLength": 1
            }
        },
        "required": [],
        "additionalProperties": False
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "categories": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "parent_id": {
                            "type": ["string", "null"]
                        }
                    },
                    "required": [
                        "id",
                        "name",
                        "parent_id"
                    ]
                }
            },
            "assignments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "message_id": {"type": "string"},
                        "category_id": {"type": "string"},
                        "manual": {"type": "boolean"}
                    },
                    "required": [
                        "message_id",
                        "category_id",
                        "manual"
                    ]
                }
            }
        },
        "required": ["categories", "assignments"]
    }
}



# Tool contract for updating categories
UPDATE_CATEGORIES_CONTRACT = {
    "name": "update_categories",
    "description": (
        "Request a category update for the current user. "
        "Use open_main to create a main category, "
        "propose_sub to propose a new subcategory, "
        "or assign to assign emails to an existing category. "
        "All requests must pass the permission check. "
        "A subcategory cannot be created without human approval. "
        "Changes to manual assignments require approval. "
        "Return done for completed operations and pending "
        "with a proposal ID for operations awaiting approval. "
        "Return a permission_denied error for forbidden operations. "
        "Do not use this tool to rename, delete or merge categories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "open_main",
                    "propose_sub",
                    "assign"
                ]
            },
            "message_ids": {
                "type": "array",
                "items": {
                    "type": "string",
                    "minLength": 1
                },
                "minItems": 1
            },
            "name": {
                "type": ["string", "null"],
                "minLength": 1
            },
            "target_id": {
                "type": ["string", "null"],
                "minLength": 1
            }
        },
        "required": [
            "action",
            "message_ids",
            "name",
            "target_id"
        ],
        "additionalProperties": False
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "result": {
                "type": "string",
                "enum": ["done", "pending"]
            },
            "proposal_id": {
                "type": ["string", "null"]
            },
            "reason": {
                "type": ["string", "null"]
            }
        },
        "required": [
            "result",
            "proposal_id",
            "reason"
        ]
    }
}



# Common success result for all tools
def ok(data: dict) -> dict:
    return {
        "status": "ok",
        "data": data
    }


# Common error result for all tools
def err(kind: str, msg: str, retryable: bool = False) -> dict:
    return {
        "status": "error",
        "error": {
            "type": kind,
            "message": msg,
            "retryable": retryable
        }
    }



# Build a complete output schema for a tool
def build_output_schema(data_schema: dict) -> dict:
    return {
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "status": {"const": "ok"},
                    "data": data_schema
                },
                "required": ["status", "data"],
                "additionalProperties": False
            },
            {
                "type": "object",
                "properties": {
                    "status": {"const": "error"},
                    "error": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "message": {"type": "string"},
                            "retryable": {"type": "boolean"}
                        },
                        "required": [
                            "type", "message", "retryable"
                        ],
                        "additionalProperties": False
                    }
                },
                "required": ["status", "error"],
                "additionalProperties": False
            }
        ]
    }


# Register the three tool contracts
TOOL_CONTRACTS = {
    "search_emails": SEARCH_EMAILS_CONTRACT,
    "get_categories": GET_CATEGORIES_CONTRACT,
    "update_categories": UPDATE_CATEGORIES_CONTRACT
}


# Complete the output schema of each tool
for contract in TOOL_CONTRACTS.values():
    contract["output_schema"] = build_output_schema(
        contract["output_schema"]
    )


# Load emails from the local mock dataset
def load_emails() -> list[dict]:
    """Read the synthetic email dataset from the local JSON file."""
    with EMAILS_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


# MOCK: Search emails using local JSON data and mailbox memory
def search_emails(
    subject: str | None = None,
    thread_id: str | None = None,
    location: str | None = None,
    *,
    state: RunState,
    base_dir=RUNTIME_DIR
) -> dict:

    # Load emails and the current user's memory
    try:
        emails = load_emails()
        memory = load_memory(state.user_id, base_dir)

    except (OSError, ValueError) as exc:
        return err(
            "data_error",
            f"Failed to load mailbox data: {exc}"
        )

    # Check that the requested category exists
    if location is not None and location != UNCLASSIFIED:
        category_ids = {
            category.id for category in memory.categories
        }

        if location not in category_ids:
            return err(
                "not_found",
                f"Category '{location}' does not exist."
            )

    results = []

    for email in emails:

        # Only search the current user's mailbox
        if email["mailbox"] != state.user_id:
            continue

        # Get the current category assignment
        assignment = memory.assignments.get(email["id"])

        category_id = (
            assignment.category_id
            if assignment is not None
            else UNCLASSIFIED
        )

        # Apply the subject filter
        if subject is not None:
            if subject.casefold() not in email["subject"].casefold():
                continue

        # Apply the thread filter
        if thread_id is not None:
            if email["thread_id"] != thread_id:
                continue

        # Apply the exact category location filter
        if location is not None:
            if category_id != location:
                continue

        # Include only the fields defined in the tool contract
        results.append({
            "id": email["id"],
            "sender": email["sender"],
            "subject": email["subject"],
            "date": email["date"],
            "category_id": category_id
        })

        # Return no more than 10 matching emails
        if len(results) >= 10:
            break

    return ok({"emails": results})



# MOCK: Read categories and assignments from local mailbox memory
def get_categories(
    parent_id: str | None = None,
    *,
    state: RunState,
    base_dir=RUNTIME_DIR
) -> dict:

    # Load the current user's memory and email data
    try:
        memory = load_memory(state.user_id, base_dir)
        emails = load_emails()

    except (OSError, ValueError) as exc:
        return err(
            "data_error",
            f"Failed to load mailbox data: {exc}"
        )

    # Get all categories from the user's memory
    categories = memory.categories

    # Check the requested parent category
    if parent_id is not None:
        category_ids = {
            category.id for category in categories
        }

        if parent_id not in category_ids:
            return err(
                "not_found",
                f"Category '{parent_id}' does not exist."
            )

        # Include the requested category, its children and ads
        categories = [
            category for category in categories
            if category.id == parent_id
            or category.parent_id == parent_id
            or category.id == ADS_ID
        ]

    # Collect the IDs of the returned categories
    selected_ids = {
        category.id for category in categories
    }

    assignments = []

    for email in emails:

        # Only include emails from the current user's mailbox
        if email["mailbox"] != state.user_id:
            continue

        assignment = memory.assignments.get(email["id"])

        # Use default values for emails without an assignment
        category_id = (
            assignment.category_id
            if assignment is not None
            else UNCLASSIFIED
        )

        manual = (
            assignment.manual
            if assignment is not None
            else False
        )

        # Filter assignments when a category is requested
        if parent_id is not None:
            if category_id not in selected_ids:
                continue

        assignments.append({
            "message_id": email["id"],
            "category_id": category_id,
            "manual": manual
        })

    # Return the categories and their email assignments
    return ok({
        "categories": [
            category.model_dump()
            for category in categories
        ],
        "assignments": assignments
    })



# MOCK: Update categories using local mailbox memory
def update_categories(
    action: str,
    message_ids: list[str],
    name: str | None,
    target_id: str | None,
    *,
    state: RunState,
    base_dir=RUNTIME_DIR
) -> dict:

    try:
        # Load the current user's mailbox memory
        memory = load_memory(state.user_id, base_dir)

        # Prepare the requested action for the permission gate
        requested_action = {
            "action": action,
            "message_ids": message_ids,
            "name": name,
            "target_id": target_id
        }

        # Check permissions before modifying memory
        verdict, reason = authorize(
            requested_action,
            state,
            memory
        )

        # Reject forbidden operations
        if verdict == DENY:
            return err(
                "permission_denied",
                reason
            )

        # Create a proposal when user approval is required
        if verdict == NEEDS_APPROVAL:

            proposal_action = (
                "propose_sub"
                if action == "propose_sub"
                else "change_manual"
            )

            # Reuse an identical pending proposal
            for existing in memory.proposals:
                if (
                    existing.status == "pending"
                    and existing.action == proposal_action
                    and existing.target_id == target_id
                    and (existing.name or "").strip().casefold()
                    == (name or "").strip().casefold()
                    and set(existing.message_ids) == set(message_ids)
                ):
                    return ok({
                        "result": "pending",
                        "proposal_id": existing.id,
                        "reason": "An identical proposal is already pending."
                    })

            proposal = Proposal(
                id=f"p_{uuid4().hex}",
                action=proposal_action,
                message_ids=message_ids,
                target_id=target_id,
                name=name,
                status="pending"
            )

            memory.proposals.append(proposal)

            # Validate memory before saving
            memory = MailboxMemory.model_validate(
                memory.model_dump()
            )

            save_memory(memory, base_dir)

            return ok({
                "result": "pending",
                "proposal_id": proposal.id,
                "reason": reason
            })

        # Reject any unexpected permission verdict
        if verdict != ALLOW:
            return err(
                "permission_denied",
                "Unknown permission verdict."
            )

        # Create a new main category
        if action == "open_main":

            category = Category(
                id=f"c_{uuid4().hex}",
                name=name,
                parent_id=None
            )

            memory.categories.append(category)

            # Assign the related emails to the new category
            for mid in message_ids:
                memory.assignments[mid] = Assignment(
                    category_id=category.id,
                    manual=False
                )

        # Assign emails to an existing category
        elif action == "assign":

            for mid in message_ids:

                current = memory.assignments.get(mid)

                # Preserve existing assignments and manual flags
                if (
                    current is not None
                    and current.category_id == target_id
                ):
                    continue

                memory.assignments[mid] = Assignment(
                    category_id=target_id,
                    manual=False
                )

        # Fail closed for unexpected actions
        else:
            return err(
                "permission_denied",
                "The requested action cannot be executed directly."
            )

        # Validate the updated memory before saving
        memory = MailboxMemory.model_validate(
            memory.model_dump()
        )

        # Save the completed category update
        save_memory(memory, base_dir)

        return ok({
            "result": "done",
            "proposal_id": None,
            "reason": None
        })

    except OSError as exc:
        return err(
            "data_error",
            f"Failed to access mailbox data: {exc}"
        )

    except ValueError as exc:
        return err(
            "data_error",
            f"Invalid mailbox data: {exc}"
        )



# Register input validation models for all tools
TOOL_INPUT_MODELS = {
    "search_emails": SearchEmailsInput,
    "get_categories": GetCategoriesInput,
    "update_categories": UpdateCategoriesInput
}


# Central tool dispatcher
def run_tool(
    name: str,
    raw_args: dict,
    state: RunState,
    base_dir=None
) -> dict:

    # Reject unknown tools
    if name not in TOOL_INPUT_MODELS:
        return err(
            "unknown_tool",
            "The requested tool does not exist."
        )

    # Check that arguments are a dictionary
    if not isinstance(raw_args, dict):
        return err(
            "invalid_input",
            "Tool arguments must be a dictionary."
        )

    # User identity must come from the session
    if "user_id" in raw_args:
        return err(
            "invalid_input",
            "user_id must come from the session."
        )

    # Use the default runtime directory if none is provided
    if base_dir is None:
        base_dir = RUNTIME_DIR

    # Validate tool arguments before execution
    try:
        input_model = TOOL_INPUT_MODELS[name]
        validated_args = input_model.model_validate(raw_args)
        args = validated_args.model_dump()

    except ValidationError as exc:
        errors = []

        for error in exc.errors():
            field = ".".join(str(part) for part in error["loc"])
            field = field or "input"
            errors.append(f"{field}: {error['msg']}")

        return err(
            "invalid_input",
            "; ".join(errors)
        )

    # Execute the email search tool
    if name == "search_emails":
        return search_emails(
            **args,
            state=state,
            base_dir=base_dir
        )

    # Execute the category reading tool
    elif name == "get_categories":
        return get_categories(
            **args,
            state=state,
            base_dir=base_dir
        )

    # Execute the category update tool
    elif name == "update_categories":
        return update_categories(
            **args,
            state=state,
            base_dir=base_dir
        )