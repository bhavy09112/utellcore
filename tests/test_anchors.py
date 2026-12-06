"""Anchor decoding tests (siteproof.perception.anchors): QR + AprilTag, strict grammar, registry, conflicts, negatives,
hard conditions (skew / blur / small), rectification. Self-contained (codes are generated with OpenCV); the printed kit
and phone-photo statistics live in tests/test_physical_kit.py.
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

from siteproof.perception.anchors import (APRILTAG_REGISTRY, PAYLOAD_RE, Anchor, apriltag_id_for,  # noqa: E402
                                          decode_anchors, deskew_by_anchor, deskew_document)

MEDIA = ROOT / "data" / "helios" / "media"


# ------------------------------------------------------------------------------------------------ test fixtures
def qr_img(payload: str, px: int = 8, quiet: int = 4) -> np.ndarray:
    m = cv2.QRCodeEncoder.create().encode(payload)
    m = np.pad(m, quiet, constant_values=255)
    return cv2.cvtColor(cv2.resize(m, None, fx=px, fy=px, interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2BGR)


def tag_img(tag_id: int, px: int = 12) -> np.ndarray:
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    m = np.pad(cv2.aruco.generateImageMarker(d, tag_id, 8, borderBits=1), 1, constant_values=255)
    return cv2.cvtColor(cv2.resize(m, None, fx=px, fy=px, interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2BGR)


def scene(items, size=(900, 700), bg=140, seed=0):
    """Paste (image, (x, y)) items on a noisy mid-gray canvas."""
    rng = np.random.default_rng(seed)
    cv = np.full((size[1], size[0], 3), bg, np.float32) + rng.normal(0, 4, (size[1], size[0], 3))
    cv = np.clip(cv, 0, 255).astype(np.uint8)
    for im, (x, y) in items:
        cv[y:y + im.shape[0], x:x + im.shape[1]] = im
    return cv


def warp(img, src_to_dst_pts, size):
    h, w = img.shape[:2]
    M = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), np.float32(src_to_dst_pts))
    return cv2.warpPerspective(img, M, size, borderMode=cv2.BORDER_CONSTANT, borderValue=(140, 140, 140))


# ---------------------------------------------------------------------------------------------------- grammar
@pytest.mark.parametrize("p", ["ZONE:L3-PR-01", "ZONE:YARD-B2", "ZONE:GATE-NORTH", "TAG:SP-0042", "TAG:A1", "ZONE:" + "A" * 31])
def test_grammar_accepts(p):
    assert PAYLOAD_RE.fullmatch(p)


@pytest.mark.parametrize("p", ["ZONE:L3-PR-01\n", "zone:L3-PR-01", "ZONE:l3-pr-01", "ZONE:A", "ZONE:-AB", "ZONE:L3 PR 01", "TAG:",
                               "ZONE:" + "A" * 32, "LOC:L3-PR-01", " ZONE:L3-PR-01", "ZONE:L3-PR-01 ", "https://example.com/ZONE:A1",
                               "ZONE:L3_PR_01", "ZONE:L3-PR-01;DROP"])
def test_grammar_rejects(p):
    assert not PAYLOAD_RE.fullmatch(p)


def test_registry_is_consistent():
    assert len(set(APRILTAG_REGISTRY.values())) == len(APRILTAG_REGISTRY)
    for i, p in APRILTAG_REGISTRY.items():
        assert PAYLOAD_RE.fullmatch(p), p
        assert apriltag_id_for(p) == i
    assert APRILTAG_REGISTRY[0] == "ZONE:L3-PR-01" and APRILTAG_REGISTRY[100] == "TAG:SP-0001"
    assert apriltag_id_for("ZONE:NOPE-1") is None


# ---------------------------------------------------------------------------------------------------- decoding
def test_qr_zone_and_tag_fields():
    r = decode_anchors(scene([(qr_img("ZONE:L3-PR-01"), (100, 100))]))
    assert r.found and r.observed_zone == "L3-PR-01" and r.physical_tag_id is None and not r.conflict
    a = r.anchors[0]
    assert a.kind == "QR" and a.payload == "ZONE:L3-PR-01" and a.recognized and 0.5 < a.confidence <= 0.99
    assert len(a.corners) == 4 and all(len(c) == 2 for c in a.corners)
    x1, y1, x2, y2 = a.bbox
    pw = qr_img('ZONE:L3-PR-01').shape[1]
    assert 100 <= x1 < x2 <= 100 + pw and 100 <= y1 < y2 <= 100 + pw and x2 - x1 > 150     # located where it was pasted
    r = decode_anchors(scene([(qr_img("TAG:SP-0042"), (300, 200))]))
    assert r.physical_tag_id == "SP-0042" and r.observed_zone is None


def test_apriltag_registry_fallback():
    r = decode_anchors(scene([(tag_img(1), (200, 150))]))
    assert r.found and r.anchors[0].kind == "APRILTAG" and r.anchors[0].apriltag_id == 1
    assert r.anchors[0].payload == "ZONE:L4-PR-02" and r.observed_zone == "L4-PR-02"
    r = decode_anchors(scene([(tag_img(100), (200, 150))]))
    assert r.physical_tag_id == "SP-0001"


def test_unknown_apriltag_id_is_not_guessed():
    r = decode_anchors(scene([(tag_img(400), (200, 150))]))
    assert not r.found and len(r.anchors) == 1
    a = r.anchors[0]
    assert a.kind == "APRILTAG" and not a.recognized and a.payload is None and a.reason == "UNKNOWN_APRILTAG_ID"
    assert r.observed_zone is None and r.physical_tag_id is None and "UNRECOGNIZED_ANCHOR" in r.notes


@pytest.mark.parametrize("payload", ["HELLO WORLD", "https://example.com/x", "zone:l3-pr-01", "ZONE:A", "ZONE:L3-PR-01\nEXTRA",
                                     "LOC:L3-PR-01", "TAG:sp-0001"])
def test_bad_qr_payload_is_unrecognized_never_coerced(payload):
    r = decode_anchors(scene([(qr_img(payload), (150, 120))]))
    assert not r.found and r.observed_zone is None and r.physical_tag_id is None
    assert len(r.anchors) == 1 and not r.anchors[0].recognized and r.anchors[0].payload is None
    assert r.anchors[0].reason == "PAYLOAD_GRAMMAR" and r.anchors[0].raw      # visible for audit, but sanitised text only


def test_conflicting_zones():
    r = decode_anchors(scene([(qr_img("ZONE:L3-PR-01"), (30, 40)), (qr_img("ZONE:L4-PR-02"), (480, 380))]))
    assert r.conflict and r.observed_zone is None
    assert r.zone_candidates == ["L3-PR-01", "L4-PR-02"]
    assert sorted(a.payload for a in r.anchors) == ["ZONE:L3-PR-01", "ZONE:L4-PR-02"]
    assert r.conflict_detail == ["CONFLICTING_ZONES:L3-PR-01,L4-PR-02"]


def test_conflict_between_qr_and_apriltag():
    r = decode_anchors(scene([(qr_img("ZONE:L3-PR-01"), (30, 40)), (tag_img(1), (560, 420))]))   # tag id 1 = L4-PR-02
    assert r.conflict and r.observed_zone is None and {a.kind for a in r.anchors} == {"QR", "APRILTAG"}


def test_agreeing_qr_and_apriltag_corroborate():
    r = decode_anchors(scene([(qr_img("ZONE:YARD-B2"), (30, 40)), (tag_img(2), (560, 420))]))
    assert not r.conflict and r.observed_zone == "YARD-B2" and r.zone_support == 2


def test_zone_and_tag_together_and_two_tags_conflict():
    r = decode_anchors(scene([(qr_img("ZONE:L3-PR-01"), (30, 40)), (qr_img("TAG:SP-0003"), (480, 380))]))
    assert not r.conflict and r.observed_zone == "L3-PR-01" and r.physical_tag_id == "SP-0003"
    r = decode_anchors(scene([(qr_img("TAG:SP-0003"), (30, 40)), (qr_img("TAG:SP-0004"), (480, 380))]))
    assert r.conflict and r.physical_tag_id is None and r.tag_candidates == ["SP-0003", "SP-0004"]


def test_same_payload_twice_is_two_anchors_no_conflict():
    r = decode_anchors(scene([(qr_img("ZONE:L3-PR-01"), (30, 40)), (qr_img("ZONE:L3-PR-01"), (480, 380))]))
    assert not r.conflict and r.observed_zone == "L3-PR-01" and len(r.anchors) == 2


# ------------------------------------------------------------------------------------------------- hard cases
def test_perspective_skew_and_blur():
    code = qr_img("ZONE:L3-PR-01", px=10)
    h, w = code.shape[:2]
    ok = 0
    trials = 0
    for k, (dx, dy) in enumerate([(60, 0), (0, 70), (80, 40), (-60, 50)]):
        quad = [(80 + max(0, dx), 70 + max(0, dy)), (80 + w - max(0, -dx), 70), (80 + w - dx / 2, 70 + h - abs(dy) / 2),
                (80 + abs(dx) / 3, 70 + h)]
        img = warp(code, quad, (700, 560))
        for sigma in (0.0, 1.2):
            im = cv2.GaussianBlur(img, (0, 0), sigma) if sigma else img
            trials += 1
            ok += decode_anchors(im).observed_zone == "L3-PR-01"
    assert ok / trials >= 0.85, (ok, trials)


def test_small_qr_via_upscale():
    """A code only ~64 px wide in a 1600-px frame (2 px per module) still decodes (2x/3x retry)."""
    code = qr_img("ZONE:YARD-B2", px=2, quiet=2)
    r = decode_anchors(scene([(code, (700, 500))], size=(1600, 1200)))
    assert r.observed_zone == "YARD-B2", r.to_dict()


def test_small_apriltag():
    r = decode_anchors(scene([(tag_img(3, px=5), (700, 500))], size=(1600, 1200)))
    assert r.observed_zone == "GATE-NORTH"


def test_rotation_any_angle():
    code = qr_img("TAG:SP-0007", px=8)
    h, w = code.shape[:2]
    ok = 0
    for ang in range(0, 360, 30):
        M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
        big = cv2.warpAffine(code, M, (w, h), borderValue=(255, 255, 255))
        ok += decode_anchors(scene([(big, (200, 200))])).physical_tag_id == "SP-0007"
    assert ok >= 11


def test_multiple_anchors_all_reported():
    items = [(qr_img("ZONE:GATE-NORTH"), (20, 20)), (qr_img("TAG:SP-0009"), (460, 20)), (tag_img(3), (20, 400)),
             (tag_img(108), (500, 420))]
    r = decode_anchors(scene(items, size=(900, 700)))
    got = sorted((a.kind, a.payload) for a in r.anchors)
    assert got == sorted([("QR", "ZONE:GATE-NORTH"), ("QR", "TAG:SP-0009"), ("APRILTAG", "ZONE:GATE-NORTH"),
                          ("APRILTAG", "TAG:SP-0009")])
    assert not r.conflict


# ----------------------------------------------------------------------------------------------------- negatives
def test_noise_and_clutter_yield_nothing():
    for seed in range(3):
        rng = np.random.default_rng(seed)
        for img in (rng.integers(0, 256, (480, 640, 3), dtype=np.uint8),
                    np.clip(rng.normal(128, 40, (600, 800, 3)), 0, 255).astype(np.uint8),
                    (cv2.resize(rng.integers(0, 2, (24, 32), dtype=np.uint8) * 255, (640, 480),
                                interpolation=cv2.INTER_NEAREST)[:, :, None].repeat(3, 2))):
            r = decode_anchors(img)
            assert r.anchors == [] and not r.found and r.observed_zone is None and r.physical_tag_id is None


def test_real_photos_without_anchors():
    for name in ("I5.jpg", "G1_slip.jpg", "G2_cargo.jpg"):
        img = cv2.imread(str(MEDIA / name))
        assert img is not None
        r = decode_anchors(img)
        assert r.anchors == [], (name, r.to_dict())


def test_never_raises_on_garbage():
    for bad in (None, np.zeros((0, 0, 3), np.uint8), np.zeros((5,), np.uint8), np.zeros((3, 3, 3), np.uint8),
                np.full((200, 200, 3), 255, np.uint8), np.zeros((300, 300), np.uint16), "not an image", 42):
        r = decode_anchors(bad)
        assert r.anchors == [] and not r.found


def test_blank_and_grayscale_inputs():
    gray = cv2.cvtColor(scene([(qr_img("ZONE:L3-PR-01"), (100, 100))]), cv2.COLOR_BGR2GRAY)
    assert decode_anchors(gray).observed_zone == "L3-PR-01"
    bgra = cv2.cvtColor(scene([(qr_img("ZONE:L3-PR-01"), (100, 100))]), cv2.COLOR_BGR2BGRA)
    assert decode_anchors(bgra).observed_zone == "L3-PR-01"


def test_undecodable_qr_reported_as_not_found():
    """A QR smeared beyond readability: nothing is returned, and no payload is invented."""
    img = cv2.GaussianBlur(scene([(qr_img("ZONE:L3-PR-01", px=3), (100, 100))]), (0, 0), 6)
    r = decode_anchors(img)
    assert r.observed_zone is None and not r.found


def test_result_is_json_serialisable():
    r = decode_anchors(scene([(qr_img("ZONE:L3-PR-01"), (100, 100)), (tag_img(400), (500, 400))]))
    d = json.loads(json.dumps(r.to_dict()))
    assert d["observed_zone"] == "L3-PR-01" and d["found"] is True and len(d["anchors"]) == 2


# ---------------------------------------------------------------------------------------------- rectification
def test_deskew_by_anchor_roundtrip():
    code = qr_img("ZONE:L3-PR-01", px=10)
    h, w = code.shape[:2]
    img = warp(code, [(120, 80), (420, 120), (400, 440), (90, 380)], (640, 520))
    r = decode_anchors(img)
    a = r.anchors[0]
    assert isinstance(a, Anchor)
    out = deskew_by_anchor(img, a, 300)
    assert out.shape == (300, 300, 3)
    assert decode_anchors(out).observed_zone == "ZONE:L3-PR-01".split(":")[1]
    assert 80 < out.mean() < 200                      # a real QR raster, not a blank/degenerate warp
    wide = deskew_by_anchor(img, a, (400, 300), context=0.5)      # anchor + surroundings
    assert wide.shape == (300, 400, 3)
    with pytest.raises(ValueError):
        deskew_by_anchor(img, [[0, 0], [1, 1]], 100)


def _paper_scene(angle_pts, size=(1000, 800)):
    page = np.full((1200, 850, 3), 238, np.uint8)
    for i in range(14):
        cv2.putText(page, f"LINE {i} SKU HT-AC300-415V50 QTY 1 EA", (60, 110 + i * 70), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                    (30, 30, 30), 2, cv2.LINE_AA)
    bg = np.full((size[1], size[0], 3), (60, 90, 70), np.uint8)
    h, w = page.shape[:2]
    M = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), np.float32(angle_pts))
    warped = cv2.warpPerspective(page, M, size)
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), M, size)
    return np.where(mask[:, :, None] > 0, warped, bg)


def test_deskew_document_applies_on_a_photographed_page():
    img = _paper_scene([(250, 50), (700, 90), (670, 760), (200, 720)])
    d = deskew_document(img)
    assert d.applied and d.reason == "OK" and d.quad is not None
    h, w = d.image.shape[:2]
    assert 0.55 < w / h < 0.85, (w, h)          # portrait sheet (the warped quad is about 0.68)
    assert d.image.shape != img.shape


def test_deskew_document_safe_fallback():
    rng = np.random.default_rng(0)
    for img in (rng.integers(0, 256, (400, 500, 3), dtype=np.uint8), np.full((300, 300, 3), 128, np.uint8),
                np.zeros((50, 50, 3), np.uint8)):
        d = deskew_document(img)
        assert not d.applied and d.image is img and d.quad is None and d.reason != "OK"
    d = deskew_document(None)
    assert not d.applied and d.image is None
