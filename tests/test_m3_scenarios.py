"""Milestone 3: construction failure modes on hand-built perception output (no OCR) + the evidence-state split.

UNKNOWN is split into INSUFFICIENT_EVIDENCE vs UNLISTED_ENTITY (CheckResult.evidence_state); every check and the top-level
handoff carry machine-readable reason codes; old status / handoff_reason strings are unchanged."""
from __future__ import annotations

from siteproof.engine import Engine
from siteproof.perception.types import Read
from tests.test_engine_logic import (L, R, cat, deng, drun, eng, good, label, run, slip)  # noqa: F401 - fixtures


def codes(r):
    return r.confidence.reason_codes


def cites(r, cat_):
    return {(c.source_type, c.id) for c in next(x for x in r.checks if x.category == cat_).citations}


# ---------------------------------------------------------------- 1. superseded submittal revision (change order)
def test_plate_matching_superseded_revision_holds_citing_both_revisions_and_change_order(eng):
    r = run(eng, good(v="380"))                       # CH-03 built to SUB-23-6400 R1 (380 V); CO-HEL-007 moved it to R2 (415 V)
    spec = cat(r, "SPEC")
    assert r.verdict == "HOLD" and spec.status == "FAIL" and spec.reason_code == "SUPERSEDED_SUBMITTAL_REVISION"
    assert {("SUBMITTAL", "SUB-23-6400 R2"), ("SUBMITTAL", "SUB-23-6400 R1"), ("CHANGE_ORDER", "CO-HEL-007")} <= cites(r, "SPEC")
    assert all(c.verified for c in spec.citations) and r.citation_integrity == "ALL_VERIFIED"
    assert "SUPERSEDED_SUBMITTAL_REVISION" in codes(r) and r.confidence.evidence_state == "FAIL"
    assert r.confidence.handoff_reason == "SPEC"       # legacy string unchanged


def test_wrong_voltage_not_matching_any_revision_is_plain_spec_fail(eng):
    r = run(eng, good(v="480", hz="60"))
    assert cat(r, "SPEC").reason_code == "SPEC_CONTRADICTS_RECORD" and ("CHANGE_ORDER", "CO-HEL-007") not in cites(r, "SPEC")


def test_superseded_approval_tag_cites_change_order(eng):
    r = run(eng, good(approval_tag=R("SUB-23-6400 R1")))
    sub = cat(r, "SUBMITTAL_STATUS")
    assert sub.status == "FAIL" and sub.reason_code == "SUPERSEDED_SUBMITTAL_REVISION" and ("CHANGE_ORDER", "CO-HEL-007") in cites(r, "SUBMITTAL_STATUS")


def test_forged_change_order_and_bridge_citations_are_rejected(eng):
    from siteproof.schemas import Citation
    st = eng.store
    assert st.verify_citation(st.cite_change_order("CO-HEL-007"))
    assert not st.verify_citation(Citation(source_type="CHANGE_ORDER", id="CO-HEL-999", ref="supersedes SUB-23-6400 R1 with R2"))
    assert not st.verify_citation(Citation(source_type="CHANGE_ORDER", id="CO-HEL-007", ref="supersedes SUB-26-2400 R1 with R2"))
    assert st.verify_citation(st.cite_bridge("BR-CRAH90", "factory_models", "NX-90CW-415"))
    assert not st.verify_citation(Citation(source_type="ALIAS_BRIDGE", id="BR-CRAH90", ref="factory_models=NX-90CW-416 -> engineering_model=NA-CRAH90"))
    assert not st.verify_citation(Citation(source_type="ALIAS_BRIDGE", id="BR-CRAH90", ref="factory_models=NX-90CW-415 -> engineering_model=VP-UPS1200"))


# ---------------------------------------------------------------- 3. alias bridge (zero shared IDs)
CRAH2 = dict(model="NX-90CW-415", serial="NA9-05014", tag=None, zone="L3-PR-01")


def test_factory_model_resolves_through_bridge_and_cites_exact_key(eng):
    r = run(eng, good(**CRAH2))
    assert r.verdict == "PROCEED" and r.resolution.asset_tag == "CRAH-02"
    assert cat(r, "SPEC").status == "PASS" and ("ALIAS_BRIDGE", "BR-CRAH90") in cites(r, "SPEC")
    br = next(c for c in cat(r, "SPEC").citations if c.source_type == "ALIAS_BRIDGE")
    assert br.ref == "factory_models=NX-90CW-415 -> engineering_model=NA-CRAH90" and br.verified


