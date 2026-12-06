"""query_asset: 'Where is it, what is around it, and is it ready?' - an *ignorance-aware* answer.
Every fact carries its age and grade; stale or missing facts are listed as unknowns instead of being papered over."""
from __future__ import annotations

import time

from .engine import Engine, composite, parse_when
from .install import _task_prereq
from .schemas import (Action, CheckResult, Citation, ConfidenceBreakdown, NextObservation, Privacy, QueryResult)
from .util import alnum_key


def _age_h(store, when_iso: str | None) -> float | None:
    w = parse_when((when_iso or "")[:25]) if when_iso else None
    return None if w is None else max(0.0, (store.as_of.replace(tzinfo=None) - w.replace(tzinfo=None)).total_seconds() / 3600)


def run(eng: Engine, query: str) -> QueryResult:
    t0 = time.perf_counter()
    store, ledger, ctx = eng.store, eng.ledger, {}
    q = (query or "").strip()
    k = alnum_key(q)
    tag = store.alias_to_tag.get(k) or store.serial_to_tag.get(q)
    if tag:
        return _asset(eng, tag, t0, ctx)
    zid = store.zone_alias.get(k)
    if zid:
        return _zone(eng, zid, t0, ctx)
    po = next((p for p in store.pos if alnum_key(p) == k or p.endswith(q[-4:]) and len(q) >= 4 and q[-4:].isdigit()), None)
    if po:
        return _po(eng, po, t0, ctx)
    out = QueryResult(request_id=eng.request_id("query_asset"), tool="query_asset", verdict="NEEDS_HUMAN_REVIEW", summary=f"NEEDS_HUMAN_REVIEW: '{q}' matches no asset tag, serial, PO or zone on record. Not guessing.",
                      confidence=ConfidenceBreakdown(overall=0.0, observation=0.0, linking=0.0, corroboration=0.0, human_handoff_required=True, handoff_reason="UNLISTED_QUERY"), privacy=Privacy())
    return eng.finish(out, ctx, t0, [], {})


