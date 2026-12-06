# SiteProof architecture

This page explains how a photo, a delivery note or a voice note becomes a verdict. Every threshold and constant below was read
from the code (file and name given) on 2026-12-06. Where an older doc disagrees with the code, the code is described and the
difference is listed at the end.

## 1. The one rule

Perception only reads. Judgement is deterministic Python over the loaded project records. No model is ever asked "is this unit
in the right room?". OCR, speech recognition and the optional vision reader return `field -> string` with a confidence; the
reconciliation engine compares those strings with POs, submittals, FAT rows, drawings and the schedule.

Every check is three-valued: `PASS`, `FAIL` or `UNKNOWN`. `UNKNOWN` can never become `PROCEED`. Absence of evidence is never
approval.

## 2. Data flow

```mermaid
flowchart LR
    subgraph IN[Inputs]
      P["Photos: nameplate, placard, crate labels"]
      S["Delivery slip photo"]
      V["Voice note WAV or transcript"]
    end
    subgraph INTAKE["Intake, runs before OCR"]
      G["Privacy guard: redact, drop EXIF, reject"]
      Q["Quality gate: blur, glare, dark, low-res"]
      A["Anchors: QR + AprilTag zone and gate tags"]
    end
    subgraph READ["Readers: read only, no judgement"]
      O1["RapidOCR"]
      O2["Tesseract, optional"]
      W["faster-whisper base.en"]
      VLM["Vision reader: gated, off by default, not live-tested"]
    end
    F["Fusion + read-trust levels"]
    R["Deterministic reconciliation engine"]
    REC[("Loaded records: Helios or imported CSV, JSON, PDF")]
    C["Citation gate: re-resolve every citation"]
    L[("Hash-chained ledger + handoffs")]
    OUT["MCP structured JSON with outputSchema"]
    PWA["Field PWA client"]
    P --> G
    S --> G
    G --> Q --> A
    A --> O1
    A --> O2
    V --> W
    O1 --> F
    O2 --> F
    F -. only if gate fires .-> VLM
    VLM -.-> F
    F --> R
    W --> R
    REC --> R
    R --> C --> L --> OUT
    PWA <--> OUT
```

<details>
<summary>Plain-text version of the same diagram</summary>

```
 photos / slip / voice
        |
        v
 [privacy guard] -> [quality gate] -> [anchors: QR + AprilTag]      (siteproof/intake.py, perception/)
        |
        v
 [RapidOCR] + [Tesseract (optional)]      [faster-whisper base.en for voice]
        |
        v
 [fusion + read-trust levels]  --(only if the gate fires)--> [vision reader: OFF by default, not live-tested]
        |
        v
 [deterministic reconciliation engine] <--- loaded records (Helios, or imported CSV / JSON / PDF)
        |
        v
 [citation gate: every citation re-resolved against records / PDF text / image size]
        |
        v
 [hash-chained SQLite ledger + human handoffs] --> MCP structured JSON (outputSchema)
                                                       ^
                                                       |  Field PWA is a thin client of the same tools
```

</details>

## 3. Code map

| Stage | Files |
|---|---|
| MCP server, 8 tools and 4 resources | `siteproof/server.py` |
| Shared plumbing: confidence maths, thresholds, citation gate, telemetry, handoffs | `siteproof/engine.py` |
| Intake before OCR (privacy, quality, anchors, burst choice) | `siteproof/intake.py`, `siteproof/perception/privacy.py`, `quality.py`, `anchors.py` |
| OCR, parsing, fusion | `siteproof/perception/ocr.py`, `parse_*.py`, `lexicon.py`, `layout.py`, `fuse.py`, `pipeline.py` |
| Read-trust levels | `siteproof/reads.py` |
| Install check, delivery check, voice notes, queries | `siteproof/install.py`, `delivery.py`, `notes.py`, `query.py` |
| Record store and citation verification | `siteproof/store.py`, `siteproof/records_index.py` (PyMuPDF text index) |
| Importer for unseen projects | `siteproof/importer.py` |
| Ledger, handoffs, evidence pack | `siteproof/ledger.py`, `handoffs.py`, `evidence_pack.py` |
| Guided retakes | `siteproof/retake.py` |
| Forecast ranges | `siteproof/forecast.py` |
| Field PWA | `siteproof/webapp.py`, `siteproof/web/` |

## 4. Intake and readers

1. **Privacy guard** runs first on every image. EXIF and other metadata are dropped, detected faces and persons are pixelated and
   blurred in the in-memory working copy, and a frame where a person fills the image is rejected and never reaches OCR.
   The result is returned as `privacy_guard`. With the locked OpenCV 5.1.0 the stock Haar and HOG classes do not exist, so
   the detector that actually runs is a vendored Haar frontal-face cascade evaluated in numpy (`"detector": "numpy-haar-frontal"`
   in the example output). HOG people detection has no fallback on OpenCV 5.x. `CLEAN` means "nothing detected", not "nobody in frame".
