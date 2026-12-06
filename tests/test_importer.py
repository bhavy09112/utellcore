"""Importer: tolerant header mapping, honest reporting, revision/supersession/FAT-absence rules, and a full round trip
(import the non-Helios sample -> build an Engine on it -> run check_install / check_delivery / query_asset; citations verify)."""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from siteproof.engine import Engine
from siteproof.importer import import_records, main as cli_main, norm_header, safe_input_path
from siteproof.store import Store
from tests.test_engine_logic import L, R, label, plate, slip
from siteproof.perception.types import CargoObs, Quality, Read, Privacy

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "external_sample"


def write(p: Path, text: str) -> Path:
    p.write_text(text.strip() + "\n", encoding="utf-8")
    return p


def minimal(tmp: Path, po_csv: str | None = None, sched: str | None = None, zones: str | None = None) -> Path:
    d = tmp / "in"
    d.mkdir(exist_ok=True)
    write(d / "zones.csv", zones or "Zone ID,Name,Type,Covered,Crane\nRM-1,Room one,room,yes,no\nYD-1,Yard,yard,no,yes")
    write(d / "equipment.csv", sched or "Asset Tag,Model,Serial Number,PO No,PO Line,Room\nP-1,MX-1,SN-0001,PO-9,1,RM-1")
    write(d / "purchase_orders.csv", po_csv or "PO,Vendor,Line No,SKU,Ordered Qty\nPO-9,Fictional Pumps,1,MX-1-STD,1")
    return d


# ------------------------------------------------------------------ mapping
def test_header_synonyms_case_space_underscore_insensitive(tmp_path):
    assert norm_header("Qty Ord") == norm_header("qty_ord") == norm_header("QTY-ORD")
    po = "purchase_order_number , SUPPLIER_NAME, po line,Part Number,quantity_ordered,Need By\nPO-9,Fictional Pumps,1,MX-1-STD,1,2026-12-20"
    d = minimal(tmp_path, po_csv=po, sched="Equip ID,Engineering Model,S/N,PO,PO Line,Room\nP-1,MX-1,SN-0001,PO-9,1,RM-1")
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00+05:30")
    assert rep.status != "FAILED", rep.validation_errors
    m = {f.file: f.field_mappings for f in rep.files}
    assert m["purchase_orders.csv"] == {"purchase_order_number": "po_id", "SUPPLIER_NAME": "vendor", "po line": "line_no", "Part Number": "sku",
                                        "quantity_ordered": "qty_ordered", "Need By": "promised_date"}
    assert m["equipment.csv"]["Equip ID"] == "tag" and m["equipment.csv"]["S/N"] == "serial"
    s = Store(rep.out_dir)
    assert s.pos["PO-9"]["lines"][0]["qty_ordered"] == 1 and s.assets["P-1"]["serial"] == "SN-0001"


def test_unmapped_columns_are_reported_not_dropped_silently(tmp_path):
    d = minimal(tmp_path, po_csv="PO,Vendor,Line No,SKU,Ordered Qty,Buyer Mood\nPO-9,Fictional Pumps,1,MX-1-STD,1,cheerful")
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00")
    assert rep.unmapped_columns["purchase_orders.csv"] == ["Buyer Mood"]
    assert any(w.code == "UNMAPPED_COLUMNS" and w.file == "purchase_orders.csv" for w in rep.warnings)
    assert rep.status == "OK_WITH_WARNINGS"


def test_missing_required_column_is_an_error_not_a_silent_pass(tmp_path):
    d = minimal(tmp_path, po_csv="PO,Vendor,Line No,SKU\nPO-9,Fictional Pumps,1,MX-1-STD")   # no ordered quantity
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00")
    assert rep.status == "FAILED"
    e = [x for x in rep.validation_errors if x.code == "MISSING_REQUIRED_COLUMN"]
    assert e and e[0].field == "qty_ordered" and e[0].file == "purchase_orders.csv"
    assert not (tmp_path / "out" / "purchase_orders.json").exists()          # a FAILED import writes no store
    assert cli_main([str(d), "--out", str(tmp_path / "out2"), "--quiet", "--as-of", "2026-12-07T08:00:00"]) == 1   # CLI exits non-zero


