"""Run state and per-user mailbox memory for MailTree.

Two kinds of state (lesson 3):
- RunState: short-term, one per message being processed (keyed by thread_id).
  Every change goes through apply_event(), which returns a NEW state.
- MailboxMemory: long-term, one per user (namespace = user_id), saved as
  data/runtime/<user_id>.json between runs.

user_id always comes from the session (CLI / test), never from the model.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------------------
# Limits (proposal v4, sections 2 and 9). Shared with tools.py / permissions.py.
# ---------------------------------------------------------------------------
MAX_STEPS_PER_MESSAGE = 10   # decisions per message
MAX_STEPS_PER_RUN = 150      # decisions per run (checked by agent.py)
MAX_RETRIES = 1              # one retry per tool call
MAX_MAINS = 6                # main categories, not counting "פרסומות"
MAX_SUBS_PER_MAIN = 3
OPEN_THRESHOLD = 3           # distinct messages needed to open / propose

# Fixed ids. "טרם סווגו" is not a category: it is the assignment value of a
# message that waits. A message assigned to a main category itself (not to a
# sub) is in that main's "ללא תת־קטגוריה".
UNCLASSIFIED = "unclassified"   # טרם סווגו
ADS_ID = "ads"                  # פרסומות (fixed, no subs)
ADS_NAME = "פרסומות"

RUNTIME_DIR = Path(__file__).resolve().parent.parent / "data" / "runtime"

UserId = Field(pattern=r"^user_[a-z0-9_]+$")  # safe as a file name


# ---------------------------------------------------------------------------
# Long-term memory models
# ---------------------------------------------------------------------------
class Category(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    parent_id: str | None = None  # None = main category


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: str = UNCLASSIFIED
    manual: bool = False  # set by the user -> changing it needs approval


class Proposal(BaseModel):
    """A write that waits for the user (sub-category or change of a manual choice)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)  # created by code, never by the model
    action: Literal["propose_sub", "change_manual"]
    message_ids: list[str] = Field(min_length=1)
    target_id: str            # parent main (propose_sub) / new category (change_manual)
    name: str | None = None   # sub name (propose_sub only)
    status: Literal["pending", "approved", "rejected"] = "pending"


def _default_categories() -> list[Category]:
    return [Category(id=ADS_ID, name=ADS_NAME, parent_id=None)]


class MailboxMemory(BaseModel):
    """Everything saved between runs for ONE user."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = UserId
    categories: list[Category] = Field(default_factory=_default_categories)
    assignments: dict[str, Assignment] = Field(default_factory=dict)  # message_id -> assignment
    proposals: list[Proposal] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_tree(self) -> "MailboxMemory":
        """Invariants of the tree. A last line of defence: authorize() is the gate."""
        by_id = {c.id: c for c in self.categories}
        if len(by_id) != len(self.categories):
            raise ValueError("duplicate category id")
        if ADS_ID not in by_id or by_id[ADS_ID].parent_id is not None:
            raise ValueError("fixed main category 'ads' is missing")

        mains = [c for c in self.categories if c.parent_id is None and c.id != ADS_ID]
        if len(mains) > MAX_MAINS:
            raise ValueError(f"more than {MAX_MAINS} main categories")

        for c in self.categories:
            if c.parent_id is None:
                continue
            parent = by_id.get(c.parent_id)
            if parent is None:
                raise ValueError(f"category {c.id}: unknown parent {c.parent_id}")
            if parent.parent_id is not None:
                raise ValueError(f"category {c.id}: only two levels allowed")
            if parent.id == ADS_ID:
                raise ValueError("'ads' cannot have sub-categories")

        for main in mains:
            subs = [c for c in self.categories if c.parent_id == main.id]
            if len(subs) > MAX_SUBS_PER_MAIN:
                raise ValueError(f"main {main.id}: more than {MAX_SUBS_PER_MAIN} subs")

        for msg_id, a in self.assignments.items():
            if a.category_id != UNCLASSIFIED and a.category_id not in by_id:
                raise ValueError(f"message {msg_id}: unknown category {a.category_id}")
        return self


# ---------------------------------------------------------------------------
# Persistence: one JSON file per user in data/runtime/ (gitignored)
# ---------------------------------------------------------------------------
def memory_path(user_id: str, base_dir: Path | str = RUNTIME_DIR) -> Path:
    MailboxMemory(user_id=user_id)  # validates the id before it becomes a path
    return Path(base_dir) / f"{user_id}.json"


def load_memory(user_id: str, base_dir: Path | str = RUNTIME_DIR) -> MailboxMemory:
    """Load this user's memory; a user with no file starts with an empty tree."""
    path = memory_path(user_id, base_dir)
    if not path.exists():
        return MailboxMemory(user_id=user_id)
    memory = MailboxMemory.model_validate_json(path.read_text(encoding="utf-8"))
    if memory.user_id != user_id:
        raise ValueError(f"{path.name} belongs to {memory.user_id}, not {user_id}")
    return memory


