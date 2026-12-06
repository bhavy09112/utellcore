"""Generate the SYNTHETIC paperwork for Project Helios: submittal PDFs, FAT report PDFs, drawing sheets, laydown site plan.

Everything is invented by the utellcore team (fictional vendors/models/serials). Every page carries a diagonal
"SYNTHETIC - FICTIONAL VENDOR" watermark and a footer. Text is real, selectable text (reportlab) so PyMuPDF can read it.
Inputs (read-only): data/helios/*.json, equipment_schedule.csv.   Output: data/helios/documents/
Deterministic: reportlab invariant mode + seeded RNG.
Run:  uv run python scripts/make_documents.py
"""
from __future__ import annotations
import csv, json, math, pathlib, random
from reportlab.lib.pagesizes import A4, A3, landscape
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas as rl_canvas

ROOT = pathlib.Path(__file__).resolve().parents[1]
REC = ROOT / "data" / "helios"
OUT = REC / "documents"
OUT.mkdir(parents=True, exist_ok=True)

J = lambda n: json.loads((REC / n).read_text(encoding="utf-8"))
project, zones, pos = J("project.json"), J("zones.json"), J("purchase_orders.json")
submittals, fat_register, drawings = J("submittals.json"), J("fat_register.json"), J("drawings.json")
with open(REC / "equipment_schedule.csv", encoding="utf-8") as f:
    assets = list(csv.DictReader(f))

PW, PH = A4
SYN = "SYNTHETIC DOCUMENT - FICTIONAL VENDOR - NOT FOR CONSTRUCTION - Project Helios (synthetic sample)"
# model -> info drawn from the purchase orders (vendor, description, PO line, tags)
MODEL_INFO: dict[str, dict] = {}
for po in pos:
    for ln in po["lines"]:
        # description WITHOUT the supply-voltage suffix: item pages must carry exactly one voltage (the Voltage: line)
        MODEL_INFO.setdefault(ln["model"], dict(vendor=po["vendor"], desc=ln["description"].split(",")[0].split(" (")[0], po=po["po_id"], line=ln["line_no"],
                                                tags=ln["asset_tags"], sku=ln["sku"]))
VENDOR_OF_SUB = {"SUB-23-6400": "Helix Thermal", "SUB-26-2400": "Voltara Power", "SUB-26-3300": "Voltara Power",
                 "SUB-23-8100": "Nordair Systems", "SUB-26-4100": "Linkwell Electrical"}
REV_DATE = {("SUB-23-6400", "R1"): "2026-08-12", ("SUB-23-6400", "R2"): "2026-10-02", ("SUB-26-2400", "R1"): "2026-09-04",
            ("SUB-26-3300", "R2"): "2026-10-21", ("SUB-23-8100", "R1"): "2026-09-15", ("SUB-26-4100", "R1"): "2026-09-29"}


# ------------------------------------------------------------------ shared drawing helpers
def new_canvas(path: pathlib.Path, size, title: str) -> rl_canvas.Canvas:
    c = rl_canvas.Canvas(str(path), pagesize=size, invariant=1, pageCompression=1)
    c.setTitle(title); c.setAuthor("utellcore synthetic dataset"); c.setSubject("SYNTHETIC - fictional vendor - Project Helios")
    return c


def watermark(c, w, h):
    c.saveState(); c.setFillGray(0.90); c.setFont("Helvetica-Bold", 40); c.translate(w / 2, h / 2); c.rotate(35)
    c.drawCentredString(0, 0, "SYNTHETIC - FICTIONAL VENDOR"); c.restoreState()


def footer(c, w, label, page, total):
    c.saveState(); c.setFont("Helvetica", 6.5); c.setFillGray(0.35)
    c.drawString(36, 22, SYN); c.drawRightString(w - 36, 22, f"{label}  |  Page {page} of {total}")
    c.setStrokeGray(0.6); c.line(36, 32, w - 36, 32); c.restoreState()


def paragraph(c, text, x, y, width, font="Helvetica", size=9, lead=12):
    c.setFont(font, size)
    for ln in simpleSplit(text, font, size, width):
        c.drawString(x, y, ln); y -= lead
    return y


def table(c, x, y, widths, rows, header=None, size=8.5, rh=17):
    """rows: list of list[str]; every cell is ONE drawString (selectable). Returns y below the table."""
    def row(cells, y, bold=False, shade=False):
        if shade:
            c.saveState(); c.setFillGray(0.88); c.rect(x, y - rh + 4, sum(widths), rh, stroke=0, fill=1); c.restoreState()
        c.rect(x, y - rh + 4, sum(widths), rh, stroke=1, fill=0)
        cx = x
        for wd, cell in zip(widths, cells):
            c.setFont("Helvetica-Bold" if bold else "Helvetica", size); c.drawString(cx + 4, y - rh + 9, str(cell)); cx += wd
        cx = x
        for wd in widths[:-1]:
            cx += wd; c.line(cx, y + 4, cx, y - rh + 4)
        return y - rh
    c.setLineWidth(0.5)
    if header:
        y = row(header, y, bold=True, shade=True)
    for r in rows:
        y = row(r, y)
    return y