def test_ambiguous_required_column_is_an_error(tmp_path):
    d = minimal(tmp_path, po_csv="PO,Vendor,Line No,SKU,Qty,Qty Ord\nPO-9,Fictional Pumps,1,MX-1-STD,1,1")
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00")
    assert rep.status == "FAILED" and any(e.code == "AMBIGUOUS_COLUMN" and e.field == "qty_ordered" for e in rep.validation_errors)


def test_bad_row_is_rejected_and_listed_never_filled(tmp_path):
    d = minimal(tmp_path, po_csv="PO,Vendor,Line No,SKU,Ordered Qty\nPO-9,Fictional Pumps,1,MX-1-STD,1\nPO-9,Fictional Pumps,2,MX-KIT,lots")
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00")
    assert rep.status == "OK_WITH_WARNINGS"
    assert [(r.file, r.row, r.codes) for r in rep.rejected_rows] == [("purchase_orders.csv", "3", ["INVALID_NUMBER"])]
    assert [ln["line_no"] for ln in Store(rep.out_dir).pos["PO-9"]["lines"]] == [1]


# ------------------------------------------------------------------ semantics
def test_change_order_uses_latest_effective_revision_and_keeps_history(tmp_path):
    po = """PO,Vendor,Line No,SKU,Ordered Qty,Promised Date,CO Rev,CO Effective
PO-9,Fictional Pumps,1,MX-1-STD,3,2026-12-20,0,
PO-9,Fictional Pumps,1,,2,2026-12-15,CO-1,2026-11-30
PO-9,Fictional Pumps,1,,5,,CO-2,2027-02-01"""
    rep = import_records([minimal(tmp_path, po_csv=po)], tmp_path / "out", as_of="2026-12-07T08:00:00")
    ln = Store(rep.out_dir).pos["PO-9"]["lines"][0]
    assert ln["qty_ordered"] == 2 and ln["promised_date"] == "2026-12-15" and ln["revision_used"] == "CO-1"
    assert ln["sku"] == "MX-1-STD" and "sku" in ln["fields_carried_forward"]
    assert [h["revision"] for h in ln["revision_history"]] == ["0", "CO-1", "CO-2"]
    assert [h["effective"] for h in ln["revision_history"]] == [True, True, False]
    used = rep.po_revisions_used[0]
    assert used["superseded_revisions"] == ["0"] and used["not_yet_effective"] == ["CO-2"]


def test_duplicate_revision_rows_exclude_the_line(tmp_path):
    po = "PO,Vendor,Line No,SKU,Ordered Qty,Rev\nPO-9,Fictional Pumps,1,MX-1-STD,3,1\nPO-9,Fictional Pumps,1,MX-1-STD,2,1"
    rep = import_records([minimal(tmp_path, po_csv=po)], tmp_path / "out", as_of="2026-12-07T08:00:00")
    assert rep.duplicate_ids and rep.duplicate_ids[0].record_type == "po_line_revision"
    assert "PO-9" not in Store(rep.out_dir).pos


