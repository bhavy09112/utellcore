"""perceive_plate / perceive_slip / perceive_cargo: privacy -> quality -> OCR (2 engines x 2 passes) -> parse -> fuse."""
from __future__ import annotations

import hashlib
import re
import time

import cv2
import numpy as np

from . import ocr as O
from .fuse import empty_read, fuse, gate_decision, merge_vlm
from .normalize import confusable_key
from .parse_label import LABEL_FIELDS, cluster_slots, parse_label, split_labels
from .parse_plate import parse_plate
from .parse_slip import (cells_for, column_lefts, find_header, header_fields, header_pairs, is_table_row, row_text,
                         rows_of, table_value)
from .privacy import guard, load_image
from .quality import assess, glare_near, quality_factor
from .types import PLATE_FIELDS, CargoObs, Label, PlateObs, PreparedImage, Privacy, Quality, Read, SlipLine, SlipObs
from . import vlm as V
from .vlm import get_vlm

MODES = ("crop", "full")


def _image_id(image) -> str:
    if isinstance(image, PreparedImage):
        return image.source_id
    if isinstance(image, (bytes, bytearray, memoryview)):
        return "sha1:" + hashlib.sha1(bytes(image)).hexdigest()[:16]
    import pathlib
    return pathlib.Path(str(image)).stem


def _geom(slots: list[O.Slot]) -> dict[int, dict]:
    return {i: dict(bbox=s.bbox, h=s.height, w=s.width, center=tuple(s.center), angle=O.angle_of(s.quad))
            for i, s in enumerate(slots)}


def _texts(slots, eng, mode) -> dict[int, str]:
    return {i: s.texts.get(f"{eng}_{mode}", "") for i, s in enumerate(slots)}


def _conf(slots, eng, i) -> float:
    return slots[i].conf(eng) if i is not None else 0.0


def _prep(image):
    t0 = time.perf_counter()
    if isinstance(image, PreparedImage):      # engine intake already ran the privacy guard on this (redacted) copy
        work, priv = image.bgr, image.privacy
        return work, priv, assess(work) if work is not None else Quality(ok=False, flags=["LOW_RES"]), 0.0
    img = load_image(image)
    work, priv = guard(img)
    t_priv = (time.perf_counter() - t0) * 1000
    q = assess(work)
    return work, priv, q, t_priv


def _fuse_field(per: dict[str, dict[str, tuple[str, int] | None]], key: str, slots, ran, work, qf,
                glare_check=True) -> Read:
    """per[eng][mode] = parse output dict."""
    reads, bbox = {}, None
    for eng in ran:
        r = {"crop": None, "full": None, "conf": 0.0}
        for mode in MODES:
            hit = per.get(eng, {}).get(mode, {}).get(key)
            if hit:
                r[mode] = hit[0]
                r["conf"] = max(r["conf"], slots[hit[1]].confs.get(f"{eng}_{mode}", 0.0))
                if bbox is None or eng == O_PRIMARY:
                    bbox = slots[hit[1]].bbox
        reads[eng] = r
    g = glare_near(work, bbox) if (glare_check and bbox) else 0.0
    return fuse(reads, ran, bbox=bbox, qfactor=qf, glare_frac=g)


O_PRIMARY = "rapidocr"


def _add_vlm(fields: dict[str, Read], work, kind: str, mapping: dict[str, str] | None = None):
    vlm = get_vlm()
    if vlm is None or work is None:
        return
    ok, buf = cv2.imencode(".jpg", work, [cv2.IMWRITE_JPEG_QUALITY, 90])
    try:
        out = vlm.read(buf.tobytes(), kind) if ok else {}
    except Exception:
        out = {}
    from .fuse import _canon
    from .normalize import confusable_key
    for k, rd in fields.items():
        src = (mapping or {}).get(k, k)
        if src not in out:
            continue
        v = _canon(out.get(src))
        rd.engines["vlm"] = v
        vals = [x for x in rd.engines.values()]
        rd.agree = all(x is not None for x in vals) and len({confusable_key(x) for x in vals}) == 1
        rd.exact_agree = all(x is not None for x in vals) and len(set(vals)) == 1
        if not rd.agree:
            rd.conf = round(rd.conf * 0.6, 3)
            rd.notes.append("vlm_disagrees")


# ---------------------------------------------------------------------------------------------- gated vision reader
def _near(b, target, margin_f=0.5) -> bool:
    if target is None:
        return True
    m = max(20.0, margin_f * max(target[2] - target[0], target[3] - target[1]))
    return not (b[2] < target[0] - m or b[0] > target[2] + m or b[3] < target[1] - m or b[1] > target[3] + m)


