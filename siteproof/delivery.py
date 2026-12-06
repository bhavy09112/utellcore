"""check_delivery: the gate moment. One slip photo + cargo photos -> a *signature with footnotes*.

Rather than one 'delivered' flag, every slip line carries its own state, reconciled against the cumulative
PO ledger (so phased deliveries are never false shortages) and against physical evidence (serial labels, clerk counts).
"""
from __future__ import annotations

import math
import re
import time

from rapidfuzz import fuzz

from .engine import T_HOLD, Engine, composite, quality_factor
from .forecast import replacement_eta
from .reads import level, to_int, trust, usable
from .schemas import (Action, CheckResult, Citation, ConfidenceBreakdown, DeliveryResult, LineState, NextObservation)
from .util import alnum_key, confusable_key, validate_synthetic_id

FAIL_STATES = {"OVER_PO", "SKU_NOT_ON_PO", "SKU_VARIANT_MISMATCH", "SERIAL_NOT_ON_RECORD", "DUPLICATE_SERIAL"}
NOTE_STATES = {"SHORT_VS_SLIP", "PARTIALLY_OBSERVED", "NOT_OBSERVED", "QUARANTINE_FAT", "WITHIN_TOLERANCE"}
ELECTRICAL = ("switchgear", "ups", "crah", "busway", "lug", "breaker")


def _po(store, slip, po_hint):
    rd = slip.po_number
    val = rd.value if rd else None
    if val and usable(rd):
        k = alnum_key(val)
        for pid in store.pos:
            if alnum_key(pid) == k:
                return pid, "slip", rd
        cands = [pid for pid in store.pos if confusable_key(pid) == confusable_key(val)]
        if len(cands) == 1:
            return cands[0], "slip(glyph-repaired)", rd
        return None, f"PO {val} is not on record", rd
    if po_hint:
        k = alnum_key(po_hint)
        for pid in store.pos:
            if alnum_key(pid) == k:
                return pid, "po_hint (slip PO unreadable)", rd
    return None, "PO number unreadable", rd


def _match_line(store, po_id, sku_read):
    po = store.pos[po_id]
    key = alnum_key(sku_read.value or "")
    for ln in po["lines"]:
        if alnum_key(ln["sku"]) == key:
            return ln, "EXACT", 1.0
    for ln in po["lines"]:
        if confusable_key(ln["sku"]) == confusable_key(sku_read.value or ""):
            return ln, "GLYPH", 0.85
    for ln in po["lines"]:      # same product code, different variant suffix (e.g. 415V/50Hz vs 480V/60Hz)
        if ln.get("model") and alnum_key(ln["model"]) in key and alnum_key(ln["sku"]) != key:
            return ln, "VARIANT", 0.9
    scored = sorted(((fuzz.ratio(alnum_key(ln["sku"]), key), ln) for ln in po["lines"]), key=lambda x: -x[0])
    score, best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    if score >= 80:      # margin = how clearly ONE PO line is the intended one (not how similar the strings are)
        return best, "VARIANT", round(min(1.0, 0.5 + (score - second) / 100), 2)
    return None, "NONE", 0.9      # a clean read that matches nothing is a confident non-match


def _zone(store, line_desc: str, model: str | None, weight_kg: float | None) -> tuple[str | None, str]:
    heavy = (weight_kg or 0) > 1000
    elec = any(w in line_desc.lower() for w in ELECTRICAL)
    need = [n for n, c in (("crane reach (unit > 1000 kg)", heavy), ("covered storage (moisture-sensitive electrical)", elec)) if c]
    for zid in [z for z, v in store.zones.items() if v.get("kind") in ("laydown", "staging")]:   # record order (Helios: YARD-B2, YARD-C1, STG-L1-E)
        z = store.zones[zid]
        if (not heavy or z["crane_reach"] is True) and (not elec or z["covered"] is True):   # unknown is never 'yes'
            return zid, "Requires " + (" and ".join(need) if need else "no special handling") + f"; {zid} ({z['name']}) satisfies it. Source: zones.json"
    return None, "No laydown zone satisfies: " + ", ".join(need)


