"""Writes eval/cases.json: labelled benchmark cases. Ground truth comes from the scenario design in SPEC.md
(what was planted in each rendered image / audio clip), NOT from running the agent."""
import json, pathlib

H, S, N, P = "HOLD", "PROCEED_WITH_NOTES", "NEEDS_HUMAN_REVIEW", "PROCEED"
cases = []
def add(id, slice_, tool, args, verdict, checks=None, why="", states=None):
    cases.append(dict(id=id, slice=slice_, tool=tool, args=args, expect_verdict=verdict, expect_checks=checks or {}, expect_line_states=states or {}, why=why))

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
pathlib.Path(__file__).with_name("cases.json").write_text(json.dumps(cases, indent=1), encoding="utf-8")
print(len(cases), "cases")