2. **Quality gate** flags `BLUR`, `GLARE`, `LOW_RES`, `DARK`, `OVEREXPOSED` (constants in `perception/quality.py`). Flags lower
   observation confidence and drive guided retakes.
3. **Anchors**: a printed zone placard or gate tag carries a QR code and an AprilTag (36h11). Both are decoded locally. A zone
   anchor that is in the records beats printed-placard OCR, which beats a device-reported zone. Any disagreement makes
   LOCATION `UNKNOWN` (`ZONE_ANCHOR_CONFLICT`).
4. **OCR**: RapidOCR (ONNX, CPU) always, Tesseract when installed. Each text slot is read by each engine on the full image and on
   a rectified crop, then parsed independently per engine and pass. Keys are matched fuzzily; values are kept as read.
   Look-alike glyphs (`0/O`, `1/I`, `5/S`, `8/B`) are never repaired by guessing.
5. **ASR**: faster-whisper `base.en` (int8, CPU), word timestamps, then a rule-based event extractor over a controlled vocabulary.
   Unresolved referents ("that unit") are flagged, not guessed.
6. **Vision reader (optional, gated, off by default, not live-tested)**. It is called only when the image quality passed and the two OCR
   engines disagree on, or are unsure of, a critical identifier (`serial`, `tag`, `model`, PO number, slip quantity). Its value
   enters fusion as one more engine. It can break a tie at most to `CONF2`; a contradiction stays `DISAGREE`; a value that only the
   vision reader saw never becomes a `Read.value`. Details: `docs/VISION_READER.md`.

## 5. Read-trust levels

`siteproof/reads.py` grades every field read by how independent engines agree. `REL` is the multiplier applied to the read's own
confidence to give `trust`.

| Level | Meaning | `REL` |
|---|---|---|
| `EXACT2` | two or more engines, identical strings | 1.0 |
| `PASS2` | one model, full-frame and crop passes agree exactly (correlated errors) | 0.9 |
| `CONF2` | two or more engines, equal only after collapsing look-alike glyphs | 0.9 |
| `SINGLE` | exactly one engine produced a value (others silent, or only one engine installed) | 0.75 |
| `DISAGREE` | two or more engines produced different values; never silently picked | 0.35 |
| `NONE` | nothing read | 0.0 |

Without Tesseract the two readers are two passes of RapidOCR. In that case identical reads are `PASS2` and glyph-equal reads
are only `SINGLE`, and evidence is graded `B`, not `A`. A read is `usable` at level `EXACT2`, `PASS2`, `CONF2` or `SINGLE` with trust of at least 0.3.
A contradicting read at `SINGLE` or `DISAGREE` can never produce a FAIL: it becomes `INSUFFICIENT_EVIDENCE` plus a retake
(`install.py`, spec comparison). This prevents a truncated read from stopping work on a correct unit.

## 6. Identity resolution: evidence points

`resolve_identity` in `siteproof/install.py` adds up independent evidence points per candidate asset. A unit is named only at
**1.0 or more**.

| Key | Points | Notes |
|---|---|---|
| Serial found in the registry | `base`, up to 1.0 | `base = _SER_BASE[level]` (EXACT2 1.0, PASS2 0.95, CONF2 0.9, SINGLE 0.6, DISAGREE 0.35), times 0.8 if only a glyph-collapsed match, times 0.5 if a confusable twin is registered, times 0.6 if SINGLE or DISAGREE and a near-neighbour serial exists |
| Tag line or alias | `0.7 x` tag trust (EXACT2 1.0, PASS2 0.95, CONF2 0.95, SINGLE 0.9, DISAGREE 0.4) | |
| Model (only if it maps to exactly one asset) | `0.4 x` model trust (EXACT2 1.0, PASS2 0.95, CONF2 0.9, SINGLE 0.9, DISAGREE 0.3) | factory spellings go through an exact alias bridge |

Outcomes:

| Status | Rule | Verdict effect |
|---|---|---|
| `RESOLVED` | best >= 1.0 and runner-up < 0.5; `margin = best_capped_at_1 x (1 - second/best)` | continue to the other checks |
| `KEY_CONFLICT` | best >= 1.0 and runner-up >= 0.5 (printed identifiers point at different units) | IDENTITY check is `FAIL` with code `KEY_CONFLICT`; the usual FAIL rule below applies (HOLD only at `overall >= 0.80`) |
| `AMBIGUOUS` | below 1.0 points, or a serial maps to several registered units and no tag separates them, or only a partial model string | `NEEDS_HUMAN_REVIEW` (`IDENTITY_AMBIGUOUS`) |
| `UNLISTED` | readable identifiers match no registered asset | `NEEDS_HUMAN_REVIEW` (`UNLISTED_ENTITY`) |
| `UNREADABLE` | nothing usable was read | `NEEDS_HUMAN_REVIEW` (`UNREADABLE_PLATE`) |

