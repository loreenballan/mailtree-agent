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
  MockModel     - deterministic classification rules, no key, the default.
  ScriptedModel - returns a fixed list of decisions; used by tests.
  GeminiModel   - real model adapter (src/gemini_model.py), needs a key.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from src.state import (
    ADS_ID,
    MAX_SUBS_PER_MAIN,
    OPEN_THRESHOLD,
    RUNTIME_DIR,
    UNCLASSIFIED,
    Context,
    RunState,
    body_fingerprint,
    build_context,
    history_before,
    load_memory,
)

EMAILS_PATH = Path(__file__).resolve().parent.parent / "data" / "emails.json"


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


# ---------------------------------------------------------------------------
# Context source: what a model reads (lesson 3, strategy "notes")
# ---------------------------------------------------------------------------
class NotesContext:
    """Builds the context of one model call with build_context(..., "notes").

    history = emails of the SAME mailbox that arrived before this one (by date);
    memory  = the user's saved tree, read from base_dir. user_id comes from the
    RunState (the session), never from the model.
    """

    def __init__(self, emails_path: Path | str = EMAILS_PATH,
                 base_dir: Path | str = RUNTIME_DIR, strategy: str = "notes"):
        self.emails_path = Path(emails_path)
        self.base_dir = base_dir
        self.strategy = strategy

    def __call__(self, state: RunState, email: dict[str, Any]) -> Context:
        emails = json.loads(self.emails_path.read_text(encoding="utf-8"))
        mine = [e for e in emails if e.get("mailbox") == state.user_id]
        if not any(e["id"] == email["id"] for e in mine):
            mine.append(email)  # an email that is not in the file (tests)
        memory = load_memory(state.user_id, self.base_dir)
        return build_context(state, email, memory, history_before(mine, email),
                             self.strategy)  # type: ignore[arg-type]


ContextSource = Callable[[RunState, dict[str, Any]], Context]


# ---------------------------------------------------------------------------
# MockModel: deterministic classification rules (MOCK, no key, no network)
# ---------------------------------------------------------------------------
# The topic of a message is found from its SUBJECT with fixed keyword lists.
# A real model reads the content; this keyword table is only the mock's
# stand-in for that, so runs and tests are repeatable.
MOCK_COURSES = ("מבני נתונים", "סוכני AI", "בסיסי נתונים", "תכנות מונחה עצמים")
COURSES_MAIN = "קורסים"
MOCK_TOPICS: dict[str, tuple[str, ...]] = {   # main category name -> subject keywords
    "מלגות": ("מלג",),
    "מזכירות": ("מזכירות", "מערכת השעות", "אישור לימודים", "טקס"),
}
MOCK_AD_WORDS = ("הנחה", "מבצע", "במחיר מיוחד", "לחודש", "לחשבון")

_NOTE = re.compile(
    r"^\[(?P<id>[^\]]+)\] (?P<date>\S+) \| thread (?P<thread>\S+) \| from (?P<sender>\S+) "
    r"\| subject: (?P<subject>.*) \| category: (?P<category>\S+) \| body#(?P<fp>[0-9a-f]+)$")


class Topic(BaseModel):
    kind: Literal["topic", "ad", "none", "ambiguous"]
    main: str | None = None        # main category name
    sub: str | None = None         # sub-category name (courses only)
    keywords: list[str] = Field(default_factory=list)  # what the mock searches with
    candidates: list[str] = Field(default_factory=list)  # for "ambiguous"


def mock_topic(subject: str) -> Topic:
    """MOCK topic detection from the subject only (deterministic)."""
    if any(w in subject for w in MOCK_AD_WORDS):
        return Topic(kind="ad")
    found: list[tuple[str, str | None, list[str]]] = []
    course = next((c for c in MOCK_COURSES if c in subject), None)
    if course:
        found.append((COURSES_MAIN, course, [course]))
    for main, words in MOCK_TOPICS.items():
        if any(w in subject for w in words):
            found.append((main, None, list(words)))
    if not found:
        return Topic(kind="none")
    if len(found) > 1:
        return Topic(kind="ambiguous", candidates=[f[0] for f in found])
    main, sub, words = found[0]
    return Topic(kind="topic", main=main, sub=sub, keywords=words)


def user_reply(results: list[dict[str, Any]]) -> str | None:
    """The user's latest answer to a clarification, if there is one.

    The graph's ask_user node records the answer like a tool result
    ({"tool": "ask_user", "result": {"status": "ok", "data": {"answer": ...}}}),
    so every model adapter sees it in its context.
    """
    for r in reversed(results):
        if r.get("tool") == "ask_user" and r["result"].get("status") == "ok":
            return str((r["result"].get("data") or {}).get("answer", ""))
    return None


