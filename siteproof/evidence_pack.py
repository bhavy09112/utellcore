"""Goods Receipt / L2 SAT Evidence Pack: a pure function over the Engine's record store and evidence ledger.

Used by the MCP tool `export_evidence_pack` and by the Field Companion's `/api/asset/{tag}/evidence-pack`. It holds ONLY what the
ledger and the record store hold. A missing fact is listed in `unknowns` and shown as `unknown`; nothing is estimated or filled in.
"""
from __future__ import annotations

import json
from typing import Any

from .schemas import EvidencePack, EvidencePackResult

LOC_KINDS = ("ASSET_RECEIVED", "ASSET_OBSERVED", "ASSET_MOVED_REPORTED")
SCHEMA_ID = "siteproof.evidence_pack/1"


def _ledger_cite(seq: int) -> dict:
    return {"source_type": "LEDGER", "id": "ledger", "ref": f"event #{seq}"}


def build_pack(store, ledger, q: dict) -> dict:
    """q = the query_asset result (as a dict) for a KNOWN asset. Returns the pack as a plain JSON-able dict."""
    tag = q["subject"]["tag"]
    a = store.assets[tag]
    serial = a.get("serial") or None
    po_id = a.get("po_id") or None
    pl_no = int(a["po_line"]) if str(a.get("po_line") or "").strip().isdigit() else None
    po = store.pos.get(po_id) if po_id else None
    ln = store.po_line.get((po_id, pl_no)) if po_id and pl_no else None
    receipts: list[dict] = []
    if po_id and pl_no:
        for r in store.prior_receipts:
            if r["po_id"] == po_id and r["po_line"] == pl_no:
                receipts.append({"receipt_id": r["receipt_id"], "qty": r["qty"], "serials": r["serials"], "zone_id": r.get("zone_id"), "status": "ACCEPTED",
                                 "source": r.get("source") or f"signed gate receipt (slip {r.get('slip_no')})"})
        for r in ledger.receipts_for(po_id, pl_no):
            if not any(x["receipt_id"] == r["receipt_id"] for x in receipts):
                receipts.append({**r, "source": "ledger receiving table"})
    received = ledger.received_qty(po_id, pl_no) if po_id and pl_no else None
    fr = store.fat.get(serial or "")
    binds = ledger.tag_bindings_for(tag, serial)
    own = ledger.events_for(tag, 1000)
    have = {e["seq"] for e in own}
    bound = [e for e in (ledger.event(b["event_seq"]) for b in binds if b.get("event_seq")) if e and e["seq"] not in have]
    events = sorted(own + bound, key=lambda e: e["seq"])        # the asset's own events + the TAG_BOUND events of its gate tags
    history = [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "zone_id": e["payload"].get("zone_id"), "grade": e["payload"].get("grade"),
                "observed_at": e["payload"].get("observed_at"), "reported_only": bool(e["payload"].get("reported_only")), "source": e["payload"].get("source")}
               for e in events if e["kind"] in LOC_KINDS]
    handoffs = []
    for h in ledger.list_handoffs():
        if h["subject"] == tag:
            handoffs.append({**{k: h[k] for k in ("handoff_id", "created", "tool", "request_id", "severity", "reason", "owner_role", "status", "subject")},
                             "resolution": json.loads(h["resolution"]) if h["resolution"] else None})
    unknowns = list(q.get("unknowns") or [])
    if not po or not ln:
        unknowns.append("PO line: the asset has no resolvable PO line in the records")
    if fr is None:
        unknowns.append(f"FAT status: no register entry for serial {serial or '(no serial on record)'}")
    if not any(e["kind"] == "ASSET_RECEIVED" for e in events):
        unknowns.append("goods receipt: no ASSET_RECEIVED event for this asset in the ledger")
    if not history:
        unknowns.append("location: no custody event (receipt, sighting or reported move) for this asset")
    if not binds:
        unknowns.append("gate tag: no gate tag (TAG:SP-xxxx) is bound to this asset")
    if not any(e["kind"] == "INSTALL_CHECK" for e in events):
        unknowns.append("install check: no INSTALL_CHECK event attributed to this asset")
    unknowns.append("handoffs are attributed to an asset only when the handoff subject equals the asset tag; handoffs without a subject are not listed here")
    events_out = [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "actor": e["actor"], "subject": e["subject"], "hash": e["hash"], "prev_hash": e["prev_hash"],
                   "payload": e["payload"], "citation": _ledger_cite(e["seq"]), "citations": [_ledger_cite(e["seq"])]} for e in events]
    return {
        "schema": SCHEMA_ID, "title": "Goods Receipt / L2 SAT Evidence Pack", "synthetic": True,
        "project": {"project_id": store.project.get("project_id"), "name": store.project.get("name")}, "record_as_of": q.get("record_as_of"),
        "identity": {"tag": tag, "model": a.get("model"), "serial": serial, "vendor": (po or {}).get("vendor"), "approved_zone": a.get("zone_id"),
                     "grid": a.get("grid"), "submittal": q["subject"].get("submittal"), "install_task": a.get("install_task_id") or None, "po": q["subject"].get("po")},
        "purchase_order": {"po_id": po_id, "po_line": pl_no, "vendor": (po or {}).get("vendor"), "sku": (ln or {}).get("sku"), "ordered": (ln or {}).get("qty_ordered"),
                           "received_to_date": received, "remaining": (ln["qty_ordered"] - received) if ln and received is not None else None,
                           "promised_date": (ln or {}).get("promised_date"), "receipts": receipts},
        "fat": {"known": fr is not None, "status": (fr or {}).get("status"), "open_punch": (fr or {}).get("open_punch") or [], "record": fr},
        "location": {"approved_zone": a.get("zone_id"), "last_seen": history[-1] if history else None, "history": history},
        "readiness": {"readiness": q["readiness"], "verdict": q["verdict"], "summary": q["summary"], "request_id": q["request_id"],
                      "checks": [{k: c.get(k) for k in ("check_id", "category", "status", "expected", "observed", "explanation", "evidence_grade", "citations")} for c in q["checks"]]},
        "handoffs": handoffs, "tag_bindings": binds, "events": events_out,
        "chain": {"verified": ledger.verify_chain(), "events_total": ledger.count(), "asset_events": len(events), "head_hash": ledger.head_hash()},
        "unknowns": unknowns,
        "not_held": ["Photographs: only redacted in-memory working copies exist during a check; no image is stored by SiteProof.",
                     "Signatures or sign-offs: the receipt is a DRAFT pending clerk approval; no signature is held.",
                     "L2 SAT test results (readings, witness sign-off): SiteProof holds receipt, location and install-readiness evidence only."]}


