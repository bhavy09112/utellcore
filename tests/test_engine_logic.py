"""Engine logic against hand-built perception output (no OCR involved): proves the abstention / three-valued rules."""
from __future__ import annotations

import pytest

from siteproof.engine import Engine
from siteproof.perception.types import (CargoObs, Label, OcrLine, PlateObs, Privacy, Quality, Read, SlipLine, SlipObs, PLATE_FIELDS)
from siteproof.util import confusable_key, validate_synthetic_id


def R(v, e2=None, conf=0.95, bbox=None, engines=("rapidocr", "tesseract")):
    """A read where both engines agree exactly unless `e2` is given."""
    if v is None:
        return Read()
    vals = {engines[0]: v, engines[1]: v if e2 is None else e2}
    ex = vals[engines[0]] == vals[engines[1]]
    ag = confusable_key(vals[engines[0]]) == confusable_key(vals[engines[1]])
    return Read(value=v, engines=vals, agree=ag, exact_agree=ex, conf=conf, bbox=bbox or [10, 10, 200, 60])


def plate(**kw):
    f = {k: Read() for k in PLATE_FIELDS}
    f.update({k: v for k, v in kw.items()})
    return PlateObs(image_id="x.jpg", quality=Quality(ok=True, blur=300, width=1600, height=1200), privacy=Privacy(exif_stripped=True, engine="stub"), fields=f, engines_used=["rapidocr", "tesseract"])


def W(v):
    return v if isinstance(v, Read) else R(v)


def good(model="HT-AC250", serial="4471K3307", tag="L3-CH03", v="415", hz="50", zone="L3-PR-01", **extra):
    d = dict(model=W(model), serial=W(serial), tag=W(tag) if tag else Read(), voltage_v=W(v), freq_hz=W(hz), phases=R("3"), zone_marker=W(zone) if zone else Read())
    d.update(extra)
    return plate(**d)


@pytest.fixture()
def eng(tmp_path):
    holder = {}
    e = Engine(db_path=str(tmp_path / "t.db"), perceive={"plate": lambda data: holder["obs"]})
    e.holder = holder
    # a 1x1 png so load_image works
    from PIL import Image
    p = tmp_path / "x.png"
    Image.new("RGB", (1600, 1200)).save(p)
    e.img = str(p)
    return e


def run(eng, obs, **kw):
    eng.holder["obs"] = obs
    return eng.check_install(eng.img, device_id="DEV-SYN-01", **kw)


def cat(r, c):
    return next(x for x in r.checks if x.category == c)


def test_clean_pass(eng):
    r = run(eng, good())
    assert r.verdict == "PROCEED", r.summary
    assert all(c.status == "PASS" for c in r.checks)
    assert r.confidence.overall >= 0.85
    assert r.citation_integrity == "ALL_VERIFIED"


def test_wrong_room_and_fat_hold_is_hold_with_citations(eng):
    r = run(eng, good(model="HT-AC300", serial="4482Q9012", tag="L4-CH04", zone="L3-PR-01"))
    assert r.verdict == "HOLD"
    assert cat(r, "LOCATION").status == "FAIL" and cat(r, "FAT_RELEASE").status == "FAIL"
    types = {c.source_type for c in cat(r, "LOCATION").citations}
    assert {"DRAWING", "EQUIPMENT_SCHEDULE", "SITE_PHOTO"} <= types
    assert any(a.action_code == "ISSUE_HOLD_WORK_ALERT" for a in r.actions)
    assert r.handoff_id and r.reversibility.task_id == "T-404"


def test_wrong_voltage_is_spec_fail(eng):
    r = run(eng, good(v="480", hz="60"))
    assert r.verdict == "HOLD" and cat(r, "SPEC").status == "FAIL"


def test_superseded_submittal_tag(eng):
    r = run(eng, good(approval_tag=R("SUB-23-6400 R1")))
    assert r.verdict == "HOLD" and cat(r, "SUBMITTAL_STATUS").status == "FAIL"


def test_no_location_is_unknown_not_pass(eng):
    r = run(eng, good(zone=None))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and cat(r, "LOCATION").status == "UNKNOWN"
    assert any("placard" in n.request for n in r.next_best_observations)


def test_reported_zone_param_counts_as_grade_d(eng):
    r = run(eng, good(zone=None), zone_id="L3-PR-01")
    assert cat(r, "LOCATION").status == "PASS" and cat(r, "LOCATION").evidence_grade == "D"


def test_engine_disagreement_on_serial_abstains(eng):
    r = run(eng, good(serial=R("4471K3307", e2="4417K3307", conf=0.5), tag=None))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.resolution.status == "AMBIGUOUS"
    assert any("S/N" in n.request or "nameplate" in n.request for n in r.next_best_observations)
    # with an independent tag the unit is named, but FAT (bound to the serial) must stay UNKNOWN, never assumed
    r2 = run(eng, good(serial=R("4471K3301", e2="4417K3307", conf=0.5)))
    assert r2.resolution.status == "RESOLVED" and cat(r2, "FAT_RELEASE").status == "UNKNOWN" and r2.verdict == "NEEDS_HUMAN_REVIEW"


