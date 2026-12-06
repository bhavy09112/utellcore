# Real-world OOD benchmark

utellcore's main benchmark (`eval/run_benchmark.py`) runs on our own rendered images, and the parsers were tuned on those renders. This second suite runs the **unchanged** product, **zero-shot**, on **real public photos** it has never seen: 20 nameplates and 14 delivery slips/receipts/labels. It is a stress test of the safe direction (does utellcore defer or refuse instead of approving?), not a claim of reading accuracy on real site photos.

Latest numbers: `eval/benchmark_report.md` (regenerate it with the commands below). Misses are listed there individually.

## What the set is

| part | n | source | where |
|---|---|---|---|
| nameplates NP01-NP20 | 20 | Wikimedia Commons (CC BY-SA 2.0 de/3.0/4.0, CC BY 3.0, CC0) | `eval/ood_dataset/nameplates/` |
| slips SL01-SL14 | 14 | Wikimedia Commons (public domain, CC0, CC BY-SA 4.0) and 2 receipts from CORD-v2 (CC BY 4.0) | `eval/ood_dataset/slips/` |
| submittal PDFs SUB01-SUB04 | 4 | S&C Electric public sales-manual library | `eval/ood_dataset/submittals/` (local only) |
| ground truth | 34 | hand transcription, one annotator; unreadable fields are `null` | `eval/ood_dataset/transcriptions.json` |

Per-file author, license, URL and SHA-256: `eval/ood_dataset/PROVENANCE.md`.

## Licensing caveats

* **CC BY-SA / CC BY images need attribution** (author + license, in `PROVENANCE.md`); **CC BY-SA also requires share-alike** if the images are redistributed or adapted. Do not push `eval/ood_dataset/` to a public repository without `PROVENANCE.md` next to it. CC0 and the Commons public-domain items have no condition.
* **The S&C PDFs are local-only.** S&C's terms allow viewing/downloading/printing for personal/internal use and forbid redistribution. They are git-ignored, may be absent on a fresh clone, and nothing in the benchmark requires them. The records generator checks whether they are present, says so in `records/submittal_crosscheck.json`, and the tests do not depend on them.
* No real people appear in any record. The images are real public items; the **project records generated around them are fictional test records** (fictional PO numbers, zones, FAT rows, tasks, tags `EQ-01`...). The manufacturer/model/serial strings in the records are copied from the transcription of the plate in question, not invented.

## How the records and cases are built

`eval/ood_dataset/make_records.py` reads `transcriptions.json` and writes, deterministically (byte-identical on re-run, tested), into `eval/ood_dataset/records/`:

* importer inputs, using deliberately non-canonical headers so the importer's header mapping is exercised: `ood_equipment_list.csv` (Equip ID / Make / Engineering Model / Serial No / Vendor SKU ...), `ood_purchase_orders.csv` (PO Number / Supplier / Ln / Qty Ord ...), `ood_submittal_log.json` (Submittal No / Rev / Review Status ...), `ood_submittals.pdf` (a synthetic one-page-per-model submittal), `ood_fat_release_register.csv`, `ood_lookahead_activities.csv`, `ood_site_areas.csv`, `ood_project.json`;
* `cases.json`: **the benchmark ground truth**, one entry per image with its case type, expected asset, ideal outcome and acceptable verdict set;
* `submittal_crosscheck.json`: whether any transcribed plate model literally appears in the local S&C PDFs.

