"""Generate the structured records for the SYNTHETIC "Project Helios" sample project.

Everything here is invented by the SiteProof team for the Kaya AI Grand Challenge (Track 02).
Manufacturers, models, serial numbers, PO numbers and people-free IDs are FICTIONAL.
Run:  uv run python data/build_records.py
"""
from __future__ import annotations
import csv, json, pathlib

OUT = pathlib.Path(__file__).parent / "helios"
OUT.mkdir(parents=True, exist_ok=True)

def dump(name, obj):
    (OUT / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

# ---------------------------------------------------------------- project
project = {
    "project_id": "HELIOS",
    "name": "Project Helios - 24 MW hyperscale data center (SYNTHETIC SAMPLE)",
    "synthetic": True,
    "site": "Fictional site, Mumbai",
    "as_of": "2026-12-07T08:00:00+05:30",   # frozen 'now' so benchmark runs are reproducible
    "units": {"weight": "kg", "voltage": "V", "freq": "Hz"},
    "evidence_half_life_hours": {"laydown_location": 24, "installed_location": 2160, "field_report": 72},
    "notes": "All vendors, models, serials, POs, drawings and reports are fictional. See PROVENANCE.md.",
}

# ---------------------------------------------------------------- zones
zones = [
    {"zone_id": "GATE-1", "name": "Main gate receiving", "floor": "G", "kind": "gate", "covered": False, "crane_reach": False,
     "aliases": ["gate one", "main gate", "GATE-NORTH"]},   # GATE-NORTH = zone code printed on the physical-kit placard (scripts/generate_physical_kit.py)
    {"zone_id": "YARD-B2", "name": "Laydown yard B, bay 2 (covered, in crane reach)", "floor": "G", "kind": "laydown",
     "covered": True, "crane_reach": True, "aliases": ["yard b two", "yard b2", "laydown b2"]},
    {"zone_id": "YARD-C1", "name": "Laydown yard C, bay 1 (open, in crane reach)", "floor": "G", "kind": "laydown",
     "covered": False, "crane_reach": True, "aliases": ["yard c one", "yard c1"]},
    {"zone_id": "STG-L1-E", "name": "Level 1 east staging bay (covered)", "floor": "L1", "kind": "staging",
     "covered": True, "crane_reach": False, "aliases": ["level one east staging", "staging east"]},
    {"zone_id": "L2-EL-01", "name": "Level 2 main electrical room", "floor": "L2", "kind": "install",
     "covered": True, "crane_reach": False, "aliases": ["electrical room", "level two electrical room"]},
    {"zone_id": "L2-UPS-01", "name": "Level 2 UPS hall", "floor": "L2", "kind": "install",
     "covered": True, "crane_reach": False, "aliases": ["ups hall", "level two ups hall"]},
    {"zone_id": "L3-PR-01", "name": "Level 3 plant room", "floor": "L3", "kind": "install",
     "covered": True, "crane_reach": False, "aliases": ["plant room three zero one", "level three plant room", "plant room 3", "l3 plant room"]},
    {"zone_id": "L4-PR-02", "name": "Level 4 plant room", "floor": "L4", "kind": "install",
     "covered": True, "crane_reach": False, "aliases": ["plant room four zero two", "level four plant room", "plant room 4", "l4 plant room"]},
]

# ---------------------------------------------------------------- catalogue (fictional vendors)
MODELS = {
    "HT-AC250": dict(mfr="Helix Thermal", desc="250 TR air-cooled chiller", cap="250 TR", wt=4200, volt="415", hz="50"),
    "HT-AC300": dict(mfr="Helix Thermal", desc="300 TR air-cooled chiller", cap="300 TR", wt=4900, volt="415", hz="50"),
    "VP-SG4000": dict(mfr="Voltara Power", desc="4000 A LV switchgear lineup", cap="4000 A", wt=2100, volt="415", hz="50"),
    "VP-UPS1200": dict(mfr="Voltara Power", desc="1200 kVA UPS module", cap="1200 kVA", wt=1350, volt="415", hz="50"),
    "NA-CRAH90": dict(mfr="Nordair Systems", desc="90 kW chilled-water CRAH", cap="90 kW", wt=780, volt="415", hz="50"),
}

# ---------------------------------------------------------------- assets (equipment schedule)
assets = []   # one row per physical, tagged asset
def asset(tag, model, serial, po_id, po_line, sub_id, sub_page, zone, grid, drawing, sheet, rev, task, fat_report, aliases=()):
    m = MODELS[model]
    assets.append(dict(tag=tag, description=m["desc"], manufacturer=m["mfr"], model=model, serial=serial,
        po_id=po_id, po_line=po_line, submittal_id=sub_id, submittal_page=sub_page, voltage_v=m["volt"], freq_hz=m["hz"],
        phases="3", capacity=m["cap"], weight_kg=m["wt"], zone_id=zone, grid=grid, drawing_id=drawing, drawing_sheet=sheet,
        drawing_rev=rev, install_task_id=task, fat_report_id=fat_report, aliases="|".join(aliases)))

asset("CH-03", "HT-AC250", "4471K3307", "PO-2026-0814", 1, "SUB-23-6400", 3, "L3-PR-01", "D4", "M-301", "Level 3 Mechanical Plan", "C", "T-304", "FAT-2026-088", ["L3-CH03", "CH03"])
asset("CH-04", "HT-AC300", "4482Q9012", "PO-2026-0814", 2, "SUB-23-6400", 4, "L4-PR-02", "D4", "M-401", "Level 4 Mechanical Plan", "C", "T-404", "FAT-2026-091", ["L4-CH04", "CH04"])
asset("SWG-2A", "VP-SG4000", "VP4000-7731", "PO-2026-0821", 1, "SUB-26-2400", 2, "L2-EL-01", "B2", "E-201", "Level 2 Electrical Plan", "B", "T-212", "FAT-2026-102", ["L2-SWG2A", "SWG2A"])
asset("SWG-2B", "VP-SG4000", "VP4000-7732", "PO-2026-0821", 1, "SUB-26-2400", 2, "L2-EL-01", "B4", "E-201", "Level 2 Electrical Plan", "B", "T-213", "FAT-2026-102", ["L2-SWG2B", "SWG2B"])
ups_serials = ["VU12-A0417", "VU12-A0418", "VU12-A0419", "VU12-A0420", "VU12-B8812", "VU12-88812"]
for i, s in enumerate(ups_serials, 1):
    asset(f"UPS-0{i}", "VP-UPS1200", s, "PO-2026-0830", 1, "SUB-26-3300", 3, "L2-UPS-01", f"U{i}", "E-211", "Level 2 UPS Hall Plan", "A", f"T-23{i}", "FAT-2026-110", [f"UPS0{i}"])
for i in range(1, 13):
    asset(f"CRAH-{i:02d}", "NA-CRAH90", f"NA9-{5000 + i * 7:05d}", "PO-2026-0842", 1, "SUB-23-8100", 2, "L3-PR-01" if i <= 6 else "L4-PR-02", f"H{i}", "M-311" if i <= 6 else "M-411", "Mechanical Plan", "A", "T-5" + f"{i:02d}", "FAT-2026-120", [f"CRAH{i:02d}"])

with open(OUT / "equipment_schedule.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(assets[0].keys()))
    w.writeheader(); w.writerows(assets)

# ---------------------------------------------------------------- purchase orders
purchase_orders = [
    {"po_id": "PO-2026-0814", "vendor": "Helix Thermal", "project_id": "HELIOS", "status": "OPEN", "lines": [
        {"line_no": 1, "sku": "HT-AC250-415V50", "model": "HT-AC250", "description": "250 TR air-cooled chiller, 415V/3PH/50Hz", "qty_ordered": 1, "uom": "EA", "serialized": True, "tolerance_pct": 0, "asset_tags": ["CH-03"], "submittal_id": "SUB-23-6400", "promised_date": "2026-12-03", "storage_class": "outdoor_ok"},
        {"line_no": 2, "sku": "HT-AC300-415V50", "model": "HT-AC300", "description": "300 TR air-cooled chiller, 415V/3PH/50Hz", "qty_ordered": 1, "uom": "EA", "serialized": True, "tolerance_pct": 0, "asset_tags": ["CH-04"], "submittal_id": "SUB-23-6400", "promised_date": "2026-12-07", "storage_class": "outdoor_ok"},
        {"line_no": 3, "sku": "HT-VIB-KIT-02", "model": "HT-VIB-KIT-02", "description": "Spring vibration isolator kit for HT-AC chillers", "qty_ordered": 2, "uom": "EA", "serialized": False, "tolerance_pct": 0, "asset_tags": [], "submittal_id": None, "promised_date": "2026-12-07", "storage_class": "outdoor_ok"}]},
    {"po_id": "PO-2026-0821", "vendor": "Voltara Power", "project_id": "HELIOS", "status": "OPEN", "lines": [
        {"line_no": 1, "sku": "VP-SG4000-415V50", "model": "VP-SG4000", "description": "4000 A LV switchgear lineup, 415V/3PH/50Hz", "qty_ordered": 2, "uom": "EA", "serialized": True, "tolerance_pct": 0, "asset_tags": ["SWG-2A", "SWG-2B"], "submittal_id": "SUB-26-2400", "promised_date": "2026-12-09", "storage_class": "indoor_dry"},
        {"line_no": 2, "sku": "VP-LUG-KIT-4", "model": "VP-LUG-KIT-4", "description": "Breaker lug kit (set of 4)", "qty_ordered": 4, "uom": "EA", "serialized": False, "tolerance_pct": 0, "asset_tags": [], "submittal_id": None, "promised_date": "2026-12-09", "storage_class": "covered"}]},
    {"po_id": "PO-2026-0830", "vendor": "Voltara Power", "project_id": "HELIOS", "status": "OPEN", "blanket": True, "lines": [
        {"line_no": 1, "sku": "VP-UPS1200-415V50", "model": "VP-UPS1200", "description": "1200 kVA UPS module, 415V/3PH/50Hz (phased delivery)", "qty_ordered": 6, "uom": "EA", "serialized": True, "tolerance_pct": 0, "asset_tags": [f"UPS-0{i}" for i in range(1, 7)], "submittal_id": "SUB-26-3300", "promised_date": "2026-12-14", "storage_class": "indoor_dry"}]},
    {"po_id": "PO-2026-0842", "vendor": "Nordair Systems", "project_id": "HELIOS", "status": "OPEN", "blanket": True, "lines": [
        {"line_no": 1, "sku": "NA-CRAH90-CW", "model": "NA-CRAH90", "description": "90 kW chilled-water CRAH (phased delivery)", "qty_ordered": 12, "uom": "EA", "serialized": True, "tolerance_pct": 0, "asset_tags": [f"CRAH-{i:02d}" for i in range(1, 13)], "submittal_id": "SUB-23-8100", "promised_date": "2026-12-18", "storage_class": "covered"}]},
    {"po_id": "PO-2026-0855", "vendor": "Linkwell Electrical", "project_id": "HELIOS", "status": "OPEN", "lines": [
        {"line_no": 1, "sku": "LW-BUS-800A-3M", "model": "LW-BUS-800A-3M", "description": "800 A busway section, 3 m", "qty_ordered": 100, "uom": "EA", "serialized": False, "tolerance_pct": 2, "asset_tags": [], "submittal_id": "SUB-26-4100", "promised_date": "2026-12-10", "storage_class": "covered"},
        {"line_no": 2, "sku": "LW-BUS-EF-800", "model": "LW-BUS-EF-800", "description": "800 A busway end-feed unit", "qty_ordered": 4, "uom": "EA", "serialized": False, "tolerance_pct": 0, "asset_tags": [], "submittal_id": "SUB-26-4100", "promised_date": "2026-12-10", "storage_class": "covered"}]},
]

# prior receipts (cumulative ledger seeds). Every row is a past, signed gate event.
prior_receipts = [
    {"receipt_id": "GR-0101", "date": "2026-12-03", "gate": "GATE-1", "po_id": "PO-2026-0814", "po_line": 1, "qty": 1, "serials": ["4471K3307"], "zone_id": "YARD-B2", "slip_no": "HT-DN-88120", "gate_tag": "SP-0042"},
    {"receipt_id": "GR-0102", "date": "2026-12-02", "gate": "GATE-1", "po_id": "PO-2026-0821", "po_line": 1, "qty": 1, "serials": ["VP4000-7731"], "zone_id": "STG-L1-E", "slip_no": "VP-DN-55031"},
    {"receipt_id": "GR-0103", "date": "2026-11-30", "gate": "GATE-1", "po_id": "PO-2026-0830", "po_line": 1, "qty": 2, "serials": ["VU12-A0417", "VU12-A0418"], "zone_id": "STG-L1-E", "slip_no": "VP-DN-54870"},
    {"receipt_id": "GR-0104", "date": "2026-12-01", "gate": "GATE-1", "po_id": "PO-2026-0842", "po_line": 1, "qty": 4, "serials": [f"NA9-{5000 + i * 7:05d}" for i in range(1, 5)], "zone_id": "YARD-B2", "slip_no": "NA-DN-20991"},
]

# ---------------------------------------------------------------- submittals (PDF built from this; page numbers are citeable)
submittals = [
    {"submittal_id": "SUB-23-6400", "title": "Air-cooled chillers", "revisions": [
        {"rev": "R1", "status": "SUPERSEDED", "file": "SUB-23-6400_R1.pdf", "items": [
            {"model": "HT-AC250", "page": 3, "voltage_v": "380", "freq_hz": "50", "capacity": "250 TR", "weight_kg": 4200},
            {"model": "HT-AC300", "page": 4, "voltage_v": "380", "freq_hz": "50", "capacity": "300 TR", "weight_kg": 4900}]},
        {"rev": "R2", "status": "APPROVED", "file": "SUB-23-6400_R2.pdf", "supersedes": "R1", "change_order": "CO-HEL-007", "items": [
            {"model": "HT-AC250", "page": 3, "voltage_v": "415", "freq_hz": "50", "capacity": "250 TR", "weight_kg": 4200},
            {"model": "HT-AC300", "page": 4, "voltage_v": "415", "freq_hz": "50", "capacity": "300 TR", "weight_kg": 4900}]}]},
    {"submittal_id": "SUB-26-2400", "title": "LV switchgear", "revisions": [
        {"rev": "R1", "status": "APPROVED", "file": "SUB-26-2400_R1.pdf", "items": [
            {"model": "VP-SG4000", "page": 2, "voltage_v": "415", "freq_hz": "50", "capacity": "4000 A", "weight_kg": 2100}]}]},
    {"submittal_id": "SUB-26-3300", "title": "UPS modules", "revisions": [
        {"rev": "R2", "status": "APPROVED", "file": "SUB-26-3300_R2.pdf", "items": [
            {"model": "VP-UPS1200", "page": 3, "voltage_v": "415", "freq_hz": "50", "capacity": "1200 kVA", "weight_kg": 1350}]}]},
    {"submittal_id": "SUB-23-8100", "title": "CRAH units", "revisions": [
        {"rev": "R1", "status": "APPROVED", "file": "SUB-23-8100_R1.pdf", "items": [
            {"model": "NA-CRAH90", "page": 2, "voltage_v": "415", "freq_hz": "50", "capacity": "90 kW", "weight_kg": 780}]}]},
    {"submittal_id": "SUB-26-4100", "title": "Busway", "revisions": [
        {"rev": "R1", "status": "APPROVED", "file": "SUB-26-4100_R1.pdf", "items": [
            {"model": "LW-BUS-800A-3M", "page": 2, "voltage_v": "415", "freq_hz": "50", "capacity": "800 A", "weight_kg": 45},
            {"model": "LW-BUS-EF-800", "page": 3, "voltage_v": "415", "freq_hz": "50", "capacity": "800 A", "weight_kg": 30}]}]},
]

# ---------------------------------------------------------------- factory acceptance register (L1)
def fat(serial, tag, status, report, page, row, punch=None):
    return {"serial": serial, "tag": tag, "status": status, "report_id": report, "page": page, "row": row, "open_punch": punch or []}
fat_register = [
    fat("4471K3307", "CH-03", "SIGNED_RELEASED", "FAT-2026-088", 6, 1),
    fat("4482Q9012", "CH-04", "CONDITIONAL_HOLD", "FAT-2026-091", 11, 3,
        [{"punch_id": "FP-12", "text": "VFD control board firmware update not yet applied"}]),
    fat("VP4000-7731", "SWG-2A", "SIGNED_RELEASED", "FAT-2026-102", 4, 1),
    fat("VP4000-7732", "SWG-2B", "SIGNED_RELEASED", "FAT-2026-102", 4, 2),
    fat("VU12-A0417", "UPS-01", "SIGNED_RELEASED", "FAT-2026-110", 3, 1),
    fat("VU12-A0418", "UPS-02", "SIGNED_RELEASED", "FAT-2026-110", 3, 2),
    fat("VU12-A0419", "UPS-03", "SIGNED_RELEASED", "FAT-2026-110", 3, 3),
    fat("VU12-A0420", "UPS-04", "SIGNED_RELEASED", "FAT-2026-110", 3, 4),
    # UPS-05 / UPS-06 serials are deliberately ABSENT from the register: "no record" must never read as "released".
] + [fat(f"NA9-{5000 + i * 7:05d}", f"CRAH-{i:02d}", "SIGNED_RELEASED", "FAT-2026-120", 2 + (i - 1) // 6, 1 + (i - 1) % 6) for i in range(1, 13)]

# ---------------------------------------------------------------- drawings (sheet/grid citations)
drawings = [
    {"drawing_id": "M-301", "rev": "C", "status": "CURRENT", "title": "Level 3 Mechanical Plan", "zone_id": "L3-PR-01", "placements": [{"tag": "CH-03", "grid": "D4"}] + [{"tag": f"CRAH-{i:02d}", "grid": f"H{i}"} for i in range(1, 7)]},
    {"drawing_id": "M-401", "rev": "C", "status": "CURRENT", "title": "Level 4 Mechanical Plan", "zone_id": "L4-PR-02", "placements": [{"tag": "CH-04", "grid": "D4"}] + [{"tag": f"CRAH-{i:02d}", "grid": f"H{i}"} for i in range(7, 13)]},
    {"drawing_id": "E-201", "rev": "B", "status": "CURRENT", "title": "Level 2 Electrical Plan", "zone_id": "L2-EL-01", "placements": [{"tag": "SWG-2A", "grid": "B2"}, {"tag": "SWG-2B", "grid": "B4"}]},
    {"drawing_id": "E-211", "rev": "A", "status": "CURRENT", "title": "Level 2 UPS Hall Plan", "zone_id": "L2-UPS-01", "placements": [{"tag": f"UPS-0{i}", "grid": f"U{i}"} for i in range(1, 7)]},
]

# ---------------------------------------------------------------- schedule look-ahead + prerequisites
def ev(kind, eid, date, grade):  # a piece of field evidence backing a status
    return {"type": kind, "id": eid, "date": date, "grade": grade}
schedule = {"as_of": project["as_of"], "tasks": [
    {"task_id": "T-301", "name": "L3 plant-room chiller pad cured and signed off", "zone_id": "L3-PR-01", "status": "COMPLETE", "evidence": ev("FIELD_REPORT", "FR-1187", "2026-12-06", "B")},
    {"task_id": "T-304", "name": "Set CH-03 on L3 pad", "zone_id": "L3-PR-01", "asset_tags": ["CH-03"], "start": "2026-12-08T07:00:00+05:30",
     "prerequisites": ["T-301"], "rigging_booked": {"booking_id": "CR-221", "start": "2026-12-08T07:00:00+05:30"},
     "irreversible_after": "anchor bolting and grouting (about 2 h after set)"},
    {"task_id": "T-401", "name": "L4 plant-room chiller pad cured and signed off", "zone_id": "L4-PR-02", "status": "COMPLETE", "evidence": ev("FIELD_REPORT", "FR-1175", "2026-12-01", "B")},
    {"task_id": "T-402", "name": "Close FAT punch FP-12 on CH-04", "zone_id": "L4-PR-02", "status": "NOT_STARTED"},
    {"task_id": "T-404", "name": "Set CH-04 on L4 pad", "zone_id": "L4-PR-02", "asset_tags": ["CH-04"], "start": "2026-12-10T07:00:00+05:30",
     "prerequisites": ["T-401", "T-402"], "rigging_booked": {"booking_id": "CR-224", "start": "2026-12-10T07:00:00+05:30"},
     "irreversible_after": "anchor bolting and grouting (about 2 h after set)"},
    {"task_id": "T-210", "name": "L2 overhead cable tray complete", "zone_id": "L2-EL-01", "status": "COMPLETE", "evidence": ev("FIELD_REPORT", "FR-1190", "2026-12-06", "B")},
    {"task_id": "T-211", "name": "L2 floor channel embeds inspected", "zone_id": "L2-EL-01", "status": "COMPLETE", "evidence": ev("FIELD_REPORT", "FR-1102", "2026-11-18", "C")},   # stale on purpose
    {"task_id": "T-212", "name": "Set switchgear SWG-2A", "zone_id": "L2-EL-01", "asset_tags": ["SWG-2A"], "start": "2026-12-09T07:00:00+05:30",
     "prerequisites": ["T-210", "T-211"], "rigging_booked": {"booking_id": "CR-222", "start": "2026-12-09T07:00:00+05:30"},
     "irreversible_after": "floor anchoring and busbar joint-up"},
    {"task_id": "T-214", "name": "L2 overhead busway installed above SWG-2B bay", "zone_id": "L2-EL-01", "status": "IN_PROGRESS", "evidence": ev("FIELD_REPORT", "FR-1191", "2026-12-06", "B")},
    {"task_id": "T-213", "name": "Set switchgear SWG-2B", "zone_id": "L2-EL-01", "asset_tags": ["SWG-2B"], "start": "2026-12-11T07:00:00+05:30",
     "prerequisites": ["T-210", "T-214"], "rigging_booked": None, "irreversible_after": "floor anchoring and busbar joint-up"},
] + [
    {"task_id": f"T-23{i}", "name": f"Set UPS-0{i}", "zone_id": "L2-UPS-01", "asset_tags": [f"UPS-0{i}"], "start": f"2026-12-{11 + i // 3:02d}T07:00:00+05:30",
     "prerequisites": ["T-210"], "rigging_booked": None, "irreversible_after": "floor anchoring and DC-bus connection"}
    for i in range(1, 7)
]}

# ---------------------------------------------------------------- supplier lead-time history (SYNTHETIC, for honest range forecasts)
supplier_history = {
    "synthetic": True,
    "unit": "days_from_shortage_report_to_replacement_arrival",
    "series": {
        "Helix Thermal": {"accessory": [0, 1, 1, 2, 2, 3, 3, 3, 4, 5, 5, 6, 8, 11]},
        "Voltara Power": {"accessory": [0, 0, 1, 1, 2, 2, 3, 4, 6, 9]},
        "Nordair Systems": {"accessory": [1, 2, 2, 3]},          # n=4: too few -> must abstain
        "Linkwell Electrical": {"accessory": [0, 0, 1, 1, 1, 2, 2, 3, 3, 4, 4, 5]},
    },
}

schedule["tasks"] += [
    {"task_id": f"T-5{i:02d}", "name": f"Set CRAH-{i:02d}", "zone_id": "L3-PR-01" if i <= 6 else "L4-PR-02", "asset_tags": [f"CRAH-{i:02d}"],
     "start": "2026-12-15T07:00:00+05:30", "prerequisites": ["T-301" if i <= 6 else "T-401"], "rigging_booked": None,
     "irreversible_after": "floor anchoring and chilled-water connection"} for i in range(1, 13)]

# ---------------------------------------------------------------- change orders (Milestone 3). A change order is the record that
# SUPERSEDED a submittal revision; the engine cites it next to both revisions when a plate still matches the old one.
change_orders = [
    {"co_id": "CO-HEL-007", "date": "2026-10-14", "status": "EXECUTED", "title": "Chiller supply voltage confirmed 415 V / 50 Hz (utility letter UL-118, synthetic)",
     "affects": {"submittal_id": "SUB-23-6400", "superseded_rev": "R1", "new_rev": "R2", "po_id": "PO-2026-0814", "po_lines": [1, 2]},
     "change": {"voltage_v": {"from": "380", "to": "415"}},
     "note": "Units built to R1 (380 V) are non-conforming even though model and PO line are unchanged."},
]

# ---------------------------------------------------------------- alias bridge (Milestone 3): one row per engineering model, joining
# the identifiers each party uses for the SAME product: vendor SKU (PO), engineering model (submittal), factory model printed on the
# nameplate, functional tags (drawing). Resolution through it is exact (alnum key); a partial string that fits several assets never resolves.
alias_bridge = [
    {"bridge_id": "BR-CRAH90", "engineering_model": "NA-CRAH90", "vendor_skus": ["NA-CRAH90-CW"], "factory_models": ["NX-90CW-415"],
     "submittal_id": "SUB-23-8100", "functional_tags": [f"CRAH-{i:02d}" for i in range(1, 13)],
     "source": "Nordair cross-reference letter NA-XREF-004 (synthetic)"},
    {"bridge_id": "BR-UPS1200", "engineering_model": "VP-UPS1200", "vendor_skus": ["VP-UPS1200-415V50"], "factory_models": ["VPX-1200K-T3"],
     "submittal_id": "SUB-26-3300", "functional_tags": [f"UPS-0{i}" for i in range(1, 7)],
     "source": "Voltara catalogue cross-reference VP-XREF-12 (synthetic)"},
]

for name, obj in {"project.json": project, "change_orders.json": change_orders, "alias_bridge.json": alias_bridge, "zones.json": zones, "purchase_orders.json": purchase_orders,
                  "prior_receipts.json": prior_receipts, "submittals.json": submittals, "fat_register.json": fat_register,
                  "drawings.json": drawings, "schedule.json": schedule, "supplier_history.json": supplier_history}.items():
    dump(name, obj)
print("wrote", sorted(p.name for p in OUT.iterdir()))
