"""Render the SYNTHETIC Milestone-3 construction failure-mode scenarios into data/helios/media/scenarios/.

Same renderer / seeded phone-camera model as scripts/make_images.py and scripts/make_anchor_scenarios.py. Everything is
fictional (vendors, models, serials, tags). The two privacy frames use a PROCEDURALLY DRAWN face (shaded ellipse + blobs,
the same construction as tests/test_quality_privacy.py): no photo of any real person is used.

Ground truth (what was PLANTED in each render) is written to data/helios/media/scenarios/manifest.json; eval/build_cases.py
takes its S-series labels from this design, never from the system's output. Kept in its own sub-folder so the sweeps of
media/*.jpg and media/manifest.json in older tests are unaffected.

Run from the project root:   uv run --extra docs python scripts/make_scenarios.py
"""
from __future__ import annotations

import json
import pathlib
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import make_images as MI                       # noqa: E402
import make_anchor_scenarios as MA             # noqa: E402

OUT = MI.MEDIA / "scenarios"


def draw_face(S: int) -> np.ndarray:
    """Procedural synthetic face (no real person), BGR. Identical construction to the privacy test fixture."""
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    cx = cy = S / 2
    ell = ((xx - cx) / (S * 0.30)) ** 2 + ((yy - cy) / (S * 0.40)) ** 2
    img = np.where(ell < 1, 170 - 35 * ell, 90).astype(np.float32)

    def blob(x, y, rx, ry, v):
        return np.exp(-(((xx - x) / rx) ** 2 + ((yy - y) / ry) ** 2)) * v
    for sx in (-1, 1):
        img -= blob(cx + sx * S * .13, cy - S * .08, S * .07, S * .035, 90) * (ell < 1.2)
        img -= blob(cx + sx * S * .13, cy - S * .14, S * .09, S * .02, 40)
    img -= blob(cx, cy + S * .08, S * .04, S * .07, 25)
    img -= blob(cx, cy + S * .22, S * .10, S * .025, 70)
    g = np.clip(cv2.GaussianBlur(img, (0, 0), S / 120), 0, 255).astype(np.uint8)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


def plate_img(p: dict, name: str, tape_serial: bool = False) -> Image.Image:
    img, boxes = MI.render_plate(np.random.default_rng(MI.seed_of(name + "_plate")), p)
    if tape_serial:     # serial painted over / taped: only the "S/N:" prefix stays visible
        x1, y1, x2, y2 = boxes["serial_value"]
        d = ImageDraw.Draw(img)
        d.rectangle([x1 - 8, y1 - 10, img.width - 40, y2 + 12], fill=(64, 66, 70, 255))
    return img