def test_confusable_twin_needs_independent_key(eng):
    r = run(eng, good(model="VP-UPS1200", serial="VU12-B8812", tag=None, zone="L2-UPS-01"))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.resolution.status == "AMBIGUOUS"
    r2 = run(eng, good(model="VP-UPS1200", serial="VU12-B8812", tag="UPS05", zone="L2-UPS-01"))
    assert r2.resolution.asset_tag == "UPS-05"
    assert cat(r2, "FAT_RELEASE").status == "UNKNOWN"          # no FAT record exists: absence is not a release


def test_unlisted_item(eng):
    r = run(eng, plate(model=R("PM-45"), serial=R("PM45-90031"), tag=R("P-12"), voltage_v=R("400"), freq_hz=R("50"), zone_marker=R("L3-PR-01")))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.resolution.status == "UNLISTED"


def test_stale_prereq_evidence_is_unknown_and_incomplete_is_fail(eng):
    r = run(eng, good(model="VP-SG4000", serial="VP4000-7731", tag="L2-SWG2A", zone="L2-EL-01"))
    assert cat(r, "PREREQUISITES").status == "UNKNOWN" and r.verdict == "NEEDS_HUMAN_REVIEW"
    r = run(eng, good(model="VP-SG4000", serial="VP4000-7732", tag=None, zone="L2-EL-01"))
    assert cat(r, "PREREQUISITES").status == "FAIL" and r.verdict == "HOLD"


def test_key_conflict(eng):
    r = run(eng, good(serial="4471K3307", tag="L4-CH04", model="HT-AC250"))
    assert r.resolution.status == "KEY_CONFLICT" and r.verdict != "PROCEED"


def test_weight_side_channel(eng):
    assert cat(run(eng, good(), lift_weight_kg=4400), "PHYSICAL_ALIBI").status == "PASS"
    r = run(eng, good(), lift_weight_kg=3000)
    assert cat(r, "PHYSICAL_ALIBI").status == "FAIL" and r.verdict == "HOLD"


def test_quality_penalty_lowers_confidence_below_proceed(eng):
    o = good()
    o.quality = Quality(ok=False, blur=20, width=1600, height=1200, flags=["BLURRY"])
    r = run(eng, o)
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.confidence.handoff_reason == "CONFIDENCE_BELOW_PROCEED_THRESHOLD"


def test_unverifiable_citation_is_removed_and_never_proceeds(eng):
    from siteproof.schemas import Citation
    orig = eng.store.cite_task
    eng.store.cite_task = lambda tid: Citation(source_type="SCHEDULE_TASK", id="T-999", ref="invented")
    try:
        r = run(eng, good())
    finally:
        eng.store.cite_task = orig
    assert r.citation_integrity == "UNVERIFIED_REMOVED" and r.verdict == "NEEDS_HUMAN_REVIEW"


def test_synthetic_ids_only(eng):
    with pytest.raises(ValueError):
        validate_synthetic_id("Ramesh Kumar", "driver")
    with pytest.raises(ValueError):
        eng.check_install(eng.img, device_id="+91 98765 43210")


def test_ledger_chain_and_restart_persistence(tmp_path):
    from siteproof.ledger import Ledger
    from siteproof.store import Store
    s = Store()
    l = Ledger(s, tmp_path / "p.db")
    l.append("X", "CH-03", {"a": 1})
    assert l.verify_chain()
    n = l.count()
    l.db.close()
    l2 = Ledger(s, tmp_path / "p.db")
    assert l2.count() == n and l2.verify_chain()
    l2.db.execute("UPDATE events SET payload='{\"a\":2}' WHERE seq=(SELECT MAX(seq) FROM events)")
    l2.db.commit()
    assert not l2.verify_chain()                      # tampering is detected


# ---------------------------------------------------------------- delivery
def L(sku, qty, serials=(), n=1):
    return SlipLine(slip_line=n, sku=R(sku), qty=R(str(qty)), uom="EA", serials=list(serials), description="")


def slip(po, lines, quality=None):
    q = quality or Quality(ok=True, blur=300, width=1600, height=1200)
    return SlipObs(image_id="s.jpg", quality=q, privacy=Privacy(), po_number=R(po), slip_no=R("DN-1"), vendor=R("V"), date=R("2026-12-07"), lines=lines)


def label(sku, line, serial=None, no=1, of=1, po="PO-2026-0830"):
    return Label(po=R(po), po_line=R(str(line)), sku=R(sku), serial=R(serial) if serial else Read(), crate_no=no, crate_of=of, gross_wt_kg=Read(), approval_tag=Read(), bbox=[5, 5, 100, 50])


