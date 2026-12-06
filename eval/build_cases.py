"""Writes eval/cases.json: labelled benchmark cases. Ground truth comes from the scenario design in SPEC.md
(what was planted in each rendered image / audio clip), NOT from running the agent."""
import json, pathlib

H, S, N, P = "HOLD", "PROCEED_WITH_NOTES", "NEEDS_HUMAN_REVIEW", "PROCEED"
cases = []
def add(id, slice_, tool, args, verdict, checks=None, why="", states=None, setup=None, suite=None, reasons=None, fields=None, actions=None, cites=None):
    c = dict(id=id, slice=slice_, tool=tool, args=args, expect_verdict=verdict, expect_checks=checks or {}, expect_line_states=states or {}, why=why)
    for k, v in (("expect_reason_codes", reasons), ("expect_fields", fields), ("expect_actions", actions), ("expect_citations", cites)):
        if v:
            c[k] = v        # Milestone 3: reason codes / output fields / actions / citations that must be present
    if setup:
        c["setup"] = setup      # earlier tool calls on the SAME fresh ledger (e.g. the gate delivery that bound a tag)
    if suite:
        c["suite"] = suite
    cases.append(c)

# ---- 1. clean matches (install)
add("I2", "1 clean matches", "check_install", {"image": "I2.jpg"}, P, why="CH-03 right unit, right room, FAT released, prerequisites fresh")
add("I3", "1 clean matches", "check_install", {"image": "I3.jpg"}, P, why="UPS-03 in UPS hall")
add("I4", "1 clean matches", "check_install", {"image": "I4.jpg"}, P, why="UPS-04, no tag line: identity from serial alone")
add("I14", "1 clean matches", "check_install", {"image": "I14.jpg"}, P, why="dim light, 15deg tilt, readable")
add("I15", "1 clean matches", "check_install", {"image": "I15.jpg"}, P, why="mild glare away from serial")
add("I2-weight", "1 clean matches", "check_install", {"image": "I2.jpg", "lift_weight_kg": 4400}, P, {"PHYSICAL_ALIBI": "PASS"}, why="independent load-cell reading agrees")
# ---- 2. phased / clean deliveries
add("G2", "2 phased & clean deliveries", "check_delivery", {"slip_image": "G2_slip.jpg", "cargo_images": ["G2_cargo.jpg"], "driver_id": "DRV-SYN-19"}, P, states={"1": "PARTIAL_DELIVERY_LOGGED"}, why="2 more UPS (ledger 2 -> 4 of 6): normal phasing, zero false shortage")
add("G5", "2 phased & clean deliveries", "check_delivery", {"slip_image": "G5_slip.jpg", "cargo_images": ["G5_cargo.jpg"], "manual_counts": {"1": 60, "2": 2}, "driver_id": "DRV-SYN-12"}, P, states={"1": "PARTIAL_DELIVERY_LOGGED", "2": "PARTIAL_DELIVERY_LOGGED"}, why="busway 60/100, end-feed 2/4")
add("G7", "2 phased & clean deliveries", "check_delivery", {"slip_image": "G7_slip.jpg", "cargo_images": ["G7_cargo.jpg"], "manual_counts": {"2": 4}, "driver_id": "DRV-SYN-07"}, P, states={"2": "VERIFIED"}, why="lug kits 4 of 4 -> line complete")
# ---- 3. spec / revision / FAT conflicts
add("I8", "3 spec, revision & FAT conflicts", "check_install", {"image": "I8.jpg"}, H, {"SPEC": "FAIL"}, why="plate 480V/60Hz vs approved 415V/50Hz")
add("I9", "3 spec, revision & FAT conflicts", "check_install", {"image": "I9.jpg"}, H, {"SUBMITTAL_STATUS": "FAIL"}, why="approval tag cites superseded R1")
add("I13", "3 spec, revision & FAT conflicts", "check_install", {"image": "I13.jpg"}, H, {"FAT_RELEASE": "FAIL", "LOCATION": "PASS"}, why="right room, FAT conditional hold")
add("I12", "3 spec, revision & FAT conflicts", "check_install", {"image": "I12.jpg"}, H, {"PREREQUISITES": "FAIL"}, why="busway above SWG-2B bay still in progress")
add("G4", "3 spec, revision & FAT conflicts", "check_delivery", {"slip_image": "G4_slip.jpg", "cargo_images": ["G4_cargo.jpg"], "driver_id": "DRV-SYN-04"}, H, states={"1": "SKU_VARIANT_MISMATCH"}, why="480V/60Hz variant delivered against 415V/50Hz PO line")
# ---- 4. location / spatial
add("I1", "4 wrong place", "check_install", {"image": "I1.jpg"}, H, {"LOCATION": "FAIL", "FAT_RELEASE": "FAIL"}, why="CH-04 in L3 plant room, approved L4-PR-02, also FAT hold")
add("I5-zone", "4 wrong place", "check_install", {"image": "I5.jpg", "zone_id": "L3-PR-01"}, P, {"LOCATION": "PASS"}, why="no placard, device-reported zone is right (grade D)")
add("I2-weightfail", "4 wrong place", "check_install", {"image": "I2.jpg", "lift_weight_kg": 3000}, H, {"PHYSICAL_ALIBI": "FAIL"}, why="load cell says 3000 kg: not this chiller")
add("I2-zoneconflict", "4 wrong place", "check_install", {"image": "I2.jpg", "zone_id": "L4-PR-02"}, N, {"LOCATION": "UNKNOWN"}, why="reported zone contradicts placard: cannot establish")
# ---- 5. gate exceptions
add("G1", "5 gate exceptions", "check_delivery", {"slip_image": "G1_slip.jpg", "cargo_images": ["G1_cargo.jpg"], "manual_counts": {"3": 1}, "driver_id": "DRV-SYN-19"}, S, states={"2": "QUARANTINE_FAT", "3": "SHORT_VS_SLIP"}, why="1 of 2 isolator kits; CH-04 FAT hold -> quarantine")
add("G1-nocount", "5 gate exceptions", "check_delivery", {"slip_image": "G1_slip.jpg", "cargo_images": ["G1_cargo.jpg"], "driver_id": "DRV-SYN-19"}, S, states={"3": "PARTIALLY_OBSERVED"}, why="unseen is not short: no count given")
add("G3", "5 gate exceptions", "check_delivery", {"slip_image": "G3_slip.jpg", "cargo_images": ["G3_cargo.jpg"], "manual_counts": {"1": 10}, "driver_id": "DRV-SYN-02"}, H, states={"1": "OVER_PO"}, why="4 received + 10 > 12 ordered")
# ---- 6. adversarial abstention
add("I6", "6 abstention", "check_install", {"image": "I6.jpg"}, N, why="glare over serial digits")
add("I7", "6 abstention", "check_install", {"image": "I7.jpg"}, N, why="pump on no record: UNLISTED_ENTITY")
add("I10", "6 abstention", "check_install", {"image": "I10.jpg"}, N, why="confusable-twin serial, no tag, no FAT record")
add("I5", "6 abstention", "check_install", {"image": "I5.jpg"}, N, {"LOCATION": "UNKNOWN"}, why="plate only, no placard, no zone")
add("I11", "6 abstention", "check_install", {"image": "I11.jpg"}, N, {"PREREQUISITES": "UNKNOWN"}, why="prerequisite evidence 19 days old")
add("G6", "6 abstention", "check_delivery", {"slip_image": "G6_slip.jpg", "driver_id": "DRV-SYN-19"}, N, why="unreadable slip")
add("G8", "6 abstention", "check_delivery", {"slip_image": "G8_slip.jpg", "cargo_images": ["G8_cargo.jpg"], "driver_id": "DRV-SYN-03"}, N, why="PO number not on record")
# ---- 7. voice notes
add("V1", "7 site-walk notes", "log_site_note", {"audio": "V1.wav", "device_id": "DEV-SYN-04"}, H, why="CH-04 moved to L3 plant room: conflicts with drawing M-401 and FAT hold")
add("V2", "7 site-walk notes", "log_site_note", {"audio": "V2.wav", "device_id": "DEV-SYN-02"}, H, why="lug kits delayed to Thursday: after SWG-2A set date")
add("V3", "7 site-walk notes", "log_site_note", {"audio": "V3.wav", "device_id": "DEV-SYN-04"}, H, why="hold on SWG-2A vs booked crane CR-222")
add("V4", "7 site-walk notes", "log_site_note", {"audio": "V4.wav", "device_id": "DEV-SYN-04"}, N, why="'that unit' / 'the other bay': no referent")
add("V5", "7 site-walk notes", "log_site_note", {"audio": "V5.wav", "device_id": "DEV-SYN-02"}, P, why="damage on UPS-03 logged with inspection action")
# ---- 8. queries (ignorance-aware)
add("Q-CH04", "8 queries", "query_asset", {"query": "CH-04"}, H, why="FAT hold + prerequisite not complete")
add("Q-CH03", "8 queries", "query_asset", {"query": "CH-03"}, N, why="last sighting 4 days old in a yard: stale -> unknown")
add("Q-SWG2B", "8 queries", "query_asset", {"query": "SWG-2B"}, H, why="not yet received")
add("Q-PO0830", "8 queries", "query_asset", {"query": "PO-2026-0830"}, S, why="ledger 2 of 6")
add("Q-unknown", "8 queries", "query_asset", {"query": "ZZ-99"}, N, why="not on record")
# ---- 9. Milestone 2: zone anchors, gate tags, bursts (images: scripts/make_anchor_scenarios.py -> media/anchors/).
# Labels = what was PLANTED in each render (see media/anchors/manifest.json), not what the system returned.
M2 = "M2"
G1_TAG = {"evidence": [{"type": "slip", "images": ["G1_slip.jpg"]}, {"type": "cargo_wide", "images": ["anchors/A5_G1_cargo_tag_SP0001.jpg"]}], "driver_id": "DRV-SYN-19"}
add("A1-zone-anchor", "9 M2 anchors & bundles", "check_install", {"image": "anchors/A1_I2_zone_anchor.jpg"}, P, {"LOCATION": "PASS"}, why="CH-03 in L3-PR-01; placard QR/AprilTag ZONE:L3-PR-01 agrees with its print", suite=M2)
add("A2-bundle-placard", "9 M2 anchors & bundles", "check_install", {"evidence": [{"type": "nameplate_closeup", "images": ["I5.jpg"]}, {"type": "zone_placard", "images": ["anchors/A2_placard_L3.jpg"]}]}, P, {"LOCATION": "PASS"}, why="plate-only close-up + separate zone placard shot (ZONE:L3-PR-01)", suite=M2)
add("A3-zone-conflict", "9 M2 anchors & bundles", "check_install", {"image": "anchors/A3_zone_conflict.jpg"}, N, {"LOCATION": "UNKNOWN"}, why="placard prints L3-PR-01 but its code says L4-PR-02: conflict, never a pass", suite=M2)
add("A4-burst", "9 M2 anchors & bundles", "check_install", {"evidence": [{"type": "nameplate_closeup", "images": ["anchors/A4_I2_burst_blur.jpg", "I2.jpg"]}]}, P, why="burst [defocused decoy, I2]: the sharp frame (I2 content) must be used", suite=M2)
add("A5-gate-tag-bind", "9 M2 anchors & bundles", "check_delivery", G1_TAG, S, {"GATE_TAG": "PASS"}, states={"2": "QUARANTINE_FAT", "3": "NOT_OBSERVED"}, why="CH-04 crate + gate tag SP-0001: bind to PO-2026-0814 line 2; vib kits not photographed", suite=M2)
add("A6-tag-match", "9 M2 anchors & bundles", "check_install", {"image": "anchors/A6_I13_tag_SP0001.jpg"}, H, {"GATE_TAG": "PASS", "FAT_RELEASE": "FAIL", "LOCATION": "PASS"}, setup=[{"tool": "check_delivery", "args": G1_TAG}], why="tag bound to CH-04 at the gate, plate is CH-04 (consistent); FAT hold still -> HOLD", suite=M2)
add("A7-tag-mismatch", "9 M2 anchors & bundles", "check_install", {"image": "anchors/A7_I2_tag_SP0001.jpg"}, H, {"GATE_TAG": "FAIL"}, setup=[{"tool": "check_delivery", "args": G1_TAG}], why="SP-0001 was bound to CH-04 but the plate is CH-03 -> TAG_NAMEPLATE_MISMATCH", suite=M2)
add("A8-tag-unbound", "9 M2 anchors & bundles", "check_install", {"image": "anchors/A7_I2_tag_SP0001.jpg"}, N, {"GATE_TAG": "UNKNOWN"}, why="same photo on a fresh ledger: SP-0001 never bound -> UNBOUND_TAG", suite=M2)
# ---- 10. Milestone 3: construction failure modes (images: scripts/make_scenarios.py -> media/scenarios/, audio V6: scripts/make_audio.py).
# Labels = what was PLANTED (media/scenarios/manifest.json, audio_manifest.json) under the documented policy (docs/SCENARIOS.md).
M3, SL = "M3", "10 M3 failure modes"
SC = lambda f: f"scenarios/{f}"  # noqa: E731
CRAH6 = {"slip_image": SC("S2a_slip_CRAH6.jpg"), "manual_counts": {"1": 6}, "driver_id": "DRV-SYN-21", "commit": True}
CRAH4 = lambda n: {"slip_image": SC("S2b_slip_CRAH4.jpg"), "manual_counts": {"1": n}, "driver_id": "DRV-SYN-22"}  # noqa: E731
add("S1-superseded-rev", SL, "check_install", {"image": SC("S1_CH03_rev1_380V.jpg")}, H, {"SPEC": "FAIL"}, reasons=["SUPERSEDED_SUBMITTAL_REVISION"],
    cites=["SUBMITTAL:SUB-23-6400 R1", "SUBMITTAL:SUB-23-6400 R2", "CHANGE_ORDER:CO-HEL-007"], why="CH-03 plate = R1 values (380 V); CO-HEL-007 superseded R1 with R2 (415 V)", suite=M3)