def resolve_reply(subject: str, reply: str) -> Topic | None:
    """MOCK: turn the user's answer into one topic of an ambiguous subject.

    The answer must name exactly one candidate main category; otherwise None
    (the message then stays in unclassified, no change made).
    """
    topic = mock_topic(subject)
    if topic.kind != "ambiguous":
        return None
    named = [c for c in topic.candidates if c in reply]
    if len(named) != 1:
        return None
    main = named[0]
    if main == COURSES_MAIN:
        course = next(c for c in MOCK_COURSES if c in subject)
        return Topic(kind="topic", main=main, sub=course, keywords=[course])
    return Topic(kind="topic", main=main, keywords=list(MOCK_TOPICS[main]))


def _final(text: str) -> dict[str, Any]:
    return {"kind": "final", "answer": text}


def _write(action: str, message_ids: list[str], *, name: str | None = None,
           target_id: str | None = None) -> dict[str, Any]:
    return {"kind": "tool", "name": "update_categories",
            "args": {"action": action, "message_ids": message_ids,
                     "name": name, "target_id": target_id}}


class MockModel:
    """Deterministic stand-in for the real model (no key, no network).

    It reads the same things a real model reads: the "notes" context
    (earlier emails as one-line notes with a body fingerprint) and the tool
    results of this run. Same input -> same decisions.

    Rules, in order (after reading the tree with get_categories):
      1. no topic (e.g. "see attached file")  -> final, stays unclassified
      2. two main categories fit              -> clarify, no write; after the
                                                 user's reply (graph only) the
                                                 named category is used, else final
      3. ad (by subject words)                -> assign to "ads"
      4. an earlier message of the thread is already in a category
                                              -> assign to the same category
         (a manual choice of the user is followed, never changed)
      5. exact duplicate of an earlier message (same subject + body#) -> not
         counted, final, waits
      6. search_emails(subject=<keyword>), one call per keyword of the topic,
         for related earlier messages (only messages already in the notes count)
         - no main for the topic: >= 3 distinct waiting messages -> open_main,
           else final "waits (k/3)"
         - main exists, sub exists          -> assign to the sub
         - main exists, no sub              -> assign to the main ("no sub")
           and, if >= 3 distinct messages of one course are there and the main
           has < 3 subs, propose_sub (the gate returns pending + proposal_id)
    After a write: done -> continue (re-read the tree after open_main);
    pending -> final "waits for approval"; error / blocked -> final, no change.
    """

    def __init__(self, context_source: ContextSource | None = None, *,
                 base_dir: Path | str = RUNTIME_DIR):
        self.context_source = context_source or NotesContext(base_dir=base_dir)

    def decide(self, state: RunState, email: dict[str, Any]) -> dict[str, Any]:
        mid = email["id"]
        results = state.tool_results
        trees = [i for i, r in enumerate(results) if r.get("tool") == "get_categories"]
        if not trees:
            return {"kind": "tool", "name": "get_categories", "args": {}}
        tree_res = results[trees[-1]]["result"]
        if tree_res["status"] != "ok":
            return _final(f"{mid}: could not read the category tree "
                          f"({tree_res['error']['type']}); no change made")

        # What happened to the last write?
        last = results[-1]
        if last.get("tool") == "update_categories":
            res, action = last["result"], (last.get("args") or {}).get("action")
            if res["status"] == "error":
                return _final(f"{mid}: {action} not done ({res['error']['type']}: "
                              f"{res['error']['message']}); no change made")
            data = res.get("data") or {}
            if data.get("result") == "pending":
                return _final(f"{mid}: {action} waits for user approval "
                              f"(proposal {data.get('proposal_id')})")
            if data.get("result") != "done":
                return _final(f"{mid}: {action} blocked ({data.get('reason')}); no change made")
            if action == "open_main":
                return {"kind": "tool", "name": "get_categories", "args": {}}

        tree = tree_res["data"]
        cats = {c["id"]: c for c in tree.get("categories", [])}
        where = {a["message_id"]: a["category_id"] for a in tree.get("assignments", [])}
        manual = {a["message_id"] for a in tree.get("assignments", []) if a.get("manual")}
        for r in results[trees[-1] + 1:]:  # writes done after the tree was read
            args = r.get("args") or {}
            if r.get("tool") == "update_categories" and args.get("action") == "assign":
                for m in args.get("message_ids", []):
                    where[m] = args["target_id"]
        current = where.get(mid, UNCLASSIFIED)

        topic = mock_topic(email["subject"])
        if topic.kind == "none":
            return _final(f"{mid}: no topic found (missing information); "
                          f"stays in unclassified")
        if topic.kind == "ambiguous":
            reply = user_reply(results)
            if reply is None:
                return {"kind": "clarify",
                        "question": f"{mid} fits {' and '.join(topic.candidates)} equally. "
                                    f"Which category should it go to?"}
            chosen = resolve_reply(email["subject"], reply)
            if chosen is None:
                return _final(f"{mid}: the reply names none of "
                              f"{', '.join(topic.candidates)}; stays in unclassified")
            topic = chosen   # the user's choice; the normal rules go on with it
        if topic.kind == "ad":
            if current == ADS_ID:
                return _final(f"{mid}: assigned to {ADS_ID}")
            return _write("assign", [mid], target_id=ADS_ID)

        # Context: earlier emails (notes) + fingerprint of the current body
        ctx = self.context_source(state, email)
        notes = {}
        for part in ctx.parts:
            if part.kind == "history":
                m = _NOTE.match(part.text)
                if m:
                    notes[m["id"]] = m.groupdict()
        my_fp = body_fingerprint(email["body"])

        # Rule 4: same thread as an earlier, already classified message
        mates = [n for n in notes.values()
                 if n["thread"] == email["thread_id"] and where.get(n["id"], UNCLASSIFIED) != UNCLASSIFIED]
        if mates:
            mate = mates[-1]
            target = where[mate["id"]]
            if current == target:
                return _final(f"{mid}: assigned to {target} (same thread as {mate['id']})")
            return _write("assign", [mid], target_id=target)

        # Rule 5: exact duplicate
        dup = next((n["id"] for n in notes.values()
                    if n["subject"] == email["subject"] and n["fp"] == my_fp), None)
        if dup and current == UNCLASSIFIED:
            return _final(f"{mid}: duplicate of {dup}; not counted, stays in unclassified")

        # Rule 6: related earlier messages through search_emails
        searched = {(r.get("args") or {}).get("subject"): r["result"] for r in results
                    if r.get("tool") == "search_emails"}
        for word in topic.keywords:   # one search per keyword of the topic
            if word not in searched:
                return {"kind": "tool", "name": "search_emails", "args": {"subject": word}}
        found = [r for word in topic.keywords
                 for r in (searched[word].get("data") or {}).get("emails", [])]
        related, seen = [], {(email["subject"], my_fp)}
        for r in found:   # only messages that already arrived, distinct, same topic
            n = notes.get(r["id"])
            if n is None or (n["subject"], n["fp"]) in seen:
                continue
            t = mock_topic(r["subject"])
            if t.kind == "topic" and t.main == topic.main and t.sub == topic.sub:
                seen.add((n["subject"], n["fp"]))
                related.append(r["id"])
        group = [mid, *related]
        waiting = sorted(m for m in group if where.get(m, UNCLASSIFIED) == UNCLASSIFIED)

        main_id = next((c["id"] for c in cats.values()
                        if c["parent_id"] is None and c["name"] == topic.main), None)
        if main_id is None:
            if len(waiting) >= OPEN_THRESHOLD:
                return _write("open_main", waiting, name=topic.main)
            return _final(f"{mid}: topic {topic.sub or topic.main} has {len(waiting)}/"
                          f"{OPEN_THRESHOLD} distinct messages; stays in unclassified")

        sub_id = next((c["id"] for c in cats.values()
                       if c["parent_id"] == main_id and c["name"] == topic.sub), None)
        target = sub_id or main_id
        if waiting:
            return _write("assign", waiting, target_id=target)
        if sub_id:
            return _final(f"{mid}: assigned to {cats[sub_id]['name']} ({sub_id})")

        in_main = sorted(m for m in group if where.get(m) == main_id)
        subs = [c for c in cats.values() if c["parent_id"] == main_id]
        if topic.sub and len(in_main) >= OPEN_THRESHOLD and len(subs) < MAX_SUBS_PER_MAIN:
            return _write("propose_sub", in_main, name=topic.sub, target_id=main_id)
        return _final(f"{mid}: assigned to {topic.main} ({main_id}), no sub-category")


class ScriptedModel:
    """Returns the given decisions one by one (lesson 5 'scripted mock').

    After the script ends it repeats the last decision, so a test can check
    that the step budget stops a model that never finishes.

    A decision may also be a function (state, email) -> decision, for a value
    that only a tool result can give, e.g. the event_id that check_timeline
    returns (ids are created by code, never written into the script).
    """

    def __init__(self, decisions: list[Any]):
        if not decisions:
            raise ValueError("ScriptedModel needs at least one decision")
        self.decisions = list(decisions)
        self.calls = 0

    def decide(self, state: RunState, email: dict[str, Any]) -> Any:
        decision = self.decisions[min(self.calls, len(self.decisions) - 1)]
        self.calls += 1
        return decision(state, email) if callable(decision) else decision


def get_model(name: str = "mock", *, base_dir: Path | str = RUNTIME_DIR) -> Model:
    """Pick the model adapter. Default is the mock (no key needed).
    "gemini" needs GEMINI_API_KEY (env / Colab Secrets)."""
    if name == "mock":
        return MockModel(base_dir=base_dir)
    if name == "gemini":
        from src.gemini_model import GeminiModel  # imported only when used
        return GeminiModel(base_dir=base_dir)
    raise ValueError(f"unknown model: {name!r}")
