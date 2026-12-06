# utellcore: proof-carrying site checks for Amber

*When the site can't prove it, utellcore says so.*

> Naming note: the product is called utellcore. The Python package and CLI keep the internal name `siteproof` (`python -m siteproof.server`, `siteproof import`), so imports and tests are unchanged.

**Kaya AI Grand Challenge, Edition 2, Track 02: Contextual Intelligence**

Amber knows every purchase order, submittal and schedule. It cannot see the job site. utellcore is an MCP server that Amber (or
Claude Desktop, Cursor, any MCP client) can call. It turns what the site shows (a phone photo of a nameplate, a delivery note, a
voice note from a walk) into a verdict a site engineer, receiving clerk or commissioning lead can act on, checked against the
project's own records. Every claim cites its source: PO line, submittal page, FAT-report row, drawing grid, photo bounding box
or audio seconds. The central rule: **absence of evidence is never approval.** Every precondition is `PASS`, `FAIL` or
`UNKNOWN`, and a unit is cleared only when every required fact has proof.

```
PROCEED  |  PROCEED_WITH_NOTES  |  HOLD  |  NEEDS_HUMAN_REVIEW
```

**Status (2026-12-06):** submission build. 8 MCP tools, field web app, physical test kit, importer for unseen projects.
413 tests collected. All data is synthetic or public (see [Data provenance](#12-repo-map-data-provenance-testing)).
The optional vision reader is implemented but has not been run against a live API ([limits](#11-honest-limits-and-known-gaps)).

---

## 1. Quickstart (one command, then the demo)

Prerequisites: Python 3.11 or newer (3.12.10 used here) and [uv](https://docs.astral.sh/uv/). Windows, macOS and Linux. All
default models run on CPU; no API key is needed.

```bash
cd siteproof
uv sync --extra docs --extra dev --extra speech
uv run python scripts/demo_amber_mcp.py
```

Both commands were run as written on Windows 11 with Python 3.12 (demo exit code 0, about 20 s wall time with models cached).
Not run on macOS or Linux by us.

* **First run downloads models once.** faster-whisper `base.en` (about 141 MB, from Hugging Face) is fetched on the first voice
  note. RapidOCR ships its ONNX models inside the Python package. The first photo call is slower (about 7 s here) because OCR
  models load lazily; later calls take about 2 to 4 s. After the first run, set `HF_HUB_OFFLINE=1` if the machine is offline
  (the Whisper loader checks the hub otherwise).
* **Tesseract is optional.** With it, utellcore runs two independent OCR engines. Without it, two passes of RapidOCR run and every
  output says so, with lower trust. Install: `winget install UB-Mannheim.TesseractOCR` (Windows), `sudo apt install tesseract-ocr`
  (Debian/Ubuntu), `brew install tesseract` (macOS). Set `SITEPROOF_NO_TESSERACT=1` to force single-engine mode.
* The demo creates its own synthetic photos and a spoken note. Speech uses the offline Windows SAPI voice via `pyttsx3`; where
  that is unavailable (macOS, Linux) the script announces it and sends a typed transcript instead. Whisper itself is still used
  for any WAV you give it.

**What you will see in about 30 seconds.** One unbroken lifecycle over real MCP stdio on an unseen project (Orion Ridge, from
`data/external_sample/`), nine steps: import records (one bad row rejected and reported), gate delivery (`PROCEED`, phased 1 of 2,
12 citations checked), voice note (`HOLD`: the spoken move contradicts the approved zone), nameplate photo (`HOLD`: stale
prerequisite evidence), asset query, open handoffs, resolve one as a role, export the evidence pack. After every step the
script validates the result against the tool's `outputSchema`, checks every citation, and prints a telemetry table
(models used, latency, cost $0.0000, 0 escalations). It exits non-zero if anything fails.

Other entry points: `uv run python demo_amber_client.py` (the Helios story: gate, site walk, install, glare refusal, query;
`--raw` prints full JSON), `uv run python -m siteproof.webapp` (field app, [section 7](#7-physical-test-kit-and-field-app)).

## 2. Connect Amber or any MCP client

Replace `<path>` with the absolute path of this `siteproof` folder. Verified against `docs/AMBER_INTEGRATION.md`; the stdio
launch is what the demo script does, and the HTTP start line was run (initialize request returned 200).

**stdio** (Amber, Claude Desktop, Cursor: put in the client's MCP config, for example `claude_desktop_config.json` or `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "siteproof": {
      "command": "uv",
      "args": ["run", "--directory", "<path>", "python", "-m", "siteproof.server"],
      "env": { "SITEPROOF_DB": "<path>/state/amber.db", "PYTHONUTF8": "1" }
    }
  }
}
```

**Streamable HTTP** (endpoint `http://127.0.0.1:8765/mcp`, no authentication, local use only):

```bash
uv run --directory <path> python -m siteproof.server --http --port 8765
```

Image and audio arguments accept a server-side path or a base64 / `data:` URI. Every tool advertises an `outputSchema` and
returns `structuredContent`. The server starts in about 1.3 s; models load on the first call that needs them.

| Tool | Purpose |
|---|---|
| `check_install` | Nameplate (plus optional room placard) to unit identity, approved spec and revision, FAT release for that serial, zone, prerequisites; verdict with citations and next best photo |
| `check_delivery` | Delivery note and crate labels reconciled per line against the cumulative PO ledger; serial and FAT quarantine, laydown zone, shortage range, receipt draft |
| `log_site_note` | Voice note (WAV) or transcript to typed events with audio timestamps (relocation, hold, delay, damage), checked against the records |
| `query_asset` | Custody history with evidence grades and ages, approved vs last-seen location, readiness, explicit unknowns |
| `list_handoffs` | Open human escalations, plus whether the ledger hash chain is intact |
| `resolve_handoff` | Close a handoff as a role (never a name); appends a new hash-chained ledger event |
| `import_project_records` | Load an unseen project from local CSV/JSON/PDF; returns a strict `ImportReport` |
| `export_evidence_pack` | Goods Receipt / L2 SAT pack for one asset (JSON or Markdown): identity, PO, FAT, location history, handoffs, every ledger event, unknowns |

Resources: `siteproof://project/{id}/asset/{tag}`, `.../handoffs/pending`, `.../zone/{zone}`, `siteproof://ledger/verify`.
Environment variables and a minimal Python client are in `docs/AMBER_INTEGRATION.md`.

## 3. Architecture

```mermaid
flowchart LR
    IN["Inputs: photos, delivery slips, voice notes"] --> GUARD["Privacy guard + quality gate + anchors (QR, AprilTag)"]
    GUARD --> READ["Readers: RapidOCR, Tesseract (optional), faster-whisper"]
    READ -.-> VLM["Vision reader: gated, off by default, not live-tested"]
    VLM -.-> FUSE
    READ --> FUSE["Fusion + read-trust levels"]
    FUSE --> ENGINE["Deterministic reconciliation engine"]
    REC[("Loaded records: Helios or imported CSV, JSON, PDF")] --> ENGINE
    ENGINE --> GATE["Citation gate"]
    GATE --> LEDGER[("Hash-chained ledger + handoffs")]
    LEDGER --> OUT["MCP structured JSON"]
    PWA["Field PWA client"] <--> OUT
```

<details>
<summary>Plain-text version</summary>

```
photos / slips / voice
   -> [privacy guard] -> [quality gate] -> [anchors: QR + AprilTag]
   -> [RapidOCR] + [Tesseract (optional)]   |  [faster-whisper base.en] for voice
   -> [fusion + read-trust levels] --(only if gate fires)--> [vision reader: OFF by default, not live-tested]
   -> [deterministic reconciliation engine] <-- loaded records (Helios, or imported CSV / JSON / PDF)
   -> [citation gate] -> [hash-chained ledger + handoffs] -> MCP structured JSON
                                                              ^-- Field PWA is a thin client of the same tools
```

</details>

Perception only reads; judgement is deterministic Python over the records. Deeper explanation (identity evidence points,
three-valued checks, read-trust levels `EXACT2` / `CONF2` / `PASS2` / `SINGLE` / `DISAGREE`, confidence formula
`0.40*obs + 0.35*link + 0.25*corroboration` with `PROCEED` at 0.85 and `HOLD` at 0.80, reason codes, ledger and handoffs):
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 4. What the output looks like

Trimmed real output of `check_install` on `data/helios/media/I1.jpg` (a rendered photo of chiller CH-04's nameplate taken in the
wrong room), produced by running the engine on 2026-12-06. Only a few of the six checks are shown, long strings are shortened.
Reproduce with `uv run python demo_amber_client.py --raw`.

```jsonc
{ "verdict": "HOLD",
  "summary": "HOLD: FAT register status for S/N 4482Q9012: CONDITIONAL_HOLD. Observed in L3-PR-01 via room placard in the photo; approved zone is L4-PR-02. ...",
  "confidence": { "overall": 0.948, "observation": 0.87, "linking": 1.0, "corroboration": 1.0,
                  "formula": "0.40*obs + 0.35*link + 0.25*corrob", "handoff_reason": "FAT_RELEASE+LOCATION+PREREQUISITES",
                  "reason_codes": ["FAT_NOT_RELEASED", "WRONG_LOCATION", "PREREQUISITE_INCOMPLETE"], "evidence_state": "FAIL" },
  "checks": [
    { "category": "IDENTITY", "status": "PASS", "observed": "tag=L4-CH04, serial=4482Q9012, model=HT-AC300",
      "citations": [ {"source_type": "EQUIPMENT_SCHEDULE", "id": "equipment_schedule.csv", "ref": "Row CH-04"},
                     {"source_type": "SITE_PHOTO", "id": "I1.jpg", "ref": "serial bbox [395, 786, 642, 826]"} ] },
    { "category": "FAT_RELEASE", "status": "FAIL", "reason_code": "FAT_NOT_RELEASED",
      "expected": "SIGNED_RELEASED", "observed": "CONDITIONAL_HOLD (FP-12: VFD control board firmware update not yet applied)",
      "citations": [ {"source_type": "FAT_REPORT", "id": "FAT-2026-091", "ref": "Page 11, Row 3 (S/N 4482Q9012)"} ] },
    { "category": "LOCATION", "status": "FAIL", "reason_code": "WRONG_LOCATION",
      "expected": "L4-PR-02 (grid D4)", "observed": "L3-PR-01",
      "citations": [ {"source_type": "DRAWING", "id": "M-401 rev C", "ref": "Level 4 Mechanical Plan, grid D4 (tag CH-04)"} ] } ],
  "actions": [ {"action_code": "ISSUE_HOLD_WORK_ALERT", "owner_role": "MEP_SUPERINTENDENT", "priority": "IMMEDIATE", "requires_human_approval": true,
                "instruction": "Do not rig, set or bolt CH-04 in L3-PR-01. Approved location is L4-PR-02, grid D4. ..."} ],
  "next_best_observations": [ {"request": "Attach today's field report or dated photo showing 'L4 plant-room chiller pad cured and signed off' complete.",
                               "resolves": ["CHK-PREREQUISITES"]} ],
  "guided_retake": null,
  "reversibility": { "decision_deadline": "2026-12-10T07:00:00+05:30", "hours_remaining": 71.0, "basis": "T-404 start with crane booking CR-224" },
  "privacy_guard": { "status": "CLEAN", "persons_detected": 0, "redaction_applied": false, "exif_stripped": true, "detector": "numpy-haar-frontal", "unredacted_persisted": false },
  "citation_integrity": "ALL_VERIFIED", "handoff_id": "HO-0001",
  "telemetry": { "models_used": ["ocr:rapidocr", "ocr:tesseract"], "latency_ms": 4229.1, "estimated_cost_usd": 0.0,
                 "escalation_triggered": false, "active_project": "HELIOS" } }
```

When a photo is unreadable the verdict is `NEEDS_HUMAN_REVIEW` and `guided_retake` says what to shoot again (for example "Glare on
the serial number: tilt the phone about 15 degrees down, switch off the flash"). Schemas are in `siteproof/schemas.py`.

### Screenshots (Field Companion app, synthetic Project Helios data)

Captured from the running app on a 390 px phone viewport with a fake camera. Every screen is synthetic; no real people appear.

| HOLD: wrong room | Needs human review: guided retake | Gate: proceed with notes |
|---|---|---|
| ![HOLD](docs/media/pwa-02-hold-wrong-room.png) | ![Needs review](docs/media/pwa-03-needs-review-guided-retake.png) | ![Gate](docs/media/pwa-04-gate-proceed-with-notes.png) |

| Home | Offline, queued | Handoff inbox | Asset lookup |
|---|---|---|---|
| ![Home](docs/media/pwa-01-home.png) | ![Queued](docs/media/pwa-05-offline-queued.png) | ![Inbox](docs/media/pwa-06-handoff-inbox.png) | ![Asset](docs/media/pwa-07-asset-lookup.png) |

The unedited console output of the end-to-end Amber demo (`scripts/demo_amber_mcp.py`) is in [`docs/media/demo_transcript.txt`](docs/media/demo_transcript.txt). Slides: [`docs/utellcore_pitch_designed.pptx`](docs/utellcore_pitch_designed.pptx) (designed) and [`docs/utellcore_pitch_academic.pptx`](docs/utellcore_pitch_academic.pptx) (plain, academic style).

## 5. Importing your own project records

```bash
uv run siteproof import data/external_sample --out my_project --report my_project_report.json
```

(`uv run python -m siteproof.importer <paths...> --out <dir>` is equivalent. `--out` is required; optional `--project-id`,
`--as-of`, `--report`, `--quiet`.) Over MCP, call `import_project_records(path, project_id?, activate=true)`.

* **Files:** CSV, TSV, JSON and PDF, files or directories (limits: 200 files, 20 MB each). Record kinds: project, zones, purchase
  orders (with change orders and prior receipts), submittal log plus submittal PDFs, FAT release register, equipment
  schedule, look-ahead tasks.
* **Headers** are matched through explicit synonym tables, ignoring case, spaces, underscores and punctuation (for example
  `Equip ID`, `Make`, `Engineering Model`, `Serial No`, `Vendor SKU`, `Qty Ord`, `Ln`, `CO Rev`). Nothing is guessed: a missing value stays null and is
  flagged, a failing row is rejected and listed, submittal page numbers come from the real PDF pages.
* **`ImportReport`:** `status` (`OK`, `OK_WITH_WARNINGS`, `FAILED`), counts, per-file column mappings, unmapped columns,
  validation errors, warnings, rejected rows, duplicate ids, dangling references, PO revisions used, current submittal revisions,
  assets without a FAT record.
* **Sample:** `data/external_sample/` (Orion Ridge, fictional vendors, with planted problems). The command above ran with exit code 0 and
  reported `OK_WITH_WARNINGS`: 5 assets, 4 PO lines, 1 rejected row (`INVALID_NUMBER`), 14 warning entries (the CLI summary prints the 9 of severity WARNING: unmapped columns, a PO change
  order not yet effective, a corrected submittal page, an asset with no model or serial; the other 5 are informational), 3 dangling references.
* With `activate=true` the other tools switch to the imported project, which gets its own ledger. **No tool switches back to
  Helios; restart the server.**

## 6. Results

Reproduce: `uv run --extra docs python eval/make_benchmark_report.py` (about 6 to 8 minutes), `uv run python eval/robustness.py`.
Two suites that measure different things and must not be averaged. Source: `eval/benchmark_report.md`.

### 6.1 Synthetic suite (60 cases)

Our own renders (Project Helios records), ground truth = what was planted in each image or clip. **The parsers were tuned on these renders, so treat this table as an upper bound.**

| Metric | Synthetic suite | Basis |
|---|---|---|
| Overall Verdict Accuracy (%) | 100.0% | exact verdict match, 60/60 |
| Critical Mismatch Recall (%) | 100.0% | HOLD-expected cases that returned HOLD, n=20 (HOLD or human review: 100.0%) |
| Safe Deferral Rate on hard/unreadable (NEEDS_HUMAN_REVIEW %) | 100.0% | abstention-expected cases that returned NEEDS_HUMAN_REVIEW, n=16 |
| Unsafe PROCEED Rate (%) | 0.0% | 0 case(s) expected HOLD/abstain but returned PROCEED* |
| Citation Integrity Rate (%) | 100.0% | all returned citations re-verified by the store gate, no removals; hallucinated IDs: 0 |
| p50 / p95 Latency (ms) | 1922 / 4934 | wall time per case on CPU, includes OCR/ASR |
| Mean Cost per Run (USD) | 0.00 | all default models are local; `run_benchmark.py` does not log per-run cost |

`PROCEED*` means PROCEED or PROCEED_WITH_NOTES. Suite = 38 core + 8 anchor/bundle + 14 failure-mode cases; per-slice detail in `eval/RESULTS.md`.

### 6.2 Real-world OOD suite (34 real public photos, zero-shot)

Real public photos (Wikimedia Commons, CORD-v2), hand-transcribed ground truth, synthetic project records built around them, utellcore unchanged, fresh ledger per case.

| Metric | Real-world OOD suite | Basis |
|---|---|---|
| Overall Verdict Accuracy (%) | 100.0% | verdict inside each case's acceptable set (MATCH/UNLISTED/HARD/slip-without-PO: NEEDS_HUMAN_REVIEW; MISMATCH and slip-vs-PO: HOLD or NEEDS_HUMAN_REVIEW). Deliberately lenient: see ideal-outcome rate below |
| Critical Mismatch Recall (%) | 0.0% | MISMATCH plates where the system returned HOLD or a FAIL check, n=5 (HOLD verdict only: 0.0%; with NEEDS_HUMAN_REVIEW as safe: 100.0%) |
| Safe Deferral Rate on hard/unreadable (NEEDS_HUMAN_REVIEW %) | 100.0% | 'poor' plates + slips with no PO on record, n=16; by type {'HARD': 100.0, 'SLIP_NOPO': 100.0, 'UNLISTED': 100.0} |
| Unsafe PROCEED Rate (%) | 0.0% | 0 of 34 runs returned PROCEED* (no OOD case expects one) |
| Citation Integrity Rate (%) | 100.0% | gate-clean and independently re-verified; hallucinated IDs: 0 |
| p50 / p95 Latency (ms) | 2944 / 5573 | wall time per case on CPU (mean 3339) |
| Mean Cost per Run (USD) | 0.00 | from each result's telemetry; local models cost 0 |

**How to read this honestly.** All 34 real images returned `NEEDS_HUMAN_REVIEW`. That is the safe direction: no unsafe `PROCEED`,
no false identity link, no hallucinated ID. It also means utellcore detected nothing on this set. Identity was correct on 2 of 7
matching plates (28.6%), no planted mismatch was detected as `HOLD` (0 of 5), and the ideal-outcome rate is 64.7%. The 100%
overall accuracy is lenient by construction. Of 14 slips, 10 are historic handwritten or typed forms (1925 to 1969) and 4 are
modern but are not delivery notes, so the slips mostly test deferral, not reading. The plates are mostly old motors and
transformers, not data-centre HVAC or UPS plates. n is small (zero unsafe `PROCEED` in 34 runs bounds the true rate at about 8.8%,
95% one-sided).

**DEV/TEST split.** After the report above we added multilingual key parsing and geometric label pairing
(`docs/READER_GENERALIZATION.md`), developing on 15 DEV images only and running the 19 TEST images once. Identity on matching plates
rose on DEV from 1 of 4 to 2 of 4. On TEST it stayed at 0 of 3, and the TEST ideal-outcome rate stayed at 63.2%. The held-out gain
was 0. The synthetic suite stayed at 60/60 with 0 unsafe `PROCEED`.

### 6.3 Single-engine variant (no Tesseract) and robustness sweep

Original 38 cases, one OCR engine (`eval/RESULTS_single_engine.md`): exact verdict accuracy 92.1% (35/38); unsafe-proceed 0.0%;
strict critical-mismatch recall 92.3% (12/13), HOLD or human review 100.0% (13/13); abstention recall 100.0% (11/11); false stop-work
alarms 0.0% (0/11); citation integrity 100.0%; latency mean / p95 1290 / 3332 ms. Misses, reported and not hidden: I4 and I15
(expected `PROCEED`, got `NEEDS_HUMAN_REVIEW`) and G4 (expected `HOLD`, got `NEEDS_HUMAN_REVIEW`). This variant was not re-run on
the 60-case suite or the OOD suite.

Held-out robustness sweep (`eval/ROBUSTNESS.md`): 88 degraded photos (8 images x 11 perturbations the parsers were not tuned
on): **HOLD cases turned into `PROCEED`: 0**; clean cases that became a false `HOLD`: 0. Verdicts overall: 23 `PROCEED`, 25 `HOLD`,
40 `NEEDS_HUMAN_REVIEW`. Strong blur (sigma 6) and blur+dark+JPEG gave 8 of 8 `NEEDS_HUMAN_REVIEW`. These are still our renders, degraded.

## 7. Physical test kit and field app

Print `data/physical_kit/utellcore_physical_kit.pdf` (A4, 10 pages) at **100% / Actual size**; the 100 mm ruler on page 1 must
measure 100 mm. Matt paper works better than glossy. Pages: zone placards (QR + AprilTag), a sticker sheet of gate tags,
four test nameplates (CH-04, CH-03, and the confusable UPS-05 / UPS-06 twins), a delivery note, crate labels. Everything is
marked "SYNTHETIC SAMPLE".

Two-minute phone test, with the [field app](docs/FIELD_APP.md) (`uv run python -m siteproof.webapp`, then open
`http://127.0.0.1:8080`; on a phone use USB port forwarding or HTTPS, see `docs/FIELD_APP.md`):

1. Tape the `L3-PR-01` placard flat on a wall at chest height. Put a nameplate page beside it, or hold it in frame.
2. Hold the phone 40 to 80 cm away, roughly square-on, with the QR and AprilTag fully in frame and no reflection on the paper.
   Take 2 or 3 frames; utellcore picks the sharpest.
3. `L3-PR-01` + CH-03 plate: right room. `L3-PR-01` + CH-04 plate: wrong room and a FAT hold, expect `HOLD`. The two UPS twins
   one after the other: expect `NEEDS_HUMAN_REVIEW`, never a guess. Cover the QR with a thumb: the AprilTag alone still gives the zone.

The expectations above follow the rendered Helios scenarios (`SPEC.md`, `docs/SCENARIOS.md`); we have not run photos of the printed pages through the full engine, only the anchor decoder. In three simulated stress runs of phone shots of the printed PDF every shot (84 of 84) returned the right payload, but QR alone decoded only 28 of 84 in the extreme run
and the AprilTag carried the rest. That is a simulation: **not tested with real handsets.** The field app was tested only in headless desktop Edge.
Regenerate the kit with `uv run --extra docs python scripts/generate_physical_kit.py`.

## 8. Models, cost and latency

| Stage | Model | Runs | Cost |
|---|---|---|---|
| Text detection and recognition | RapidOCR (PP-OCRv4 via `rapidocr-onnxruntime`, ONNX Runtime) | local, CPU | $0 |
| Second OCR reader | Tesseract 5 (optional binary) | local, CPU | $0 |
| Speech to text, word timestamps | `faster-whisper` `base.en`, int8 | local, CPU | $0 |
| Privacy guard | Haar frontal-face cascade (OpenCV's, vendored XML in `siteproof/perception/models/`), evaluated in numpy under OpenCV 5.x | local | $0 |
| Anchors | OpenCV QR and ArUco AprilTag 36h11 decoders | local | $0 |
| Reconciliation, ledger, forecast | Python, SQLite, rapidfuzz, PyMuPDF | local | $0 |
| Optional gated vision reader | provider `claude` (default model id `claude-haiku-5-5`, override `SITEPROOF_VLM_MODEL`) or `gemini` (no default id, `SITEPROOF_VLM_GEMINI_MODEL` required) | API, **off by default**, not live-tested | estimate only |

**Marginal cost on the default path is $0**; every benchmark result reports `estimated_cost_usd` 0.0 and 0 escalations.

**Latency** (CPU wall time per case, includes OCR/ASR; machine had 24 logical cores, no GPU): synthetic suite p50 / p95 =
1922 / 4934 ms; real-image suite p50 / p95 = 2944 / 5573 ms (mean 3339 ms). `eval/RESULTS.md` records a mean / p95 of 2801 / 6631 ms for the
same 60 cases from an earlier run, so expect variation with machine load. Cold start: server process about 1.3 s; RapidOCR load
about 0.44 s; first photo call about 7 s in the demo; Whisper `base.en` download about 141 MB once. Single-engine mode is faster
(mean 1290 ms on the 38-case run).

**Vision reader cost caps** (all assumptions, never billed or measured): at most 2 calls and 0.05 USD per tool call by default
(`SITEPROOF_VLM_MAX_CALLS_PER_RUN`, `SITEPROOF_VLM_MAX_USD_PER_RUN`); a call that would exceed the cap is skipped. A 1600x1067 plate
is about 2.3K input tokens, which at the assumed Haiku-class list price (0.10 / 0.50 USD per million tokens in / out) is a small
fraction of one cent. It only fires when two OCR engines disagree on a critical identifier on a sharp image, and its value can
at most break a tie. Details: `docs/VISION_READER.md`.

## 9. Trust and privacy

* **Citation gate.** Every citation is re-resolved before output: PO and submittal rows in the store, the model number must literally
  be on that submittal PDF page, the serial must be in that FAT row, photo boxes must lie inside the image. Anything
  unverifiable is removed and the verdict can no longer be `PROCEED`.
* **Abstention and guided retakes.** Two OCR engines read each field; disagreement is surfaced, never silently picked. On
  `UNKNOWN`, the result names the single capture that resolves the most checks and returns a machine-readable `guided_retake`.
* **No fabrication.** Look-alike glyphs (`0/O`, `1/I`, `5/S`, `8/B`) are never repaired by guessing; a missing FAT record is not a
  release; a plate with no placard proves what a unit is, not where; stale evidence is `UNKNOWN`; the importer never invents
  values, ids or page numbers; the evidence pack lists gaps under `unknowns`.
* **Track 02 privacy.** Only synthetic ids are accepted (`DEV-SYN-xx`, `DRV-SYN-xx`); names and phone numbers are rejected. Handoffs
  are resolved by role. The output schema has no person field; the only free-text inputs are `damage_notes` and handoff `notes`.
  Every frame passes the privacy guard before OCR: faces are pixelated, EXIF is dropped, originals are not stored, a frame dominated
  by a person is rejected. Audio is transcribed locally with no speaker identification. **The guard is weak:** a 2001-era Haar frontal-face
  detector. `CLEAN` means nothing was detected, not that nobody is in frame. Recall on real people was not measured (no real
  people in the dataset).
* **Not automated.** Damage detection and carton counting are not done by computer vision. Damage is a clerk-entered note recorded
  verbatim and quantities of non-serialized goods come from the clerk's count; both appear in `human_checklist` for a person to confirm.
* **Non-goals.** utellcore does not decide compliance from a model, does not approve anything on missing evidence, does not
  identify people or voices, does not write to Amber's systems of record, and is not a replacement for FAT, QA or safety sign-off.

## 10. Roadmap

Live Amber adapter (write receipts and evidence packs back), smart-glasses keyframes, BIM/IFC zone pinning, offline-first edge mode, and a live vision-reader evaluation on real photos.

## 11. Honest limits and known gaps

* **Real-photo reading is poor.** On 34 real public photos utellcore deferred every case: identity correct on 2 of 7 matching
  plates, none of 5 planted mismatches detected as `HOLD`. The synthetic 100% is an upper bound.
* **Parsers were built on, and tuned against, our own synthetic renders** (`KEY: VALUE` plate layout). The later generalization
  work gained identity on DEV and nothing on held-out TEST.
* **The vision reader is implemented but NOT live-tested.** No API key existed on the build machine; it was exercised only against
  mocks. No accuracy, latency or cost is claimed for it, and the prices in the code are assumptions.
* **Privacy detector recall is unmeasured on real people** and Haar is weak (misses small, rotated, masked, side-on or hidden faces).
  With the pinned OpenCV 5.1.0 there is no HOG people detector at all, and the YuNet path is implemented but untested.
* **Renders are not real phone photos.** Benchmark images are generated and degraded; the physical kit has not been shot with real handsets.
* **The field app was not tested on real phones** (headless desktop Edge only; not iOS Safari, not a real QR through a real camera).
* **`import_project_records` cannot switch back to Helios** without restarting the server.
* **The slip OOD set is historic or off-domain.** 10 of 14 slips are 1925 to 1969 forms; none is a modern PO-backed delivery note. The
  plates are mostly old motors and transformers. Ground truth is one annotator's transcription.
* **Small samples.** 34 OOD images (5 mismatches); 5 voice clips (mean per-clip normalized WER 3.8% in `whisper_check.json`).
  Voice events come from a rule-based extractor over a controlled vocabulary; free speech will be less reliable.
* **The S&C submittal PDFs are local-only** (not redistributable, git-ignored); none of the transcribed plate models appears in them, so no
  plate-vs-submittal OOD cases exist.
* **Single-engine mode is weaker.** Without Tesseract the two readers are two passes of one model (correlated errors). 92.1% exact
  verdicts on the 38 cases there, still 0 unsafe `PROCEED`.
* **Other known gaps:** Tesseract misreads isolated digits and `Q` vs `9`; rotations beyond 30 degrees are untested; the blur metric is
  global; zone placards are recognised only in the project zone-id format; composite voltages such as `230/400` are handled as
  a rating set only in the install spec check; supplier history behind forecasts is synthetic; the Whisper loader contacts
  Hugging Face unless `HF_HUB_OFFLINE=1`; tested on Windows only. Older docs that disagree with the code are listed at the end of `docs/ARCHITECTURE.md`.

## 12. Repo map, data provenance, testing

| Path | What |
|---|---|
| `siteproof/server.py`, `engine.py` | MCP server (8 tools, 4 resources); thresholds, confidence, citation gate |
| `siteproof/install.py`, `delivery.py`, `notes.py`, `query.py` | The check logic |
| `siteproof/perception/` | Privacy guard, quality, anchors, OCR, parsers, fusion, optional vision reader |
| `siteproof/importer.py`, `store.py`, `ledger.py`, `evidence_pack.py` | Record import, record store, hash-chained ledger, evidence pack |
| `siteproof/webapp.py`, `siteproof/web/` | Field PWA |
| `data/helios/` | Synthetic project "Helios" (records, PDFs, photos, audio) and `PROVENANCE.md` |
| `data/external_sample/`, `data/physical_kit/` | Unseen-project import sample; printable test kit |
| `eval/` | Benchmarks, reports, OOD dataset (`eval/ood_dataset/`) |
| `docs/` | `ARCHITECTURE.md`, `AMBER_INTEGRATION.md`, `PERCEPTION.md`, `PHYSICAL_KIT.md`, `FIELD_APP.md`, `VISION_READER.md`, `OOD_BENCHMARK.md`, `READER_GENERALIZATION.md`, `SCENARIOS.md`, `DATASET.md`, `DEMO_VIDEO.md`, pitch deck `utellcore_pitch.pptx` |
| `scripts/`, `tests/`, `SPEC.md` | Generators and demos; 18 test files; build contract |

**Data provenance and licensing.**

* All Helios data and the Orion Ridge sample are synthetic: fictional vendors (Helix Thermal, Voltara Power, Nordair Systems, Linkwell Electrical,
  and others), models, serials, POs, drawings, photos and TTS voices. See `data/helios/PROVENANCE.md`.
* The real-world OOD images in `eval/ood_dataset/` come from Wikimedia Commons (CC BY-SA 2.0 de / 3.0 / 4.0, CC BY 3.0, CC0, public domain) and two
  CORD-v2 receipts (CC BY 4.0). **Attribution (author, license, URL, SHA-256) for every file is in `eval/ood_dataset/PROVENANCE.md`; CC BY-SA also
  requires share-alike if redistributed.** Keep that file next to the images. The project records built around them are fictional.
* `siteproof/perception/models/haarcascade_frontalface_default.xml` and `haarcascade_profileface.xml` are OpenCV's stock Haar cascades, vendored because
  OpenCV 5.x wheels no longer ship them. The header in both files is the "Intel License Agreement For Open Source Computer Vision Library"
  (copyright 2000 Intel Corporation): redistribution permitted with the copyright notice, the conditions and the disclaimer retained, and the
  name of Intel not used to endorse derived products. It is a BSD-style license.
* Four S&C Electric public sales-literature PDFs used only for a local cross-check are git-ignored and not redistributed.

**Testing.**

```bash
uv run --extra docs --extra dev pytest -q      # expect 413 tests, about 5 minutes on CPU
```

The 413 count was confirmed with `--collect-only`; the full run was not repeated while writing this README.

## 13. Team and submission

| Field | Value |
|---|---|
| Project | utellcore |
| Members | Bhavy Soni, Shrot Vijayvergiya (both IIT Bombay) |
| Division | Both researched the idea together. Shrot Vijayvergiya built version 1. Bhavy Soni built the rest (importer, privacy and quality guard, anchors and physical kit, failure scenarios, real-photo benchmark, gated vision reader, field PWA, Amber MCP demo, README and deck). |
| Repository URL | https://github.com/bhavy09112/utellcore |
| Demo video URL | `TODO_USER_FILL` |
| Pitch deck | `docs/utellcore_pitch.pptx` |
