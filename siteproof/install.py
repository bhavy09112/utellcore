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
from .schemas import (Action, CheckResult, ChecklistItem, Citation, ConfidenceBreakdown, GuidedRetake, InstallResult, NextObservation, Resolution, Reversibility)
from .retake import attach as attach_retakes, make as make_retake, quality_reason
from .util import alnum_key, confusable_distance, confusable_key, validate_synthetic_id

REQUIRED = ("IDENTITY", "SPEC", "SUBMITTAL_STATUS", "FAT_RELEASE", "LOCATION", "PREREQUISITES")
_SER_BASE = {"EXACT2": 1.0, "PASS2": 0.95, "CONF2": 0.9, "SINGLE": 0.6, "DISAGREE": 0.35}
_TAG_REL = {"EXACT2": 1.0, "PASS2": 0.95, "CONF2": 0.95, "SINGLE": 0.9, "DISAGREE": 0.4}
_MODEL_REL = {"EXACT2": 1.0, "PASS2": 0.95, "CONF2": 0.9, "SINGLE": 0.9, "DISAGREE": 0.3}
_SPEC_LINE = {"model": "MODEL", "voltage_v": "VOLTS", "freq_hz": "HZ", "capacity": "CAPACITY", "weight_kg": "WEIGHT"}
_DUAL_RE = re.compile(r"^\s*(\d{2,4})\s*V?\s*(?:/\s*(\d{2,4})\s*V?\s*)+$", re.I)


def _rating_set(value) -> set[int]:
    """'230/400' or '380/415 V' -> {230, 400} / {380, 415}: a dual-rated plate. Anything else -> set() (single value)."""
    s = str(value or "")
    if "/" not in s or not _DUAL_RE.match(s):
        return set()
    return {int(x) for x in re.findall(r"\d{2,4}", s)}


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
        if model is None:                      # factory / vendor spelling -> engineering model, exact bridge key only
            hit = store.bridge_lookup(mr.value)
            if hit and hit[0]["engineering_model"] in store.model_assets:
                model = hit[0]["engineering_model"]
                info["model_bridge"] = (hit[0]["bridge_id"], hit[1], hit[2])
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
    if usable(mr) and not usable(sr):
        # a PARTIAL model string (e.g. 'NX-90' with the rest painted over) that is the start of a bridge spelling:
        # it narrows the field but never names one unit. INSUFFICIENT_EVIDENCE, never a best guess, never 'unlisted'.
        pref = store.bridge_prefix(mr.value)
        tags = sorted({t for row, _, _ in pref for t in store.model_assets.get(row["engineering_model"], [])})
        if tags:
            info["partial_model"] = [(row["bridge_id"], fld, v) for row, fld, v in pref]
            return (Resolution(status="AMBIGUOUS", candidates=[{"tag": t, "serial": store.assets[t]["serial"]} for t in tags[:12]],
                               note=f"Partial model '{mr.value}' is the start of {', '.join(sorted({v for _, _, v in pref}))} (alias bridge "
                                    f"{', '.join(sorted({row['bridge_id'] for row, _, _ in pref}))}), which fits {len(tags)} registered units; "
                                    "a partial string is never resolved to one of them."), {**info, "pts": pts})
    return (Resolution(status="UNLISTED" if readable else "UNREADABLE",
                       note="Readable identifiers match no registered asset (possible undocumented change order or foreign item)."
                       if readable else "No identifier could be read reliably."), {**info, "pts": pts})


def detect_substitution(store, f: dict, res: Resolution) -> dict | None:
    """'Or-equal' substitution: the plate is CLEARLY readable (serial + model agreed by the engines), yet neither the serial
    nor the model is in the records (no exact, glyph-twin or alias-bridge match). If a printed tag names a scheduled slot,
    the unit is an unapproved substitute for that slot. Never fuzzy: HX-AC300 or HT-AC30O is not HT-AC300."""
    if res.status not in ("AMBIGUOUS", "UNLISTED"):
        return None
    sr, mr, tr = f.get("serial"), f.get("model"), f.get("tag")
    clean = ("EXACT2", "PASS2", "CONF2")
    if level(sr) not in clean or level(mr) not in clean:
        return None
    if sr.value in store.by_serial or store.twins.get(confusable_key(sr.value)):
        return None
    mk = confusable_key(mr.value)
    if any(confusable_key(m) == mk for m in store.model_assets) or store.bridge_lookup(mr.value) or store.bridge_prefix(mr.value):
        return None                                  # glyph slip of a known model / bridge spelling: not a substitution
    slot = store.alias_to_tag.get(alnum_key(tr.value)) if tr is not None and usable(tr) else None
    return {"slot": slot, "model": mr.value, "serial": sr.value, "manufacturer": (f.get("manufacturer").value if f.get("manufacturer") is not None else None)}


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
def _zone_of(store, read) -> str | None:
    if read is None or not read.value or not usable(read):
        return None
    k = alnum_key(read.value)
    return store.zone_alias.get(k) or next((z for kk, z in store.zone_alias.items() if confusable_key(kk) == confusable_key(k)), None)


def _printed_zones(store, obs) -> set[str]:
    """Every record zone whose id appears as a standalone printed line anywhere in the frame (any OCR engine).
    Used only to cross-check a zone anchor: a sign whose code and print disagree is a conflict, not a pass."""
    from .perception.parse_plate import ZONE_RE
    out = set()
    for ln in getattr(obs, "lines", None) or []:
        compact = re.sub(r"[^A-Z0-9-]", "", (ln.text or "").upper())
        if ZONE_RE.match(compact) and alnum_key(compact) in store.zone_alias:
            out.add(store.zone_alias[alnum_key(compact)])
    return out


