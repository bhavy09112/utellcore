"""Hardening pass: a weak read (one engine, engines disagreeing, a vision reader contradicting OCR) must never confirm a
serial or produce PROCEED, and must not trigger a stop-work HOLD on its own either; dual-rated voltage plates; the slip
header geometric-pair hook. Synthetic data only: hand-built reads, the project's synthetic records, rendered slips."""
from __future__ import annotations

import json
import socket

import pytest
from PIL import Image, ImageDraw, ImageFont

from siteproof.install import _rating_set
from siteproof.perception import vlm as V
from siteproof.perception.fuse import merge_vlm
from siteproof.perception.types import Read
from siteproof.reads import level
from tests.test_engine_logic import R, cat, eng, good, run  # noqa: F401 - fixtures
from tests.test_vlm_gate import I2, patched, real_engine  # noqa: F401 - fixtures


def one(v, conf=0.9, bbox=(10, 10, 200, 60)):
    """A read that only ONE of the two installed engines produced (the other was silent)."""
    return Read(value=v, engines={"rapidocr": v, "tesseract": None}, conf=conf, bbox=list(bbox))


def pass2(v, conf=0.9):
    """One model, full-frame and crop passes agree (PASS2)."""
    return Read(value=v, engines={"rapidocr_crop": v, "rapidocr_full": v}, conf=conf, bbox=[10, 10, 200, 60])


# ================================================================================================ 1. DISAGREE serial
@pytest.mark.parametrize("serial", [
    R("4471K3301", e2="4471K3307", conf=0.95),     # primary unregistered, the dissenting engine reads the registered serial
    R("4471K3307", e2="4417K3307", conf=0.95),     # primary is the registered serial, the other engine disagrees
])
def test_disagreeing_serial_with_matching_tag_never_confirms_serial(eng, serial):
    assert level(serial) == "DISAGREE"
    r = run(eng, good(serial=serial))               # tag L3-CH03 matches, everything else clean
    assert r.resolution.status == "RESOLVED" and r.resolution.asset_tag == "CH-03"
    assert r.verdict != "PROCEED" and r.verdict == "NEEDS_HUMAN_REVIEW", r.summary
    fat = cat(r, "FAT_RELEASE")
    assert fat.status == "UNKNOWN" and fat.reason_code == "SERIAL_UNCONFIRMED"
    ev = eng.ledger.event(r.ledger_seq)                 # persisted observation must not claim a confirmed serial
    assert ev is not None and ev["kind"] == "ASSET_OBSERVED" and ev["payload"]["serial_confirmed"] is False


def test_single_engine_serial_plus_tag_still_confirms(eng):
    """The bridge-key branch is for single-engine reads (one reader saw it, nobody contradicted it): unchanged."""
    r = run(eng, good(serial=one("4471K3307", conf=0.95)))
    assert cat(r, "FAT_RELEASE").status == "PASS"


def test_vlm_contradicted_serial_with_tag_cannot_proceed_engine_level(eng):
    s = R("4471K3307", conf=0.70)
    assert merge_vlm(s, "mock", "4471K3399", []) == "contradicts" and level(s) == "DISAGREE"
    r = run(eng, good(serial=s))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and cat(r, "FAT_RELEASE").status == "UNKNOWN"


@pytest.fixture()
def vlm_mock_env(monkeypatch, tmp_path):
    for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "SITEPROOF_VLM", "SITEPROOF_VLM_MAX_CALLS_PER_RUN"):
        monkeypatch.delenv(k, raising=False)
    fx = tmp_path / "vlm_fixture.json"
    fx.write_text(json.dumps({"*": {"serial": "4471K3399"}}))         # contradicts both OCR engines
    monkeypatch.setenv("SITEPROOF_VLM_PROVIDER", "mock")
    monkeypatch.setenv("SITEPROOF_VLM_MOCK_FIXTURE", str(fx))
    V.set_reader(None), V.set_vlm_client(None), V.end_run()

    def boom(self, *a, **k):
        raise AssertionError("network touched in a test")
    monkeypatch.setattr(socket.socket, "connect", boom)
    yield
    V.set_reader(None), V.set_vlm_client(None), V.end_run()


def test_vlm_contradicted_serial_with_tag_cannot_proceed_end_to_end(patched, vlm_mock_env, tmp_path):
    """Env-selected mock reader; the tag line IS present (the case the old bridge-key branch let through)."""
    patched["serial"] = R("4471K3307", conf=0.70)       # engines agree, conf < 0.80 -> the gate escalates
    r = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01")
    assert r.telemetry.escalation_triggered and "vlm:mock" in r.telemetry.readers_used
    assert r.observed["serial"]["level"] == "DISAGREE"
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and cat(r, "FAT_RELEASE").status == "UNKNOWN"