# ------------------------------------------------------------------ submittal PDFs
NOTES = [
    "All dimensions, ratings and weights are nominal and subject to the tolerances in the vendor's standard product data.",
    "Equipment is submitted for review of general conformance with the design concept; review does not relieve the supplier of responsibility for compliance with the contract documents.",
    "Supply conditions are as stated on the item data pages. Any deviation must be raised through a new submittal revision before release for manufacture.",
    "Nameplate data shall match the approved item data page; mismatches are to be reported at receiving and the equipment held pending engineer's disposition.",
    "Finish, enclosure rating and accessories are per the project specification section referenced on the cover page.",
]


def _stamp(c, status, x, y, w=180, h=56, size=22):
    ok = status == "APPROVED"
    col = (0.1, 0.5, 0.2) if ok else (0.75, 0.1, 0.1)
    c.saveState(); c.setStrokeColorRGB(*col); c.setFillColorRGB(*col); c.setLineWidth(3)
    c.roundRect(x, y, w, h, 6); c.setFont("Helvetica-Bold", size); c.drawCentredString(x + w / 2, y + h / 2 - 7, status); c.restoreState()


def submittal_cover(c, sid, title, rev, status, vendor, pages, items, w, h):
    c.setFont("Helvetica-Bold", 22); c.drawString(50, h - 90, "SUBMITTAL TRANSMITTAL")
    c.setFont("Helvetica", 11); c.drawString(50, h - 112, project["name"])
    rows = [["Submittal no.", sid], ["Title", title], ["Submittal revision", rev], ["Review status", status],
            ["Manufacturer", vendor + " (fictional)"], ["Date issued", REV_DATE[(sid, rev)]], ["Pages", str(pages)],
            ["Review code", {"APPROVED": "A - approved as submitted", "SUPERSEDED": "X - superseded, do not use"}[status]]]
    y = table(c, 50, h - 150, [150, 330], rows, size=10, rh=22)
    _stamp(c, status, 340, y - 90)
    y -= 130
    c.setFont("Helvetica-Bold", 10); c.drawString(50, y, "Items in this submittal"); y -= 16
    for it in items:
        c.setFont("Helvetica", 10); c.drawString(60, y, f"Item data sheet for {it['model']} - page {it['page']}"); y -= 14
    y -= 14
    if status == "SUPERSEDED":
        paragraph(c, "This revision has been superseded by a later revision of the same submittal. The data on its item pages is retained "
                  "for record only and must not be used to check delivered equipment.", 50, y, 480, "Helvetica-Bold", 10, 14)
    elif rev != "R1":
        paragraph(c, "Revision note: item data pages were revised to reflect the project supply conditions following the review comments; "
                  "the earlier revision is superseded.", 50, y, 480, "Helvetica", 10, 14)


def submittal_toc(c, sid, rev, items, w, h):
    c.setFont("Helvetica-Bold", 16); c.drawString(50, h - 80, "Table of contents and submittal register")
    y = h - 120
    for i, t in enumerate(["Transmittal and review status", "Table of contents", "Item data sheets", "General notes and conditions"], 1):
        c.setFont("Helvetica", 10); c.drawString(60, y, f"{i}.  {t}"); y -= 16
    y -= 10
    for it in items:
        c.drawString(60, y, f"Item data sheet - {it['model']} ................................ page {it['page']}"); y -= 15
    y -= 14
    paragraph(c, "Submittal reviewed against specification section 23/26 requirements. Reviewer comments are recorded on the transmittal page. "
                 "Each item data sheet contains the electrical supply, capacity and shipping weight used to check nameplates at receiving.",
              50, y, 480, size=10, lead=14)


