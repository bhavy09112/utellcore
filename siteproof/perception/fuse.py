"""Engine fusion: turn per-engine (crop-pass, full-pass) values into one contract `Read`.

Rules (SPEC "Perception contract"):
* agree       = >=2 engines ran AND every engine produced a value AND values are equal under confusable_key.
* exact_agree = >=2 engines ran AND every engine produced a value AND values are string-equal (case/whitespace-collapsed).
* O/0, I/1 ... conflicts are NEVER repaired by guessing: if engines agree only modulo confusables, the value is the
  majority over the four raw reads (rapid crop/full, tesseract crop/full); on a tie the primary engine (RapidOCR) wins,
  exact_agree stays False and conf is reduced. Pure whitespace differences pick the spaced variant (formatting only).
* Single available engine -> agree/exact_agree False, conf capped at 0.80.
"""
from __future__ import annotations

import re
from collections import Counter

from .normalize import confusable_key
from .types import Read

PRIMARY = "rapidocr"


def _canon(v: str | None) -> str | None:
    if v is None:
        return None
    v = re.sub(r"\s+", " ", str(v)).strip().upper()
    return v or None


def engine_value(crop: str | None, full: str | None) -> tuple[str | None, bool]:
    """Engine's own value: crop-pass read preferred (upscaled + CLAHE), full-pass as fallback.
    Returns (value, intra_engine_conflict)."""
    c, f = _canon(crop), _canon(full)
    v = c if c is not None else f
    conflict = c is not None and f is not None and confusable_key(c) != confusable_key(f)
    return v, conflict


def fuse(reads: dict[str, dict], ran: list[str], bbox=None, qfactor: float = 1.0,
         glare_frac: float = 0.0) -> Read:
    """reads[engine] = {"crop": str|None, "full": str|None, "conf": float}."""
    same_model_passes = False
    if len(ran) == 1:
        # Only one OCR engine installed: treat its full-frame pass and its rectified/CLAHE crop pass as two readers.
        # Weaker than two independent engines (same model, correlated errors), so the cap below is lower and the
        # reader names say so honestly. Engine-level downstream logic applies a lower trust to this level (PASS2).
        e0 = ran[0]
        r0 = reads.get(e0, {})
        reads = {f"{e0}_full": {"crop": r0.get("full"), "full": None, "conf": r0.get("conf", 0.0)},
                 f"{e0}_crop": {"crop": r0.get("crop"), "full": None, "conf": r0.get("conf", 0.0)}}
        ran = list(reads)
        same_model_passes = True
    engines: dict[str, str | None] = {}
    confs: dict[str, float] = {}
    notes: list[str] = []
    raw_cands: list[tuple[str, str]] = []
    for eng in ran:
        r = reads.get(eng, {})
        v, conflict = engine_value(r.get("crop"), r.get("full"))
        if conflict:
            # the engine itself is unsure (crop vs full differ): keep whichever of ITS OWN reads another engine
            # corroborates (confusable-equal); otherwise the crop read. Nothing outside the engines' reads is used.
            others = {confusable_key(_canon(x)) for e2 in ran if e2 != eng
                      for x in (reads.get(e2, {}).get("crop"), reads.get(e2, {}).get("full")) if _canon(x)}
            full = _canon(r.get("full"))
            if confusable_key(v) not in others and confusable_key(full) in others:
                v = full
        engines[eng] = v
        confs[eng] = float(r.get("conf", 0.0) or 0.0)
        if conflict:
            notes.append(f"{eng}_crop_vs_full_differ")
        for k in ("crop", "full"):
            cv = _canon(r.get(k))
            if cv is not None:
                raw_cands.append((eng, cv))
    vals = {e: v for e, v in engines.items() if v is not None}
    multi = len(ran) >= 2
    agree = multi and len(vals) == len(ran) and len({confusable_key(v) for v in vals.values()}) == 1
    exact = multi and len(vals) == len(ran) and len(set(vals.values())) == 1
    value = None
    factor = 1.0
    if not vals:
        value, factor = None, 0.0
    elif exact:
        value = next(iter(vals.values()))
    elif agree:
        nospace = {re.sub(r"\s", "", v) for v in vals.values()}
        if len(nospace) == 1:
            value = max(vals.values(), key=lambda s: s.count(" "))
            factor = 0.95
            notes.append("whitespace_only_difference")
        else:
            cnt = Counter(c for _, c in raw_cands)
            top = cnt.most_common()
            if len(top) > 1 and top[0][1] == top[1][1]:
                value = vals.get(PRIMARY) or next(iter(vals.values()))
                notes.append("confusable_conflict_tie_primary_kept")
            else:
                value = top[0][0]
                notes.append("confusable_conflict_majority")
            factor = 0.75
    elif len(vals) == 1:
        value = next(iter(vals.values()))
        factor = 0.55
        if multi:
            notes.append("single_engine_read")
    else:
        value = vals.get(PRIMARY) or next(iter(vals.values()))
        factor = 0.3
        notes.append("engines_disagree")
    base = sum(confs[e] for e in vals) / len(vals) if vals else 0.0
    conf = base * factor * qfactor
    conf *= 0.9 ** sum(1 for n in notes if n.endswith("crop_vs_full_differ"))
    if glare_frac > 0.04:
        conf *= 0.4
        notes.append(f"glare_overlap:{glare_frac:.2f}")
    if not multi:
        conf = min(conf, 0.80)
        notes.append("single_engine_available")
    elif same_model_passes:
        conf = min(conf, 0.85)
        notes.append("same_model_two_passes")
    return Read(value=value, engines=engines, agree=agree, exact_agree=exact, conf=round(max(0.0, min(1.0, conf)), 3),
                bbox=bbox, notes=notes)