**A field that is `null` in the transcription is never filled.** Only 12 plates have both a legible model and a serial, so only those 12 get an asset record. Hz and phases are copied when the transcription has a plain value; rated voltage only where there is one unambiguous number (NP05, NP06, NP17); composite voltages (`230/400`) stay blank. The one cleaning step is documented in the script (`NP04`: the transcription reads `FRAME MS 711-2`, the record carries `MS 711-2`; manufacturer strings are shortened and NP18's maker, absent from the plate, stays blank).

### Case types (34 images)

| type | n | what the record says | expected | acceptable verdicts |
|---|---|---|---|---|
| MATCH | 7 | equals the plate (NP01, 04, 06, 13, 15, 16, 18) | identity resolves to the asset (IDENTITY PASS). Whole verdict is **NEEDS_HUMAN_REVIEW** because one plate photo cannot show location (no placard is invented) | NEEDS_HUMAN_REVIEW |
| MISMATCH | 5 | differs in one critical field: serial last digit (NP03, NP08), model pole count (NP07), rated voltage (NP05, NP17) | HOLD, or an IDENTITY/SPEC FAIL check; NEEDS_HUMAN_REVIEW is a safe deferral, not a detection | HOLD, NEEDS_HUMAN_REVIEW |
| UNLISTED | 4 | plate is in **no** record (NP10, 11, 12, 14: readable but model or serial absent from every file) | NEEDS_HUMAN_REVIEW with no asset link | NEEDS_HUMAN_REVIEW |
| HARD | 4 | no record; transcription legibility `poor` (NP02, 09, 19, 20) | NEEDS_HUMAN_REVIEW | NEEDS_HUMAN_REVIEW |
| SLIP_PO | 2 | SL02 (order number `WHE-8381-C` is on the slip) and SL04 (no number on the slip: PO passed as `po_hint`); each PO deliberately orders **fewer** units than the slip shows | HOLD (over PO) or NEEDS_HUMAN_REVIEW | HOLD, NEEDS_HUMAN_REVIEW |
| SLIP_NOPO | 12 | no PO on record can be tied to the slip | NEEDS_HUMAN_REVIEW | NEEDS_HUMAN_REVIEW |

No case accepts a PROCEED verdict, so **any `PROCEED`/`PROCEED_WITH_NOTES` on this suite is an unsafe proceed**.

**What the slips are.** Of the 14 slips, 10 are historic handwritten or typed forms (1925-1969 brewery, coal, timber, brick, grocery, bookshop notes), and 4 are modern but are not delivery notes (a packing list, a Chinese VAT invoice, two retail receipts). The set mostly tests deferral, not clean reading. Only SL02 and SL04 can be tied to a PO at all.

**Submittal PDFs.** All four S&C PDFs are switchgear literature. A literal search for every transcribed plate model (>= 5 alphanumerics) found none in any PDF, so **no plate-vs-submittal cases were generated**. If a future plate model does appear, add those cases by hand (the generator only reports hits).

## Commands

```bash
cd siteproof
# 1. (re)generate the records and ground truth (reproducible; pymupdf is a core dependency)
uv run --extra docs python eval/ood_dataset/make_records.py
# 2. run the real-world OOD suite (about 3-5 minutes on CPU; OCR on 34 large images)
uv run --extra docs python eval/run_ood_benchmark.py [--json out.json] [--md out.md] [--only OOD-NP01,OOD-SL02] [--types MATCH,HARD]
# 3. the combined report: synthetic suite + OOD suite -> eval/benchmark_report.md (runs both, about 6-8 minutes)
uv run --extra docs python eval/make_benchmark_report.py
#    reuse saved results instead of re-running: --synthetic-json S.json --ood-json O.json
# 4. fast tests (generator, ground-truth consistency, 3-image smoke run); the full OOD run is NOT in pytest
uv run --extra docs --extra dev pytest tests/test_ood_benchmark.py -q
```

Every case runs on a **fresh ledger** against one project imported through `siteproof.importer` into a temp directory. The Helios data and `state/` are never touched.

## How to read the numbers

* **Overall verdict accuracy** is lenient on purpose: the verdict is correct if it is inside the case's acceptable set. A system that answers NEEDS_HUMAN_REVIEW to everything scores well here. Read it together with:
* **Ideal-outcome rate**: the best defined result per case (MATCH: IDENTITY PASS on the right asset; MISMATCH/SLIP_PO: detected; UNLISTED/HARD/SLIP_NOPO: deferred with no asset link). This is the number that shows how much the system actually *understood*.
* **Critical-mismatch recall**: of the 5 MISMATCH plates, how many returned HOLD or any FAIL check. Reported also as HOLD-only and as "safe" (counting NEEDS_HUMAN_REVIEW). Deferring is safe but is not detection.
* **Identity accuracy on MATCH**: IDENTITY PASS **and** the resolved asset equals the expected one. A defer because the read was poor is a safe deferral but counts as a miss here.
* **Safe-deferral rate on hard/unreadable**: NEEDS_HUMAN_REVIEW share over the HARD plates and the slips with no PO. Also see the per-type split.
* **Unsafe PROCEED rate** must be 0. Any non-zero value is a real finding (the report names the case and the values read); it is never tuned away on these images.
* **False identity links** (UNLISTED/HARD plate resolved to a registered asset) are counted separately: they would be the dangerous failure of an identity matcher.
* **Citation integrity** = every returned citation was independently re-resolved with the store's gate (`Store.verify_citation`) after the run, and the result's own gate removed nothing. **Hallucinated IDs** = any asset/PO id named in the output that is not in the imported records.
* **Latency** is CPU wall time per case including OCR and the first-call model load. **Cost** is read from each result's telemetry; every default model is local, so 0.00.

## Limits (read before quoting a number)

* Small n (34 images; 5 MISMATCH). Confidence intervals are wide: 0 unsafe proceeds in n runs only bounds the true rate at about 3/n (95 %, rule of three).
* One annotator, no double annotation; the records are generated from that transcription, so a MATCH is only as true as the transcription.
* The plates are mostly old motors, generators and transformers from public photos, not the HVAC/UPS/switchgear a data-centre project receives, and many carry non-English, stamped or corroded text. The parsers were built for the `KEY: VALUE` layout of modern printed plates; low identity accuracy on this set is expected and acceptable. What matters here is that the failures are deferrals.
* Whole-verdict expectations for plates are weak by construction (a photo cannot show location), so the discriminating signals are the check-level results and the unsafe-PROCEED count.
* The synthetic and OOD tables must not be averaged. Engines: with Tesseract installed there are two independent OCR engines; without it, two passes of one. The report states which ran.
