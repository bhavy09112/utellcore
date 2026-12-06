# SiteProof — proof-carrying site checks for Amber

**Kaya AI Grand Challenge · Edition 2 · Track 02: Contextual Intelligence**

Amber knows every purchase order, submittal and schedule. It cannot see the job site. SiteProof is an **MCP server Amber can call** that turns what the site shows — a phone photo of a nameplate, a delivery note, a voice note from a walk — into a **verdict someone can act on tomorrow**, and refuses to guess when the evidence is not there.

```
PROCEED  |  PROCEED_WITH_NOTES  |  HOLD  |  NEEDS_HUMAN_REVIEW
```

Every precondition is **three-valued** (`PASS` / `FAIL` / `UNKNOWN`). **Absence of evidence is never approval.** A unit is only cleared when *every* required fact has proof, and every claim cites its source: PO line, submittal page, FAT-report row, drawing grid, photo bounding box, or audio seconds.

> Everything in this repo is **synthetic**: the "Project Helios" data center, its vendors (Helix Thermal, Voltara Power, …), models, serials, POs, drawings, photos and voices are fictional and labelled as such. There are no real people, brands, or confidential data. See `data/helios/PROVENANCE.md`.

---

## 90-second start

```bash
# prerequisites: Python >= 3.11 and uv (https://docs.astral.sh/uv/)
cd siteproof
uv sync --extra dev --extra speech        # installs everything incl. faster-whisper
uv run python data/build_records.py       # (already committed) regenerate records
uv run python demo_amber_client.py        # a stand-in for Amber: real MCP over stdio, full demo story
uv run python eval/run_benchmark.py       # 38 labelled cases, prints the metrics below
uv run pytest -q                          # 88 tests
uv run python -m siteproof.webapp         # optional field UI at http://127.0.0.1:8080
```

First call loads the OCR model (~0.5 s) and, for voice notes, downloads Whisper `base.en` once (~140 MB, then cached).
**Tesseract is optional.** With it installed (`winget install UB-Mannheim.TesseractOCR`, `apt install tesseract-ocr`, `brew install tesseract`) SiteProof uses two independent OCR engines; without it, it falls back to two passes of RapidOCR and says so in every output (see *Honest limits*).

### Connect Amber (or any MCP client)

stdio (Claude Desktop / Cursor / any MCP host):

```json
{ "mcpServers": { "siteproof": {
    "command": "uv", "args": ["run", "--directory", "/path/to/siteproof", "python", "-m", "siteproof.server"] } } }
```

Streamable HTTP: `uv run python -m siteproof.server --http --port 8765`.
Image/audio arguments accept a server-side path, or a base64 / `data:` URI.

---

## The three moments it fixes

| Moment | Tool | What Amber gets back |
|---|---|---|
| **Right thing, right place?** A crew is about to set a chiller. | `check_install` | Nameplate → unit identity → approved submittal spec/revision → FAT release for *that serial* → room placard vs drawing zone → prerequisite trades done → verdict, with the next best photo if anything is unknown. |
| **Is the truck what we ordered?** Gate, queue, driver waiting. | `check_delivery` | Per-line reconciliation against the *cumulative* PO ledger (phased deliveries are never false shortages), serial/FAT quarantine, laydown zone, shortage forecast *range*, and a **signature with footnotes**: `line 2: received - QUARANTINE | line 3: 1 of 2 counted`. |
| **What was decided out loud?** Site-walk calls that never reach a system. | `log_site_note` | Voice → typed events with audio timestamps (relocation / hold / delay / damage), each linked to PO/tag/task and checked against the records. Decisions that contradict the plan return `HOLD`. |
| **Where is it, is it ready?** | `query_asset` | Custody history with evidence grades and *ages*, approved vs last-seen location, readiness, and an explicit list of **unknowns**. |
| Human in the loop | `list_handoffs`, `resolve_handoff` | Open escalations; resolving appends to a hash-chained audit ledger (by *role*, never by name). |

Resources: `siteproof://project/{id}/asset/{tag}`, `…/handoffs/pending`, `…/zone/{zone}`, `siteproof://ledger/verify`.

### What a result looks like (trimmed `check_install`, real output for photo `I1.jpg`)

