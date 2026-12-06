# utellcore - build contract (internal, shared by all workers)

Product: an MCP server ("utellcore") that Amber (Kaya AI procurement agent) calls to turn *what the site shows*
(phone photos, delivery paperwork, voice notes) into *proof-carrying verdicts* checked against *what the systems know*
(POs, submittals, drawings, FAT register, schedule). Track 02, Kaya AI Grand Challenge. Deadline 2026-12-06 23:45 IST.

Verdicts: `PROCEED` | `PROCEED_WITH_NOTES` | `HOLD` | `NEEDS_HUMAN_REVIEW`. Every precondition is three-valued
(`PASS`/`FAIL`/`UNKNOWN`); absence of evidence is NEVER approval. Every claim cites a source. Never invent anything.

## Hard rules for every worker
1. Everything is SYNTHETIC and must be labelled so. Manufacturers (Helix Thermal, Voltara Power, Nordair Systems,
   Linkwell Electrical), models, serials, POs are FICTIONAL. Do NOT use real manufacturer names or real model numbers.
2. No real people anywhere: no faces, no real voices (TTS only), no names. IDs are synthetic: `DEV-SYN-xx`, `DRV-SYN-xx`.
3. Python 3.11+, run with `uv run` from `siteproof/`. Deps are in pyproject.toml (already synced: pillow, numpy,
   opencv-python-headless, rapidfuzz, rapidocr-onnxruntime, pydantic, fastapi, mcp, faster-whisper installed too).
   Tesseract binary is on PATH on the dev box but must be OPTIONAL in code (detect with shutil.which).
4. Do NOT use PowerShell `Add-Type`/System.Speech for TTS (blocked in this environment). Use a Python TTS library
   (pyttsx3 via `uv pip install pyttsx3`, or edge-tts) and fall back to documented transcript-only if impossible.
5. Do not edit files outside your assigned paths. Do not touch `data/build_records.py` / `data/helios/*.json|csv`
   (read-only inputs; ask the lead if something is wrong). Temp files go in the scratchpad dir you are given.
6. Deterministic: seed all RNGs (seed in each manifest entry). Same inputs -> same outputs.

## Records you can rely on (data/helios/*.json, equipment_schedule.csv) - read them, don't copy them
project, zones, purchase_orders, prior_receipts, submittals, fat_register, drawings, schedule, supplier_history,
equipment_schedule.csv. Key assets: CH-03 (HT-AC250, S/N 4471K3307, zone L3-PR-01), CH-04 (HT-AC300, S/N 4482Q9012,
zone L4-PR-02, FAT CONDITIONAL_HOLD), SWG-2A/2B (VP-SG4000, VP4000-7731/7732, L2-EL-01), UPS-01..06 (VP-UPS1200,
serials in schedule, L2-UPS-01; UPS-05 `VU12-B8812` and UPS-06 `VU12-88812` are confusable twins, and have no FAT record),
CRAH-01..12 (NA-CRAH90). Nameplate voltage/frequency of the APPROVED submittal is 415 V / 3 PH / 50 Hz for everything.

## Label / document text formats (renderers MUST produce these, parsers MUST read these)
Line layout is `KEY: VALUE`. Keys are upper case. Renderers may add decorative lines (logos, "MADE IN ...", borders).

NAMEPLATE (metal plate look):
```
<MANUFACTURER NAME>
<DESCRIPTION IN CAPS>
TAG: L4-CH04            <- optional line (omit in some cases); crate stencil form of tag (see aliases column)
MODEL: HT-AC300
S/N: 4482Q9012
VOLTS: 415 V   PH: 3   HZ: 50
CAPACITY: 300 TR
WEIGHT: 4900 KG
MFD: 2026-10
```
SHIP TAG / CRATE LABEL (paper label on crate):
```
SHIP TO: PROJECT HELIOS (SYNTHETIC)
PO: PO-2026-0814   LINE: 2
SKU: HT-AC300-415V50
S/N: 4482Q9012          <- only for serialized lines
CRATE 1 OF 1
GROSS WT: 5150 KG
APPROVAL TAG: SUB-23-6400 R2    <- optional line
```
PACKING SLIP / DELIVERY NOTE (A4 paper, table):
```
<VENDOR NAME>  DELIVERY NOTE
No: HT-DN-88231     Date: 2026-12-07
Customer PO: PO-2026-0814     Ship to: Project Helios (synthetic)
LINE | SKU | DESCRIPTION | QTY | UOM | SERIAL(S)
1 | HT-AC300-415V50 | 300 TR air-cooled chiller | 1 | EA | 4482Q9012
...
```
ZONE PLACARD (big sign visible in wide shots): two lines `L3-PR-01` / `LEVEL 3 PLANT ROOM` (zone_id + zone name from zones.json).

