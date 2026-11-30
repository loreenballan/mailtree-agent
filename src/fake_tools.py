"""MOCK / TEST DOUBLE: a fake update_categories with a simple permission gate.

Why it exists: the real write tool (update_categories + authorize() in
tools.py / permissions.py) is Hadeel's part and is not on main yet. This fake
lets us test the classification rules and the approvals flow of the agent
loop now. It is NOT the project's write tool and must not replace it:
when Hadeel's tool is merged, traces and the demo use the real run_tool.

What it does (rules from proposal v4, section 6, simplified):
  open_main   -> ALLOW if >= 3 distinct waiting messages, < 6 mains, new name
  propose_sub -> NEEDS_APPROVAL: saved as a pending proposal, sub NOT created
  assign      -> ALLOW; a message the user set manually -> NEEDS_APPROVAL
  otherwise   -> DENY -> error "permission_denied" with the reason
Reads go to the REAL read tools (run_tool) on the same memory directory.
Input is validated with Hadeel's UpdateCategoriesInput model.
Proposal ids here are simple counters (p001, ...) so traces are repeatable;
the real tool should create one-time ids.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src.state import (
    ADS_ID,
    MAX_MAINS,
    MAX_SUBS_PER_MAIN,
    OPEN_THRESHOLD,
    UNCLASSIFIED,
    Assignment,
    Category,
    MailboxMemory,
    Proposal,
    RunState,
    body_fingerprint,
    load_memory,
    save_memory,
)
from src.tools import EMAILS_PATH, UpdateCategoriesInput, err, ok, run_tool


def _mailbox(user_id: str, emails_path: Path) -> dict[str, dict[str, Any]]:
    emails = json.loads(Path(emails_path).read_text(encoding="utf-8"))
    return {e["id"]: e for e in emails if e["mailbox"] == user_id}


def _distinct(ids: list[str], mailbox: dict[str, dict[str, Any]]) -> int:
    """Number of different messages (an exact duplicate is not counted)."""
    return len({(mailbox[i]["subject"], body_fingerprint(mailbox[i]["body"])) for i in ids})


def _where(memory: MailboxMemory, mid: str) -> Assignment:
    return memory.assignments.get(mid, Assignment())


def fake_update_categories(args: dict[str, Any], state: RunState, base_dir: Path | str,
                           emails_path: Path | str = EMAILS_PATH) -> dict[str, Any]:
    """MOCK write tool. args are already validated. user_id comes from state."""
    memory = load_memory(state.user_id, base_dir)
    mailbox = _mailbox(state.user_id, Path(emails_path))
    action, ids = args["action"], list(dict.fromkeys(args["message_ids"]))
    name, target = args.get("name"), args.get("target_id")
    cats = {c.id: c for c in memory.categories}
    mains = [c for c in memory.categories if c.parent_id is None and c.id != ADS_ID]

    unknown = [i for i in ids if i not in mailbox]
    if unknown:
        return err("permission_denied", f"messages not in this mailbox: {unknown}")

    if action == "open_main":
        if any(c.name == name for c in mains):
            return err("permission_denied", f"main category {name!r} already exists")
        if len(mains) >= MAX_MAINS:
            return err("permission_denied", f"already {MAX_MAINS} main categories")
        if any(_where(memory, i).category_id != UNCLASSIFIED for i in ids):
            return err("permission_denied", "all messages must be in unclassified")
        if _distinct(ids, mailbox) < OPEN_THRESHOLD:
            return err("permission_denied", f"needs {OPEN_THRESHOLD} distinct messages")
        new_id = f"main{len(mains) + 1}"
        while new_id in cats:
            new_id += "x"
        memory.categories.append(Category(id=new_id, name=name, parent_id=None))
        for i in ids:
            memory.assignments[i] = Assignment(category_id=new_id)
        save_memory(MailboxMemory.model_validate(memory.model_dump()), base_dir)
        return ok({"result": "done", "proposal_id": None,
                   "reason": f"opened main {new_id} ({name}) with {len(ids)} messages"})

    if action == "propose_sub":
        parent = cats.get(target)
        if parent is None or parent.parent_id is not None or parent.id == ADS_ID:
            return err("permission_denied", f"{target!r} is not a main category that can have subs")
        if sum(1 for c in memory.categories if c.parent_id == target) >= MAX_SUBS_PER_MAIN:
            return err("permission_denied", f"main {target} already has {MAX_SUBS_PER_MAIN} subs")
        if any(_where(memory, i).category_id != target for i in ids):
            return err("permission_denied", f"all messages must be in {target} without a sub")
        if _distinct(ids, mailbox) < OPEN_THRESHOLD:
            return err("permission_denied", f"needs {OPEN_THRESHOLD} distinct messages")
        same = next((p for p in memory.proposals if p.status == "pending"
                     and p.action == "propose_sub" and p.target_id == target and p.name == name), None)
        if same:
            return ok({"result": "pending", "proposal_id": same.id,
                       "reason": "the same proposal already waits for approval"})
        pid = f"p{len(memory.proposals) + 1:03d}"
        memory.proposals.append(Proposal(id=pid, action="propose_sub", message_ids=ids,
                                         target_id=target, name=name))
        save_memory(memory, base_dir)
        return ok({"result": "pending", "proposal_id": pid,
                   "reason": "a new sub-category needs user approval"})

    # assign
    if target not in cats:
        return err("permission_denied", f"category {target!r} does not exist")
    locked = [i for i in ids if _where(memory, i).manual and _where(memory, i).category_id != target]
    for i in ids:
        if i not in locked:
            memory.assignments[i] = Assignment(category_id=target)
    if locked:
        pid = f"p{len(memory.proposals) + 1:03d}"
        memory.proposals.append(Proposal(id=pid, action="change_manual", message_ids=locked,
                                         target_id=target))
        save_memory(memory, base_dir)
        return ok({"result": "pending", "proposal_id": pid,
                   "reason": f"manual choice of {locked} needs user approval"})
    save_memory(memory, base_dir)
    return ok({"result": "done", "proposal_id": None,
               "reason": f"assigned {len(ids)} message(s) to {target}"})


def fake_approve(user_id: str, proposal_id: str, base_dir: Path | str) -> MailboxMemory:
    """MOCK user approval (the real one is in Hadeel's CLI). Only the user calls
    this; the model has no tool that reaches it."""
    memory = load_memory(user_id, base_dir)
    prop = next(p for p in memory.proposals if p.id == proposal_id and p.status == "pending")
    if prop.action == "propose_sub":
        sub_id = f"{prop.target_id}.s{sum(1 for c in memory.categories if c.parent_id == prop.target_id) + 1}"
        memory.categories.append(Category(id=sub_id, name=prop.name, parent_id=prop.target_id))
        target = sub_id
    else:
        target = prop.target_id
    for i in prop.message_ids:
        memory.assignments[i] = Assignment(category_id=target, manual=prop.action == "change_manual")
    prop.status = "approved"
    save_memory(MailboxMemory.model_validate(memory.model_dump()), base_dir)
    return memory


def make_runner(base_dir: Path | str, emails_path: Path | str = EMAILS_PATH):
    """Tool runner for the agent: real read tools + MOCK write tool, one memory dir."""
    def runner(name: str, raw_args: Any, state: RunState) -> dict[str, Any]:
        if name != "update_categories":
            return run_tool(name, raw_args, state, base_dir=base_dir)
        if not isinstance(raw_args, dict):
            return err("invalid_input", "Tool arguments must be a dictionary.")
        if "user_id" in raw_args:
            return err("invalid_input", "user_id must come from the session.")
        try:
            args = UpdateCategoriesInput.model_validate(raw_args).model_dump()
        except ValidationError as exc:
            return err("invalid_input", "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in exc.errors()))
        return fake_update_categories(args, state, base_dir, emails_path)
    return runner