def submittal_item(c, sid, rev, status, it, idx, n, vendor, w, h):
    info = MODEL_INFO[it["model"]]
    c.setFillColorRGB(0.12, 0.2, 0.45); c.rect(0, h - 62, w, 62, stroke=0, fill=1); c.setFillGray(1)
    c.setFont("Helvetica-Bold", 16); c.drawString(36, h - 30, vendor.upper() + " (FICTIONAL)")
    c.setFont("Helvetica", 10); c.drawString(36, h - 48, "Product data submittal - equipment item data sheet"); c.setFillGray(0)
    c.setFont("Helvetica-Bold", 12); c.drawString(50, h - 95, f"Submittal: {sid}")
    c.setFont("Helvetica", 11)
    c.drawString(50, h - 113, f"Revision: {rev}"); c.drawString(200, h - 113, f"Status: {status}")
    c.setFont("Helvetica", 9)
    c.drawString(50, h - 130, f"Item {idx} of {n} in this submittal. Applies to PO {info['po']} line {info['line']}"
                 + (f"; tags {', '.join(info['tags'])}." if info["tags"] else "."))
    # spec table: every row is ONE selectable string 'Key: Value'
    spec = [f"Model: {it['model']}", f"Description: {info['desc']}", f"Manufacturer: {vendor}",
            f"Voltage: {it['voltage_v']} V", f"Frequency: {it['freq_hz']} Hz", "Phases: 3", f"Capacity: {it['capacity']}",
            f"Weight: {it['weight_kg']} kg"]
    y = h - 160
    c.setFont("Helvetica-Bold", 10); c.drawString(50, y, "SPECIFICATION DATA"); y -= 8
    c.setLineWidth(0.6)
    top_tbl = y
    for s in spec:
        c.rect(50, y - 20, 360, 20); c.setFont("Helvetica", 11); c.drawString(58, y - 14, s); y -= 20
    # equipment outline sketch (decorative)
    c.saveState(); c.setStrokeGray(0.4); sx, sy = 430, top_tbl - 90
    c.rect(sx, sy, 110, 70); c.line(sx, sy + 40, sx + 110, sy + 40); c.circle(sx + 25, sy + 20, 9); c.circle(sx + 85, sy + 20, 9)
    c.setFont("Helvetica", 6); c.drawString(sx + 2, sy - 8, "Outline sketch - not to scale"); c.restoreState()
    y -= 24
    c.setFont("Helvetica-Bold", 10); c.drawString(50, y, "REVIEW NOTES"); y -= 14
    for t in ["Ratings are at the design conditions stated in the specification section.",
              "Shipping weight excludes pallets and transit bracing.",
              "Nameplate data shall correspond to this data sheet; the review stamp on the transmittal page governs its validity."]:
        y = paragraph(c, "- " + t, 56, y, 470, size=9, lead=12)
    if status == "SUPERSEDED":
        c.saveState(); c.setFillColorRGB(0.75, 0.1, 0.1); c.setStrokeColorRGB(0.75, 0.1, 0.1); c.setLineWidth(2.5)
        c.roundRect(270, 120, 270, 44, 5); c.setFont("Helvetica-Bold", 17); c.drawCentredString(405, 135, "SUPERSEDED - DO NOT USE"); c.restoreState()


def submittal_notes(c, sid, rev, w, h):
    c.setFont("Helvetica-Bold", 16); c.drawString(50, h - 80, "General notes and conditions")
    y = h - 115
    for i, t in enumerate(NOTES, 1):
        y = paragraph(c, f"{i}. {t}", 50, y, 490, size=10, lead=14) - 6
    y -= 10
    c.setFont("Helvetica-Bold", 10); c.drawString(50, y, "Review stamp log"); y -= 6
    table(c, 50, y, [90, 90, 300], [[rev, REV_DATE[(sid, rev)], "Reviewed by project engineer (synthetic reviewer id QA-SYN-02)"]],
          header=["Revision", "Date", "Remark"], size=9)


def make_submittal(sub, rv):
    sid, rev, status, items = sub["submittal_id"], rv["rev"], rv["status"], rv["items"]
    vendor = VENDOR_OF_SUB[sid]
    total = max(it["page"] for it in items) + 1          # one trailing notes page
    pages: dict[int, tuple] = {}
    for i, it in enumerate(sorted(items, key=lambda x: x["page"]), 1):
        pages[it["page"]] = ("item", it, i)
    pages[1] = ("cover",)
    pages[total] = ("notes",)
    for p in range(1, total + 1):
        pages.setdefault(p, ("toc",))
    c = new_canvas(OUT / rv["file"], A4, f"{sid} {rev} - {sub['title']} (SYNTHETIC)")
    for p in range(1, total + 1):
        watermark(c, PW, PH)
        kind = pages[p]
        if kind[0] == "cover":
            submittal_cover(c, sid, sub["title"], rev, status, vendor, total, items, PW, PH)
        elif kind[0] == "toc":
            submittal_toc(c, sid, rev, items, PW, PH)
        elif kind[0] == "item":
            submittal_item(c, sid, rev, status, kind[1], kind[2], len(items), vendor, PW, PH)
        else:
            submittal_notes(c, sid, rev, PW, PH)
        footer(c, PW, f"{sid} {rev}", p, total)
        c.showPage()
    c.save()