## Perception contract (package `siteproof/perception/`, owner: worker B)
Pydantic v2 models in `siteproof/perception/types.py` and functions in `siteproof/perception/__init__.py`:

```python
class Read(BaseModel):            # one extracted field
    value: str | None
    engines: dict[str, str|None]  # per OCR engine raw value, e.g. {"rapidocr": "4482Q9012", "tesseract": "448299012"}
    agree: bool                   # True iff >=2 engines ran AND their values are equal after confusable-normalisation
    exact_agree: bool             # True iff >=2 engines ran AND values are string-equal
    conf: float                   # 0..1, penalised by blur/glare/disagreement
    bbox: list[int] | None        # [x1,y1,x2,y2] in ORIGINAL image pixels
class Quality(BaseModel): ok: bool; blur: float; glare_frac: float; width: int; height: int; flags: list[str]  # flags: BLURRY, GLARE, LOW_RES, DARK
class Privacy(BaseModel): persons: int; faces: int; redacted: bool; exif_stripped: bool; engine: str
class OcrLine(BaseModel): text: str; conf: float; bbox: list[int]; engine: str
class PlateObs(BaseModel): image_id: str; quality: Quality; privacy: Privacy; fields: dict[str, Read]; lines: list[OcrLine]
   # field keys: manufacturer, tag, model, serial, voltage_v, freq_hz, phases, capacity, weight_kg, zone_marker, approval_tag
class SlipLine(BaseModel): slip_line: int; sku: Read; qty: Read; uom: str|None; serials: list[str]; description: str; bbox: list[int]|None
class SlipObs(BaseModel): image_id: str; quality: Quality; privacy: Privacy; po_number: Read; slip_no: Read; vendor: Read; date: Read; lines: list[SlipLine]; lines_raw: list[OcrLine]
class Label(BaseModel): po: Read; po_line: Read; sku: Read; serial: Read; crate_no: int|None; crate_of: int|None; gross_wt_kg: Read; approval_tag: Read; bbox: list[int]|None
class CargoObs(BaseModel): image_id: str; quality: Quality; privacy: Privacy; labels: list[Label]; zone_marker: Read; lines: list[OcrLine]
def perceive_plate(image: str|bytes) -> PlateObs      # also extracts zone_marker if a placard is visible in the frame
def perceive_slip(image: str|bytes) -> SlipObs
def perceive_cargo(image: str|bytes) -> CargoObs
def confusable_key(s: str) -> str                     # collapse 0/O/Q/D->0 ... see below; also strip spaces
def ocr_engines_available() -> list[str]
```
* Engines: RapidOCR (primary, always) and Tesseract via subprocess (secondary, if available). A "read" of a field is done
  by running BOTH engines on the full image AND on an upscaled/CLAHE'd crop around the matched line, then parsing KEY: VALUE
  per engine independently. `agree` = confusable-normalised equality, `exact_agree` = string equality. If only one engine is
  available, `agree`/`exact_agree` are False and conf is capped at 0.80 (report `engines` honestly).
* Parsing must tolerate OCR noise: `S/N`, `S/N.`, `SN`, `SERIAL`; `O` vs `0`, `I`/`l` vs `1` inside serials are repaired
  ONLY by the engine-agreement logic, never silently guessed (keep raw value; engine pairs expose the conflict).
* Quality gate: variance of Laplacian (blur), fraction of near-saturated pixels (glare), min side px. Output flags; low
  quality must lower `conf`, never raise exceptions. Never raise on unreadable images; return empty/None reads with conf 0.
* Privacy guard runs FIRST on every image: a vendored Haar frontal-face cascade evaluated in numpy (OpenCV 5.x ships no stock Haar or HOG; recall on real people is unmeasured). Detected
  regions are blurred in the working copy (original never stored), EXIF stripped, `Privacy` reported. Provide a unit test
  with a stubbed detector proving redaction blurs the box.
* `confusable_key`: uppercase, drop spaces/hyphens/dots, map O,Q,D,@->0 ; I,L,|,!->1 ; S->5 ; B->8 ; Z->2 ; G->6.
* Optional third reader (gated, OFF by default, NOT live-tested; see `docs/VISION_READER.md`): `siteproof/perception/vlm.py`
  is called only when the deterministic gate fires on a critical identifier, within a per-call budget. Provider via
  `SITEPROOF_VLM_PROVIDER` (`claude` / `gemini` / `mock` / `off`; off when no API key is set), model via `SITEPROOF_VLM_MODEL`
  / `SITEPROOF_VLM_GEMINI_MODEL`, budget via `SITEPROOF_VLM_MAX_CALLS_PER_RUN` / `SITEPROOF_VLM_MAX_USD_PER_RUN`
  (`SITEPROOF_VLM=claude` is a legacy alias). Fixed BLIND prompt, never any expected value; its value is graded like any
  other engine (tie-break at most CONF2, never required). Unit-tested with mocks only.