def test_partial_model_fitting_many_assets_never_resolves(eng):
    r = run(eng, good(model="NX-90", serial=None, tag=None, zone="L3-PR-01"))
    idc = cat(r, "IDENTITY")
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.resolution.status == "AMBIGUOUS" and r.resolution.asset_tag is None
    assert idc.reason_code == "IDENTITY_AMBIGUOUS" and idc.evidence_state == "INSUFFICIENT_EVIDENCE"
    assert len(r.resolution.candidates) == 12 and r.confidence.evidence_state == "INSUFFICIENT_EVIDENCE"


# ---------------------------------------------------------------- 5. unapproved or-equal substitution
def test_or_equal_substitution_wearing_scheduled_tag_is_hold_with_rfi(eng):
    r = run(eng, good(model="HX-AC250", serial="HX25-30417", capacity=R("260 TR"), manufacturer=R("HEXA THERMAL")))
    assert r.verdict == "HOLD" and r.confidence.handoff_reason == "UNAPPROVED_SUBSTITUTION"
    assert cat(r, "IDENTITY").evidence_state == "UNLISTED_ENTITY" and cat(r, "SUBSTITUTION").status == "FAIL"
    assert "UNAPPROVED_SUBSTITUTION" in codes(r) and any(a.action_code == "SUBMIT_RFI_SUBSTITUTION_REQUEST" for a in r.actions)
    assert any(i.item_id == "CL-SUBSTITUTION" for i in r.human_checklist)


def test_near_miss_model_strings_never_pass(eng):
    for m in ("HX-AC250", "HT-AC25O", "HT-AC2500", "HTAC-250X"):
        r = run(eng, good(model=m, serial="HX25-30417"))
        assert r.verdict in ("HOLD", "NEEDS_HUMAN_REVIEW"), (m, r.verdict)
    r = run(eng, good(model="HT-AC25O"))              # glyph twin of the right model + right serial: existing rule, not a substitution
    assert cat(r, "SPEC").status == "FAIL" or r.verdict != "PROCEED"


def test_unlisted_item_without_scheduled_tag_stays_unlisted_entity(eng):
    r = run(eng, good(model="PM-45", serial="PM45-90031", tag="P-12"))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.confidence.handoff_reason == "UNLISTED_ENTITY"
    assert cat(r, "IDENTITY").evidence_state == "UNLISTED_ENTITY" and r.confidence.evidence_state == "UNLISTED_ENTITY"


def test_unreadable_is_insufficient_not_unlisted(eng):
    r = run(eng, good(serial=R("4471K3307", "4471K33O7X"), tag=None, model=None))
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.confidence.evidence_state == "INSUFFICIENT_EVIDENCE"
    assert all(c.evidence_state in ("PASS", "FAIL", "INSUFFICIENT_EVIDENCE") for c in r.checks)


def test_every_check_has_reason_code_and_state(eng):
    for obs in (good(), good(v="380"), good(zone=None), good(model="NX-90", serial=None, tag=None)):
        r = run(eng, obs)
        assert all(c.reason_code and c.evidence_state for c in r.checks)
        assert r.confidence.evidence_state in ("PASS", "FAIL", "INSUFFICIENT_EVIDENCE", "UNLISTED_ENTITY")


# ---------------------------------------------------------------- 2. blanket PO cumulative accounting across two calls
def test_cumulative_ledger_across_two_trucks(deng):
    s6 = slip("PO-2026-0842", [L("NA-CRAH90-CW", 6)])
    r1 = drun(deng, s6, manual_counts={"1": 6}, commit=True)
    assert r1.verdict == "PROCEED" and r1.lines[0].state == "PARTIAL_DELIVERY_LOGGED" and r1.committed
    assert deng.ledger.received_qty("PO-2026-0842", 1) == 10 and r1.lines[0].remaining_on_po == 2
    r2 = drun(deng, slip("PO-2026-0842", [L("NA-CRAH90-CW", 4)]), manual_counts={"1": 4})
    assert r2.verdict == "HOLD" and r2.lines[0].state == "OVER_PO" and "OVER_PO_DELIVERY" in codes(r2)
    assert any(a.action_code == "DO_NOT_SIGN_OVER_DELIVERY" for a in r2.actions)


def test_short_vs_slip_has_claim_code_and_checklist(deng):
    r = drun(deng, slip("PO-2026-0842", [L("NA-CRAH90-CW", 4)]), manual_counts={"1": 3})
    assert r.verdict == "PROCEED_WITH_NOTES" and r.lines[0].state == "SHORT_VS_SLIP" and "SHORT_SHIP_VS_SLIP" in codes(r)
    assert any(a.action_code == "DRAFT_VENDOR_SHORTAGE_CLAIM" for a in r.actions)
    ids = {i.item_id for i in r.human_checklist}
    assert {"CL-DAMAGE", "CL-COUNT-L1"} <= ids and all(i.confirmed is None for i in r.human_checklist)
    assert "grade D" in next(i for i in r.human_checklist if i.item_id == "CL-COUNT-L1").basis


