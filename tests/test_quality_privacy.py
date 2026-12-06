"""Quality report (blur / glare / resolution / exposure, best-frame pick) and extended privacy guard tests.

Zero real people: faces are drawn procedurally (soft-shaded ellipse + eye/brow/nose/mouth blobs). The real detector chain is
exercised on them; injected detectors cover the REJECTED / merge logic deterministically.
"""
from __future__ import annotations

import io
import pathlib
import sys

import cv2
import numpy as np
import pytest
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from siteproof.perception import privacy as P  # noqa: E402
from siteproof.perception.quality import (BLUR_MIN, QualityReport, assess, assess_quality, pick_best_frame)  # noqa: E402

MEDIA = ROOT / "data" / "helios" / "media"
NOT_CLEAN = {"I6.jpg", "I15.jpg", "G6_slip.jpg"}      # deliberate glare / mild glare / heavy blur + dark


def load(name):
    img = cv2.imread(str(MEDIA / name))
    assert img is not None, name
    return img


# =============================================================================================== quality
def test_clean_media_pass_every_check():
    bad = {}
    for f in sorted(MEDIA.glob("*.jpg")):
        if f.name in NOT_CLEAN:
            continue
        r = assess_quality(cv2.imread(str(f)))
        if r.reason_codes or not (r.blur_ok and r.glare_ok and r.resolution_ok and r.exposure_ok):
            bad[f.name] = r.reason_codes
    assert not bad, bad


def test_i6_glare_flagged_with_location():
    img = load("I6.jpg")
    r = assess_quality(img)
    assert "GLARE" in r.reason_codes and not r.glare_ok and r.blur_ok
    x1, y1, x2, y2 = r.glare_bbox
    h, w = img.shape[:2]
    assert 0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h
    assert 0.002 <= r.glare_ratio <= 0.03
    # the blob really is saturated pixels
    assert (img[y1:y2, x1:x2] >= 250).all(axis=2).mean() > 0.6


def test_i15_mild_glare_is_also_flagged_but_sharp():
    r = assess_quality(load("I15.jpg"))
    assert r.reason_codes == ["GLARE"] and r.blur_ok and r.exposure_ok


def test_heavy_blur_flagged_and_light_blur_not():
    img = load("I2.jpg")
    assert assess_quality(img).reason_codes == []
    light = assess_quality(cv2.GaussianBlur(img, (0, 0), 1.1))      # I14-style slight defocus stays readable
    assert light.blur_ok and light.blur_score >= BLUR_MIN
    heavy = assess_quality(cv2.GaussianBlur(img, (0, 0), 7.0))      # G6-style defocus
    assert "BLUR" in heavy.reason_codes and not heavy.blur_ok and heavy.blur_score < BLUR_MIN
    assert heavy.blur_score < light.blur_score < assess_quality(img).blur_score


def test_g6_is_blur_and_dark():
    r = assess_quality(load("G6_slip.jpg"))
    assert {"BLUR", "DARK"} <= set(r.reason_codes) and not r.blur_ok and not r.exposure_ok
    assert r.to_legacy_quality().flags == ["BLURRY", "DARK"] and not r.to_legacy_quality().ok