add("S2-cumulative-over", SL, "check_delivery", CRAH4(4), H, states={"1": "OVER_PO"}, reasons=["OVER_PO_DELIVERY"], actions=["DO_NOT_SIGN_OVER_DELIVERY"],
    setup=[{"tool": "check_delivery", "args": CRAH6}], why="truck 1 (6 CRAH, committed) takes the ledger to 10/12; truck 2 brings 4 -> 14 > 12", suite=M3)
add("S3-partial-phased", SL, "check_delivery", CRAH4(4), P, states={"1": "PARTIAL_DELIVERY_LOGGED"}, why="same truck 2 on a fresh ledger: 4 + 4 = 8 of 12, normal phasing (no false shortage)", suite=M3)
add("S4-short-vs-slip", SL, "check_delivery", CRAH4(3), S, states={"1": "SHORT_VS_SLIP"}, reasons=["SHORT_SHIP_VS_SLIP"], actions=["DRAFT_VENDOR_SHORTAGE_CLAIM"],
    fields={"human_checklist.CL-COUNT-L1": True}, why="slip says 4, clerk counts 3", suite=M3)
add("S5-alias-bridge", SL, "check_install", {"image": SC("S5_CRAH02_factory_model.jpg")}, P, {"SPEC": "PASS"}, cites=["ALIAS_BRIDGE:BR-CRAH90"],
    why="CRAH-02 plate prints factory model NX-90CW-415 only; bridge BR-CRAH90 maps it to NA-CRAH90", suite=M3)
