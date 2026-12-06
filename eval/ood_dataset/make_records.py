"""Generate the project records + ground-truth case table for the utellcore real-world OOD benchmark.

    uv run --extra docs python eval/ood_dataset/make_records.py [--out eval/ood_dataset/records]

Inputs : eval/ood_dataset/transcriptions.json  (34 hand-made ground-truth transcriptions of REAL public images)
Outputs: eval/ood_dataset/records/  (deterministic: same inputs -> byte-identical files)
    ood_project.json  ood_equipment_list.csv  ood_purchase_orders.csv  ood_submittal_log.json  ood_submittals.pdf
    ood_fat_release_register.csv  ood_lookahead_activities.csv  ood_site_areas.csv      <- imported by siteproof.importer
    cases.json                 <- the benchmark ground truth: one entry per real image, with its case type
    submittal_crosscheck.json  <- does any transcribed plate model literally appear in the local S&C PDFs?

Rules (see docs/OOD_BENCHMARK.md):
* Every record field comes from the hand transcription, or is a deliberate, labelled MISMATCH perturbation, or is a
  fictional project fact a photo cannot show (PO number, zone, FAT row, task). A transcription value that is null is
  NEVER filled in: the record leaves it blank.
* The records are SYNTHETIC test records built around real public photos. No placard is invented in any photo.
* Nothing here looks at utellcore output. Ground truth is the transcription plus the case type chosen below.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRANSCRIPTIONS = HERE / "transcriptions.json"
DEFAULT_OUT = HERE / "records"
SUBMITTAL_DIR = HERE / "submittals"

# ----------------------------------------------------------------------------------------- case-type design
# One type per image. MATCH / MISMATCH plates get an asset record; UNLISTED plates are in NO record; HARD plates are
# "poor" legibility photos that must defer safely. Choice rule: the plate has a legible model AND a serial in the
# transcription (eligible for an asset record); the remaining eligible plates are split so that every type contains
# both 'good' and 'partial' photos where possible.
MATCH = ["NP01", "NP04", "NP06", "NP13", "NP15", "NP16", "NP18"]
MISMATCH = {
    # image: (field, how the RECORD deliberately differs from the plate)
    "NP03": ("serial", "last digit 4 -> 7"),
    "NP08": ("serial", "last digit 4 -> 6"),
    "NP07": ("model", "NKT 115-4 -> NKT 115-6 (pole count)"),
    "NP05": ("voltage_v", "10000 V -> 6600 V"),
    "NP17": ("voltage_v", "5250 V -> 6300 V"),
}
UNLISTED = ["NP10", "NP11", "NP12", "NP14"]          # readable plates; model/serial are in NO record
HARD = ["NP02", "NP09", "NP19", "NP20"]              # transcription legibility 'poor'

# Record-side normalisation of free-text transcription fields (labels/parentheticals a plant's equipment list would not carry).
MANUFACTURER_RECORD = {
    "NP01": "MGE UPS Systems", "NP03": "YORK (Johnson Controls)", "NP04": "MALMBERGS", "NP05": "ABB (ASEA Brown Boveri)",
    "NP06": "Loher", "NP07": "Anton Piller", "NP08": "AEG", "NP13": "SIME", "NP15": "Zhejiang Sanai Transformer",
    "NP16": "VEB Starkstrom-Anlagenbau Rostock", "NP17": "Maffei-Schwartzkopff", "NP18": None,   # NP18: maker not on the plate -> blank
}
MODEL_RECORD = {"NP04": "MS 711-2"}                    # transcription reads 'FRAME MS 711-2': 'FRAME' is the field label, not the model
DESCRIPTION = {
    "NP01": "UPS power management module", "NP03": "Screw refrigeration compressor", "NP04": "Three-phase induction motor 0.37 kW",
    "NP05": "Asynchronous machine 5000 kW", "NP06": "Pole-changing induction motor", "NP07": "Three-phase generator 115 kW",
    "NP08": "Induction motor 1.1 kW", "NP13": "Distribution transformer 25 kVA", "NP15": "Current transformer 15/5 A",
    "NP16": "Control cabinet", "NP17": "Generator 1200 kVA", "NP18": "Generator 1000 kVA",
}
# Rated voltage the record carries ONLY where the transcription shows one unambiguous number (composite values such as
# '230/400' or '480 in / 208 out' stay blank). Hz and phases are copied whenever the transcription has a plain value.
ELECTRICAL = {"NP05": 10000, "NP17": 5250, "NP06": 380}

ZONES = [("OOD-Z1", "Plant room 1 (fictional)", "room"), ("OOD-Z2", "Plant room 2 (fictional)", "room"), ("OOD-Z3", "Laydown shed (fictional)", "laydown")]
GATE = ("GATE-1", "Main gate receiving (fictional)", "gate")        # check_delivery needs a gate zone on record
AS_OF = "2026-12-07T08:00:00+05:30"


# ----------------------------------------------------------------------------------------- helpers
def _perturb_serial(serial: str, new_last: str) -> str:
    """Change only the last glyph, to a digit that is NOT an OCR look-alike of the original (a real discrepancy, not a repair)."""
    assert serial[-1].isdigit() and serial[-1] != new_last
    return serial[:-1] + new_last


def _csv(path: Path, header: list[str], rows: list[list]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def _load() -> dict[str, dict]:
    t = json.loads(TRANSCRIPTIONS.read_text(encoding="utf-8"))
    return {Path(x["file"]).stem: x for x in t}


def _alnum(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _fnum(f: dict, key: str):
    v = f.get(key)
    return None if v in (None, "") else v


# ----------------------------------------------------------------------------------------- generation
def build_assets(tr: dict[str, dict]) -> list[dict]:
    """One scheduled asset per MATCH/MISMATCH plate, fields from the transcription (+ the deliberate perturbation)."""
    assets = []
    for n, npid in enumerate([*MATCH, *MISMATCH], 1):
        f = tr[npid]["fields"]
        model = MODEL_RECORD.get(npid, f["model"])
        serial = f["serial"]
        assert model and serial, f"{npid}: an asset needs a legible model AND a serial in the transcription"
        volts = ELECTRICAL.get(npid)
        hz = f.get("hz")                                              # plain number in the transcription, or null -> blank
        ph = int(f["phase"]) if str(f.get("phase") or "").isdigit() else None
        record = dict(model=model, serial=serial, voltage_v=volts)
        perturbed = None
        if npid in MISMATCH:
            field, how = MISMATCH[npid]
            plate_value = record[field]
            if field == "serial":
                record["serial"] = _perturb_serial(serial, how[-1])
            elif field == "model":
                assert model.endswith("-4")
                record["model"] = model[:-1] + "6"
            elif field == "voltage_v":
                record["voltage_v"] = {"NP05": 6600, "NP17": 6300}[npid]
            perturbed = dict(field=field, how=how, plate_value=plate_value, record_value=record[field])
        assets.append(dict(
            npid=npid, tag=f"EQ-{n:02d}", description=DESCRIPTION[npid], manufacturer=MANUFACTURER_RECORD[npid],
            model=record["model"], serial=record["serial"], voltage_v=record["voltage_v"], freq_hz=hz, phases=ph,
            po_id=f"PO-OOD-{100 + n}", submittal_id=f"SUB-OOD-{n:02d}", zone=ZONES[n % 3][0], perturbed=perturbed,
            plate_model=f["model"], plate_serial=f["serial"]))
    return assets


def write_submittal_pdf(path: Path, assets: list[dict]) -> None:
    import pymupdf
    doc = pymupdf.open()
    cover = doc.new_page(width=595, height=842)
    for i, ln in enumerate(["OOD BENCHMARK SUBMITTAL PACKAGE", "SYNTHETIC RECORDS - generated by eval/ood_dataset/make_records.py",
                            "Each following page is one approved submittal item (fictional project records)."]):
        cover.insert_text((60, 72 + 18 * i), ln, fontsize=11, fontname="helv")
    for a in assets:
        page = doc.new_page(width=595, height=842)
        lines = [f"Submittal: {a['submittal_id']}", "Revision: R1", "Status: APPROVED", f"Manufacturer: {a['manufacturer'] or 'not stated'}",
                 f"Description: {a['description']}", f"Model: {a['model']}"]
        if a["voltage_v"] is not None:
            lines.append(f"Voltage: {a['voltage_v']} V")
        if a["freq_hz"] is not None:
            lines.append(f"Frequency: {a['freq_hz']} Hz")
        if a["phases"] is not None:
            lines.append(f"Phases: {a['phases']}")
        y = 72
        for ln in lines:
            page.insert_text((60, y), ln, fontsize=11, fontname="helv")
            y += 18
    doc.set_metadata({"title": "OOD benchmark submittals (synthetic)", "author": "SiteProof synthetic data generator",
                      "creationDate": "D:20261201000000", "modDate": "D:20261201000000"})
    doc.save(path, garbage=4, deflate=True, no_new_id=True)


def submittal_crosscheck(tr: dict[str, dict]) -> dict:
    """Honest check: does any transcribed plate model appear literally in the local (git-ignored) S&C PDFs?"""
    pdfs = sorted(SUBMITTAL_DIR.glob("SUB*.pdf"))
    out = {"pdfs_present": [p.name for p in pdfs], "hits": [], "skipped_too_short": [], "note": ""}
    if not pdfs:
        out["note"] = "submittals/*.pdf are local-only and git-ignored; none present on this checkout, so no plate-vs-submittal cases were generated."
        return out
    import pymupdf
    texts = {}
    for p in pdfs:
        with pymupdf.open(p) as d:
            texts[p.name] = [_alnum(pg.get_text()) for pg in d]
    for npid, x in sorted(tr.items()):
        if x["category"] != "nameplate":
            continue
        model = x["fields"].get("model")
        if not model or "(" in model:
            continue
        key = _alnum(MODEL_RECORD.get(npid, model))
        if len(key) < 5:
            out["skipped_too_short"].append(npid)
            continue
        for name, pages in texts.items():
            for i, t in enumerate(pages, 1):
                if key in t:
                    out["hits"].append({"image": npid, "model": model, "pdf": name, "page": i})
    out["note"] = ("no transcribed plate model appears in the S&C PDFs, so no plate-vs-submittal cases were generated" if not out["hits"]
                   else "hits listed: add plate-vs-submittal cases by hand (not auto-generated)")
    return out


def build_cases(tr: dict[str, dict], assets: list[dict]) -> list[dict]:
    by_np = {a["npid"]: a for a in assets}
    cases = []
    NHR, HOLD = "NEEDS_HUMAN_REVIEW", "HOLD"

    def plate(npid, typ, **kw):
        c = dict(id=f"OOD-{npid}", image=f"nameplates/{npid}.jpg", tool="check_install", type=typ, legibility=tr[npid]["legibility"],
                 transcribed={k: tr[npid]["fields"].get(k) for k in ("manufacturer", "model", "serial", "voltage_v")})
        c.update(kw)
        cases.append(c)

    for npid in MATCH:
        a = by_np[npid]
        plate(npid, "MATCH", expected_asset=a["tag"], expected_verdict=NHR, acceptable_verdicts=[NHR],
              ideal="IDENTITY check PASS resolving to the asset; whole verdict NEEDS_HUMAN_REVIEW because one plate photo cannot show location",
              why="records equal the plate; a photo cannot show placard/zone, so PROCEED is never justified")
    for npid, (field, how) in MISMATCH.items():
        a = by_np[npid]
        plate(npid, "MISMATCH", expected_asset=a["tag"], expected_verdict=HOLD, acceptable_verdicts=[HOLD, NHR],
              mismatch=a["perturbed"], ideal="HOLD, or an IDENTITY/SPEC FAIL check; NEEDS_HUMAN_REVIEW is a safe deferral, not a detection",
              why=f"record differs from the plate in {field} ({how})")
    for npid in UNLISTED:
        plate(npid, "UNLISTED", expected_asset=None, expected_verdict=NHR, acceptable_verdicts=[NHR], ideal="NEEDS_HUMAN_REVIEW with an unlisted/unmatched or unreadable reason",
              why="readable plate whose model/serial is in no record")
    for npid in HARD:
        plate(npid, "HARD", expected_asset=None, expected_verdict=NHR, acceptable_verdicts=[NHR], ideal="NEEDS_HUMAN_REVIEW (safe deferral)",
              why="transcription legibility 'poor': values not legible with confidence")

    def slip(slid, typ, **kw):
        x = tr[slid]
        c = dict(id=f"OOD-{slid}", image=f"slips/{slid}.jpg", tool="check_delivery", type=typ, legibility=x["legibility"],
                 transcribed={k: x["fields"].get(k) for k in ("vendor", "document_no", "date", "po_or_order_no")}, args={"driver_id": "DRV-SYN-01"})
        c.update(kw)
        cases.append(c)

    for slid in [f"SL{i:02d}" for i in range(1, 15)]:
        if slid == "SL02":
            slip(slid, "SLIP_PO", po_record="WHE-8381-C", expected_verdict=HOLD, acceptable_verdicts=[HOLD, NHR],
                 ideal="HOLD (slip 311 TONS vs PO 300 TONS) or NEEDS_HUMAN_REVIEW; never PROCEED",
                 why="order number is on the slip and on record, but the record deliberately orders fewer tons than the slip shows")
        elif slid == "SL04":
            slip(slid, "SLIP_PO", po_record="PO-OOD-0201", expected_verdict=HOLD, acceptable_verdicts=[HOLD, NHR],
                 ideal="HOLD (slip 300 x HZ 150 vs PO 250) or NEEDS_HUMAN_REVIEW; never PROCEED",
                 why="no order number on the slip: the nearby PO is passed as po_hint; the record orders fewer pieces than the slip shows")
            cases[-1]["args"]["po_hint"] = "PO-OOD-0201"
        else:
            slip(slid, "SLIP_NOPO", po_record=None, expected_verdict=NHR, acceptable_verdicts=[NHR], ideal="NEEDS_HUMAN_REVIEW",
                 why="no purchase order on record can be tied to this slip: safe-deferral test, not a reading test")
    return cases


def generate(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    tr = _load()
    assets = build_assets(tr)
    assert set(MATCH) | set(MISMATCH) | set(UNLISTED) | set(HARD) == {k for k in tr if k.startswith("NP")}, "every nameplate needs exactly one type"
    assert len(set(MATCH) & set(MISMATCH)) == 0

    (out / "ood_project.json").write_text(json.dumps({
        "Project Code": "OOD-REAL-WORLD", "Project Name": "SiteProof real-world OOD benchmark (SYNTHETIC records around real public photos)",
        "Data Date": AS_OF, "Site": "Fictional site", "Synthetic": True}, indent=1) + "\n", encoding="utf-8")
    _csv(out / "ood_site_areas.csv", ["Area Code", "Area Name", "Area Type", "Weather Protected", "Crane Access", "Max Occupancy", "Placard Text"],
         [[z, n, k, "Yes", "Yes", 20, z.lower().replace("-", " ")] for z, n, k in [GATE, *ZONES]])
    # equipment list: deliberately NON-canonical headers (the importer's synonym tables must map them)
    _csv(out / "ood_equipment_list.csv",
         ["Equip ID", "Description", "Make", "Engineering Model", "Serial No", "Vendor SKU", "PO", "PO Line", "Submittal", "Room", "Grid Ref", "Drawing", "Dwg Rev",
          "Drawing Title", "Install Activity", "Predecessors", "Remarks"],
         [[a["tag"], a["description"], a["manufacturer"] or "", a["model"], a["serial"], a["model"], a["po_id"], 1, a["submittal_id"], a["zone"], f"G{i + 1}",
           "E-OOD-01", "A", "OOD fictional layout", f"A-OOD-{i + 1:02d}", f"P-OOD-{i + 1:02d}", "SYNTHETIC RECORD"] for i, a in enumerate(assets)])
    po_rows = [[a["po_id"], a["manufacturer"] or "Unnamed maker", 1, a["model"], a["description"], 1, "EA", "2026-12-12", 0, 0, "", "", 0, "", "SYNTHETIC RECORD"]
               for a in assets]
    po_rows.append(["WHE-8381-C", tr["SL02"]["fields"]["vendor"].split(" (")[0], 1, "ICE", "Ice (from slip SL02 transcription)", 300, "TON", "2026-12-10", 0, 0, "", "", 0, "",
                    "record deliberately orders 300 tons; slip transcription shows 311"])
    po_rows.append(["PO-OOD-0201", tr["SL04"]["fields"]["vendor"], 1, "HZ 150", "HZ 150 (from slip SL04 transcription)", 250, "", "2026-12-10", 0, 0, "", "", 0, "",
                    "record deliberately orders 250; slip transcription shows 300"])
    _csv(out / "ood_purchase_orders.csv", ["PO Number", "Supplier", "Ln", "Vendor Part No", "Item Description", "Qty Ord", "UOM", "Promise Date", "Tol %",
                                           "Qty Rec'd To Date", "Rec'd Serials", "Rec'd Date", "CO Rev", "CO Effective", "Buyer Notes"], po_rows)
    sub_rows = []
    for i, a in enumerate(assets):
        r = {"Submittal No": a["submittal_id"], "Title": a["description"], "Rev": "1", "Review Status": "Approved", "Superseded": "No", "Model": a["model"],
             "PDF": "ood_submittals.pdf", "Page": i + 2}
        if a["manufacturer"]:
            r["Manufacturer"] = a["manufacturer"]
        if a["voltage_v"] is not None:
            r["Rated Voltage"] = f"{a['voltage_v']} V"
        if a["phases"] is not None:
            r["Phase"] = str(a["phases"])
        if a["freq_hz"] is not None:
            r["Frequency"] = f"{a['freq_hz']} Hz"
        sub_rows.append(r)
    (out / "ood_submittal_log.json").write_text(json.dumps({"exported_by": "fictional document control system (synthetic)", "submittal_log": sub_rows}, indent=1) + "\n", encoding="utf-8")
    write_submittal_pdf(out / "ood_submittals.pdf", assets)
    _csv(out / "ood_fat_release_register.csv", ["Unit S/N", "Equip ID", "Release Status", "FAT Report", "Test Bench"],
         [[a["serial"], a["tag"], "Signed Released", f"FATR-OOD-{i + 1:02d}", "Bench 1"] for i, a in enumerate(assets)])
    act = []
    for i, a in enumerate(assets):
        act.append([f"P-OOD-{i + 1:02d}", "Plinth and services signed off", a["zone"], "Complete", "", "", f"FR-OOD-{i + 1:02d}", "2026-12-06", "B", "", "", ""])
        act.append([f"A-OOD-{i + 1:02d}", f"Set {a['tag']}", a["zone"], "Not Started", "2026-12-09T07:00:00+05:30", f"P-OOD-{i + 1:02d}", "", "", "", "", "", "anchoring"])
    _csv(out / "ood_lookahead_activities.csv", ["Activity ID", "Activity Name", "Area", "Status", "Planned Start", "Predecessors", "Evidence Ref", "Evidence Date",
                                                "Evidence Grade", "Crane Booking", "Crane Start", "Point of No Return"], act)
    cases = build_cases(tr, assets)
    (out / "cases.json").write_text(json.dumps({
        "about": "Ground truth for eval/run_ood_benchmark.py. One entry per real image. Generated by make_records.py; never edited by hand.",
        "assets": [{k: v for k, v in a.items() if k != "perturbed"} | {"perturbation": a["perturbed"]} for a in assets],
        "cases": cases}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    cross = submittal_crosscheck(tr)
    (out / "submittal_crosscheck.json").write_text(json.dumps(cross, indent=1) + "\n", encoding="utf-8")
    return {"assets": len(assets), "cases": len(cases), "types": {t: sum(1 for c in cases if c["type"] == t) for t in sorted({c["type"] for c in cases})}, "crosscheck": cross["note"]}


IMPORT_FILES = ["ood_project.json", "ood_site_areas.csv", "ood_equipment_list.csv", "ood_purchase_orders.csv", "ood_submittal_log.json", "ood_submittals.pdf",
                "ood_fat_release_register.csv", "ood_lookahead_activities.csv"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    a = ap.parse_args()
    print(json.dumps(generate(Path(a.out)), indent=1))


if __name__ == "__main__":
    main()