def test_superseded_submittal_is_never_current(tmp_path):
    d = minimal(tmp_path, sched="Asset Tag,Model,Serial Number,PO No,PO Line,Room,Submittal\nP-1,MX-1,SN-0001,PO-9,1,RM-1,SUB-1")
    (d / "submittals.json").write_text(json.dumps([
        {"Submittal No": "SUB-1", "Rev": "1", "Status": "Approved", "Superseded": "No", "Model": "MX-1", "Voltage": "400 V", "Hz": "50"},
        {"Submittal No": "SUB-1", "Rev": "2", "Status": "Approved", "Superseded": "Yes", "Model": "MX-1", "Voltage": "415 V", "Hz": "50"},
        {"Submittal No": "SUB-2", "Rev": "1", "Approved": "yes", "Superseded": "yes", "Model": "MX-2"},
        {"Submittal No": "SUB-3", "Rev": "1", "Model": "MX-3"},          # no status, no flag -> never approved by default
    ]), encoding="utf-8")
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00")
    s = Store(rep.out_dir)
    assert s.current_rev("SUB-1")["rev"] == "R1"           # the later revision is superseded, so it is not current
    assert s.current_rev("SUB-2") is None and s.current_rev("SUB-3") is None
    assert rep.current_submittal_revisions == {"SUB-1": "R1", "SUB-2": None, "SUB-3": None}
    assert any(w.code == "MISSING_VALUE" and "SUB-3" in w.message for w in rep.warnings)


def test_absent_fat_serial_stays_absent(tmp_path):
    d = minimal(tmp_path, sched="Asset Tag,Model,Serial Number,PO No,PO Line,Room\nP-1,MX-1,SN-0001,PO-9,1,RM-1\nP-2,MX-1,SN-0002,PO-9,1,RM-1",
                po_csv="PO,Vendor,Line No,SKU,Ordered Qty\nPO-9,Fictional Pumps,1,MX-1-STD,2")
    write(d / "fat_register.csv", "Serial No,Release Status,Report\nSN-0001,Signed Released,FR-1\nSN-0009,Released,FR-1\nSN-0003,PASS,FR-1")
    rep = import_records([d], tmp_path / "out", as_of="2026-12-07T08:00:00")
    s = Store(rep.out_dir)
    assert s.fat["SN-0001"]["status"] == "SIGNED_RELEASED"
    assert "SN-0002" not in s.fat and rep.assets_without_fat_record == ["SN-0002"]
    assert s.fat["SN-0003"]["status"] == "PASS"            # unrecognised wording is kept verbatim, never upgraded to a release
    assert any(dr.record_id == "SN-0009" and dr.target_type == "asset" for dr in rep.dangling_references)


def test_path_safety():
    for bad in ("../etc/passwd", "https://example.invalid/x.csv", "\\\\server\\share\\x.csv", "no/such/file.csv", "a\x00b"):
        with pytest.raises(ValueError):
            safe_input_path(bad)
    assert safe_input_path(str(SAMPLE)) == SAMPLE.resolve()


# ------------------------------------------------------------------ the shipped sample, round trip through the engine
@pytest.fixture(scope="module")
def imported(tmp_path_factory):
    out = tmp_path_factory.mktemp("orion") / "project"
    rep = import_records([SAMPLE], out)
    return rep, out


def test_sample_report_headline(imported):
    rep, out = imported
    assert rep.status == "OK_WITH_WARNINGS" and rep.project_id == "ORION-RIDGE"
    assert rep.counts["assets"] == 5 and rep.counts["zones"] == 5 and rep.counts["fat_serials"] == 3 and rep.counts["documents"] == 1
    assert {r.row for r in rep.rejected_rows} == {"8"}                                  # the 'TBD' quantity row
    assert rep.unmapped_columns["orion_purchase_orders.csv"] == ["Buyer Notes"]
    codes = {w.code for w in rep.warnings}
    assert {"PAGE_CORRECTED_FROM_PDF", "REVISION_NOT_YET_EFFECTIVE", "PAGE_UNVERIFIABLE"} <= codes
    assert rep.assets_without_fat_record == ["QX18-20418"]
    assert any(d.record_id == "EF-07" and d.field == "zone_id" for d in rep.dangling_references)
    s = Store(out)
    item = next(i for r in s.submittals["SUB-15-7200"]["revisions"] if r["rev"] == "R2" for i in r["items"])
    assert item["page"] == 2 and s.docs.find_text(out / "documents" / "orion_submittals.pdf", 2, "Model: QT-DX180")   # real PyMuPDF page
    assert json.loads((out / "import_report.json").read_text(encoding="utf-8"))["status"] == "OK_WITH_WARNINGS"