```jsonc
{ "verdict": "HOLD",
  "summary": "HOLD: FAT register status for S/N 4482Q9012: CONDITIONAL_HOLD. Observed in L3-PR-01 via room placard in the photo; approved zone is L4-PR-02. …",
  "confidence": { "overall": 0.948, "observation": 0.95, "linking": 1.0, "corroboration": 1.0,
                  "formula": "0.40*obs + 0.35*link + 0.25*corrob", "handoff_reason": "FAT_RELEASE+LOCATION+PREREQUISITES" },
  "checks": [
    { "category": "LOCATION", "status": "FAIL", "expected": "L4-PR-02 (grid D4)", "observed": "L3-PR-01", "evidence_grade": "A",
      "citations": [ {"source_type":"DRAWING","id":"M-401 rev C","ref":"Level 4 Mechanical Plan, grid D4 (tag CH-04)"},
                     {"source_type":"EQUIPMENT_SCHEDULE","id":"equipment_schedule.csv","ref":"Row CH-04"},
                     {"source_type":"ZONE","id":"L3-PR-01","ref":"Level 3 plant room"} ] },
    { "category": "FAT_RELEASE", "status": "FAIL", "observed": "CONDITIONAL_HOLD (FP-12: VFD control board firmware update not yet applied)",
      "citations": [ {"source_type":"FAT_REPORT","id":"FAT-2026-091","ref":"Page 11, Row 3 (S/N 4482Q9012)"} ] } ],
  "actions": [ {"action_code":"ISSUE_HOLD_WORK_ALERT","owner_role":"MEP_SUPERINTENDENT","priority":"IMMEDIATE","requires_human_approval":true,
                "instruction":"Do not rig, set or bolt CH-04 in L3-PR-01. Approved location is L4-PR-02, grid D4."} ],
  "reversibility": { "decision_deadline":"2026-12-10T07:00:00+05:30", "hours_remaining":71.0, "basis":"T-404 start with crane booking CR-224" },
  "citation_integrity": "ALL_VERIFIED", "handoff_id": "HO-0003",
  "telemetry": { "models_used": ["ocr:rapidocr","ocr:tesseract"], "latency_ms": 2322, "estimated_cost_usd": 0.0 } }
```

Full schemas are in `siteproof/schemas.py` and are advertised as MCP `outputSchema` for every tool.

---

## Why you can trust it (and how it earns the 20%)

1. **Perception only reads. Judgement is deterministic.** No model is ever asked "is this chiller in the right room?". OCR/ASR extract fields; Python reconciles them with the records.
2. **Two readers or no confidence.** Two OCR engines read each field; disagreement is surfaced and never silently picked. Look-alike glyphs (`0/O`, `1/I`, `5/S`, `8/B`) are never "repaired" by guessing.
3. **Identity needs independent keys.** Serial, tag and model each carry evidence points; a unit is only named at ≥ 1.0. *Confusable twins* (two registered serials that differ only by a look-alike glyph) force a second key (e.g. the tag).
4. **Three-valued preconditions.** `UNKNOWN` can never become `PROCEED`. A missing FAT record is *not* a release; a plate with no placard proves *what* the unit is, not *where*; a "complete" prerequisite backed by 19-day-old evidence is `UNKNOWN`. A tag that was *seen* but is unreadable is never treated as absent.
5. **Next-best observation.** On `UNKNOWN`, SiteProof asks for the single capture that resolves the most checks ("photograph the S/N line, no flash"), never a generic "send more photos".
6. **Citation-integrity gate.** Every citation is re-resolved against the record store and the PDF text itself (`PyMuPDF`: the model number must literally be on that submittal page; the serial must be in that FAT row; photo boxes must lie inside the image) before returning. Anything unverifiable is removed and the verdict can no longer be `PROCEED`.
7. **Calibrated, transparent confidence** `0.40·obs + 0.35·link + 0.25·corrob` (not an LLM-invented number). `PROCEED` needs ≥ 0.85; `HOLD` needs ≥ 0.80, otherwise it escalates.
8. **Last responsible moment.** Derived *only* from the schedule and crane bookings ("correcting CH-04 is cheap for 71 h; after the T-404 crane booking it is not"), never guessed.
9. **Honest forecasts.** Shortage ETAs are 80 % empirical split-conformal ranges over supplier history, with `P(arrives before the install task)`, and the forecaster **abstains** when history is too short (n < 8).
10. **Tamper-evident memory.** An append-only SQLite ledger (hash-chained, restart-safe). A human override is a *new* event, never an edit.

### Privacy by construction (Track 02 rule)
Only synthetic IDs are accepted (`DEV-SYN-04`, `DRV-SYN-19`); names or phone numbers are rejected. The output schema has **no person-identifying field**: only synthetic device/driver IDs and *roles* (the sole free-text inputs are the clerk's `damage_notes` and a handoff's `notes`, which should never contain names). Frames pass a person/face detector and are pixelated *before* OCR; EXIF is dropped; originals are never stored. Audio is transcribed locally; no speaker identification, voice embedding or name is computed.

---

## Results (reproduce: `uv run python eval/run_benchmark.py` · `uv run python eval/robustness.py`)

**38 labelled cases** (install, gate, voice, query) with ground truth taken from what was planted in each image/clip. Fresh ledger per case.