def _anchor_of(shot, prefix: str):
    """Highest-confidence recognized anchor with this payload prefix ('ZONE:SITE' or 'TAG:...')."""
    if shot is None or shot.anchors is None:
        return None
    c = [a for a in shot.anchors.anchors if a.recognized and a.payload and a.payload.startswith(prefix)]
    return max(c, key=lambda a: a.confidence) if c else None


def _intake(eng: Engine, image, evidence, ctx):
    """-> (plate_shot, placard_shots, cargo_shots, notes). Legacy `image` is the plate shot (often a wide scene)."""
    from .intake import normalize_evidence
    items = normalize_evidence(evidence)
    if not image and not items:
        raise ValueError("check_install needs `image` (file path or base64) or an `evidence` bundle")
    notes: list[str] = []
    plates = [refs for typ, refs in items if typ == "nameplate_closeup"]
    if image:
        plates.insert(0, [image])
    placards = [refs for typ, refs in items if typ == "zone_placard"]
    cargo = [refs for typ, refs in items if typ == "cargo_wide"]
    if any(typ == "slip" for typ, _ in items):
        notes.append("slip evidence is not used by check_install (use check_delivery)")
    plate_role = "nameplate_closeup"
    if not plates:
        if not placards:
            raise ValueError("check_install needs a nameplate photo: `image` or an evidence item of type nameplate_closeup")
        plates, placards, plate_role = [placards[0]], placards[1:], "zone_placard"   # a wide placard shot with the plate in frame
        notes.append("no nameplate_closeup given: the nameplate was read from the zone_placard shot")
    plate_shot = eng.take_shot(plates[0], plate_role, ctx, anchors=True)
    if len(plates) > 1:
        notes.append(f"{len(plates) - 1} extra nameplate shot(s) ignored: one unit per check")
    placard_shots = [eng.take_shot(r, "zone_placard", ctx, anchors=True) for r in placards]
    cargo_shots = [eng.take_shot(r, "cargo_wide", ctx, anchors=True) for r in cargo]
    return plate_shot, placard_shots, cargo_shots, notes


