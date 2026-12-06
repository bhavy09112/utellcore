"""Packing slip / delivery note parsing (SPEC "PACKING SLIP / DELIVERY NOTE").

Header fields are parsed as KEY: VALUE from text rows. The line table is recovered geometrically: the header row
(LINE | SKU | DESCRIPTION | QTY | UOM | SERIAL(S)) gives column left edges; every body row's text is assigned to columns
by x position (character-proportional inside a box, so merged boxes and missing spaces are handled).
Geometry is shared by both engines; only the text differs per engine.
"""
from __future__ import annotations

import re

import numpy as np

from .parse_label import PO_VAL
from .parse_plate import SEP, U

HEADER_WORDS = [("line", r"LINE|LN"), ("sku", r"SKU|ITEM|PART"), ("description", r"DESC\w*"),
                ("qty", r"QTY|QUANTITY"), ("uom", r"UOM|UNIT"), ("serials", r"SERIAL\w*")]
SKU_RE = re.compile(r"^[A-Z0-9]{2,}(?:-[A-Z0-9]+)+$")


def rows_of(geom: dict[int, dict], idxs: list[int]) -> tuple[list[list[int]], float]:
    """Group slots into text rows in a de-rotated frame. Returns (rows, page angle in degrees)."""
    if not idxs:
        return [], 0.0
    angs = [geom[i]["angle"] for i in idxs if geom[i]["w"] > 2 * geom[i]["h"]]
    ang = float(np.median(angs)) if angs else 0.0
    th = np.radians(-ang)
    c, s = np.cos(th), np.sin(th)
    for i in idxs:
        cx, cy = geom[i]["center"]
        geom[i]["rx"] = c * cx - s * cy
        geom[i]["ry"] = s * cx + c * cy
        b = geom[i]["bbox"]
        geom[i]["rx1"] = geom[i]["rx"] - geom[i]["w"] / 2
        geom[i]["rx2"] = geom[i]["rx"] + geom[i]["w"] / 2
    hmed = float(np.median([geom[i]["h"] for i in idxs]))
    order = sorted(idxs, key=lambda i: geom[i]["ry"])
    rows: list[list[int]] = []
    for i in order:
        if rows and abs(geom[i]["ry"] - np.mean([geom[j]["ry"] for j in rows[-1]])) < 0.55 * hmed:
            rows[-1].append(i)
        else:
            rows.append([i])
    return [sorted(r, key=lambda i: geom[i]["rx"]) for r in rows], ang


def derotate_point(rx: float, ry: float, ang: float) -> tuple[float, float]:
    th = np.radians(-ang)
    c, s = np.cos(th), np.sin(th)
    return c * rx + s * ry, -s * rx + c * ry


def row_text(row: list[int], texts: dict[int, str]) -> str:
    return " ".join(texts.get(i, "") for i in row if texts.get(i)).strip()


def header_fields(view_rows: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for t in view_rows:
        u = U(t)
        m = re.search(r"^(.*?)\s*DELIVERY\s*N[O0]TE", u)
        if m and "vendor" not in out and m.group(1).strip():
            out["vendor"] = m.group(1).strip(" -|")
        m = re.search(r"(?<![A-Z])N[O0]\s*[.:;]\s*([A-Z0-9][A-Z0-9\-]{3,24}?)(?=\s|DATE|$)", u)
        if m and "slip_no" not in out:
            out["slip_no"] = m.group(1)
        m = re.search(r"DATE" + SEP + r"(\d{4}-\d{2}-\d{2}|\d{2}[/.]\d{2}[/.]\d{4})", u)
        if m and "date" not in out:
            out["date"] = m.group(1)
        m = re.search(r"(?:CUSTOMER|CUST\.?)\s*P\s*[O0]\s*(?:N[O0]\.?|NUMBER)?" + SEP + PO_VAL.replace("L[I1]NE", "SHIP"), u)
        if m and "po_number" not in out:
            out["po_number"] = m.group(1).strip("-")
    return out


def find_header(rows: list[list[int]], texts_any: dict[int, str]) -> int | None:
    for r, row in enumerate(rows):
        u = U(row_text(row, texts_any))
        if re.search(r"SKU|ITEM", u) and re.search(r"QTY|QUANTITY", u):
            return r
    return None


def column_lefts(row: list[int], geom, texts_any) -> list[tuple[str, float]]:
    cols = []
    for i in row:
        u = U(texts_any.get(i, ""))
        if not u:
            continue
        n = max(1, len(u))
        for name, pat in HEADER_WORDS:
            m = re.search(pat, u)
            if m:
                x = geom[i]["rx1"] + geom[i]["w"] * (m.start() / n)
                cols.append((name, x))
    seen, out = set(), []
    for name, x in sorted(cols, key=lambda c: c[1]):
        if name not in seen:
            seen.add(name)
            out.append((name, x))
    return out


def cells_for(row: list[int], cols, geom, texts: dict[int, str]) -> dict[str, str]:
    cells: dict[str, list[str]] = {}
    for i in row:
        t = texts.get(i, "")
        if not t:
            continue
        n = len(t)
        h = geom[i]["h"]
        buf: dict[str, str] = {}
        for k, ch in enumerate(t):
            x = geom[i]["rx1"] + geom[i]["w"] * ((k + 0.5) / n)
            col = None
            for name, cx in cols:
                if cx <= x + 0.5 * h:
                    col = name
            if col is None:
                col = cols[0][0]
            buf[col] = buf.get(col, "") + ch
        for col, s in buf.items():
            cells.setdefault(col, []).append(s.strip())
    return {k: " ".join(x for x in v if x).strip() for k, v in cells.items()}


def table_value(cells: dict[str, str]) -> dict:
    """Normalise one engine's cell strings into field values (formatting only, no character repair)."""
    out = {}
    line = re.search(r"\d{1,3}", cells.get("line", ""))
    out["line"] = line.group(0) if line else None
    sku = re.sub(r"\s+", "", U(cells.get("sku", ""))).strip("|.,")
    out["sku"] = sku or None
    q = re.search(r"\d{1,6}", cells.get("qty", ""))
    out["qty"] = q.group(0) if q else None
    uom = re.sub(r"[^A-Z]", "", U(cells.get("uom", "")))
    out["uom"] = uom or None
    ser = [s for s in re.split(r"[,;\s]+", U(cells.get("serials", ""))) if len(s) >= 4]
    out["serials"] = ser
    out["description"] = cells.get("description", "").strip()
    return out


def is_table_row(vals: list[dict]) -> bool:
    for v in vals:
        if v.get("line") and v.get("sku") and SKU_RE.match(v["sku"]):
            return True
        if v.get("sku") and SKU_RE.match(v["sku"]) and v.get("qty"):
            return True
    return False
