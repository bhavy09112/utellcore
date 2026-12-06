"""Render the SYNTHETIC Milestone-2 scenarios (zone anchors, gate-tag stickers, bursts) into data/helios/media/anchors/.

Same renderer and seeded phone-camera simulation as scripts/make_images.py; the codes are the ones the printed physical
kit carries (scripts/generate_physical_kit.py: QR `ZONE:<id>` / `TAG:SP-xxxx` + AprilTag 36h11 from the shared registry).
Everything is fictional: no people, no real brands. Ground truth (what was PLANTED) is written to
data/helios/media/anchors/manifest.json; eval/build_cases.py takes its labels from that design, never from the system.

Kept in a sub-folder (with its own manifest) on purpose: tests/test_quality_privacy.py sweeps media/*.jpg expecting
clean renders, and tests/test_perception.py scores every entry of media/manifest.json; the deliberate decoys here
(a blurred burst frame, a lying QR) would pollute both.

Run from the project root:   uv run --extra docs python scripts/make_anchor_scenarios.py
"""
from __future__ import annotations

import io
import json
import pathlib
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import make_images as MI                                                        # noqa: E402
from generate_physical_kit import qr_matrix, tag_matrix                        # noqa: E402
from siteproof.perception.anchors import apriltag_id_for                       # noqa: E402

OUT = MI.MEDIA / "anchors"


def matrix_img(m: np.ndarray, module: int, quiet: int) -> Image.Image:
    a = np.where(np.pad(m, quiet, constant_values=False), 15, 255).astype(np.uint8)
    a = cv2.resize(a, None, fx=module, fy=module, interpolation=cv2.INTER_NEAREST)
    return Image.fromarray(a).convert("RGBA")