@pytest.fixture()
def oeng(imported, tmp_path):
    _, out = imported
    h = {}
    e = Engine(store=Store(out), db_path=str(tmp_path / "orion.db"),
               perceive={"plate": lambda d: h["plate"], "slip": lambda d: h["slip"], "cargo": lambda d: h["cargo"]})
    e.h = h
    p = tmp_path / "x.png"
    Image.new("RGB", (1600, 1200)).save(p)
    e.img = str(p)
    return e


def oplate(model="QT-DX180", serial="QX18-20417", tag="R2-CU01", v="400", hz="50", zone="R2-MECH", **kw):
    f = dict(model=R(model), serial=R(serial), tag=R(tag) if tag else Read(), voltage_v=R(v), freq_hz=R(hz), phases=R("3"), zone_marker=R(zone) if zone else Read())
    f.update(kw)
    return plate(**f)


def cat(r, c):
    return next(x for x in r.checks if x.category == c)


def test_round_trip_check_install(oeng):
    oeng.h["plate"] = oplate()
    r = oeng.check_install(oeng.img, device_id="DEV-SYN-07")
    assert r.verdict == "PROCEED", r.summary
    assert r.citation_integrity == "ALL_VERIFIED" and all(c.verified for ch in r.checks for c in ch.citations)
    spec = cat(r, "SPEC")
    assert any(c.source_type == "SUBMITTAL" and c.id == "SUB-15-7200 R2" and c.ref == "Page 2" for c in spec.citations)
    assert "PDF" in spec.explanation
    assert any(c.source_type == "FAT_REPORT" and "Register fat_release_register.csv row 2" in c.ref for c in cat(r, "FAT_RELEASE").citations)
    assert r.telemetry.active_project == "ORION-RIDGE"

    oeng.h["plate"] = oplate(approval_tag=R("SUB-15-7200 R1"))                     # built to the superseded revision
    r = oeng.check_install(oeng.img, device_id="DEV-SYN-07")
    assert r.verdict == "HOLD" and cat(r, "SUBMITTAL_STATUS").status == "FAIL"

    oeng.h["plate"] = oplate(v="380")                                               # superseded R1 voltage on the plate
    assert cat(oeng.check_install(oeng.img, device_id="DEV-SYN-07"), "SPEC").status == "FAIL"

    oeng.h["plate"] = oplate(serial="QX18-20418", tag="R2-CU02")                    # FAT serial deliberately absent
    r = oeng.check_install(oeng.img, device_id="DEV-SYN-07")
    assert cat(r, "FAT_RELEASE").status == "UNKNOWN" and r.verdict == "NEEDS_HUMAN_REVIEW"

    oeng.h["plate"] = oplate(model="VT-PDU400", serial="VTP4-55102", tag="R1-PDUA", zone="R1-ELEC")   # conditional hold + open punch
    r = oeng.check_install(oeng.img, device_id="DEV-SYN-07")
    assert r.verdict == "HOLD" and cat(r, "FAT_RELEASE").status == "FAIL" and "PX-07" in cat(r, "FAT_RELEASE").observed
    assert r.citation_integrity == "ALL_VERIFIED"


def _cargo(labels):
    return CargoObs(image_id="c.jpg", quality=Quality(ok=True, blur=300, width=1600, height=1200), privacy=Privacy(), labels=labels, zone_marker=Read())


