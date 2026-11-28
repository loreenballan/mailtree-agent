
# Permission verdicts
ALLOW = "ALLOW"
NEEDS_APPROVAL = "NEEDS_APPROVAL"
DENY = "DENY"


# MOCK STUB: Check action permissions
def authorize(action, state) -> tuple[str, str]:
    # Deny all actions until permission rules are implemented
    return (
        DENY,
        "MOCK STUB: Permission rules are not implemented yet."
    )