def test_white_paper_is_not_glare_but_a_solid_blob_on_metal_is():
    ramp = np.linspace(232, 258, 700)                        # lighting gradient: the right half clips to 250+
    paper = np.clip(np.tile(ramp, (900, 1)), 0, 255).astype(np.uint8)[:, :, None].repeat(3, 2).copy()
    for i in range(20):
        cv2.putText(paper, f"LINE {i} SKU HT-AC300 QTY 1", (40, 60 + i * 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    r = assess_quality(paper)
    assert r.glare_ok and r.glare_bbox is None            # white paper saturates, but it is not specular glare
    metal = np.full((900, 1200, 3), 120, np.uint8)
    metal = cv2.GaussianBlur(metal + np.random.default_rng(0).integers(0, 12, metal.shape, dtype=np.uint8), (0, 0), 1)
    cv2.circle(metal, (700, 400), 70, (255, 255, 255), -1)
    metal = cv2.GaussianBlur(metal, (0, 0), 6)
    cv2.circle(metal, (700, 400), 50, (255, 255, 255), -1)
    g = assess_quality(metal)
    assert "GLARE" in g.reason_codes
    x1, y1, x2, y2 = g.glare_bbox
    assert x1 <= 700 <= x2 and y1 <= 400 <= y2 and (x2 - x1) < 200


def test_resolution_and_exposure_codes():
    img = load("I2.jpg")
    small = cv2.resize(img, (320, 240))
    r = assess_quality(small)
    assert "LOW_RES" in r.reason_codes and not r.resolution_ok
    dark = assess_quality((img * 0.25).astype(np.uint8))
    assert "DARK" in dark.reason_codes and not dark.exposure_ok
    over = assess_quality(np.clip(img.astype(np.int16) + 110, 0, 255).astype(np.uint8))
    assert "OVEREXPOSED" in over.reason_codes and not over.exposure_ok
    assert set(over.reason_codes) | set(dark.reason_codes) | set(r.reason_codes) <= {"BLUR", "GLARE", "LOW_RES", "DARK", "OVEREXPOSED"}


def test_assess_quality_never_raises():
    for bad in (None, np.zeros((0, 0, 3), np.uint8), np.zeros((4,), np.uint8), "x", 3):
        r = assess_quality(bad)
        assert isinstance(r, QualityReport) and not r.ok and "LOW_RES" in r.reason_codes
    assert assess_quality(np.zeros((600, 800), np.uint8)).width == 800     # grayscale accepted
    json_ok = assess_quality(load("I2.jpg")).to_dict()
    assert json_ok["ok"] is True and json_ok["all_ok"] is True


def test_pick_best_frame_prefers_sharp_and_low_glare():
    sharp, glare, g6 = load("I2.jpg"), load("I6.jpg"), load("G6_slip.jpg")
    blurred = cv2.GaussianBlur(sharp, (0, 0), 7.0)
    idx, reports = pick_best_frame([blurred, glare, sharp, g6])
    assert idx == 2 and len(reports) == 4
    assert all(r.why for r in reports) and reports[2].why.startswith("selected")
    assert reports[0].why.startswith("not selected") and "BLUR" in reports[0].why
    assert "GLARE" in reports[1].why
    assert reports[2].score > max(reports[i].score for i in (0, 1, 3))
    # two clean frames: the sharper one wins
    mild = cv2.GaussianBlur(sharp, (0, 0), 1.3)
    i2, _ = pick_best_frame([mild, sharp])
    assert i2 == 1
    # glare vs slightly blurrier but glare-free: glare-free wins
    i3, _ = pick_best_frame([glare, cv2.GaussianBlur(sharp, (0, 0), 1.0)])
    assert i3 == 1
    assert pick_best_frame([]) == (-1, [])
    k, rep = pick_best_frame([sharp])
    assert k == 0 and rep[0].why.startswith("only frame")
    # all frames bad: still returns the least bad one and says so
    k, rep = pick_best_frame([blurred, g6])
    assert k in (0, 1) and "still flagged" in rep[k].why


def test_legacy_assess_unchanged():
    q = assess(load("I2.jpg"))
    assert q.ok and q.flags == []
    assert "BLURRY" in assess(load("G6_slip.jpg")).flags
    assert "GLARE" in assess(load("I6.jpg")).flags


# =============================================================================================== privacy
def draw_face(S: int) -> np.ndarray:
    """Procedural synthetic face (no real person): shaded skin ellipse + soft eyes/brows/nose/mouth, BGR."""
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


def with_face(S: int, size=(1600, 1200), at=(500, 300)) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    bg = cv2.resize(load("I2.jpg"), size)
    f = draw_face(S)
    x, y = at
    bg[y:y + S, x:x + S] = f
    return bg, (x, y, x + S, y + S)


def jpeg_with_gps(img_bgr: np.ndarray, orientation: int = 1) -> bytes:
    pil = Image.fromarray(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB))
    exif = Image.Exif()
    exif[0x010F] = "FakePhoneCo"                 # Make
    exif[0x0110] = "SYN-1"                        # Model
    exif[0x0112] = orientation
    exif[0x0132] = "2026:12:06 10:00:00"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (12.0, 58.0, 12.34), "E", (77.0, 35.0, 56.78)    # synthetic coordinates
    buf = io.BytesIO()
    pil.save(buf, "JPEG", quality=90, exif=exif)
    return buf.getvalue()


def test_detector_chain_is_available():
    dets = P.available_detectors()
    assert any("haar-frontal" in d for d in dets) or "yunet" in dets, dets


def test_equipment_photo_is_clean():
    r = P.sanitize_image(str(MEDIA / "I2.jpg"))
    pg = r.privacy_guard
    assert set(pg) == {"status", "persons_detected", "redaction_applied", "exif_stripped", "regions", "detector"}
    assert pg["status"] == "CLEAN" and pg["persons_detected"] == 0 and pg["redaction_applied"] is False
    assert pg["regions"] == [] and pg["exif_stripped"] is True and pg["detector"] not in ("", "none")
    assert r.image is not None and r.clean_bytes and r.reject_reason is None
    # no false positives on any synthetic equipment/paper photo
    for f in sorted(MEDIA.glob("*.jpg"))[:30:3]:
        assert P.sanitize_image(f.read_bytes()).privacy_guard["status"] == "CLEAN", f.name


@pytest.mark.parametrize("S", [160, 260, 420])
def test_synthetic_face_is_redacted_irreversibly(S):
    img, (x1, y1, x2, y2) = with_face(S)
    r = P.sanitize_image(img)
    pg = r.privacy_guard
    assert pg["status"] == "REDACTED" and pg["redaction_applied"] is True and pg["persons_detected"] >= 1
    assert pg["exif_stripped"] is True and pg["detector"] != "none"
    # a returned region overlaps the face centre
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    assert any(rx <= cx <= rx + rw and ry <= cy <= ry + rh for rx, ry, rw, rh in pg["regions"]), pg["regions"]
    rx, ry, rw, rh = max(pg["regions"], key=lambda b: b[2] * b[3])
    before = cv2.cvtColor(img[ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY)
    after = cv2.cvtColor(r.image[ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY)
    lap = lambda a: cv2.Laplacian(a, cv2.CV_64F).var()  # noqa: E731
    assert lap(after) < 0.05 * lap(before)                 # detail destroyed
    # the stored bytes carry the redaction too (decode them and look again)
    stored = cv2.imdecode(np.frombuffer(r.clean_bytes, np.uint8), cv2.IMREAD_COLOR)
    st = cv2.cvtColor(stored[ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY)
    assert lap(st) < 0.05 * lap(before)
    # irreversible: the region holds no more than a coarse grid, so it equals its own 8x8 resample up to blur
    coarse = cv2.resize(cv2.resize(after, (8, 8), interpolation=cv2.INTER_AREA), (rw, rh), interpolation=cv2.INTER_CUBIC)
    assert np.abs(after.astype(float) - coarse.astype(float)).mean() < 12
    # pixels far from the region are untouched
    m = np.ones(img.shape[:2], bool)
    m[max(0, ry - 40):ry + rh + 40, max(0, rx - 40):rx + rw + 40] = False
    assert np.abs(img[m].astype(float) - r.image[m].astype(float)).max() == 0


def test_exif_gps_stripped_and_orientation_applied():
    base = cv2.resize(load("I2.jpg"), (800, 600))
    raw = jpeg_with_gps(base, orientation=6)
    src = Image.open(io.BytesIO(raw))
    assert src.getexif().get_ifd(0x8825) and src.getexif().get(0x010F) == "FakePhoneCo"      # the fixture really has GPS
    assert b"FakePhoneCo" in raw
    r = P.sanitize_image(raw)
    assert r.privacy_guard["exif_stripped"] is True and r.privacy_guard["status"] == "CLEAN"
    out = Image.open(io.BytesIO(r.clean_bytes))
    assert len(out.getexif()) == 0 and not out.getexif().get_ifd(0x8825)
    assert "exif" not in out.info and "icc_profile" not in out.info
    assert b"Exif" not in r.clean_bytes[:64] and b"FakePhoneCo" not in r.clean_bytes and b"SYN-1" not in r.clean_bytes
    assert out.size == (600, 800)                          # orientation 6 was applied before the metadata was dropped
    # same through a path, and through redaction
    img, _ = with_face(260)
    raw2 = jpeg_with_gps(img)
    r2 = P.sanitize_image(raw2)
    assert r2.privacy_guard["status"] == "REDACTED" and len(Image.open(io.BytesIO(r2.clean_bytes)).getexif()) == 0
    png = P.sanitize_image(raw, fmt="PNG")
    assert png.clean_bytes[:8] == b"\x89PNG\r\n\x1a\n" and b"FakePhoneCo" not in png.clean_bytes


def test_person_filling_frame_is_rejected():
    big = draw_face(900)                                    # portrait-style photo: the face is the picture
    img = cv2.resize(big, (1000, 1000))
    r = P.sanitize_image(img)
    pg = r.privacy_guard
    assert pg["status"] == "REJECTED" and pg["redaction_applied"] is False and pg["persons_detected"] >= 1
    assert r.image is None and r.clean_bytes is None and r.reject_reason == "PERSON_FILLS_FRAME"
    assert pg["regions"] and pg["exif_stripped"] is True


def test_injected_detector_paths():
    img = cv2.resize(load("I2.jpg"), (1000, 800))
    # one face covering ~40% of the frame -> REJECTED (region = face + 20% margin)
    r = P.sanitize_image(img, detector=lambda im: [((150, 100, 750, 600), "face")])
    assert r.privacy_guard["status"] == "REJECTED" and r.privacy_guard["detector"] == "custom"
    # two small boxes -> REDACTED, two regions; boxes in [x, y, w, h] form
    r = P.sanitize_image(img, detector=lambda im: [((100, 100, 200, 230), "face"), ((700, 500, 800, 640), "face")])
    pg = r.privacy_guard
    assert pg["status"] == "REDACTED" and pg["persons_detected"] == 2 and len(pg["regions"]) == 2
    assert all(len(b) == 4 and b[2] > 0 and b[3] > 0 for b in pg["regions"])
    # overlapping face + person box merge into one region
    r = P.sanitize_image(img, detector=lambda im: [((300, 150, 360, 220), "face"), ((250, 120, 420, 520), "person")])
    assert r.privacy_guard["persons_detected"] == 1 and r.faces == 1 and r.persons == 1
    # many people together cover > 50% -> REJECTED
    boxes = [((x, 50, x + 300, 750), "person") for x in (0, 330, 660)]
    r = P.sanitize_image(img, detector=lambda im: boxes)
    assert r.privacy_guard["status"] == "REJECTED" and r.reject_reason == "REDACTION_COVERS_FRAME"
    # contract Privacy model
    ok = P.sanitize_image(img, detector=lambda im: [((100, 100, 200, 230), "face")]).to_privacy()
    assert ok.redacted and ok.exif_stripped and ok.faces == 1 and ok.engine == "custom"


def test_no_detector_available_is_reported_not_hidden(monkeypatch):
    monkeypatch.setattr(P, "detect_people", lambda img, profile=True: ([], "none"))
    r = P.sanitize_image(load("I2.jpg"))
    assert r.privacy_guard["status"] == "CLEAN" and r.privacy_guard["detector"] == "none"


def test_undecodable_and_garbage_inputs_fail_closed():
    for bad in (b"not an image", None, np.zeros((0, 0, 3), np.uint8), np.zeros((10,), np.uint8), "no_such_file.jpg"):
        r = P.sanitize_image(bad)
        assert r.privacy_guard["status"] == "REJECTED" and r.image is None and r.clean_bytes is None
        assert r.reject_reason and set(r.privacy_guard) == {"status", "persons_detected", "redaction_applied",
                                                           "exif_stripped", "regions", "detector"}


def test_detector_error_fails_closed():
    def boom(im):
        raise RuntimeError("x")
    r = P.sanitize_image(load("I2.jpg"), detector=boom)
    assert r.privacy_guard["status"] == "REJECTED" and r.image is None


def test_legacy_guard_still_works_and_now_sees_faces():
    img, (x1, y1, x2, y2) = with_face(260)
    red, priv = P.guard(img)                                   # original API, default detectors
    assert priv.faces >= 1 and priv.redacted and priv.exif_stripped and red.shape == img.shape
    assert (red[y1 + 60:y2 - 60, x1 + 60:x2 - 60] != img[y1 + 60:y2 - 60, x1 + 60:x2 - 60]).any()
    clean, p2 = P.guard(load("I2.jpg"))
    assert p2.faces == 0 and not p2.redacted
    stub, p3 = P.guard(load("I2.jpg"), detect_persons=lambda im: [(10, 10, 200, 300)], detect_faces=lambda im: [])
    assert p3.persons == 1 and p3.engine == "custom"
    none, p4 = P.guard(None)
    assert none is None and p4.engine == "none"
