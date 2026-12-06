"""Generate the utellcore physical kit: print-ready A4 PDF + PNG copies of every anchor + a layout manifest.

    uv run --extra docs python scripts/generate_physical_kit.py [--out data/physical_kit]

Output (default data/physical_kit/):
    utellcore_physical_kit.pdf   page 1 instructions, 4 zone placards (A4 landscape), gate-tag sticker sheet (10 tags),
                                 test nameplates, packing slip, crate labels
    png/                         every QR and AprilTag as a PNG
    kit_manifest.json            page index + rectangle (PDF points, origin top-left) of each anchor-bearing item

Everything is SYNTHETIC (fictional vendors/models/serials/zones); no real people or brands. QR codes come from
cv2.QRCodeEncoder (no new dependency); AprilTags (36h11) from cv2.aruco.generateImageMarker; both are drawn as vector
modules, so they stay crisp at any print size. Text on nameplates, slip and labels is the exact text the synthetic
test photos use (scripts/make_images.py), read from data/helios/equipment_schedule.csv so serials cannot drift.
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import sys

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from siteproof.perception.anchors import APRILTAG_FAMILY, APRILTAG_REGISTRY, apriltag_id_for  # noqa: E402

try:
    from reportlab.lib.units import mm
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas as rl_canvas
except ImportError:  # pragma: no cover
    rl_canvas = None

PAGE_P = (210 * 2.834645669, 297 * 2.834645669)   # A4 portrait in points
PAGE_L = (PAGE_P[1], PAGE_P[0])                    # A4 landscape

ZONE_PLACARDS = [  # payload, title shown on the placard
    ("ZONE:L3-PR-01", "LEVEL 3 PLANT ROOM"),
    ("ZONE:L4-PR-02", "LEVEL 4 PLANT ROOM"),
    ("ZONE:YARD-B2", "LAYDOWN YARD B, BAY 2"),
    ("ZONE:GATE-NORTH", "NORTH GATE RECEIVING"),
]
GATE_TAGS = [f"TAG:SP-{n:04d}" for n in range(1, 11)]
YELLOW, BLACK = (246 / 255, 200 / 255, 30 / 255), (15 / 255, 15 / 255, 15 / 255)


# ----------------------------------------------------------------------------------------------------------- codes
def qr_matrix(payload: str) -> np.ndarray:
    """Boolean module matrix (True = dark), no quiet zone. ECC level Q."""
    p = cv2.QRCodeEncoder_Params()
    p.correction_level = cv2.QRCodeEncoder_CORRECT_LEVEL_Q
    img = cv2.QRCodeEncoder.create(p).encode(payload)
    if img is None or img.size == 0:
        raise RuntimeError(f"QR encode failed for {payload!r}")
    return img == 0


def tag_matrix(tag_id: int) -> np.ndarray:
    """8x8 boolean matrix of an AprilTag 36h11 (1-module black border included)."""
    d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, APRILTAG_FAMILY))
    return cv2.aruco.generateImageMarker(d, tag_id, 8, borderBits=1) == 0


def matrix_png(m: np.ndarray, path: pathlib.Path, quiet: int, px: int) -> None:
    big = np.pad(~m, quiet, constant_values=True).astype(np.uint8) * 255
    cv2.imwrite(str(path), cv2.resize(big, None, fx=px, fy=px, interpolation=cv2.INTER_NEAREST))


def draw_matrix(c, m: np.ndarray, x: float, y_top: float, module: float, page_h: float) -> None:
    """Vector-draw a module matrix with its top-left corner at (x, y_top) (top-left origin, points)."""
    path = c.beginPath()
    n = m.shape[0]
    for r in range(n):
        col = 0
        while col < n:
            if m[r, col]:
                start = col
                while col < n and m[r, col]:
                    col += 1
                path.rect(x + start * module, page_h - (y_top + (r + 1) * module), (col - start) * module, module)
            else:
                col += 1
    c.setFillColorRGB(0, 0, 0)
    c.drawPath(path, stroke=0, fill=1)


def code_block(c, m: np.ndarray, x: float, y_top: float, size: float, quiet: int, page_h: float) -> float:
    """White panel with a code inside; `size` is the CODE size (without quiet zone). Returns the panel size."""
    module = size / m.shape[0]
    panel = size + 2 * quiet * module
    c.setFillColorRGB(1, 1, 1)
    c.rect(x, page_h - (y_top + panel), panel, panel, stroke=0, fill=1)
    draw_matrix(c, m, x + quiet * module, y_top + quiet * module, module, page_h)
    return panel


# ---------------------------------------------------------------------------------------------------------- helpers
def fit_font(text: str, font: str, max_w: float, start: float, min_size: float = 8) -> float:
    s = start
    while stringWidth(text, font, s) > max_w and s > min_size:
        s -= 1
    return s


def ctext(c, text, cx, y_top, page_h, font="Helvetica-Bold", size=12, color=BLACK):
    c.setFont(font, size)
    c.setFillColorRGB(*color)
    c.drawCentredString(cx, page_h - y_top, text)


def ltext(c, text, x, y_top, page_h, font="Helvetica", size=10, color=BLACK):
    c.setFont(font, size)
    c.setFillColorRGB(*color)
    c.drawString(x, page_h - y_top, text)


def wrap(c, text, x, y_top, width, page_h, font="Helvetica", size=10, lead=None, color=BLACK):
    lead = lead or size * 1.35
    for line in simpleSplit(text, font, size, width):
        ltext(c, line, x, y_top, page_h, font, size, color)
        y_top += lead
    return y_top


# --------------------------------------------------------------------------------------------------------- sections
def page_instructions(c, manifest) -> None:
    W, H = PAGE_P
    ltext(c, "utellcore physical test kit", 18 * mm, 24 * mm, H, "Helvetica-Bold", 24)
    ltext(c, "SYNTHETIC SAMPLES ONLY - Project Helios demo (fictional vendors, models, serials, zones)", 18 * mm,
          31 * mm, H, "Helvetica-Bold", 9.5, (0.7, 0.1, 0.1))
    y = 42 * mm
    sections = [
        ("1. Print", "Print this PDF on A4 at 100% / 'Actual size' (NOT 'Fit to page'). Check the ruler below: the line must "
                     "measure exactly 100 mm. Colour is nicer, black and white works. Use matt paper if you can (glossy paper "
                     "reflects the room lights back into the camera)."),
        ("2. Put it up", "Tape each Zone Placard (pages 2-5) flat on a wall or door, at about chest height, one per area you "
                         "want to simulate. Peel-and-stick Gate Tags (page 6) go on a crate, a piece of equipment or a "
                         "clipboard. Test nameplates (pages 7-8), the packing slip (page 9) and the crate labels (page 10) "
                         "can be taped next to a placard, or held in the frame."),
        ("3. Shoot", "Hold the phone about 40-80 cm from the item, roughly square-on (up to 25 degrees off-axis still decodes). "
                     "Keep the QR code and the AprilTag fully inside the frame, tap to focus, and avoid a bright light "
                     "reflecting off the paper. Take 2-3 frames; a burst is fine, utellcore picks the sharpest."),
        ("4. Two-minute test", "(a) Photograph the L3-PR-01 placard together with the CH-03 nameplate: the zone and the serial "
                               "are read, expected PROCEED path. (b) Same placard with the CH-04 nameplate: wrong room / FAT "
                               "hold, expected HOLD. (c) Photograph the UPS nameplates VU12-B8812 and VU12-88812 one after "
                               "the other: they differ by one character and must never be merged. (d) Photograph the "
                               "packing slip, then the crate labels. (e) Cover the QR with your thumb: the AprilTag alone "
                               "still identifies the zone."),
        ("5. What the codes mean", "Zone placards carry a QR with payload ZONE:<zone id> plus an AprilTag (36h11) in the "
                                   "corner. Gate Tags carry TAG:SP-xxxx plus an AprilTag. Any other QR is reported as an "
                                   "unrecognized anchor and is never trusted. Human-readable text is printed under each "
                                   "code so a person can always verify what the camera saw."),
    ]
    for head, body in sections:
        ltext(c, head, 18 * mm, y, H, "Helvetica-Bold", 12)
        y = wrap(c, body, 18 * mm, y + 15, W - 36 * mm, H, "Helvetica", 10.5)
        y += 14
    # ruler
    ry = y + 10
    c.setStrokeColorRGB(0, 0, 0)
    c.setLineWidth(1)
    x0 = 18 * mm
    c.line(x0, H - ry, x0 + 100 * mm, H - ry)
    for k in range(0, 101, 10):
        c.line(x0 + k * mm, H - ry, x0 + k * mm, H - ry - (4 if k % 50 else 6))
    ltext(c, "0", x0 - 2, ry + 14, H, size=8)
    ltext(c, "100 mm", x0 + 100 * mm - 14, ry + 14, H, size=8)
    ltext(c, "Kit contents", 18 * mm, ry + 40, H, "Helvetica-Bold", 12)
    contents = ("4 zone placards (L3-PR-01, L4-PR-02, YARD-B2, GATE-NORTH) | 10 gate tags SP-0001..SP-0010 | 4 test "
                "nameplates (CH-04, CH-03, UPS-05, UPS-06) | 1 Helix Thermal delivery note | 2 crate labels. "
                "AprilTag id registry: docs/PHYSICAL_KIT.md.")
    wrap(c, contents, 18 * mm, ry + 55, W - 36 * mm, H, "Helvetica", 10)
    ltext(c, "Generated by scripts/generate_physical_kit.py - SYNTHETIC SAMPLE", 18 * mm, 285 * mm, H, size=8,
          color=(0.4, 0.4, 0.4))


def page_placard(c, page_idx: int, payload: str, title: str, manifest: list) -> None:
    W, H = PAGE_L
    zone_id = payload.split(":", 1)[1]
    x0, y0, x1, y1 = 8 * mm, 8 * mm, W - 8 * mm, H - 8 * mm
    c.setFillColorRGB(*YELLOW)
    c.rect(x0, H - y1, x1 - x0, y1 - y0, stroke=0, fill=1)
    c.setStrokeColorRGB(*BLACK)
    c.setLineWidth(14)
    c.rect(x0 + 7, H - y1 + 7, x1 - x0 - 14, y1 - y0 - 14, stroke=1, fill=0)
    for cx, cy in [(x0 + 24, y0 + 24), (x1 - 24, y0 + 24), (x0 + 24, y1 - 24), (x1 - 24, y1 - 24)]:
        c.setFillColorRGB(0.6, 0.6, 0.6)
        c.circle(cx, H - cy, 5, stroke=1, fill=1)
    # QR (left)
    qr = qr_matrix(payload)
    qx, qy, qsize = 22 * mm, 24 * mm, 84 * mm
    panel = code_block(c, qr, qx, qy, qsize, 3, H)
    ctext(c, payload, qx + panel / 2, qy + panel + 13 * mm, H, "Helvetica-Bold",
          fit_font(payload, "Helvetica-Bold", panel + 6 * mm, 34))
    # zone id + name (right)
    rx0, rx1 = qx + panel + 14 * mm, x1 - 18 * mm
    cx = (rx0 + rx1) / 2
    ctext(c, zone_id, cx, 70 * mm, H, "Helvetica-Bold", fit_font(zone_id, "Helvetica-Bold", rx1 - rx0, 96))
    ty = 88 * mm
    for line in simpleSplit(title, "Helvetica-Bold", 30, rx1 - rx0):
        ctext(c, line, cx, ty, H, "Helvetica-Bold", 30)
        ty += 36
    # AprilTag (bottom-right corner)
    tid = apriltag_id_for(payload)
    tmat = tag_matrix(tid)
    tsize = 44 * mm
    tpanel = tsize * 10 / 8
    tx, ty0 = x1 - 18 * mm - tpanel, y1 - 18 * mm - tpanel
    code_block(c, tmat, tx, ty0, tsize, 1, H)
    ctext(c, f"AprilTag 36h11  id {tid}", tx + tpanel / 2, ty0 - 3 * mm, H, "Helvetica-Bold", 11)
    ltext(c, "SYNTHETIC DEMO PLACARD - PROJECT HELIOS (FICTIONAL)", rx0, y1 - 12 * mm, H, "Helvetica-Bold", 10,
          (0.25, 0.2, 0.0))
    manifest.append(dict(kind="PLACARD", payload=payload, apriltag_id=tid, page=page_idx,
                         rect_pt=[x0, y0, x1, y1], qr_rect_pt=[qx, qy, qx + panel, qy + panel],
                         tag_rect_pt=[tx, ty0, tx + tpanel, ty0 + tpanel]))


def page_stickers(c, page_idx: int, manifest: list) -> None:
    W, H = PAGE_P
    ctext(c, "utellcore Gate Tags SP-0001 .. SP-0010 (peel-and-stick) - SYNTHETIC SAMPLE", W / 2, 14 * mm, H,
          "Helvetica-Bold", 10)
    sw, sh, gx, gy = 92 * mm, 48 * mm, 4 * mm, 4 * mm
    left = (W - (2 * sw + gx)) / 2
    top = 22 * mm
    for i, payload in enumerate(GATE_TAGS):
        col, row = i % 2, i // 2
        x, y = left + col * (sw + gx), top + row * (sh + gy)
        c.setFillColorRGB(1, 1, 1)
        c.setStrokeColorRGB(0.45, 0.45, 0.45)
        c.setLineWidth(0.6)
        c.setDash(3, 2)
        c.roundRect(x, H - (y + sh), sw, sh, 3 * mm, stroke=1, fill=1)
        c.setDash()
        ser = payload.split(":", 1)[1]
        qpanel = code_block(c, qr_matrix(payload), x + 2 * mm, y + 2 * mm, 33 * mm, 2, H)
        tx0 = x + qpanel + 6 * mm
        ltext(c, ser, tx0, y + 14 * mm, H, "Helvetica-Bold", 24)
        ltext(c, payload, tx0, y + 21 * mm, H, "Helvetica-Bold", 10)
        tid = apriltag_id_for(payload)
        tsize = 17.6 * mm
        code_block(c, tag_matrix(tid), x + sw - 2 * mm - tsize * 10 / 8, y + sh - 2 * mm - tsize * 10 / 8, tsize, 1, H)
        ltext(c, "GATE TAG", tx0, y + 33 * mm, H, "Helvetica-Bold", 8, (0.3, 0.3, 0.3))
        ltext(c, f"AprilTag id {tid}", tx0, y + 38 * mm, H, "Helvetica", 7.5, (0.35, 0.35, 0.35))
        ltext(c, "SYNTHETIC", tx0, y + 43 * mm, H, "Helvetica", 7.5, (0.35, 0.35, 0.35))
        manifest.append(dict(kind="GATE_TAG", payload=payload, apriltag_id=tid, page=page_idx,
                             rect_pt=[x, y, x + sw, y + sh]))


def load_assets() -> dict:
    with open(ROOT / "data" / "helios" / "equipment_schedule.csv", encoding="utf-8") as f:
        return {r["tag"]: r for r in csv.DictReader(f)}


def plate_lines(row: dict, tag: str | None, mfd: str) -> list[tuple[str, str, float]]:
    """Same text as scripts/make_images.render_plate: (kind, text, font size)."""
    L = [("mfr", row["manufacturer"].upper(), 24), ("desc", row["description"].upper(), 14)]
    if tag:
        L.append(("kv", f"TAG: {tag}", 17))
    L += [("kv", f"MODEL: {row['model']}", 17), ("kv", f"S/N: {row['serial']}", 17),
          ("kv", f"VOLTS: {row['voltage_v']} V   PH: 3   HZ: {row['freq_hz']}", 17),
          ("kv", f"CAPACITY: {row['capacity'].upper()}", 17), ("kv", f"WEIGHT: {row['weight_kg']} KG", 17),
          ("kv", f"MFD: {mfd}", 17)]
    return L


def draw_plate(c, x, y_top, w, row, tag, mfd, caption, H) -> float:
    lines = plate_lines(row, tag, mfd)
    h = 12 * mm + sum(s * 1.4 for _, _, s in lines) + 34
    c.setFillColorRGB(0.80, 0.81, 0.83)
    c.setStrokeColorRGB(0.35, 0.35, 0.38)
    c.setLineWidth(3)
    c.roundRect(x, H - (y_top + h), w, h, 14, stroke=1, fill=1)
    c.setStrokeColorRGB(0.93, 0.93, 0.95)
    c.setLineWidth(0.8)
    c.roundRect(x + 5, H - (y_top + h) + 5, w - 10, h - 10, 11, stroke=1, fill=0)
    for cx, cy in [(x + 16, y_top + 16), (x + w - 16, y_top + 16), (x + 16, y_top + h - 16), (x + w - 16, y_top + h - 16)]:
        c.setFillColorRGB(0.55, 0.55, 0.58)
        c.setStrokeColorRGB(0.3, 0.3, 0.33)
        c.setLineWidth(1)
        c.circle(cx, H - cy, 5, stroke=1, fill=1)
    ty = y_top + 12 * mm
    for kind, text, size in lines:
        ty += size
        ltext(c, text, x + 14 * mm, ty, H, "Helvetica-Bold", size, (0.12, 0.12, 0.15))
        ty += size * 0.4
    ltext(c, "SYNTHETIC SAMPLE - FICTIONAL VENDOR", x + 14 * mm, y_top + h - 12, H, "Helvetica", 8.5, (0.3, 0.3, 0.33))
    wrap(c, caption, x, y_top + h + 12, w, H, "Helvetica-Oblique", 8.5, color=(0.35, 0.35, 0.35))
    return y_top + h + 12 + 30


def page_plates(c, A, items: list, title: str) -> None:
    W, H = PAGE_P
    ltext(c, title, 18 * mm, 18 * mm, H, "Helvetica-Bold", 12)
    ltext(c, "SYNTHETIC SAMPLE - cut out or photograph on the page. Not real equipment.", 18 * mm, 24 * mm, H, size=9,
          color=(0.7, 0.1, 0.1))
    y = 34 * mm
    for tag, plate_tag, mfd, caption in items:
        y = draw_plate(c, 18 * mm, y, W - 36 * mm, A[tag], plate_tag, mfd, caption, H) + 6 * mm


def page_slip(c) -> None:
    W, H = PAGE_P
    ltext(c, "SYNTHETIC SAMPLE - FICTIONAL VENDOR - test packing slip for scenario G1 (PO-2026-0814)", 18 * mm, 12 * mm, H,
          "Helvetica-Bold", 8.5, (0.7, 0.1, 0.1))
    ltext(c, "HELIX THERMAL  DELIVERY NOTE", 20 * mm, 38 * mm, H, "Helvetica-Bold", 22)
    ltext(c, "Fictional Industrial Estate, Unit 7 - SYNTHETIC VENDOR", 20 * mm, 45 * mm, H, size=9, color=(0.3, 0.3, 0.35))
    c.setStrokeColorRGB(0.15, 0.15, 0.2)
    c.setLineWidth(1.2)
    c.line(20 * mm, H - 49 * mm, W - 20 * mm, H - 49 * mm)
    ltext(c, "No: HT-DN-88231", 20 * mm, 58 * mm, H, "Helvetica-Bold", 12)
    ltext(c, "Date: 2026-12-07", 105 * mm, 58 * mm, H, "Helvetica-Bold", 12)
    ltext(c, "Customer PO: PO-2026-0814", 20 * mm, 67 * mm, H, "Helvetica-Bold", 12)
    ltext(c, "Ship to: Project Helios (synthetic)", 105 * mm, 67 * mm, H, size=11)
    cols = [("LINE", 21), ("SKU", 33), ("DESCRIPTION", 71), ("QTY", 119), ("UOM", 131), ("SERIAL(S)", 144)]
    left, right, top, rh = 19 * mm, W - 19 * mm, 80 * mm, 11 * mm
    rows = [("2", "HT-AC300-415V50", "300 TR air-cooled chiller", "1", "EA", "4482Q9012"),
            ("3", "HT-VIB-KIT-02", "Spring vibration isolator kit", "2", "EA", "")]
    n = len(rows)
    c.setFillColorRGB(0.87, 0.87, 0.85)
    c.rect(left, H - (top + rh), right - left, rh, stroke=0, fill=1)
    c.setStrokeColorRGB(0.2, 0.2, 0.25)
    c.setLineWidth(0.9)
    c.rect(left, H - (top + rh * (n + 1)), right - left, rh * (n + 1), stroke=1, fill=0)
    for i in range(1, n + 1):
        c.line(left, H - (top + rh * i), right, H - (top + rh * i))
    for _, cx in cols[1:]:
        c.line((cx - 2) * mm, H - top, (cx - 2) * mm, H - (top + rh * (n + 1)))
    for name, cx in cols:
        ltext(c, name, cx * mm, top + 7 * mm, H, "Helvetica-Bold", 9.5)
    for i, r in enumerate(rows, 1):
        for (_, cx), v in zip(cols, r):
            size = fit_font(v, "Helvetica", (right - cx * mm - 2 * mm) if cx == 144 else 40 * mm if cx == 71 else 90 * mm, 10.5)
            ltext(c, v, cx * mm, top + rh * i + 7 * mm, H, "Helvetica", size)
    yb = top + rh * (n + 1) + 20 * mm
    ltext(c, "Goods received in good order and condition (subject to inspection).", 20 * mm, yb, H, size=10,
          color=(0.25, 0.25, 0.3))
    ltext(c, "Received by (site ID): ____________      Vehicle: ____________", 20 * mm, yb + 14 * mm, H, size=10,
          color=(0.25, 0.25, 0.3))
    ltext(c, "SYNTHETIC SAMPLE - FICTIONAL VENDOR - NOT A REAL DOCUMENT", 20 * mm, 285 * mm, H, size=8,
          color=(0.4, 0.4, 0.45))


def page_labels(c) -> None:
    W, H = PAGE_P
    ltext(c, "Test crate labels (scenario G1) - SYNTHETIC SAMPLE", 18 * mm, 18 * mm, H, "Helvetica-Bold", 12)
    ltext(c, "Tape one to a box. The vibration-kit label is CRATE 1 OF 2; its twin is deliberately not provided.", 18 * mm,
          24 * mm, H, size=9, color=(0.7, 0.1, 0.1))
    labels = [
        ["SHIP TO: PROJECT HELIOS (SYNTHETIC)", "PO: PO-2026-0814   LINE: 2", "SKU: HT-AC300-415V50", "S/N: 4482Q9012",
         "CRATE 1 OF 1", "GROSS WT: 5150 KG", "APPROVAL TAG: SUB-23-6400 R2"],
        ["SHIP TO: PROJECT HELIOS (SYNTHETIC)", "PO: PO-2026-0814   LINE: 3", "SKU: HT-VIB-KIT-02",
         "CRATE 1 OF 2", "GROSS WT: 85 KG"],
    ]
    y = 34 * mm
    for rows in labels:
        h = 14 * mm + len(rows) * 11.5 * mm + 16 * mm
        c.setFillColorRGB(0.97, 0.96, 0.93)
        c.setStrokeColorRGB(0.1, 0.1, 0.1)
        c.setLineWidth(2)
        c.rect(25 * mm, H - (y + h), W - 50 * mm, h, stroke=1, fill=1)
        ty = y + 14 * mm
        for r in rows:
            head = r.startswith("SHIP TO") or r.startswith("CRATE")
            font = "Helvetica-Bold" if head else "Courier-Bold"
            size = 15 if r.startswith("SHIP TO") else 19
            ltext(c, r, 33 * mm, ty, H, font, size, (0.09, 0.09, 0.1))
            ty += 11.5 * mm
        bx = 33 * mm
        rng = np.random.default_rng(len(rows))   # decorative stripe (not a barcode)
        while bx < W - 60 * mm:
            bw = float(rng.integers(1, 4)) * 0.7
            c.setFillColorRGB(0.1, 0.1, 0.1)
            c.rect(bx, H - (y + h - 6 * mm), bw, 8 * mm, stroke=0, fill=1)
            bx += bw + float(rng.integers(1, 4)) * 0.7
        y += h + 6 * mm
        ltext(c, "SYNTHETIC SAMPLE - NOT A REAL SHIPPING LABEL", 25 * mm, y - 2 * mm, H, size=8, color=(0.4, 0.4, 0.4))
        y += 8 * mm


# ------------------------------------------------------------------------------------------------------------ main
def write_pngs(out: pathlib.Path) -> list[str]:
    png = out / "png"
    png.mkdir(parents=True, exist_ok=True)
    written = []
    for payload in [p for p, _ in ZONE_PLACARDS] + GATE_TAGS:
        safe = payload.replace(":", "_")
        tid = apriltag_id_for(payload)
        matrix_png(qr_matrix(payload), png / f"qr_{safe}.png", quiet=4, px=20)
        matrix_png(tag_matrix(tid), png / f"apriltag36h11_id{tid:03d}_{safe}.png", quiet=1, px=48)
        written += [f"qr_{safe}.png", f"apriltag36h11_id{tid:03d}_{safe}.png"]
    return written



def build_kit(out_dir: str | pathlib.Path | None = None) -> dict:
    """Write the PDF, PNGs and manifest. Returns the manifest dict (also saved as kit_manifest.json)."""
    if rl_canvas is None:
        raise SystemExit("reportlab is required: uv run --extra docs python scripts/generate_physical_kit.py")
    out = pathlib.Path(out_dir) if out_dir else ROOT / "data" / "physical_kit"
    out.mkdir(parents=True, exist_ok=True)
    A = load_assets()
    items: list[dict] = []
    pdf_path = out / "utellcore_physical_kit.pdf"
    c = rl_canvas.Canvas(str(pdf_path), pagesize=PAGE_P, pageCompression=1)
    c.setTitle("utellcore physical kit (SYNTHETIC)")
    c.setAuthor("utellcore")
    page = 0
    page_instructions(c, items)
    c.showPage()
    page += 1
    for payload, title in ZONE_PLACARDS:
        c.setPageSize(PAGE_L)
        page_placard(c, page, payload, title, items)
        c.showPage()
        page += 1
    c.setPageSize(PAGE_P)
    page_stickers(c, page, items)
    c.showPage()
    page += 1
    page_plates(c, A, [
        ("CH-04", "L4-CH04", "2026-10", "Test nameplate CH-04, S/N 4482Q9012. With the L4-PR-02 or L3-PR-01 placard in frame: "
                                        "FAT conditional hold / wrong room, expected HOLD."),
        ("CH-03", "L3-CH03", "2026-09", "Test nameplate CH-03, S/N 4471K3307. With the L3-PR-01 placard in frame: right room, "
                                        "expected PROCEED path."),
    ], "Test nameplates 1/2 (chillers)")
    c.showPage()
    page += 1
    page_plates(c, A, [
        ("UPS-05", None, "2026-08", "Test nameplate UPS-05, S/N VU12-B8812 (letter B). No tag line on purpose."),
        ("UPS-06", None, "2026-08", "Test nameplate UPS-06, S/N VU12-88812 (digit 8). Confusable twin of UPS-05: the two "
                                    "serials differ by one character and must never be merged."),
    ], "Test nameplates 2/2 (UPS twins)")
    c.showPage()
    page += 1
    page_slip(c)
    c.showPage()
    page += 1
    page_labels(c)
    c.showPage()
    page += 1
    c.save()
    pngs = write_pngs(out)
    manifest = dict(pdf=pdf_path.name, pages=page, apriltag_family=APRILTAG_FAMILY, items=items, pngs=pngs,
                    apriltag_registry={str(k): v for k, v in APRILTAG_REGISTRY.items()
                                       if v in [p for p, _ in ZONE_PLACARDS] + GATE_TAGS},
                    synthetic=True)
    (out / "kit_manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=None, help="output directory (default data/physical_kit)")
    a = ap.parse_args()
    m = build_kit(a.out)
    out = pathlib.Path(a.out) if a.out else ROOT / "data" / "physical_kit"
    print(f"wrote {out / m['pdf']} ({m['pages']} pages), {len(m['pngs'])} PNGs, {len(m['items'])} anchor items")


if __name__ == "__main__":
    main()
