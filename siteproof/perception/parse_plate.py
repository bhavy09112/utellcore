"""KEY: VALUE parsing for nameplates, approval stencils and zone placards (SPEC label formats).

All functions take a list of (slot_index, text) pairs for ONE engine / ONE pass and return {field: (value, slot_index)}.
Parsing is tolerant of OCR noise in the KEYS (missing spaces, S/N vs SN vs SIN, ':' vs ';' vs '.'), but VALUES are
returned exactly as read (only whitespace/dash cleanup) - confusable repair is left to the fusion step.
"""
from __future__ import annotations

import re

from .normalize import clean_text

SEP = r"\s*[:;.,]?\s*"
TOKEN = r"([A-Z0-9][A-Z0-9\-/]*[A-Z0-9])"
# Project zone-id convention (zones.json): L3-PR-01, L2-UPS-01, GATE-1, YARD-B2, STG-L1-E.
ZONE_RE = re.compile(r"^(L\d-[A-Z]{2,4}-\d{2}|GATE-\d{1,2}|YARD-[A-Z]\d{1,2}|STG-L\d-[A-Z])$")

_FK = {"O": "[O0QD]", "0": "[O0QD]", "Q": "[O0QD]", "D": "[D0O]", "I": "[I1L|!]", "L": "[L1I|]", "1": "[1IL|]",
       "S": "[S5$]", "5": "[S5]", "B": "[B8]", "8": "[B8]", "Z": "[Z2]", "G": "[G6]", "6": "[G6]"}


def fk(key: str) -> str:
    """Confusable-aware KEY regex: 'APPROVAL TAG' also matches 'APPR0VALTAG', 'APPROVAL  TAG' ...
    Used for KEYS only - values are never matched or repaired this way."""
    out = [r"\s*" if ch == " " else _FK.get(ch, re.escape(ch)) for ch in key]
    return "(?<![A-Z])" + "".join(out)


SERIAL_KEY = (r"(?<![A-Z])(?:[S5$]\s*[/|\\lI1]\s*N|[S5]N|SIN(?=\s*[.:;])|[S5$]ER[I1L|]A[L1I|](?:\s*N[O0])?)\.?")
APPROVAL_KEY = fk("APPROVAL TAG")


def U(t: str) -> str:
    return clean_text(t or "").upper()


def value_after(u: str, key: str, val: str = TOKEN, stop: str | None = None) -> str | None:
    m = re.search(key + SEP + val, u)
    if not m:
        return None
    v = m.group(1)
    if stop:
        v = re.split(stop, v)[0]
    return v.strip("-/ ") or None


def approval_tag(u: str) -> str | None:
    """'APPROVAL TAG: SUB-23-6400 R1' -> 'SUB-23-6400 R1'. The revision token is R + 1-2 digits; I/l/|/! are read as
    1 ONLY inside that token (a rev is numeric by format). The submittal id digits are kept exactly as read."""
    m = re.search(APPROVAL_KEY + SEP + r"([S5$]UB\s*-?\s*\d{2}\s*-?\s*\d{3,5})\s*(R\s*[0-9IL|!]{1,2}(?![A-Z0-9]))?", u)
    if not m:
        return None
    sub = re.sub(r"\s*-\s*", "-", m.group(1)).replace(" ", "")
    rev = ""
    if m.group(2):
        rev = " R" + re.sub(r"[IL|!]", "1", m.group(2)[1:].replace(" ", ""))
    return sub + rev


def zone_marker(u: str) -> str | None:
    if ":" in u:
        return None
    compact = re.sub(r"[\s'\"`.,|()\[\]_]", "", u)
    return compact if ZONE_RE.match(compact) else None