# ---------------------------------------------------------------------------------------------- markdown rendering
def _cell(v: Any) -> str:
    if v is None or v == "":
        return "unknown"
    if isinstance(v, (dict, list)):
        v = json.dumps(v, sort_keys=True, default=str)
    return str(v).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    if not rows:
        return ["_none on record_", ""]
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out + [""]


def pack_markdown(p: dict) -> str:
    i, po, fat, loc, ch = p["identity"], p["purchase_order"], p["fat"], p["location"], p["chain"]
    L: list[str] = [f"# {p['title']}: {i['tag']}", "",
                    f"SYNTHETIC DATA. Project {_cell(p['project'].get('project_id'))} ({_cell(p['project'].get('name'))}), record as of {_cell(p['record_as_of'])}.",
                    "Only what the SiteProof ledger and record store hold is listed. Anything else is shown as `unknown`.", "",
                    "## 1. Identity", ""]
    L += _table(["field", "value"], [[k, i.get(k)] for k in ("tag", "model", "serial", "vendor", "approved_zone", "grid", "submittal", "install_task", "po")])
    L += ["## 2. Purchase order line and cumulative receipts", ""]
    L += _table(["field", "value"], [[k, po.get(k)] for k in ("po_id", "po_line", "vendor", "sku", "ordered", "received_to_date", "remaining", "promised_date")])
    L += ["Receipts on this PO line (seeded history and live commits):", ""]
    L += _table(["receipt_id", "qty", "serials", "zone", "status", "source"], [[r.get("receipt_id"), r.get("qty"), ", ".join(r.get("serials") or []), r.get("zone_id"), r.get("status"), r.get("source")] for r in po["receipts"]])
    L += ["## 3. FAT status for this serial", ""]
    L += _table(["field", "value"], [["serial", i.get("serial")], ["fat_status", fat.get("status")], ["open_punch", "; ".join(f"{x.get('punch_id')} {x.get('text')}" for x in fat.get("open_punch") or []) or ("none" if fat.get("known") else None)]])
    L += ["## 4. Location history (with evidence grades)", ""]
    L += [f"Approved zone: {_cell(loc['approved_zone'])}. Last seen: {_cell((loc['last_seen'] or {}).get('zone_id'))} (grade {_cell((loc['last_seen'] or {}).get('grade'))}).", ""]
    L += _table(["seq", "ts", "kind", "zone", "grade", "reported_only", "source"], [[e["seq"], e["ts"], e["kind"], e.get("zone_id"), e.get("grade"), e.get("reported_only"), e.get("source")] for e in loc["history"]])
    L += ["## 5. Readiness and checks (query_asset)", "", f"Readiness: **{p['readiness']['readiness']}**; verdict {p['readiness']['verdict']}. {p['readiness']['summary']}", ""]
    L += _table(["check", "status", "grade", "observed", "citations"], [[c["check_id"], c["status"], c["evidence_grade"], c.get("observed"), "; ".join(f"{x['source_type']}:{x['id']} {x['ref']}" for x in c.get("citations", []))] for c in p["readiness"]["checks"]])
    L += ["## 6. Human handoffs and resolutions", ""]
    L += _table(["handoff", "created", "severity", "reason", "status", "resolution"], [[h["handoff_id"], h["created"], h["severity"], h["reason"], h["status"], h.get("resolution")] for h in p["handoffs"]])
    L += ["## 7. Gate tag bindings", ""]
    L += _table(["tag", "po", "line", "asset", "serial", "event_seq", "ts"], [[b.get("tag_id"), b.get("po_id"), b.get("po_line"), b.get("asset_tag"), b.get("serial"), b.get("event_seq"), b.get("ts")] for b in p["tag_bindings"]])
    L += ["## 8. Ledger events for this asset", ""]
    L += _table(["seq", "ts", "kind", "subject", "actor", "hash", "citation", "payload"], [[e["seq"], e["ts"], e["kind"], e.get("subject"), e["actor"], e["hash"], f"{e['citation']['source_type']} {e['citation']['ref']}", e["payload"]] for e in p["events"]])
    L += ["## 9. Chain verification", "", f"Hash chain verified: **{ch['verified']}** ({ch['events_total']} events in the ledger, {ch['asset_events']} for this asset). Head hash: `{_cell(ch['head_hash'])}`.", "",
          "## 10. Unknowns (explicit)", ""] + [f"- {u}" for u in p["unknowns"]] + ["", "## 11. Not held by SiteProof", ""] + [f"- {u}" for u in p["not_held"]] + [""]
    return "\n".join(L)


def export(eng, asset_tag: str, fmt: str = "json") -> EvidencePackResult:
    """MCP entry point: resolve the asset through query_asset (tag, alias or serial), build the pack, validate it against the output model."""
    if fmt not in ("json", "markdown"):
        raise ValueError("format must be 'json' or 'markdown'")
    q = eng.query_asset(asset_tag).model_dump(mode="json")
    tag = (q.get("subject") or {}).get("tag")
    if not tag or tag not in eng.store.assets:
        raise ValueError(f"{asset_tag!r} is not a known asset tag or serial (query_asset verdict {q.get('verdict')}: {q.get('summary')})")
    pack = build_pack(eng.store, eng.ledger, q)
    model = EvidencePack.model_validate(pack)
    return EvidencePackResult(asset_tag=tag, format=fmt, pack=model if fmt == "json" else None, markdown=pack_markdown(pack) if fmt == "markdown" else None,
                              chain_verified=pack["chain"]["verified"], event_count=len(pack["events"]), unknown_count=len(pack["unknowns"]))