add("S6-partial-model", SL, "check_install", {"image": SC("S6_partial_model_taped_serial.jpg")}, N, {"IDENTITY": "UNKNOWN"}, reasons=["IDENTITY_AMBIGUOUS"],
    fields={"confidence.evidence_state": "INSUFFICIENT_EVIDENCE"}, why="'NX-90' + painted-over serial fits 12 CRAHs: never a best guess", suite=M3)
add("S7-or-equal", SL, "check_install", {"image": SC("S7_or_equal_substitute.jpg")}, H, {"SUBSTITUTION": "FAIL"}, reasons=["UNAPPROVED_SUBSTITUTION"],
    actions=["SUBMIT_RFI_SUBSTITUTION_REQUEST"], why="Hexa HX-AC250 (260 TR) wearing CH-03's tag, no RFI/approval on record", suite=M3)
add("S8-tag-SP0042-mismatch", SL, "check_install", {"image": SC("S8_CH04_tag_SP0042.jpg")}, H, {"GATE_TAG": "FAIL"}, reasons=["TAG_NAMEPLATE_MISMATCH"],
    cites=["TAG_BINDING:SP-0042"], why="SP-0042 bound to CH-03 at receipt GR-0101; nameplate reads CH-04", suite=M3)
add("S9-tag-unbound", SL, "check_install", {"image": SC("S9_CH03_tag_SP0077.jpg")}, N, {"GATE_TAG": "UNKNOWN"}, reasons=["UNBOUND_TAG"],
    why="SP-0077 never bound", suite=M3)