def plate_line_fields(u: str) -> dict[str, str]:
    """Fields recognisable from one text line."""
    out: dict[str, str] = {}
    at = approval_tag(u)
    if at:
        out["approval_tag"] = at
    u = re.sub(APPROVAL_KEY + ".*", "", u)
    v = value_after(u, fk("TAG"))
    if v:
        out["tag"] = v
    v = value_after(u, fk("MODEL") + r"(?:\s*N[O0]\.?)?")
    if v:
        out["model"] = v
    v = value_after(u, SERIAL_KEY, r"([A-Z0-9][A-Z0-9\-]{3,24})")
    if v:
        out["serial"] = v
    m = re.search(fk("VOLT") + r"[S5]?" + SEP + r"(\d{3})", u) or (re.search(r"(?<!\d)(\d{3})\s*V\b", u) if re.search(r"HZ|PH", u) else None)
    if m:
        out["voltage_v"] = m.group(1)
    m = re.search(fk("PH") + r"(?:A[S5]E[S5]?)?" + SEP + r"(\d)(?!\d)", u)
    if m:
        out["phases"] = m.group(1)
    m = re.search(fk("HZ") + SEP + r"(\d{2})(?!\d)", u) or re.search(r"(?<!\d)(\d{2})\s*HZ", u)
    if m:
        out["freq_hz"] = m.group(1)
    m = re.search(fk("CAPACITY") + SEP + r"(\d+(?:\.\d+)?)\s*([A-Z][A-Z0-9/]{0,6})", u)
    if m:
        out["capacity"] = f"{m.group(1)} {m.group(2)}"
    m = re.search(fk("WEIGHT") + SEP + r"(\d{1,6})\s*K", u)
    if m:
        out["weight_kg"] = m.group(1)
    if re.search(r"MFD|MFG|DATE", u):
        out["_mfd"] = "1"
    if re.search(SERIAL_KEY, u) and "serial" not in out:
        out["_serial_key_only"] = "1"
    return out


KEY_FIELDS = ("tag", "model", "serial", "voltage_v", "phases", "freq_hz", "capacity", "weight_kg", "_mfd",
              "_serial_key_only")


def parse_plate(view: list[tuple[int, str]], geom: dict[int, dict]) -> dict[str, tuple[str, int]]:
    """view: [(slot_idx, text)], geom[slot_idx] = {"bbox":[x1,y1,x2,y2], "h":float} (shared across engines)."""
    out: dict[str, tuple[str, int]] = {}
    key_slots: list[int] = []
    zone_slots: list[int] = []
    for i, t in view:
        u = U(t)
        if not u:
            continue
        z = zone_marker(u)
        if z:
            # prefer the tallest placard text if several
            if "zone_marker" not in out or geom[i]["h"] > geom[out["zone_marker"][1]]["h"]:
                out["zone_marker"] = (z, i)
            zone_slots.append(i)
            continue
        f = plate_line_fields(u)
        if any(k in f for k in KEY_FIELDS):
            key_slots.append(i)
        for k, v in f.items():
            if (not k.startswith("_") or k == "_serial_key_only") and k not in out:
                out[k] = (v, i)
    # manufacturer: second text line above the first KEY line of the plate block (first is the description)
    if key_slots:
        kb = [geom[i]["bbox"] for i in key_slots]
        kx1, kx2 = min(b[0] for b in kb), max(b[2] for b in kb)
        ktop = min(b[1] for b in kb)
        kh = sorted(geom[i]["h"] for i in key_slots)[len(key_slots) // 2]
        placard_zone = []
        for z in zone_slots:
            zb = geom[z]["bbox"]
            placard_zone.append((zb[0] - geom[z]["h"], zb[1], zb[2] + geom[z]["h"], zb[3] + 2.8 * geom[z]["h"]))
        cands = []
        texts = dict(view)
        for i, t in view:
            if i in key_slots or i in zone_slots:
                continue
            b = geom[i]["bbox"]
            cy = (b[1] + b[3]) / 2
            if cy >= ktop or ktop - cy > 6 * kh:
                continue
            if b[2] < kx1 - kh or b[0] > kx2 + kh:
                continue
            if any(px1 <= (b[0] + b[2]) / 2 <= px2 and py1 <= cy <= py2 for px1, py1, px2, py2 in placard_zone):
                continue
            u = U(t)
            if sum(ch.isalpha() for ch in u) < 3 or ":" in u:
                continue
            cands.append((ktop - cy, i))
        cands.sort()
        pick = None
        if len(cands) >= 2:
            pick = cands[1][1]
        elif len(cands) == 1 and geom[cands[0][1]]["h"] >= 1.25 * kh:
            pick = cands[0][1]
        if pick is not None:
            out["manufacturer"] = (U(texts[pick]), pick)
    return out