# ------------------------------------------------------------------ FAT report PDFs
FAT_DATES = {"FAT-2026-088": "2026-09-22", "FAT-2026-091": "2026-10-14", "FAT-2026-102": "2026-10-28",
             "FAT-2026-110": "2026-11-12", "FAT-2026-120": "2026-11-20"}
CATEGORY = {"FAT-2026-088": "chiller", "FAT-2026-091": "chiller", "FAT-2026-102": "switchgear", "FAT-2026-110": "ups", "FAT-2026-120": "crah"}
FAT_MODEL = {"FAT-2026-088": "HT-AC250", "FAT-2026-091": "HT-AC300", "FAT-2026-102": "VP-SG4000", "FAT-2026-110": "VP-UPS1200", "FAT-2026-120": "NA-CRAH90"}
TESTS = {
    "chiller": [("Refrigerant circuit pressure test", "pressure hold, 24 h"), ("Helium leak test", "<= 5 g/yr"), ("Insulation resistance", ">= 1 Mohm"),
                ("Compressor run test", "no trips, 4 h"), ("Capacity verification", "per datasheet +/- 3 %"), ("Sound pressure @ 1 m", "<= 82 dBA"),
                ("Vibration (compressor)", "<= 4.5 mm/s"), ("Control panel / BMS points", "100 % verified")],
    "switchgear": [("Power-frequency withstand", "per IEC, 1 min"), ("Insulation resistance", ">= 100 Mohm"), ("Main busbar contact resistance", "<= 25 uohm"),
                   ("Mechanical interlock operation", "all sequences"), ("Protection relay secondary injection", "within tolerance"),
                   ("CT ratio / polarity", "verified"), ("Temperature-rise (type-test reference)", "within limits"), ("Painted finish / IP check", "pass")],
    "ups": [("Input/output voltage regulation", "+/- 1 %"), ("Efficiency at 50 / 100 % load", ">= 96.5 %"), ("Transfer to battery", "no output break"),
            ("Output THD (linear load)", "<= 2 %"), ("Overload capability", "125 % for 10 min"), ("Alarm and comms check", "all points"),
            ("Insulation resistance", ">= 1 Mohm"), ("Burn-in", "8 h no faults")],
    "crah": [("Airflow at rated static", "per datasheet +/- 5 %"), ("Fan motor current", "<= nameplate"), ("Chilled-water coil pressure test", "hold, 1 h"),
             ("Valve stroke and BMS points", "verified"), ("Sound pressure @ 1 m", "<= 70 dBA"), ("Insulation resistance", ">= 1 Mohm"),
             ("Vibration (fan assembly)", "<= 2.8 mm/s"), ("Leak / drain pan check", "pass")],
}
GENERIC_TITLES = ["Test equipment and calibration", "Functional and performance tests", "Electrical tests and checks", "Controls verification"]
FAT_PLAN = {
    "FAT-2026-088": ["cover", "scope", "tests:Test equipment and calibration", "tests:Refrigerant circuit pressure and leak tests",
                     "tests:Electrical tests and run performance", "register", "signoff"],
    "FAT-2026-091": ["cover", "scope", "tests:Test equipment and calibration", "tests:Visual and dimensional inspection",
                     "tests:Refrigerant circuit pressure and leak tests", "tests:Electrical insulation and dielectric tests",
                     "tests:Run test - compressor and fan performance", "tests:Vibration and sound measurements",
                     "tests:Controls and BMS point-to-point", "tests:VFD and controller firmware verification", "register", "signoff"],
    "FAT-2026-102": ["cover", "scope", "tests:Dielectric and protection tests", "register", "signoff"],
    "FAT-2026-110": ["cover", "tests:Functional and performance tests", "register", "signoff"],
    "FAT-2026-120": ["cover", "register", "register", "signoff"],
}


