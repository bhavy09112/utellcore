"""log_site_note: decisions made out loud on a site walk -> typed, timestamped, source-cited events,
checked against what the records say. Speech is transcribed locally; no speaker identity is ever computed or stored."""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import wave
from datetime import timedelta
from pathlib import Path

from .engine import AUDIO_EXT, T_HOLD, Engine, composite, parse_when
from .inputs import resolve_audio
from .schemas import (Action, CheckResult, Citation, ConfidenceBreakdown, NextObservation, NoteEvent, NoteResult, Privacy)
from .util import alnum_key, spoken_to_compact, validate_synthetic_id

TRIGGERS = [
    ("DAMAGE_REPORT", r"\b(crush\w*|damag\w*|dent\w*|broken|cracked)\b"),
    ("INSTALL_HOLD", r"\b(hold|do not (?:set|install|rig)|don't (?:set|install|rig)|stop work|halt)\b"),
    ("DELAY", r"\b(delay\w*|late|pushed|slipp\w+|postponed)\b"),
    ("SPEC_SUBSTITUTION", r"\b(substitut\w*|swap\w*|instead of|replaced with)\b"),
    ("DELIVERY_SHORT", r"\b(short|missing|left on the truck)\b"),
    ("RELOCATION", r"\b(moving|move|moved|relocat\w+|shift\w*)\b"),
]
DEICTIC = re.compile(r"\b(that|this|those|these|the other|over there|it|them)\b")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_model = None
_MODEL_LOCK = threading.Lock()


def _whisper():
    """Lazy singleton: faster-whisper is imported and the model loaded on the first audio note only (thread-safe, once per process)."""
    global _model
    if _model is None:
        with _MODEL_LOCK:
            if _model is None:
                from faster_whisper import WhisperModel
                _model = WhisperModel(os.environ.get("SITEPROOF_WHISPER", "base.en"), device="cpu", compute_type="int8")
    return _model


def _load_wav(path: str):
    import numpy as np
    with wave.open(path, "rb") as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        raw = w.readframes(n)
    a = np.frombuffer(raw, dtype=np.int16).astype("float32") / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        idx = np.linspace(0, len(a) - 1, int(len(a) * 16000 / sr))
        a = np.interp(idx, np.arange(len(a)), a).astype("float32")
    return a, len(a) / 16000.0


def transcribe(eng: Engine, path: str) -> tuple[list[dict], float]:
    """Word-level timestamps + probabilities; cached by content hash so a restart does not re-run the model."""
    h = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    hit = eng.ledger.kv_get("stt:" + h)
    audio, dur = _load_wav(path)
    if hit:
        return hit, dur
    segs, _ = _whisper().transcribe(audio, language="en", word_timestamps=True, beam_size=5, vad_filter=False)
    words = []
    for s in segs:
        for w in (s.words or []):
            words.append({"w": w.word.strip(), "t0": round(w.start, 2), "t1": round(w.end, 2), "p": round(float(w.probability), 3)})
    eng.ledger.kv_set("stt:" + h, words)
    return words, dur


def sentences(words: list[dict]) -> list[dict]:
    out, cur = [], []
    for w in words:
        cur.append(w)
        if re.search(r"[.?!]$", w["w"]):
            out.append(cur); cur = []
    if cur:
        out.append(cur)
    return [{"text": " ".join(x["w"] for x in s), "t0": s[0]["t0"], "t1": s[-1]["t1"], "p": sum(x["p"] for x in s) / len(s)} for s in out]


