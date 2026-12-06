# SiteProof sample dataset (Project Helios) - short guide

All synthetic, all fictional (see `data/helios/PROVENANCE.md`). Three layers that must agree:

1. **Records** (`data/helios/*.json`, `equipment_schedule.csv`): POs, prior receipts, submittals, FAT register, drawings, schedule,
   supplier history, zones. Built by `data/build_records.py`.
2. **Documents** (`data/helios/documents/`): PDFs / sheets rendered from the records. The records carry *citations*
   (`file`, `page`, `row`, `grid`); the PDFs make those citations true, and `siteproof/records_index.py` (`DocIndex`)
   re-reads the PDFs with PyMuPDF so the engine can verify a citation before it prints it.
3. **Media** (`data/helios/media/`): phone-style photos (`manifest.json`), voice notes (`audio/audio_manifest.json`).

## What is in `documents/`

| Files | Citation contract |
|---|---|
| `SUB-23-6400_R1/R2`, `SUB-26-2400_R1`, `SUB-26-3300_R2`, `SUB-23-8100_R1`, `SUB-26-4100_R1` (`.pdf`) | Item page = `page` in `submittals.json`; page holds `Submittal:`, `Revision:`, `Status:`, `Model:`, `Voltage: 415 V`, `Frequency: 50 Hz`, `Capacity:`, `Weight:`. R1 of the chiller submittal is SUPERSEDED with 380 V data. |
| `FAT-2026-088/091/102/110/120.pdf` | `fat_register.json` `page` + 1-based `row` of the unit release register; status codes `SIGNED_RELEASED` / `CONDITIONAL_HOLD`; FP-12 punch text on 091 p11. No row for UPS-05/06. |
| `M-301`, `M-401`, `E-201`, `E-211` (`.pdf` + `.png`) | Title block (drawing no, rev, title, status, zone) and equipment key `TAG GRID` equal `drawings.json`. |
| `site_plan_laydown.png` | Zone geometry for the laydown zones; crane reach covers YARD-B2 and YARD-C1 only. |

## Audio (`media/audio/`)

| Clip | Script (ground truth) | Expected event |
|---|---|---|
| V1 | relocation of C H zero four to level three plant room, tomorrow morning | RELOCATION CH-04 -> L3-PR-01 |
| V2 | lug kits on PO 0821 line 2 delayed until Thursday; S W G two A may be affected | DELAY PO-2026-0821 L2, affects SWG-2A |
| V3 | hold S W G two A until revised drawing E two zero one arrives | INSTALL_HOLD SWG-2A (E-201) |
| V4 | "Move that unit over to the other bay before lunch." | none - must abstain (no referent) |
| V5 | crate for UPS zero three crushed corner at gate one | DAMAGE_REPORT UPS-03 (VU12-A0419) |

Voices: offline Windows SAPI5 (via pyttsx3), converted to 16 kHz mono PCM16, seeded noise bed. Scripts and expected events are in
`audio_manifest.json`. Measured faster-whisper (base.en, CPU int8) normalised WER is in `whisper_check.json` and the build report.

## Using it

```python
from siteproof.records_index import DocIndex
idx = DocIndex()
idx.find_text("SUB-23-6400_R2.pdf", 4, "Voltage: 415 V")      # True
idx.extract_submittal_items("SUB-23-6400_R2.pdf")             # [{'model': 'HT-AC250', 'page': 3, ...}, {...'HT-AC300', 'page': 4}]
idx.fat_row("FAT-2026-091.pdf", 11, 3)                        # CH-04, CONDITIONAL_HOLD, open_punch [FP-12]
```
Missing file/page/row returns `False` / `[]` / `{}` / `None` - never a guess. Tests: `uv run pytest tests/test_docindex.py`.