def _asset(eng, tag, t0, ctx) -> QueryResult:
    store, ledger = eng.store, eng.ledger
    a = store.assets[tag]
    cur = store.current_rev(a["submittal_id"])
    pl_no = int(a["po_line"]) if str(a.get("po_line") or "").strip().isdigit() else None
    po_line = store.po_line.get((a["po_id"], pl_no)) or {"promised_date": None, "qty_ordered": None}   # imported asset may lack a PO link
    checks, unknowns, nobs, actions = [], [], [], []
    custody = [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "actor": e["actor"], **{k: v for k, v in e["payload"].items() if k in ("zone_id", "grade", "observed_at", "source", "serial", "verdict", "reported_only")}}
               for e in ledger.events_for(tag, 30)]
    loc = ledger.last_location(tag)
    approved = a["zone_id"]
    # --- received? where? how old is the fact?
    if loc is None:
        checks.append(CheckResult(check_id="CHK-ON_SITE", category="ON_SITE", status="FAIL", expected="received on site", observed="no receipt or sighting on record",
                                  explanation=f"Not yet received: PO {a['po_id']} line {a['po_line']} promised {po_line['promised_date']}; {ledger.received_qty(a['po_id'], pl_no) if pl_no else 0} of {po_line['qty_ordered']} received so far.",
                                  evidence_grade="C", confidence=0.9, citations=[*([store.cite_po(a["po_id"], pl_no)] if a.get("po_id") and pl_no else []), Citation(source_type="LEDGER", id="ledger", ref="no custody events")]))
    else:
        p = loc["payload"]
        z = p.get("zone_id")
        age = _age_h(store, p.get("observed_at") or loc["ts"])
        kind = store.zones.get(z, {}).get("kind", "?")
        half = store.project["evidence_half_life_hours"]["laydown_location" if kind in ("laydown", "staging", "gate") else "installed_location"]
        stale = age is None or age > half or z is None      # a receipt with no zone is not a location fact
        reported = bool(p.get("reported_only"))
        wrong = kind == "install" and z != approved
        status = "FAIL" if wrong else ("UNKNOWN" if (stale or reported) else "PASS")
        why = f"Last location: {z} (grade {p.get('grade')}, {'reported by voice, not observed' if reported else 'observed'}, {age:.0f} h old; this kind of fact goes stale after {half} h)." if age is not None else f"Last location {z}, age unknown."
        if wrong:
            why += f" That is an install zone different from the approved {approved}."
        elif reported:
            why += " A spoken report is not a sighting."
        elif stale:
            why += " Fact is stale: treat as unknown until re-observed."
        checks.append(CheckResult(check_id="CHK-LOCATION_FRESH", category="LOCATION", status=status, expected=f"in/near {approved} (grid {a['grid']}) with a fresh sighting", observed=z, explanation=why,
                                  evidence_grade=p.get("grade", "U") if not stale else "U", confidence=0.9 if status == "PASS" else 0.5,
                                  reason_code="WRONG_LOCATION" if wrong else ("REPORTED_NOT_OBSERVED" if reported else ("STALE_EVIDENCE" if stale else None)),
                                  citations=[c for c in [store.cite_zone(z) if z else None, store.cite_drawing(tag), Citation(source_type="LEDGER", id="ledger", ref=f"event #{loc['seq']}")] if c]))
        # storage environment: a moisture-sensitive unit whose last location is an uncovered zone
        zr = store.zones.get(z) or {}
        if z and zr.get("kind") in ("laydown", "staging", "gate") and zr.get("covered") is not True and store.needs_cover(a["po_id"], pl_no):
            sc = store.storage_class(a["po_id"], pl_no)
            observed = not (stale or reported)
            checks.append(CheckResult(check_id="CHK-STORAGE_ENVIRONMENT", category="STORAGE_ENVIRONMENT", status="FAIL" if observed else "UNKNOWN",
                                      expected=f"covered storage (PO storage_class {sc})", observed=f"{z} covered={zr.get('covered')} ({'observed' if observed else 'reported or stale'})",
                                      explanation=f"{tag} is moisture-sensitive (storage_class {sc}); its last {'observed' if observed else 'reported'} location {z} is not covered."
                                                  + ("" if observed else " Not a fact until re-observed, but check it now."),
                                      evidence_grade=p.get("grade", "U") if observed else "U", confidence=0.8 if observed else 0.5, reason_code="LAYDOWN_UNCOVERED_ZONE",
                                      citations=[store.cite_zone(z), store.cite_po(a["po_id"], pl_no), Citation(source_type="LEDGER", id="ledger", ref=f"event #{loc['seq']}")]))
            actions.append(Action(action_code="MOVE_TO_COVERED_ZONE", owner_role="YARD_LEAD", priority="IMMEDIATE" if observed else "HIGH", requires_human_approval=False,
                                  instruction=f"Check {tag} in {z}; if it is there, move it to a covered zone in crane reach.", payload={"tag": tag, "from_zone": z}))
        if status == "UNKNOWN":
            unknowns.append(f"current location of {tag}")
            nobs.append(NextObservation(request=f"Photograph {tag}'s nameplate with the room placard (or the yard bay sign) in frame today.", resolves=["CHK-LOCATION_FRESH"], why="The last location fact is stale or only spoken."))
    # --- FAT
    fr = store.fat.get(a["serial"])
    checks.append(CheckResult(check_id="CHK-FAT_RELEASE", category="FAT_RELEASE", status="UNKNOWN" if fr is None else {"SIGNED_RELEASED": "PASS", "CONDITIONAL_HOLD": "FAIL"}.get(fr["status"], "UNKNOWN"),
                              expected="SIGNED_RELEASED", observed=fr["status"] if fr else "no register entry",
                              explanation=("No FAT register entry: absence is not a release." if fr is None else f"FAT {fr['status']}" + (f": {'; '.join(p['punch_id'] + ' ' + p['text'] for p in fr['open_punch'])}" if fr["open_punch"] else "")),
                              evidence_grade="C", confidence=0.95, citations=[c for c in [store.cite_fat(a["serial"]) if fr else None, store.cite_schedule(tag)] if c]))
    if fr is None:
        unknowns.append(f"FAT release of S/N {a['serial']}")
    # --- prerequisites
    task = store.tasks.get(a["install_task_id"])
    if task:
        for pid in task.get("prerequisites", []):
            st, why, c = _task_prereq(store, pid)
            checks.append(CheckResult(check_id=f"CHK-PREREQ-{pid}", category="PREREQUISITES", status=st, expected="complete with fresh evidence", observed=why, explanation=why, evidence_grade="B" if st == "PASS" else "U", confidence=0.85, citations=[c] if c else []))
            if st == "UNKNOWN":
                unknowns.append(f"completion of {pid} ({store.tasks[pid]['name']})")
    fails = [c for c in checks if c.status == "FAIL"]
    unk = [c for c in checks if c.status == "UNKNOWN"]
    readiness = "NOT_READY" if fails else ("UNKNOWN" if unk else "READY")
    verdict = {"NOT_READY": "HOLD", "UNKNOWN": "NEEDS_HUMAN_REVIEW", "READY": "PROCEED"}[readiness]
    start = (task.get("start") or "unscheduled")[:16] if task else "n/a"
    summary = {"READY": f"{tag} is ready for {task['task_id']} ({start}): every precondition has fresh evidence.",
               "NOT_READY": f"{tag} is NOT ready for {task['task_id'] if task else 'install'} ({start}): " + "; ".join(c.explanation for c in fails)[:340],
               "UNKNOWN": f"{tag} readiness is UNKNOWN: {len(unk)} fact(s) lack fresh evidence ({', '.join(unknowns)[:200]}). I will not call it ready."}[readiness]
    pool = [a_ for a_ in store.assets.values() if a_["zone_id"] == approved]
    out = QueryResult(request_id=eng.request_id("query_asset"), tool="query_asset", verdict=verdict, summary=summary,
                      confidence=ConfidenceBreakdown(overall=composite(0.9, 1.0, 1.0 if not unk else 0.6), observation=0.9, linking=1.0, corroboration=1.0 if not unk else 0.6,
                                                     human_handoff_required=verdict != "PROCEED", handoff_reason=None if verdict == "PROCEED" else readiness),
                      checks=checks, next_best_observations=nobs, actions=actions, privacy=Privacy(),
                      subject={"tag": tag, "model": a["model"], "serial": a["serial"], "approved_zone": approved, "grid": a["grid"], "po": f"{a['po_id']} line {a['po_line']}", "submittal": f"{a['submittal_id']} {cur['rev']}" if cur else a["submittal_id"],
                               "install_task": task["task_id"] if task else None, "ordered": po_line["qty_ordered"], "received_to_date": ledger.received_qty(a["po_id"], pl_no) if pl_no else None},
                      custody=custody, readiness=readiness, unknowns=unknowns)
    return eng.finish(out, ctx, t0, ["rules:record-store"], {})