def _corpus(slots, bbox) -> list[str]:
    """Every raw OCR string (both engines, both passes) seen in the region (the whole image when bbox is unknown)."""
    out = []
    for s in slots:
        if _near(s.bbox, bbox):
            out.extend(t for t in s.texts.values() if t)
    return out


def _merge(rd: Read, res, value, slots, allow_vlm_only: bool = True) -> None:
    if rd is None or value is None:
        return
    if not allow_vlm_only and not any(v for e, v in rd.engines.items() if not e.startswith("vlm")):
        return          # table rows / labels: never create a read where OCR saw nothing
    merge_vlm(rd, res.reader, value, _corpus(slots, rd.bbox))


def _vlm_stage(kind: str, work, q, crit, apply, legacy_fields=None) -> None:
    """Run the deterministic gate; at most one VLM call per image; merge its reads. Never raises, never required.
    A legacy injected client (tests only, `vlm.set_vlm_client`) bypasses the gate exactly as before."""
    if work is None:
        return
    try:
        if get_vlm() is not None:
            if legacy_fields is not None:
                _add_vlm(legacy_fields, work, kind)
            return
        dec = gate_decision(crit, q)
        if not dec.escalate:
            return
        res = V.escalate(kind, work, dec.reason)
        if res is not None:
            apply(res)
    except Exception:  # noqa: BLE001
        return


def _apply_flat(fields: dict[str, Read], res, slots) -> None:
    for k, rd in fields.items():
        if k in res.fields:
            _merge(rd, res, res.fields[k], slots)


def _row_match(vals_by_field: dict[str, list[str]], row: dict) -> bool:
    for k, vs in vals_by_field.items():
        v = row.get(k)
        if v and confusable_key(v) in {confusable_key(x) for x in vs if x}:
            return True
    return False


def _apply_slip(hdr: dict[str, Read], lines: list[SlipLine], res, slots) -> None:
    _apply_flat(hdr, res, slots)
    used: set[int] = set()
    for row in res.rows:
        for i, ln in enumerate(lines):
            if i in used or not _row_match({"sku": [ln.sku.value, *ln.sku.engines.values()]}, row):
                continue
            used.add(i)
            _merge(ln.qty, res, row.get("qty"), slots, allow_vlm_only=False)
            _merge(ln.sku, res, row.get("sku"), slots, allow_vlm_only=False)
            break


def _apply_cargo(labels: list[Label], zone: Read, res, slots) -> None:
    _merge(zone, res, res.fields.get("zone_marker"), slots)
    used: set[int] = set()
    for row in res.rows:
        for i, lb in enumerate(labels):
            vals = {k: [getattr(lb, k).value, *getattr(lb, k).engines.values()] for k in ("sku", "serial", "po")}
            if i in used or not _row_match(vals, row):
                continue
            used.add(i)
            for k in ("po", "po_line", "sku", "serial", "gross_wt_kg", "approval_tag"):
                _merge(getattr(lb, k), res, row.get(k), slots, allow_vlm_only=False)
            break


def _empty_quality():
    return Quality(ok=False, flags=["LOW_RES"])


