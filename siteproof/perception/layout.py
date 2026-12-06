"""Geometric key -> value pairing over OCR boxes (labels printed beside or above their values).

Real nameplates rarely print 'KEY: VALUE' on one line. They use tables (a header row VOLT | PHASE | FREQ with the
values one or two rows below), two columns (label column on the left, embossed values on the right), or a key in one
box and the value in a separate box. This module pairs a LABEL box with the VALUE box that sits next to it.

Rules (deliberately conservative; a wrong pairing is worse than none):
  * A label box is a box whose whole text is a lexicon key (or a unit) of one field, nothing else.
  * Keys look RIGHT (same row, gap <= 6 label heights). If there is a box on the right but it is not a valid value, the
    pairing fails (we never jump over a box). Only if there is no box at all on the right do keys look BELOW.
  * Units (V, HZ, VOLTS, PH) never take the box on their right; they take an adjacent box on their LEFT (gap <= 1.5 h),
    or the box BELOW only when they sit in a header row (>= 2 label boxes on the same row = a table).
  * Looking below, the first box in the label's column decides: unit/annotation boxes without digits (e.g. '(V)',
    a translated label) are skipped, anything else must be a valid value or the pairing fails. Max 3.5 label heights.
  * The value must pass the field's shape classifier on its WHOLE text (lexicon.is_serial_shape ...). Text is returned
    exactly as read (outer punctuation stripped); nothing is repaired or completed.
  * One value box serves one label. Two labels claiming one box, or one field getting two different values, drops the
    field (ambiguous -> no read).
  * Geometry is de-rotated by the median text angle, so plates photographed at an angle (<= ~15 deg) pair the same way.

Shared geometry, per-engine text: each OCR engine/pass is paired independently, so the existing multi-engine agreement
logic (EXACT2 / CONF2 / SINGLE / DISAGREE) still grades every paired value.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

import numpy as np

from . import lexicon as L

RIGHT_GAP = 6.0                       # max label->value gap, in label heights (value columns align, labels vary)
_PUNCT = " .:;,!|()[]{}'\"`_-=*#"


@dataclass(frozen=True)
class FieldSpec:
    name: str
    keys: str | None                 # regex: the whole label text is a key of this field (looks right / below)
    units: str | None                # regex: the whole label text is a unit of this field (looks left / below in tables)
    value: Callable[[str], str | None]


def _serial_val(t: str) -> str | None:
    t = t.strip(_PUNCT)
    if re.fullmatch(r"\d{2,6}(?: \d{2,6}){1,4}", t) and L.digits(t) >= 5:
        return t                      # digit groups as printed ('1104 802')
    return t if L.is_serial_shape(t) else None


def _model_val(t: str) -> str | None:
    t = t.strip(_PUNCT)
    return t if L.is_model_shape(t) else None


PLATE_SPECS = (
    FieldSpec("serial", L.SERIAL_KEYS_ML + r"|(?<![A-Z])(?:N[O0R]|N°|Nº|№)", None, _serial_val),
    FieldSpec("model", L.MODEL_KEYS_ML, None, _model_val),
    FieldSpec("voltage_v", L.VOLT_KEYS_ML, r"(?:VOLTS?|V)", L.voltage_value),
    FieldSpec("freq_hz", L.FREQ_KEYS_ML, r"HZ", L.freq_value),
    FieldSpec("phases", r"(?<![A-Z])(?:PHASES?|PHASEN|FASES?)", r"PH", L.phase_value),
)


def label_text(u: str) -> str:
    """Normalised label candidate: foreign glyphs and parenthesised annotations dropped, outer punctuation stripped."""
    s = L.strip_foreign(u)
    s = re.sub(r"\([^)]*\)?", " ", s)
    return re.sub(r"\s+", " ", s).strip(_PUNCT + " ")


def _full(rx: str | None, s: str) -> bool:
    return bool(rx) and re.fullmatch(r"(?:" + rx + r")[\s.:;#\-!|]*", s) is not None


def classify(u: str, specs=PLATE_SPECS) -> tuple[str, str] | None:
    """('serial', 'key') / ('voltage_v', 'unit') / ('_other', 'key') if the whole box is a label; None otherwise."""
    s = label_text(u)
    if not s:
        return None
    for sp in specs:
        if _full(sp.keys, s):
            return sp.name, "key"
        if _full(sp.units, s):
            return sp.name, "unit"
    if _full(L.OTHER_LABELS, s):
        return "_other", "key"
    return None


def _skippable(u: str) -> bool:
    """A box below a header that carries no value: translated label / unit annotation, no digits, <= 4 ASCII alnums."""
    s = label_text(u)
    return L.digits(s) == 0 and sum(ch.isalnum() for ch in s) <= 4


def _frame(geom: dict[int, dict], idxs: list[int]) -> dict[int, dict]:
    angs = [geom[i]["angle"] for i in idxs if geom[i]["w"] > 2 * geom[i]["h"]]
    ang = float(np.median(angs)) if angs else 0.0
    if abs(ang) > 20:
        ang = 0.0                      # beyond the supported tilt: do not trust a de-rotation
    th = np.radians(-ang)
    c, s = np.cos(th), np.sin(th)
    out = {}
    for i in idxs:
        cx, cy = geom[i]["center"]
        rx, ry = c * cx - s * cy, s * cx + c * cy
        w, h = geom[i]["w"], max(1.0, geom[i]["h"])
        out[i] = dict(rx=rx, ry=ry, x1=rx - w / 2, x2=rx + w / 2, y1=ry - h / 2, y2=ry + h / 2, w=w, h=h)
    return out


def _same_row(a, b) -> bool:
    ov = min(a["y2"], b["y2"]) - max(a["y1"], b["y1"])
    return ov >= 0.5 * min(a["h"], b["h"])


def _scale_ok(lab, val) -> bool:
    return 0.45 * lab["h"] <= val["h"] <= 2.6 * lab["h"]


def pair_fields(view: list[tuple[int, str]], geom: dict[int, dict], specs=PLATE_SPECS,
                upper: Callable[[str], str] = lambda t: t.upper()) -> dict[str, tuple[str, int]]:
    """view: [(slot_idx, text)] for ONE engine/pass; geom[slot_idx] has center/w/h/angle (shared across engines).
    Returns {field: (value_text, value_slot_idx)}."""
    texts = {i: upper(t) for i, t in view if t and t.strip()}
    idxs = list(texts)
    if len(idxs) < 2:
        return {}
    F = _frame(geom, idxs)
    by_name = {sp.name: sp for sp in specs}
    labels = {i: c for i in idxs if (c := classify(texts[i], specs))}
    claims: dict[int, list[tuple[str, int]]] = {}       # value slot -> [(field, label slot)]

    for li, (name, kind) in labels.items():
        if name == "_other":
            continue
        sp = by_name[name]
        lab = F[li]
        row = [j for j in idxs if j != li and _same_row(lab, F[j])]
        # a bare 'NO.' box whose left neighbour qualifies it (MODEL | NO.) is not a serial key
        if name == "serial" and re.fullmatch(r"N[O0R°º№]?", label_text(texts[li]).replace(".", "")):
            left = [j for j in row if F[j]["x2"] <= lab["x1"] + 0.3 * lab["h"] and lab["x1"] - F[j]["x2"] <= 2.5 * lab["h"]]
            if left:
                lw = max(left, key=lambda j: F[j]["x2"])
                if not L.bare_no_is_serial_key(texts[lw] + " NO", len(texts[lw]) + 1):
                    continue
        pick = None
        if kind == "key":
            right = [j for j in row if F[j]["x1"] >= lab["x2"] - 0.3 * lab["h"] and F[j]["x1"] - lab["x2"] <= RIGHT_GAP * lab["h"]]
            if right:
                j = min(right, key=lambda j: F[j]["x1"])
                if j not in labels:
                    if _scale_ok(lab, F[j]) and sp.value(texts[j]):
                        pick = j
                else:                    # next box is another label: a table header row, values sit below
                    pick = _below(li, F, idxs, texts, labels, sp)
            else:
                pick = _below(li, F, idxs, texts, labels, sp)
        else:   # unit
            left = [j for j in row if F[j]["x2"] <= lab["x1"] + 0.3 * lab["h"] and lab["x1"] - F[j]["x2"] <= 1.5 * lab["h"]]
            if left:
                j = max(left, key=lambda j: F[j]["x2"])
                if j not in labels and _scale_ok(lab, F[j]) and sp.value(texts[j]):
                    pick = j
            elif sum(1 for j in row if j in labels) >= 1:      # header row: this label + >=1 other label
                pick = _below(li, F, idxs, texts, labels, sp)
        if pick is not None:
            claims.setdefault(pick, []).append((name, li))

    out: dict[str, tuple[str, int]] = {}
    dropped: set[str] = set()
    for vj, cl in claims.items():
        if len(cl) != 1:
            dropped.update(n for n, _ in cl)
            continue
        name = cl[0][0]
        v = by_name[name].value(texts[vj])
        if not v:
            continue
        if name in out and out[name][0] != v:
            dropped.add(name)
        out.setdefault(name, (v, vj))
    for n in dropped:
        out.pop(n, None)
    return out


def _below(li, F, idxs, texts, labels, sp) -> int | None:
    lab = F[li]
    col = []
    for j in idxs:
        if j == li:
            continue
        v = F[j]
        dy = v["ry"] - lab["ry"]
        if dy <= 0.5 * lab["h"] or dy > 3.5 * lab["h"]:
            continue
        ov = min(lab["x2"], v["x2"]) - max(lab["x1"], v["x1"])
        if ov >= 0.5 * min(lab["w"], v["w"]) or (lab["x1"] - 0.5 * lab["h"] <= v["rx"] <= lab["x2"] + 0.5 * lab["h"]):
            col.append(j)
    for j in sorted(col, key=lambda j: F[j]["ry"]):
        if j in labels:
            return None
        if _skippable(texts[j]) and not sp.value(texts[j]):
            continue
        return j if (_scale_ok(lab, F[j]) and sp.value(texts[j])) else None
    return None