def run(eng: Engine, slip_image, cargo_images, gate_id, driver_id, po_hint, manual_counts, damage_notes, commit) -> DeliveryResult:
    t0 = time.perf_counter()
    store, ledger, stages, ctx = eng.store, eng.ledger, {}, {}
    driver = validate_synthetic_id(driver_id, "driver")
    gate = gate_id or "GATE-1"
    if gate not in store.zones or store.zones[gate]["kind"] != "gate":
        raise ValueError(f"unknown gate_id {gate!r}; known gates: {[z for z, v in store.zones.items() if v['kind'] == 'gate']}")
    data, slip_id = eng.load_image(slip_image, ctx)
    t = time.perf_counter()
    slip = eng.perceive("slip")(data)
    cargos = []
    for ci in cargo_images:
        d, cid = eng.load_image(ci, ctx)
        co = eng.perceive("cargo")(d)
        co.image_id = cid
        cargos.append(co)
    stages["perception"] = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    qf = quality_factor(slip.quality.flags)
    checks: list[CheckResult] = []
    lines: list[LineState] = []
    actions: list[Action] = []
    nobs: list[NextObservation] = []
    counts = {str(k): int(v) for k, v in (manual_counts or {}).items()}

    po_id, po_src, po_read = _po(store, slip, po_hint)
    slip_cite = lambda sl, rd: Citation(source_type="PACKING_SLIP", id=slip_id, ref=f"line {sl}" + (f" bbox {[int(x) for x in rd.bbox]}" if rd is not None and getattr(rd, 'bbox', None) else ""))  # noqa: E731
    verdict, reason, summary = None, None, ""
    if po_id is None or not slip.lines:
        verdict, reason = "NEEDS_HUMAN_REVIEW", ("UNLISTED_PO" if (po_read is not None and po_read.value and usable(po_read) and not slip.quality.flags) else "SLIP_UNREADABLE")
        summary = (f"NEEDS_HUMAN_REVIEW ({reason}): {po_src}. The slip cannot be tied to a purchase order, so nothing is reconciled or guessed." if po_id is None
                   else "NEEDS_HUMAN_REVIEW (SLIP_UNREADABLE): no line items could be read from the delivery note.")
        checks.append(CheckResult(check_id="CHK-PO_MATCH", category="PO_MATCH", status="UNKNOWN", expected="a purchase order on record", observed=po_read.value if po_read else None,
                                  explanation=po_src, evidence_grade="U", citations=[Citation(source_type="PACKING_SLIP", id=slip_id, ref="header")]))
        nobs.append(NextObservation(request="Retake the delivery note flat and square-on in good light so the PO number and the line table are legible, or pass po_hint with the PO number.",
                                    resolves=["CHK-PO_MATCH"], why="Without a PO there is nothing to reconcile the truck against."))
        c_obs, c_link, c_corr = round(qf * (trust(po_read) if po_read else 0.0), 3), 0.0, 0.0
    else:
        po = store.pos[po_id]
        checks.append(CheckResult(check_id="CHK-PO_MATCH", category="PO_MATCH", status="PASS", expected=po_id, observed=po_read.value if po_read else po_hint,
                                  explanation=f"Slip tied to {po_id} ({po['vendor']}) via {po_src}.", evidence_grade="A" if po_read and level(po_read) == "EXACT2" else "B",
                                  confidence=trust(po_read) if po_read else 0.5, citations=[store.cite_po(po_id), slip_cite("header", po_read)]))
        all_labels = [(co, lb) for co in cargos for lb in co.labels]
        c_obs_parts, c_link_parts, corr_hits, corr_total = [trust(po_read) if po_read else 0.5], [], 0, 0
        vend = slip.vendor.value if slip.vendor and slip.vendor.value else None
        for sl in slip.lines:
            ls = LineState(slip_line=sl.slip_line, sku=sl.sku.value, slip_qty=to_int(sl.qty), state="UNREADABLE")
            lc = [slip_cite(sl.slip_line, sl.sku)]
            qty_ok = usable(sl.qty)
            qty_note = ""
            if not qty_ok and sl.serials:
                # engines disagree on the quantity digit, but the SAME row lists N serial numbers: an independent witness.
                # Accept N only if at least one engine read N (never invent a quantity).
                from .reads import engine_values
                cand = {to_int(v) for v in engine_values(sl.qty)}
                if len(sl.serials) in cand:
                    ls.slip_qty, qty_ok = len(sl.serials), True
                    qty_note = f"Quantity digit read differently by the two engines; resolved to {len(sl.serials)} by the number of serials listed on the same row. "
            if not usable(sl.sku) or ls.slip_qty is None or not qty_ok:
                ls.note = "SKU or quantity on the slip could not be read reliably."
                lines.append(ls)
                continue
            c_obs_parts.append(min(trust(sl.sku), trust(sl.qty) if usable(sl.qty) else 0.6))
            pol, how, margin = _match_line(store, po_id, sl.sku)
            c_link_parts.append(margin)
            if pol is None:
                other = store.sku_index.get(alnum_key(sl.sku.value))
                ls.state = "SKU_NOT_ON_PO"
                ls.note = f"SKU {sl.sku.value} is not on {po_id}" + (f" (it belongs to {other[0]} line {other[1]})" if other else "") + "."
                ls.citations = lc + [store.cite_po(po_id)]
                lines.append(ls)
                checks.append(CheckResult(check_id=f"CHK-LINE{sl.slip_line}-SKU", category="SKU", status="FAIL", expected="a SKU on the PO", observed=sl.sku.value, explanation=ls.note,
                                          evidence_grade=("A" if level(sl.sku) == "EXACT2" else "B"), confidence=trust(sl.sku), citations=ls.citations))
                continue
            ls.po_line, ls.po_ordered = pol["line_no"], pol["qty_ordered"]
            lc.append(store.cite_po(po_id, pol["line_no"]))
            if how == "VARIANT":
                ls.state = "SKU_VARIANT_MISMATCH"
                ls.note = f"Slip SKU {sl.sku.value} is a variant of PO line {pol['line_no']} SKU {pol['sku']}; the voltage/frequency variant ordered is not what is being delivered."
                ls.citations = lc
                lines.append(ls)
                checks.append(CheckResult(check_id=f"CHK-LINE{sl.slip_line}-SKU", category="SKU", status="FAIL", expected=pol["sku"], observed=sl.sku.value, explanation=ls.note,
                                          evidence_grade=("A" if level(sl.sku) == "EXACT2" else "B"), confidence=trust(sl.sku) * 0.9, citations=lc))
                continue
            checks.append(CheckResult(check_id=f"CHK-LINE{sl.slip_line}-SKU", category="SKU", status="PASS", expected=pol["sku"], observed=sl.sku.value,
                                      explanation=f"SKU matches PO line {pol['line_no']} ({how.lower()} match).", evidence_grade="A" if level(sl.sku) == "EXACT2" else "B",
                                      confidence=trust(sl.sku), citations=lc))
            # -------- physical evidence
            mylabels = [(co, lb) for co, lb in all_labels
                        if (lb.po_line.value and to_int(lb.po_line) == pol["line_no"] and (not lb.po.value or alnum_key(lb.po.value) == alnum_key(po_id)))
                        or (lb.sku.value and alnum_key(lb.sku.value) == alnum_key(pol["sku"]))]
            serial_slip = [s for s in sl.serials]
            seen_serials = []
            for co, lb in mylabels:
                if lb.serial.value and usable(lb.serial):
                    v = lb.serial.value
                    reg = next((s for s in store.by_serial if s == v), None) or next((s for s in store.by_serial if confusable_key(s) == confusable_key(v) and len(store.twins[confusable_key(s)]) == 1), None)
                    if (reg or v) not in seen_serials:
                        seen_serials.append(reg or v)
                    lc.append(Citation(source_type="SITE_PHOTO", id=co.image_id, ref=f"label serial bbox {[int(x) for x in (lb.serial.bbox or lb.bbox or [0, 0, 1, 1])]}" if (lb.serial.bbox or lb.bbox) else "label"))
            ls.serials_seen = seen_serials
            key = str(sl.slip_line)
            if key in counts:
                ls.physical_qty, ls.physical_basis = counts[key], "clerk count (reported, grade D)"
            elif pol["serialized"] and seen_serials:
                ls.physical_qty, ls.physical_basis = len(seen_serials), "serial labels photographed (grade B)"
            ls.received_before = ledger.received_qty(po_id, pol["line_no"])
            tol_units = math.floor(pol["qty_ordered"] * pol.get("tolerance_pct", 0) / 100)
            claimed_total = ls.received_before + ls.slip_qty
            for prev in [r for r in store.prior_receipts if r["po_id"] == po_id and r["po_line"] == pol["line_no"]][-2:]:
                lc.append(Citation(source_type="LEDGER", id=prev["receipt_id"], ref=f"{prev['qty']} received {prev.get('date') or '(date not recorded)'}"))
            # serial sanity
            dup = [s for s in (serial_slip or seen_serials) if s in ledger.received_serials(po_id, pol["line_no"])]
            unknown_serial = [s for s in (serial_slip or seen_serials) if pol["serialized"] and s not in store.by_serial]
            fat_issue = []
            for s in (serial_slip or seen_serials):
                fr = store.fat.get(s)
                if pol["serialized"] and s in store.by_serial and (fr is None or fr["status"] != "SIGNED_RELEASED"):
                    fat_issue.append((s, fr))
                    fc = store.cite_fat(s)
                    if fc:
                        lc.append(fc)
            if dup:
                ls.state, ls.note = "DUPLICATE_SERIAL", f"Serial {dup[0]} was already received on {ledger.received_serials(po_id, pol['line_no'])[dup[0]]}."
            elif unknown_serial:
                ls.state, ls.note = "SERIAL_NOT_ON_RECORD", f"Serial {unknown_serial[0]} is not a registered unit for this PO line."
            elif claimed_total > pol["qty_ordered"] + tol_units:
                ls.state = "OVER_PO"
                ls.note = (f"Cumulative {ls.received_before} received + {ls.slip_qty} on this slip = {claimed_total} exceeds the {pol['qty_ordered']} ordered"
                           + (f" (tolerance {tol_units})" if tol_units else "") + ".")
            elif ls.physical_qty is not None and ls.physical_qty < ls.slip_qty:
                ls.state = "SHORT_VS_SLIP"
                ls.note = f"Slip lists {ls.slip_qty}, only {ls.physical_qty} physically present ({ls.physical_basis})."
            elif ls.physical_qty is None and mylabels:
                total_crates = {lb.crate_of for _, lb in mylabels if lb.crate_of}
                seen_c = {lb.crate_no for _, lb in mylabels if lb.crate_no}
                ls.state = "PARTIALLY_OBSERVED"
                ls.note = (f"{len(seen_c)} of {max(total_crates)} crates photographed; " if total_crates else "Label photographed; ") + f"quantity {ls.slip_qty} not independently counted (pass manual_counts for this line)."
                nobs.append(NextObservation(request=f"Count line {sl.slip_line} ({pol['sku']}) and pass manual_counts, or photograph the remaining crate labels.", resolves=[f"CHK-LINE{sl.slip_line}-PHYSICAL"],
                                            discriminates=["not shipped", "shipped but not photographed"], why="A signature should not cover units nobody has seen."))
            elif ls.physical_qty is None:
                ls.state = "NOT_OBSERVED"
                ls.note = "No label or count for this line: not seen, which is not the same as not delivered."
                nobs.append(NextObservation(request=f"Photograph the crate label for line {sl.slip_line} ({pol['sku']}) or pass its count.", resolves=[f"CHK-LINE{sl.slip_line}-PHYSICAL"],
                                            discriminates=["not shipped", "shipped but not photographed"], why="Separates a vendor short-ship from an incomplete photo."))
            elif claimed_total > pol["qty_ordered"]:
                ls.state, ls.note = "WITHIN_TOLERANCE", f"Cumulative {claimed_total} vs {pol['qty_ordered']} ordered is inside the {pol['tolerance_pct']}% tolerance ({tol_units} unit)."
            else:
                ls.received_after_if_committed = ls.received_before + ls.physical_qty
                ls.state = "VERIFIED" if ls.received_after_if_committed >= pol["qty_ordered"] else "PARTIAL_DELIVERY_LOGGED"
                ls.note = ("Complete against the PO." if ls.state == "VERIFIED" else
                           f"Normal phased delivery: {ls.received_after_if_committed} of {pol['qty_ordered']} received after this truck; {pol['qty_ordered'] - ls.received_after_if_committed} still to come.")
            if ls.physical_qty is not None and ls.received_after_if_committed is None and ls.state in ("SHORT_VS_SLIP", "WITHIN_TOLERANCE"):
                ls.received_after_if_committed = ls.received_before + ls.physical_qty
            if ls.received_after_if_committed is not None:
                ls.remaining_on_po = max(0, pol["qty_ordered"] - ls.received_after_if_committed)
            if fat_issue and ls.state in ("VERIFIED", "PARTIAL_DELIVERY_LOGGED", "PARTIALLY_OBSERVED"):
                s0, fr0 = fat_issue[0]
                ls.state = "QUARANTINE_FAT"
                ls.note += f" Quarantine: serial {s0} " + (f"has FAT status {fr0['status']}" + (f" ({'; '.join(p['punch_id'] for p in fr0['open_punch'])})" if fr0['open_punch'] else "") if fr0 else "has no FAT register entry (no record is not a release)") + ": accept physically, do not release to install."
            ls.note = qty_note + ls.note
            # zone assignment for goods that are physically here
            if ls.state in ("VERIFIED", "PARTIAL_DELIVERY_LOGGED", "QUARANTINE_FAT", "SHORT_VS_SLIP", "WITHIN_TOLERANCE", "PARTIALLY_OBSERVED"):
                a = store.by_serial.get((serial_slip or seen_serials or [""])[0])
                wt = None
                if a:
                    cur = store.current_rev(a["submittal_id"])
                    it = store.submittal_item(a["submittal_id"], cur["rev"], a["model"])[0] if cur else None
                    wt = float(it["weight_kg"]) if it and it.get("weight_kg") not in (None, "") else None
                elif pol.get("submittal_id"):
                    cur = store.current_rev(pol["submittal_id"])
                    it = store.submittal_item(pol["submittal_id"], cur["rev"], pol["model"])[0] if cur else None
                    wt = float(it["weight_kg"]) if it and it.get("weight_kg") not in (None, "") else None
                ls.assigned_zone, ls.zone_reason = _zone(store, pol["description"], pol["model"], wt)
                if ls.assigned_zone:
                    lc.append(store.cite_zone(ls.assigned_zone))
            if ls.state == "SHORT_VS_SLIP":
                needed = min([store.tasks[tk]["start"] for tg in {t for pl in po["lines"] for t in pl["asset_tags"]} for tk in [store.assets[tg]["install_task_id"]] if tk in store.tasks and store.tasks[tk].get("start")] or [None], default=None)
                ls.replacement_forecast = replacement_eta(store, po["vendor"], needed)
                lc.append(Citation(source_type="SUPPLIER_HISTORY", id=po["vendor"], ref=f"accessory series n={ls.replacement_forecast['n_history']}"))
            if ls.physical_qty is not None:
                corr_total += 1
                corr_hits += int(ls.physical_qty == ls.slip_qty)
            ls.citations = lc
            lines.append(ls)
            checks.append(CheckResult(
                check_id=f"CHK-LINE{sl.slip_line}-QTY", category="QUANTITY_VS_PO", status="FAIL" if ls.state in FAIL_STATES else ("UNKNOWN" if ls.state in ("NOT_OBSERVED", "PARTIALLY_OBSERVED") else "PASS"),
                expected=f"<= {pol['qty_ordered']} cumulative ({ls.received_before} before)", observed=f"slip {ls.slip_qty}; physical {ls.physical_qty if ls.physical_qty is not None else 'not counted'}",
                explanation=f"[{ls.state}] {ls.note}", evidence_grade="D" if ls.physical_basis and "clerk" in ls.physical_basis else ("B" if ls.physical_qty is not None else "U"), confidence=0.9 if ls.physical_qty is not None else 0.5, citations=lc))
        qs = [trust(slip.po_number)] if slip.po_number else [0.5]
        c_obs = round(qf * (sum(c_obs_parts) / max(1, len(c_obs_parts))), 3)
        c_link = round(sum(c_link_parts) / len(c_link_parts), 3) if c_link_parts else 0.0
        c_corr = round(corr_hits / corr_total, 3) if corr_total else (0.8 if any(l.state in FAIL_STATES for l in lines) else 0.4)

        states = {l.state for l in lines}
        if "UNREADABLE" in states and not (states - {"UNREADABLE"}):
            verdict, reason = "NEEDS_HUMAN_REVIEW", "SLIP_UNREADABLE"
        elif states & FAIL_STATES:
            verdict, reason = "HOLD", "+".join(sorted(states & FAIL_STATES))
        elif "UNREADABLE" in states:
            verdict, reason = "NEEDS_HUMAN_REVIEW", "LINE_UNREADABLE"
        elif states & NOTE_STATES:
            verdict, reason = "PROCEED_WITH_NOTES", None
        else:
            verdict, reason = "PROCEED", None

    overall = composite(c_obs, c_link, c_corr)
    if verdict == "HOLD" and overall < T_HOLD:
        verdict, reason = "NEEDS_HUMAN_REVIEW", "POSSIBLE_HOLD_LOW_CONFIDENCE"
    if verdict in ("PROCEED", "PROCEED_WITH_NOTES") and overall < 0.70:
        verdict, reason = "NEEDS_HUMAN_REVIEW", "CONFIDENCE_BELOW_THRESHOLD"

    # ---- signature with footnotes + actions
    foot = []
    for l in lines:
        tag = {"VERIFIED": "verified", "PARTIAL_DELIVERY_LOGGED": "verified (phased)", "SHORT_VS_SLIP": f"{l.physical_qty} of {l.slip_qty} counted", "PARTIALLY_OBSERVED": "not fully observed",
               "NOT_OBSERVED": "not seen", "QUARANTINE_FAT": "received - QUARANTINE", "WITHIN_TOLERANCE": "within tolerance"}.get(l.state, l.state)
        foot.append(f"line {l.slip_line}: {tag}")
    if po_id and lines:
        for l in lines:
            if l.state == "SHORT_VS_SLIP":
                f_ = l.replacement_forecast or {}
                actions.append(Action(action_code="DRAFT_VENDOR_SHORTAGE_CLAIM", owner_role="PROCUREMENT_MANAGER", priority="HIGH", requires_human_approval=True,
                                      instruction=f"Claim {l.slip_qty - (l.physical_qty or 0)} x {l.sku} against {po_id} line {l.po_line}: slip {l.slip_qty}, received {l.physical_qty}.",
                                      payload={"po_id": po_id, "po_line": l.po_line, "short_qty": l.slip_qty - (l.physical_qty or 0), "replacement_eta": f_}))
                actions.append(Action(action_code="SIGN_WITH_ANNOTATION", owner_role="SITE_RECEIVING_CLERK", priority="IMMEDIATE", requires_human_approval=False,
                                      instruction=f"Annotate the delivery note before the driver leaves: line {l.slip_line} {l.physical_qty} of {l.slip_qty} received."))
            if l.state == "OVER_PO":
                actions.append(Action(action_code="DO_NOT_SIGN_OVER_DELIVERY", owner_role="PROJECT_MANAGER", priority="IMMEDIATE", requires_human_approval=True,
                                      instruction=f"Do not sign line {l.slip_line}: {l.note} Route the quantity/scope decision to the Project Manager.", payload={"po_id": po_id, "po_line": l.po_line}))
            if l.state in ("SKU_NOT_ON_PO", "SKU_VARIANT_MISMATCH", "SERIAL_NOT_ON_RECORD", "DUPLICATE_SERIAL"):
                actions.append(Action(action_code="REJECT_OR_QUERY_ITEM", owner_role="SUPERINTENDENT", priority="IMMEDIATE", requires_human_approval=True,
                                      instruction=f"Do not sign line {l.slip_line}: {l.note} Confirm with Purchasing before unloading."))
            if l.state == "QUARANTINE_FAT":
                actions.append(Action(action_code="TAG_QUARANTINE_FAT_HOLD", owner_role="COMMISSIONING_AUTHORITY", priority="HIGH", requires_human_approval=True,
                                      instruction=l.note))
            if l.assigned_zone:
                actions.append(Action(action_code="ASSIGN_LAYDOWN_ZONE", owner_role="YARD_LEAD", priority="NORMAL", requires_human_approval=False,
                                      instruction=f"Unload line {l.slip_line} to {l.assigned_zone}. {l.zone_reason}", payload={"zone_id": l.assigned_zone}))
    if verdict in ("PROCEED", "PROCEED_WITH_NOTES"):
        actions.append(Action(action_code="SYNC_AMBER_GOODS_RECEIPT", owner_role="AMBER_ORCHESTRATOR", priority="NORMAL", requires_human_approval=True,
                              instruction="Post the digital goods receipt to the PO ledger once the receiving clerk approves the footnoted signature."))
    if damage_notes:
        actions.append(Action(action_code="RECORD_DAMAGE_CLAIM", owner_role="SITE_RECEIVING_CLERK", priority="HIGH", requires_human_approval=True,
                              instruction=f"Clerk-reported damage recorded verbatim: '{damage_notes[:200]}'. Photograph before signing. (Damage is not auto-detected.)"))
    summary = {
        "PROCEED": f"PROCEED: {po_id} deliveries reconcile line by line against the PO ledger and physical evidence. " + "; ".join(foot) + ".",
        "PROCEED_WITH_NOTES": f"SIGN WITH FOOTNOTES on {po_id}: " + "; ".join(foot) + ".",
        "HOLD": f"HOLD - do not sign {po_id}: " + " ".join(l.note for l in lines if l.state in FAIL_STATES)[:400],
        "NEEDS_HUMAN_REVIEW": summary or f"NEEDS_HUMAN_REVIEW ({reason}): " + "; ".join(foot),
    }[verdict]

    receipt = None
    committed = False
    if po_id and lines:
        rid = f"GR-{200 + ledger.count():04d}"
        receipt = {"receipt_id": rid, "status": "DRAFT_PENDING_CLERK_APPROVAL" if verdict != "HOLD" else "NOT_ISSUED", "gate_id": gate, "driver_id": driver, "slip_no": slip.slip_no.value if slip.slip_no else None,
                   "po_id": po_id, "signature_footnote": " | ".join(foot),
                   "lines": [{"slip_line": l.slip_line, "po_line": l.po_line, "state": l.state, "accepted_qty": l.physical_qty if l.state not in FAIL_STATES else 0,
                              "serials": l.serials_seen, "zone": l.assigned_zone} for l in lines]}
        if commit and verdict in ("PROCEED", "PROCEED_WITH_NOTES"):
            for l in lines:
                if l.physical_qty:
                    ledger.commit_receipt(rid, po_id, l.po_line, l.physical_qty, l.serials_seen, l.assigned_zone, "ACCEPTED")
                    for s in l.serials_seen:
                        tg = store.serial_to_tag.get(s)
                        if tg:
                            ledger.append("ASSET_RECEIVED", tg, {"zone_id": l.assigned_zone, "receipt_id": rid, "serial": s, "grade": "B", "observed_at": ledger.now(), "source": f"gate receipt {rid}"}, actor=driver if False else gate)
            committed = True
            receipt["status"] = "COMMITTED"

    out = DeliveryResult(
        request_id=eng.request_id("check_delivery"), tool="check_delivery", verdict=verdict, summary=summary,
        confidence=ConfidenceBreakdown(overall=overall, observation=c_obs, linking=c_link, corroboration=c_corr, human_handoff_required=verdict in ("HOLD", "NEEDS_HUMAN_REVIEW"), handoff_reason=reason),
        checks=checks, actions=actions, next_best_observations=nobs, privacy=eng.privacy_from([slip, *cargos], "DEV-SYN-00"),
        po_id=po_id, slip_no=slip.slip_no.value if slip.slip_no else None, gate_id=gate, driver_id=driver, lines=lines, receipt=receipt, committed=committed)
    stages["reconcile"] = (time.perf_counter() - t) * 1000
    engines = sorted(set(getattr(slip, "engines_used", []) or []) | {e for c in cargos for e in (getattr(c, "engines_used", []) or [])})
    out = eng.finish(out, ctx, t0, [f"ocr:{e}" for e in engines] or ["ocr"], stages)
    sev = "IMMEDIATE" if out.verdict == "HOLD" else "NORMAL"
    eng.maybe_handoff(out, po_id, "SITE_RECEIVING_CLERK" if out.verdict == "NEEDS_HUMAN_REVIEW" else "SUPERINTENDENT", sev, {"lines": {l.slip_line: l.state for l in lines}})
    out.ledger_seq = ledger.append("DELIVERY_CHECK", po_id or "UNRESOLVED_PO", {"verdict": out.verdict, "reason": reason, "slip_image": slip_id, "committed": committed, "footnote": " | ".join(foot)}, actor=gate)
    return out
