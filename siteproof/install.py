"""check_install: 'Is this the right thing, in the right place, cleared to install?'

Perception only *reads*; all judgement here is deterministic over the record store.
Every precondition is three-valued. A verdict of PROCEED needs proof for ALL of them: no evidence is never approval.
"""
from __future__ import annotations

import re
import time
from typing import Any

from .engine import (T_HOLD, T_PROCEED, Engine, composite, parse_when, quality_factor)
from .reads import engine_values, level, to_int, trust, usable
from .schemas import (Action, CheckResult, Citation, ConfidenceBreakdown, InstallResult, NextObservation, Resolution, Reversibility)
from .util import alnum_key, confusable_distance, confusable_key, validate_synthetic_id

REQUIRED = ("IDENTITY", "SPEC", "SUBMITTAL_STATUS", "FAT_RELEASE", "LOCATION", "PREREQUISITES")
_SER_BASE = {"EXACT2": 1.0, "PASS2": 0.95, "CONF2": 0.9, "SINGLE": 0.6, "DISAGREE": 0.35}
_TAG_REL = {"EXACT2": 1.0, "PASS2": 0.95, "CONF2": 0.95, "SINGLE": 0.9, "DISAGREE": 0.4}
_MODEL_REL = {"EXACT2": 1.0, "PASS2": 0.95, "CONF2": 0.9, "SINGLE": 0.9, "DISAGREE": 0.3}


# ============================================================ identity
def resolve_identity(store, f: dict) -> tuple[Resolution, dict]:
    sr, tr, mr = f.get("serial"), f.get("tag"), f.get("model")
    pts: dict[str, dict[str, float]] = {}
    info: dict[str, Any] = {"serial_tag": None, "serial_exact": False, "serial_amb": []}

    def add(tag: str, key: str, p: float):
        pts.setdefault(tag, {})[key] = max(pts.get(tag, {}).get(key, 0.0), p)

    lv_s = level(sr)
    if lv_s != "NONE":
        vals = engine_values(sr)
        prim = sr.value
        hit, exact, amb = None, False, []
        if prim in store.by_serial:
            hit, exact = store.serial_to_tag[prim], True
        else:
            tw = store.twins.get(confusable_key(prim), [])
            if len(tw) == 1:
                hit = tw[0]
            elif len(tw) > 1:
                amb = tw
        if hit is None and not amb:       # a secondary engine may have the registry value
            for v in vals:
                if v in store.by_serial:
                    hit, exact = store.serial_to_tag[v], True
                    break
                tw = store.twins.get(confusable_key(v), [])
                if len(tw) == 1:
                    hit = tw[0]
                    break
        if lv_s == "DISAGREE":             # engines saw different strings: do they even point at the same record?
            tags = {store.serial_to_tag[v] for v in vals if v in store.serial_to_tag}
            if len(tags) > 1:
                hit, amb = None, sorted(tags)
        if hit:
            base = _SER_BASE[lv_s] * (1.0 if exact else 0.8)
            matched_serial = store.assets[hit]["serial"]
            if len(store.twins.get(confusable_key(matched_serial), [])) > 1:
                base *= 0.5                                   # confusable twin exists: one glyph slip flips identity
            if lv_s in ("SINGLE", "DISAGREE") and any(
                    s != matched_serial and confusable_distance(s, matched_serial) <= 2 for s in store.by_serial):
                base *= 0.6                                   # near neighbours + only one reader
            add(hit, "serial", round(base, 3))
            info.update(serial_tag=hit, serial_exact=exact)
        info["serial_amb"] = amb
    if level(tr) != "NONE":
        k = alnum_key(tr.value)
        tag = store.alias_to_tag.get(k)
        if tag is None:
            cands = {t for ak, t in store.alias_to_tag.items() if confusable_key(ak) == confusable_key(k)}
            tag = next(iter(cands)) if len(cands) == 1 else None
        if tag:
            add(tag, "tag", round(0.7 * _TAG_REL[level(tr)], 3))
    if level(mr) != "NONE":
        mk = alnum_key(mr.value)
        model = next((m for m in store.model_assets if alnum_key(m) == mk), None)
        if model and len(store.model_assets[model]) == 1:
            add(store.model_assets[model][0], "model", round(0.4 * _MODEL_REL[level(mr)], 3))

    totals = sorted(((sum(v.values()), t) for t, v in pts.items()), reverse=True)
    if totals:
        best, btag = totals[0]
        second = totals[1][0] if len(totals) > 1 else 0.0
        if info["serial_amb"] and best < 1.0:
            res = Resolution(status="AMBIGUOUS", candidates=[{"tag": t, "serial": store.assets[t]["serial"]} for t in info["serial_amb"]],
                             note="The serial read maps to more than one registered unit and no independent key (tag) separates them.")
            return res, {**info, "pts": pts}
        if best >= 1.0 and second < 0.5:
            link = round(min(1.0, best) * (1 - second / best), 3)
            return (Resolution(status="RESOLVED", asset_tag=btag, bridge_keys=sorted(pts[btag]), margin=link,
                               candidates=[{"tag": t, "evidence_points": round(p, 2)} for p, t in totals[:3]]), {**info, "pts": pts, "best": best})
        if best >= 1.0 and second >= 0.5:
            return (Resolution(status="KEY_CONFLICT", margin=0.0,
                               candidates=[{"tag": t, "evidence_points": round(p, 2), "keys": sorted(pts[t])} for p, t in totals[:3]],
                               note="Printed identifiers point at different registered units."), {**info, "pts": pts})
        return (Resolution(status="AMBIGUOUS", margin=round(best / (best + second + 1e-9) * min(best, 1.0), 3),
                           candidates=[{"tag": t, "evidence_points": round(p, 2), "keys": sorted(pts[t])} for p, t in totals[:3]],
                           note=f"Only {best:.2f} of the 1.00 evidence points needed to name a unit were observed."), {**info, "pts": pts})
    readable = any(usable(f.get(k)) for k in ("serial", "model", "tag"))
    return (Resolution(status="UNLISTED" if readable else "UNREADABLE",
                       note="Readable identifiers match no registered asset (possible undocumented change order or foreign item)."
                       if readable else "No identifier could be read reliably."), {**info, "pts": pts})


