"""Milestone 2 integration: pre-OCR intake (privacy -> quality -> anchors), typed evidence bundles with bursts, zone
anchors, gate-tag binding / cross-verification, guided retakes. Images are generated here (PIL/cv2 + the kit's code
renderers); perception is stubbed where the point is engine logic, and real OCR runs only for the I6 glare retake."""
from __future__ import annotations

import asyncio
import pathlib

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from siteproof.engine import Engine
from siteproof.perception.types import CargoObs, Label, PreparedImage, Privacy, Quality, Read, SlipLine, SlipObs
from tests.test_anchors import qr_img, tag_img
from tests.test_engine_logic import R, good
from tests.test_quality_privacy import draw_face

ROOT = pathlib.Path(__file__).resolve().parents[1]
MEDIA = ROOT / "data" / "helios" / "media"
APRIL = {"ZONE:L3-PR-01": 0, "ZONE:L4-PR-02": 1, "TAG:SP-0003": 102, "TAG:SP-0004": 103}


# ------------------------------------------------------------------------------------------------ image fixtures
def _font(size):
    for f in ("C:/Windows/Fonts/arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


def site_photo(path, *, placard_text=None, zone_code=None, tag=None, size=(1600, 1200), seed=0) -> str:
    """Mid-grey 'site' frame: optional yellow placard with printed zone text, optional zone QR+AprilTag panel,
    optional gate-tag sticker (QR + AprilTag). Everything planted here is the ground truth of the test."""
    rng = np.random.default_rng(seed)
    a = np.clip(np.full((size[1], size[0], 3), 135.0) + rng.normal(0, 5, (size[1], size[0], 3)), 0, 255).astype(np.uint8)
    im = Image.fromarray(a)
    d = ImageDraw.Draw(im)
    if placard_text:
        d.rectangle([80, 60, 780, 310], fill=(30, 200, 246), outline=(15, 15, 15), width=8)
        d.text((130, 100), placard_text, font=_font(110), fill=(15, 15, 15))
    a = np.asarray(im).copy()
    if zone_code:
        q = qr_img(zone_code, px=7)
        a[60:60 + q.shape[0], 820:820 + q.shape[1]] = q
        t = tag_img(APRIL[zone_code], px=12)
        a[60:60 + t.shape[0], 1100:1100 + t.shape[1]] = t
    if tag:
        q = qr_img(tag, px=7)
        a[700:700 + q.shape[0], 1150:1150 + q.shape[1]] = q
        t = tag_img(APRIL[tag], px=12)
        a[700:700 + t.shape[0], 1400 - 20:1400 - 20 + t.shape[1]] = t
    cv2.imwrite(str(path), a)
    return str(path)


def fake_slip(po, lines):
    q = Quality(ok=True, blur=300, width=1600, height=1200)
    sl = [SlipLine(slip_line=n, sku=R(sku), qty=R(str(qty)), uom="EA", serials=list(ser), description="") for n, sku, qty, ser in lines]
    return SlipObs(image_id="s.jpg", quality=q, privacy=Privacy(), po_number=R(po), slip_no=R("DN-1"), vendor=R("V"), date=R("2026-12-07"), lines=sl)


def fake_cargo(labels):
    labs = [Label(po=R(po), po_line=R(str(ln)), sku=R(sku), serial=R(ser) if ser else Read(), crate_no=1, crate_of=1, gross_wt_kg=Read(), approval_tag=Read())
            for po, ln, sku, ser in labels]
    return CargoObs(image_id="c.jpg", quality=Quality(ok=True, blur=300, width=1600, height=1200), privacy=Privacy(), labels=labs, zone_marker=Read())


class Stub:
    """Perception stub: records what it was handed (to prove intake ran first) and returns canned observations."""
    def __init__(self):
        self.obs, self.seen = {}, []

    def __call__(self, kind):
        def f(data):
            self.seen.append((kind, data))
            return self.obs[kind]
        return f


@pytest.fixture()
def stub_engine(tmp_path):
    st = Stub()
    eng = Engine(db_path=str(tmp_path / "e.db"), perceive={k: st(k) for k in ("plate", "slip", "cargo")})
    return eng, st


def cat(r, c):
    return next(x for x in r.checks if x.category == c)


UPS3 = dict(model="VP-UPS1200", serial="VU12-A0419", tag="UPS03", zone="L2-UPS-01")
UPS4 = dict(model="VP-UPS1200", serial="VU12-A0420", tag="UPS04", zone="L2-UPS-01")


# ------------------------------------------------------------------------------------------------ back-compat
def test_single_image_back_compat_reports_intake(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good()
    img = site_photo(tmp_path / "plain.jpg")
    r = eng.check_install(img, device_id="DEV-SYN-01")                   # old positional call shape
    assert r.verdict == "PROCEED"
    assert r.privacy_guard.status == "CLEAN" and r.privacy_guard.exif_stripped and not r.privacy_guard.unredacted_persisted
    ev = r.evidence_summary[0]
    assert ev.role == "nameplate_closeup" and ev.image_id == "plain.jpg" and ev.ocr_run and ev.quality.width == 1600
    assert isinstance(st.seen[0][1], PreparedImage)                        # OCR got the guarded working copy, not the path
    assert r.guided_retake is None and r.citation_integrity == "ALL_VERIFIED"


def test_evidence_item_validation(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good()
    with pytest.raises(Exception):
        eng.check_install(evidence=[{"type": "selfie", "images": ["x.jpg"]}])
    with pytest.raises(ValueError):
        eng.check_install()
    with pytest.raises(ValueError):
        eng.check_delivery(evidence=[{"type": "cargo_wide", "images": [site_photo(tmp_path / "c.jpg")]}])


# ------------------------------------------------------------------------------------------------ burst
def test_burst_picks_the_sharp_frame(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good()
    sharp = cv2.imread(str(MEDIA / "I2.jpg"))
    cv2.imwrite(str(tmp_path / "decoy_blur.jpg"), cv2.GaussianBlur(sharp, (0, 0), 4.0))
    cv2.imwrite(str(tmp_path / "sharp.jpg"), sharp)
    r = eng.check_install(evidence=[{"type": "nameplate_closeup", "images": [str(tmp_path / "decoy_blur.jpg"), str(tmp_path / "sharp.jpg")]}])
    ev = r.evidence_summary[0]
    assert ev.frames_received == 2 and ev.selected_frame == 1 and ev.image_id == "sharp.jpg"
    assert "sharpest" in ev.selection_reason and "BLUR" in ev.frames[0].reason_codes and "not selected" in ev.frames[0].why
    assert st.seen[0][1].source_id == "sharp.jpg"


# ------------------------------------------------------------------------------------------------ zone anchors
def test_zone_anchor_gives_grade_a_location_with_verified_citation(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(zone=None)                    # no placard read by OCR: the anchor alone places the unit
    img = site_photo(tmp_path / "anchor.jpg", zone_code="ZONE:L3-PR-01")
    r = eng.check_install(img)
    loc = cat(r, "LOCATION")
    assert r.verdict == "PROCEED" and loc.status == "PASS" and loc.evidence_grade == "A"
    an = [c for c in loc.citations if c.source_type == "ANCHOR"]
    assert an and an[0].verified and an[0].id == "anchor.jpg" and "ZONE:L3-PR-01" in an[0].ref
    assert r.evidence_summary[0].anchors.zone_in_records == "L3-PR-01"


def test_zone_anchor_conflicting_with_printed_placard_is_human_review(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(zone="L3-PR-01")              # the printed text (as OCR reads it) says L3-PR-01
    img = site_photo(tmp_path / "lie.jpg", placard_text="L3-PR-01", zone_code="ZONE:L4-PR-02")   # ...the code says L4-PR-02
    r = eng.check_install(img)
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and cat(r, "LOCATION").status == "UNKNOWN"
    assert r.guided_retake.reason_code == "ZONE_ANCHOR_CONFLICT" and r.guided_retake.needed_shot == "zone_placard"
    assert r.next_best_observations[0].request == r.guided_retake.worker_instruction


def test_anchor_vs_reported_zone_disagreement(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(zone=None)
    r = eng.check_install(site_photo(tmp_path / "a.jpg", zone_code="ZONE:L3-PR-01"), zone_id="L4-PR-02")
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and cat(r, "LOCATION").status == "UNKNOWN"


def test_missing_zone_anchor_and_placard_asks_for_placard(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(zone=None)
    r = eng.check_install(site_photo(tmp_path / "none.jpg"))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.guided_retake.reason_code == "ZONE_ANCHOR_MISSING"
    assert "placard" in r.guided_retake.worker_instruction


def test_placard_shot_in_bundle_places_a_plate_only_closeup(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(zone=None)
    r = eng.check_install(evidence=[{"type": "nameplate_closeup", "images": [site_photo(tmp_path / "plate.jpg")]},
                                    {"type": "zone_placard", "images": [site_photo(tmp_path / "placard.jpg", zone_code="ZONE:L3-PR-01", seed=3)]}])
    assert r.verdict == "PROCEED" and cat(r, "LOCATION").evidence_grade == "A"
    assert [e.role for e in r.evidence_summary] == ["nameplate_closeup", "zone_placard"]
    assert "LOCATION:anchor" in r.evidence_summary[1].used_for


def test_forged_anchor_citation_is_removed_by_the_gate(stub_engine):
    from siteproof.schemas import Citation
    eng, _ = stub_engine
    c = Citation(source_type="ANCHOR", id="x.jpg", ref="ZONE:L3-PR-01 QR bbox [1, 1, 50, 50]")
    assert not eng.store.verify_citation(c, {"images": {"x.jpg": (100, 100)}, "anchors": {"x.jpg": []}})
    assert eng.store.verify_citation(c, {"images": {"x.jpg": (100, 100)}, "anchors": {"x.jpg": [("ZONE:L3-PR-01", [1, 1, 50, 50])]}})


# ------------------------------------------------------------------------------------------------ gate tags
def _deliver_ups3(eng, st, tmp_path, tag="TAG:SP-0003", name="cargo.jpg", line_serial="VU12-A0419", commit=True):
    st.obs["slip"] = fake_slip("PO-2026-0830", [(1, "VP-UPS1200-415V50", 1, [line_serial])])
    st.obs["cargo"] = fake_cargo([("PO-2026-0830", 1, "VP-UPS1200-415V50", line_serial)])
    return eng.check_delivery(site_photo(tmp_path / "slip.jpg", seed=1), [site_photo(tmp_path / name, tag=tag, seed=2)], driver_id="DRV-SYN-01", commit=commit)


def test_gate_tag_bind_then_install_match_adds_no_failure(stub_engine, tmp_path):
    eng, st = stub_engine
    d = _deliver_ups3(eng, st, tmp_path)
    assert d.verdict == "PROCEED" and d.tag_bindings[0]["status"] == "BOUND"
    b = d.tag_bindings[0]
    assert (b["po_id"], b["po_line"], b["asset_tag"], b["serial"]) == ("PO-2026-0830", 1, "UPS-03", "VU12-A0419")
    gc = cat(d, "GATE_TAG")
    assert gc.status == "PASS" and any(c.source_type == "TAG_BINDING" and c.verified for c in gc.citations)
    assert eng.ledger.verify_chain()
    st.obs["plate"] = good(**UPS3)
    r = eng.check_install(site_photo(tmp_path / "inst.jpg", tag="TAG:SP-0003", seed=4))
    assert r.verdict == "PROCEED" and cat(r, "GATE_TAG").status == "PASS" and r.gate_tag["status"] == "CONSISTENT"
    assert not [c for c in r.checks if c.status == "FAIL"]


def test_tag_plate_mismatch_is_hold_citing_binding_and_plate(stub_engine, tmp_path):
    eng, st = stub_engine
    _deliver_ups3(eng, st, tmp_path)
    st.obs["plate"] = good(**UPS4)                         # plate says UPS-04, the tag was bound to UPS-03
    r = eng.check_install(site_photo(tmp_path / "inst.jpg", tag="TAG:SP-0003", seed=4))
    gc = cat(r, "GATE_TAG")
    assert r.verdict == "HOLD" and gc.status == "FAIL" and r.confidence.handoff_reason == "TAG_NAMEPLATE_MISMATCH"
    kinds = {c.source_type for c in gc.citations}
    assert {"TAG_BINDING", "ANCHOR", "SITE_PHOTO"} <= kinds and all(c.verified for c in gc.citations)
    assert r.citation_integrity == "ALL_VERIFIED"


def test_unbound_tag_is_never_a_pass(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(**UPS3)
    r = eng.check_install(site_photo(tmp_path / "inst.jpg", tag="TAG:SP-0004", seed=4))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and cat(r, "GATE_TAG").status == "UNKNOWN" and r.confidence.handoff_reason == "UNBOUND_TAG"


def test_no_tag_visible_is_not_a_failure(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good(**UPS3)
    r = eng.check_install(site_photo(tmp_path / "inst.jpg", seed=4))
    assert r.verdict == "PROCEED" and not [c for c in r.checks if c.category == "GATE_TAG"] and r.gate_tag is None


def test_duplicate_tag_binding_holds_the_second_delivery_and_survives_restart(tmp_path):
    st = Stub()
    db = str(tmp_path / "persist.db")
    eng = Engine(db_path=db, perceive={k: st(k) for k in ("plate", "slip", "cargo")})
    assert _deliver_ups3(eng, st, tmp_path, commit=False).tag_bindings[0]["status"] == "BOUND"   # dry run still binds (custody fact)
    eng2 = Engine(db_path=db, perceive={k: st(k) for k in ("plate", "slip", "cargo")})      # restart: state is in SQLite
    assert eng2.ledger.tag_binding("SP-0003")["asset_tag"] == "UPS-03"
    d = _deliver_ups3(eng2, st, tmp_path, name="cargo2.jpg", line_serial="VU12-A0420")        # same sticker on another unit
    assert d.verdict == "HOLD" and "DUPLICATE_TAG_BINDING" in d.confidence.handoff_reason
    assert d.tag_bindings[0]["status"] == "CONFLICT" and cat(d, "GATE_TAG").status == "FAIL"
    assert eng2.ledger.tag_binding("SP-0003")["asset_tag"] == "UPS-03" and eng2.ledger.verify_chain()
    again = _deliver_ups3(eng2, st, tmp_path, name="cargo3.jpg", commit=False)                 # re-read on the same crate
    assert again.tag_bindings[0]["status"] == "ALREADY_BOUND"


def test_ambiguous_tag_is_not_bound(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["slip"] = fake_slip("PO-2026-0855", [(1, "LW-BUS-800A-3M", 60, []), (2, "LW-BUS-EF-800", 2, [])])
    st.obs["cargo"] = fake_cargo([("PO-2026-0855", 1, "LW-BUS-800A-3M", None), ("PO-2026-0855", 2, "LW-BUS-EF-800", None)])
    d = eng.check_delivery(site_photo(tmp_path / "s.jpg", seed=1), [site_photo(tmp_path / "c.jpg", tag="TAG:SP-0003", seed=2)],
                           manual_counts={"1": 60, "2": 2}, driver_id="DRV-SYN-01")
    assert d.tag_bindings[0]["status"] == "NOT_BOUND_AMBIGUOUS" and eng.ledger.tag_binding("SP-0003") is None
    assert d.verdict == "NEEDS_HUMAN_REVIEW" and d.guided_retake.reason_code == "TAG_BINDING_AMBIGUOUS"


# ------------------------------------------------------------------------------------------------ privacy
def test_face_is_redacted_before_ocr_and_ocr_still_runs(stub_engine, tmp_path):
    eng, st = stub_engine
    st.obs["plate"] = good()
    base = cv2.resize(cv2.imread(str(MEDIA / "I2.jpg")), (1600, 1200))
    S, x, y = 260, 1250, 850
    base[y:y + S, x:x + S] = draw_face(S)                  # procedural synthetic face (no real person)
    p = tmp_path / "face.jpg"
    cv2.imwrite(str(p), base)
    r = eng.check_install(str(p))
    assert r.privacy_guard.status == "REDACTED" and r.privacy_guard.redaction_applied and r.privacy.redaction_applied
    assert r.verdict == "PROCEED" and r.evidence_summary[0].ocr_run
    seen = st.seen[0][1]
    assert isinstance(seen, PreparedImage) and seen.privacy.redacted
    face_in, face_out = base[y:y + S, x:x + S], seen.bgr[y:y + S, x:x + S]
    assert np.abs(face_in.astype(float) - face_out.astype(float)).mean() > 5      # OCR only ever saw the redacted region
    assert np.array_equal(base[:600, :900], seen.bgr[:600, :900]) or np.abs(base[:600, :900].astype(int) - seen.bgr[:600, :900]).mean() < 3   # far away: untouched (JPEG only)


def test_person_filling_frame_is_rejected_without_ocr(stub_engine, tmp_path):
    eng, st = stub_engine
    p = tmp_path / "portrait.jpg"
    cv2.imwrite(str(p), cv2.resize(draw_face(900), (1000, 1000)))
    r = eng.check_install(str(p), device_id="DEV-SYN-01")
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.confidence.handoff_reason == "PRIVACY_REJECTED"
    assert r.privacy_guard.status == "REJECTED" and not st.seen                       # no OCR on a rejected image
    assert r.guided_retake.reason_code == "PRIVACY_REJECTED" and r.evidence_summary[0].ocr_run is False
    assert r.handoff_id


# ------------------------------------------------------------------------------------------------ guided retake (real OCR)
def test_i6_glare_emits_guided_retake_on_the_serial(tmp_path):
    eng = Engine(db_path=str(tmp_path / "i6.db"))
    r = eng.check_install("I6.jpg")
    assert r.verdict == "NEEDS_HUMAN_REVIEW"
    g = r.guided_retake
    assert g.reason_code == "GLARE_ON_SERIAL" and g.needed_shot == "nameplate_closeup" and g.image_id == "I6.jpg"
    q = r.evidence_summary[0].quality
    gx1, gy1, gx2, gy2 = q.glare_bbox
    tx1, ty1, tx2, ty2 = g.target_bbox
    assert tx1 <= gx1 and ty1 <= gy1 and tx2 >= gx2 and ty2 >= gy2                      # target covers the glare blob
    assert "GLARE" in q.reason_codes and r.next_best_observations[0].request == g.worker_instruction


# ------------------------------------------------------------------------------------------------ MCP surface
def test_mcp_input_schema_has_evidence_and_bundle_call_works(tmp_path):
    from mcp.client.client import Client
    from siteproof.server import build
    st = Stub()
    st.obs["plate"] = good(zone=None)
    eng = Engine(db_path=str(tmp_path / "m.db"), perceive={"plate": st("plate")})
    mcp = build(eng)
    placard = site_photo(tmp_path / "pl.jpg", zone_code="ZONE:L3-PR-01")
    plate = site_photo(tmp_path / "np.jpg", seed=2)

    async def go():
        async with Client(mcp) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            for name in ("check_install", "check_delivery"):
                schema = getattr(tools[name], "input_schema", None) or getattr(tools[name], "inputSchema", None)
                assert "evidence" in schema["properties"], name
                assert "nameplate_closeup" in str(schema)
                out = getattr(tools[name], "output_schema", None) or getattr(tools[name], "outputSchema", None)
                assert "guided_retake" in str(out) and "privacy_guard" in str(out)
            res = await c.call_tool("check_install", {"evidence": [{"type": "nameplate_closeup", "images": [plate]}, {"type": "zone_placard", "images": [placard]}]})
            d = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
            assert d["verdict"] == "PROCEED" and d["privacy_guard"]["status"] == "CLEAN" and len(d["evidence_summary"]) == 2

    asyncio.run(go())