def test_round_trip_check_delivery_uses_change_order_and_opening_balance(oeng):
    oeng.h["slip"] = slip("PO-OR-1101", [L("QT-DX180-400V50", 1, ["QX18-20418"])])
    oeng.h["cargo"] = _cargo([label("QT-DX180-400V50", 1, "QX18-20418", po="PO-OR-1101")])
    r = oeng.check_delivery(oeng.img, [oeng.img], gate_id="GATE-N", driver_id="DRV-SYN-03")
    ln = r.lines[0]
    assert ln.po_ordered == 2 and ln.received_before == 1                         # CO-1 quantity + imported opening balance
    assert ln.state == "QUARANTINE_FAT" and r.verdict == "PROCEED_WITH_NOTES"     # absent FAT record is never a release
    assert ln.assigned_zone == "YARD-A" and r.citation_integrity == "ALL_VERIFIED"
    # two more units would exceed the change-order quantity (the original 3 would have allowed it)
    oeng.h["slip"] = slip("PO-OR-1101", [L("QT-DX180-400V50", 2)])
    oeng.h["cargo"] = _cargo([])
    r = oeng.check_delivery(oeng.img, [], gate_id="GATE-N", driver_id="DRV-SYN-03", manual_counts={"1": 2})
    assert r.verdict == "HOLD" and r.lines[0].state == "OVER_PO"
    with pytest.raises(ValueError):
        oeng.check_delivery(oeng.img, [], gate_id="GATE-1", driver_id="DRV-SYN-03")   # a Helios gate does not exist here


def test_round_trip_query_asset(oeng):
    q = oeng.query_asset("CU-01")
    assert q.subject["tag"] == "CU-01" and q.subject["approved_zone"] == "R2-MECH" and q.subject["submittal"] == "SUB-15-7200 R2"
    assert cat(q, "FAT_RELEASE").status == "PASS" and q.citation_integrity == "ALL_VERIFIED"
    assert q.subject["received_to_date"] == 1 and q.verdict != "PROCEED"           # received, but no fresh location sighting
    q2 = oeng.query_asset("QX18-20418")
    assert q2.subject["tag"] == "CU-02" and cat(q2, "FAT_RELEASE").status == "UNKNOWN"
    assert oeng.query_asset("CH-03").verdict == "NEEDS_HUMAN_REVIEW"               # Helios assets are not in this project


def test_mcp_import_tool_activates_isolated_project(tmp_path):
    from mcp.client.client import Client

    from siteproof.server import build
    from tests.test_mcp_server import payload

    helios = Engine(db_path=str(tmp_path / "h.db"), perceive={"plate": lambda d: oplate()})
    mcp = build(helios)
    img = tmp_path / "x.png"
    Image.new("RGB", (1600, 1200)).save(img)

    async def go():
        async with Client(mcp) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert "import_project_records" in tools
            assert getattr(tools["import_project_records"], "output_schema", None) or getattr(tools["import_project_records"], "outputSchema", None)
            bad = await c.call_tool("import_project_records", {"path": "../../etc"})
            assert getattr(bad, "is_error", None) or getattr(bad, "isError", None)
            rep = payload(await c.call_tool("import_project_records", {"path": str(SAMPLE)}))
            assert rep["status"] == "OK_WITH_WARNINGS" and rep["activated"] and rep["active_project"] == "ORION-RIDGE"
            assert Path(rep["ledger_path"]).parent == Path(rep["out_dir"]) and Path(rep["ledger_path"]) != tmp_path / "h.db"
            r = payload(await c.call_tool("check_install", {"image": str(img), "device_id": "DEV-SYN-04"}))
            assert r["verdict"] == "PROCEED" and r["telemetry"]["active_project"] == "ORION-RIDGE"
            q = payload(await c.call_tool("query_asset", {"query": "CU-01"}))
            assert q["subject"]["tag"] == "CU-01"

    asyncio.run(go())
    # Helios history is untouched by the imported project's events
    from siteproof.ledger import Ledger
    h = Ledger(Store(), tmp_path / "h.db")
    assert not h.events_for("CU-01") and h.verify_chain()
