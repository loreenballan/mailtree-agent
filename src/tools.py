"""Tool contracts, input validation, and execution for MailTree AI.

Tools operate on local mock email data and per-user mailbox memory.
All tool results follow a structured success or error format.
"""

import json
from pathlib import Path
from typing import Literal
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from datetime import date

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
    MAX_RETRIES,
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

# Maximum execution time for each tool attempt in seconds
TOOL_TIMEOUT_SECONDS = 10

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


# Input validation model for checking timeline events
class CheckTimelineInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True
    )

    course: str = Field(min_length=1)
    type: Literal["submission", "exam"]
    title: str | None = Field(default=None, min_length=1)
    date_text: str | None = Field(default=None, min_length=1)
    source_id: str | None = Field(default=None, min_length=1)


# Input validation model for updating timeline events
class UpdateTimelineInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True
    )

    action: Literal["create", "update"]
    course: str = Field(min_length=1)
    type: Literal["submission", "exam"]
    title: str = Field(min_length=1)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    sources: list[str] = Field(min_length=1)
    event_id: str | None = Field(
        default=None,
        pattern=r"^t_[A-Za-z0-9_-]+$"
    )

    @model_validator(mode="after")
    def check_action_fields(self):

        # Validate that the date is a real calendar date
        try:
            date.fromisoformat(self.date)

        except ValueError:
            raise ValueError(
                "date must be a valid calendar date in YYYY-MM-DD format."
            )

        # Reject blank source email IDs
        if any(not source.strip() for source in self.sources):
            raise ValueError(
                "sources cannot contain empty IDs."
            )

        # Reject duplicate source email IDs
        if len(self.sources) != len(set(self.sources)):
            raise ValueError(
                "sources cannot contain duplicate IDs."
            )

        # New event IDs must be generated by the system
        if self.action == "create" and self.event_id is not None:
            raise ValueError(
                "create must not provide an event_id."
            )

        # Updating an existing event requires its ID
        if self.action == "update" and self.event_id is None:
            raise ValueError(
                "update requires an event_id."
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


# Tool contract for checking timeline events
CHECK_TIMELINE_CONTRACT = {
    "name": "check_timeline",
    "description": (
        "Read timeline events belonging to the current user. "
        "Filter events by course and type. "
        "If title is provided, filter by event title as well. "
        "If date_text is provided, attempt to parse it "
        "into an ISO calendar date (YYYY-MM-DD). "
        "If a parsed date and source_id are available, "
        "check whether the date appears in the source email. "
        "Use this tool before requesting timeline updates. "
        "This tool never modifies persistent memory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "course": {
                "type": "string",
                "minLength": 1
            },
            "type": {
                "type": "string",
                "enum": ["submission", "exam"]
            },
            "title": {
                "type": ["string", "null"],
                "minLength": 1
            },
            "date_text": {
                "type": ["string", "null"],
                "minLength": 1
            },
            "source_id": {
                "type": ["string", "null"],
                "minLength": 1
            }
        },
        "required": ["course", "type"],
        "additionalProperties": False
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "events": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "string"},
                        "course": {"type": "string"},
                        "type": {
                            "type": "string",
                            "enum": ["submission", "exam"]
                        },
                        "title": {"type": "string"},
                        "date": {
                            "type": "string",
                            "format": "date"
                        },
                        "sources": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "uniqueItems": True
                        },
                        "manual": {"type": "boolean"},
                        "updated_at": {
                            "type": ["string", "null"]
                        }
                    },
                    "required": [
                        "event_id",
                        "course",
                        "type",
                        "title",
                        "date",
                        "sources",
                        "manual",
                        "updated_at"
                    ],
                    "additionalProperties": False
                }
            },
            "parsed_date": {
                "type": ["string", "null"],
                "format": "date"
            },
            "date_in_source": {
                "type": ["boolean", "null"]
            }
        },
        "required": [
            "events",
            "parsed_date",
            "date_in_source"
        ],
        "additionalProperties": False
    }
}