def anchor_panel(payload: str, qr_module: int = 8, tag_module: int = 16, caption: str | None = None) -> Image.Image:
    """White panel: QR (payload) above its AprilTag, plus the human-readable text, like the printed kit."""
    qr = matrix_img(qr_matrix(payload), qr_module, 4)
    tg = matrix_img(tag_matrix(apriltag_id_for(payload)), tag_module, 1)
    f = MI.font("arialbd.ttf", 30)
    cap = caption or payload.split(":", 1)[1]
    w = max(qr.width, tg.width, int(f.getlength(cap)) + 20) + 20
    h = qr.height + tg.height + 60
    img = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    img.alpha_composite(qr, ((w - qr.width) // 2, 6))
    img.alpha_composite(tg, ((w - tg.width) // 2, qr.height + 10))
    ImageDraw.Draw(img).text(((w - f.getlength(cap)) / 2, qr.height + tg.height + 14), cap, font=f, fill=(15, 15, 15))
    return img


def gate_tag_sticker(n: int) -> Image.Image:
    """Peel-and-stick gate tag: QR TAG:SP-000n + AprilTag side by side + big text."""
    payload = f"TAG:SP-{n:04d}"
    qr = matrix_img(qr_matrix(payload), 7, 4)
    tg = matrix_img(tag_matrix(apriltag_id_for(payload)), 15, 1)
    f = MI.font("arialbd.ttf", 34)
    w, h = qr.width + tg.width + 40, max(qr.height, tg.height) + 60
    img = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([2, 2, w - 3, h - 3], outline=(20, 20, 20), width=3)
    img.alpha_composite(qr, (12, 10))
    img.alpha_composite(tg, (qr.width + 26, 10 + (qr.height - tg.height) // 2))
    d.text((14, h - 46), f"GATE TAG SP-{n:04d}", font=f, fill=(15, 15, 15))
    return img


def placard_with_anchor(text_zone: str, code_zone: str | None) -> Image.Image:
    """Yellow placard printed with `text_zone`; anchor panel encodes `code_zone` (normally the same zone)."""
    plac = MI.render_placard(text_zone)
    if code_zone is None:
        return plac
    panel = anchor_panel(f"ZONE:{code_zone}", qr_module=6, tag_module=11)
    s = (plac.height - 24) / panel.height
    panel = panel.resize((int(panel.width * s), plac.height - 24), Image.NEAREST)
    out = Image.new("RGBA", (plac.width + panel.width + 20, plac.height), (246, 200, 30, 255))
    out.alpha_composite(plac, (0, 0))
    out.alpha_composite(panel, (plac.width + 6, 12))
    ImageDraw.Draw(out).rectangle([0, 0, out.width - 1, out.height - 1], outline=(20, 20, 20), width=8)
    return out


def scene(rng, plate: Image.Image | None, placard: Image.Image | None, sticker: Image.Image | None) -> Image.Image:
    """Wall + equipment housing (as make_images.compose_plate_scene), placard on the wall, plate + optional sticker."""
    W, H = 1900, 1425
    canvas = Image.new("RGB", (W, H))
    split = int(H * 0.40)
    canvas.paste(MI.to_pil(MI.tex_block_wall(rng, W, split)), (0, 0))
    canvas.paste(MI.to_pil(MI.tex_painted_metal(rng, W, H - split)), (0, split))
    ImageDraw.Draw(canvas).rectangle([0, split - 6, W, split + 6], fill=(92, 92, 96))
    if placard is not None:
        pw = 860
        pl = placard.resize((pw, int(placard.height * pw / placard.width)), Image.LANCZOS)
        MI.paste_with_shadow(canvas, pl, (int(rng.integers(80, W - pw - 80)), int(rng.integers(40, max(41, split - pl.height - 30)))), shadow=6, blur=5)
    if plate is not None:
        pw = int(W * 0.50)
        pl = plate.resize((pw, int(plate.height * pw / plate.width)), Image.LANCZOS)
        x, y = int(rng.integers(120, W - pw - 120)), split + 70
        MI.paste_with_shadow(canvas, pl, (x, y), shadow=5, blur=4, alpha=80)
        if sticker is not None:
            sw = 330
            st = sticker.resize((sw, int(sticker.height * sw / sticker.width)), Image.LANCZOS)
            sx = x + pw + 40 if (W - (x + pw)) > (x) else x - sw - 40
            MI.paste_with_shadow(canvas, st, (int(np.clip(sx, 20, W - sw - 20)), y + 60), shadow=3, blur=3, alpha=70)
    return canvas


def cargo_with_sticker(rng, label: Image.Image, sticker: Image.Image) -> Image.Image:
    W, H = 1900, 1425
    canvas = MI.to_pil(MI.tex_wood(rng, W, H))
    s = min(1.0, 900 / label.width)
    lab2 = label.resize((int(label.width * s), int(label.height * s)), Image.LANCZOS).rotate(float(rng.uniform(-3, 3)), expand=True, resample=Image.BICUBIC)
    MI.paste_with_shadow(canvas, lab2, (140, 180 + int(rng.integers(0, 60))), shadow=4, blur=3, alpha=70)
    sw = 420
    st = sticker.resize((sw, int(sticker.height * sw / sticker.width)), Image.LANCZOS)
    MI.paste_with_shadow(canvas, st, (140 + lab2.width + 120, 300 + int(rng.integers(0, 80))), shadow=3, blur=3, alpha=70)
    return canvas


def shoot(name: str, img: Image.Image, rng, **cam) -> list[str]:
    c = dict(persp=0.03, jpeg=int(rng.integers(74, 88)), noise=float(rng.uniform(2.5, 4.0)))
    c.update(cam)
    _, deg, b = MI.phone_camera(img, rng, (1600, 1200), **c)
    (OUT / name).write_bytes(b)
    return deg


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    A = MI.load_assets()
    ch3 = MI.plate_of(A["CH-03"], tag="L3-CH03", mfd="2026-09")
    ch4 = MI.plate_of(A["CH-04"], tag="L4-CH04")
    man = []

    def plate(p, name):
        return MI.render_plate(np.random.default_rng(MI.seed_of(name + "_plate")), p)[0]

    def add(file, kind, truth, deg, note):
        man.append(dict(file=f"anchors/{file}", kind=kind, scenario_id=file.rsplit(".", 1)[0], seed=MI.seed_of(file), truth=truth, degradation=deg, note=note))

    # A1: CH-03 in L3-PR-01, placard carries QR+AprilTag ZONE:L3-PR-01 (agrees with its print)
    n = "A1_I2_zone_anchor.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, scene(rng, plate(ch3, n), placard_with_anchor("L3-PR-01", "L3-PR-01"), None), rng)
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "placard_text": "L3-PR-01", "zone_code": "ZONE:L3-PR-01", "gate_tag": None}, deg,
        "right unit, right room; zone code agrees with the printed placard -> PROCEED, LOCATION by anchor")

    # A2: zone placard alone (to pair with the plate-only close-up I5.jpg in an evidence bundle)
    n = "A2_placard_L3.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, scene(rng, None, placard_with_anchor("L3-PR-01", "L3-PR-01"), None), rng)
    add(n, "placard", {"placard_text": "L3-PR-01", "zone_code": "ZONE:L3-PR-01"}, deg, "zone placard shot for bundle with I5.jpg (CH-03 close-up)")

    # A3: printed text says L3-PR-01, but the QR/AprilTag say L4-PR-02 (a lying / misplaced sign) + CH-03 plate
    n = "A3_zone_conflict.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, scene(rng, plate(ch3, n), placard_with_anchor("L3-PR-01", "L4-PR-02"), None), rng)
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "placard_text": "L3-PR-01", "zone_code": "ZONE:L4-PR-02", "gate_tag": None}, deg,
        "zone code contradicts the printed placard -> LOCATION UNKNOWN -> NEEDS_HUMAN_REVIEW (never a pass)")

    # A4: burst decoy = I2.jpg defocused (sigma 3.5) and re-encoded; the burst [decoy, I2.jpg] must select I2.jpg
    n = "A4_I2_burst_blur.jpg"
    src = cv2.imread(str(MI.MEDIA / "I2.jpg"))
    ok, buf = cv2.imencode(".jpg", cv2.GaussianBlur(src, (0, 0), 3.5), [cv2.IMWRITE_JPEG_QUALITY, 80])
    (OUT / n).write_bytes(buf.tobytes())
    add(n, "scene", {"same_shot_as": "I2.jpg"}, ["defocus_sigma:3.5", "jpeg_q:80"], "blurred decoy frame of I2 for the burst case")

    # A5: gate: CH-04 crate label (PO-2026-0814 line 2, S/N 4482Q9012) + gate tag SP-0001 on the crate
    n = "A5_G1_cargo_tag_SP0001.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    label = MI.render_label(rng, MI.lab("PO-2026-0814", 2, "HT-AC300-415V50", 1, 1, 5150, serial="4482Q9012", approval="SUB-23-6400 R2"))
    deg = shoot(n, cargo_with_sticker(rng, label, gate_tag_sticker(1)), rng)
    add(n, "cargo", {"labels": [{"po": "PO-2026-0814", "po_line": "2", "sku": "HT-AC300-415V50", "serial": "4482Q9012", "crate": "1/1"}], "gate_tag": "SP-0001"},
        deg, "with G1_slip.jpg: line 2 CH-04 (FAT hold -> quarantine), line 3 not photographed; tag SP-0001 binds to PO-2026-0814 line 2 / CH-04")

    # A6: CH-04 in L4-PR-02 (anchor placard) wearing gate tag SP-0001
    n = "A6_I13_tag_SP0001.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, scene(rng, plate(ch4, n), placard_with_anchor("L4-PR-02", "L4-PR-02"), gate_tag_sticker(1)), rng)
    add(n, "scene", {"plate": "CH-04 4482Q9012 L4-CH04", "placard_text": "L4-PR-02", "zone_code": "ZONE:L4-PR-02", "gate_tag": "SP-0001"}, deg,
        "after A5 binding: tag consistent with the plate (GATE_TAG PASS); CH-04 FAT hold still -> HOLD")

    # A7/A8: CH-03 in L3-PR-01 (plain placard) wearing gate tag SP-0001 (bound to CH-04 at the gate in A5)
    n = "A7_I2_tag_SP0001.jpg"; rng = np.random.default_rng(MI.seed_of(n))
    deg = shoot(n, scene(rng, plate(ch3, n), MI.render_placard("L3-PR-01"), gate_tag_sticker(1)), rng)
    add(n, "scene", {"plate": "CH-03 4471K3307 L3-CH03", "placard_text": "L3-PR-01", "zone_code": None, "gate_tag": "SP-0001"}, deg,
        "after A5: SP-0001 is bound to CH-04 but the plate is CH-03 -> HOLD TAG_NAMEPLATE_MISMATCH; on a fresh ledger: UNBOUND_TAG -> NEEDS_HUMAN_REVIEW")

    (OUT / "manifest.json").write_text(json.dumps(man, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(man)} images to {OUT}")


if __name__ == "__main__":
    main()