def empty_read(ran: list[str], note: str | None = None) -> Read:
    return Read(value=None, engines={e: None for e in ran}, agree=False, exact_agree=False, conf=0.0, bbox=None,
                notes=[note] if note else [])


# =====================================================================================================================
# Vision-reader (VLM) gate and merge. Deterministic. The VLM is a LAST-RESORT tie-breaker, never a first reader.
# =====================================================================================================================
from dataclasses import dataclass  # noqa: E402
from difflib import SequenceMatcher  # noqa: E402

CRITICAL_FIELDS = ("serial", "tag", "model", "po_number", "po", "qty")   # priority order = reason order
LOCAL_CONF_MIN = 0.80          # below this a critical identifier is "low confidence" (gate rule b2)
VLM_NOMINAL_CONF = 0.70        # the reader's self-reported confidence is NOT trusted; every VLM read carries this nominal value
VLM_CORROBORATED_CAP = 0.88    # a VLM can lift a corroborated read by at most +15%, never above this (so never to ~1.0)
VLM_TIEBREAK_CAP = 0.85
VLM_PARTIAL_CONF = 0.38        # VLM-only read with partial OCR support (advisory: value stays None)
VLM_UNCORROBORATED_CONF = 0.20  # VLM-only read with NO OCR support in the region: flagged, trust 0.15
SUPPORT_RATIO = 0.60           # share of the VLM token's (normalised) characters that OCR text must contain in one run
SUPPORT_MIN_RUN = 3            # ... and that run must be at least this long (short values need exact token containment)


@dataclass
class GateDecision:
    escalate: bool
    reason: str | None = None          # DISAGREE_ON_SERIAL | LOW_CONF_MODEL | ... (first match in priority order)
    skipped: str | None = None         # why NOT: "quality" when the image failed the blur/resolution check


def _ocr_values(rd: Read) -> list[str]:
    return [v for k, v in (rd.engines or {}).items() if v and not k.startswith("vlm")]


def quality_allows_vlm(q) -> bool:
    """Do not spend a call on an image already known to be unreadable: blur_ok AND resolution_ok (flags from perception.quality)."""
    flags = set(getattr(q, "flags", []) or [])
    return "BLURRY" not in flags and "LOW_RES" not in flags


def gate_decision(items: list[tuple[str, Read]], quality) -> GateDecision:
    """THE GATE. Escalate to the vision reader iff
         (a) quality_allows_vlm(quality)  [no BLURRY, no LOW_RES]            AND
         (b) for some CRITICAL identifier (serial, tag, model, po_number/po, qty):
             (b1) two OCR readers produced values that DISAGREE after confusable-glyph collapse (level DISAGREE), OR
             (b2) a value exists but its local confidence is < 0.80 (or the S/N key was seen but its value unreadable).
       Clean agreement (EXACT2 / CONF2 with conf >= 0.80) on every critical field never escalates; neither does an absent
       optional field (no value, no unreadable-key note). `items` = [(field_name, Read), ...]."""
    crit = [(n, r) for n, r in items if n in CRITICAL_FIELDS and r is not None]
    if not crit:
        return GateDecision(False)
    if not quality_allows_vlm(quality):
        want = any(_wants(r) for _, r in crit)
        return GateDecision(False, skipped="quality" if want else None)
    best: tuple[int, int, str] | None = None
    for n, r in crit:
        why = _wants(r)
        if why:
            key = (0 if why == "DISAGREE" else 1, CRITICAL_FIELDS.index(n), f"{'DISAGREE_ON' if why == 'DISAGREE' else 'LOW_CONF'}_{n.upper()}")
            best = key if best is None or key < best else best
    return GateDecision(True, best[2]) if best else GateDecision(False)


def _wants(r: Read) -> str | None:
    vals = _ocr_values(r)
    if len({confusable_key(v) for v in vals}) > 1:
        return "DISAGREE"
    if r.value is None and not vals:
        return "LOW" if "key_visible_value_unreadable" in (r.notes or []) else None
    if r.conf < LOCAL_CONF_MIN:
        return "LOW"
    return None


