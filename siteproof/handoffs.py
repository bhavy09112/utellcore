"""Human-in-the-loop audit trail. Handoffs are opened by the tools; resolving one appends a NEW ledger event
(nothing is edited), so Amber can see who (by role) overrode, confirmed or asked for a re-shoot."""
from __future__ import annotations

import json

from .schemas import HandoffItem, HandoffList

ROLES = {"MEP_SUPERINTENDENT", "SUPERINTENDENT", "PROJECT_MANAGER", "PROCUREMENT_MANAGER", "COMMISSIONING_AUTHORITY", "SITE_RECEIVING_CLERK", "YARD_LEAD"}
DECISIONS = {"CONFIRM_VERDICT", "OVERRIDE", "RETAKE_REQUESTED", "DISMISS_FALSE_ALARM"}


def _item(r: dict) -> HandoffItem:
    return HandoffItem(handoff_id=r["handoff_id"], created=r["created"], tool=r["tool"], request_id=r["request_id"], severity=r["severity"], reason=r["reason"],
                       owner_role=r["owner_role"], status=r["status"], subject=r["subject"], resolution=json.loads(r["resolution"]) if r["resolution"] else None)


def list_run(eng, status, severity) -> HandoffList:
    rows = eng.ledger.list_handoffs(status, severity)
    return HandoffList(items=[_item(r) for r in rows], open_count=len(eng.ledger.list_handoffs("OPEN")), ledger_chain_ok=eng.ledger.verify_chain())


def resolve_run(eng, handoff_id, reviewer_role, decision, notes) -> HandoffItem:
    h = eng.ledger.get_handoff(handoff_id)
    if not h:
        raise ValueError(f"unknown handoff {handoff_id}")
    if h["status"] == "RESOLVED":
        raise ValueError(f"{handoff_id} already resolved")
    if reviewer_role not in ROLES:
        raise ValueError(f"reviewer_role must be a role in {sorted(ROLES)} (roles, never personal names)")
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {sorted(DECISIONS)}")
    if decision == "OVERRIDE" and len(notes.strip()) < 10:
        raise ValueError("an OVERRIDE needs a written reason (>= 10 characters) for the audit trail")
    res = {"reviewer_role": reviewer_role, "decision": decision, "notes": notes[:500]}
    seq = eng.ledger.append("HANDOFF_RESOLVED", h["subject"] or h["handoff_id"], {"handoff_id": handoff_id, **res, "original_reason": h["reason"], "request_id": h["request_id"]}, actor=reviewer_role)
    eng.ledger.resolve_handoff(handoff_id, {**res, "ledger_seq": seq})
    return _item(eng.ledger.get_handoff(handoff_id))