def link_entities(store, text: str) -> dict:
    comp = spoken_to_compact(text)
    toks = [t.upper() for t in re.findall(r"[A-Za-z0-9]+", comp)]
    ents: dict = {"tags": [], "zones": [], "po": None, "line": None, "drawing": None, "floors": []}
    for i in range(len(toks)):
        for n in (1, 2, 3):
            k = "".join(toks[i:i + n])
            tag = store.alias_to_tag.get(k)
            if tag and tag not in ents["tags"]:
                ents["tags"].append(tag)
            if re.fullmatch(r"[A-Z]\d{3}", k) and k[0] in "MEP" and any(d.replace("-", "") == k for d in store.drawings):
                ents["drawing"] = next(d for d in store.drawings if d.replace("-", "") == k)
    low = comp.lower()
    m = re.search(r"(?:\bpo\b|purchase order)\s*(?:2026\s*)?0?(\d{3,4})\b", low)
    if m:
        want = m.group(1).zfill(4)
        po = next((p for p in store.pos if p.endswith(want)), None)
        ents["po"] = po
    m = re.search(r"\bline\s+(\d+)", low)
    if m:
        ents["line"] = int(m.group(1))
    for zid, z in store.zones.items():
        for al in [zid, *z.get("aliases", [])]:
            if spoken_to_compact(al).lower() in low:
                if zid not in ents["zones"]:
                    ents["zones"].append(zid)
    m = re.search(r"\blevel\s+(\d)\b", low)
    if m:
        ents["floors"].append("L" + m.group(1))
    return ents


def _floor_zone(store, floor: str) -> str | None:
    z = [k for k, v in store.zones.items() if v["floor"] == floor and v["kind"] == "install"]
    return z[0] if len(z) == 1 else None


def _weekday_date(store, low: str):
    for i, d in enumerate(WEEKDAYS):
        if re.search(rf"\b{d}\b", low):
            base = store.as_of.date()
            delta = (i - base.weekday()) % 7 or 7
            return base + timedelta(days=delta)
    return None