* Latency: record per-call wall ms in `Read`-independent `PlateObs.timing_ms` (dict). Keep one RapidOCR instance (lazy singleton).

## Media dataset (worker B renders images -> `data/helios/media/`, worker A everything else)
Rendering = PIL, then phone-camera simulation (seeded): perspective warp, slight rotation, vignette, uneven lighting gradient,
gaussian noise, JPEG q=70-88, optional motion/defocus blur, optional specular glare blob. Backgrounds: brushed-metal plate on
concrete/crate-wood texture, paper slip on a clipboard. Must look like phone photos of printed material, not screenshots.
Write `data/helios/media/manifest.json`: list of
`{"file","kind":"plate|slip|cargo|scene","scenario_id","seed","truth":{...fields exactly as printed...},"degradation":[...]}`.

Required images (file stem = scenario id; add suffix `.jpg`):
GATE (slips are `kind:slip`, cargo are `kind:cargo`, each G case has `G#_slip` and `G#_cargo`):
 G1  PO-2026-0814 slip No HT-DN-88231 date 2026-12-07: line 2 HT-AC300-415V50 qty1 serial 4482Q9012; line 3 HT-VIB-KIT-02 qty 2.
     cargo: crate label for CH-04 (CRATE 1 OF 1) + ONE vibration kit label (HT-VIB-KIT-02, "CRATE 1 OF 2"); the 2nd is NOT in frame.
 G2  PO-2026-0830 slip VP-DN-55102: line 1 VP-UPS1200-415V50 qty 2 serials VU12-A0419, VU12-A0420. cargo: 2 crate labels w/ those serials.
 G3  PO-2026-0842 slip NA-DN-21040: line 1 NA-CRAH90-CW qty 10 (prior 4 + 10 > 12 -> OVER PO). cargo: 2 crate labels (CRATE 1 OF 10, 2 OF 10), no serials.
 G4  PO-2026-0821 slip VP-DN-55120: line 1 SKU `VP-SG4000-480V60` (NOT the PO sku) qty 1 serial VP4000-7732. cargo: crate label same SKU.
 G5  PO-2026-0855 slip LW-DN-7703: line 1 LW-BUS-800A-3M qty 60, line 2 LW-BUS-EF-800 qty 2. cargo: 2 crate labels (60 pcs, 2 pcs bundle labels, no serial).
 G6  same content as G1 slip but HEAVILY blurred + low light (unreadable). cargo omitted.
 G7  PO-2026-0821 slip VP-DN-55121: line 2 VP-LUG-KIT-4 qty 4. cargo: 1 label `CRATE 1 OF 1`. (clean pass)
 G8  PO number on slip is `PO-2026-0999` (does not exist), line SKU `ZX-100`. cargo: label for ZX-100. (unlisted)
INSTALL (`kind:plate` unless noted; wide shots `kind:scene` include a ZONE PLACARD plus a plate/crate in the frame):
 I1  scene: placard L3-PR-01 + CH-04 plate (tag line `L4-CH04`, serial 4482Q9012, 415V/50Hz)  -> expected HOLD
 I2  scene: placard L3-PR-01 + CH-03 plate (tag `L3-CH03`, 4471K3307) -> expected PROCEED
 I3  scene: placard L2-UPS-01 + UPS-03 plate (VU12-A0419, tag `UPS03`) -> PROCEED
 I4  scene: placard L2-UPS-01 + UPS-04 plate (VU12-A0420, no tag line) -> PROCEED
 I5  plate only, no placard: CH-03 -> location unknown -> NEEDS_HUMAN_REVIEW
 I6  scene: placard L4-PR-02 + CH-04 plate with HEAVY GLARE blob over the serial digits -> NEEDS_HUMAN_REVIEW
 I7  plate: `BRANDT PM-45` auxiliary pump, S/N PM45-90031, tag line `P-12`, 400 V 50 Hz  (not in any record) + placard L3-PR-01 -> UNLISTED
 I8  scene: placard L3-PR-01 + CH-03 plate printed 480 V / 60 Hz (serial 4471K3307, tag `L3-CH03`) -> HOLD (spec)
 I9  scene: placard L3-PR-01 + CH-03 plate correct specs + stencil line `APPROVAL TAG: SUB-23-6400 R1` -> HOLD (superseded)
 I10 scene: placard L2-UPS-01 + UPS-05 plate S/N VU12-B8812, NO tag line -> NEEDS_HUMAN_REVIEW (confusable twin + no FAT record)
 I11 scene: placard L2-EL-01 + SWG-2A plate (VP4000-7731, tag `L2-SWG2A`) -> NEEDS_HUMAN_REVIEW (prerequisite evidence stale)
 I12 scene: placard L2-EL-01 + SWG-2B plate (VP4000-7732) -> HOLD (prerequisite T-214 in progress)
 I13 scene: placard L2-UPS-01 + CRAH... NO. Instead: placard L4-PR-02 + CH-04 plate legible, tag `L4-CH04` -> HOLD (FAT hold) (right room, wrong gate)
 I14 scene: placard L3-PR-01 + CH-03 plate, DIM light + 15 deg tilt, slight blur (but readable) -> PROCEED (robustness)
 I15 scene: placard L3-PR-01 + CH-03 plate with a mild glare blob NOT over the serial -> PROCEED