def _norm(s: str) -> str:
    return confusable_key(re.sub(r"[^A-Za-z0-9]", "", s or ""))


def support_level(value: str, corpus: list[str]) -> tuple[str, float]:
    """Hallucination guard. How much of the VLM token, after normalisation (alnum only + confusable-glyph collapse), is
    present in text the OCR engines actually saw in the region? Returns ("EXACT"|"PARTIAL"|"NONE", ratio).
    EXACT = the whole token is contained in one OCR string; PARTIAL = a common run covering >= 60% of the token's
    characters and >= 3 characters (tokens shorter than 3 characters can only be EXACT)."""
    v = _norm(value)
    if not v:
        return "NONE", 0.0
    best = 0
    for c in corpus:
        cn = _norm(c)
        if not cn:
            continue
        if v in cn:
            return "EXACT", 1.0
        m = SequenceMatcher(None, v, cn, autojunk=False).find_longest_match(0, len(v), 0, len(cn))
        best = max(best, m.size)
    ratio = best / len(v)
    if len(v) >= SUPPORT_MIN_RUN and best >= SUPPORT_MIN_RUN and ratio >= SUPPORT_RATIO:
        return "PARTIAL", round(ratio, 2)
    return "NONE", round(ratio, 2)


def merge_vlm(rd: Read, reader: str, raw_value: str | None, corpus: list[str]) -> str:
    """Add one vision-reader value to a fused Read as engine `vlm:<reader>`. Mutates `rd`; returns a status string.
      silent          VLM had no (plausible) value -> Read untouched.
      corroborated    every OCR value confusable-equals the VLM value -> conf lifted by <= +15% (cap 0.88).
      tiebreak        >=1 OCR engine agrees with the VLM and another dissents -> value = the supported value, conf =
                      0.75 x the unpenalised local conf (cap 0.85), level CONF2 (reads.level), dissent kept in engines+notes.
      contradicts     the VLM value matches NO OCR value (OCR had some) -> level DISAGREE, value UNCHANGED (never silently
                      chosen), conf x0.6; flagged `vlm_uncorroborated` too when OCR text in the region lacks it.
      vlm_only_*      OCR produced nothing: the VLM value is ADVISORY ONLY (`Read.value` stays None, so level NONE; the
                      suggestion lives in `engines["vlm:*"]` + note `vlm_suggests:`). conf 0.38 if OCR text in the region
                      partially supports it, else 0.20 + `vlm_uncorroborated`. It can never drive identity / FAT / spec."""
    w = _canon(raw_value)
    if w is None:
        return "silent"
    key = f"vlm:{reader}"
    ocr = {e: v for e, v in (rd.engines or {}).items() if v and not e.startswith("vlm")}
    rd.engines[key] = w
    ckw = confusable_key(w)
    sup = [e for e, v in ocr.items() if confusable_key(v) == ckw]
    dis = [e for e in ocr if e not in sup]
    if sup and not dis:
        rd.notes.append("vlm_corroborates")
        rd.conf = round(min(VLM_CORROBORATED_CAP, max(rd.conf, rd.conf * 1.15)), 3)
        return "corroborated"
    if sup:
        unpen = rd.conf / 0.3 if "engines_disagree" in rd.notes else rd.conf
        if any(ocr[e] == w for e in sup):
            rd.value = w
        elif not (rd.value and confusable_key(rd.value) == ckw):
            rd.value = ocr[sup[0]]
        rd.conf = round(min(VLM_TIEBREAK_CAP, unpen * 0.75), 3)
        rd.agree = rd.exact_agree = False
        rd.notes.append("vlm_tiebreak")
        rd.notes.extend(f"vlm_tiebreak_dissent:{e}={ocr[e]}" for e in dis)
        return "tiebreak"
    if ocr:
        lvl, _ = support_level(w, corpus + list(ocr.values()))
        rd.notes.append("vlm_contradicts_ocr")
        if lvl == "NONE":
            rd.notes.append("vlm_uncorroborated")
        rd.conf = round(rd.conf * 0.6, 3)
        rd.agree = rd.exact_agree = False
        return "contradicts"
    lvl, ratio = support_level(w, corpus)
    # OCR read nothing: the VLM value is ADVISORY ONLY. `rd.value` stays None so downstream identity / FAT / spec logic
    # (which keys off `.value`, and happily confirms a single read that exactly matches a registry entry) can never be
    # driven by a vision-only read. The suggestion stays visible in `engines["vlm:<reader>"]` and in the notes.
    rd.agree = rd.exact_agree = False
    rd.notes.append("vlm_only_read")
    rd.notes.append(f"vlm_suggests:{w}")
    if lvl == "NONE":
        rd.notes.append("vlm_uncorroborated")
        rd.conf = VLM_UNCORROBORATED_CONF
        return "vlm_only_uncorroborated"
    rd.notes.append(f"vlm_partially_corroborated:{ratio:.2f}")
    rd.conf = VLM_PARTIAL_CONF
    return "vlm_only_partial"
