"""Tool contracts, input validation, and execution for MailTree AI.

Tools operate on local mock email data and per-user mailbox memory.
All tool results follow a structured success or error format.
"""

import json
from pathlib import Path
from typing import Literal
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from src.timeline_utils import parse_date, date_in_email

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
    timeline_key,
    TimelineEvent,
    TimelineChange,
    new_event_id,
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


# Register all five tool contracts
TOOL_CONTRACTS = {
    "search_emails": SEARCH_EMAILS_CONTRACT,
    "get_categories": GET_CATEGORIES_CONTRACT,
    "update_categories": UPDATE_CATEGORIES_CONTRACT,
    "check_timeline": CHECK_TIMELINE_CONTRACT,
    "update_timeline": UPDATE_TIMELINE_CONTRACT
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


def arrived_ids(state: RunState, emails: list[dict]) -> set[str] | None:
    """IDs of the current user's emails that have arrived by the current message.

    Emails arrive one by one in date order (file order for the same date),
    like a run. Emails after the current message have not arrived yet and
    must not be used as evidence. Returns None when the current message is
    not in the dataset (no arrival position, e.g. a test fixture).
    """
    mailbox = [
        (email["date"], index, email["id"])
        for index, email in enumerate(emails)
        if email["mailbox"] == state.user_id
    ]
    current = next(
        (item for item in mailbox if item[2] == state.message_id),
        None
    )
    if current is None:
        return None
    return {
        item[2] for item in mailbox
        if item[:2] <= current[:2]
    }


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

    # Only emails that have already arrived can be found
    arrived = arrived_ids(state, emails)

    results = []

    for email in emails:

        # Only search the current user's mailbox
        if email["mailbox"] != state.user_id:
            continue

        # Skip emails that have not arrived yet
        if arrived is not None and email["id"] not in arrived:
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

# MOCK: Read timeline events from local mailbox memory
def check_timeline(
    course: str,
    type: Literal["submission", "exam"],
    title: str | None = None,
    date_text: str | None = None,
    source_id: str | None = None,
    *,
    state: RunState,
    base_dir=RUNTIME_DIR
) -> dict:

    """Read timeline events and verify explicit source dates."""

    # Load the current user's mailbox memory
    try:
        memory = load_memory(state.user_id, base_dir)

    except (OSError, ValueError) as exc:
        return err(
            "data_error",
            f"Failed to load mailbox memory: {exc}"
        )

    # Normalize the requested event identity
    requested_key = timeline_key(
        course,
        type,
        title or ""
    )

    # Filter events by course, type and optional title
    events = []

    for event in memory.timeline:

        if event.key[:2] != requested_key[:2]:
            continue

        if title is not None:
            if event.key != requested_key:
                continue

        events.append(event.model_dump(mode="json"))

    # Default values when date verification is not requested
    parsed_date = None
    date_in_source = None
    source_email = None

    # Validate the requested date
    if date_text is not None:

        parsed_date = parse_date(date_text)

        if parsed_date is None:
            return err(
                "date_not_parsed",
                "The date could not be parsed into a valid ISO date."
            )

    # Locate the source in the current user's mailbox
    if source_id is not None:

        try:
            emails = load_emails()

        except (OSError, ValueError) as exc:
            return err(
                "data_error",
                f"Failed to load email data: {exc}"
            )

        source_email = next(
            (
                email for email in emails
                if email["id"] == source_id
                and email["mailbox"] == state.user_id
            ),
            None
        )

        # A source that has not arrived yet cannot be read
        arrived = arrived_ids(state, emails)

        if (
            source_email is not None
            and arrived is not None
            and source_id not in arrived
        ):
            source_email = None

        if source_email is None:
            return err(
                "not_found",
                "The source email does not exist in the current mailbox."
            )

    # Verify that the parsed date appears in the source
    if parsed_date is not None and source_email is not None:

        date_in_source = date_in_email(
            parsed_date,
            source_email
        )

    # Return the result without modifying persistent memory
    return ok({
        "events": events,
        "parsed_date": parsed_date,
        "date_in_source": date_in_source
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

# MOCK: Update timeline events using local mailbox memory
def update_timeline(
    action: str,
    course: str,
    type: Literal["submission", "exam"],
    title: str,
    date: str,
    sources: list[str],
    event_id: str | None = None,
    *,
    state: RunState,
    base_dir=RUNTIME_DIR
) -> dict:

    """Create or update timeline events after permission checks."""

    try:

        # Load the current user's mailbox memory
        memory = load_memory(state.user_id, base_dir)

        # Prepare the requested timeline change
        requested_action = {
            "action": action,
            "course": course,
            "type": type,
            "title": title,
            "date": date,
            "sources": sources,
            "event_id": event_id
        }

        # Check permissions before modifying memory
        verdict, reason = authorize(
            requested_action,
            state,
            memory
        )

        # Reject forbidden timeline changes
        if verdict == DENY:
            return err(
                "permission_denied",
                reason
            )

        # Create a proposal when user approval is required
        if verdict == NEEDS_APPROVAL:

            # Only existing manual events may require approval
            if action != "update":
                return err(
                    "permission_denied",
                    "Only timeline updates may require approval."
                )

            change = TimelineChange(
                action=action,
                event_id=event_id,
                course=course,
                type=type,
                title=title,
                date=date,
                sources=sources
            )

            # Avoid creating duplicate pending timeline proposals
            for existing in memory.proposals:

                if (
                    existing.tool == "update_timeline"
                    and existing.status == "pending"
                    and existing.action == "change_manual"
                    and existing.target_id == event_id
                    and existing.timeline is not None
                    and existing.timeline.date == date
                    and set(existing.timeline.sources)
                    == set(sources)
                ):
                    return ok({
                        "result": "pending",
                        "proposal_id": existing.id
                    })

            # Store the requested change without changing the event
            proposal = Proposal(
                id=f"p_{uuid4().hex}",
                tool="update_timeline",
                action="change_manual",
                message_ids=sources,
                target_id=event_id,
                status="pending",
                timeline=change
            )

            memory.proposals.append(proposal)

            # Validate memory before saving the proposal
            memory = MailboxMemory.model_validate(
                memory.model_dump()
            )

            save_memory(memory, base_dir)

            return ok({
                "result": "pending",
                "proposal_id": proposal.id
            })

        # Reject any unexpected permission verdict
        if verdict != ALLOW:
            return err(
                "permission_denied",
                "Unknown permission verdict."
            )

        # Load email metadata for chronological source ordering
        emails = load_emails()

        mailbox_emails = {
            email["id"]: email
            for email in emails
            if email["mailbox"] == state.user_id
        }

        # Record the time of the completed change
        updated_at = datetime.now(timezone.utc).isoformat()

        # Create a new timeline event
        if action == "create":

            ordered_sources = sorted(
                sources,
                key=lambda source: mailbox_emails[source]["date"]
            )

            event = TimelineEvent(
                event_id=new_event_id(),
                course=course,
                type=type,
                title=title,
                date=date,
                sources=ordered_sources,
                manual=False,
                updated_at=updated_at
            )

            memory.timeline.append(event)

        # Update an existing timeline event
        elif action == "update":

            existing_event = next(
                (
                    event
                    for event in memory.timeline
                    if event.event_id == event_id
                ),
                None
            )

            if existing_event is None:
                return err(
                    "not_found",
                    "The requested timeline event does not exist."
                )

            # Preserve previous sources and add the new evidence
            combined_sources = list(
                dict.fromkeys(
                    existing_event.sources + sources
                )
            )

            ordered_sources = sorted(
                combined_sources,
                key=lambda source: mailbox_emails[source]["date"]
            )

            # Update the date while preserving event identity
            existing_event.date = date
            existing_event.sources = ordered_sources
            existing_event.updated_at = updated_at

        # Fail closed for unexpected actions
        else:
            return err(
                "permission_denied",
                "The requested timeline action cannot be executed."
            )

        # Validate the final mailbox memory before saving
        memory = MailboxMemory.model_validate(
            memory.model_dump()
        )

        # Save the completed timeline change
        save_memory(memory, base_dir)

        return ok({
            "result": "done"
        })

    except OSError as exc:
        return err(
            "data_error",
            f"Failed to access mailbox data: {exc}"
        )

    except (ValueError, KeyError, TypeError) as exc:
        return err(
            "data_error",
            f"Invalid mailbox data: {exc}"
        )

# Register input validation models for all tools
TOOL_INPUT_MODELS = {
    "search_emails": SearchEmailsInput,
    "get_categories": GetCategoriesInput,
    "update_categories": UpdateCategoriesInput,
    "check_timeline": CheckTimelineInput,
    "update_timeline": UpdateTimelineInput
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

    # Execute the timeline reading tool
    elif name == "check_timeline":
        return check_timeline(
            **args,
            state=state,
            base_dir=base_dir
        )

    # Execute the timeline update tool
    elif name == "update_timeline":
        return update_timeline(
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
        "get_categories",
        "check_timeline"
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

def _check_timeline_write_state(
    args: dict,
    state: RunState,
    base_dir,
    before_snapshot: dict
) -> dict | None:

    """Recover a completed timeline write or pending proposal."""

    try:

        # Reload persistent mailbox memory
        memory = load_memory(
            state.user_id,
            base_dir
        )

        # Reconstruct the state before the write attempt
        before_memory = MailboxMemory.model_validate(
            before_snapshot
        )

        if before_memory.user_id != state.user_id:
            return err(
                "state_check_failed",
                "Mailbox snapshot ownership mismatch."
            )

        action = args["action"]
        requested_date = args["date"]
        sources = set(args["sources"])
        event_id = args.get("event_id")

        requested_key = timeline_key(
            args["course"],
            args["type"],
            args["title"]
        )

        # Find the requested event in saved memory
        event = memory.find_event(
            args["course"],
            args["type"],
            args["title"]
        )

        previous_event = before_memory.find_event(
            args["course"],
            args["type"],
            args["title"]
        )

        # Recover a completed event creation
        if action == "create":

            if (
                previous_event is None
                and event is not None
                and event.date == requested_date
                and set(event.sources) == sources
                and event.manual is False
                and event.updated_at is not None
            ):

                expected_memory = before_memory.model_copy(
                    deep=True
                )

                expected_memory.timeline.append(
                    event.model_copy(deep=True)
                )

                # Verify that no unrelated changes occurred
                if (
                    expected_memory.model_dump(mode="json")
                    == memory.model_dump(mode="json")
                ):
                    return ok({
                        "result": "done"
                    })

            return None

        # Recover a completed event update
        if action == "update":

            if (
                previous_event is not None
                and event is not None
                and previous_event.event_id == event_id
                and event.event_id == event_id
                and previous_event.date != requested_date
                and previous_event.manual is False
                and event.manual is False
                and event.date == requested_date
                and event.updated_at is not None
                and set(event.sources)
                == set(previous_event.sources) | sources
            ):

                expected_memory = before_memory.model_copy(
                    deep=True
                )

                expected_event = expected_memory.find_event(
                    args["course"],
                    args["type"],
                    args["title"]
                )

                expected_event.date = requested_date
                expected_event.sources = event.sources.copy()
                expected_event.updated_at = event.updated_at

                # Verify that only the requested event changed
                if (
                    expected_memory.model_dump(mode="json")
                    == memory.model_dump(mode="json")
                ):
                    return ok({
                        "result": "done"
                    })

            # Recover a pending manual timeline proposal
            if (
                previous_event is None
                or previous_event.event_id != event_id
                or previous_event.manual is not True
            ):
                return None

            for proposal in memory.proposals:

                change = proposal.timeline

                if (
                    proposal.tool != "update_timeline"
                    or proposal.status != "pending"
                    or proposal.action != "change_manual"
                    or proposal.target_id != event_id
                    or change is None
                ):
                    continue

                if (
                    change.action != "update"
                    or change.event_id != event_id
                    or change.date != requested_date
                    or set(change.sources) != sources
                    or set(proposal.message_ids) != sources
                    or timeline_key(
                        change.course,
                        change.type,
                        change.title
                    ) != requested_key
                ):
                    continue

                expected_memory = before_memory.model_copy(
                    deep=True
                )

                previous_proposal = next(
                    (
                        item
                        for item in before_memory.proposals
                        if item.id == proposal.id
                    ),
                    None
                )

                if previous_proposal is None:

                    expected_memory.proposals.append(
                        proposal.model_copy(deep=True)
                    )

                elif previous_proposal != proposal:
                    continue

                # A pending proposal must not modify the event
                if (
                    expected_memory.model_dump(mode="json")
                    == memory.model_dump(mode="json")
                ):
                    return ok({
                        "result": "pending",
                        "proposal_id": proposal.id
                    })

            return None

        # Fail closed for unsupported write actions
        return err(
            "state_check_failed",
            "Unsupported timeline write action."
        )

    except (OSError, ValueError, KeyError, TypeError) as exc:

        return err(
            "state_check_failed",
            f"Unable to verify saved timeline memory: {exc}",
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

            field = ".".join(
                str(part)
                for part in error["loc"]
            )

            field = field or "input"

            errors.append(
                f"{field}: {error['msg']}"
            )

        return _with_attempts(
            err(
                "invalid_input",
                "; ".join(errors)
            ),
            attempts
        )

    # Identify tools that modify persistent memory
    is_write_tool = name in {
        "update_categories",
        "update_timeline"
    }

    # Writes may only use emails that have already arrived
    if is_write_tool:
        cited = args.get("message_ids") or args.get("sources") or []

        try:
            arrived = arrived_ids(state, load_emails())
        except (OSError, ValueError) as exc:
            return _with_attempts(
                err(
                    "data_error",
                    f"Failed to load email data: {exc}"
                ),
                attempts
            )

        if arrived is not None:
            not_arrived = sorted(
                message_id for message_id in cited
                if message_id not in arrived
            )

            if not_arrived:
                return _with_attempts(
                    err(
                        "permission_denied",
                        "Emails that have not arrived yet cannot be used: "
                        + ", ".join(not_arrived)
                    ),
                    attempts
                )

    # Select the appropriate state verification tool
    state_check_name = (
        "check_timeline"
        if name == "update_timeline"
        else "get_categories"
    )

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

        error = result["error"]

        # Determine whether the failure is transient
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

            # Use the appropriate write recovery function
            if name == "update_timeline":

                recovered_result = _check_timeline_write_state(
                    args,
                    state,
                    base_dir,
                    before_snapshot
                )

            else:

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
                    "state_check": state_check_name,
                    "applied": None
                })

                return _with_attempts(
                    recovered_result,
                    attempts
                )

            # Recover an already applied write or saved proposal
            if recovered_result is not None:

                attempts.append({
                    "state_check": state_check_name,
                    "applied": True
                })

                return _with_attempts(
                    recovered_result,
                    attempts
                )

            # Verify whether persistent memory has changed
            try:

                after_snapshot = _get_memory_snapshot(
                    state,
                    base_dir
                )

            except (OSError, ValueError) as exc:

                attempts.append({
                    "state_check": state_check_name,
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
                    "state_check": state_check_name,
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
                "state_check": state_check_name,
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