def test_no_automated_damage_claim_anywhere(deng):
    r = drun(deng, slip("PO-2026-0842", [L("NA-CRAH90-CW", 4)]), manual_counts={"1": 4}, damage_notes="crate corner crushed")
    dmg = next(i for i in r.human_checklist if i.item_id == "CL-DAMAGE")
    assert "never detected automatically" in dmg.basis
    assert any(a.action_code == "RECORD_DAMAGE_CLAIM" and "not auto-detected" in a.instruction for a in r.actions)


# ---------------------------------------------------------------- 6. storage environment
def test_storage_class_drives_laydown_assignment(deng):
    st = deng.store
    assert st.storage_class("PO-2026-0830", 1) == "indoor_dry" and st.needs_cover("PO-2026-0814", 1) is False
    from siteproof.delivery import _zone
    z, _ = _zone(st, "anything", None, 500, True)
    assert st.zones[z]["covered"] is True
    z2, _ = _zone(st, "anything", None, 5000, True)
    assert st.zones[z2]["covered"] is True and st.zones[z2]["crane_reach"] is True


def test_voice_note_moving_switchgear_to_uncovered_yard(tmp_path):
    e = Engine(db_path=str(tmp_path / "v.db"))
    r = e.log_site_note(transcript="Switchgear S W G two A was moved to yard C one this morning to free up the staging bay.", device_id="DEV-SYN-06")
    assert r.verdict == "HOLD" and r.handoff_id and "LAYDOWN_UNCOVERED_ZONE" in codes(r)
    assert any(a.action_code == "MOVE_TO_COVERED_ZONE" and a.payload["to_zone"] for a in r.actions)
    loc = e.ledger.last_location("SWG-2A")
    assert loc["kind"] == "ASSET_MOVED_REPORTED" and loc["payload"]["reported_only"] and loc["payload"]["grade"] == "D"
    q = e.query_asset("SWG-2A")                        # spoken location is flagged, never treated as fact
    st = next(c for c in q.checks if c.category == "STORAGE_ENVIRONMENT")
    loc_chk = next(c for c in q.checks if c.check_id == "CHK-LOCATION_FRESH")
    assert st.status == "UNKNOWN" and st.reason_code == "LAYDOWN_UNCOVERED_ZONE" and loc_chk.reason_code == "REPORTED_NOT_OBSERVED"
    assert q.verdict != "PROCEED"


def test_voice_note_relocation_to_other_units_room_is_conflict(tmp_path):
    e = Engine(db_path=str(tmp_path / "v.db"))
    r = e.log_site_note(transcript="We are moving chiller C H zero four up to level three today. It will be set in plant room three zero one tomorrow.", device_id="DEV-SYN-01")
    assert r.verdict == "HOLD" and "RELOCATION_CONFLICTS_WITH_DRAWING" in codes(r)
    assert any(c.source_type == "DRAWING" for c in r.events[0].citations) and any(i.item_id.endswith("-LOC") for i in r.human_checklist)


# ---------------------------------------------------------------- 7. seeded gate-tag binding (CH-03 arrived with SP-0042)
def test_prior_receipt_binds_sp0042_to_ch03(tmp_path):
    e = Engine(db_path=str(tmp_path / "t.db"))
    b = e.ledger.tag_binding("SP-0042")
    assert b and b["asset_tag"] == "CH-03" and b["serial"] == "4471K3307" and e.ledger.verify_chain()
    assert e.ledger.tag_binding("SP-0077") is None


def test_importer_storage_class_column_is_optional_and_strict():
    from siteproof.importer import _storage_class
    assert _storage_class("Indoor dry") == "indoor_dry" and _storage_class("covered") == "covered" and _storage_class("Open") == "outdoor_ok"
    assert _storage_class("") is None and _storage_class("maybe") is None     # unknown is never 'outdoor_ok'


def test_records_without_m3_files_still_load(tmp_path):
    import shutil
    from siteproof.store import DEFAULT_DATA, Store
    d = tmp_path / "p"
    shutil.copytree(DEFAULT_DATA, d, ignore=shutil.ignore_patterns("media", "documents", "change_orders.json", "alias_bridge.json"))
    st = Store(d, use_documents=False)
    assert st.change_orders == {} and st.bridge == {} and st.bridge_lookup("NX-90CW-415") is None and st.bridge_prefix("NX-90") == []