A serial that is graded `DISAGREE` never confirms identity. Two registered serials that differ only by a look-alike glyph
(confusable twins) force a second key such as the tag.

## 7. Checks, evidence states and reason codes

`check_install` evaluates six required categories: `IDENTITY`, `SPEC`, `SUBMITTAL_STATUS`, `FAT_RELEASE`, `LOCATION`,
`PREREQUISITES`. `check_delivery` evaluates PO match, SKU, quantity against the cumulative PO ledger, serial and FAT state and
laydown zone. Each `CheckResult` carries a `status` (`PASS`, `FAIL`, `UNKNOWN`), citations, an `evidence_grade`, a machine-readable
`reason_code` and an `evidence_state` (`siteproof/engine.py`, `label_evidence_states`):

| `evidence_state` | Meaning |
|---|---|
| `PASS` | consistent with the loaded record |
| `FAIL` | contradicts a loaded record |
| `INSUFFICIENT_EVIDENCE` | unreadable, missing, stale or conflicting reads |
| `UNLISTED_ENTITY` | a clearly readable identifier that is not in the loaded records |

Reason codes seen in the code: `CONSISTENT_WITH_RECORD`, `<CATEGORY>_CONTRADICTS_RECORD`, `STALE_EVIDENCE`,
`CONFLICTING_EVIDENCE`, `UNREADABLE`, `INSUFFICIENT_EVIDENCE`, `FAT_NOT_RELEASED`, `NO_FAT_RECORD`, `SERIAL_UNCONFIRMED`,
`SERIAL_TAG_MISMATCH`, `WRONG_LOCATION`, `LOCATION_NOT_OBSERVED`, `PREREQUISITE_INCOMPLETE`, `SUPERSEDED_SUBMITTAL_REVISION`,
`UNAPPROVED_SUBSTITUTION`, `UNLISTED_ENTITY`, `UNLISTED_PO`, `UNBOUND_TAG`, `TAG_NAMEPLATE_MISMATCH`, `DUPLICATE_TAG_BINDING`,
`ZONE_ANCHOR_CONFLICT`, `SKU_NOT_ON_PO`, `SKU_VARIANT_MISMATCH`, `PARTIAL_DELIVERY_LOGGED`, `OVER_PO`, `LAYDOWN_UNCOVERED_ZONE`,
`PRIVACY_REJECTED`, `CITATION_INTEGRITY_FAILURE`, `CONFIDENCE_BELOW_PROCEED_THRESHOLD`, `POSSIBLE_HOLD_LOW_CONFIDENCE`.
`confidence.reason_codes` lists every non-PASS code, most severe first (FAIL, then UNLISTED, then INSUFFICIENT).

Time matters: a "complete" prerequisite backed by evidence older than its half-life is `UNKNOWN`. The project file sets
half-lives in hours (Helios: 24 for laydown location, 72 for field reports, 2160 for installed location).

## 8. Confidence and verdict policy

`engine.py`: `T_PROCEED = 0.85`, `T_HOLD = 0.80`, and

```
overall = 0.40 * observation + 0.35 * linking + 0.25 * corroboration      (clamped to 0..1)
```

For `check_install`:

* `observation` = quality factor x the mean of the best identity trust (serial or tag) and the trust of the other fields read
  (model, voltage, frequency). Quality factors multiply: `BLURRY` 0.6, `GLARE` 0.8, `LOW_RES` 0.8, `DARK` 0.85.
* `linking` = the identity margin when status is `RESOLVED`, otherwise 0.
* `corroboration` = agreeing independent cross-checks divided by usable cross-checks (plate vs submittal spec, gate-tag binding);
  0.5 if the unit is resolved but nothing could be cross-checked.

Verdict order (`install.py`):

1. An unapproved substitution whose confidence is at least 0.80: `HOLD`.
2. Identity `AMBIGUOUS`, `UNLISTED` or `UNREADABLE`: `NEEDS_HUMAN_REVIEW`.
3. Any FAIL check: `HOLD` if `overall >= 0.80`, otherwise `NEEDS_HUMAN_REVIEW` (`POSSIBLE_HOLD_LOW_CONFIDENCE`).
4. Any UNKNOWN check: `NEEDS_HUMAN_REVIEW` (`INSUFFICIENT_EVIDENCE:<categories>`).
5. All PASS and `overall >= 0.85`: `PROCEED`. Otherwise `NEEDS_HUMAN_REVIEW` (`CONFIDENCE_BELOW_PROCEED_THRESHOLD`).
6. A privacy-rejected frame can never leave a `PROCEED`.