def run(eng: Engine, audio: str | None, transcript: str | None, device_id: str | None, zone_id: str | None) -> NoteResult:
    t0 = time.perf_counter()
    store, ledger, stages, ctx = eng.store, eng.ledger, {}, {"audio": {}}
    device = validate_synthetic_id(device_id, "device")
    models, words, dur, source, afile = [], [], 0.0, "", "typed-transcript"
    t = time.perf_counter()
    if audio:
        path = resolve_audio(store, audio)
        afile = Path(path).name
        try:
            words, dur = transcribe(eng, path)
            source, models = "faster-whisper base.en (local, CPU int8)", ["asr:faster-whisper-base.en"]
        except Exception as e:  # noqa: BLE001
            out = NoteResult(request_id=eng.request_id("log_site_note"), tool="log_site_note", verdict="NEEDS_HUMAN_REVIEW",
                             summary=f"NEEDS_HUMAN_REVIEW: no speech-to-text backend available ({type(e).__name__}); pass `transcript` text instead.",
                             confidence=ConfidenceBreakdown(overall=0.0, observation=0.0, linking=0.0, corroboration=0.0, human_handoff_required=True, handoff_reason="NO_ASR_BACKEND"),
                             privacy=Privacy(device_id=device))
            return eng.finish(out, ctx, t0, [], stages)
    elif transcript:
        words = [{"w": w, "t0": None, "t1": None, "p": 0.9} for w in transcript.split()]
        source = "provided transcript (no ASR uncertainty)"
    else:
        raise ValueError("provide `audio` (wav path) or `transcript`")
    ctx["audio"][afile] = dur or 10**6
    stages["asr"] = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    sents = sentences(words)
    text = " ".join(s["text"] for s in sents)
    events: list[NoteEvent] = []
    prev_ents = None
    pending: list[tuple[int, dict]] = []   # (event index, sentence) needing a destination from the next sentence
    for i, s in enumerate(sents):
        low = s["text"].lower()
        ents = link_entities(store, s["text"])
        etype = next((tp for tp, rx in TRIGGERS if re.search(rx, low)), None)
        if etype is None:
            # destination sentence for the previous relocation ("It will be set in plant room ...")
            if events and events[-1].type == "RELOCATION" and (ents["zones"] or ents["floors"]) and re.search(r"\b(set|placed|installed|go|land)\b", low):
                ev = events[-1]
                ev.entities.setdefault("destination_zone", None)
                dz = ents["zones"][0] if ents["zones"] else _floor_zone(store, ents["floors"][0])
                if dz:
                    ev.entities["destination_zone"] = dz
                ev.t_end, ev.text = s["t1"], ev.text + " " + s["text"]
                ev.citations.append(Citation(source_type="AUDIO", id=afile, ref=(f"{s['t0']:.1f}-{s['t1']:.1f}s" if s["t0"] is not None else "text"), quote=s["text"]))
            prev_ents = ents if (ents["tags"] or ents["po"]) else prev_ents
            continue
        carried = False
        if not ents["tags"] and not ents["po"] and re.search(r"\b(it|them)\b", low) and prev_ents and (prev_ents["tags"] or prev_ents["po"]):
            ents = {**ents, "tags": prev_ents["tags"], "po": prev_ents["po"], "line": ents["line"] or prev_ents["line"]}
            carried = True
        resolved = bool(ents["tags"] or ents["po"])
        eid = f"EV-{len(events) + 1}"
        cite = [Citation(source_type="AUDIO", id=afile, ref=(f"{s['t0']:.1f}-{s['t1']:.1f}s" if s["t0"] is not None else "text"), quote=s["text"])]
        if not resolved:
            events.append(NoteEvent(event_id=eid, type="UNRESOLVED", text=s["text"], t_start=s["t0"], t_end=s["t1"], entities={"intended_type": etype, "deictic": bool(DEICTIC.search(low))},
                                    status="NEEDS_CLARIFICATION", conflicts=[f"Intended {etype} but no equipment tag or PO could be resolved from the words ('that unit', 'the other bay' point at nothing Amber can see). Not guessing."],
                                    confidence=0.0, citations=cite))
            continue
        ev = NoteEvent(event_id=eid, type=etype, text=s["text"], t_start=s["t0"], t_end=s["t1"], entities={k: v for k, v in ents.items() if v}, status="CONSISTENT",
                       confidence=round(s["p"] * (0.8 if carried else 1.0) * 0.9, 3), citations=cite)
        if carried:
            ev.entities["referent_carried_from_previous_sentence"] = True
        if etype == "RELOCATION":
            dz = ents["zones"][0] if ents["zones"] else (_floor_zone(store, ents["floors"][0]) if ents["floors"] else None)
            if dz:
                ev.entities["destination_zone"] = dz
        events.append(ev)
        prev_ents = ents

    # ---- reconcile each event with the records
    codes: dict[str, str] = {}
    for ev in events:
        if ev.type == "UNRESOLVED":
            codes[ev.event_id] = "UNRESOLVED_REFERENT"
            continue
        tags, po, line = ev.entities.get("tags", []), ev.entities.get("po"), ev.entities.get("line")
        if ev.type == "RELOCATION":
            for tg in tags:
                a = store.assets[tg]
                dz = ev.entities.get("destination_zone")
                ev.linked_tasks.append(a["install_task_id"])
                ev.citations += [c for c in [store.cite_drawing(tg), store.cite_schedule(tg)] if c]
                zrec = store.zones.get(dz) or {}
                sc = store.storage_class(a.get("po_id"), a.get("po_line"))
                if dz and zrec.get("kind") in ("laydown", "staging", "gate") and zrec.get("covered") is not True and store.needs_cover(a.get("po_id"), a.get("po_line")):
                    ev.status = "CONFLICTS_WITH_RECORDS"
                    codes[ev.event_id] = "LAYDOWN_UNCOVERED_ZONE"
                    ev.entities["storage_class"] = sc
                    ev.conflicts.append(f"{tg} is moisture-sensitive (PO storage_class {sc}) but {dz} ({zrec.get('name')}) is not covered.")
                    ev.citations.append(store.cite_po(a["po_id"], int(a["po_line"])))
                if dz and store.zones[dz]["kind"] == "install" and dz != a["zone_id"]:
                    ev.status = "CONFLICTS_WITH_RECORDS"
                    codes[ev.event_id] = "RELOCATION_CONFLICTS_WITH_DRAWING"
                    ev.conflicts.append(f"{tg} is approved for {a['zone_id']} (grid {a['grid']}), not {dz}.")
                    fr = store.fat.get(a["serial"])
                    if fr and fr["status"] != "SIGNED_RELEASED":
                        ev.conflicts.append(f"{tg} also carries FAT status {fr['status']} ({fr['report_id']}).")
                        c = store.cite_fat(a["serial"])
                        if c:
                            ev.citations.append(c)
                    others = [x["tag"] for x in store.assets.values() if x["zone_id"] == dz and x["description"].split()[1:3] == a["description"].split()[1:3]]
                    if others:
                        ev.conflicts.append(f"Unit approved for {dz}: {', '.join(others)}.")
                elif not dz:
                    ev.status = "NEEDS_CLARIFICATION"
                    ev.conflicts.append("Destination not stated precisely enough to compare with the approved zone.")
                if dz:
                    ev.citations.append(store.cite_zone(dz))
                ledger.append("ASSET_MOVED_REPORTED", tg, {"zone_id": dz, "grade": "D", "observed_at": ledger.now(), "source": f"voice note {afile} {ev.t_start}-{ev.t_end}s", "reported_only": True}, actor=device)
        elif ev.type == "INSTALL_HOLD":
            for tg in tags:
                a = store.assets[tg]
                tk = store.tasks.get(a["install_task_id"])
                ev.linked_tasks.append(a["install_task_id"])
                ev.citations.append(store.cite_task(a["install_task_id"]))
                if tk and tk.get("rigging_booked"):
                    ev.status = "CONFLICTS_WITH_RECORDS"
                    codes[ev.event_id] = "HOLD_NOT_IN_SCHEDULE"
                    ev.conflicts.append(f"Schedule still shows '{tk['name']}' starting {tk['start']} with crane booking {tk['rigging_booked']['booking_id']}; the hold is not in the system.")
                elif tk:
                    ev.conflicts.append(f"Hold applies to {tk['task_id']} (no rigging booked yet).")
                dr = ents_dr = link_entities(store, ev.text).get("drawing")
                if dr:
                    ev.entities["awaiting_drawing"] = dr
                    ev.conflicts.append(f"Waiting on {dr}; the record shows rev {store.drawings[dr]['rev']} as current and no newer revision.")
                    ev.citations.append(Citation(source_type="DRAWING", id=f"{dr} rev {store.drawings[dr]['rev']}", ref=f"{store.drawings[dr]['title']}, grid {store.drawings[dr]['placements'][0]['grid']} (tag {store.drawings[dr]['placements'][0]['tag']})"))
        elif ev.type == "DELAY" and po:
            p = store.pos[po]
            lns = [l for l in p["lines"] if not line or l["line_no"] == line]
            ev.citations += [store.cite_po(po, l["line_no"]) for l in lns]
            when = _weekday_date(store, ev.text.lower())
            ev.entities["reported_new_date"] = when.isoformat() if when else None
            tags_ = sorted({t for pl in p["lines"] for t in pl["asset_tags"]})
            for tg in tags_:
                tk = store.tasks.get(store.assets[tg]["install_task_id"])
                if tk and when:
                    start = parse_when(tk["start"])
                    if start and when > start.date():
                        ev.status = "CONFLICTS_WITH_RECORDS"
                        codes[ev.event_id] = "DELAY_AFTER_TASK_START"
                        ev.linked_tasks.append(tk["task_id"])
                        ev.conflicts.append(f"Reported arrival {when} is after {tk['task_id']} '{tk['name']}' start {tk['start'][:10]}.")
                        ev.citations.append(store.cite_task(tk["task_id"]))
            if when and lns and parse_when(lns[0]["promised_date"]) and when > parse_when(lns[0]["promised_date"]).date():
                ev.conflicts.append(f"PO promised {lns[0]['promised_date']}; verbally reported {when} (grade D, unconfirmed by vendor).")
        elif ev.type == "DAMAGE_REPORT":
            for tg in tags:
                ev.linked_tasks.append(store.assets[tg]["install_task_id"])
                ev.citations.append(store.cite_schedule(tg))
                ev.conflicts.append(f"Damage reported on {tg} (S/N {store.assets[tg]['serial']}); inspection required before it is released. Reported verbally, not photographed.")
                codes[ev.event_id] = "DAMAGE_REPORTED_UNVERIFIED"
        for c in list(ev.citations):
            pass
    # ---- results
    real = [e for e in events if e.type != "UNRESOLVED"]
    unres = [e for e in events if e.type == "UNRESOLVED"]
    conflicts = [e for e in real if e.status == "CONFLICTS_WITH_RECORDS"]
    clarify = [e for e in real if e.status == "NEEDS_CLARIFICATION"]
    pw = sum(s["p"] for s in sents) / len(sents) if sents else 0.0
    c_obs = round(pw if audio else 0.9, 3)
    c_link = round(sum(0.8 if e.entities.get("referent_carried_from_previous_sentence") else 1.0 for e in real) / len(real), 3) if real else 0.0
    c_corr = round(sum(1 for e in real if e.citations) / len(real), 3) if real else 0.0
    overall = composite(c_obs, c_link, c_corr)
    if not events:
        verdict, reason, summary = "NEEDS_HUMAN_REVIEW", "NO_EVENT_FOUND", "NEEDS_HUMAN_REVIEW: no decision, delay, hold, relocation or damage report could be extracted from the note."
    elif not real:
        verdict, reason, summary = "NEEDS_HUMAN_REVIEW", "UNRESOLVED_REFERENT", "NEEDS_HUMAN_REVIEW: the note describes an action but names no tag, PO or zone Amber can resolve. Ask the speaker which item."
    elif conflicts and overall >= T_HOLD:
        verdict, reason = "HOLD", "DECISION_CONFLICTS_WITH_RECORDS"
        summary = f"HOLD (do not auto-apply): {len(conflicts)} spoken decision(s) contradict the records. " + " ".join(c for e in conflicts for c in e.conflicts[:2])[:380]
    elif not conflicts and clarify and len(clarify) == len(real):
        # every extracted event is under-specified (e.g. a relocation with no stated destination): never PROCEED on a guess
        verdict, reason = "NEEDS_HUMAN_REVIEW", "UNRESOLVED_DESTINATION"
        summary = "NEEDS_HUMAN_REVIEW: the note describes an action but not precisely enough to compare with the records. " + " ".join(c for e in clarify for c in e.conflicts[:1])[:300]
    elif conflicts or unres or clarify:
        verdict, reason, summary = "PROCEED_WITH_NOTES", None, f"Logged {len(real)} event(s) with {len(conflicts)} conflict(s), {len(clarify)} needing clarification and {len(unres)} unresolved statement(s)."
    else:
        verdict, reason, summary = "PROCEED", None, f"Logged {len(real)} event(s), consistent with the records."
    actions = []
    nobs = []
    for e in conflicts:
        if e.type == "RELOCATION" and e.entities.get("storage_class"):
            tg0 = (e.entities.get("tags") or [None])[0]
            a0 = store.assets.get(tg0) if tg0 else None
            wt = float(a0["weight_kg"]) if a0 and str(a0.get("weight_kg") or "").replace(".", "", 1).isdigit() else None
            from .delivery import _zone
            mz, why = _zone(store, a0["description"] if a0 else "", a0["model"] if a0 else None, wt, True)
            actions.append(Action(action_code="MOVE_TO_COVERED_ZONE", owner_role="YARD_LEAD", priority="IMMEDIATE", requires_human_approval=True,
                                  instruction=f"Verify where {tg0} really is; if it is in {e.entities.get('destination_zone')}, move it to {mz or 'a covered zone in crane reach'} before weather exposure. {why}",
                                  payload={"event_id": e.event_id, "tag": tg0, "reported_zone": e.entities.get("destination_zone"), "to_zone": mz}))
        if e.type == "RELOCATION":
            actions.append(Action(action_code="CONFIRM_OR_REVERSE_RELOCATION", owner_role="MEP_SUPERINTENDENT", priority="IMMEDIATE", requires_human_approval=True,
                                  instruction="Confirm the move with the planner before the unit is set: " + " ".join(e.conflicts[:2]), payload={"event_id": e.event_id, "tags": e.entities.get("tags")}))
        if e.type == "INSTALL_HOLD":
            actions.append(Action(action_code="PLACE_SCHEDULE_HOLD", owner_role="AMBER_ORCHESTRATOR", priority="HIGH", requires_human_approval=True,
                                  instruction="Record the hold on " + ", ".join(e.linked_tasks) + " and ask the crane coordinator to release the booking.", payload={"event_id": e.event_id}))
        if e.type == "DELAY":
            actions.append(Action(action_code="UPDATE_PO_ETA_AND_REPLAN", owner_role="PROCUREMENT_MANAGER", priority="HIGH", requires_human_approval=True,
                                  instruction="Confirm the new date with the vendor; " + " ".join(e.conflicts[:1]), payload={"po": e.entities.get("po")}))
    for e in real:
        if e.type == "DAMAGE_REPORT":
            actions.append(Action(action_code="OPEN_DAMAGE_INSPECTION", owner_role="SITE_RECEIVING_CLERK", priority="HIGH", requires_human_approval=True, instruction=e.conflicts[0]))
    for e in unres:
        nobs.append(NextObservation(request="Ask for a repeat of the note naming the equipment tag (e.g. 'chiller C H zero four') and the destination zone.", resolves=[e.event_id],
                                    why="The sentence is a decision with no object Amber can link to a PO, tag or zone."))
    out = NoteResult(request_id=eng.request_id("log_site_note"), tool="log_site_note", verdict=verdict, summary=summary,
                     confidence=ConfidenceBreakdown(overall=overall, observation=c_obs, linking=c_link, corroboration=c_corr, human_handoff_required=verdict in ("HOLD", "NEEDS_HUMAN_REVIEW"), handoff_reason=reason),
                     checks=[CheckResult(check_id=f"CHK-{e.event_id}", category=e.type, status={"CONSISTENT": "PASS", "CONFLICTS_WITH_RECORDS": "FAIL", "NEEDS_CLARIFICATION": "UNKNOWN"}[e.status],
                                         observed=e.text, explanation=" ".join(e.conflicts) or "Consistent with records.", evidence_grade="D", confidence=e.confidence, citations=[]) for e in events],
                     actions=actions, next_best_observations=nobs, transcript=text, transcript_source=source,
                     segments=[{"t0": s["t0"], "t1": s["t1"], "text": s["text"], "mean_word_prob": round(s["p"], 3)} for s in sents], events=events,
                     privacy=Privacy(device_id=device, note="No speaker identification, voice embedding or name is computed or stored; only a synthetic device/role ID and the transcript text."))
    stages["extract"] = (time.perf_counter() - t) * 1000
    # per-check citations mirror the event citations (gated below with the events)
    for chk, e in zip(out.checks, events):
        chk.citations = list(e.citations)
        chk.reason_code = codes.get(e.event_id) or ("REPORTED_CONSISTENT" if e.status == "CONSISTENT" else None)
    from .schemas import ChecklistItem
    out.human_checklist = [ChecklistItem(item_id=f"CL-{e.event_id}", text=f"Inspect and photograph the reported damage on {', '.join(e.entities.get('tags') or [])}.",
                                         applies_to=", ".join(e.entities.get("tags") or []), basis="A spoken damage report is grade D; damage is never auto-detected.")
                           for e in real if e.type == "DAMAGE_REPORT"]
    out.human_checklist += [ChecklistItem(item_id=f"CL-{e.event_id}-LOC", text=f"Confirm the actual location of {', '.join(e.entities.get('tags') or [])} with a placard photo; the voice note was logged as reported only.",
                                          applies_to=", ".join(e.entities.get("tags") or []), basis="ledger location stays unconfirmed (grade D, reported_only)")
                            for e in real if e.type == "RELOCATION"]
    out = eng.finish(out, ctx, t0, models + ["rules:event-extractor"], stages)
    subj = (real[0].entities.get("tags") or [real[0].entities.get("po")])[0] if real else None
    eng.maybe_handoff(out, subj, "MEP_SUPERINTENDENT", "HIGH" if verdict == "HOLD" else "NORMAL", {"events": [e.event_id for e in events]})
    out.ledger_seq = ledger.append("SITE_NOTE", subj or "UNRESOLVED", {"audio": afile, "verdict": verdict, "events": [e.model_dump(mode="json", exclude={"citations"}) for e in events]}, actor=device)
    return out
