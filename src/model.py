"""Model side of the agent: the decision format and the model adapters.

Lesson 1 pattern: the model only PROPOSES a decision; agent.py validates it
and executes it. A model returns a plain dict (untrusted, like real model
output). agent.py turns it into a Decision with parse_decision() and rejects
anything that does not match.

Decision kinds:
  {"kind": "tool",    "name": "<tool>", "args": {...}}   -> call a tool
  {"kind": "final",   "answer": "..."}                   -> stop, message handled
  {"kind": "clarify", "question": "..."}                 -> stop, ask the user

Adapters:
  MockModel     - deterministic rules, no key, the default (Day 2).
  ScriptedModel - returns a fixed list of decisions; used by tests.
  Gemini        - real model adapter (TODO Loreen, 01.12).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Protocol, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from src.state import RunState


# ---------------------------------------------------------------------------
# Decision format (validated by agent.py, never trusted as-is)
# ---------------------------------------------------------------------------
class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["tool"]
    name: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)


class Final(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["final"]
    answer: str = Field(min_length=1)


class Clarify(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["clarify"]
    question: str = Field(min_length=1)


Decision = Annotated[Union[ToolCall, Final, Clarify], Field(discriminator="kind")]
_DECISION = TypeAdapter(Decision)


def parse_decision(raw: Any) -> ToolCall | Final | Clarify:
    """Validate a raw model decision. Raises pydantic.ValidationError if invalid."""
    return _DECISION.validate_python(raw)


# ---------------------------------------------------------------------------
# Model interface
# ---------------------------------------------------------------------------
class Model(Protocol):
    def decide(self, state: RunState, email: dict[str, Any]) -> dict[str, Any]:
        """Return the next decision for this message as a plain dict."""
        ...


def _called(state: RunState, tool: str) -> bool:
    return any(r.get("tool") == tool for r in state.tool_results)


class MockModel:
    """Deterministic stand-in for the real model (no key, no network).

    Same input -> same decisions, so runs and tests are repeatable.
    Current rules (Day 2, built on the tool stubs):
      1. read the tree           -> get_categories
      2. look for related emails -> search_emails(subject, thread_id)
      3. stop                    -> final (no write yet)
    TODO (Loreen, 30.11): add classification rules (assign / open_main /
    propose_sub) once Hadeel's real tools and authorize() are on main.
    """

    def decide(self, state: RunState, email: dict[str, Any]) -> dict[str, Any]:
        if not _called(state, "get_categories"):
            return {"kind": "tool", "name": "get_categories", "args": {}}
        if not _called(state, "search_emails"):
            return {
                "kind": "tool",
                "name": "search_emails",
                "args": {"subject": email["subject"], "thread_id": email["thread_id"]},
            }
        return {
            "kind": "final",
            "answer": f"{email['id']}: no change (mock model, classification not implemented yet)",
        }


class ScriptedModel:
    """Returns the given decisions one by one (lesson 5 'scripted mock').

    After the script ends it repeats the last decision, so a test can check
    that the step budget stops a model that never finishes.
    """

    def __init__(self, decisions: list[Any]):
        if not decisions:
            raise ValueError("ScriptedModel needs at least one decision")
        self.decisions = list(decisions)
        self.calls = 0

    def decide(self, state: RunState, email: dict[str, Any]) -> Any:
        decision = self.decisions[min(self.calls, len(self.decisions) - 1)]
        self.calls += 1
        return decision


def get_model(name: str = "mock") -> Model:
    """Pick the model adapter. Default is the mock (no key needed)."""
    if name == "mock":
        return MockModel()
    if name == "gemini":
        # TODO (Loreen, 01.12): Gemini adapter, key from Colab Secrets / env
        # GEMINI_API_KEY, temperature=0, tool contracts -> function declarations.
        raise NotImplementedError("Gemini adapter is not implemented yet; use 'mock'")
    raise ValueError(f"unknown model: {name!r}")