def fixed_scene(rng, plate: Image.Image, placard: Image.Image) -> Image.Image:
    """Placard pinned top-LEFT, plate lower centre: leaves the top-right wall free (used for the privacy frame)."""
    W, H = 1900, 1425
    canvas = Image.new("RGB", (W, H))
    split = int(H * 0.40)
    canvas.paste(MI.to_pil(MI.tex_block_wall(rng, W, split)), (0, 0))
    canvas.paste(MI.to_pil(MI.tex_painted_metal(rng, W, H - split)), (0, split))
    ImageDraw.Draw(canvas).rectangle([0, split - 6, W, split + 6], fill=(92, 92, 96))
    pl = placard.resize((640, int(placard.height * 640 / placard.width)), Image.LANCZOS)
    MI.paste_with_shadow(canvas, pl, (90, 60), shadow=6, blur=5)
    pw = int(W * 0.50)
    p2 = plate.resize((pw, int(plate.height * pw / plate.width)), Image.LANCZOS)
    MI.paste_with_shadow(canvas, p2, ((W - pw) // 2 - 120, split + 70), shadow=5, blur=4, alpha=80)
    return canvas


def placard_qr_only(zone: str) -> Image.Image:
    """Placard + QR ZONE:<zone> only. The shared AprilTag registry (siteproof/perception/anchors.py) has no id for every zone;
    drawing a fallback AprilTag would plant a second, different zone code, so zones outside the registry carry the QR alone."""
    from generate_physical_kit import qr_matrix
    plac = MI.render_placard(zone)
    qr = MA.matrix_img(qr_matrix(f"ZONE:{zone}"), 7, 4)
    s_ = (plac.height - 24) / qr.height
    qr = qr.resize((int(qr.width * s_), plac.height - 24), Image.NEAREST)
    out = Image.new("RGBA", (plac.width + qr.width + 20, plac.height), (246, 200, 30, 255))
    out.alpha_composite(plac, (0, 0))
    out.alpha_composite(qr, (plac.width + 6, 12))
    ImageDraw.Draw(out).rectangle([0, 0, out.width - 1, out.height - 1], outline=(20, 20, 20), width=8)
    return out


def shoot(name: str, img: Image.Image, rng, size=(1600, 1200), **cam) -> list[str]:
    c = dict(persp=0.03, jpeg=int(rng.integers(76, 88)), noise=float(rng.uniform(2.5, 4.0)))
    c.update(cam)
    _, deg, b = MI.phone_camera(img, rng, size, **c)
    (OUT / name).write_bytes(b)
    return deg


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    A = MI.load_assets()
    man = []

    def add(file, kind, truth, deg, note):
        man.append(dict(file=f"scenarios/{file}", kind=kind, scenario_id=file.rsplit(".", 1)[0], seed=MI.seed_of(file), truth=truth, degradation=deg, note=note))

    ch3 = MI.plate_of(A["CH-03"], tag="L3-CH03", mfd="2026-09")
    ch4 = MI.plate_of(A["CH-04"], tag="L4-CH04")

    # S1: CH-03 plate built to SUB-23-6400 R1 (380 V); change order CO-HEL-007 superseded R1 with R2 (415 V)
    n = "S1_CH03_rev1_380V.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    p = MI.plate_of(A["CH-03"], tag="L3-CH03", voltage_v="380", mfd="2026-09")
    deg = shoot(n, MI.compose_plate_scene(rng, plate_img(p, n), "L3-PR-01"), rng)
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "voltage_v": "380", "freq_hz": "50", "placard_text": "L3-PR-01"}, deg,
        "plate values = superseded R1; approved R2 says 415 V -> HOLD, SPEC FAIL, SUPERSEDED_SUBMITTAL_REVISION citing R1, R2 and CO-HEL-007")

    # S2a / S2b: two sequential CRAH trucks on blanket PO-2026-0842 (4 of 12 already received)
    for n, slip_no, qty in (("S2a_slip_CRAH6.jpg", "NA-DN-21101", 6), ("S2b_slip_CRAH4.jpg", "NA-DN-21102", 4)):
        rng = np.random.default_rng(MI.seed_of(n))
        s = dict(vendor="NORDAIR SYSTEMS", slip_no=slip_no, date="2026-12-07", po_number="PO-2026-0842",
                 lines=[MI.slip_line(1, "NA-CRAH90-CW", "90 kW chilled-water CRAH", qty)])
        deg = shoot(n, MI.compose_slip(rng, MI.render_slip(rng, s)), rng, size=(1350, 1800), persp=0.02)
        add(n, "slip", {k: s[k] for k in ("vendor", "slip_no", "po_number")} | {"lines": [{"slip_line": 1, "sku": "NA-CRAH90-CW", "qty": qty}]}, deg,
            f"CRAH x{qty} on blanket PO-2026-0842")

    # S5: CRAH-02 plate printed with the FACTORY model NX-90CW-415 (bridge BR-CRAH90 -> NA-CRAH90), no tag line
    n = "S5_CRAH02_factory_model.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    p = MI.plate_of(A["CRAH-02"], model="NX-90CW-415", mfd="2026-10")
    deg = shoot(n, MI.compose_plate_scene(rng, plate_img(p, n), "L3-PR-01"), rng)
    add(n, "scene", {"plate": "CRAH-02 NA9-05014 (no tag line)", "model": "NX-90CW-415", "placard_text": "L3-PR-01"}, deg,
        "zero shared model string: resolves by serial; model linked through alias bridge BR-CRAH90 (cited) -> PROCEED")

    # S6: partial model NX-90 and the serial painted over: fits all 12 CRAHs -> must NOT resolve
    n = "S6_partial_model_taped_serial.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    p = MI.plate_of(A["CRAH-02"], model="NX-90", mfd="2026-10")
    deg = shoot(n, MI.compose_plate_scene(rng, plate_img(p, n, tape_serial=True), "L3-PR-01"), rng)
    add(n, "scene", {"plate": "model 'NX-90' (partial), S/N painted over, no tag", "placard_text": "L3-PR-01"}, deg,
        "partial model fits 12 assets -> NEEDS_HUMAN_REVIEW, IDENTITY_AMBIGUOUS (INSUFFICIENT_EVIDENCE), never a best guess")

    # S7: 'or-equal' substitute: fictional Hexa Thermal HX-AC250, 260 TR (>= approved 250 TR), stencilled with CH-03's tag
    n = "S7_or_equal_substitute.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    p = dict(manufacturer="HEXA THERMAL", description="260 TR AIR-COOLED CHILLER", tag="L3-CH03", model="HX-AC250", serial="HX25-30417",
             voltage_v="415", phases="3", freq_hz="50", capacity="260 TR", weight_kg="4150", mfd="2026-08")
    deg = shoot(n, MI.compose_plate_scene(rng, plate_img(p, n), "L3-PR-01"), rng)
    add(n, "scene", {"plate": "HEXA THERMAL HX-AC250 S/N HX25-30417 TAG L3-CH03, 415 V 50 Hz 260 TR", "placard_text": "L3-PR-01"}, deg,
        "unapproved or-equal for CH-03 (approved Helix HT-AC250), no RFI -> HOLD UNAPPROVED_SUBSTITUTION + RFI action")

    # S8: CH-04 plate in L4-PR-02 wearing gate tag SP-0042 (bound to CH-03 at its signed receipt GR-0101)
    n = "S8_CH04_tag_SP0042.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, MA.scene(rng, plate_img(ch4, n), MA.placard_with_anchor("L4-PR-02", "L4-PR-02"), MA.gate_tag_sticker(42)), rng)
    add(n, "scene", {"plate": "CH-04 4482Q9012 L4-CH04", "zone_code": "ZONE:L4-PR-02", "gate_tag": "SP-0042"}, deg,
        "SP-0042 is bound to CH-03 (receipt GR-0101) but the nameplate is CH-04 -> HOLD TAG_NAMEPLATE_MISMATCH")

    # S9: CH-03 in L3-PR-01 wearing gate tag SP-0077 (never bound)
    n = "S9_CH03_tag_SP0077.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, MA.scene(rng, plate_img(ch3, n), MI.render_placard("L3-PR-01"), MA.gate_tag_sticker(77)), rng)
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "placard_text": "L3-PR-01", "gate_tag": "SP-0077"}, deg,
        "SP-0077 never bound in the ledger -> NEEDS_HUMAN_REVIEW UNBOUND_TAG")

    # S10: CH-03 in L3-PR-01 wearing its own gate tag SP-0042 (positive control)
    n = "S10_CH03_tag_SP0042.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, MA.scene(rng, plate_img(ch3, n), MI.render_placard("L3-PR-01"), MA.gate_tag_sticker(42)), rng)
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "placard_text": "L3-PR-01", "gate_tag": "SP-0042"}, deg,
        "tag and nameplate agree -> GATE_TAG PASS, PROCEED")

    # S11: the laydown spot of the G2 UPS crates: open yard C1 placard with zone anchor ZONE:YARD-C1
    n = "S11_placard_YARD-C1.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, MA.scene(rng, None, placard_qr_only("YARD-C1"), None), rng)
    add(n, "placard", {"placard_text": "YARD-C1", "zone_code": "ZONE:YARD-C1 (QR only: no AprilTag id in the registry for YARD-C1)"}, deg,
        "with G2 slip+cargo: UPS (storage_class indoor_dry) set down in uncovered YARD-C1 -> PROCEED_WITH_NOTES, LAYDOWN_UNCOVERED_ZONE, move to YARD-B2")

    # S13: CH-03 scene with a synthetic face on the wall, clear of plate and placard (pasted after the camera so its scale is known)
    n = "S13_face_beside_plate.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    base, _, _ = MI.phone_camera(fixed_scene(rng, plate_img(ch3, n), MI.render_placard("L3-PR-01")), rng, (1600, 1200), persp=0.02, jpeg=90, noise=2.5)
    a = cv2.cvtColor(np.asarray(base), cv2.COLOR_RGB2BGR)
    S, x, y = 260, 1270, 40
    a[y:y + S, x:x + S] = draw_face(S)
    cv2.imwrite(str(OUT / n), a, [cv2.IMWRITE_JPEG_QUALITY, 90])
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "placard_text": "L3-PR-01", "synthetic_face_bbox": [x, y, x + S, y + S]}, ["persp:0.02", "jpeg_q:90", "face_pasted_after_camera"],
        "face is redacted before OCR; plate and placard still read from the redacted copy -> PROCEED, privacy_guard REDACTED")

    # S14: frame dominated by a synthetic face (plate barely in shot) -> REJECTED -> guided retake
    n = "S14_face_fills_frame.jpg"
    big = cv2.resize(draw_face(900), (1000, 1000))
    cv2.imwrite(str(OUT / n), big, [cv2.IMWRITE_JPEG_QUALITY, 90])
    add(n, "scene", {"synthetic_face_bbox": [0, 0, 1000, 1000]}, ["jpeg_q:90"], "person fills the frame -> REJECTED, no OCR, PRIVACY_REJECTED retake")

    (OUT / "manifest.json").write_text(json.dumps(man, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(man)} images to {OUT}")


if __name__ == "__main__":
    main()
