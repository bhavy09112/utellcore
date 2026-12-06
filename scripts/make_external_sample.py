"""Generate the one PDF of the SYNTHETIC external sample dataset (data/external_sample/orion_submittals.pdf).

The CSV/JSON files next to it are hand-written in a deliberately NON-Helios format (different headers, a change-order
revision, a superseded submittal revision, an absent FAT serial, an unmapped column and a bad row) to exercise
siteproof.importer. Vendors (Quellaire Thermal, Vantrel Power), models, serials and IDs are FICTIONAL.

Run:  uv run python scripts/make_external_sample.py
"""
from __future__ import annotations

import pathlib

import pymupdf

OUT = pathlib.Path(__file__).resolve().parents[1] / "data" / "external_sample" / "orion_submittals.pdf"

PAGES = [
    ["SUBMITTAL PACKAGE - ORION RIDGE DATA HALL", "SYNTHETIC SAMPLE - FICTIONAL VENDORS - NOT A REAL DOCUMENT", "",
     "Contents:", "  Page 2  SUB-15-7200 R2  DX cooling units", "  Page 3  SUB-16-4400 R1  Power distribution units", "  Page 4  General notes"],
    ["Submittal: SUB-15-7200", "Revision: R2", "Status: APPROVED", "Manufacturer: Quellaire Thermal", "Description: 180 kW DX cooling unit",
     "Model: QT-DX180", "Voltage: 400 V", "Frequency: 50 Hz", "Phases: 3", "Capacity: 180 kW", "Weight: 2150 kg", "",
     "Reviewer stamp: APPROVED AS NOTED (synthetic)"],
    ["Submittal: SUB-16-4400", "Revision: R1", "Status: APPROVED", "Manufacturer: Vantrel Power", "Description: 400 kVA power distribution unit",
     "Model: VT-PDU400", "Voltage: 400 V", "Frequency: 50 Hz", "Phases: 3", "Capacity: 400 kVA", "Weight: 1180 kg"],
    ["GENERAL NOTES", "1. All data in this package is synthetic and was generated for software testing.",
     "2. Revision R1 of SUB-15-7200 (380 V) is superseded and is not included in this package."],
]


def main() -> None:
    doc = pymupdf.open()
    for lines in PAGES:
        page = doc.new_page(width=595, height=842)
        y = 72
        for ln in lines:
            page.insert_text((60, y), ln, fontsize=11, fontname="helv")
            y += 18
    doc.set_metadata({"title": "Orion Ridge submittals (synthetic)", "author": "SiteProof synthetic data generator", "creationDate": "D:20261201000000", "modDate": "D:20261201000000"})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(OUT, garbage=4, deflate=True, no_new_id=True)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
