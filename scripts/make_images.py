"""Render the SYNTHETIC utellcore media set (SPEC.md "Media dataset") into data/helios/media/.

Everything drawn here is invented: fictional vendors, models, serials, POs. No people, no faces, no real brands.
Each image is rendered with PIL, then passed through a seeded phone-camera simulation (perspective warp, rotation,
uneven lighting, vignette, sensor noise, optional blur / specular glare, JPEG re-encode).

Run from the project root:   uv run python scripts/make_images.py
Outputs: data/helios/media/{G#_slip,G#_cargo,I#}.jpg, zone_placards/*.png, manifest.json, samples_README.md
"""
from __future__ import annotations

import io
import json
import math
import pathlib
import zlib

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "helios"
MEDIA = DATA / "media"
FONTS = pathlib.Path("C:/Windows/Fonts")

ZONES = {z["zone_id"]: z for z in json.loads((DATA / "zones.json").read_text(encoding="utf-8"))}


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    for cand in (FONTS / name, pathlib.Path(name)):
        try:
            return ImageFont.truetype(str(cand), size)
        except OSError:
            continue
    try:  # non-Windows fallback
        return ImageFont.truetype("DejaVuSans-Bold.ttf" if "bd" in name else "DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def seed_of(name: str) -> int:
    return zlib.crc32(name.encode()) & 0x7FFFFFFF


# ------------------------------------------------------------------------------------------------ textures
def lowfreq_noise(rng, h, w, scale, amp):
    sh, sw = max(2, h // scale), max(2, w // scale)
    n = rng.normal(0, 1, (sh, sw)).astype(np.float32)
    n = cv2.resize(n, (w, h), interpolation=cv2.INTER_CUBIC)
    return n * amp


def tex_concrete(rng, w, h, base=(138, 136, 130)):
    img = np.ones((h, w, 3), np.float32) * np.array(base, np.float32)
    n = lowfreq_noise(rng, h, w, 120, 10) + lowfreq_noise(rng, h, w, 25, 6) + rng.normal(0, 7, (h, w))
    img += n[..., None]
    # pores / speckles
    for _ in range(int(w * h / 900)):
        x, y = rng.integers(0, w), rng.integers(0, h)
        r = int(rng.integers(1, 3))
        cv2.circle(img, (int(x), int(y)), r, tuple(float(c) * 0.6 for c in base), -1)
    return np.clip(img, 0, 255).astype(np.uint8)


def tex_block_wall(rng, w, h):
    img = tex_concrete(rng, w, h, base=(176, 174, 168)).astype(np.float32)
    bh, bw = 110, 240
    for row, y in enumerate(range(0, h, bh)):
        cv2.line(img, (0, y), (w, y), (150, 148, 142), 4)
        off = (bw // 2) * (row % 2)
        for x in range(-off, w, bw):
            cv2.line(img, (x, y), (x, y + bh), (150, 148, 142), 4)
    return np.clip(img, 0, 255).astype(np.uint8)


def tex_painted_metal(rng, w, h, base=(196, 192, 178)):
    img = np.ones((h, w, 3), np.float32) * np.array(base, np.float32)
    img += (lowfreq_noise(rng, h, w, 200, 6) + rng.normal(0, 3, (h, w)))[..., None]
    for x in range(int(rng.integers(80, 200)), w, int(rng.integers(380, 520))):  # panel seams
        cv2.line(img, (x, 0), (x, h), tuple(c * 0.72 for c in base), 3)
        cv2.line(img, (x + 3, 0), (x + 3, h), tuple(min(255, c * 1.06) for c in base), 1)
    return np.clip(img, 0, 255).astype(np.uint8)


def tex_brushed_metal(rng, w, h):
    n = rng.normal(0, 1, (h, w)).astype(np.float32)
    n = cv2.blur(n, (81, 1)) * 26 + cv2.blur(rng.normal(0, 1, (h, w)).astype(np.float32), (15, 1)) * 8
    grad = np.linspace(-14, 12, w, dtype=np.float32)[None, :] + np.linspace(8, -8, h, dtype=np.float32)[:, None]
    g = 186 + n + grad
    img = np.stack([g, g + 2, g + 5], -1)
    return np.clip(img, 0, 255).astype(np.uint8)


def tex_wood(rng, w, h):
    img = np.zeros((h, w, 3), np.float32)
    plank_w = int(rng.integers(170, 230))
    for i, x0 in enumerate(range(0, w, plank_w)):
        x1 = min(w, x0 + plank_w)
        tone = np.array([150, 112, 70], np.float32) * float(rng.uniform(0.86, 1.08))
        ys = np.arange(h, dtype=np.float32)[:, None]
        xs = np.arange(x1 - x0, dtype=np.float32)[None, :]
        warp = lowfreq_noise(rng, h, x1 - x0, 60, 9)
        grain = np.sin((xs + warp) * float(rng.uniform(0.18, 0.32)) + ys * 0.004) * 9
        grain += lowfreq_noise(rng, h, x1 - x0, 8, 4)
        img[:, x0:x1] = tone + grain[..., None] * np.array([1.0, 0.8, 0.55], np.float32)
        img[:, x0:x0 + 4] *= 0.45  # gap
        for y in (int(h * 0.12), int(h * 0.88)):  # nail heads
            cv2.circle(img, (x0 + plank_w // 2, y), 6, (70, 70, 72), -1)
    img += rng.normal(0, 4, (h, w))[..., None]
    return np.clip(img, 0, 255).astype(np.uint8)


def tex_paper(rng, w, h, base=(238, 236, 228)):
    img = np.ones((h, w, 3), np.float32) * np.array(base, np.float32)
    img += (lowfreq_noise(rng, h, w, 90, 3) + rng.normal(0, 2.0, (h, w)))[..., None]
    return np.clip(img, 0, 255).astype(np.uint8)


def to_pil(a):
    return Image.fromarray(a)


def paste_with_shadow(dst: Image.Image, src: Image.Image, xy, shadow=10, blur=8, alpha=110):
    x, y = xy
    sh = Image.new("L", (src.width + 4 * blur, src.height + 4 * blur), 0)
    ImageDraw.Draw(sh).rectangle([2 * blur, 2 * blur, 2 * blur + src.width, 2 * blur + src.height], fill=alpha)
    sh = sh.filter(ImageFilter.GaussianBlur(blur))
    dst.paste((20, 20, 20), (x - 2 * blur + shadow, y - 2 * blur + shadow), sh)
    mask = src.split()[-1] if src.mode == "RGBA" else None
    dst.paste(src.convert("RGB"), (x, y), mask)


# ------------------------------------------------------------------------------------------------ artefacts
def engraved_text(d: ImageDraw.ImageDraw, xy, text, f, dark=(38, 38, 42)):
    x, y = xy
    d.text((x + 1, y + 1), text, font=f, fill=(232, 232, 236))
    d.text((x, y), text, font=f, fill=dark)


def render_plate(rng, p: dict, w=980, glare_on=None):
    """Brushed-metal nameplate. Returns (RGBA image, {field: bbox in plate px})."""
    lines = [("manufacturer", p["manufacturer"], font("arialbd.ttf", 54)),
             ("description", p["description"], font("arialbd.ttf", 32))]
    fk = font("arialbd.ttf", 38)
    if p.get("tag"):
        lines.append(("tag", f"TAG: {p['tag']}", fk))
    lines += [("model", f"MODEL: {p['model']}", fk),
              ("serial", f"S/N: {p['serial']}", fk),
              ("volts", f"VOLTS: {p['voltage_v']} V   PH: {p['phases']}   HZ: {p['freq_hz']}", fk),
              ("capacity", f"CAPACITY: {p['capacity']}", fk),
              ("weight", f"WEIGHT: {p['weight_kg']} KG", fk),
              ("mfd", f"MFD: {p['mfd']}", fk)]
    pad, gap = 56, 20
    heights = [f.getbbox("HXg")[3] - f.getbbox("HXg")[1] for _, _, f in lines]
    h = pad * 2 + sum(heights) + gap * (len(lines) - 1) + 50
    img = to_pil(tex_brushed_metal(rng, w, h)).convert("RGBA")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([10, 10, w - 11, h - 11], 18, outline=(90, 90, 96), width=4)
    d.rounded_rectangle([16, 16, w - 17, h - 17], 14, outline=(225, 225, 230), width=1)
    for cx, cy in [(34, 34), (w - 34, 34), (34, h - 34), (w - 34, h - 34)]:  # rivets
        d.ellipse([cx - 11, cy - 11, cx + 11, cy + 11], fill=(120, 120, 126), outline=(70, 70, 74))
        d.ellipse([cx - 6, cy - 7, cx + 3, cy + 1], fill=(215, 215, 220))
    boxes, y = {}, pad
    for (key, text, f), hh in zip(lines, heights):
        x = pad + 20
        engraved_text(d, (x, y), text, f)
        bb = d.textbbox((x, y), text, font=f)
        boxes[key] = list(bb)
        if key == "serial":  # value-only box for glare placement
            pre = d.textlength("S/N: ", font=f)
            boxes["serial_value"] = [int(x + pre), bb[1], bb[2], bb[3]]
        y += hh + gap
    small = font("arial.ttf", 20)
    d.text((pad + 20, h - pad - 4), "SYNTHETIC SAMPLE - FICTIONAL VENDOR", font=small, fill=(80, 80, 86))
    if glare_on is not None:
        img, boxes["_glare_mask"] = add_glare(img, rng, glare_on["box"], glare_on["strength"], glare_on.get("scale", 1.0))
    return img, boxes


def add_glare(img: Image.Image, rng, box, strength, scale=1.0):
    a = np.asarray(img).astype(np.float32)
    h, w = a.shape[:2]
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    sx, sy = max(30, (x2 - x1) * 0.55 * scale), max(25, (y2 - y1) * 1.2 * scale)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    g = np.exp(-(((xx - cx) / sx) ** 2 + ((yy - cy) / sy) ** 2) * 1.2)
    g = np.clip(g * strength, 0, 1)[..., None]
    rgb = a[..., :3]
    a[..., :3] = rgb + (255 - rgb) * g
    # second return: the same blob as a mask, used by the camera model to clip the sensor (specular highlights blow out
    # regardless of the scene's lighting gradient)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), img.mode), g[..., 0]


def render_placard(zone_id: str, w=700):
    name = ZONES[zone_id]["name"].upper()
    f1 = font("arialbd.ttf", 104)
    size = 46
    f2 = font("arialbd.ttf", size)
    while f2.getlength(name) > w - 70 and size > 18:
        size -= 2
        f2 = font("arialbd.ttf", size)
    h = 250
    img = Image.new("RGBA", (w, h), (246, 200, 30, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([8, 8, w - 9, h - 9], outline=(20, 20, 20), width=8)
    tw = f1.getlength(zone_id)
    d.text(((w - tw) / 2, 26), zone_id, font=f1, fill=(15, 15, 15))
    tw2 = f2.getlength(name)
    d.text(((w - tw2) / 2, 160), name, font=f2, fill=(15, 15, 15))
    for cx, cy in [(26, 26), (w - 26, 26), (26, h - 26), (w - 26, h - 26)]:
        d.ellipse([cx - 6, cy - 6, cx + 6, cy + 6], fill=(150, 150, 150), outline=(60, 60, 60))
    return img


def render_label(rng, lab: dict, w=600):
    f_big = font("arialbd.ttf", 34)
    f = font("courbd.ttf", 34)
    rows = [("SHIP TO: PROJECT HELIOS (SYNTHETIC)", font("arialbd.ttf", 26)),
            (f"PO: {lab['po']}   LINE: {lab['po_line']}", f),
            (f"SKU: {lab['sku']}", f)]
    if lab.get("serial"):
        rows.append((f"S/N: {lab['serial']}", f))
    if lab.get("contents"):
        rows.append((f"CONTENTS: {lab['contents']}", f))
    rows.append((f"CRATE {lab['crate_no']} OF {lab['crate_of']}", f_big))
    rows.append((f"GROSS WT: {lab['gross_wt_kg']} KG", f))
    if lab.get("approval_tag"):
        rows.append((f"APPROVAL TAG: {lab['approval_tag']}", f))
    need = max(fo.getlength(t) for t, fo in rows) + 70
    w = int(max(w, need))
    h = 50 + len(rows) * 52 + 70
    img = to_pil(tex_paper(rng, w, h, base=(240, 238, 230))).convert("RGBA")
    d = ImageDraw.Draw(img)
    d.rectangle([12, 12, w - 13, h - 13], outline=(30, 30, 30), width=3)
    y = 34
    for t, fo in rows:
        d.text((34, y), t, font=fo, fill=(22, 22, 26))
        y += 52
    # barcode-ish stripe (decorative)
    x = 34
    while x < w - 60:
        bw = int(rng.integers(2, 6))
        d.rectangle([x, h - 62, x + bw, h - 26], fill=(25, 25, 25))
        x += bw + int(rng.integers(2, 6))
    # tape strips on the corners
    tape = Image.new("RGBA", (90, 34), (230, 225, 200, 120))
    for (tx, ty, ang) in [(-20, -6, 35), (w - 70, -6, -35)]:
        t = tape.rotate(ang, expand=True)
        img.alpha_composite(t, (max(0, tx), max(0, ty)))
    return img


def render_slip(rng, s: dict):
    W, H = 1240, 1754
    img = to_pil(tex_paper(rng, W, H, base=(244, 243, 238)))
    d = ImageDraw.Draw(img)
    fv = font("arialbd.ttf", 46)
    fh = font("arial.ttf", 28)
    fb = font("arialbd.ttf", 28)
    ft = font("arial.ttf", 25)
    ftb = font("arialbd.ttf", 25)
    d.text((80, 150), f"{s['vendor']}  DELIVERY NOTE", font=fv, fill=(20, 20, 30))
    d.text((80, 212), "Fictional Industrial Estate, Unit 7 - SYNTHETIC VENDOR", font=font("arial.ttf", 22), fill=(80, 80, 90))
    d.line([80, 252, W - 80, 252], fill=(40, 40, 50), width=3)
    d.text((80, 278), f"No: {s['slip_no']}", font=fb, fill=(20, 20, 30))
    d.text((620, 278), f"Date: {s['date']}", font=fb, fill=(20, 20, 30))
    d.text((80, 330), f"Customer PO: {s['po_number']}", font=fb, fill=(20, 20, 30))
    d.text((620, 330), "Ship to: Project Helios (synthetic)", font=fh, fill=(20, 20, 30))
    cols = [("LINE", 80), ("SKU", 170), ("DESCRIPTION", 470), ("QTY", 790), ("UOM", 870), ("SERIAL(S)", 950)]
    right = W - 60
    y0 = 420
    rh = 58
    n = len(s["lines"])
    d.rectangle([70, y0, right, y0 + rh * (n + 1)], outline=(50, 50, 60), width=2)
    d.rectangle([71, y0 + 1, right - 1, y0 + rh - 1], fill=(222, 222, 216))
    for i in range(1, n + 1):
        d.line([70, y0 + rh * i, right, y0 + rh * i], fill=(70, 70, 80), width=2)
    for _, x in cols[1:]:
        d.line([x - 12, y0, x - 12, y0 + rh * (n + 1)], fill=(70, 70, 80), width=2)
    for name, x in cols:
        d.text((x, y0 + 15), name, font=ftb, fill=(20, 20, 30))
    for i, ln in enumerate(s["lines"], 1):
        y = y0 + rh * i + 16
        desc = ln["description"]
        fdesc = ft
        sz = 25
        while fdesc.getlength(desc) > 300 and sz > 15:
            sz -= 1
            fdesc = font("arial.ttf", sz)
        ser = ", ".join(ln["serials"])
        fser = ft
        sz = 25
        while fser.getlength(ser) > right - 950 - 8 and sz > 15:
            sz -= 1
            fser = font("arial.ttf", sz)
        vals = [str(ln["slip_line"]), ln["sku"], desc, str(ln["qty"]), ln["uom"], ser]
        fonts = [ft, ft, fdesc, ft, ft, fser]
        for (_, x), v, fo in zip(cols, vals, fonts):
            d.text((x, y + (25 - fo.size) // 2), v, font=fo, fill=(20, 20, 30))
    yb = y0 + rh * (n + 1) + 90
    d.text((80, yb), "Goods received in good order and condition (subject to inspection).", font=ft, fill=(60, 60, 70))
    d.text((80, yb + 70), "Received by (site ID): ____________      Vehicle: ____________", font=ft, fill=(60, 60, 70))
    d.text((80, H - 120), "SYNTHETIC SAMPLE - FICTIONAL VENDOR - NOT A REAL DOCUMENT", font=font("arial.ttf", 20), fill=(110, 110, 120))
    return img


def clipboard(rng, paper: Image.Image):
    bw, bh = paper.width + 120, paper.height + 200
    board = np.ones((bh, bw, 3), np.float32) * np.array([112, 78, 46], np.float32)
    board += (lowfreq_noise(rng, bh, bw, 40, 6) + rng.normal(0, 4, (bh, bw)))[..., None]
    b = to_pil(np.clip(board, 0, 255).astype(np.uint8))
    paste_with_shadow(b, paper, (60, 150), shadow=6, blur=5, alpha=90)
    d = ImageDraw.Draw(b)
    cx = bw // 2
    d.rounded_rectangle([cx - 210, 60, cx + 210, 230], 22, fill=(168, 168, 174), outline=(90, 90, 96), width=3)
    d.rounded_rectangle([cx - 150, 90, cx + 150, 140], 12, fill=(120, 120, 126))
    return b


# ------------------------------------------------------------------------------------------------ camera
def phone_camera(img: Image.Image, rng, out_size, *, tilt=0.0, persp=0.025, dim=1.0, blur=0.0, motion=0,
                 noise=3.0, jpeg=82, vignette=0.35, glare_mask: np.ndarray | None = None):
    """Seeded phone-photo simulation. Returns (PIL RGB, degradation list)."""
    deg = []
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    h, w = a.shape[:2]
    # perspective + rotation
    j = persp * min(w, h)
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = src + rng.uniform(-j, j, (4, 2)).astype(np.float32)
    M = cv2.getPerspectiveTransform(src, dst)
    ang = float(tilt + rng.uniform(-2.0, 2.0))
    R = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
    R3 = np.vstack([R, [0, 0, 1]])
    a = cv2.warpPerspective(a, R3 @ M, (w, h), borderMode=cv2.BORDER_REFLECT)
    gm = None
    if glare_mask is not None:
        gm = cv2.warpPerspective(glare_mask.astype(np.float32), R3 @ M, (w, h), borderMode=cv2.BORDER_CONSTANT)
    deg += [f"perspective:{persp:.3f}", f"rotation_deg:{ang:.1f}"]
    # crop the central region to the output aspect and resize
    ow, oh = out_size
    scale = min(w / ow, h / oh) * 0.94
    cw, ch = int(ow * scale), int(oh * scale)
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    a = cv2.resize(a[y0:y0 + ch, x0:x0 + cw], (ow, oh), interpolation=cv2.INTER_AREA)
    if gm is not None:
        gm = cv2.resize(gm[y0:y0 + ch, x0:x0 + cw], (ow, oh), interpolation=cv2.INTER_AREA)
    # uneven lighting gradient + vignette
    yy, xx = np.mgrid[0:oh, 0:ow].astype(np.float32)
    th = rng.uniform(0, 2 * math.pi)
    gdir = (np.cos(th) * (xx / ow - 0.5) + np.sin(th) * (yy / oh - 0.5))
    light = 1.0 + gdir * float(rng.uniform(0.18, 0.32))
    r = np.sqrt(((xx - ow / 2) / (ow / 2)) ** 2 + ((yy - oh / 2) / (oh / 2)) ** 2)
    light *= 1.0 - vignette * np.clip(r - 0.35, 0, None) ** 2
    a = a * (light * dim)[..., None]
    deg += ["light_gradient", f"vignette:{vignette:.2f}"]
    if dim < 1.0:
        deg.append(f"low_light:{dim:.2f}")
    if gm is not None:   # specular highlight: drive the sensor past full scale
        a = a + (300 - a) * np.clip(gm * 1.4, 0, 1)[..., None]
        deg.append("sensor_clipping_at_glare")
    a = np.clip(a, 0, 255)
    if blur > 0:
        a = cv2.GaussianBlur(a, (0, 0), blur)
        deg.append(f"defocus_sigma:{blur:.1f}")
    if motion > 0:
        k = np.zeros((motion, motion), np.float32)
        k[motion // 2, :] = 1.0 / motion
        k = cv2.warpAffine(k, cv2.getRotationMatrix2D((motion / 2, motion / 2), float(rng.uniform(-30, 30)), 1), (motion, motion))
        k /= max(k.sum(), 1e-6)
        a = cv2.filter2D(a, -1, k)
        deg.append(f"motion_px:{motion}")
    nsig = noise * (1.6 if dim < 0.7 else 1.0)
    a = a + rng.normal(0, nsig, a.shape)
    deg.append(f"noise_sigma:{nsig:.1f}")
    a = np.clip(a, 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "JPEG", quality=int(jpeg))
    deg.append(f"jpeg_q:{int(jpeg)}")
    buf.seek(0)
    return Image.open(buf).convert("RGB"), deg, buf.getvalue()


# ------------------------------------------------------------------------------------------------ scenes
def _paste_mask(mask_canvas, mask, plate_size, xy):
    if mask is None or mask_canvas is None:
        return
    m = cv2.resize(mask.astype(np.float32), plate_size, interpolation=cv2.INTER_LINEAR)
    x, y = xy
    H, W = mask_canvas.shape
    h, w = m.shape
    mask_canvas[y:y + h, x:x + w] = np.maximum(mask_canvas[y:y + h, x:x + w], m[: H - y, : W - x])


def compose_plate_scene(rng, plate: Image.Image, zone_id: str | None, stencil: str | None = None, glare_mask=None,
                        mask_out: list | None = None):
    W, H = 1900, 1425
    mcan = np.zeros((H, W), np.float32) if glare_mask is not None else None
    if mask_out is not None:
        mask_out.append(mcan)
    if zone_id is None:  # close-up of the plate on the equipment housing
        canvas = to_pil(tex_painted_metal(rng, W, H))
        pw = int(W * 0.62)
        pl = plate.resize((pw, int(plate.height * pw / plate.width)), Image.LANCZOS)
        x, y = (W - pw) // 2 + int(rng.integers(-60, 60)), (H - pl.height) // 2 + int(rng.integers(-40, 40))
        paste_with_shadow(canvas, pl, (x, y), shadow=5, blur=4, alpha=80)
        _paste_mask(mcan, glare_mask, pl.size, (x, y))
        return canvas
    canvas = Image.new("RGB", (W, H))
    split = int(H * 0.40)
    canvas.paste(to_pil(tex_block_wall(rng, W, split)), (0, 0))
    canvas.paste(to_pil(tex_painted_metal(rng, W, H - split)), (0, split))
    d = ImageDraw.Draw(canvas)
    d.rectangle([0, split - 6, W, split + 6], fill=(92, 92, 96))  # top edge of the housing
    plac = render_placard(zone_id).resize((640, int(250 * 640 / 700)), Image.LANCZOS)
    px = int(rng.integers(80, W - plac.width - 80))
    paste_with_shadow(canvas, plac, (px, int(rng.integers(50, max(51, split - plac.height - 40)))), shadow=6, blur=5)
    pw = int(W * 0.50)
    pl = plate.resize((pw, int(plate.height * pw / plate.width)), Image.LANCZOS)
    x = int(rng.integers(120, W - pw - 120))
    y = split + 70
    paste_with_shadow(canvas, pl, (x, y), shadow=5, blur=4, alpha=80)
    _paste_mask(mcan, glare_mask, pl.size, (x, y))
    if stencil:  # spray-painted stencil line on the housing below the plate
        fs = font("STENCIL.TTF", 44)
        ys = y + pl.height + 34
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((x, ys), stencil, font=fs, fill=(25, 25, 30, 235))
        layer = layer.filter(ImageFilter.GaussianBlur(0.8))
        canvas.paste(layer, (0, 0), layer)
    return canvas


def compose_cargo(rng, labels: list[Image.Image], zone_id: str | None = None):
    W, H = 1900, 1425
    canvas = to_pil(tex_wood(rng, W, H))
    top = 60
    if zone_id:
        band = int(H * 0.30)
        canvas.paste(to_pil(tex_concrete(rng, W, band, base=(150, 150, 146))), (0, 0))
        ImageDraw.Draw(canvas).rectangle([0, band - 8, W, band + 4], fill=(70, 50, 30))
        plac = render_placard(zone_id).resize((560, int(250 * 560 / 700)), Image.LANCZOS)
        paste_with_shadow(canvas, plac, (int(rng.integers(80, W - 640)), 40), shadow=6, blur=5)
        top = band + 60
    n = len(labels)
    slot = W // n
    for i, lab in enumerate(labels):
        s = min(1.0, (slot - 120) / lab.width)
        lab2 = lab.resize((int(lab.width * s), int(lab.height * s)), Image.LANCZOS)
        x = i * slot + (slot - lab2.width) // 2 + int(rng.integers(-25, 25))
        y = top + int(rng.integers(0, max(1, H - top - lab2.height - 80)))
        rot = float(rng.uniform(-4, 4))
        lab3 = lab2.rotate(rot, expand=True, resample=Image.BICUBIC)
        paste_with_shadow(canvas, lab3, (x, y), shadow=4, blur=3, alpha=70)
    return canvas


def compose_slip(rng, slip_img: Image.Image):
    cb = clipboard(rng, slip_img)
    W, H = int(cb.width * 1.18), int(cb.height * 1.12)
    bg = np.ones((H, W, 3), np.float32) * np.array([58, 60, 66], np.float32)
    bg += (lowfreq_noise(rng, H, W, 30, 8) + rng.normal(0, 6, (H, W)))[..., None]
    canvas = to_pil(np.clip(bg, 0, 255).astype(np.uint8))
    paste_with_shadow(canvas, cb, ((W - cb.width) // 2, (H - cb.height) // 2), shadow=14, blur=12, alpha=140)
    return canvas


# ------------------------------------------------------------------------------------------------ scenario data
def plate_of(tag_row: dict, **over):
    p = dict(manufacturer=tag_row["manufacturer"].upper(), description=tag_row["description"].upper(),
             model=tag_row["model"], serial=tag_row["serial"], voltage_v=tag_row["voltage_v"], phases="3",
             freq_hz=tag_row["freq_hz"], capacity=tag_row["capacity"].upper(), weight_kg=str(tag_row["weight_kg"]),
             mfd="2026-10", tag=None)
    p.update(over)
    return p


def load_assets():
    import csv
    with open(DATA / "equipment_schedule.csv", encoding="utf-8") as f:
        return {r["tag"]: r for r in csv.DictReader(f)}


def slip_line(n, sku, desc, qty, uom="EA", serials=()):
    return dict(slip_line=n, sku=sku, description=desc, qty=qty, uom=uom, serials=list(serials))


SLIPS = {
    "G1": dict(vendor="HELIX THERMAL", slip_no="HT-DN-88231", date="2026-12-07", po_number="PO-2026-0814",
               lines=[slip_line(2, "HT-AC300-415V50", "300 TR air-cooled chiller", 1, serials=["4482Q9012"]),
                      slip_line(3, "HT-VIB-KIT-02", "Spring vibration isolator kit", 2)]),
    "G2": dict(vendor="VOLTARA POWER", slip_no="VP-DN-55102", date="2026-12-07", po_number="PO-2026-0830",
               lines=[slip_line(1, "VP-UPS1200-415V50", "1200 kVA UPS module", 2, serials=["VU12-A0419", "VU12-A0420"])]),
    "G3": dict(vendor="NORDAIR SYSTEMS", slip_no="NA-DN-21040", date="2026-12-07", po_number="PO-2026-0842",
               lines=[slip_line(1, "NA-CRAH90-CW", "90 kW chilled-water CRAH", 10)]),
    "G4": dict(vendor="VOLTARA POWER", slip_no="VP-DN-55120", date="2026-12-07", po_number="PO-2026-0821",
               lines=[slip_line(1, "VP-SG4000-480V60", "4000 A LV switchgear, 480V/60Hz", 1, serials=["VP4000-7732"])]),
    "G5": dict(vendor="LINKWELL ELECTRICAL", slip_no="LW-DN-7703", date="2026-12-07", po_number="PO-2026-0855",
               lines=[slip_line(1, "LW-BUS-800A-3M", "800 A busway section, 3 m", 60),
                      slip_line(2, "LW-BUS-EF-800", "800 A busway end-feed unit", 2)]),
    "G7": dict(vendor="VOLTARA POWER", slip_no="VP-DN-55121", date="2026-12-07", po_number="PO-2026-0821",
               lines=[slip_line(2, "VP-LUG-KIT-4", "Breaker lug kit (set of 4)", 4)]),
    "G8": dict(vendor="ZENOXA TRADING", slip_no="ZX-DN-0412", date="2026-12-07", po_number="PO-2026-0999",
               lines=[slip_line(1, "ZX-100", "General purpose enclosure", 1)]),
}
SLIPS["G6"] = dict(SLIPS["G1"])


def lab(po, line, sku, crate_no, crate_of, wt, serial=None, approval=None, contents=None):
    return dict(po=po, po_line=str(line), sku=sku, serial=serial, crate_no=crate_no, crate_of=crate_of,
                gross_wt_kg=str(wt), approval_tag=approval, contents=contents)


CARGO = {
    "G1": dict(zone=None, labels=[lab("PO-2026-0814", 2, "HT-AC300-415V50", 1, 1, 5150, serial="4482Q9012", approval="SUB-23-6400 R2"),
                                  lab("PO-2026-0814", 3, "HT-VIB-KIT-02", 1, 2, 85)]),
    "G2": dict(zone="GATE-1", labels=[lab("PO-2026-0830", 1, "VP-UPS1200-415V50", 1, 2, 1480, serial="VU12-A0419"),
                                      lab("PO-2026-0830", 1, "VP-UPS1200-415V50", 2, 2, 1480, serial="VU12-A0420")]),
    "G3": dict(zone=None, labels=[lab("PO-2026-0842", 1, "NA-CRAH90-CW", 1, 10, 860),
                                  lab("PO-2026-0842", 1, "NA-CRAH90-CW", 2, 10, 860)]),
    "G4": dict(zone=None, labels=[lab("PO-2026-0821", 1, "VP-SG4000-480V60", 1, 1, 2300, serial="VP4000-7732")]),
    "G5": dict(zone=None, labels=[lab("PO-2026-0855", 1, "LW-BUS-800A-3M", 1, 1, 2780, contents="60 PCS"),
                                  lab("PO-2026-0855", 2, "LW-BUS-EF-800", 1, 1, 75, contents="2 PCS")]),
    "G7": dict(zone=None, labels=[lab("PO-2026-0821", 2, "VP-LUG-KIT-4", 1, 1, 18)]),
    "G8": dict(zone=None, labels=[lab("PO-2026-0999", 1, "ZX-100", 1, 1, 40)]),
}


def install_cases(A):
    ch3, ch4 = A["CH-03"], A["CH-04"]
    pump = dict(manufacturer="BRANVIK PUMPS", description="AUXILIARY PUMP", tag="P-12", model="PM-45",
                serial="PM45-90031", voltage_v="400", phases="3", freq_hz="50", capacity="45 M3/H", weight_kg="120",
                mfd="2026-06")
    return {
        "I1": dict(zone="L3-PR-01", plate=plate_of(ch4, tag="L4-CH04"), note="CH-04 seen in L3-PR-01 (wrong room) -> expected HOLD"),
        "I2": dict(zone="L3-PR-01", plate=plate_of(ch3, tag="L3-CH03", mfd="2026-09"), note="CH-03 in its room -> expected PROCEED"),
        "I3": dict(zone="L2-UPS-01", plate=plate_of(A["UPS-03"], tag="UPS03", mfd="2026-08"), note="UPS-03 -> expected PROCEED"),
        "I4": dict(zone="L2-UPS-01", plate=plate_of(A["UPS-04"], mfd="2026-08"), note="UPS-04, no tag line -> expected PROCEED"),
        "I5": dict(zone=None, plate=plate_of(ch3, tag="L3-CH03", mfd="2026-09"), note="plate only, no placard -> location unknown -> NEEDS_HUMAN_REVIEW"),
        "I6": dict(zone="L3-PR-01", plate=plate_of(ch3, tag="L3-CH03", mfd="2026-09"), glare="serial_heavy",
                   note="CH-03 in its own room, heavy specular glare over the serial digits -> NEEDS_HUMAN_REVIEW (identity unverifiable)"),
        "I7": dict(zone="L3-PR-01", plate=pump, note="auxiliary pump not in any record -> UNLISTED"),
        "I8": dict(zone="L3-PR-01", plate=plate_of(ch3, tag="L3-CH03", voltage_v="480", freq_hz="60", mfd="2026-09"),
                   note="CH-03 plate printed 480 V / 60 Hz -> HOLD (spec mismatch)"),
        "I9": dict(zone="L3-PR-01", plate=plate_of(ch3, tag="L3-CH03", mfd="2026-09"), stencil="SUB-23-6400 R1",
                   note="stencil APPROVAL TAG: SUB-23-6400 R1 (superseded) -> HOLD"),
        "I10": dict(zone="L2-UPS-01", plate=plate_of(A["UPS-05"], mfd="2026-08"), note="UPS-05 VU12-B8812, no tag -> NEEDS_HUMAN_REVIEW (confusable twin, no FAT)"),
        "I11": dict(zone="L2-EL-01", plate=plate_of(A["SWG-2A"], tag="L2-SWG2A", mfd="2026-07"), note="SWG-2A -> NEEDS_HUMAN_REVIEW (stale prerequisite evidence)"),
        "I12": dict(zone="L2-EL-01", plate=plate_of(A["SWG-2B"], tag="L2-SWG2B", mfd="2026-07"), note="SWG-2B -> HOLD (T-214 in progress)"),
        "I13": dict(zone="L4-PR-02", plate=plate_of(ch4, tag="L4-CH04"), note="CH-04 in its room but FAT CONDITIONAL_HOLD -> HOLD"),
        "I14": dict(zone="L3-PR-01", plate=plate_of(ch3, tag="L3-CH03", mfd="2026-09"), cam=dict(dim=0.55, tilt=15.0, blur=1.1),
                    note="dim light + 15 deg tilt + slight blur, still readable -> PROCEED"),
        "I15": dict(zone="L3-PR-01", plate=plate_of(ch3, tag="L3-CH03", mfd="2026-09"), glare="corner_mild",
                    note="mild glare blob away from the serial -> PROCEED"),
    }


# ------------------------------------------------------------------------------------------------ main
def save(img_bytes: bytes, name: str):
    (MEDIA / name).write_bytes(img_bytes)


def main():
    MEDIA.mkdir(parents=True, exist_ok=True)
    (MEDIA / "zone_placards").mkdir(exist_ok=True)
    manifest = []
    A = load_assets()

    for zid in ZONES:
        render_placard(zid).convert("RGB").save(MEDIA / "zone_placards" / f"{zid}.png")

    # ---- gate: slips + cargo
    for gid in ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8"]:
        s = SLIPS[gid]
        name = f"{gid}_slip"
        sd = seed_of(name)
        rng = np.random.default_rng(sd)
        scene = compose_slip(rng, render_slip(rng, s))
        cam = dict(persp=0.02, jpeg=int(rng.integers(74, 89)), noise=float(rng.uniform(2.5, 4.5)))
        readable = True
        if gid == "G6":
            cam.update(blur=7.0, motion=25, dim=0.35, jpeg=70)
            readable = False
        _, deg, b = phone_camera(scene, rng, (1350, 1800), **cam)
        save(b, name + ".jpg")
        truth = {k: s[k] for k in ("vendor", "slip_no", "date", "po_number")}
        truth["lines"] = [{k: ln[k] for k in ("slip_line", "sku", "description", "qty", "uom", "serials")} for ln in s["lines"]]
        manifest.append(dict(file=name + ".jpg", kind="slip", scenario_id=gid, seed=sd, truth=truth, degradation=deg,
                             readable=readable, unreadable_fields=[] if readable else ["*"]))
        if gid in CARGO:
            c = CARGO[gid]
            name = f"{gid}_cargo"
            sd = seed_of(name)
            rng = np.random.default_rng(sd)
            labs = [render_label(rng, L) for L in c["labels"]]
            scene = compose_cargo(rng, labs, c["zone"])
            _, deg, b = phone_camera(scene, rng, (1600, 1200), persp=0.03, jpeg=int(rng.integers(72, 88)),
                                     noise=float(rng.uniform(2.5, 4.5)))
            save(b, name + ".jpg")
            truth = {"labels": [{k: L[k] for k in ("po", "po_line", "sku", "serial", "crate_no", "crate_of", "gross_wt_kg",
                                                   "approval_tag")} for L in c["labels"]],
                     "zone_marker": c["zone"]}
            manifest.append(dict(file=name + ".jpg", kind="cargo", scenario_id=gid, seed=sd, truth=truth, degradation=deg,
                                 readable=True, unreadable_fields=[]))

    # ---- install: plates / scenes
    for iid, c in install_cases(A).items():
        sd = seed_of(iid)
        rng = np.random.default_rng(sd)
        p = c["plate"]
        glare = None
        unreadable = []
        extra_deg = []
        if c.get("glare"):
            # need the plate boxes first: render once without glare to measure, then with glare (same seed)
            _, boxes = render_plate(np.random.default_rng(sd), p)
            if c["glare"] == "serial_heavy":
                glare = dict(box=boxes["serial_value"], strength=2.6, scale=1.05)
                unreadable = ["serial"]
                extra_deg.append("specular_glare_over:serial")
            else:
                bx = boxes["manufacturer"]
                glare = dict(box=[bx[2] + 120, bx[1] - 20, bx[2] + 300, bx[3] + 40], strength=1.3, scale=1.0)
                extra_deg.append("specular_glare_mild:top_right_corner")
            rng = np.random.default_rng(sd)
        plate_img, pboxes = render_plate(rng, p, glare_on=glare)
        stencil = f"APPROVAL TAG: {c['stencil']}" if c.get("stencil") else None
        mout: list = []
        scene = compose_plate_scene(rng, plate_img, c["zone"], stencil, glare_mask=pboxes.get("_glare_mask"),
                                    mask_out=mout)
        cam = dict(persp=0.03, jpeg=int(rng.integers(72, 88)), noise=float(rng.uniform(2.5, 4.5)))
        cam.update(c.get("cam", {}))
        if mout and mout[0] is not None:
            cam["glare_mask"] = mout[0]
        _, deg, b = phone_camera(scene, rng, (1600, 1200), **cam)
        save(b, iid + ".jpg")
        truth = {k: p.get(k) for k in ("manufacturer", "description", "tag", "model", "serial", "voltage_v", "phases",
                                       "freq_hz", "capacity", "weight_kg", "mfd")}
        truth["approval_tag"] = c.get("stencil")
        truth["zone_marker"] = c["zone"]
        manifest.append(dict(file=iid + ".jpg", kind="scene" if c["zone"] else "plate", scenario_id=iid, seed=sd,
                             truth=truth, degradation=extra_deg + deg, readable=True, unreadable_fields=unreadable,
                             note=c["note"]))

    (MEDIA / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_readme(manifest)
    print(f"wrote {len(manifest)} images + {len(ZONES)} placards to {MEDIA}")


def write_readme(manifest):
    rows = []
    for m in manifest:
        t = m["truth"]
        if m["kind"] == "slip":
            what = f"delivery note {t['slip_no']} for {t['po_number']}, " + "; ".join(
                f"line {l['slip_line']} {l['sku']} x{l['qty']}" for l in t["lines"])
        elif m["kind"] == "cargo":
            what = "; ".join(f"{L['sku']} crate {L['crate_no']}/{L['crate_of']}" + (f" S/N {L['serial']}" if L["serial"] else "")
                             for L in t["labels"]) + (f"; placard {t['zone_marker']}" if t["zone_marker"] else "")
        else:
            what = f"{t['model']} S/N {t['serial']}" + (f", tag {t['tag']}" if t["tag"] else ", no tag line") + \
                   (f", placard {t['zone_marker']}" if t["zone_marker"] else ", no placard") + \
                   (f", stencil APPROVAL TAG {t['approval_tag']}" if t["approval_tag"] else "")
        key = [d for d in m["degradation"] if d.startswith(("specular", "low_light", "defocus", "motion"))]
        rows.append(f"| `{m['file']}` | {m['kind']} | {what} | {', '.join(key) or 'standard phone sim'} | {m.get('note', '')} |")
    text = f"""# utellcore media samples (SYNTHETIC)

All images in this folder are **synthetic renders** produced by `scripts/make_images.py` (PIL + a seeded phone-camera
simulation). Vendors (Helix Thermal, Voltara Power, Nordair Systems, Linkwell Electrical, Zenoxa Trading, Branvik Pumps),
models, serial numbers and PO numbers are **fictional**. There are no people, faces or real brands in any image.

Every image gets: slight perspective warp, rotation (+/-2 deg, plus scenario tilt), uneven lighting gradient, vignette,
gaussian sensor noise and JPEG re-encoding (q 70-88). Some get defocus / motion blur, low light, or a specular glare blob.
Re-running the script reproduces byte-identical files (the seed of each image is in `manifest.json`).

`manifest.json` holds, for each file: `kind` (slip | cargo | plate | scene), `scenario_id`, `seed`, `truth` (field values
exactly as printed), `degradation`, and `unreadable_fields` (fields physically destroyed by the degradation, e.g. the
serial under the I6 glare blob; `*` = whole image). `zone_placards/` holds one clean placard render per zone.

| file | kind | content | key degradation | scenario note |
|---|---|---|---|---|
""" + "\n".join(rows) + "\n"
    (MEDIA / "samples_README.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
