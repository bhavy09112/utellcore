"""Perception tests.

1. Dataset evaluation: runs perceive_* on every image in data/helios/media/manifest.json and compares each field with
   the manifest truth (exact match after upper-casing and whitespace collapse). Prints a per-field table + latency.
   Targets: >=90% exact on non-degraded fields; degraded fields (manifest `unreadable_fields`) must NOT come back as a
   confident, engine-agreeing read.
2. Unit tests: confusable_key, fusion rules, privacy redaction with a stubbed detector, blind VLM prompt with a fake
   client, never-raise on garbage input, single-engine confidence cap.

Run the evaluation table alone:  uv run python tests/test_perception.py
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import statistics
import sys
import time

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from siteproof.perception import (confusable_key, ocr_engines_available, perceive_cargo, perceive_plate,  # noqa: E402
                                  perceive_slip)
from siteproof.perception.fuse import fuse  # noqa: E402

MEDIA = ROOT / "data" / "helios" / "media"
CONFIDENT = 0.6
PLATE_KEYS = ["manufacturer", "tag", "model", "serial", "voltage_v", "phases", "freq_hz", "capacity", "weight_kg",
              "zone_marker", "approval_tag"]


def canon(v):
    if v is None:
        return None
    v = re.sub(r"\s+", " ", str(v)).strip().upper()
    return v or None


def score(rows, kind, scen, field, rd_value, rd, truth, degraded):
    """Append one comparison row."""
    tv, pv = canon(truth), canon(rd_value)
    ok = tv == pv
    confident = bool(rd is not None and rd.agree and rd.conf >= CONFIDENT)
    rows.append(dict(kind=kind, scenario=scen, field=field, truth=tv, pred=pv, ok=ok, degraded=degraded,
                     agree=None if rd is None else rd.agree, conf=None if rd is None else rd.conf,
                     confident=confident, engines=None if rd is None else rd.engines))


def match_labels(pred_labels, truth_labels):
    """Pair predicted labels with truth labels by maximum field overlap (greedy)."""
    pairs, used = [], set()
    for t in truth_labels:
        best, bi = -1, None
        for j, L in enumerate(pred_labels):
            if j in used:
                continue
            s = sum([canon(L.sku.value) == canon(t["sku"]), canon(L.serial.value) == canon(t["serial"]),
                     (L.crate_no, L.crate_of) == (t["crate_no"], t["crate_of"]), canon(L.po_line.value) == canon(t["po_line"])])
            if s > best:
                best, bi = s, j
        if bi is not None:
            used.add(bi)
        pairs.append((t, pred_labels[bi] if bi is not None else None))
    return pairs, len(pred_labels) - len(used)


def evaluate(verbose=True):
    manifest = json.loads((MEDIA / "manifest.json").read_text(encoding="utf-8"))
    rows, lat = [], {"plate": [], "slip": [], "cargo": []}
    extra_labels = 0
    for m in manifest:
        path = MEDIA / m["file"]
        kind, scen, truth = m["kind"], m["scenario_id"], m["truth"]
        unread = set(m.get("unreadable_fields", []))
        all_bad = "*" in unread
        t0 = time.perf_counter()
        if kind in ("plate", "scene"):
            obs = perceive_plate(str(path))
            lat["plate"].append((time.perf_counter() - t0) * 1000)
            for k in PLATE_KEYS:
                rd = obs.fields[k]
                score(rows, "plate", scen, k, rd.value, rd, truth.get(k), all_bad or k in unread)
        elif kind == "slip":
            obs = perceive_slip(str(path))
            lat["slip"].append((time.perf_counter() - t0) * 1000)
            for k in ("vendor", "slip_no", "date", "po_number"):
                rd = getattr(obs, k)
                score(rows, "slip", scen, k, rd.value, rd, truth[k], all_bad)
            for n, tl in enumerate(truth["lines"]):
                pl = obs.lines[n] if n < len(obs.lines) else None
                score(rows, "slip", scen, "line.slip_line", None if pl is None else (str(pl.slip_line) if pl.slip_line >= 0 else None),
                      None if pl is None else pl.line_read, str(tl["slip_line"]), all_bad)
                score(rows, "slip", scen, "line.sku", None if pl is None else pl.sku.value, None if pl is None else pl.sku,
                      tl["sku"], all_bad)
                score(rows, "slip", scen, "line.qty", None if pl is None else pl.qty.value, None if pl is None else pl.qty,
                      str(tl["qty"]), all_bad)
                score(rows, "slip", scen, "line.uom", None if pl is None else pl.uom, None, tl["uom"], all_bad)
                score(rows, "slip", scen, "line.serials", None if pl is None else (", ".join(pl.serials) or None),
                      None if pl is None or not pl.serials_read else min(pl.serials_read, key=lambda r: r.conf),
                      ", ".join(tl["serials"]) or None, all_bad)
        elif kind == "cargo":
            obs = perceive_cargo(str(path))
            lat["cargo"].append((time.perf_counter() - t0) * 1000)
            pairs, extra = match_labels(obs.labels, truth["labels"])
            extra_labels += extra
            for t, L in pairs:
                for k in ("po", "po_line", "sku", "serial", "gross_wt_kg", "approval_tag"):
                    rd = None if L is None else getattr(L, k)
                    score(rows, "cargo", scen, f"label.{k}", None if rd is None else rd.value, rd, t[k], all_bad)
                crate_t = f"{t['crate_no']}/{t['crate_of']}"
                score(rows, "cargo", scen, "label.crate", None if L is None or L.crate is None else L.crate.value,
                      None if L is None else L.crate, crate_t, all_bad)
            score(rows, "cargo", scen, "zone_marker", obs.zone_marker.value, obs.zone_marker, truth.get("zone_marker"), all_bad)
    if verbose:
        print_report(rows, lat, extra_labels)
    return rows, lat, extra_labels


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def print_report(rows, lat, extra_labels):
    clean = [r for r in rows if not r["degraded"]]
    fields = []
    for r in clean:
        key = (r["kind"], r["field"])
        if key not in fields:
            fields.append(key)
    print("\n=== Per-field exact match (non-degraded fields) ===")
    print(f"{'kind':6} {'field':18} {'exact':>9} {'agree':>7} {'conf_wrong':>10}")
    for kind, f in fields:
        rs = [r for r in clean if r["kind"] == kind and r["field"] == f]
        ok = sum(r["ok"] for r in rs)
        ag = sum(1 for r in rs if r["agree"])
        cw = sum(1 for r in rs if r["confident"] and not r["ok"])
        print(f"{kind:6} {f:18} {ok:>4}/{len(rs):<4} {ag:>7} {cw:>10}")
    tot = sum(r["ok"] for r in clean)
    print(f"TOTAL non-degraded exact: {tot}/{len(clean)} = {tot / max(1, len(clean)):.1%}")
    cw = [r for r in clean if r["confident"] and not r["ok"]]
    print(f"Confident-but-wrong reads (agree & conf>={CONFIDENT}): {len(cw)}")
    for r in cw:
        print("   ", r["scenario"], r["field"], "truth", r["truth"], "pred", r["pred"], r["engines"])
    print("Misses:")
    for r in clean:
        if not r["ok"]:
            print(f"    {r['scenario']:9} {r['field']:16} truth={r['truth']!s:22} pred={r['pred']!s:22} agree={r['agree']} conf={r['conf']} engines={r['engines']}")
    deg = [r for r in rows if r["degraded"]]
    print(f"\n=== Degraded fields (glare / heavy blur): {len(deg)} ===")
    print(f"  confident & agreeing (should be 0): {sum(r['confident'] for r in deg)}")
    print(f"  happened to match truth but flagged low-conf/disagree: {sum(r['ok'] and not r['confident'] for r in deg)}")
    print(f"Extra (unmatched) labels detected: {extra_labels}")
    print("\n=== Latency (ms, wall, this machine) ===")
    for k, v in lat.items():
        if v:
            print(f"  {k:6} n={len(v):2}  mean={statistics.mean(v):7.0f}  p95={pct(v, 95):7.0f}  max={max(v):7.0f}")


# ------------------------------------------------------------------------------------------------ pytest
@pytest.fixture(scope="module")
def evaluation():
    if not (MEDIA / "manifest.json").exists():
        pytest.skip("media not rendered: run scripts/make_images.py")
    return evaluate(verbose=True)


def test_exact_match_rate_non_degraded(evaluation):
    rows, _, _ = evaluation
    clean = [r for r in rows if not r["degraded"]]
    rate = sum(r["ok"] for r in clean) / len(clean)
    assert rate >= 0.90, f"exact-match {rate:.1%} < 90%"


def test_degraded_fields_are_not_confident(evaluation):
    rows, _, _ = evaluation
    deg = [r for r in rows if r["degraded"]]
    assert deg, "manifest should contain degraded fields (I6 serial, G6 slip)"
    bad = [r for r in deg if r["confident"]]
    assert not bad, f"degraded fields returned as confident reads: {bad}"


def test_confident_wrong_is_rare(evaluation):
    rows, _, _ = evaluation
    clean = [r for r in rows if not r["degraded"]]
    cw = [r for r in clean if r["confident"] and not r["ok"]]
    assert len(cw) <= max(1, int(0.02 * len(clean))), cw


def test_confusable_key():
    assert confusable_key("VU12-B8812") == confusable_key("VU12-88812")       # the twins collide by design
    assert confusable_key("4482Q9012") == confusable_key("448209012")
    assert confusable_key("s/n o.l") != ""
    assert confusable_key("L4 - CH04") == "14CH04"
    assert confusable_key("SZGB") == "5268"
    assert confusable_key(None) == ""


def test_fuse_rules():
    ran = ["rapidocr", "tesseract"]
    r = fuse({"rapidocr": {"crop": "4482Q9012", "conf": 0.9}, "tesseract": {"crop": "4482Q9012", "conf": 0.9}}, ran)
    assert r.agree and r.exact_agree and r.value == "4482Q9012" and r.conf > 0.8
    r = fuse({"rapidocr": {"crop": "4482Q9012", "conf": 0.9}, "tesseract": {"crop": "448209012", "conf": 0.9}}, ran)
    assert r.agree and not r.exact_agree and r.value == "4482Q9012" and r.conf < 0.8   # primary kept, not "repaired"
    r = fuse({"rapidocr": {"crop": "4482Q9012", "conf": 0.9}, "tesseract": {"crop": "4471K3307", "conf": 0.9}}, ran)
    assert not r.agree and r.conf < 0.4 and "engines_disagree" in r.notes
    r = fuse({"rapidocr": {"crop": None, "conf": 0}, "tesseract": {"crop": None, "conf": 0}}, ran)
    assert r.value is None and r.conf == 0
    r = fuse({"rapidocr": {"crop": "X1", "conf": 1.0}}, ["rapidocr"])
    assert not r.agree and not r.exact_agree and r.conf <= 0.80


def test_privacy_redaction_blurs_box():
    from siteproof.perception.privacy import guard
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (200, 300, 3), dtype=np.uint8)
    box = (50, 40, 150, 160)
    work, priv = guard(img, detect_persons=lambda im: [box], detect_faces=lambda im: [])
    assert priv.redacted and priv.persons == 1 and priv.faces == 0 and priv.exif_stripped
    x1, y1, x2, y2 = box
    before = float(np.var(img[y1:y2, x1:x2].astype(float)))
    after = float(np.var(work[y1:y2, x1:x2].astype(float)))
    assert after < before * 0.2                                   # region is blurred
    assert np.array_equal(work[:, 200:], img[:, 200:])           # outside untouched
    assert not np.array_equal(work, img) and img is not work     # original array not modified in place


def test_privacy_no_false_positive_on_renders():
    from siteproof.perception.privacy import guard, load_image
    for f in ("I1.jpg", "G1_slip.jpg", "G1_cargo.jpg"):
        p = MEDIA / f
        if p.exists():
            _, priv = guard(load_image(str(p)))
            assert not priv.redacted, f"false person/face detection on {f}: {priv}"


def test_vlm_blind_prompt_and_fake_client():
    from siteproof.perception import vlm
    prompt = vlm.build_prompt("plate")
    for leaked in ("4482Q9012", "HT-AC300", "L4-CH04", "PO-2026", "415"):
        assert leaked not in prompt
    assert vlm.parse_json_reply('noise {"serial": "ABC123", "model": null} tail', "plate")["serial"] == "ABC123"

    class Fake:
        def __init__(self):
            self.calls = []

        def read(self, image_jpeg, kind):
            self.calls.append((len(image_jpeg), kind))
            return {"serial": "DIFFERENT1", "model": None}

    fake = Fake()
    vlm.set_vlm_client(fake)
    try:
        obs = perceive_plate(str(MEDIA / "I2.jpg"))
    finally:
        vlm.set_vlm_client(None)
    assert fake.calls and fake.calls[0][1] == "plate"
    assert obs.fields["serial"].engines.get("vlm") == "DIFFERENT1"
    assert not obs.fields["serial"].agree                         # third reader disagreement is exposed


def test_never_raises_on_garbage():
    for fn in (perceive_plate, perceive_slip, perceive_cargo):
        obs = fn(b"not an image at all")
        assert obs.quality.ok is False
    blank = np.full((300, 400, 3), 128, np.uint8)
    import cv2
    ok, buf = cv2.imencode(".png", blank)
    obs = perceive_plate(buf.tobytes())
    assert all(r.value is None for r in obs.fields.values())


def test_single_engine_cap(monkeypatch):
    monkeypatch.setenv("SITEPROOF_NO_TESSERACT", "1")
    assert ocr_engines_available() == ["rapidocr"]
    obs = perceive_plate(str(MEDIA / "I2.jpg"))
    rd = obs.fields["model"]
    # one OCR engine installed: its full-frame and crop passes are exposed as two NAMED same-model readers, weaker than two engines
    assert set(rd.engines) == {"rapidocr_full", "rapidocr_crop"} and "same_model_two_passes" in rd.notes and rd.conf <= 0.85


if __name__ == "__main__":
    evaluate(verbose=True)
