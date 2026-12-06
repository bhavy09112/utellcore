"""Ship-tag / crate-label parsing (SPEC "SHIP TAG / CRATE LABEL") + grouping of text slots into individual labels."""
from __future__ import annotations

import re

from .parse_plate import APPROVAL_KEY, SEP, SERIAL_KEY, U, approval_tag, fk, value_after

PO_VAL = r"([A-Z0-9][A-Z0-9\-]{3,24}?)(?=\s|L[I1]NE|$)"


def label_line_fields(u: str) -> dict[str, str]:
    out: dict[str, str] = {}
    at = approval_tag(u)
    if at:
        out["approval_tag"] = at
    u = re.sub(APPROVAL_KEY + ".*", "", u)
    m = re.search(r"(?<![A-Z])P\s*[O0]\s*(?:N[O0]\.?)?" + SEP + PO_VAL, u)
    if m:
        out["po"] = m.group(1).strip("-")
    m = re.search(r"L[I1]NE" + SEP + r"(\d{1,3})(?!\d)", u)
    if m:
        out["po_line"] = m.group(1)
    v = value_after(u, fk("SKU"))
    if v:
        out["sku"] = v
    v = value_after(u, SERIAL_KEY, r"([A-Z0-9][A-Z0-9\-]{3,24})")
    if v:
        out["serial"] = v
    m = re.search(r"CRATE\s*(\d{1,3})\s*(?:OF|0F|/)\s*(\d{1,3})(?!\d)", u)
    if m:
        out["crate"] = f"{m.group(1)}/{m.group(2)}"
    m = re.search(fk("GROSS W") + r"(?:T|EIGHT)\.?" + SEP + r"(\d{1,6})\s*K", u)
    if m:
        out["gross_wt_kg"] = m.group(1)
    if re.search(r"SHIP\s*T[O0]", u):
        out["_ship_to"] = "1"
    return out


LABEL_FIELDS = ("po", "po_line", "sku", "serial", "crate", "gross_wt_kg", "approval_tag")


def cluster_slots(geom: dict[int, dict], idxs: list[int], dx=1.6, dy=1.1) -> list[list[int]]:
    """Proximity grouping of text boxes into blocks (labels/plates/placards are separated by blank space)."""
    parent = {i: i for i in idxs}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a in idxs:
        ba, ha = geom[a]["bbox"], geom[a]["h"]
        for b in idxs:
            if b <= a:
                continue
            bb, hb = geom[b]["bbox"], geom[b]["h"]
            h = min(ha, hb)
            if max(ha, hb) > 2.2 * h:   # very different text sizes (placard vs label) never chain
                continue
            if (ba[0] - dx * h <= bb[2] and bb[0] - dx * h <= ba[2] and
                    ba[1] - dy * h <= bb[3] and bb[1] - dy * h <= ba[3]):
                parent[find(a)] = find(b)
    groups: dict[int, list[int]] = {}
    for i in idxs:
        groups.setdefault(find(i), []).append(i)
    return [sorted(g, key=lambda i: geom[i]["bbox"][1]) for g in groups.values()]


def split_labels(block: list[int], texts_any: dict[int, str]) -> list[list[int]]:
    """Split a block at each SHIP TO line if the current label already has a PO/SKU (stacked labels touching)."""
    labels, cur, has = [], [], False
    for i in block:
        f = label_line_fields(U(texts_any.get(i, "")))
        if "_ship_to" in f and has:
            labels.append(cur)
            cur, has = [], False
        cur.append(i)
        if "po" in f or "sku" in f:
            has = True
    if cur:
        labels.append(cur)
    return labels


def parse_label(view: list[tuple[int, str]]) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for i, t in view:
        for k, v in label_line_fields(U(t)).items():
            if not k.startswith("_") and k not in out:
                out[k] = (v, i)
    return out
