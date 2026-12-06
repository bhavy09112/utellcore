"""Render SYNTHETIC photos for the Orion Ridge external sample project (data/external_sample): a delivery note, a crate label and a
nameplate-with-placard close-up. Fictional vendors, fictional serials, no people. They reuse the Helios renderers in make_images.py
(same fonts, textures and seeded phone-camera simulation) with Orion's own text, so nothing here is a real document.

What is drawn comes ONLY from rows of data/external_sample (PO PO-OR-1102 line 1, asset PDU-B, serial VTP4-55103), so a reader can
check every printed value against the CSV files.

Run:  uv run python scripts/make_external_sample_images.py [out_dir]      (default: a new temp directory; the path is printed)
"""
from __future__ import annotations

import csv
import json
import pathlib
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import make_images as mi  # noqa: E402  (renderers + seeded phone-camera simulation)

SAMPLE = ROOT / "data" / "external_sample"
PO, PO_LINE, ASSET = "PO-OR-1102", 1, "PDU-B"


def _rows(name: str) -> list[dict]:
    with open(SAMPLE / name, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sample_truth() -> dict:
    """The facts the images are drawn from, read from the sample CSVs (not typed in here)."""
    eq = next(r for r in _rows("equipment_list.csv") if r["Equip ID"] == ASSET)
    po = next(r for r in _rows("orion_purchase_orders.csv") if r["PO Number"] == PO and r["Ln"] == str(PO_LINE))
    zone = next(r for r in _rows("site_areas.csv") if r["Area Code"] == eq["Room"])
    log = json.loads((SAMPLE / "submittal_log.json").read_text(encoding="utf-8"))["submittal_log"]
    sub = next(r for r in log if r["Submittal No"] == eq["Submittal"] and r["Superseded"] == "No")   # current approved revision
    return {"asset": eq, "po_line": po, "zone": zone, "submittal": sub}


def _slip(rng, s: dict) -> Image.Image:
    """Same layout as mi.render_slip, with an Orion Ridge ship-to line."""
    W, H = 1240, 1754
    img = mi.to_pil(mi.tex_paper(rng, W, H, base=(244, 243, 238)))
    d = ImageDraw.Draw(img)
    fv, fh, fb = mi.font("arialbd.ttf", 46), mi.font("arial.ttf", 28), mi.font("arialbd.ttf", 28)
    ft, ftb = mi.font("arial.ttf", 25), mi.font("arialbd.ttf", 25)
    ink = (20, 20, 30)
    d.text((80, 150), f"{s['vendor']}  DELIVERY NOTE", font=fv, fill=ink)
    d.text((80, 212), "Fictional Industrial Estate, Unit 9 - SYNTHETIC VENDOR", font=mi.font("arial.ttf", 22), fill=(80, 80, 90))
    d.line([80, 252, W - 80, 252], fill=(40, 40, 50), width=3)
    d.text((80, 278), f"No: {s['slip_no']}", font=fb, fill=ink)
    d.text((620, 278), f"Date: {s['date']}", font=fb, fill=ink)
    d.text((80, 330), f"Customer PO: {s['po_number']}", font=fb, fill=ink)
    d.text((620, 330), "Ship to: Orion Ridge (synthetic)", font=fh, fill=ink)
    cols = [("LINE", 80), ("SKU", 170), ("DESCRIPTION", 470), ("QTY", 790), ("UOM", 870), ("SERIAL(S)", 950)]
    right, y0, rh, n = W - 60, 420, 58, len(s["lines"])
    d.rectangle([70, y0, right, y0 + rh * (n + 1)], outline=(50, 50, 60), width=2)
    d.rectangle([71, y0 + 1, right - 1, y0 + rh - 1], fill=(222, 222, 216))
    for i in range(1, n + 1):
        d.line([70, y0 + rh * i, right, y0 + rh * i], fill=(70, 70, 80), width=2)
    for _, x in cols[1:]:
        d.line([x - 12, y0, x - 12, y0 + rh * (n + 1)], fill=(70, 70, 80), width=2)
    for name, x in cols:
        d.text((x, y0 + 15), name, font=ftb, fill=ink)
    for i, ln in enumerate(s["lines"], 1):
        y = y0 + rh * i + 16
        ser = ", ".join(ln["serials"])

        def fit(text, maxw):
            sz, fo = 25, ft
            while fo.getlength(text) > maxw and sz > 15:
                sz -= 1
                fo = mi.font("arial.ttf", sz)
            return fo
        fdesc, fser = fit(ln["description"], 300), fit(ser, right - 950 - 8)
        vals = [str(ln["slip_line"]), ln["sku"], ln["description"], str(ln["qty"]), ln["uom"], ser]
        for (_, x), v, fo in zip(cols, vals, [ft, ft, fdesc, ft, ft, fser]):
            d.text((x, y + (25 - fo.size) // 2), v, font=fo, fill=ink)
    yb = y0 + rh * (n + 1) + 90
    d.text((80, yb), "Goods received in good order and condition (subject to inspection).", font=ft, fill=(60, 60, 70))
    d.text((80, yb + 70), "Received by (site ID): ____________      Vehicle: ____________", font=ft, fill=(60, 60, 70))
    d.text((80, H - 120), "SYNTHETIC SAMPLE - FICTIONAL VENDOR - NOT A REAL DOCUMENT", font=mi.font("arial.ttf", 20), fill=(110, 110, 120))
    return img


def _label(rng, lab: dict) -> Image.Image:
    """Crate label in the mi.render_label layout, addressed to Orion Ridge."""
    f_big, f = mi.font("arialbd.ttf", 34), mi.font("courbd.ttf", 34)
    rows = [("SHIP TO: ORION RIDGE (SYNTHETIC)", mi.font("arialbd.ttf", 26)), (f"PO: {lab['po']}   LINE: {lab['po_line']}", f), (f"SKU: {lab['sku']}", f),
            (f"S/N: {lab['serial']}", f), (f"CRATE {lab['crate_no']} OF {lab['crate_of']}", f_big), (f"GROSS WT: {lab['gross_wt_kg']} KG", f)]
    w = int(max(600, max(fo.getlength(t) for t, fo in rows) + 70))
    h = 50 + len(rows) * 52 + 70
    img = mi.to_pil(mi.tex_paper(rng, w, h, base=(240, 238, 230))).convert("RGBA")
    d = ImageDraw.Draw(img)
    d.rectangle([12, 12, w - 13, h - 13], outline=(30, 30, 30), width=3)
    y = 34
    for t, fo in rows:
        d.text((34, y), t, font=fo, fill=(22, 22, 26))
        y += 52
    x = 34
    while x < w - 60:
        bw = int(rng.integers(2, 6))
        d.rectangle([x, h - 62, x + bw, h - 26], fill=(25, 25, 25))
        x += bw + int(rng.integers(2, 6))
    return img


def generate(out_dir: str | pathlib.Path | None = None) -> dict:
    """Write slip.jpg, cargo.jpg and plate.jpg; return their paths plus the printed truth (for the caller's own checks)."""
    out = pathlib.Path(out_dir or tempfile.mkdtemp(prefix="siteproof-orion-"))
    out.mkdir(parents=True, exist_ok=True)
    t = sample_truth()
    eq, po, zone, sub = t["asset"], t["po_line"], t["zone"], t["submittal"]
    sku, serial = po["Vendor Part No"], eq["Serial No"]
    desc = eq["Description"]
    paths = {}

    rng = np.random.default_rng(mi.seed_of("ORION_slip"))
    slip = dict(vendor=eq["Make"].upper(), slip_no="VP-DN-90041", date="2026-12-07", po_number=PO,
                lines=[mi.slip_line(PO_LINE, sku, desc, 1, serials=[serial])])
    scene = mi.compose_slip(rng, _slip(rng, slip))
    _, _, b = mi.phone_camera(scene, rng, (1350, 1800), persp=0.02, jpeg=84, noise=3.0)
    (out / "orion_slip.jpg").write_bytes(b)
    paths["slip"] = str(out / "orion_slip.jpg")

    rng = np.random.default_rng(mi.seed_of("ORION_cargo"))
    lab = mi.lab(PO, PO_LINE, sku, 1, 1, 1250, serial=serial)
    scene = mi.compose_cargo(rng, [_label(rng, lab)], None)
    _, _, b = mi.phone_camera(scene, rng, (1600, 1200), persp=0.03, jpeg=82, noise=3.0)
    (out / "orion_cargo.jpg").write_bytes(b)
    paths["cargo"] = str(out / "orion_cargo.jpg")

    rng = np.random.default_rng(mi.seed_of("ORION_plate"))
    mi.ZONES[zone["Area Code"]] = {"name": zone["Area Name"]}          # render_placard reads the module-level zone table
    plate = mi.render_plate(rng, dict(manufacturer=eq["Make"].upper(), description=eq["Description"].upper(), tag=eq["Functional Tag"], model=eq["Engineering Model"],
                                      serial=serial, voltage_v=sub["Rated Voltage"].split()[0], phases=sub["Phase"], freq_hz=sub["Frequency"].split()[0],
                                      capacity=sub["Capacity"].upper(), weight_kg=sub["Operating Weight"].split()[0], mfd="2026-10"))[0]
    scene = mi.compose_plate_scene(rng, plate, zone["Area Code"])
    _, _, b = mi.phone_camera(scene, rng, (1600, 1200), persp=0.03, jpeg=82, noise=3.0)
    (out / "orion_plate.jpg").write_bytes(b)
    paths["plate"] = str(out / "orion_plate.jpg")

    return {"paths": paths, "po": PO, "po_line": PO_LINE, "sku": sku, "serial": serial, "asset": ASSET, "zone": zone["Area Code"],
            "slip_no": slip["slip_no"], "synthetic": True}


if __name__ == "__main__":
    info = generate(sys.argv[1] if len(sys.argv) > 1 else None)
    for k, v in info["paths"].items():
        print("wrote", v)