`delivery.py` and `notes.py` use the same `composite()` and the same `T_HOLD` floor for HOLD.

The citation gate runs last (`Engine.finish`). Each citation is re-resolved: PO line and submittal rows in the store, submittal
and FAT pages and rows in the PDF text itself, drawing grids, ledger events, and photo boxes against the real image size.
Anything unverifiable is removed, `citation_integrity` becomes `UNVERIFIED_REMOVED`, and a `PROCEED` or `PROCEED_WITH_NOTES`
is downgraded to `NEEDS_HUMAN_REVIEW`.

When a result is `NEEDS_HUMAN_REVIEW` because a photo was unreadable, a `guided_retake` says what to shoot again and how
(`siteproof/retake.py`), for example glare on the serial, blur, too dark, no placard in frame. `next_best_observations` gives the
single capture that resolves the most unknown checks.

## 9. Ledger and handoffs

`siteproof/ledger.py` is an append-only SQLite file. Each event stores `prev_hash` and `hash = sha256(prev | ts | kind | actor |
subject | payload)`; the first event follows `GENESIS`. `verify_chain()` recomputes the chain and is exposed through
`list_handoffs` (`ledger_chain_ok`), the resource `siteproof://ledger/verify` and the evidence pack. Nothing is overwritten: a
human override is a new `HANDOFF_RESOLVED` event.

Every `HOLD` or `NEEDS_HUMAN_REVIEW` opens a handoff (`HO-0001`, ...) with a reason and an owner role. `resolve_handoff` takes a
role (`MEP_SUPERINTENDENT`, `PROJECT_MANAGER`, `COMMISSIONING_AUTHORITY`, `SITE_RECEIVING_CLERK`, ...), never a name, and a
decision (`CONFIRM_VERDICT`, `OVERRIDE`, `RETAKE_REQUESTED`, `DISMISS_FALSE_ALARM`). An `OVERRIDE` needs a written reason of at
least 10 characters.

The ledger clock is frozen to the project's `as_of` time plus one second per event, so benchmark output is reproducible.
`SITEPROOF_CLOCK=real` switches to the wall clock.

## 10. Forecast and last responsible moment

* Shortage ETAs are empirical split-conformal-style 80 % ranges (10th, 50th, 90th percentile) over supplier history, and the
  forecaster abstains when there are fewer than 8 past cases (`forecast.py`, `MIN_N = 8`). The Helios supplier history is synthetic.
* The decision deadline ("correcting CH-04 is cheap for 71 h") is derived only from the schedule and crane bookings.

## 11. Importer and project switching

`import_project_records` (and `siteproof import`) parse CSV, TSV, JSON and PDF into the same layout the record store reads. Headers go
through explicit synonym tables; nothing is guessed. Submittal page references come from real PDF pages. Each import gets an
`ImportReport`. With `activate=true` and a status other than `FAILED`, all other tools switch to the imported project, which
has its own ledger file. No tool switches back to Helios; restart the server. See `docs/AMBER_INTEGRATION.md`.

## 12. Field PWA

`siteproof/webapp.py` serves a phone-first app. It decides nothing: verdict colour, text, citations and retake instructions are copied
from the tool JSON, and an unknown verdict shows as grey. The browser talks HTTP to a FastAPI app that calls the real MCP server object
through the MCP SDK's in-memory transport, so framing and `structuredContent` match what an MCP client gets, but the hop is in-process.
Offline captures queue in the browser and replay with idempotency keys. See `docs/FIELD_APP.md`.

## 13. Differences between older docs and the code

* `SPEC.md` and `docs/PERCEPTION.md` describe the privacy guard as "HOG person detector + Haar frontal cascade". With the locked
  OpenCV 5.1.0 neither stock class exists. The running detector is the vendored Haar cascade evaluated in numpy; HOG people
  detection has no fallback (`docs/PHYSICAL_KIT.md` section 6 and the header of `perception/privacy.py` say so).
* The previous README named `claude-sonnet-5-5` as the optional reader. The code default is `claude-haiku-5-5`
  (`perception/vlm.py`, `DEFAULT_CLAUDE_MODEL`).
* `docs/AMBER_INTEGRATION.md` says the vision-reader provider defaults to off unless `ANTHROPIC_API_KEY` is set. In code
  (`resolve_provider`) a `GEMINI_API_KEY` or `GOOGLE_API_KEY` also enables the `gemini` provider, which then still needs
  `SITEPROOF_VLM_GEMINI_MODEL` to run.
