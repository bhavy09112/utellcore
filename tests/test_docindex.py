"""DocIndex citation tests: every record in submittals.json / fat_register.json / drawings.json must be found
at exactly the stated page / row of the generated PDFs (run `uv run python scripts/make_documents.py` first)."""
from __future__ import annotations

import json
import pathlib

import pytest

from siteproof.records_index import DocIndex

ROOT = pathlib.Path(__file__).resolve().parents[1]
REC = ROOT / "data" / "helios"
DOCS = REC / "documents"
J = lambda n: json.loads((REC / n).read_text(encoding="utf-8"))

submittals, fat_register, drawings = J("submittals.json"), J("fat_register.json"), J("drawings.json")
SUB_ITEMS = [(s["submittal_id"], rv, it) for s in submittals for rv in s["revisions"] for it in rv["items"]]

pytestmark = pytest.mark.skipif(not DOCS.exists(), reason="documents not generated")


@pytest.fixture(scope="module")
def idx() -> DocIndex:
    return DocIndex(DOCS)


@pytest.mark.parametrize("sid,rv,it", SUB_ITEMS, ids=[f"{s}-{r['rev']}-{i['model']}" for s, r, i in SUB_ITEMS])
def test_submittal_item_text_on_stated_page(idx, sid, rv, it):
    f, p = rv["file"], it["page"]
    assert idx.page_count(f) >= p
    for needle in (f"Submittal: {sid}", f"Revision: {rv['rev']}", f"Status: {rv['status']}", f"Model: {it['model']}",
                   f"Voltage: {it['voltage_v']} V", f"Frequency: {it['freq_hz']} Hz", f"Capacity: {it['capacity']}",
                   f"Weight: {it['weight_kg']} kg"):
        assert idx.find_text(f, p, needle), (f, p, needle)
    # and NOT on a neighbouring page (page numbers are citations, they must be exact)
    other_pages = [q for q in range(1, idx.page_count(f) + 1) if q != p]
    assert not any(idx.find_text(f, q, f"Model: {it['model']}") for q in other_pages)


@pytest.mark.parametrize("sid,rv", [(s["submittal_id"], rv) for s in submittals for rv in s["revisions"]],
                         ids=lambda v: v if isinstance(v, str) else v["file"])
def test_extract_submittal_items_matches_records(idx, sid, rv):
    got = idx.extract_submittal_items(rv["file"])
    want = [dict(model=i["model"], voltage_v=i["voltage_v"], freq_hz=i["freq_hz"], capacity=i["capacity"],
                 weight_kg=i["weight_kg"], revision=rv["rev"], page=i["page"], submittal_id=sid, status=rv["status"])
            for i in rv["items"]]
    assert [{k: g[k] for k in want[0]} for g in got] == sorted(want, key=lambda d: d["page"])
    assert all(isinstance(g["weight_kg"], int) and isinstance(g["voltage_v"], str) for g in got)


def test_superseded_vs_approved_chiller_voltage(idx):
    r1 = idx.submittal_item("SUB-23-6400_R1.pdf", "HT-AC300", 4)
    r2 = idx.submittal_item("SUB-23-6400_R2.pdf", "HT-AC300", 4)
    assert (r1["voltage_v"], r1["status"]) == ("380", "SUPERSEDED")
    assert (r2["voltage_v"], r2["status"]) == ("415", "APPROVED")
    assert idx.submittal_item("SUB-23-6400_R2.pdf", "HT-AC300", 3) is None       # wrong page -> not found, not guessed


@pytest.mark.parametrize("rec", fat_register, ids=[r["tag"] for r in fat_register])
def test_fat_row_found_at_stated_page_and_row(idx, rec):
    f = rec["report_id"] + ".pdf"
    row = idx.fat_row(f, rec["page"], rec["row"])
    assert row, f"{f} p{rec['page']} row {rec['row']} not found"
    assert (row["serial"], row["tag"], row["status"], row["report_id"]) == (rec["serial"], rec["tag"], rec["status"], rec["report_id"])
    assert row["page"] == rec["page"] and row["row"] == rec["row"]
    assert [(p["punch_id"], p["text"]) for p in row["open_punch"]] == [(p["punch_id"], p["text"]) for p in rec["open_punch"]]
    assert idx.find_text(f, rec["page"], rec["serial"])


def test_fat_punch_text_on_091(idx):
    assert idx.find_text("FAT-2026-091.pdf", 11, "FP-12")
    assert idx.find_text("FAT-2026-091.pdf", 11, "VFD control board firmware update not yet applied")


def test_fat_rows_wrong_citations_are_empty(idx):
    assert idx.fat_row("FAT-2026-091.pdf", 11, 4) == {}          # no such row
    assert idx.fat_row("FAT-2026-091.pdf", 10, 3) == {}          # wrong page
    assert idx.fat_row("FAT-2026-091.pdf", 99, 1) == {}
    assert idx.fat_row("FAT-2026-091.pdf", 11, 0) == {}
    assert idx.fat_row("NOPE.pdf", 1, 1) == {}


def test_no_fat_record_for_twin_ups_serials(idx):
    # absence of evidence must stay absence: UPS-05/06 serials appear on no FAT register page
    for f in ("FAT-2026-110.pdf",):
        assert idx.find_pages(f, "VU12-B8812") == [] and idx.find_pages(f, "VU12-88812") == []
    serials = {r["serial"] for r in idx.fat_rows("FAT-2026-110.pdf")}
    assert serials == {"VU12-A0417", "VU12-A0418", "VU12-A0419", "VU12-A0420"}


def test_fat_rows_counts_match_register(idx):
    for rid in {r["report_id"] for r in fat_register}:
        want = {r["serial"] for r in fat_register if r["report_id"] == rid}
        got = {r["serial"] for r in idx.fat_rows(rid + ".pdf")}
        assert want <= got, (rid, want - got)


@pytest.mark.parametrize("d", drawings, ids=[d["drawing_id"] for d in drawings])
def test_drawing_sheets(idx, d):
    info = idx.drawing_info(d["drawing_id"] + ".pdf")
    assert (info["drawing_id"], info["rev"], info["title"], info["status"], info["zone_id"]) == (d["drawing_id"], d["rev"], d["title"], d["status"], d["zone_id"])
    assert info["placements"] == d["placements"]
    assert idx.find_text(d["drawing_id"] + ".pdf", 1, "SYNTHETIC")
    assert (DOCS / (d["drawing_id"] + ".png")).exists()


def test_everything_is_labelled_synthetic(idx):
    for pdf in sorted(DOCS.glob("*.pdf")):
        for p in range(1, idx.page_count(pdf.name) + 1):
            assert idx.find_text(pdf.name, p, "SYNTHETIC"), (pdf.name, p)
    assert (DOCS / "site_plan_laydown.png").exists()


def test_missing_things_are_false_not_errors(idx):
    assert idx.find_text("SUB-23-6400_R2.pdf", 4, "Model: HT-AC999") is False
    assert idx.find_text("SUB-23-6400_R2.pdf", 0, "Model") is False
    assert idx.find_text("SUB-23-6400_R2.pdf", 400, "Model") is False
    assert idx.find_text("missing.pdf", 1, "x") is False
    assert idx.find_text("SUB-23-6400_R2.pdf", 4, "") is False
    assert idx.extract_submittal_items("missing.pdf") == []
    assert idx.snippet("SUB-23-6400_R2.pdf", 4, "Voltage: 415 V")
    assert idx.snippet("SUB-23-6400_R2.pdf", 4, "Voltage: 380 V") is None
