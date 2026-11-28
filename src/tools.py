
# Tool contract for searching emails
SEARCH_EMAILS_CONTRACT = {
    "name": "search_emails",
    "description": (
        "Search emails in the current user's mailbox by subject "
        "or thread ID. Return up to 10 matching emails. "
        "Use this tool to find related emails before classification. "
        "Do not use this tool to modify emails or categories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "subject": {
                "type": "string"
            },
            "thread_id": {
                "type": "string"
            }
        },
        "required": ["subject", "thread_id"],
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
                        "date": {"type": "string"}
                    },
                    "required": ["id", "sender", "subject", "date"]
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
        "Use this tool before classification or to check "
        "the current state after a failed category update. "
        "Do not use this tool to modify categories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "parent_id": {
                "type": ["string", "null"]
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
                        "parent_id": {"type": ["string", "null"]}
                    },
                    "required": ["id", "name", "parent_id"]
                }
            },
            "assignments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "message_id": {"type": "string"},
                        "category_id": {"type": ["string", "null"]},
                        "manual": {"type": "boolean"}
                    },
                    "required": ["message_id", "category_id", "manual"]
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
        "Do not use this tool to rename, delete or merge categories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["open_main", "propose_sub", "assign"]
            },
            "message_ids": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1
            },
            "name": {
                "type": ["string", "null"]
            },
            "target_id": {
                "type": ["string", "null"]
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
                "enum": ["done", "pending", "blocked"]
            },
            "reason": {
                "type": "string"
            }
        },
        "required": ["result", "reason"]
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



# MOCK STUB: Search emails
def search_emails(subject: str, thread_id: str) -> dict:
    # Temporary fixed result for agent integration
    return ok({
        "emails": [
            {
                "id": "e001",
                "sender": "courses@example.com",
                "subject": "מבני נתונים",
                "date": "2026-11-20"
            }
        ]
    })



# MOCK STUB: Read categories and assignments
def get_categories(parent_id=None) -> dict:
    # Temporary fixed result for agent integration
    return ok({
        "categories": [
            {
                "id": "c01",
                "name": "קורסים",
                "parent_id": None
            },
            {
                "id": "c02",
                "name": "מבני נתונים",
                "parent_id": "c01"
            }
        ],
        "assignments": [
            {
                "message_id": "e001",
                "category_id": "c02",
                "manual": False
            }
        ]
    })



# MOCK STUB: Update categories
def update_categories(
    action: str,
    message_ids: list[str],
    name: str | None,
    target_id: str | None
) -> dict:
    # No changes are performed by this temporary stub
    return ok({
        "result": "blocked",
        "reason": "MOCK STUB: Category updates are not implemented yet."
    })



# MOCK STUB: Central tool dispatcher
def run_tool(name, raw_args, state) -> dict:
    # Check that the arguments are a dictionary
    if not isinstance(raw_args, dict):
        return err(
            "invalid_input",
            "Tool arguments must be a dictionary."
        )

    # Dispatch the request to the selected tool
    try:
        if name == "search_emails":
            return search_emails(**raw_args)

        elif name == "get_categories":
            return get_categories(**raw_args)

        elif name == "update_categories":
            return update_categories(**raw_args)

        else:
            return err(
                "unknown_tool",
                "The requested tool does not exist."
            )

    except TypeError:
        return err(
            "invalid_input",
            "Invalid tool arguments."
        )