def save_memory(memory: MailboxMemory, base_dir: Path | str = RUNTIME_DIR) -> Path:
    """Write atomically (temp file + replace) so a crash never leaves half a file."""
    path = memory_path(memory.user_id, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(memory.model_dump(mode="json"), ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{memory.user_id}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return path


# ---------------------------------------------------------------------------
# Short-term run state
# ---------------------------------------------------------------------------
EventKind = Literal["decision", "tool_result", "retry", "proposal", "error"]


class RunState(BaseModel):
    """State of processing ONE message. Change it only via apply_event()."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    thread_id: str = Field(min_length=1)
    user_id: str = UserId
    message_id: str = Field(min_length=1)
    step: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)
    tool_results: list[dict[str, Any]] = Field(default_factory=list)
    pending_proposals: list[Proposal] = Field(default_factory=list)
    error: dict[str, Any] | None = None  # set -> the run for this message stops


def apply_event(state: RunState, kind: EventKind, content: dict[str, Any] | None = None) -> RunState:
    """Return a new RunState with one event applied. The old state is unchanged.

    kinds:
      decision    - the model made a decision; step += 1 (budget enforced here)
      tool_result - content = {"tool", "args", "result": {"status": ...}}
      retry       - a tool call is retried; at most MAX_RETRIES per call
      proposal    - content = Proposal fields; added to pending_proposals
      error       - content = {"type", "message"}; stops the run
    """
    content = dict(content or {})
    if state.error is not None:
        raise ValueError(f"run already stopped: {state.error.get('type')}")

    if kind == "decision":
        if state.step >= MAX_STEPS_PER_MESSAGE:
            return _stop(state, "budget_exhausted",
                         f"reached {MAX_STEPS_PER_MESSAGE} decisions for message {state.message_id}")
        return state.model_copy(update={"step": state.step + 1})

    if kind == "tool_result":
        result = content.get("result")
        if not isinstance(result, dict) or result.get("status") not in ("ok", "error"):
            raise ValueError("tool_result needs result = {'status': 'ok'|'error', ...}")
        update: dict[str, Any] = {"tool_results": [*state.tool_results, content]}
        if result["status"] == "ok":
            update["retries"] = 0  # next tool call gets its own retry
        return state.model_copy(update=update)

    if kind == "retry":
        if state.retries >= MAX_RETRIES:
            return _stop(state, "retry_exhausted",
                         f"tool failed again after {MAX_RETRIES} retry; no further attempts")
        return state.model_copy(update={"retries": state.retries + 1})

    if kind == "proposal":
        proposal = Proposal.model_validate(content)
        return state.model_copy(update={"pending_proposals": [*state.pending_proposals, proposal]})

    if kind == "error":
        if "type" not in content:
            raise ValueError("error event needs a 'type'")
        return state.model_copy(update={"error": content})

    raise ValueError(f"unknown event kind: {kind!r}")


def _stop(state: RunState, err_type: str, message: str) -> RunState:
    return state.model_copy(update={"error": {"type": err_type, "message": message}})