def run(eng: Engine, image: str | None, zone_id: str | None, device_id: str | None, lift_weight_kg: float | None, evidence=None) -> InstallResult:
    t0 = time.perf_counter()
    store, stages, ctx = eng.store, {}, {}
    device = validate_synthetic_id(device_id, "device")
    plate_shot, placard_shots, cargo_shots, intake_notes = _intake(eng, image, evidence, ctx)
    shots = [plate_shot, *placard_shots, *cargo_shots]
    for k in ("privacy_ms", "quality_ms", "anchors_ms"):
        stages[k] = sum(s.timing_ms.get(k, 0.0) for s in shots)
    if plate_shot.rejected:
        return eng.rejected_result(InstallResult, "check_install", shots, ctx, t0, device)
    img_id = plate_shot.image_id
    t = time.perf_counter()
    obs = eng.perceive("plate")(plate_shot.prepared)
    plate_shot.evidence.ocr_run = True
    plate_shot.evidence.used_for.append("IDENTITY")
    placard_obs = []          # (shot, PlateObs) placard OCR: fallback for the zone, and cross-check of every zone anchor
    for s in placard_shots:
        if not s.rejected:
            placard_obs.append((s, eng.perceive("plate")(s.prepared)))
            s.evidence.ocr_run = True
    cargo_obs = []
    for s in cargo_shots:
        if not s.rejected:
            co = eng.perceive("cargo")(s.prepared)
            co.image_id = s.image_id
            cargo_obs.append((s, co))
            s.evidence.ocr_run = True
    plate_shot.evidence.notes.extend(intake_notes)
    stages["perception"] = (time.perf_counter() - t) * 1000
    f = obs.fields
    q = obs.quality
    qf = quality_factor(q.flags)
    t = time.perf_counter()

    res, info = resolve_identity(store, f)
    subst = detect_substitution(store, f, res)
    asset = store.assets.get(res.asset_tag) if res.asset_tag else None
    checks: list[CheckResult] = []
    unknown_obs: list[NextObservation] = []
    retakes: list = []
    zone_problem = None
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
            explanation=f"Linked via independent key(s): {', '.join(res.bridge_keys)}; link margin {res.margin:.2f}.{mism}"
                        + (f" Model spelling linked through alias bridge {info['model_bridge'][0]} ({info['model_bridge'][1]}={info['model_bridge'][2]})." if info.get("model_bridge") else ""),
            evidence_grade="A" if len(res.bridge_keys) >= 2 or level(f.get("serial")) == "EXACT2" else "B", confidence=res.margin,
            reason_code="SERIAL_TAG_MISMATCH" if status == "FAIL" else ("RESOLVED_VIA_ALIAS_BRIDGE" if info.get("model_bridge") else None),
            citations=[store.cite_schedule(asset["tag"]), *pre("serial", "tag", "model"),
                       *([store.cite_bridge(*info["model_bridge"])] if info.get("model_bridge") else [])]))
    else:
        txt = {"AMBIGUOUS": "Not enough independent keys to name a single registered unit.",
               "UNLISTED": "UNLISTED_ENTITY: readable identifiers match nothing in Amber's records.",
               "UNREADABLE": "No identifier readable.", "KEY_CONFLICT": "Printed identifiers contradict each other."}[res.status]
        rc = {"AMBIGUOUS": "IDENTITY_AMBIGUOUS", "UNLISTED": "UNLISTED_ENTITY", "UNREADABLE": "UNREADABLE_PLATE", "KEY_CONFLICT": "KEY_CONFLICT"}[res.status]
        if subst:
            txt = ("UNLISTED_ENTITY: the plate is clearly legible (" + f"model {subst['model']}, S/N {subst['serial']}" + ") but neither identifier is in the records"
                   + (f"; the printed tag names the scheduled slot {subst['slot']}." if subst["slot"] else "."))
            rc = "UNAPPROVED_SUBSTITUTION" if subst["slot"] else "UNLISTED_ENTITY"
        bridge_c = [store.cite_bridge(*k) for k in (info.get("partial_model") or [])[:2]]
        checks.append(CheckResult(check_id="CHK-IDENTITY", category="IDENTITY", status="FAIL" if res.status == "KEY_CONFLICT" else "UNKNOWN",
                                  expected="exactly one registered asset", observed=", ".join(f"{k}={f[k].value}" for k in ("tag", "serial", "model") if f.get(k) and f[k].value) or None,
                                  explanation=txt + " " + ("" if subst else res.note), evidence_grade="U", confidence=0.0, reason_code=rc,
                                  evidence_state="UNLISTED_ENTITY" if (subst or res.status == "UNLISTED") else None,
                                  citations=pre("serial", "tag", "model") + bridge_c))
        if subst and subst["slot"]:
            sa = store.assets[subst["slot"]]
            scur = store.current_rev(sa["submittal_id"])
            sitem = store.submittal_item(sa["submittal_id"], scur["rev"], sa["model"])[0] if scur else None
            checks.append(CheckResult(
                check_id="CHK-SUBSTITUTION", category="SUBSTITUTION", status="FAIL",
                expected=f"{sa['tag']}: {sa['manufacturer']} {sa['model']} per {sa['submittal_id']} {scur['rev'] if scur else '?'} (or an approved RFI / substitution submittal)",
                observed=f"{subst.get('manufacturer') or 'plate'} model {subst['model']}, S/N {subst['serial']}",
                explanation=(f"UNAPPROVED_SUBSTITUTION: a different model ({subst['model']}) wears the tag of {sa['tag']}, whose approved model is {sa['model']}. "
                             "Its ratings may be 'equal or better', but no RFI, change order or substitution submittal for it is in the records; "
                             "equivalence is an engineering decision, never a fuzzy string match."),
                evidence_grade="A" if level(f.get("model")) == "EXACT2" else "B", confidence=0.9, reason_code="UNAPPROVED_SUBSTITUTION", evidence_state="FAIL",
                citations=[store.cite_schedule(sa["tag"]), *([store.cite_submittal(sa["submittal_id"], scur["rev"], sitem["page"], f"Model: {sa['model']}")] if sitem else []),
                           *pre("model", "serial", "tag")]))
        if res.status in ("AMBIGUOUS", "UNREADABLE") and not subst:
            unknown_obs.append(NextObservation(
                request="Photograph the nameplate straight-on from about 0.5 m with no flash glare, so the S/N and TAG lines are fully legible.",
                resolves=["CHK-IDENTITY", "CHK-FAT_RELEASE", "CHK-SPEC"], discriminates=[c.get("tag", "?") for c in res.candidates][:4],
                why="Only a clean read of the serial/tag separates the candidate units; a wider shot would not."))
    serial_confirmed = False
    if asset:
        lvs = level(f.get("serial"))
        serial_confirmed = info.get("serial_tag") == asset["tag"] and (
            lvs in ("EXACT2", "PASS2", "CONF2") or (lvs != "DISAGREE" and "tag" in res.bridge_keys and info.get("serial_exact")))

    # ---- SPEC (against the *approved* submittal revision, text taken from the PDF when available)
    corr_agree, corr_total = 0, 0
    dual_rated = None             # (plate voltage string, approved voltage) when a dual-rated plate matched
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
            spec_bridge = None
            if comp[0][2] and comp[0][2] != comp[0][1]:          # plate spells the model differently: exact alias-bridge key only
                hit = store.bridge_lookup(f["model"].value)
                if hit and alnum_key(hit[0]["engineering_model"]) == comp[0][1]:
                    spec_bridge = (hit[0]["bridge_id"], hit[1], hit[2])
                    comp[0] = (comp[0][0], comp[0][1], comp[0][1], comp[0][3])
            fails, unk, oks = [], [], []
            fail_vals = {}
            weak: list[tuple[str, Any, Any]] = []      # contradicting reads from ONE engine only: never a HOLD, never a PASS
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
                vset = _rating_set(rd.value) if name == "voltage_v" else set()
                if len(vset) > 1:              # dual-rated plate ('230/400'): a match only if the approved value is a member
                    tol_ok = exp in vset
                    if tol_ok:
                        dual_rated = (rd.value, exp)
                else:
                    tol_ok = (abs(got - exp) <= 0.1 * exp) if name == "weight_kg" else (got == exp)
                if tol_ok:
                    oks.append(name); corr_agree += 1
                elif level(rd) not in ("EXACT2", "PASS2", "CONF2"):
                    # SINGLE (or DISAGREE) contradicting read: one engine's view (often a truncated / glared string) is not
                    # enough to stop work, and it is certainly not a match -> INSUFFICIENT_EVIDENCE + guided retake.
                    weak.append((name, rd, exp))
                    unk.append(name)
                    corr_total -= 1            # treated like an unreadable field: neither agreement nor contradiction
                else:
                    fails.append(f"{name}: plate {rd.value} vs approved {exp}")
                    fail_vals[name] = got
            spec_code, extra_cites = None, []
            if spec_bridge:
                extra_cites.append(store.cite_bridge(*spec_bridge))
            if fails:
                st, why = "FAIL", "Plate contradicts the approved submittal: " + "; ".join(fails)
                # revision drift: do the contradicted values equal a SUPERSEDED revision of the same submittal?
                for old in [r for r in store.submittals[asset["submittal_id"]]["revisions"] if r["status"] == "SUPERSEDED"]:
                    oi = next((i for i in old["items"] if i["model"] == asset["model"]), None)
                    if oi and all(str(oi.get(k)) not in ("", "None") and int(float(oi[k])) == v for k, v in fail_vals.items() if k in ("voltage_v", "freq_hz"))                             and fail_vals and set(fail_vals) <= {"voltage_v", "freq_hz"}:
                        co = store.superseding_change_order(asset["submittal_id"], old["rev"])
                        spec_code = "SUPERSEDED_SUBMITTAL_REVISION"
                        why += (f". The plate matches superseded revision {asset['submittal_id']} {old['rev']}"
                                + (f", which change order {co['co_id']} ({co['date']}) replaced with {cur['rev']}" if co else f"; current approved revision is {cur['rev']}")
                                + ": the unit was built to the old specification.")
                        extra_cites.append(store.cite_submittal(asset["submittal_id"], old["rev"], oi["page"], f"Model: {asset['model']}"))
                        if co:
                            extra_cites.append(store.cite_change_order(co["co_id"]))
                        break
            elif unk:
                st, why = "UNKNOWN", "Unreadable / unreliable on the plate: " + ", ".join(unk) + " (a missing read is not a match)."
                if weak:
                    spec_code = "INSUFFICIENT_EVIDENCE"
                    why += (" Single-engine mismatch: " + "; ".join(f"{n}: plate {r.value} vs approved {e} (read by one engine only)" for n, r, e in weak)
                            + ". One reader's string is not enough to stop work, and it is not a match either; retake that line.")
            else:
                st, why = "PASS", "Model, voltage and frequency on the plate match the approved submittal."
            if fails and weak:
                why += " Also unconfirmed (one engine only): " + ", ".join(n for n, _, _ in weak) + "."
            if dual_rated and st != "FAIL":
                why += f" Dual-rated plate ({dual_rated[0]} V includes the approved {dual_rated[1]} V): confirm the connection configuration on site."
            if weak and not fails:
                n0, r0, _ = weak[0]
                lbl = _SPEC_LINE.get(n0, n0)
                retakes.append(GuidedRetake(
                    needed_shot="nameplate_closeup", reason_code="LOW_RES", image_id=img_id,
                    target_bbox=[int(v) for v in r0.bbox] if getattr(r0, "bbox", None) else None, resolves=["CHK-SPEC"],
                    worker_instruction=(f"The {lbl} line was read by only one reader and does not match the records: step closer and "
                                        f"shoot just the {lbl} line square-on, flash off, tilted slightly so there is no glare.")))
            if spec_bridge:
                why += f" Plate model {f['model'].value} equals {asset['model']} through alias bridge {spec_bridge[0]} ({spec_bridge[1]}={spec_bridge[2]})."
            checks.append(CheckResult(
                check_id="CHK-SPEC", category="SPEC", status=st,
                expected=f"{asset['model']} {item['voltage_v']} V / {item['freq_hz']} Hz / {item['capacity']}",
                observed=f"model={f['model'].value} {f['voltage_v'].value} V {f['freq_hz'].value} Hz" if f.get("model") and f["model"].value else None,
                explanation=why + f" (spec source: {src.upper()})", evidence_grade="A" if st == "PASS" and all(level(f.get(k)) == "EXACT2" for k in ("model", "voltage_v", "freq_hz")) else ("B" if st != "UNKNOWN" else "U"),
                confidence=0.0, reason_code=spec_code,
                citations=[store.cite_submittal(asset["submittal_id"], cur["rev"], item["page"], f"Model: {asset['model']}"), *extra_cites, *pre("model", "voltage_v", "freq_hz")]))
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
                sub_code = None
                if rrec is None or rrec["status"] != "APPROVED":
                    st = "FAIL"
                    sub_code = "SUPERSEDED_SUBMITTAL_REVISION" if rrec and rrec["status"] == "SUPERSEDED" else "SUBMITTAL_NOT_APPROVED"
                    co = store.superseding_change_order(asset["submittal_id"], rev) if rrec else None
                    if co:
                        why_co = f" Superseded by change order {co['co_id']} ({co['date']})."
                        cite.append(store.cite_change_order(co["co_id"]))
                    else:
                        why_co = ""
                    why = f"Approval tag cites {asset['submittal_id']} {rev}, which is {rrec['status'] if rrec else 'not on record'}; current approved revision is {cur['rev']}." + why_co
                    if rrec:
                        cite.append(Citation(source_type="SUBMITTAL", id=f"{asset['submittal_id']} {rev}", ref=f"Page {rrec['items'][0]['page']}"))
                else:
                    st, why = "PASS", f"Approval tag {asset['submittal_id']} {rev} equals the current approved revision."
                if not agreed:
                    why += " (Engines disagreed on other characters of the tag; the revision token itself was read identically by all engines.)"
                checks.append(CheckResult(check_id="CHK-SUBMITTAL_STATUS", category="SUBMITTAL_STATUS", status=st, expected=f"{asset['submittal_id']} {cur['rev']} (APPROVED)",
                                          observed=ap.value, explanation=why, evidence_grade=_grade(ap) if agreed else "B", confidence=max(trust(ap), 0.85 if st == "FAIL" else 0.6),
                                          reason_code=sub_code, citations=cite + pre("approval_tag")))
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
                                      evidence_grade="U", reason_code="SERIAL_UNCONFIRMED", citations=[fcite] if fcite else []))
            unknown_obs.append(NextObservation(request="Photograph the S/N line only (macro, no flash, 15 degree tilt if glare appears).", resolves=["CHK-FAT_RELEASE", "CHK-IDENTITY"],
                                               why="FAT release is bound to the serial; every other attribute can be right and the unit still be unreleased."))
        elif fr is None:
            checks.append(CheckResult(check_id="CHK-FAT_RELEASE", category="FAT_RELEASE", status="UNKNOWN", expected="L1 FAT SIGNED_RELEASED",
                                      observed="no FAT register entry for this serial", explanation="No factory-acceptance record exists for this serial. Absence of a record is not a release.",
                                      evidence_grade="U", reason_code="NO_FAT_RECORD", citations=[store.cite_schedule(asset["tag"])]))
        else:
            st = {"SIGNED_RELEASED": "PASS", "CONDITIONAL_HOLD": "FAIL"}.get(fr["status"], "UNKNOWN")
            punch = "; ".join(f"{p['punch_id']}: {p['text']}" for p in fr["open_punch"])
            checks.append(CheckResult(check_id="CHK-FAT_RELEASE", category="FAT_RELEASE", status=st, expected="SIGNED_RELEASED", observed=fr["status"] + (f" ({punch})" if punch else ""),
                                      explanation=f"FAT register status for S/N {asset['serial']}: {fr['status']}.", evidence_grade="C", confidence=0.95 if serial_confirmed else 0.5,
                                      reason_code="FAT_NOT_RELEASED" if st == "FAIL" else None,
                                      citations=[fcite] if fcite else []))

        # ---- LOCATION
        # sources, strongest first: zone anchor (QR/AprilTag, exact payload) > printed placard (OCR) > device-reported zone_id.
        # An anchor is used only when it is unambiguous AND names a zone in the loaded records; any disagreement between
        # sources makes LOCATION UNKNOWN (ask for another photo), never a pass.
        zr = f.get("zone_marker")
        placard = _zone_of(store, zr)
        placard_img = img_id
        zcite = lambda: [c for c in [_photo(placard_img, "zone_marker", zr)] if c]  # noqa: E731
        for s, po_ in placard_obs:                     # placard shots: OCR fallback / cross-check
            z2 = _zone_of(store, po_.fields.get("zone_marker"))
            if z2 and placard and z2 != placard:
                zone_problem = zone_problem or ("ZONE_ANCHOR_CONFLICT", f"two printed placards read {placard} and {z2}", s)
            if z2 and not placard:
                placard, zr, placard_img = z2, po_.fields.get("zone_marker"), s.image_id
        anchor_zone, anchor_hit = None, None
        for s in shots:
            a = s.anchors
            if a is None or s.rejected:
                continue
            if a.conflict and any(d.startswith("CONFLICTING_ZONES") for d in a.conflict_detail):
                zone_problem = ("ZONE_ANCHOR_CONFLICT", "two different zone codes decoded in one photo: " + ", ".join(a.zone_candidates), s)
                continue
            if a.observed_zone:
                rz = store.zone_alias.get(alnum_key(a.observed_zone))
                if rz is None:
                    zone_problem = zone_problem or ("ZONE_ANCHOR_UNKNOWN", f"zone code {a.observed_zone} is not a zone in the project records", s)
                elif anchor_zone and rz != anchor_zone:
                    zone_problem = ("ZONE_ANCHOR_CONFLICT", f"zone codes in different photos disagree: {anchor_zone} vs {rz}", s)
                elif not anchor_zone:
                    anchor_zone, anchor_hit = rz, (s, _anchor_of(s, "ZONE:"))
        if anchor_zone and placard and placard != anchor_zone:
            zone_problem = ("ZONE_ANCHOR_CONFLICT", f"the zone code says {anchor_zone} but the printed placard reads {placard}", anchor_hit[0])
        elif anchor_zone and not zone_problem:
            printed = _printed_zones(store, obs) | {z for _, po_ in placard_obs for z in _printed_zones(store, po_)}
            if printed - {anchor_zone}:
                zone_problem = ("ZONE_ANCHOR_CONFLICT", f"the zone code says {anchor_zone} but the photo also shows the printed zone "
                                + ", ".join(sorted(printed - {anchor_zone})), anchor_hit[0])
        param = None
        if zone_id:
            param = store.zone_alias.get(alnum_key(zone_id))
        lc: list[Citation] = []
        if zone_problem:
            code, why, s = zone_problem
            checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", expected=asset["zone_id"],
                                      observed=why, explanation=f"{code}: {why}. Location cannot be established from contradictory or unknown zone evidence.",
                                      evidence_grade="U", reason_code=code, citations=[*zcite(), *([eng.cite_anchor(s.image_id, _anchor_of(s, "ZONE:"))] if code != "ZONE_ANCHOR_UNKNOWN" and s is not None and _anchor_of(s, "ZONE:") else [])]))
            unknown_obs.append(NextObservation(request="Retake a wide photo that shows the room placard (QR sign) and the unit together.", resolves=["CHK-LOCATION"],
                                               why="Zone evidence disagrees or is not in the records."))
            retakes.append(make_retake("zone_placard", code, image_id=s.image_id if s else None,
                                       target_bbox=(_anchor_of(s, "ZONE:").bbox if s is not None and _anchor_of(s, "ZONE:") else None), resolves=["CHK-LOCATION"]))
        elif anchor_zone:
            s, an = anchor_hit
            if param and param != anchor_zone:
                checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", expected=asset["zone_id"], observed=f"zone anchor {anchor_zone} vs reported {param}",
                                          explanation="Reported zone and the zone code in the photo disagree; location cannot be established.", evidence_grade="U",
                                          reason_code="CONFLICTING_LOCATION_SOURCES",
                                          citations=[eng.cite_anchor(s.image_id, an)] if an else []))
                unknown_obs.append(NextObservation(request="Retake a wide photo that shows the room placard and the unit together.", resolves=["CHK-LOCATION"], why="Two location sources disagree."))
            else:
                ok = anchor_zone == asset["zone_id"]
                agree = " and the printed placard agrees" if placard == anchor_zone else ""
                basis = f"zone anchor {an.payload} ({an.kind}, decoded locally){agree}" if an else "zone anchor"
                lc = [store.cite_zone(anchor_zone), *([eng.cite_anchor(s.image_id, an)] if an else []), *(zcite() if placard == anchor_zone else [])]
                dc = store.cite_drawing(asset["tag"])
                checks.append(CheckResult(
                    check_id="CHK-LOCATION", category="LOCATION", status="PASS" if ok else "FAIL", expected=f"{asset['zone_id']} (grid {asset['grid']})", observed=anchor_zone,
                    explanation=(f"Observed in {anchor_zone} via {basis}; approved zone is {asset['zone_id']}." if not ok else f"Observed in {anchor_zone} via {basis}, matching the approved zone."),
                    evidence_grade="A", confidence=round(an.confidence if an else 0.9, 3), reason_code=None if ok else "WRONG_LOCATION",
                    citations=[c for c in [dc, store.cite_schedule(asset["tag"]), *lc] if c]))
                info["observed_zone"], info["zone_grade"] = anchor_zone, "A"
                s.evidence.used_for.append("LOCATION:anchor")
        elif placard and param and placard != param:
            checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", expected=asset["zone_id"], observed=f"placard {placard} vs reported {param}",
                                      explanation="Reported zone and the placard in the photo disagree; location cannot be established.", evidence_grade="U",
                                      reason_code="CONFLICTING_LOCATION_SOURCES", citations=zcite()))
            unknown_obs.append(NextObservation(request="Retake a wide photo that shows the room placard and the unit together.", resolves=["CHK-LOCATION"], why="Two location sources disagree."))
        elif placard or param:
            obs_zone = placard or param
            basis = "room placard in the photo" if placard else "zone reported by the field device (not visually confirmed)"
            lc = [store.cite_zone(obs_zone), *zcite()]
            dc = store.cite_drawing(asset["tag"])
            ok = obs_zone == asset["zone_id"]
            checks.append(CheckResult(
                check_id="CHK-LOCATION", category="LOCATION", status="PASS" if ok else "FAIL", expected=f"{asset['zone_id']} (grid {asset['grid']})", observed=obs_zone,
                explanation=(f"Observed in {obs_zone} via {basis}; approved zone is {asset['zone_id']}." if not ok else f"Observed in {obs_zone} via {basis}, matching the approved zone."),
                evidence_grade=("A" if level(zr) == "EXACT2" else "B") if placard else "D", confidence=trust(zr) if placard else 0.7,
                reason_code=None if ok else "WRONG_LOCATION",
                citations=[c for c in [dc, store.cite_schedule(asset["tag"]), *lc] if c]))
            info["observed_zone"] = obs_zone
            if placard:
                (next((x for x in shots if x.image_id == placard_img), plate_shot)).evidence.used_for.append("LOCATION:placard_ocr")
        else:
            checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", expected=f"{asset['zone_id']} (grid {asset['grid']})",
                                      explanation="LOCATION_CHECK: INSUFFICIENT_EVIDENCE. The nameplate proves what the unit is, not where it stands, and no placard or zone was supplied.",
                                      evidence_grade="U", reason_code="LOCATION_NOT_OBSERVED", citations=[c for c in [store.cite_drawing(asset["tag"])] if c]))
            unknown_obs.append(NextObservation(request="Take one wide photo that includes the room placard (or pass zone_id) with the unit in frame.", resolves=["CHK-LOCATION"],
                                               why="Placement can only be judged against the room the unit is physically in."))
            undec = next((x for x in shots if x.anchors is not None and x.anchors.undecoded_qr), None)
            retakes.append(make_retake("zone_placard", "QR_UNDECODED" if undec else "ZONE_ANCHOR_MISSING", image_id=undec.image_id if undec else None,
                                       resolves=["CHK-LOCATION"]))

        # ---- PREREQUISITES
        task = store.tasks.get(asset["install_task_id"])
        if task and task.get("prerequisites"):
            sub = [(p, *_task_prereq(store, p)) for p in task["prerequisites"]]
            st = "FAIL" if any(s == "FAIL" for _, s, _, _ in sub) else ("UNKNOWN" if any(s == "UNKNOWN" for _, s, _, _ in sub) else "PASS")
            checks.append(CheckResult(check_id="CHK-PREREQUISITES", category="PREREQUISITES", status=st, expected=f"all of {task['prerequisites']} complete with fresh evidence",
                                      observed="; ".join(f"{p}={s}" for p, s, _, _ in sub), explanation=" | ".join(why for _, _, why, _ in sub), evidence_grade="B" if st == "PASS" else "U",
                                      reason_code={"FAIL": "PREREQUISITE_INCOMPLETE", "UNKNOWN": "STALE_EVIDENCE"}.get(st),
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
                                      confidence=0.8, reason_code=None if ok else "WEIGHT_INCONSISTENT", citations=[store.cite_submittal(asset["submittal_id"], cur["rev"], item["page"])]))
    else:
        checks.append(CheckResult(check_id="CHK-LOCATION", category="LOCATION", status="UNKNOWN", explanation="Location cannot be judged for an unidentified unit.", evidence_grade="U"))

    # ---- GATE TAG (optional corroboration): a TAG:SP-xxxx sticker in frame must agree with its ledger binding.
    # No tag visible is NOT a failure. A tag that was never bound, or that points at another unit, is never a pass.
    gate_tag = None
    tag_hits = [(s_, _anchor_of(s_, "TAG:")) for s_ in shots if not s_.rejected and s_.anchors is not None and (s_.anchors.physical_tag_id or
                any(d.startswith("CONFLICTING_TAGS") for d in s_.anchors.conflict_detail))]
    if tag_hits:
        ids = sorted({x for s_, _ in tag_hits for x in (s_.anchors.tag_candidates or [])})
        s_, an = tag_hits[0]
        tcite = [eng.cite_anchor(s_.image_id, an)] if an else []
        if len(ids) > 1:
            checks.append(CheckResult(check_id="CHK-GATE_TAG", category="GATE_TAG", status="UNKNOWN", expected="one gate tag on this unit", observed=", ".join(ids),
                                      explanation="More than one gate tag is visible; it cannot be told which one is on this unit.", evidence_grade="U", reason_code="MULTIPLE_TAGS", citations=tcite))
            gate_tag = {"tag_ids": ids, "status": "MULTIPLE_TAGS"}
        else:
            tid = ids[0]
            b = eng.ledger.tag_binding(tid)
            s_.evidence.used_for.append("GATE_TAG")
            if b is None:
                checks.append(CheckResult(check_id="CHK-GATE_TAG", category="GATE_TAG", status="UNKNOWN", expected="a gate tag bound at delivery", observed=f"TAG:{tid}",
                                          explanation=f"UNBOUND_TAG: gate tag {tid} was never bound to a delivery in this project's ledger; it proves nothing about this unit.",
                                          evidence_grade="U", reason_code="UNBOUND_TAG", citations=tcite))
                gate_tag = {"tag_id": tid, "status": "UNBOUND_TAG"}
            else:
                bcite = Citation(source_type="TAG_BINDING", id=tid, ref=f"ledger seq {b['event_seq']}: {b['po_id']} line {b['po_line']}"
                                 + (f", asset {b['asset_tag']}" if b.get("asset_tag") else "") + (f", S/N {b['serial']}" if b.get("serial") else ""))
                gate_tag = {"tag_id": tid, "binding": {k: b.get(k) for k in ("po_id", "po_line", "asset_tag", "serial", "event_seq")}}
                if not asset:
                    checks.append(CheckResult(check_id="CHK-GATE_TAG", category="GATE_TAG", status="UNKNOWN", expected=f"{b.get('asset_tag') or b['po_id']} (bound)",
                                              observed="unit not identified from the nameplate", explanation=f"Gate tag {tid} is bound to {b.get('asset_tag') or (b['po_id'] + ' line ' + str(b['po_line']))}, "
                                              "but the nameplate did not identify a unit to compare it with (the tag alone is not used to name the unit).",
                                              evidence_grade="U", citations=[bcite, *tcite]))
                    gate_tag["status"] = "NOT_COMPARED"
                else:
                    plate_serial = f["serial"].value if f.get("serial") is not None and level(f.get("serial")) in ("EXACT2", "PASS2", "CONF2") else None
                    why = []
                    if b.get("asset_tag") and b["asset_tag"] != asset["tag"]:
                        why.append(f"tag bound to {b['asset_tag']} but the nameplate identifies {asset['tag']}")
                    if b.get("serial") and plate_serial and confusable_key(b["serial"]) != confusable_key(plate_serial):
                        why.append(f"tag bound to S/N {b['serial']} but the plate reads S/N {plate_serial}")
                    if not b.get("asset_tag") and (b["po_id"], int(b["po_line"])) != (asset["po_id"], int(asset["po_line"])):
                        why.append(f"tag bound to {b['po_id']} line {b['po_line']} but {asset['tag']} belongs to {asset['po_id']} line {asset['po_line']}")
                    pc = pre("serial", "tag", "model")
                    if why:
                        checks.append(CheckResult(check_id="CHK-GATE_TAG", category="GATE_TAG", status="FAIL", expected=f"{b.get('asset_tag') or b['po_id']} (bound at the gate)",
                                                  observed=f"nameplate: {asset['tag']}" + (f" S/N {plate_serial}" if plate_serial else ""),
                                                  explanation="TAG_NAMEPLATE_MISMATCH: " + "; ".join(why) + ". The crate/unit and its gate tag have been separated or swapped.",
                                                  evidence_grade="A", confidence=0.9, reason_code="TAG_NAMEPLATE_MISMATCH", citations=[bcite, *tcite, *pc, store.cite_schedule(asset["tag"])]))
                        gate_tag["status"] = "TAG_NAMEPLATE_MISMATCH"
                    else:
                        checks.append(CheckResult(check_id="CHK-GATE_TAG", category="GATE_TAG", status="PASS", expected=f"{b.get('asset_tag') or b['po_id']} (bound at the gate)",
                                                  observed=f"nameplate: {asset['tag']}", explanation=f"Gate tag {tid} decoded in the photo is bound to this unit's delivery (independent corroboration).",
                                                  evidence_grade="A", confidence=0.9, citations=[bcite, *tcite, *pc]))
                        gate_tag["status"] = "CONSISTENT"
                        corr_agree += 1
                        corr_total += 1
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
    if subst and subst["slot"]:
        # contradiction, not ambiguity: the tag places the plate in a scheduled slot and every clean identifier disagrees with it
        c_link, c_corr = round(trust(f.get("tag")), 3), 1.0
        overall = composite(c_obs, c_link, c_corr)
    if subst and subst["slot"] and overall >= T_HOLD:
        verdict, reason = "HOLD", "UNAPPROVED_SUBSTITUTION"
    elif res.status in ("AMBIGUOUS", "UNLISTED", "UNREADABLE"):
        verdict, reason = "NEEDS_HUMAN_REVIEW", {"AMBIGUOUS": "IDENTITY_AMBIGUOUS", "UNLISTED": "UNLISTED_ENTITY", "UNREADABLE": "UNREADABLE_PLATE"}[res.status]
    elif fails:
        verdict, reason = ("HOLD", "+".join(c.category for c in fails)) if overall >= T_HOLD else ("NEEDS_HUMAN_REVIEW", "POSSIBLE_HOLD_LOW_CONFIDENCE")
    elif unknown:
        verdict, reason = "NEEDS_HUMAN_REVIEW", "INSUFFICIENT_EVIDENCE:" + "+".join(c.category for c in unknown)
    elif overall >= T_PROCEED:
        verdict = "PROCEED"
    else:
        verdict, reason = "NEEDS_HUMAN_REVIEW", "CONFIDENCE_BELOW_PROCEED_THRESHOLD"
    if reason and "GATE_TAG" in reason:
        gt = next(c for c in checks if c.category == "GATE_TAG")
        reason = reason.replace("GATE_TAG", "TAG_NAMEPLATE_MISMATCH" if gt.status == "FAIL" else (gate_tag or {}).get("status", "GATE_TAG"))
        if reason == "INSUFFICIENT_EVIDENCE:UNBOUND_TAG":
            reason = "UNBOUND_TAG"
    rejected = [s_ for s_ in shots if s_.rejected]
    if rejected and verdict == "PROCEED":
        verdict, reason = "NEEDS_HUMAN_REVIEW", "PRIVACY_REJECTED"

    # ---- guided retake (machine-readable): privacy first, then the serial, then the zone evidence
    if verdict == "NEEDS_HUMAN_REVIEW" or rejected:
        pre_rt = [make_retake(s_.role, "PRIVACY_REJECTED", image_id=s_.image_id) for s_ in rejected]
        sr = f.get("serial")
        if (res.status in ("AMBIGUOUS", "UNREADABLE") or (asset and not serial_confirmed)) and level(sr) not in ("EXACT2", "PASS2", "CONF2"):
            q = plate_shot.quality
            glare_hit = any(n.startswith("glare_overlap") for n in (getattr(sr, "notes", None) or [])) or (q is not None and q.glare_bbox is not None)
            sb = list(sr.bbox) if sr is not None and sr.bbox else None
            if glare_hit:
                tb = list(q.glare_bbox) if q is not None and q.glare_bbox else sb
                if tb and sb:       # the area to re-capture: the serial line and the glare blob that hides it
                    tb = [min(tb[0], sb[0]), min(tb[1], sb[1]), max(tb[2], sb[2]), max(tb[3], sb[3])]
                pre_rt.append(make_retake("nameplate_closeup", "GLARE_ON_SERIAL", image_id=img_id, target_bbox=tb, resolves=["CHK-IDENTITY", "CHK-FAT_RELEASE"]))
            else:
                pre_rt.append(make_retake("nameplate_closeup", quality_reason(q) or "SERIAL_UNREADABLE", image_id=img_id, target_bbox=sb,
                                          resolves=["CHK-IDENTITY", "CHK-FAT_RELEASE"]))
        retakes[:0] = pre_rt
    else:
        retakes = []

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
    if subst:
        actions.append(Action(action_code="SUBMIT_RFI_SUBSTITUTION_REQUEST", owner_role="PROJECT_ENGINEER", priority="HIGH", requires_human_approval=True,
                              instruction=(f"Do not install. Raise an RFI / substitution request for {subst['model']} (S/N {subst['serial']})"
                                           + (f" as an 'or-equal' to the approved {store.assets[subst['slot']]['model']} for {subst['slot']}" if subst["slot"] else "")
                                           + "; installation waits for an approved submittal or change order."),
                              payload={"observed_model": subst["model"], "observed_serial": subst["serial"], "slot": subst["slot"]}))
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
        if subst and subst["slot"]:
            summary += f" Possible unapproved substitution for {subst['slot']} (model {subst['model']}); confidence too low to hold."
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
        gate_tag=gate_tag,
    )
    for s_, co in cargo_obs:     # crate labels in a cargo_wide shot are reported (observables), not used to decide
        s_.evidence.notes.append("crate labels read: " + (", ".join(f"{lb.sku.value or '?'} S/N {lb.serial.value or '-'}" for lb in co.labels) or "none"))
    if verdict != "PROCEED":
        cl = [ChecklistItem(item_id="CL-DAMAGE", text=f"Confirm no visible damage to {tag or 'the unit'} and its crate before any rigging.", applies_to=tag,
                            basis="Physical damage is never detected automatically by utellcore; only a person can confirm it.")]
        if subst:
            cl.append(ChecklistItem(item_id="CL-SUBSTITUTION", text="Confirm with the engineer of record whether an RFI / substitution approval exists outside the loaded records.",
                                    applies_to=subst["slot"], basis="An off-system approval would not be visible to the engine."))
        out.human_checklist = cl
    if dual_rated:
        out.human_checklist = [*out.human_checklist, ChecklistItem(
            item_id="CL-DUAL-VOLTAGE", applies_to=tag,
            text=f"Dual-rated plate ({dual_rated[0]} V): confirm on site that {tag or 'the unit'} is connected for the approved {dual_rated[1]} V.",
            basis="The plate lists several voltages; which one the unit is wired for is a physical connection utellcore cannot see.")]
    eng.attach_intake(out, shots)
    attach_retakes(out, retakes)
    engines = list(getattr(obs, "engines_used", []) or []) or sorted({e for r in f.values() for e in (r.engines or {})})
    out = eng.finish(out, ctx, t0, [f"ocr:{e}" for e in engines] or ["ocr"], stages)

    # ---- persist: observed reality goes in the ledger even when the verdict is HOLD
    owner = "MEP_SUPERINTENDENT"
    if "FAT_RELEASE" in {c.category for c in fails} and "LOCATION" not in {c.category for c in fails}:
        owner = "COMMISSIONING_AUTHORITY"
    sev = "IMMEDIATE" if verdict == "HOLD" and rev and rev.hours_remaining is not None and rev.hours_remaining <= 72 else ("HIGH" if verdict == "HOLD" else "NORMAL")
    eng.maybe_handoff(out, tag, owner, sev, {"verdict": verdict, "checks": {c.check_id: c.status for c in checks}})
    if asset and info.get("observed_zone") and out.resolution and out.resolution.status == "RESOLVED":
        out.ledger_seq = eng.ledger.append("ASSET_OBSERVED", asset["tag"], {"zone_id": info["observed_zone"], "image_id": img_id, "serial_confirmed": serial_confirmed, "grade": "A" if info.get("zone_grade") == "A" or level(zr) == "EXACT2" else "B",
                                                                           "observed_at": eng.ledger.now(), "verdict": verdict, "source": f"check_install {out.request_id}"}, actor=device)
    else:
        out.ledger_seq = eng.ledger.append("INSTALL_CHECK", tag or "UNRESOLVED", {"verdict": verdict, "reason": reason, "image_id": img_id}, actor=device)
    return out
