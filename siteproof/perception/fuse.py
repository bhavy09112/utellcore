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