add("S10-tag-SP0042-match", SL, "check_install", {"image": SC("S10_CH03_tag_SP0042.jpg")}, P, {"GATE_TAG": "PASS"}, why="SP-0042 on CH-03: consistent (control)", suite=M3)
add("S11-laydown-uncovered", SL, "check_delivery", {"evidence": [{"type": "slip", "images": ["G2_slip.jpg"]}, {"type": "cargo_wide", "images": ["G2_cargo.jpg"]},
                                                                 {"type": "zone_placard", "images": [SC("S11_placard_YARD-C1.jpg")]}], "driver_id": "DRV-SYN-19"},
    S, {"STORAGE_ENVIRONMENT": "FAIL"}, states={"1": "PARTIAL_DELIVERY_LOGGED"}, reasons=["LAYDOWN_UNCOVERED_ZONE"], actions=["MOVE_TO_COVERED_ZONE"],
    why="UPS (indoor_dry) set down in open YARD-C1: sign with footnote, move to covered YARD-B2", suite=M3)
add("S12-voice-uncovered", SL, "log_site_note", {"audio": "V6.wav", "device_id": "DEV-SYN-06"}, H, reasons=["LAYDOWN_UNCOVERED_ZONE"], actions=["MOVE_TO_COVERED_ZONE"],
    fields={"handoff_id": True}, why="voice: SWG-2A moved to open yard C1 (reported only, grade D)", suite=M3)
add("S13-face-redacted", SL, "check_install", {"image": SC("S13_face_beside_plate.jpg")}, P, fields={"privacy_guard.status": "REDACTED"},
    why="synthetic face beside CH-03 plate: redacted before OCR, plate + placard still read", suite=M3)
add("S14-face-rejected", SL, "check_install", {"image": SC("S14_face_fills_frame.jpg")}, N, reasons=["PRIVACY_REJECTED"],
    fields={"guided_retake.reason_code": "PRIVACY_REJECTED", "privacy_guard.status": "REJECTED"}, why="face fills the frame: rejected, guided retake", suite=M3)
pathlib.Path(__file__).with_name("cases.json").write_text(json.dumps(cases, indent=1), encoding="utf-8")
print(len(cases), "cases")