# ============================================================ helpers for checks
def _photo(img_id: str, field: str, read) -> Citation | None:
    if read is not None and getattr(read, "bbox", None):
        b = [int(x) for x in read.bbox]
        return Citation(source_type="SITE_PHOTO", id=img_id, ref=f"{field} bbox {b}")
    return None


def _grade(read) -> str:
    return {"EXACT2": "A", "PASS2": "B", "CONF2": "B", "SINGLE": "B", "DISAGREE": "U", "NONE": "U"}[level(read)]


def _task_prereq(store, task_id: str) -> tuple[str, str, Citation | None]:
    t = store.tasks.get(task_id)
    if not t:
        return "UNKNOWN", "task not in schedule", None
    cite = store.cite_task(task_id)
    st = t.get("status")
    if st in ("IN_PROGRESS", "NOT_STARTED"):
        return "FAIL", f"{task_id} '{t['name']}' is {st}", cite
    ev = t.get("evidence")
    if st == "COMPLETE" and ev:
        when = parse_when(ev["date"])
        age_h = (store.as_of.replace(tzinfo=None) - when).total_seconds() / 3600 if when else 1e9
        half = store.project["evidence_half_life_hours"]["field_report"]
        if age_h <= half and ev["grade"] in ("A", "B"):
            return "PASS", f"{task_id} COMPLETE per {ev['id']} ({age_h:.0f} h old, grade {ev['grade']})", cite
        return "UNKNOWN", f"{task_id} marked COMPLETE but evidence {ev['id']} is {age_h / 24:.0f} days old (half-life {half} h) or low-grade; completion cannot be relied on", cite
    return "UNKNOWN", f"{task_id} status {st} without supporting field evidence", cite


def reversibility(store, tag: str | None) -> Reversibility | None:
    if not tag:
        return None
    a = store.assets.get(tag)
    t = store.tasks.get(a["install_task_id"]) if a else None
    if not t:
        return None
    start = t.get("rigging_booked", {}) or {}
    deadline = start.get("start") or t.get("start")
    when = parse_when(deadline)
    hrs = round((when - store.as_of.replace(tzinfo=None)).total_seconds() / 3600, 1) if when else None
    basis = f"{t['task_id']} start" + (f" with crane booking {start['booking_id']}" if start else " (no rigging booked yet)")
    return Reversibility(task_id=t["task_id"], decision_deadline=deadline, hours_remaining=hrs,
                         gets_expensive_when=t.get("irreversible_after"), basis=basis, citations=[store.cite_task(t["task_id"])])