@pytest.fixture()
def deng(tmp_path):
    h = {}
    e = Engine(db_path=str(tmp_path / "d.db"), perceive={"slip": lambda d: h["slip"], "cargo": lambda d: h["cargo"]})
    e.h = h
    from PIL import Image
    p = tmp_path / "s.png"
    Image.new("RGB", (1600, 1200)).save(p)
    e.img = str(p)
    return e


def drun(e, s, labels=(), **kw):
    e.h["slip"] = s
    e.h["cargo"] = CargoObs(image_id="c.jpg", quality=Quality(ok=True, blur=300, width=1600, height=1200), privacy=Privacy(), labels=list(labels), zone_marker=Read())
    return e.check_delivery(e.img, [e.img] if labels else [], gate_id="GATE-1", driver_id="DRV-SYN-19", **kw)


def test_phased_delivery_is_not_a_false_shortage(deng):
    r = drun(deng, slip("PO-2026-0830", [L("VP-UPS1200-415V50", 2, ["VU12-A0419", "VU12-A0420"])]),
             [label("VP-UPS1200-415V50", 1, "VU12-A0419"), label("VP-UPS1200-415V50", 1, "VU12-A0420", no=2, of=2)])
    ln = r.lines[0]
    assert r.verdict == "PROCEED" and ln.state == "PARTIAL_DELIVERY_LOGGED"
    assert (ln.received_before, ln.received_after_if_committed, ln.remaining_on_po) == (2, 4, 2)
    assert ln.assigned_zone == "YARD-B2"


def test_over_po_uses_cumulative_ledger(deng):
    r = drun(deng, slip("PO-2026-0842", [L("NA-CRAH90-CW", 10)]), [label("NA-CRAH90-CW", 1, None, 1, 10, "PO-2026-0842")], manual_counts={"1": 10})
    assert r.verdict == "HOLD" and r.lines[0].state == "OVER_PO" and "4 received" in r.lines[0].note


def test_sku_variant_is_hold(deng):
    r = drun(deng, slip("PO-2026-0821", [L("VP-SG4000-480V60", 1, ["VP4000-7732"])]))
    assert r.verdict == "HOLD" and r.lines[0].state == "SKU_VARIANT_MISMATCH"


def test_short_ship_is_footnoted_with_forecast_range(deng):
    r = drun(deng, slip("PO-2026-0814", [L("HT-AC300-415V50", 1, ["4482Q9012"]), L("HT-VIB-KIT-02", 2, n=2)]),
             [label("HT-AC300-415V50", 2, "4482Q9012", po="PO-2026-0814"), label("HT-VIB-KIT-02", 3, None, 1, 2, "PO-2026-0814")], manual_counts={"2": 1})
    assert r.verdict == "PROCEED_WITH_NOTES"
    by = {l.slip_line: l for l in r.lines}
    assert by[2].state == "SHORT_VS_SLIP" and by[1].state == "QUARANTINE_FAT"
    f = by[2].replacement_forecast
    assert not f["abstained"] and f["days_low"] <= f["days_median"] <= f["days_high"] and 0 <= f["p_arrives_in_time"] <= 1
    assert "1 of 2 counted" in r.receipt["signature_footnote"]


def test_unobserved_line_is_not_called_short(deng):
    r = drun(deng, slip("PO-2026-0814", [L("HT-VIB-KIT-02", 2)]), [label("HT-VIB-KIT-02", 3, None, 1, 2, "PO-2026-0814")])
    assert r.lines[0].state == "PARTIALLY_OBSERVED" and r.verdict == "PROCEED_WITH_NOTES"


def test_forecast_abstains_on_thin_history(deng):
    from siteproof.forecast import replacement_eta
    assert replacement_eta(deng.store, "Nordair Systems")["abstained"] is True


def test_unlisted_po_and_unreadable_slip_abstain(deng):
    r = drun(deng, slip("PO-2026-0999", [L("ZX-100", 1)]))
    assert r.verdict == "NEEDS_HUMAN_REVIEW"
    bad = slip("PO-2026-0814", [], Quality(ok=False, blur=10, width=800, height=600, flags=["BLURRY"]))
    assert drun(deng, bad).verdict == "NEEDS_HUMAN_REVIEW"


def test_commit_only_when_verdict_allows_and_updates_ledger(deng):
    s = slip("PO-2026-0830", [L("VP-UPS1200-415V50", 2, ["VU12-A0419", "VU12-A0420"])])
    labels = [label("VP-UPS1200-415V50", 1, "VU12-A0419"), label("VP-UPS1200-415V50", 1, "VU12-A0420", no=2, of=2)]
    assert deng.ledger.received_qty("PO-2026-0830", 1) == 2
    drun(deng, s, labels)                       # dry run
    assert deng.ledger.received_qty("PO-2026-0830", 1) == 2
    r = drun(deng, s, labels, commit=True)
    assert r.committed and deng.ledger.received_qty("PO-2026-0830", 1) == 4
    r2 = drun(deng, s, labels)                  # same serials again -> duplicate, HOLD
    assert r2.verdict == "HOLD" and r2.lines[0].state == "DUPLICATE_SERIAL"