def make_fat(rid: str):
    rows = [r for r in fat_register if r["report_id"] == rid]
    plan = FAT_PLAN[rid]
    reg_pages = sorted({r["page"] for r in rows})
    assert all(plan[p - 1] == "register" for p in reg_pages), (rid, plan, reg_pages)
    first_reg = min(reg_pages)
    cat = CATEGORY[rid]
    rng = random.Random(f"fat-{rid}")
    model_for = FAT_MODEL[rid]
    vendor, po = MODEL_INFO[model_for]["vendor"], MODEL_INFO[model_for]["po"]
    c = new_canvas(OUT / f"{rid}.pdf", A4, f"{rid} Factory Acceptance Test report (SYNTHETIC)")
    for p, kind in enumerate(plan, 1):
        watermark(c, PW, PH)
        c.setFillColorRGB(0.12, 0.2, 0.45); c.rect(0, PH - 50, PW, 50, stroke=0, fill=1); c.setFillGray(1)
        c.setFont("Helvetica-Bold", 13); c.drawString(36, PH - 30, f"{vendor.upper()} (FICTIONAL) - FACTORY ACCEPTANCE TEST REPORT")
        c.setFont("Helvetica", 9); c.drawRightString(PW - 36, PH - 30, rid); c.setFillGray(0)
        y = PH - 85
        if kind == "cover":
            c.setFont("Helvetica-Bold", 22); c.drawString(50, y, "Factory Acceptance Test Report"); y -= 30
            c.setFont("Helvetica", 11); c.drawString(50, y, f"Report no. {rid}"); y -= 16
            c.drawString(50, y, project["name"]); y -= 28
            cover_rows = [["Report no.", rid], ["Product", MODEL_INFO[model_for]["desc"]], ["Customer PO", po],
                          ["Test date", FAT_DATES[rid]], ["Test facility", f"{vendor} test hall (fictional)"],
                          ["Units covered", f"{len(rows)} unit(s) - see unit release register (page {first_reg})"],
                          ["Pages", str(len(plan))]]
            y = table(c, 50, y, [140, 340], cover_rows, size=10, rh=22) - 24
            paragraph(c, "This report records factory acceptance testing of the equipment listed in the unit release register. A unit is "
                         "released for shipment only when the register shows its status as SIGNED_RELEASED. A unit shown as CONDITIONAL_HOLD has "
                         "open punch items that must be closed and signed before release.", 50, y, 490, size=10, lead=14)
        elif kind == "scope":
            c.setFont("Helvetica-Bold", 16); c.drawString(50, y, "Scope, references and method"); y -= 26
            for t in ["Tests were performed in accordance with the vendor quality plan and the project specification. Customer witness was waived unless noted.",
                      "Measurements use calibrated instruments listed in the test equipment section. Acceptance criteria are stated beside each result.",
                      "Results and release status are recorded per serial number. The unit release register in this report is the controlling record."]:
                y = paragraph(c, "- " + t, 56, y, 480, size=10, lead=14) - 4
        elif kind.startswith("tests:"):
            title = kind[6:]
            c.setFont("Helvetica-Bold", 16); c.drawString(50, y, f"{p - 1}. {title}"); y -= 22
            c.setFont("Helvetica", 9.5); c.drawString(50, y, f"Test date: {FAT_DATES[rid]}   Test engineer: QA-SYN-01   Lot reference: LOT-{rid[-3:]}"); y -= 22
            trows = []
            for name, req in TESTS[cat]:
                meas = f"{rng.randint(180, 900)} Mohm" if name == "Insulation resistance" else "within limits"
                trows.append([name, req, meas, "PASS"])
            y = table(c, 50, y, [190, 130, 90, 60], trows, header=["Test point", "Requirement", "Measured / result", "Verdict"], size=8.5) - 18
            if rid == "FAT-2026-091" and "firmware" in title:
                paragraph(c, "Observation: the VFD control board in the unit under test is running the factory baseline firmware. The vendor's "
                             "released update was not available on the test date. Raised as punch item FP-12 and recorded in the unit release register.",
                          50, y, 490, "Helvetica-Bold", 10, 14)
            else:
                paragraph(c, "All readings within the stated limits. Raw data sheets are held in the vendor quality file.", 50, y, 490, size=10, lead=14)
        elif kind == "register":
            c.setFont("Helvetica-Bold", 16); c.drawString(50, y, "Unit release register"); y -= 18
            c.setFont("Helvetica", 9); c.drawString(50, y, f"Report {rid} - customer PO {po}. Status codes: SIGNED_RELEASED, CONDITIONAL_HOLD."); y -= 20
            page_rows = [r for r in rows if r["page"] == p]
            by_row = {r["row"]: r for r in page_rows}
            data = []
            for i in range(1, max(by_row) + 1):
                if i in by_row:                          # a register row from fat_register.json
                    r = by_row[i]
                    remark = ("Open punch " + ", ".join(pp["punch_id"] for pp in r["open_punch"]) + " - see below") if r["open_punch"] else "No open punch items"
                    data.append([str(i), r["serial"], r["tag"], r["status"], "QA-SYN-01", remark])
                else:                                    # other units of the same factory lot, not for this project
                    data.append([str(i), f"4480P11{79 + i}", f"STOCK-{i}", "SIGNED_RELEASED", "QA-SYN-01", "Stock unit, other project"])
            y = table(c, 36, y, [26, 82, 66, 112, 62, 190], data, header=["Row", "Serial", "Tag", "Status", "Sign-off", "Remarks"], size=8, rh=19) - 22
            punches = [(r, pp) for r in page_rows for pp in r["open_punch"]]
            c.setFont("Helvetica-Bold", 11); c.drawString(50, y, "Open punch items"); y -= 16
            if punches:
                for r, pp in punches:
                    c.setFont("Helvetica", 10); c.drawString(56, y, f"Punch {pp['punch_id']}: {pp['text']} (S/N {r['serial']}) - OPEN"); y -= 15
                paragraph(c, "Release of the unit above is conditional on closure of every open punch item, re-test where applicable and re-signature "
                             "of this register.", 56, y - 4, 480, size=9.5, lead=13)
            else:
                c.setFont("Helvetica", 10); c.drawString(56, y, "None open on this page."); y -= 15
        else:  # signoff
            c.setFont("Helvetica-Bold", 16); c.drawString(50, y, "Sign-off"); y -= 26
            table(c, 50, y, [150, 140, 120, 70], [["Test engineer", "QA-SYN-01", FAT_DATES[rid], "signed"],
                                                   ["Quality manager", "QA-SYN-03", FAT_DATES[rid], "signed"]],
                  header=["Role", "Synthetic id", "Date", "Mark"], size=9.5, rh=22)
            y -= 90
            summary = (f"Conditional release: one or more units remain on CONDITIONAL_HOLD pending closure of the punch items recorded on page {first_reg}."
                       if any(r["status"] == "CONDITIONAL_HOLD" for r in rows)
                       else "All units listed in the unit release register passed the acceptance tests and are released for shipment.")
            paragraph(c, summary, 50, y, 490, size=10, lead=14)
        footer(c, PW, rid, p, len(plan))
        c.showPage()
    c.save()