# Tool contract for updating timeline events
UPDATE_TIMELINE_CONTRACT = {
    "name": "update_timeline",
    "description": (
        "Request a timeline update for the current user. "
        "Use create to create a new submission or exam event. "
        "Use update to change the date of an existing event. "
        "Event identity is determined by course, type and title. "
        "Dates must use YYYY-MM-DD format. "
        "Provide source email IDs supporting the requested date. "
        "For create, do not provide an event_id. "
        "For update, provide the existing event_id. "
        "All requests must pass the permission check. "
        "Duplicate events cannot be created. "
        "Use update if an existing event has a different date. "
        "Changes to manual events require human approval. "
        "Return done for completed operations or pending "
        "with a proposal ID when approval is required."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["create", "update"]
            },
            "course": {
                "type": "string",
                "minLength": 1
            },
            "type": {
                "type": "string",
                "enum": ["submission", "exam"]
            },
            "title": {
                "type": "string",
                "minLength": 1
            },
            "date": {
                "type": "string",
                "format": "date",
                "pattern": r"^\d{4}-\d{2}-\d{2}$"
            },
            "sources": {
                "type": "array",
                "items": {
                    "type": "string",
                    "minLength": 1
                },
                "minItems": 1,
                "uniqueItems": True
            },
            "event_id": {
                "type": ["string", "null"],
                "pattern": r"^t_[A-Za-z0-9_-]+$"
            }
        },
        "required": [
            "action",
            "course",
            "type",
            "title",
            "date",
            "sources"
        ],
        "additionalProperties": False
    },
    "output_schema": {
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "result": {"const": "done"}
                },
                "required": ["result"],
                "additionalProperties": False
            },
            {
                "type": "object",
                "properties": {
                    "result": {"const": "pending"},
                    "proposal_id": {
                        "type": "string",
                        "minLength": 1
                    }
                },
                "required": [
                    "result",
                    "proposal_id"
                ],
                "additionalProperties": False
            }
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

    """Build a structured tool output schema with execution history."""

    attempts_schema = {
        "type": "array",
        "items": {
            "oneOf": [
                {
                    "type": "object",
                    "properties": {
                        "attempt": {
                            "type": "integer",
                            "minimum": 1
                        },
                        "status": {"const": "ok"}
                    },
                    "required": ["attempt", "status"],
                    "additionalProperties": False
                },
                {
                    "type": "object",
                    "properties": {
                        "attempt": {
                            "type": "integer",
                            "minimum": 1
                        },
                        "status": {"const": "error"},
                        "code": {"type": "string"},
                        "transient": {"type": "boolean"}
                    },
                    "required": [
                        "attempt",
                        "status",
                        "code",
                        "transient"
                    ],
                    "additionalProperties": False
                },
                {
                    "type": "object",
                    "properties": {
                        "state_check": {"type": "string"},
                        "applied": {
                            "type": ["boolean", "null"]
                        }
                    },
                    "required": ["state_check", "applied"],
                    "additionalProperties": False
                }
            ]
        }
    }

    return {
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "status": {"const": "ok"},
                    "data": data_schema,
                    "attempts": attempts_schema
                },
                "required": [
                    "status", "data", "attempts"
                ],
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
                    },
                    "attempts": attempts_schema
                },
                "required": [
                    "status", "error", "attempts"
                ],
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

            # Only match proposals belonging to update_categories.
            # Subcategory proposals match by parent and name.
            # Manual assignment proposals must also match message IDs.
            for existing in memory.proposals:
                if (
                    existing.tool == "update_categories"
                    and existing.status == "pending"
                    and existing.action == proposal_action
                    and existing.target_id == target_id
                    and (existing.name or "").strip().casefold()
                    == (name or "").strip().casefold()
                    and (
                        proposal_action == "propose_sub"
                        or set(existing.message_ids) == set(message_ids)
                    )
                ):
                    return ok({
                        "result": "pending",
                        "proposal_id": existing.id,
                        "reason": "A matching proposal is already pending."
                    })

            proposal = Proposal(
                id=f"p_{uuid4().hex}",
                tool="update_categories",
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


def _execute_tool_once(
    name: str,
    args: dict,
    state: RunState,
    base_dir
) -> dict:

    """Execute a validated tool request once."""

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

    # Fail closed for unsupported tools
    return err(
        "unknown_tool",
        "The requested tool does not exist."
    )


def _tool_worker(
    connection,
    name: str,
    args: dict,
    state: RunState,
    base_dir
) -> None:

    """Execute a tool in a separate process and send its result."""

    try:
        # Execute the validated tool request
        result = _execute_tool_once(
            name,
            args,
            state,
            base_dir
        )

        # Send the structured result to the parent process
        connection.send(result)

    except TimeoutError:
        # Report a transient timeout error
        connection.send(
            err(
                "timeout",
                "Tool execution timed out.",
                retryable=True
            )
        )

    except Exception as exc:
        # Report unexpected execution failures
        connection.send(
            err(
                "tool_failed",
                f"Tool execution failed: {exc}",
                retryable=False
            )
        )

    finally:
        # Always close the communication connection
        connection.close()


def _execute_write_with_timeout(
    name: str,
    args: dict,
    state: RunState,
    base_dir
) -> dict:

    """Execute one tool attempt with a time limit."""

    # Use a process context compatible with Windows and Linux
    context = multiprocessing.get_context("spawn")

    # Create a one-way communication channel
    parent_conn, child_conn = context.Pipe(duplex=False)

    # Create a separate process for tool execution
    process = context.Process(
        target=_tool_worker,
        args=(
            child_conn,
            name,
            args,
            state,
            base_dir
        )
    )

    try:
        # Start the worker process
        process.start()

        # Close the parent's copy of the sending connection
        child_conn.close()

        # Wait for a result within the allowed time
        if parent_conn.poll(TOOL_TIMEOUT_SECONDS):
            return parent_conn.recv()

        # Report a transient timeout
        return err(
            "timeout",
            f"Tool execution exceeded {TOOL_TIMEOUT_SECONDS} seconds.",
            retryable=True
        )

    except Exception as exc:
        # Report process or communication failures
        return err(
            "tool_failed",
            f"Tool execution failed: {exc}",
            retryable=False
        )

    finally:
        # Ensure the worker cannot continue executing
        if process.pid is not None:
            if process.is_alive():
                process.terminate()

            process.join()
            process.close()

        # Release communication resources
        parent_conn.close()
        child_conn.close()


def _execute_read_with_timeout(
    name: str,
    args: dict,
    state: RunState,
    base_dir
) -> dict:

    """Execute a read-only tool without process startup overhead."""

    executor = ThreadPoolExecutor(max_workers=1)

    try:
        future = executor.submit(
            _execute_tool_once,
            name,
            args,
            state,
            base_dir
        )

        return future.result(
            timeout=TOOL_TIMEOUT_SECONDS
        )

    except TimeoutError:
        return err(
            "timeout",
            f"Tool execution exceeded {TOOL_TIMEOUT_SECONDS} seconds.",
            retryable=True
        )

    except Exception as exc:
        return err(
            "tool_failed",
            f"Tool execution failed: {exc}",
            retryable=False
        )

    finally:
        # Do not wait for a timed-out read to finish
        executor.shutdown(
            wait=False,
            cancel_futures=True
        )


def _execute_with_timeout(
    name: str,
    args: dict,
    state: RunState,
    base_dir
) -> dict:

    """Select the safe execution mechanism for each tool."""

    read_only_tools = {
        "search_emails",
        "get_categories"
    }

    if name in read_only_tools:
        return _execute_read_with_timeout(
            name,
            args,
            state,
            base_dir
        )

    # Use process isolation for write operations
    return _execute_write_with_timeout(
        name,
        args,
        state,
        base_dir
    )



def _check_write_state(
    args: dict,
    state: RunState,
    base_dir
) -> dict | None:

    """Check whether a category update is already reflected in saved memory."""

    try:
        # Reload the current user's persistent memory
        memory = load_memory(
            state.user_id,
            base_dir
        )

        action = args["action"]
        message_ids = args["message_ids"]
        name = args.get("name")
        target_id = args.get("target_id")

        # Check whether the requested main category already exists
        if action == "open_main":

            category = next(
                (
                    item
                    for item in memory.categories
                    if item.parent_id is None
                    and item.name.strip().casefold()
                    == name.strip().casefold()
                ),
                None
            )

            # Verify that all requested emails belong to the category
            if category is not None and all(
                mid in memory.assignments
                and memory.assignments[mid].category_id == category.id
                for mid in message_ids
            ):
                return ok({
                    "result": "done",
                    "proposal_id": None,
                    "reason": None
                })

            return None

        # Check whether the subcategory proposal was already saved
        elif action == "propose_sub":

            for proposal in memory.proposals:
                if (
                    proposal.tool == "update_categories"
                    and proposal.status == "pending"
                    and proposal.action == "propose_sub"
                    and proposal.target_id == target_id
                    and (proposal.name or "").strip().casefold()
                    == (name or "").strip().casefold()
                ):
                    return ok({
                        "result": "pending",
                        "proposal_id": proposal.id,
                        "reason": "A matching proposal is already pending."
                    })

            return None

        # Check whether the requested assignment already exists
        elif action == "assign":

            if all(
                mid in memory.assignments
                and memory.assignments[mid].category_id == target_id
                for mid in message_ids
            ):
                return ok({
                    "result": "done",
                    "proposal_id": None,
                    "reason": None
                })

            # Only recover manual category assignment proposals
            for proposal in memory.proposals:
                if (
                    proposal.tool == "update_categories"
                    and proposal.status == "pending"
                    and proposal.action == "change_manual"
                    and proposal.target_id == target_id
                    and set(proposal.message_ids) == set(message_ids)
                ):
                    return ok({
                        "result": "pending",
                        "proposal_id": proposal.id,
                        "reason": "A matching proposal is already pending."
                    })

            return None

        # Fail closed for unsupported actions
        return err(
            "state_check_failed",
            "Unsupported write action.",
            retryable=False
        )

    except (OSError, ValueError) as exc:
        # Do not retry a write when saved memory cannot be verified
        return err(
            "state_check_failed",
            f"Unable to verify saved mailbox memory: {exc}",
            retryable=False
        )



def _record_attempt(
    attempts: list[dict],
    attempt_number: int,
    result: dict
) -> None:

    """Record the outcome of one tool execution attempt."""

    if result["status"] == "ok":
        attempts.append({
            "attempt": attempt_number,
            "status": "ok"
        })

    else:
        error = result["error"]

        attempts.append({
            "attempt": attempt_number,
            "status": "error",
            "code": error["type"],
            "transient": error.get("retryable", False)
        })


def _with_attempts(
    result: dict,
    attempts: list[dict]
) -> dict:

    """Attach the execution history to a structured tool result."""

    return {
        **result,
        "attempts": attempts.copy()
    }


def _get_memory_snapshot(
    state: RunState,
    base_dir
) -> dict:

    """Capture the current persistent mailbox state."""

    memory = load_memory(
        state.user_id,
        base_dir
    )

    return memory.model_dump(mode="json")


# Central tool dispatcher
def run_tool(
    name: str,
    raw_args: dict,
    state: RunState,
    base_dir=None
) -> dict:

    """Validate and execute a tool with bounded retries."""

    attempts = []

    # Reject unknown tools
    if name not in TOOL_INPUT_MODELS:
        return _with_attempts(
            err(
                "unknown_tool",
                "The requested tool does not exist."
            ),
            attempts
        )

    # Check that arguments are a dictionary
    if not isinstance(raw_args, dict):
        return _with_attempts(
            err(
                "invalid_input",
                "Tool arguments must be a dictionary."
            ),
            attempts
        )

    # User identity must come from the session
    if "user_id" in raw_args:
        return _with_attempts(
            err(
                "invalid_input",
                "user_id must come from the session."
            ),
            attempts
        )

    # Use the default runtime directory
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

        return _with_attempts(
            err(
                "invalid_input",
                "; ".join(errors)
            ),
            attempts
        )

    # Identify tools that modify persistent memory
    is_write_tool = name == "update_categories"

    # Capture memory before attempting a write
    before_snapshot = None

    if is_write_tool:
        try:
            before_snapshot = _get_memory_snapshot(
                state,
                base_dir
            )

        except (OSError, ValueError) as exc:
            return _with_attempts(
                err(
                    "state_check_failed",
                    f"Unable to verify initial mailbox memory: {exc}"
                ),
                attempts
            )

    # Execute the initial attempt and at most one retry
    max_attempts = MAX_RETRIES + 1

    for attempt_number in range(1, max_attempts + 1):

        result = _execute_with_timeout(
            name,
            args,
            state,
            base_dir
        )

        # Record the execution outcome
        _record_attempt(
            attempts,
            attempt_number,
            result
        )

        # Return immediately on success
        if result["status"] == "ok":
            return _with_attempts(result, attempts)

        # Determine whether the failure is transient
        error = result["error"]

        is_transient = (
            error.get("retryable", False)
            and error["type"] not in {
                "invalid_input",
                "permission_denied",
                "unknown_tool"
            }
        )

        # Do not retry permanent failures
        if not is_transient:
            return _with_attempts(result, attempts)

        # Verify persistent memory after a transient write failure
        if is_write_tool:

            recovered_result = _check_write_state(
                args,
                state,
                base_dir
            )

            # Stop if saved memory cannot be verified
            if (
                recovered_result is not None
                and recovered_result["status"] == "error"
            ):
                attempts.append({
                    "state_check": "get_categories",
                    "applied": None
                })

                return _with_attempts(
                    recovered_result,
                    attempts
                )

            # Recover an already applied update or saved proposal
            if recovered_result is not None:
                attempts.append({
                    "state_check": "get_categories",
                    "applied": True
                })

                return _with_attempts(
                    recovered_result,
                    attempts
                )

            # Verify that memory has not changed
            try:
                after_snapshot = _get_memory_snapshot(
                    state,
                    base_dir
                )

            except (OSError, ValueError) as exc:
                attempts.append({
                    "state_check": "get_categories",
                    "applied": None
                })

                return _with_attempts(
                    err(
                        "state_check_failed",
                        f"Unable to verify saved mailbox memory: {exc}"
                    ),
                    attempts
                )

            # Do not retry an uncertain or partially applied write
            if after_snapshot != before_snapshot:
                attempts.append({
                    "state_check": "get_categories",
                    "applied": None
                })

                return _with_attempts(
                    err(
                        "state_check_failed",
                        "Mailbox memory changed, but the requested "
                        "update could not be verified."
                    ),
                    attempts
                )

            # Confirm that the write was not applied
            attempts.append({
                "state_check": "get_categories",
                "applied": False
            })

        # Stop after exhausting the allowed attempts
        if attempt_number == max_attempts:

            if is_write_tool:
                message = (
                    "Tool failed after the allowed attempts; "
                    "no change made."
                )
            else:
                message = (
                    "Tool failed after the allowed attempts."
                )

            return _with_attempts(
                err(
                    "tool_failed",
                    message,
                    retryable=True
                ),
                attempts
            )