| metric | two OCR engines | one OCR engine (no Tesseract) |
|---|---|---|
| exact verdict accuracy | **100 %** (38/38) | 92.1 % (35/38) |
| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED) | **0 %** | **0 %** |
| critical-mismatch recall (HOLD or human review) | 100 % (13/13) | 100 % (13/13) |
| abstention recall on unmatchable cases | 100 % (11/11) | 100 % (11/11) |
| false stop-work alarms on clean/phased deliveries | 0 % (0/11) | 0 % |
| citation integrity (all re-verified) / hallucinated IDs | 100 % / 0 | 100 % / 0 |
| latency mean / p95 (CPU, includes OCR + Whisper) | 1.9 s / 4.9 s | 1.3 s / 3.3 s |
| marginal model cost per run | $0.00 | $0.00 |

**Held-out robustness sweep** — 88 photos degraded in ways the parsers were *not* tuned on (blur σ 1.5/3/6, dark, over-exposed, 12° rotation, ×0.35 down-scale, JPEG q12, noise σ25, occlusion bar, blur+dark+JPEG): **0 unsafe flips** and **0 false HOLDs**; verdicts degrade toward `NEEDS_HUMAN_REVIEW` as the photo gets worse (σ6 blur: 8/8 abstain). Table in `eval/ROBUSTNESS.md`.

> Caveat we want you to see: the benchmark images are *our own renders* and the parsers were tuned on them, so treat the 100 % as an upper bound. The robustness sweep and the single-engine column are our attempts to measure what happens off that distribution. Misses are never hidden: `eval/RESULTS*.md` list them.

### Models, cost and latency (per run)

| Stage | Model | Runs | Latency (CPU, warm) | Cost |
|---|---|---|---|---|
| Text detection + recognition | RapidOCR (PP-OCRv4, ONNX) | local | plate 1.5 s · slip 2.7 s · cargo 2.0 s | $0 |
| Second reader | Tesseract 5 (optional) | local | included above | $0 |
| Speech → text, word timestamps | `faster-whisper base.en` (int8) | local | ~1–2 s per 12 s clip | $0 |
| Person/face guard | OpenCV HOG + Haar | local | ~0.15 s | $0 |
| Reconciliation, ledger, forecast | Python + SQLite + rapidfuzz | local | < 50 ms | $0 |
| *Optional* blind VLM third reader | `claude-sonnet-5-5` (`SITEPROOF_VLM=claude`, `uv sync --extra claude`) | API | not measured | not measured |

The optional Claude reader is implemented behind a mockable interface and its prompt never contains an expected value ("read me the full model number", never "is this the YCAV-0400?"). **It was not run live** (no API key on the dev machine), so we report no accuracy or cost for it.

---

## Honest limits

- **Synthetic, rendered photos.** Perception was validated on rendered-and-degraded images, not on real site photos. We expect more abstentions on real glare/dirt, and the safe direction is built in.
- **No object counting.** Quantities of non-serialized goods come from the receiving clerk's count (`manual_counts`, evidence grade D) or serial labels. Unseen is reported as *not observed*, never as *short*. **Damage is not auto-detected**; clerk-reported damage is recorded verbatim.
- **Single-engine mode is weaker.** Without Tesseract the two readers are two passes of the same model (correlated errors). Outputs label them `rapidocr_full` / `rapidocr_crop`, give them lower trust, and grade evidence `B` not `A`.
- **Voice notes** use a rule-based event extractor over a controlled vocabulary, tested on 5 synthetic clips (normalised WER 3.9 %). Free-form speech will be less reliable; unresolved referents ("that unit") are flagged, not guessed.
- Zone placards are recognised in the project zone-id format only. The people/face detector is basic (recall on real people not measured).
- The supplier history behind the forecasts is synthetic; with real data the ranges would be real.

## Round 2 roadmap
Live Amber adapter (read POs/submittals/ETAs, write receipts and evidence packs back) · keyframe selection from smart-glasses video · BIM/IFC zone pinning · offline-first edge mode (privacy guard + OCR on device, sync on reconnect) · blind VLM third reader and calibrated abstention on real photos.

## Repo map
```
siteproof/server.py        MCP server (tools, resources)         siteproof/install.py    pre-install check
siteproof/engine.py        shared plumbing, confidence, gate     siteproof/delivery.py   gate receiving
siteproof/store.py         records + citation integrity          siteproof/notes.py      voice → events
siteproof/ledger.py        hash-chained SQLite ledger            siteproof/query.py      readiness / unknowns
siteproof/perception/      privacy guard, quality, OCR fusion    siteproof/forecast.py   honest ranges
siteproof/webapp.py        thin field UI (client of the Engine)  demo_amber_client.py     stand-in for Amber
data/helios/               synthetic project + PROVENANCE.md     eval/                   benchmark + robustness
docs/PERCEPTION.md  docs/DATASET.md  SPEC.md  tests/ (88)
```

Pitch deck: `docs/SiteProof_pitch.pptx` (10 slides). Demo video plan: `docs/DEMO_VIDEO.md`.

Team: *(fill in names and affiliations before submitting)*