# ------------------------------------------------------------------ drawing sheets
TAG_INFO = {a["tag"]: a for a in assets}


def make_drawing(d):
    W, H = landscape(A3)
    did = d["drawing_id"]
    c = new_canvas(OUT / f"{did}.pdf", (W, H), f"{did} Rev {d['rev']} - {d['title']} (SYNTHETIC)")
    watermark(c, W, H)
    zone = next(z for z in zones if z["zone_id"] == d["zone_id"])
    maxcol = max(ord(pl["grid"][0]) for pl in d["placements"])
    cols = [chr(x) for x in range(ord("A"), max(maxcol, ord("H")) + 1)]
    nrows = max(6, max(int(pl["grid"][1:]) for pl in d["placements"]))
    left, top, tb_w = 70, H - 70, 260
    avail_w, avail_h = W - left - tb_w - 60, H - 70 - 120
    cw = min(70, avail_w / len(cols)); rh = min(60, avail_h / nrows)
    gx = lambda ci: left + ci * cw
    gy = lambda ri: top - ri * rh                         # ri = 0 at top
    c.setLineWidth(1.5); c.rect(30, 30, W - 60, H - 60)
    c.setLineWidth(0.4); c.setStrokeGray(0.6); c.setDash(6, 3)
    for i in range(len(cols)):
        x = gx(i) + cw / 2; c.line(x, top + 6, x, gy(nrows) - 6)
    for r in range(nrows):
        yy = gy(r) - rh / 2; c.line(left - 6, yy, gx(len(cols)) + 6, yy)
    c.setDash(); c.setStrokeGray(0); c.setFont("Helvetica-Bold", 9)
    for i, L in enumerate(cols):
        x = gx(i) + cw / 2; c.circle(x, top + 18, 8); c.drawCentredString(x, top + 15, L)
    for r in range(nrows):
        yy = gy(r) - rh / 2; c.circle(left - 18, yy, 8); c.drawCentredString(left - 18, yy - 3, str(r + 1))
    c.setLineWidth(2); c.setStrokeGray(0.15)
    c.rect(left, gy(nrows), gx(len(cols)) - left, nrows * rh)
    c.setFont("Helvetica-Bold", 11); c.drawString(left + 8, gy(nrows) + 8, f"{zone['name'].split('(')[0].strip().upper()}  [{zone['zone_id']}]")
    c.setLineWidth(1); c.line(left, gy(nrows) + 30, left + 2 * cw, gy(nrows) + 30)
    c.setFont("Helvetica", 7); c.drawString(left + 2 * cw + 4, gy(nrows) + 27, "door D1 (2.1 x 2.4 m)")
    for pl in d["placements"]:
        col = ord(pl["grid"][0]) - ord("A"); row = int(pl["grid"][1:]) - 1
        cx, cy = gx(col) + cw / 2, gy(row) - rh / 2
        tag = pl["tag"]; bw, bh = cw * 0.78, rh * 0.72
        if tag.startswith("CH-"): bw, bh = cw * 1.4, rh * 1.4
        if tag.startswith("SWG"): bw, bh = cw * 0.7, rh * 1.6
        c.setStrokeGray(0.1); c.setFillGray(0.93); c.setLineWidth(1); c.rect(cx - bw / 2, cy - bh / 2, bw, bh, stroke=1, fill=1)
        c.setFillGray(0)
        if tag.startswith("CH-"):
            c.circle(cx - bw / 4, cy, bh / 4); c.circle(cx + bw / 4, cy, bh / 4)
        elif tag.startswith("CRAH"):
            c.line(cx - bw / 2, cy + 6, cx + bw / 2, cy + 6)
        c.setFont("Helvetica-Bold", 7.5); c.drawCentredString(cx, cy - bh / 2 - 9 if tag.startswith("CH-") else cy - 6, tag)
    # equipment key (selectable rows: TAG  GRID  description) -- parsed by DocIndex.drawing_info
    kx, ky = W - tb_w - 5, H - 70
    c.setFont("Helvetica-Bold", 9); c.drawString(kx, ky, "EQUIPMENT KEY"); ky -= 6
    c.setLineWidth(0.5); c.setFont("Helvetica-Bold", 7.5)
    c.rect(kx, ky - 14, tb_w - 35, 14); c.drawString(kx + 4, ky - 10, "TAG"); c.drawString(kx + 62, ky - 10, "GRID"); c.drawString(kx + 100, ky - 10, "DESCRIPTION"); ky -= 14
    for pl in d["placements"]:
        a = TAG_INFO[pl["tag"]]
        c.rect(kx, ky - 13, tb_w - 35, 13); c.setFont("Helvetica", 7.5)
        c.drawString(kx + 4, ky - 9.5, pl["tag"]); c.drawString(kx + 62, ky - 9.5, pl["grid"]); c.drawString(kx + 100, ky - 9.5, a["description"][:28]); ky -= 13
    # title block
    tx, ty, tw, th = W - tb_w - 5, 40, tb_w - 35, 190
    c.setLineWidth(1.2); c.rect(tx, ty, tw, th)
    lines = [("DRAWING NO:", did), ("REV:", d["rev"]), ("TITLE:", d["title"]), ("STATUS:", d["status"]), ("ZONE:", d["zone_id"]),
             ("PROJECT:", "HELIOS (SYNTHETIC SAMPLE)"), ("SCALE:", "1:100 @ A3 (schematic)"), ("DATE:", "2026-10-30")]
    yy = ty + th - 16
    for k, v in lines:
        c.setFont("Helvetica-Bold", 8); c.drawString(tx + 8, yy, k); c.setFont("Helvetica", 9); c.drawString(tx + 70, yy, str(v)); yy -= 15
        c.setLineWidth(0.3); c.line(tx, yy + 10, tx + tw, yy + 10)
    c.setFillColorRGB(0.7, 0.1, 0.1); c.setFont("Helvetica-Bold", 8)
    c.drawString(tx + 8, ty + 8, "SYNTHETIC - FICTIONAL - NOT FOR CONSTRUCTION"); c.setFillGray(0)
    c.setFont("Helvetica", 7.5); c.drawString(tx, ty + th + 14, f"REVISIONS:  {d['rev']} - issued for construction (synthetic)")
    c.setFont("Helvetica", 6.5); c.setFillGray(0.35); c.drawString(40, 38, SYN); c.setFillGray(0)
    c.showPage(); c.save()
    try:                                                  # PNG preview rendered from the PDF
        import pymupdf as fitz
        doc = fitz.open(OUT / f"{did}.pdf"); doc[0].get_pixmap(dpi=110).save(OUT / f"{did}.png"); doc.close()
    except Exception as e:                                # PyMuPDF missing -> PDF only
        print("PNG preview skipped:", e)