def _zone(eng, zid, t0, ctx) -> QueryResult:
    store, ledger = eng.store, eng.ledger
    z = store.zones[zid]
    here = ledger.zone_contents(zid)
    planned = [t for t in store.tasks.values() if t.get("zone_id") == zid and t.get("asset_tags")]
    approved_missing = [a["tag"] for a in store.assets.values() if a["zone_id"] == zid and a["tag"] not in {h["tag"] for h in here}]
    out = QueryResult(request_id=eng.request_id("query_asset"), tool="query_asset", verdict="PROCEED_WITH_NOTES",
                      summary=f"{zid} ({z['name']}): {len(here)} tracked asset(s) last seen here; {len(planned)} install task(s) planned; covered={z['covered']}, crane reach={z['crane_reach']}. Sightings are as old as their ledger entries.",
                      confidence=ConfidenceBreakdown(overall=0.8, observation=0.8, linking=1.0, corroboration=0.6, human_handoff_required=False), privacy=Privacy(),
                      checks=[CheckResult(check_id=f"CHK-HERE-{h['tag']}", category="CONTENTS", status="UNKNOWN" if (_age_h(store, h["ts"]) or 0) > store.project["evidence_half_life_hours"]["laydown_location"] else "PASS",
                                          observed=f"{h['tag']} last seen here via {h['kind']}", explanation=f"{_age_h(store, h['ts']) or 0:.0f} h since last sighting", evidence_grade=h.get("grade") or "U", confidence=0.7, citations=[store.cite_zone(zid)]) for h in here],
                      subject={"zone_id": zid, "name": z["name"], "approved_assets_not_seen_here": approved_missing[:20], "planned_tasks": [t["task_id"] for t in planned]}, zone_contents=here)
    return eng.finish(out, ctx, t0, ["rules:record-store"], {})


def _po(eng, po_id, t0, ctx) -> QueryResult:
    store, ledger = eng.store, eng.ledger
    po = store.pos[po_id]
    rows, checks = [], []
    for ln in po["lines"]:
        rec = ledger.received_qty(po_id, ln["line_no"])
        rows.append({"line": ln["line_no"], "sku": ln["sku"], "ordered": ln["qty_ordered"], "received": rec, "remaining": ln["qty_ordered"] - rec, "promised": ln["promised_date"]})
        checks.append(CheckResult(check_id=f"CHK-LINE{ln['line_no']}", category="PO_LEDGER", status="PASS" if rec >= ln["qty_ordered"] else "UNKNOWN", expected=str(ln["qty_ordered"]), observed=str(rec),
                                  explanation=f"{rec} of {ln['qty_ordered']} received (cumulative gate ledger); {max(0, ln['qty_ordered'] - rec)} outstanding, promised {ln['promised_date']}.", evidence_grade="B", confidence=0.9, citations=[store.cite_po(po_id, ln["line_no"])]))
    out = QueryResult(request_id=eng.request_id("query_asset"), tool="query_asset", verdict="PROCEED_WITH_NOTES", summary=f"{po_id} ({po['vendor']}): " + "; ".join(f"line {r['line']} {r['received']}/{r['ordered']}" for r in rows),
                      confidence=ConfidenceBreakdown(overall=0.9, observation=0.9, linking=1.0, corroboration=0.8, human_handoff_required=False), privacy=Privacy(), checks=checks, subject={"po_id": po_id, "vendor": po["vendor"], "lines": rows})
    return eng.finish(out, ctx, t0, ["rules:record-store"], {})