# ============================================================ main
def run(eng: Engine, image: str, zone_id: str | None, device_id: str | None, lift_weight_kg: float | None) -> InstallResult:
    t0 = time.perf_counter()
    store, stages, ctx = eng.store, {}, {}
    device = validate_synthetic_id(device_id, "device")
    data, img_id = eng.load_image(image, ctx)
    t = time.perf_counter()
    obs = eng.perceive("plate")(data)
    stages["perception"] = (time.perf_counter() - t) * 1000
    f = obs.fields
    q = obs.quality
    qf = quality_factor(q.flags)
    t = time.perf_counter()

    res, info = resolve_identity(store, f)
    asset = store.assets.get(res.asset_tag) if res.asset_tag else None
    checks: list[CheckResult] = []
    unknown_obs: list[NextObservation] = []
    pre = lambda *k: [c for c in (_photo(img_id, kk, f.get(kk)) for kk in k) if c]  # noqa: E731

    # ---- IDENTITY
    if res.status == "RESOLVED":
        ser_read = f.get("serial")
        mism = ""
        status = "PASS"
        if level(ser_read) in ("EXACT2", "PASS2", "CONF2") and info.get("serial_tag") != asset["tag"] and not info.get("serial_amb"):
            status, mism = "FAIL", (f" Plate serial {ser_read.value} is not the registered serial {asset['serial']} of {asset['tag']}: "
                                    "a different physical unit may carry this tag.")
        checks.append(CheckResult(
            check_id="CHK-IDENTITY", category="IDENTITY", status=status, expected=f"{asset['tag']} ({asset['model']}, S/N {asset['serial']})",
            observed=", ".join(f"{k}={f[k].value}" for k in ("tag", "serial", "model") if f.get(k) and f[k].value),
            explanation=f"Linked via independent key(s): {', '.join(res.bridge_keys)}; link margin {res.margin:.2f}.{mism}",
            evidence_grade="A" if len(res.bridge_keys) >= 2 or level(f.get("serial")) == "EXACT2" else "B", confidence=res.margin,
            citations=[store.cite_schedule(asset["tag"]), *pre("serial", "tag", "model")]))
    else:
        txt = {"AMBIGUOUS": "Not enough independent keys to name a single registered unit.",
               "UNLISTED": "UNLISTED_ENTITY: readable identifiers match nothing in Amber's records.",
               "UNREADABLE": "No identifier readable.", "KEY_CONFLICT": "Printed identifiers contradict each other."}[res.status]
        checks.append(CheckResult(check_id="CHK-IDENTITY", category="IDENTITY", status="FAIL" if res.status == "KEY_CONFLICT" else "UNKNOWN",
                                  expected="exactly one registered asset", observed=", ".join(f"{k}={f[k].value}" for k in ("tag", "serial", "model") if f.get(k) and f[k].value) or None,
                                  explanation=txt + " " + res.note, evidence_grade="U", confidence=0.0, citations=pre("serial", "tag", "model")))
        if res.status in ("AMBIGUOUS", "UNREADABLE"):
            unknown_obs.append(NextObservation(
                request="Photograph the nameplate straight-on from about 0.5 m with no flash glare, so the S/N and TAG lines are fully legible.",
                resolves=["CHK-IDENTITY", "CHK-FAT_RELEASE", "CHK-SPEC"], discriminates=[c.get("tag", "?") for c in res.candidates][:4],
                why="Only a clean read of the serial/tag separates the candidate units; a wider shot would not."))
    serial_confirmed = False
    if asset:
        lvs = level(f.get("serial"))
        serial_confirmed = info.get("serial_tag") == asset["tag"] and (
            lvs in ("EXACT2", "PASS2", "CONF2") or ("tag" in res.bridge_keys and info.get("serial_exact")))

    # ---- SPEC (against the *approved* submittal revision, text taken from the PDF when available)
    corr_agree, corr_total = 0, 0
    if asset:
        cur = store.current_rev(asset["submittal_id"])
        item, src = store.submittal_item(asset["submittal_id"], cur["rev"], asset["model"]) if cur else (None, "none")
        if not item:
            checks.append(CheckResult(check_id="CHK-SPEC", category="SPEC", status="UNKNOWN", explanation="No approved submittal item on record for this model.", evidence_grade="U"))
        else:
            _n = lambda k: int(float(item[k])) if item.get(k) not in (None, "") else None  # noqa: E731 - imported records may lack a value
            comp = [("model", alnum_key(asset["model"]), alnum_key(f["model"].value) if f.get("model") and f["model"].value else None, f.get("model")),
                    ("voltage_v", _n("voltage_v"), to_int(f.get("voltage_v")), f.get("voltage_v")),
                    ("freq_hz", _n("freq_hz"), to_int(f.get("freq_hz")), f.get("freq_hz"))]
            optional = [("capacity", alnum_key(item["capacity"]) if item.get("capacity") else None, alnum_key(f["capacity"].value) if f.get("capacity") and f["capacity"].value else None, f.get("capacity")),
                        ("weight_kg", _n("weight_kg"), to_int(f.get("weight_kg")), f.get("weight_kg"))]
            fails, unk, oks = [], [], []
            for name, exp, got, rd in comp + optional:
                req = (name, exp, got, rd) in comp
                if exp in (None, ""):          # no approved value on record: a plate read can never match nothing
                    if req:
                        unk.append(name)
                    continue
                if got is None or not usable(rd):
                    if req:
                        unk.append(name)
                    continue
                corr_total += 1
                tol_ok = (abs(got - exp) <= 0.1 * exp) if name == "weight_kg" else (got == exp)
                if tol_ok:
                    oks.append(name); corr_agree += 1
                elif level(rd) == "DISAGREE":
                    unk.append(name)
                else:
                    fails.append(f"{name}: plate {rd.value} vs approved {exp}")
            if fails:
                st, why = "FAIL", "Plate contradicts the approved submittal: " + "; ".join(fails)
            elif unk:
                st, why = "UNKNOWN", "Unreadable / unreliable on the plate: " + ", ".join(unk) + " (a missing read is not a match)."
            else:
                st, why = "PASS", "Model, voltage and frequency on the plate match the approved submittal."
            checks.append(CheckResult(
                check_id="CHK-SPEC", category="SPEC", status=st,
                expected=f"{asset['model']} {item['voltage_v']} V / {item['freq_hz']} Hz / {item['capacity']}",
                observed=f"model={f['model'].value} {f['voltage_v'].value} V {f['freq_hz'].value} Hz" if f.get("model") and f["model"].value else None,
                explanation=why + f" (spec source: {src.upper()})", evidence_grade="A" if st == "PASS" and all(level(f.get(k)) == "EXACT2" for k in ("model", "voltage_v", "freq_hz")) else ("B" if st != "UNKNOWN" else "U"),
                confidence=0.0, citations=[store.cite_submittal(asset["submittal_id"], cur["rev"], item["page"], f"Model: {asset['model']}"), *pre("model", "voltage_v", "freq_hz")]))
            if st == "UNKNOWN":
                unknown_obs.append(NextObservation(request="Photograph the VOLTS / HZ / MODEL lines of the nameplate square-on (tilt to remove glare).",
                                                   resolves=["CHK-SPEC"], why="Electrical rating is the attribute that separates look-alike units."))

        # ---- SUBMITTAL_STATUS
        ap = f.get("approval_tag")
        cite = [store.cite_submittal(asset["submittal_id"], cur["rev"], item["page"])] if cur and item else []
        if ap is not None and ap.value:
            # a tag that was SEEN is never treated as absent. Use every engine's reading; trust the revision token only if they agree on it.
            vals = engine_values(ap) or [ap.value]
            parsed = [re.search(r"(SUB-?\d\d-?\d{4})\s*R?\s*([0-9Il|])", v.upper()) for v in vals]
            parsed = [(m.group(1).replace("-", ""), "R" + m.group(2).replace("I", "1").replace("L", "1").replace("|", "1")) for m in parsed if m]
            want_sid = asset["submittal_id"].replace("-", "")
            sid_ok = any(sid == want_sid for sid, _ in parsed)
            revs = {r for _, r in parsed}
            if parsed and sid_ok and len(revs) == 1:
                rev = next(iter(revs))
                rrec = next((x for x in store.submittals[asset["submittal_id"]]["revisions"] if x["rev"] == rev), None)
                agreed = level(ap) in ("EXACT2", "PASS2", "CONF2")
                if rrec is None or rrec["status"] != "APPROVED":
                    st = "FAIL"
                    why = f"Approval tag cites {asset['submittal_id']} {rev}, which is {rrec['status'] if rrec else 'not on record'}; current approved revision is {cur['rev']}."
                    if rrec:
                        cite.append(Citation(source_type="SUBMITTAL", id=f"{asset['submittal_id']} {rev}", ref=f"Page {rrec['items'][0]['page']}"))
                else:
                    st, why = "PASS", f"Approval tag {asset['submittal_id']} {rev} equals the current approved revision."
                if not agreed:
                    why += " (Engines disagreed on other characters of the tag; the revision token itself was read identically by all engines.)"
                checks.append(CheckResult(check_id="CHK-SUBMITTAL_STATUS", category="SUBMITTAL_STATUS", status=st, expected=f"{asset['submittal_id']} {cur['rev']} (APPROVED)",
                                          observed=ap.value, explanation=why, evidence_grade=_grade(ap) if agreed else "B", confidence=max(trust(ap), 0.85 if st == "FAIL" else 0.6), citations=cite + pre("approval_tag")))
            else:
                checks.append(CheckResult(check_id="CHK-SUBMITTAL_STATUS", category="SUBMITTAL_STATUS", status="UNKNOWN", expected=f"{asset['submittal_id']} {cur['rev']} (APPROVED)", observed=ap.value,
                                          explanation="An approval tag is on the unit but could not be read reliably (engines disagree on the submittal id or revision). A tag that is seen is never treated as absent.",
                                          evidence_grade="U", citations=cite + pre("approval_tag")))
                unknown_obs.append(NextObservation(request="Photograph the APPROVAL TAG line close-up so the submittal id and revision letters are legible.", resolves=["CHK-SUBMITTAL_STATUS"],
                                                   why="The tag decides whether the unit was built to a superseded submittal revision."))
        elif cur:
            checks.append(CheckResult(check_id="CHK-SUBMITTAL_STATUS", category="SUBMITTAL_STATUS", status="PASS", expected=f"{asset['submittal_id']} {cur['rev']} (APPROVED)",
                                      observed="no approval tag on unit (record-only check)", explanation=f"Record shows {asset['submittal_id']} {cur['rev']} APPROVED; no tag on the unit contradicts it.",
                                      evidence_grade="C", confidence=0.7, citations=cite))

        # ---- FAT_RELEASE
        fr = store.fat.get(asset["serial"])
        fcite = store.cite_fat(asset["serial"])
        if not serial_confirmed:
            checks.append(CheckResult(check_id="CHK-FAT_RELEASE", category="FAT_RELEASE", status="UNKNOWN", expected="L1 FAT SIGNED_RELEASED for the exact serial",
                                      explanation="FAT status is per serial number and the plate serial was not read reliably; the status of the tag-level record is not applied to an unconfirmed unit.",
                                      evidence_grade="U", citations=[fcite] if fcite else []))
            unknown_obs.append(NextObservation(request="Photograph the S/N line only (macro, no flash, 15 degree tilt if glare appears).", resolves=["CHK-FAT_RELEASE", "CHK-IDENTITY"],
                                               why="FAT release is bound to the serial; every other attribute can be right and the unit still be unreleased."))
        elif fr is None:
            checks.append(CheckResult(check_id="CHK-FAT_RELEASE", category="FAT_RELEASE", status="UNKNOWN", expected="L1 FAT SIGNED_RELEASED",
                                      observed="no FAT register entry for this serial", explanation="No factory-acceptance record exists for this serial. Absence of a record is not a release.",
                                      evidence_grade="U", citations=[store.cite_schedule(asset["tag"])]))
        else:
            st = {"SIGNED_RELEASED": "PASS", "CONDITIONAL_HOLD": "FAIL"}.get(fr["status"], "UNKNOWN")
            punch = "; ".join(f"{p['punch_id']}: {p['text']}" for p in fr["open_punch"])
            checks.append(CheckResult(check_id="CHK-FAT_RELEASE", category="FAT_RELEASE", status=st, expected="SIGNED_RELEASED", observed=fr["status"] + (f" ({punch})" if punch else ""),
                                      explanation=f"FAT register status for S/N {asset['serial']}: {fr['status']}.", evidence_grade="C", confidence=0.95 if serial_confirmed else 0.5,
                                      citations=[fcite] if fcite else []))

        # ---- LOCATION
        zr = f.get("zone_marker")
        placard = None
        if zr is not None and zr.value and usable(zr):
            k = alnum_key(zr.value)
            placard = store.zone_alias.get(k) or next((z for kk, z in store.zone_alias.items() if confusable_key(kk) == confusable_key(k)), None)
        param = None
        if zone_id:
            param = store.zone_alias.get(alnum_key(zone_id))
        lc: list[Citation] = []
        if placard and param and placard != param:
            checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", expected=asset["zone_id"], observed=f"placard {placard} vs reported {param}",
                                      explanation="Reported zone and the placard in the photo disagree; location cannot be established.", evidence_grade="U", citations=pre("zone_marker")))
            unknown_obs.append(NextObservation(request="Retake a wide photo that shows the room placard and the unit together.", resolves=["CHK-LOCATION"], why="Two location sources disagree."))
        elif placard or param:
            obs_zone = placard or param
            basis = "room placard in the photo" if placard else "zone reported by the field device (not visually confirmed)"
            lc = [store.cite_zone(obs_zone), *pre("zone_marker")]
            dc = store.cite_drawing(asset["tag"])
            ok = obs_zone == asset["zone_id"]
            checks.append(CheckResult(
                check_id="CHK-LOCATION", category="LOCATION", status="PASS" if ok else "FAIL", expected=f"{asset['zone_id']} (grid {asset['grid']})", observed=obs_zone,
                explanation=(f"Observed in {obs_zone} via {basis}; approved zone is {asset['zone_id']}." if not ok else f"Observed in {obs_zone} via {basis}, matching the approved zone."),
                evidence_grade=("A" if level(zr) == "EXACT2" else "B") if placard else "D", confidence=trust(zr) if placard else 0.7,
                citations=[c for c in [dc, store.cite_schedule(asset["tag"]), *lc] if c]))
            info["observed_zone"] = obs_zone
        else:
            checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", expected=f"{asset['zone_id']} (grid {asset['grid']})",
                                      explanation="LOCATION_CHECK: INSUFFICIENT_EVIDENCE. The nameplate proves what the unit is, not where it stands, and no placard or zone was supplied.",
                                      evidence_grade="U", citations=[c for c in [store.cite_drawing(asset["tag"])] if c]))
            unknown_obs.append(NextObservation(request="Take one wide photo that includes the room placard (or pass zone_id) with the unit in frame.", resolves=["CHK-LOCATION"],
                                               why="Placement can only be judged against the room the unit is physically in."))

        # ---- PREREQUISITES
        task = store.tasks.get(asset["install_task_id"])
        if task and task.get("prerequisites"):
            sub = [(p, *_task_prereq(store, p)) for p in task["prerequisites"]]
            st = "FAIL" if any(s == "FAIL" for _, s, _, _ in sub) else ("UNKNOWN" if any(s == "UNKNOWN" for _, s, _, _ in sub) else "PASS")
            checks.append(CheckResult(check_id="CHK-PREREQUISITES", category="PREREQUISITES", status=st, expected=f"all of {task['prerequisites']} complete with fresh evidence",
                                      observed="; ".join(f"{p}={s}" for p, s, _, _ in sub), explanation=" | ".join(why for _, _, why, _ in sub), evidence_grade="B" if st == "PASS" else "U",
                                      confidence=0.9 if st != "UNKNOWN" else 0.4, citations=[store.cite_task(task["task_id"]), *[c for _, _, _, c in sub if c]]))
            for p, s, why, _ in sub:
                if s == "UNKNOWN":
                    unknown_obs.append(NextObservation(request=f"Attach today's field report or dated photo showing '{store.tasks[p]['name']}' complete.",
                                                       resolves=["CHK-PREREQUISITES"], why="Prerequisite evidence is stale or missing; sequence failures are found after the crew arrives."))
        else:
            checks.append(CheckResult(check_id="CHK-PREREQUISITES", category="PREREQUISITES", status="UNKNOWN", explanation="No install task / prerequisites on record for this asset.", evidence_grade="U"))

        # ---- optional WEIGHT side-channel
        if lift_weight_kg is not None and item and item.get("weight_kg") not in (None, ""):
            w = float(item["weight_kg"])
            ok = 0.95 * w <= lift_weight_kg <= 1.25 * w
            checks.append(CheckResult(check_id="CHK-WEIGHT", category="PHYSICAL_ALIBI", status="PASS" if ok else "FAIL", expected=f"{w:.0f} kg datasheet (+0..25% crating/rigging)",
                                      observed=f"{lift_weight_kg:.0f} kg measured", explanation="Independent instrument (load cell / weighbridge) consistent with the identified unit."
                                      if ok else "Measured mass is inconsistent with the identified unit: wrong unit, or extra load.", evidence_grade="A" if ok else "B",
                                      confidence=0.8, citations=[store.cite_submittal(asset["submittal_id"], cur["rev"], item["page"])]))
    else:
        checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", explanation="Location cannot be judged for an unidentified unit.", evidence_grade="U"))
    stages["reconcile"] = (time.perf_counter() - t) * 1000

    # ---- confidence (transparent, not LLM-invented)
    used = [f.get(k) for k in ("serial", "tag", "model", "voltage_v", "freq_hz") if f.get(k) and f[k].value]
    best_id = max([trust(f[k]) for k in ("serial", "tag") if f.get(k) and f[k].value] or [0.0])
    rest = [trust(r) for r in used if r not in (f.get("serial"), f.get("tag"))]
    c_obs = round(qf * (sum([best_id, *rest]) / max(1, 1 + len(rest))), 3) if used else 0.0
    c_link = res.margin if res.status == "RESOLVED" else 0.0
    c_corr = round(corr_agree / corr_total, 3) if corr_total else 0.0
    if "serial" in res.bridge_keys and "tag" in res.bridge_keys:
        c_corr = round(min(1.0, c_corr + 0.0), 3)
    overall = composite(c_obs, c_link, c_corr if corr_total else (0.5 if res.status == "RESOLVED" else 0.0))

    statuses = {c.category: c.status for c in checks}
    fails = [c for c in checks if c.status == "FAIL"]
    unknown = [c for c in checks if c.status == "UNKNOWN"]
    reason = None
    if res.status in ("AMBIGUOUS", "UNLISTED", "UNREADABLE"):
        verdict, reason = "NEEDS_HUMAN_REVIEW", {"AMBIGUOUS": "IDENTITY_AMBIGUOUS", "UNLISTED": "UNLISTED_ENTITY", "UNREADABLE": "UNREADABLE_PLATE"}[res.status]
    elif fails:
        verdict, reason = ("HOLD", "+".join(c.category for c in fails)) if overall >= T_HOLD else ("NEEDS_HUMAN_REVIEW", "POSSIBLE_HOLD_LOW_CONFIDENCE")
    elif unknown:
        verdict, reason = "NEEDS_HUMAN_REVIEW", "INSUFFICIENT_EVIDENCE:" + "+".join(c.category for c in unknown)
    elif overall >= T_PROCEED:
        verdict = "PROCEED"
    else:
        verdict, reason = "NEEDS_HUMAN_REVIEW", "CONFIDENCE_BELOW_PROCEED_THRESHOLD"
    if verdict == "PROCEED" and any(c.category not in REQUIRED + ("PHYSICAL_ALIBI",) for c in checks):
        pass

    # ---- narrative + actions
    tag = asset["tag"] if asset else None
    rev = reversibility(store, tag)
    actions: list[Action] = []
    zone_obs = info.get("observed_zone")
    if "LOCATION" in {c.category for c in fails} and asset:
        replace = next((a for a in store.assets.values() if a["zone_id"] == zone_obs and a["tag"] != asset["tag"] and a["description"].split()[1:3] == asset["description"].split()[1:3]), None)
        extra = ""
        if replace:
            ll = eng.ledger.last_location(replace["tag"])
            extra = f" The unit approved for {zone_obs} is {replace['tag']}" + (f", last observed in {ll['payload'].get('zone_id')} on {str(ll['payload'].get('observed_at', ll['ts']))[:10]} (location fact may be stale)." if ll else " (no location on record).")
        actions.append(Action(action_code="ISSUE_HOLD_WORK_ALERT", owner_role="MEP_SUPERINTENDENT", priority="IMMEDIATE", requires_human_approval=True,
                              instruction=f"Do not rig, set or bolt {asset['tag']} in {zone_obs}. Approved location is {asset['zone_id']}, grid {asset['grid']}.{extra}",
                              payload={"asset_tag": asset["tag"], "observed_zone": zone_obs, "approved_zone": asset["zone_id"]}))
    if "FAT_RELEASE" in {c.category for c in fails} and asset:
        fr = store.fat[asset["serial"]]
        actions.append(Action(action_code="ESCALATE_FAT_PUNCH", owner_role="COMMISSIONING_AUTHORITY", priority="HIGH", requires_human_approval=True,
                              instruction=f"Confirm closure of {', '.join(p['punch_id'] for p in fr['open_punch']) or 'open items'} on {fr['report_id']} before {asset['tag']} is released for installation.",
                              payload={"report_id": fr["report_id"], "serial": asset["serial"]}))
    if "SPEC" in {c.category for c in fails} or "SUBMITTAL_STATUS" in {c.category for c in fails} or "IDENTITY" in {c.category for c in fails}:
        actions.append(Action(action_code="DRAFT_NONCONFORMANCE_REPORT", owner_role="PROCUREMENT_MANAGER", priority="HIGH", requires_human_approval=True,
                              instruction="Draft a non-conformance report to the vendor with the plate photo and the contradicted record lines; hold installation until engineering confirms.",
                              payload={"asset_tag": tag, "failed": [c.check_id for c in fails]}))
    if "PREREQUISITES" in {c.category for c in fails}:
        actions.append(Action(action_code="NOTIFY_AMBER_SCHEDULE_RISK", owner_role="AMBER_ORCHESTRATOR", priority="HIGH", requires_human_approval=False,
                              instruction=f"Flag {asset['install_task_id']} as blocked: " + next(c.explanation for c in fails if c.category == "PREREQUISITES"),
                              payload={"task_id": asset["install_task_id"]}))
    if verdict == "NEEDS_HUMAN_REVIEW":
        actions.append(Action(action_code="REQUEST_RECAPTURE_OR_REVIEW", owner_role="MEP_SUPERINTENDENT", priority="NORMAL", requires_human_approval=False,
                              instruction="Do not proceed on this evidence. " + (unknown_obs[0].request if unknown_obs else "A human must verify the unit against the records.")))
    if verdict == "PROCEED":
        actions.append(Action(action_code="LOG_L2_SAT_EVIDENCE", owner_role="AMBER_ORCHESTRATOR", priority="NORMAL", requires_human_approval=False,
                              instruction=f"Attach this proof-carrying check to the {asset['tag']} asset evidence chain and mark the pre-install gate passed."))

    if verdict == "PROCEED":
        summary = f"PROCEED: {tag} ({asset['model']}) verified against PO line, approved submittal, FAT release, drawing zone {asset['zone_id']} and prerequisites."
    elif verdict == "HOLD":
        summary = "HOLD: " + " ".join(c.explanation for c in fails)[:420]
    else:
        miss = "; ".join(f"{c.category}" for c in unknown) or res.status
        summary = f"NEEDS_HUMAN_REVIEW ({reason}). Not guessing: unresolved -> {miss}."
    # rank next observations: those resolving the most checks first, de-duplicated
    seen, nobs = set(), []
    for n in sorted(unknown_obs, key=lambda x: -len(x.resolves)):
        if n.request not in seen:
            seen.add(n.request); nobs.append(n)

    out = InstallResult(
        request_id=eng.request_id("check_install"), tool="check_install", verdict=verdict, summary=summary,
        confidence=ConfidenceBreakdown(overall=overall, observation=c_obs, linking=c_link, corroboration=c_corr, human_handoff_required=verdict in ("HOLD", "NEEDS_HUMAN_REVIEW"), handoff_reason=reason),
        checks=checks, actions=actions, next_best_observations=nobs, reversibility=rev if verdict != "PROCEED" else None,
        privacy=eng.privacy_from([obs], device), resolution=res, asset=({k: asset[k] for k in ("tag", "model", "serial", "po_id", "po_line", "zone_id", "grid", "submittal_id", "install_task_id")} if asset else None),
        observed={k: {"value": r.value, "engines": r.engines, "conf": round(r.conf, 3), "level": level(r), "bbox": r.bbox} for k, r in f.items() if r.value},
    )
    engines = list(getattr(obs, "engines_used", []) or []) or sorted({e for r in f.values() for e in (r.engines or {})})
    out = eng.finish(out, ctx, t0, [f"ocr:{e}" for e in engines] or ["ocr"], stages)

    # ---- persist: observed reality goes in the ledger even when the verdict is HOLD
    owner = "MEP_SUPERINTENDENT"
    if "FAT_RELEASE" in {c.category for c in fails} and "LOCATION" not in {c.category for c in fails}:
        owner = "COMMISSIONING_AUTHORITY"
    sev = "IMMEDIATE" if verdict == "HOLD" and rev and rev.hours_remaining is not None and rev.hours_remaining <= 72 else ("HIGH" if verdict == "HOLD" else "NORMAL")
    eng.maybe_handoff(out, tag, owner, sev, {"verdict": verdict, "checks": {c.check_id: c.status for c in checks}})
    if asset and info.get("observed_zone") and out.resolution and out.resolution.status == "RESOLVED":
        out.ledger_seq = eng.ledger.append("ASSET_OBSERVED", asset["tag"], {"zone_id": info["observed_zone"], "image_id": img_id, "serial_confirmed": serial_confirmed, "grade": "A" if level(f.get("zone_marker")) == "EXACT2" else "B",
                                                                           "observed_at": eng.ledger.now(), "verdict": verdict, "source": f"check_install {out.request_id}"}, actor=device)
    else:
        out.ledger_seq = eng.ledger.append("INSTALL_CHECK", tag or "UNRESOLVED", {"verdict": verdict, "reason": reason, "image_id": img_id}, actor=device)
    return out
