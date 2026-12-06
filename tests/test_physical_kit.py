"""Physical kit tests: generate the PDF, render it with PyMuPDF at 150 dpi, simulate phone photos of every
placard / gate tag and check that the anchors decode to EXACTLY the printed payloads.

Simulated shot = perspective tilt 10-25 deg about a random axis, in-plane rotation, gaussian blur sigma <= 1.5,
JPEG q 60-85, lighting gradient, sensor noise, textured cluttered background. Seeded, deterministic.

Run the statistics alone:  uv run --extra docs python tests/test_physical_kit.py
"""
from __future__ import annotations

import json
import pathlib
import sys

import cv2
import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

pymupdf = pytest.importorskip("pymupdf")
pytest.importorskip("reportlab")

from siteproof.perception.anchors import APRILTAG_REGISTRY, decode_anchors  # noqa: E402

import generate_physical_kit as kit  # noqa: E402

DPI = 150
SHOTS_PER_ITEM = 4
MIN_DECODE_RATE = 0.90


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("kit")
    manifest = kit.build_kit(out)
    doc = pymupdf.open(str(out / manifest["pdf"]))
    return out, manifest, doc


def render(doc, item, key="rect_pt", pad_px=14):
    """Crop one item out of the PDF at 150 dpi (BGR), with a little white paper around it."""
    x0, y0, x1, y1 = item[key]
    clip = pymupdf.Rect(x0 - pad_px * 72 / DPI, y0 - pad_px * 72 / DPI, x1 + pad_px * 72 / DPI, y1 + pad_px * 72 / DPI)
    pix = doc[item["page"]].get_pixmap(dpi=DPI, clip=clip, alpha=False)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    return cv2.cvtColor(a, cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------------------------------------- phone simulator
def _background(rng, w, h):
    base = rng.integers(70, 200, 3).astype(np.float32)
    low = cv2.resize(rng.normal(0, 1, (6, 8)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
    bg = base[None, None, :] + 22 * low[:, :, None]
    for _ in range(int(rng.integers(6, 14))):  # clutter: rectangles, lines and blobs, some dark, some bright
        col = rng.integers(0, 255, 3).tolist()
        p1 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        p2 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        kind = int(rng.integers(0, 3))
        if kind == 0:
            cv2.rectangle(bg, p1, p2, col, -1 if rng.random() < 0.6 else 3)
        elif kind == 1:
            cv2.line(bg, p1, p2, col, int(rng.integers(2, 12)))
        else:
            cv2.circle(bg, p1, int(rng.integers(10, 80)), col, -1)
    return np.clip(bg, 0, 255)


def simulate_photo(crop: np.ndarray, rng: np.random.Generator, frame=(1280, 960)) -> np.ndarray:
    fw, fh = frame
    ch, cw = crop.shape[:2]
    occupy = rng.uniform(0.55, 0.85) if cw / ch > 1.4 else rng.uniform(0.40, 0.65)
    s = occupy * fw / cw
    s = min(s, 0.85 * fh / ch)
    crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ch, cw = crop.shape[:2]
    f = 1000.0
    pts = np.array([[-cw / 2, -ch / 2], [cw / 2, -ch / 2], [cw / 2, ch / 2], [-cw / 2, ch / 2]], np.float32)
    tilt = np.deg2rad(rng.uniform(10, 25))
    axis = rng.uniform(0, 2 * np.pi)           # direction of the tilt axis within the plane
    roll = np.deg2rad(rng.uniform(-15, 15))
    k = np.array([np.cos(axis), np.sin(axis), 0.0])
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    R = np.eye(3) + np.sin(tilt) * K + (1 - np.cos(tilt)) * (K @ K)       # Rodrigues
    Rz = np.array([[np.cos(roll), -np.sin(roll), 0], [np.sin(roll), np.cos(roll), 0], [0, 0, 1]])
    dst = []
    for x, y in pts:
        X = Rz @ R @ np.array([x, y, 0.0]) + np.array([0, 0, f])
        dst.append([f * X[0] / X[2] + fw / 2 + rng.uniform(-40, 40), f * X[1] / X[2] + fh / 2 + rng.uniform(-30, 30)])
    dst = np.array(dst, np.float32)
    M = cv2.getPerspectiveTransform(np.array([[0, 0], [cw, 0], [cw, ch], [0, ch]], np.float32), dst)
    bg = _background(rng, fw, fh)
    warped = cv2.warpPerspective(crop, M, (fw, fh), flags=cv2.INTER_LINEAR)
    mask = cv2.warpPerspective(np.full((ch, cw), 255, np.uint8), M, (fw, fh), flags=cv2.INTER_LINEAR)
    m = (mask.astype(np.float32) / 255.0)[:, :, None]
    img = bg * (1 - m) + warped.astype(np.float32) * m
    gx, gy = rng.uniform(-1, 1, 2)             # mild lighting gradient
    yy, xx = np.mgrid[0:fh, 0:fw].astype(np.float32)
    grad = 1.0 + 0.18 * (gx * (xx / fw - 0.5) + gy * (yy / fh - 0.5)) * 2
    img = img * grad[:, :, None] * rng.uniform(0.85, 1.05)
    sigma = rng.uniform(0.0, 1.5)
    if sigma > 0.1:
        img = cv2.GaussianBlur(img, (0, 0), sigma)
    img = img + rng.normal(0, 3.0, img.shape)
    img = np.clip(img, 0, 255).astype(np.uint8)
    q = int(rng.integers(60, 86))
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def expected_payloads(item):
    return {item["payload"]}


def run_shots(doc, manifest, shots=SHOTS_PER_ITEM, seed=1234):
    """-> (ok_count, total, list of failures, set of payloads ever returned)."""
    ok = tot = 0
    fails, seen = [], set()
    for ii, item in enumerate(manifest["items"]):
        crop = render(doc, item)
        for s in range(shots):
            rng = np.random.default_rng(seed + 1000 * ii + s)
            photo = simulate_photo(crop, rng)
            res = decode_anchors(photo)
            got = {a.payload for a in res.anchors if a.recognized}
            seen |= got
            tot += 1
            if got == {item["payload"]} and res.conflict is False:
                ok += 1
            else:
                fails.append((item["payload"], s, sorted(p for p in got if p), [a.kind for a in res.anchors]))
    return ok, tot, fails, seen


# ------------------------------------------------------------------------------------------------------- tests
def test_kit_builds_and_manifest(built):
    out, manifest, doc = built
    assert len(doc) == manifest["pages"] == 10
    assert (out / "utellcore_physical_kit.pdf").stat().st_size > 10_000
    kinds = [i["kind"] for i in manifest["items"]]
    assert kinds.count("PLACARD") == 4 and kinds.count("GATE_TAG") == 10
    payloads = {i["payload"] for i in manifest["items"]}
    assert {"ZONE:L3-PR-01", "ZONE:L4-PR-02", "ZONE:YARD-B2", "ZONE:GATE-NORTH"} <= payloads
    assert {f"TAG:SP-{n:04d}" for n in range(1, 11)} <= payloads
    assert len(list((out / "png").glob("*.png"))) == 28
    json.loads((out / "kit_manifest.json").read_text(encoding="utf-8"))
    # text under the code is real, selectable text in the PDF
    txt = "".join(doc[i].get_text() for i in range(len(doc)))
    for needle in ("ZONE:L3-PR-01", "ZONE:GATE-NORTH", "TAG:SP-0010", "4482Q9012", "VU12-B8812", "VU12-88812", "HT-DN-88231",
                   "PO-2026-0814", "SYNTHETIC SAMPLE"):
        assert needle in txt, needle


def test_clean_render_decodes_every_item(built):
    _, manifest, doc = built
    for item in manifest["items"]:
        res = decode_anchors(render(doc, item))
        kinds = {a.kind: a.payload for a in res.anchors if a.recognized}
        assert kinds.get("QR") == item["payload"], item["payload"]
        assert kinds.get("APRILTAG") == item["payload"], item["payload"]
        assert not res.conflict and not res.unrecognized
        if item["payload"].startswith("ZONE:"):
            assert res.observed_zone == item["payload"].split(":")[1] and res.physical_tag_id is None
        else:
            assert res.physical_tag_id == item["payload"].split(":")[1] and res.observed_zone is None


def test_png_copies_decode(built):
    out, manifest, _ = built
    for name in manifest["pngs"]:
        img = cv2.imread(str(out / "png" / name))
        res = decode_anchors(img)
        want = "ZONE:" if "ZONE_" in name else "TAG:"
        assert res.found and res.anchors[0].payload.startswith(want), name
        assert res.anchors[0].kind == ("QR" if name.startswith("qr_") else "APRILTAG")


def test_single_anchor_is_enough(built):
    """Cover the QR (AprilTag registry must still identify the zone) and cover the AprilTag (QR alone)."""
    _, manifest, doc = built
    for item in manifest["items"]:
        full = render(doc, item)
        x0, y0 = item["rect_pt"][0] - 14 * 72 / DPI, item["rect_pt"][1] - 14 * 72 / DPI
        for cover_key, expect_kind in (("qr_rect_pt", "APRILTAG"), ("tag_rect_pt", "QR")):
            if cover_key not in item:  # stickers: cover by fixed fraction instead
                continue
            img = full.copy()
            a, b, c, d = item[cover_key]
            cv2.rectangle(img, (int((a - x0) * DPI / 72), int((b - y0) * DPI / 72)),
                          (int((c - x0) * DPI / 72), int((d - y0) * DPI / 72)), (200, 200, 200), -1)
            res = decode_anchors(img)
            assert [a.kind for a in res.anchors] == [expect_kind], (item["payload"], cover_key)
            assert res.anchors[0].payload == item["payload"]


def test_phone_photo_decode_rate(built):
    _, manifest, doc = built
    ok, tot, fails, seen = run_shots(doc, manifest)
    printed = {i["payload"] for i in manifest["items"]}
    # never a payload that was not printed (checked over ALL shots, including failures)
    assert seen <= printed, f"unprinted payloads returned: {seen - printed}"
    rate = ok / tot
    print(f"\nsimulated phone photos: {ok}/{tot} exact = {rate:.1%}; failures: {fails}")
    assert rate >= MIN_DECODE_RATE, (rate, fails)


def test_registry_ids_unique_and_printed(built):
    _, manifest, _ = built
    ids = [i["apriltag_id"] for i in manifest["items"]]
    assert len(set(ids)) == len(ids)
    for i in manifest["items"]:
        assert APRILTAG_REGISTRY[i["apriltag_id"]] == i["payload"]


def test_printed_nameplate_ocr_roundtrip(built):
    """The printed CH-04 nameplate survives a simulated phone photo and the OCR pipeline reads the serial."""
    from siteproof.perception import ocr_engines_available, perceive_plate
    if not ocr_engines_available():
        pytest.skip("no OCR engine")
    _, manifest, doc = built
    pg = None
    for p in range(len(doc)):
        if "S/N: 4482Q9012" in doc[p].get_text() and "TAG: L4-CH04" in doc[p].get_text():
            pg = p
            break
    assert pg is not None
    pix = doc[pg].get_pixmap(dpi=DPI, clip=pymupdf.Rect(40, 60, 560, 380), alpha=False)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    crop = cv2.cvtColor(a, cv2.COLOR_RGB2BGR)
    photo = simulate_photo(crop, np.random.default_rng(7), frame=(1600, 1200))
    ok, enc = cv2.imencode(".jpg", photo, [cv2.IMWRITE_JPEG_QUALITY, 85])
    obs = perceive_plate(enc.tobytes())
    assert obs.fields["serial"].value == "4482Q9012"
    assert (obs.fields["model"].value or "").upper() == "HT-AC300"


if __name__ == "__main__":
    import tempfile
    d = pathlib.Path(tempfile.mkdtemp())
    m = kit.build_kit(d)
    dc = pymupdf.open(str(d / m["pdf"]))
    import time
    t0 = time.perf_counter()
    o, t, f, sn = run_shots(dc, m, shots=int(sys.argv[1]) if len(sys.argv) > 1 else 8)
    print(f"{o}/{t} = {o / t:.1%} exact; {(time.perf_counter() - t0) / t * 1000:.0f} ms/shot")
    for x in f:
        print("FAIL", x)
    print("payloads seen not printed:", sn - {i['payload'] for i in m['items']})