# ================================================================================================ 2. single-engine SPEC
@pytest.mark.parametrize("field,read,line", [
    ("model", one("HT-AC2"), "MODEL"),             # truncated model read by one engine only
    ("v", one("480"), "VOLTS"),
    ("hz", one("60"), "HZ"),
])
def test_single_engine_spec_mismatch_is_insufficient_evidence_not_hold(eng, field, read, line):
    r = run(eng, good(**{field: read}))
    spec = cat(r, "SPEC")
    assert spec.status == "UNKNOWN" and spec.reason_code == "INSUFFICIENT_EVIDENCE"
    assert "Single-engine mismatch" in spec.explanation
    assert r.verdict == "NEEDS_HUMAN_REVIEW"
    rt = [g for g in r.guided_retakes if g.needed_shot == "nameplate_closeup" and "CHK-SPEC" in g.resolves]
    assert rt and line in rt[0].worker_instruction and "closer" in rt[0].worker_instruction and "glare" in rt[0].worker_instruction


@pytest.mark.parametrize("v", [R("480"), R("480", e2="48O"), pass2("480")])
def test_trustworthy_spec_mismatch_still_holds(eng, v):
    assert level(v) in ("EXACT2", "CONF2", "PASS2")
    r = run(eng, good(v=v))
    assert cat(r, "SPEC").status == "FAIL" and r.verdict == "HOLD"


def test_disagreeing_spec_read_is_never_pass_or_hold(eng):
    r = run(eng, good(v=R("480", e2="415")))
    assert cat(r, "SPEC").status == "UNKNOWN" and r.verdict == "NEEDS_HUMAN_REVIEW"


def test_single_engine_mismatch_does_not_mask_a_real_fail(eng):
    r = run(eng, good(v=R("480"), hz=one("60")))
    assert cat(r, "SPEC").status == "FAIL" and r.verdict == "HOLD"


# ================================================================================================ 3. dual-rated plates
def test_rating_set_parser():
    assert _rating_set("380/415") == {380, 415} and _rating_set("230 / 400 V") == {230, 400}
    assert _rating_set("415") == set() and _rating_set(None) == set() and _rating_set("3/50HZ") == set()


@pytest.mark.parametrize("v", [R("380/415"), one("380/415"), R("415/480")])
def test_dual_rated_plate_including_approved_voltage_passes_with_note(eng, v):
    r = run(eng, good(v=v))                         # CH-03 approved 415 V
    spec = cat(r, "SPEC")
    assert spec.status == "PASS"
    assert "dual-rated plate" in spec.explanation.lower() and "confirm the connection configuration on site" in spec.explanation
    assert any(c.item_id == "CL-DUAL-VOLTAGE" for c in r.human_checklist)
    assert r.verdict == "PROCEED"


def test_dual_rated_plate_without_approved_voltage_never_passes(eng):
    r = run(eng, good(v=R("230/400")))
    assert cat(r, "SPEC").status == "FAIL" and r.verdict == "HOLD"
    assert not any(c.item_id == "CL-DUAL-VOLTAGE" for c in r.human_checklist)
    r2 = run(eng, good(v=one("230/400")))
    assert cat(r2, "SPEC").status == "UNKNOWN" and r2.verdict == "NEEDS_HUMAN_REVIEW"


def test_single_voltage_plate_has_no_dual_checklist(eng):
    r = run(eng, good())
    assert r.verdict == "PROCEED" and not any(c.item_id == "CL-DUAL-VOLTAGE" for c in r.human_checklist)


# ================================================================================================ 4. slip header hook
def _font(px):
    for f in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, px)
        except OSError:
            pass
    pytest.skip("no TrueType font available for rendering")


SLIP = [(80, 60, "NORDAIR DELIVERY NOTE", 56), (80, 200, "ORDER NO.", 40), (80, 260, "PO-2026-0814", 44),
        (900, 200, "DATE: 2026-12-07", 40),
        (80, 420, "LINE", 34), (240, 420, "SKU", 34), (700, 420, "DESCRIPTION", 34), (1150, 420, "QTY", 34), (1300, 420, "UOM", 34),
        (80, 500, "1", 34), (240, 500, "HT-VIB-KIT-02", 34), (700, 500, "Vibration kit", 34), (1150, 500, "2", 34), (1300, 500, "EA", 34)]


def _render_slip(rows, path):
    im = Image.new("RGB", (1600, 1100), (250, 250, 248))
    d = ImageDraw.Draw(im)
    for x, y, t, px in rows:
        d.text((x, y), t, font=_font(px), fill=(20, 20, 20))
    im.save(path, quality=95)
    return str(path)


def test_slip_po_under_its_label_is_filled_from_geometric_pair(tmp_path):
    from siteproof.perception import perceive_slip
    s = perceive_slip(_render_slip(SLIP, tmp_path / "slip_po_below.jpg"))
    po = s.po_number
    assert po.value == "PO-2026-0814" and "header_pair_geometric" in po.notes and po.conf <= 0.765
    assert s.date.value == "2026-12-07" and "header_pair_geometric" not in s.date.notes     # strict parser's value
    assert s.slip_no.value is None                                                          # nothing invented


def test_slip_strict_header_value_always_wins_over_geometric_pair(tmp_path):
    from siteproof.perception import perceive_slip
    rows = SLIP + [(900, 300, "CUSTOMER PO: PO-2026-0830", 40)]
    s = perceive_slip(_render_slip(rows, tmp_path / "slip_strict.jpg"))
    assert s.po_number.value == "PO-2026-0830" and "header_pair_geometric" not in s.po_number.notes