# ------------------------------------------------------------------------------------------------ plate
def perceive_plate(image) -> PlateObs:
    T0 = time.perf_counter()
    ran = O.ocr_engines_available()
    image_id = _image_id(image)
    work, priv, q, t_priv = _prep(image)
    timing = {"privacy_ms": round(t_priv, 1)}
    if work is None:
        return PlateObs(image_id=image_id, quality=_empty_quality(), privacy=priv,
                        fields={k: empty_read(ran, "undecodable_image") for k in PLATE_FIELDS}, lines=[],
                        timing_ms=timing, engines_used=ran)
    try:
        slots, tm = O.build_slots(work, merge=True)
    except Exception as e:  # never raise on bad input
        slots, tm = [], {"error": 0.0}
        timing["ocr_error"] = 1.0
    timing.update({k: round(v, 1) for k, v in tm.items()})
    geom = _geom(slots)
    t0 = time.perf_counter()
    per = {eng: {mode: parse_plate([(i, t) for i, t in _texts(slots, eng, mode).items() if t], geom) for mode in MODES}
           for eng in ran}
    qf = quality_factor(q)
    fields = {k: _fuse_field(per, k, slots, ran, work, qf) for k in PLATE_FIELDS}
    rd = fields["serial"]
    if rd.value is None:   # S/N key visible but value unreadable -> say where and why (glare check right of the key)
        hit = next((per[e][m].get("_serial_key_only") for e in ran for m in MODES if per[e][m].get("_serial_key_only")), None)
        if hit:
            rd.bbox = slots[hit[1]].bbox
            rd.notes.append("key_visible_value_unreadable")
            g = glare_near(work, rd.bbox, extend_right=6.0)
            if g > 0.02:
                rd.notes.append(f"glare_overlap:{g:.2f}")
    _vlm_stage("plate", work, q, [(k, fields[k]) for k in ("serial", "tag", "model")],
               lambda res: _apply_flat(fields, res, slots), legacy_fields=fields)
    timing["parse_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    timing["total_ms"] = round((time.perf_counter() - T0) * 1000, 1)
    return PlateObs(image_id=image_id, quality=q, privacy=priv, fields=fields, lines=O.ocr_lines(slots),
                    timing_ms=timing, engines_used=ran)


# ------------------------------------------------------------------------------------------------ cargo
def perceive_cargo(image) -> CargoObs:
    T0 = time.perf_counter()
    ran = O.ocr_engines_available()
    image_id = _image_id(image)
    work, priv, q, t_priv = _prep(image)
    timing = {"privacy_ms": round(t_priv, 1)}
    if work is None:
        return CargoObs(image_id=image_id, quality=_empty_quality(), privacy=priv, labels=[],
                        zone_marker=empty_read(ran, "undecodable_image"), timing_ms=timing, engines_used=ran)
    try:
        slots, tm = O.build_slots(work, merge=True)
    except Exception:
        slots, tm = [], {}
    timing.update({k: round(v, 1) for k, v in tm.items()})
    geom = _geom(slots)
    qf = quality_factor(q)
    t0 = time.perf_counter()
    texts_any = {i: (s.text("rapidocr") + " " + s.text("tesseract")) for i, s in enumerate(slots)}
    labels: list[Label] = []
    for block in cluster_slots(geom, list(range(len(slots)))):
        for lab_slots in split_labels(block, texts_any):
            per = {eng: {mode: parse_label([(i, slots[i].texts.get(f"{eng}_{mode}", "")) for i in lab_slots])
                         for mode in MODES} for eng in ran}
            if not any(per[e][m].get(k) for e in ran for m in MODES for k in ("po", "sku", "crate")):
                continue
            f = {k: _fuse_field(per, k, slots, ran, work, qf) for k in LABEL_FIELDS}
            cn = co = None
            if f["crate"].value and "/" in f["crate"].value:
                a, b = f["crate"].value.split("/", 1)
                cn, co = (int(a), int(b)) if a.isdigit() and b.isdigit() else (None, None)
            bb = [geom[i]["bbox"] for i in lab_slots]
            labels.append(Label(po=f["po"], po_line=f["po_line"], sku=f["sku"], serial=f["serial"], crate_no=cn,
                                crate_of=co, gross_wt_kg=f["gross_wt_kg"], approval_tag=f["approval_tag"],
                                bbox=[min(b[0] for b in bb), min(b[1] for b in bb), max(b[2] for b in bb),
                                      max(b[3] for b in bb)], crate=f["crate"]))
    per = {eng: {mode: parse_plate([(i, t) for i, t in _texts(slots, eng, mode).items() if t], geom) for mode in MODES}
           for eng in ran}
    zone = _fuse_field(per, "zone_marker", slots, ran, work, qf)
    _vlm_stage("cargo", work, q, [(n, getattr(lb, n)) for lb in labels for n in ("po", "serial")],
               lambda res: _apply_cargo(labels, zone, res, slots))
    timing["parse_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    timing["total_ms"] = round((time.perf_counter() - T0) * 1000, 1)
    return CargoObs(image_id=image_id, quality=q, privacy=priv, labels=labels, zone_marker=zone,
                    lines=O.ocr_lines(slots), timing_ms=timing, engines_used=ran)


# ------------------------------------------------------------------------------------------------ slip
def perceive_slip(image) -> SlipObs:
    T0 = time.perf_counter()
    ran = O.ocr_engines_available()
    image_id = _image_id(image)
    work, priv, q, t_priv = _prep(image)
    timing = {"privacy_ms": round(t_priv, 1)}
    if work is None:
        e = empty_read(ran, "undecodable_image")
        return SlipObs(image_id=image_id, quality=_empty_quality(), privacy=priv, po_number=e, slip_no=e, vendor=e,
                       date=e, lines=[], timing_ms=timing, engines_used=ran)
    try:
        slots, tm, twords = O.build_slots(work, merge=False, return_words=True)
    except Exception:
        slots, tm, twords = [], {}, []
    timing.update({k: round(v, 1) for k, v in tm.items()})
    geom = _geom(slots)
    qf = quality_factor(q)
    t0 = time.perf_counter()
    rows, page_angle = rows_of(geom, list(range(len(slots))))
    # header KEY: VALUE fields, per engine / pass, on row texts
    per = {}
    for eng in ran:
        per[eng] = {}
        for mode in MODES:
            tx = _texts(slots, eng, mode)
            hits = {}
            for row in rows:
                f = header_fields([row_text(row, tx)])
                for k, v in f.items():
                    if k not in hits:
                        # attribute to the slot in the row that contains the value text
                        src = next((i for i in row if v.replace(" ", "") in tx.get(i, "").upper().replace(" ", "")), row[0])
                        hits[k] = (v, src)
            per[eng][mode] = hits
    # geometric label/value pairs (a PO printed in a box UNDER its label, see READER_GENERALIZATION.md 'Hook'): fill only
    # keys that the strict KEY: VALUE parser found in NO engine / pass, so a strict value always wins. Values are the OCR
    # text of that engine / pass only (nothing is completed or invented).
    strict = {k for e in per for m in per[e] for k in per[e][m]}
    paired: set[str] = set()
    for eng in ran:
        for mode in MODES:
            tx = _texts(slots, eng, mode)
            for k, hit in header_pairs([(i, t) for i, t in tx.items() if t], geom).items():
                if k not in strict:
                    per[eng][mode].setdefault(k, hit)
                    paired.add(k)
    hdr = {k: _fuse_field(per, k, slots, ran, work, qf, glare_check=False) for k in ("po_number", "slip_no", "vendor", "date")}
    for k in paired:                   # value came ONLY from geometric pairing: flag it and keep confidence conservative
        if k in hdr and hdr[k].value:
            hdr[k].notes.append("header_pair_geometric")
            hdr[k].conf = round(min(hdr[k].conf, 0.85) * 0.9, 3)
    # line table
    lines: list[SlipLine] = []
    texts_any = {i: (s.text("rapidocr") or s.text("tesseract")) for i, s in enumerate(slots)}
    h_idx = find_header(rows, texts_any)
    if h_idx is not None:
        cols = column_lefts(rows[h_idx], geom, texts_any)
        if len(cols) >= 3:
            t1 = time.perf_counter()
            body = _fill_table_cells(work, slots, geom, rows, h_idx, cols, page_angle, twords, ran)
            timing["table_cells_ms"] = round((time.perf_counter() - t1) * 1000, 1)
            started = False
            for row in body:
                vals = {eng: {mode: table_value(cells_for(row, cols, geom, _texts(slots, eng, mode))) for mode in MODES}
                        for eng in ran}
                if not is_table_row([vals[e][m] for e in ran for m in MODES]):
                    if started:
                        break
                    continue
                started = True
                lines.append(_slip_line(row, vals, slots, geom, ran, qf))
    # slip_line: never invented. Only if NO row has a readable number, fall back to the row position and say so.
    if lines and all(ln.slip_line < 0 for ln in lines):
        for n, ln in enumerate(lines, 1):
            ln.slip_line = n
            if ln.line_read is not None:
                ln.line_read.notes.append("slip_line_positional_fallback")
    _vlm_stage("slip", work, q, [("po_number", hdr["po_number"])] + [("qty", ln.qty) for ln in lines],
               lambda res: _apply_slip(hdr, lines, res, slots), legacy_fields=hdr)
    timing["parse_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    timing["total_ms"] = round((time.perf_counter() - T0) * 1000, 1)
    return SlipObs(image_id=image_id, quality=q, privacy=priv, po_number=hdr["po_number"], slip_no=hdr["slip_no"],
                   vendor=hdr["vendor"], date=hdr["date"], lines=lines, lines_raw=O.ocr_lines(slots), timing_ms=timing,
                   engines_used=ran)


FILL_COLS = ("line", "qty", "uom")


def _fill_table_cells(work, slots, geom, rows, h_idx, cols, ang, twords, ran, max_rows=40):
    """Text detectors routinely miss isolated thin glyphs (a lone "1" in a QTY or LINE cell). For every body row that
    has a SKU-like token, read the EMPTY line/qty/uom cells directly from the table geometry (header column edges x
    row band) with both engines. Returns the body rows with any new cell slots appended."""
    from .parse_slip import SKU_RE, derotate_point
    hrow = rows[h_idx]
    hmed = float(np.median([geom[i]["h"] for i in hrow]))
    right = max(geom[i]["rx2"] for i in hrow) + 2 * hmed
    names = [c[0] for c in cols]
    body = [list(r) for r in rows[h_idx + 1: h_idx + 1 + max_rows]]
    new_slots, owners = [], []
    last_ry = None
    for r_i, row in enumerate(body):
        anytx = {i: (slots[i].text("rapidocr") or slots[i].text("tesseract")) for i in row}
        cells = cells_for(row, cols, geom, anytx)
        sku = re.sub(r"\s+", "", (cells.get("sku") or "").upper())
        ry = float(np.mean([geom[i]["ry"] for i in row]))
        if not SKU_RE.match(sku) or (last_ry is not None and ry - last_ry > 3.5 * hmed):
            if last_ry is not None:
                break          # table ended: never probe footer rows
            continue
        last_ry = ry
        for k, (name, x_left) in enumerate(cols):
            if name not in FILL_COLS:
                continue
            x_right = cols[k + 1][1] if k + 1 < len(cols) else right
            x1, x2 = x_left - 0.25 * hmed, x_right - 0.55 * hmed
            if x2 - x1 < 0.5 * hmed:
                continue
            if any(geom[i]["rx2"] > x1 + 0.2 * hmed and geom[i]["rx1"] < x2 - 0.2 * hmed for i in row):
                continue   # a detected box already covers this cell
            y1, y2 = ry - 0.62 * hmed, ry + 0.62 * hmed
            quad = np.array([derotate_point(x1, y1, ang), derotate_point(x2, y1, ang),
                             derotate_point(x2, y2, ang), derotate_point(x1, y2, ang)], np.float32)
            s = O.Slot(quad, source=f"table_cell:{name}")
            O.assign_words(s, twords)
            new_slots.append(s)
            owners.append(r_i)
    if new_slots:
        O.read_slots(work, new_slots, use_tesseract="tesseract" in ran, cell=True)
        for s, r_i in zip(new_slots, owners):
            idx = len(slots)
            slots.append(s)
            g = dict(bbox=s.bbox, h=s.height, w=s.width, center=tuple(s.center), angle=O.angle_of(s.quad))
            th = np.radians(-ang)
            c, sn = np.cos(th), np.sin(th)
            cx, cy = g["center"]
            g["rx"], g["ry"] = c * cx - sn * cy, sn * cx + c * cy
            g["rx1"], g["rx2"] = g["rx"] - g["w"] / 2, g["rx"] + g["w"] / 2
            geom[idx] = g
            body[r_i].append(idx)
            body[r_i].sort(key=lambda i: geom[i]["rx"])
    return body


def _row_conf(slots, row, eng, mode):
    cs = [slots[i].confs.get(f"{eng}_{mode}", 0.0) for i in row if slots[i].texts.get(f"{eng}_{mode}")]
    return float(np.mean(cs)) if cs else 0.0


def _slip_line(row, vals, slots, geom, ran, qf) -> SlipLine:
    bb = [geom[i]["bbox"] for i in row]
    bbox = [min(b[0] for b in bb), min(b[1] for b in bb), max(b[2] for b in bb), max(b[3] for b in bb)]

    def fz(key):
        reads = {eng: {"crop": vals[eng]["crop"].get(key), "full": vals[eng]["full"].get(key),
                       "conf": max(_row_conf(slots, row, eng, "crop"), _row_conf(slots, row, eng, "full"))}
                 for eng in ran}
        return fuse(reads, ran, bbox=bbox, qfactor=qf)

    sku, qty, ln, uom = fz("sku"), fz("qty"), fz("line"), fz("uom")
    # serials: element-wise fusion across engines
    lists = {eng: (vals[eng]["crop"]["serials"] or vals[eng]["full"]["serials"]) for eng in ran}
    n = max((len(v) for v in lists.values()), default=0)
    ser_reads = []
    for k in range(n):
        reads = {eng: {"crop": (vals[eng]["crop"]["serials"][k] if k < len(vals[eng]["crop"]["serials"]) else None),
                       "full": (vals[eng]["full"]["serials"][k] if k < len(vals[eng]["full"]["serials"]) else None),
                       "conf": max(_row_conf(slots, row, eng, "crop"), _row_conf(slots, row, eng, "full"))}
                 for eng in ran}
        ser_reads.append(fuse(reads, ran, bbox=bbox, qfactor=qf))
    descs = [vals[e][m]["description"] for e in ("tesseract", "rapidocr") if e in ran for m in MODES]
    desc = next((d for d in descs if d), "")
    line_no = int(ln.value) if ln.value and ln.value.isdigit() else -1
    return SlipLine(slip_line=line_no, sku=sku, qty=qty, uom=uom.value, serials=[r.value for r in ser_reads if r.value],
                    description=desc, bbox=bbox, line_read=ln, serials_read=ser_reads)