# ------------------------------------------------------------------ laydown site plan (PNG)
def make_site_plan():
    from PIL import Image, ImageDraw, ImageFont
    W, H = 1800, 1100

    def font(sz, bold=False):
        for n in (["arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["arial.ttf", "DejaVuSans.ttf"]):
            try:
                return ImageFont.truetype(n, sz)
            except OSError:
                pass
        return ImageFont.load_default(sz)

    im = Image.new("RGB", (W, H), (236, 233, 224)); d = ImageDraw.Draw(im)
    for x in range(0, W, 50): d.line([(x, 0), (x, H)], fill=(222, 219, 210))
    for y in range(0, H, 50): d.line([(0, y), (W, y)], fill=(222, 219, 210))
    d.rectangle([40, 40, W - 40, H - 40], outline=(60, 60, 60), width=4)
    d.rectangle([40, 880, W - 40, 960], fill=(150, 150, 150)); d.text((60, 905), "ACCESS ROAD", font=font(26, True), fill=(250, 250, 250))
    d.rectangle([980, 120, 1700, 560], fill=(205, 210, 220), outline=(40, 40, 60), width=4)
    d.text((1000, 135), "MAIN BUILDING (Levels G-L4)", font=font(30, True), fill=(40, 40, 60))
    d.rectangle([1380, 330, 1680, 540], fill=(150, 190, 225), outline=(20, 60, 120), width=4)
    d.text((1395, 355), "STG-L1-E", font=font(40, True), fill=(10, 40, 100)); d.text((1395, 405), "Level 1 east staging bay", font=font(22), fill=(10, 40, 100))
    d.text((1395, 435), "(covered, no crane reach)", font=font(22), fill=(10, 40, 100))
    crx, cry, rad = 560, 480, 360
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0)); od = ImageDraw.Draw(ov)
    od.ellipse([crx - rad, cry - rad, crx + rad, cry + rad], fill=(255, 150, 0, 45), outline=(230, 110, 0, 255), width=5)
    im = Image.alpha_composite(im.convert("RGBA"), ov).convert("RGB"); d = ImageDraw.Draw(im)
    d.ellipse([crx - 16, cry - 16, crx + 16, cry + 16], fill=(230, 110, 0)); d.text((crx - 60, cry + 24), "TOWER CRANE", font=font(24, True), fill=(150, 60, 0))
    d.text((crx - 150, cry - rad - 36), "crane reach circle (R = 60 m)", font=font(26, True), fill=(180, 80, 0))
    d.rectangle([330, 560, 600, 740], fill=(190, 225, 190), outline=(20, 100, 40), width=5)   # YARD-B2 covered
    d.rectangle([345, 575, 585, 725], outline=(20, 100, 40), width=2)
    d.text((345, 590), "YARD-B2", font=font(38, True), fill=(10, 80, 30)); d.text((345, 640), "laydown yard B, bay 2", font=font(19), fill=(10, 80, 30))
    d.text((345, 670), "COVERED, in crane reach", font=font(19, True), fill=(10, 80, 30))
    d.rectangle([400, 230, 680, 400], fill=(235, 225, 170), outline=(120, 100, 10), width=5)  # YARD-C1 open
    d.text((415, 245), "YARD-C1", font=font(38, True), fill=(100, 80, 0)); d.text((415, 295), "laydown yard C, bay 1", font=font(22), fill=(100, 80, 0))
    d.text((415, 325), "OPEN - in crane reach", font=font(22, True), fill=(100, 80, 0))
    d.rectangle([80, 780, 280, 880], fill=(220, 150, 150), outline=(120, 20, 20), width=5)
    d.text((95, 795), "GATE-1", font=font(40, True), fill=(100, 10, 10)); d.text((95, 845), "main gate receiving", font=font(19), fill=(100, 10, 10))
    d.text((95, 745), "outside crane reach", font=font(22, True), fill=(100, 10, 10))

    def arrow(p0, p1, col=(60, 60, 60)):
        d.line([p0, p1], fill=col, width=6)
        a = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
        for s in (-0.5, 0.5):
            d.line([p1, (p1[0] - 28 * math.cos(a + s), p1[1] - 28 * math.sin(a + s))], fill=col, width=6)
    arrow((280, 830), (420, 745)); arrow((620, 700), (1000, 640)); arrow((1000, 640), (1380, 500))
    d.text((640, 600), "haul route to staging", font=font(22), fill=(60, 60, 60))
    d.rectangle([40, 980, W - 40, H - 40], fill=(250, 250, 245), outline=(60, 60, 60), width=3)
    d.text((60, 990), "PROJECT HELIOS - SITE LAYDOWN PLAN  (SYNTHETIC SAMPLE - FICTIONAL - NOT TO SCALE)", font=font(34, True), fill=(30, 30, 30))
    d.text((60, 1030), "Zones: GATE-1 (receiving)  |  YARD-B2 (covered laydown, crane reach)  |  YARD-C1 (open laydown, crane reach)  |  STG-L1-E (L1 east staging)",
           font=font(20), fill=(60, 60, 60))
    d.polygon([(W - 120, 150), (W - 90, 230), (W - 120, 215), (W - 150, 230)], fill=(40, 40, 40)); d.text((W - 130, 235), "N", font=font(30, True), fill=(40, 40, 40))
    im.save(OUT / "site_plan_laydown.png", optimize=True)


def main():
    for sub in submittals:
        for rv in sub["revisions"]:
            make_submittal(sub, rv)
    for rid in sorted({r["report_id"] for r in fat_register}):
        make_fat(rid)
    for dr in drawings:
        make_drawing(dr)
    make_site_plan()
    print("wrote", sorted(p.name for p in OUT.iterdir()))


if __name__ == "__main__":
    main()