Also produce `data/helios/media/zone_placards/*.png` (one per zone) and `data/helios/media/samples_README.md`.

## Worker A deliverables (everything except images)
1. `scripts/make_documents.py` -> generates into `data/helios/documents/`:
   * Submittal PDFs named exactly as in submittals.json (`file`), via reportlab, one spec table per item on the stated `page`
     (pad other pages with realistic cover/TOC/notes text, "SYNTHETIC - FICTIONAL VENDOR" watermark). Each item page MUST contain,
     as selectable text: `Model: HT-AC300`, `Voltage: 415 V`, `Frequency: 50 Hz`, `Capacity: 300 TR`, `Weight: 4900 kg`, `Revision: R2`,
     and the submittal id. (Parsers will extract these with PyMuPDF; page numbers are 1-based and must match.)
   * FAT report PDFs (`FAT-2026-088`, `-091`, `-102`, `-110`, `-120`): table with Serial / Tag / Status per row at the `page`+`row`
     in fat_register.json (rows 1-based within page), with the FP-12 punch text on FAT-2026-091.
   * Drawing sheet PDFs/PNGs for M-301, M-401, E-201, E-211 (simple CAD-like plan with grid lines, room outlines, equipment tags at the
     grids from drawings.json, title block with drawing id + rev + title + 'SYNTHETIC'), plus `site_plan_laydown.png`
     (yard bays YARD-B2, YARD-C1, STG-L1-E, GATE-1, crane reach circle).
2. `scripts/make_audio.py` -> `data/helios/media/audio/` WAV (16 kHz mono) via Python TTS with synthetic voices, plus
   `audio_manifest.json` with `{file, script, device_id (DEV-SYN-xx), role, expected_events:[{type, tag|po, zone, ...}]}`:
   V1 (RELOCATION CH-04 to L3-PR-01): "Site walk, level one. We are moving chiller C H zero four up to level three today to clear the crane lane. It will be set in plant room three zero one tomorrow morning."
   V2 (DELAY PO-2026-0821 line 2, affects SWG-2A): "Gate one call. The breaker lug kits on purchase order zero eight two one, line two, are delayed until Thursday. Switchgear S W G two A may be affected."
   V3 (INSTALL_HOLD SWG-2A): "Hold switchgear S W G two A. Do not set it until revised drawing E two zero one arrives."
   V4 (no resolvable referent -> abstain): "Move that unit over to the other bay before lunch."
   V5 (DAMAGE_REPORT): "Crate for UPS zero three has a crushed corner at gate one. Photos to follow." (UPS-03 -> serial VU12-A0419)
   Also write the transcripts to `audio_manifest.json` as `script` (ground truth). If TTS is impossible, emit scripts only and say so.
3. `data/helios/PROVENANCE.md` (what is synthetic, how each file is generated, licences: all team-authored, no third-party data),
   `docs/DATASET.md` short.
4. `siteproof/records_index.py`: **document understanding index** used by the engine: `class DocIndex` that opens the PDFs with PyMuPDF,
   builds per-page text, and exposes `find_text(doc_file, page, needle) -> bool`, `extract_submittal_items(pdf_path) -> list[dict]`
   (model, voltage_v, freq_hz, capacity, weight_kg, revision, page), `fat_row(report_pdf, page, row) -> dict`. Unit tests in `tests/test_docindex.py`.
   (Citations are validated against these functions, so they must be right.)

## Worker B deliverables
`siteproof/perception/*` (types, quality, privacy, ocr, parse_plate, parse_slip, parse_label, vlm, __init__),
`scripts/make_images.py` (renders ALL required images + manifest + zone placards), `tests/test_perception.py` (reads each manifest image,
asserts per-field exact-match rate; print a table; target >=90% exact on non-degraded fields, and honest disagreement/low conf on
glare/blur cases), `docs/PERCEPTION.md` (engines, models, timing table measured on this machine, failure modes found).
