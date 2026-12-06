# utellcore perception

Package: `siteproof/perception/`. Public API (SPEC.md "Perception contract", unchanged):
`perceive_plate(image)`, `perceive_slip(image)`, `perceive_cargo(image)`, `confusable_key(s)`, `ocr_engines_available()`.
`image` = file path or encoded bytes. Functions never raise on bad input: an undecodable image returns empty reads with
`conf=0` and `quality.ok=False`.

## Pipeline

1. **Privacy guard (runs first).** Decode through PIL (EXIF orientation applied, all metadata dropped, so
   `exif_stripped=True`), then a Haar frontal-face cascade (vendored XML, evaluated in numpy because OpenCV 5.x ships no stock Haar or HOG;
   `minNeighbors=7`, min 40 px). There is no HOG people detector on OpenCV 5.x. Detected boxes are pixelated and blurred in the in-memory
   working copy. Nothing in this package writes the original bytes anywhere. Detectors can be injected
   (`privacy.guard(img, detect_persons=..., detect_faces=...)`), and a unit test with a stub checks that the box is blurred.
2. **Quality gate** (`quality.py`). The blur metric is the Laplacian variance of a 1000-px, sigma-1.2-denoised gray copy.
   Denoising first matters: raw Laplacian variance is dominated by sensor noise and read 45 for the unreadable G6 slip.
   Other checks: glare = fraction of pixels >= 250 in all channels; DARK = mean < 70; LOW_RES = min side < 480.
   Flags lower `conf` (BLURRY x0.5, DARK x0.85, LOW_RES x0.7, GLARE x0.95). Measured blur values: sharp renders 31-75,
   I14 (dim + tilt + slight blur) 9.2, G6 (heavy blur) 1.8. Threshold: 5.
3. **Text slots.** RapidOCR (PP-OCRv4 det + rec, ONNX, CPU) detects text boxes on a copy downscaled to 1280 px. Boxes
   on the same row are merged in a rotation-aware way for plates and labels, and kept as cells for slips.
4. **Two engines x two passes per slot.**
   * Full-image pass: RapidOCR recognises each rectified slot from the original pixels. Tesseract 5 (`--psm 11`, TSV)
     runs once on the whole image and its words are assigned to slots geometrically. Tesseract lines that no RapidOCR
     box covers become extra slots.
   * Crop pass: each slot is perspective-rectified, upscaled to about 48 px text height, CLAHE-equalised, and stripped of
     table ruling lines at its edges. RapidOCR recognises each crop. Tesseract reads all crops in ONE call: the crops
     are Otsu-binarised and stacked into a strip, and words are mapped back by y-range.
   * Slip tables: detectors miss isolated thin glyphs (a lone `1` in QTY/LINE). For rows with a SKU-like token, empty
     LINE/QTY/UOM cells are read directly from the table geometry (header column edges x row band) with both engines.
5. **Parsing** (`parse_plate.py`, `parse_label.py`, `parse_slip.py`). This step runs independently per engine and per
   pass. KEYS are matched fuzzily: confusable-aware (`APPR0VALTAG`, `TA6`, `5/N`, `SIN.`), with optional spaces and
   separators. VALUES are kept as read, with only whitespace/dash cleanup. The one format-based repair is that I/l/|
   become 1 inside an approval-tag revision token (`R` + digits). Other parsing rules:
   * Zone marker: a standalone line in the project zone-id format, e.g. `L3-PR-01` (`ZONE_RE`).
   * Manufacturer: the second text line above the first KEY line of the plate block, with placard text excluded.
   * Labels: text boxes are grouped by proximity and split at `SHIP TO`.
   * Slip table: columns come from the `LINE | SKU | DESCRIPTION | QTY | UOM | SERIAL(S)` header, and text is
     assigned to columns by character x-position.
6. **Fusion** (`fuse.py`):
   * Each engine's value is its crop read, falling back to its full read. If the crop and full reads differ, the engine
     keeps whichever of its own reads another engine corroborates.
   * `agree` / `exact_agree` follow SPEC exactly.
   * Agreement only modulo confusables: majority over the four raw reads; on a tie the primary engine's value is kept
     and nothing is "repaired".
   * Confidence multipliers: x0.75 for confusable-only agreement, x0.55 for a single-engine read, x0.3 for
     disagreement, x0.4 for glare overlapping the field. If only one engine is available, conf is capped at 0.80.
   * `Read.notes` explains every penalty, e.g. `engines_disagree`, `key_visible_value_unreadable`, `glare_overlap:0.82`.
7. **Optional vision reader** (`vlm.py`, gated, OFF by default; full description in `docs/VISION_READER.md`). It is
   called only when the deterministic gate fires (engines disagree on, or are unsure of, a critical identifier on a
   good-quality image), at most a budgeted number of times per tool call. Provider via `SITEPROOF_VLM_PROVIDER`
   (`claude` / `gemini` / `mock` / `off`; with no API key set it stays off), model via `SITEPROOF_VLM_MODEL` /
   `SITEPROOF_VLM_GEMINI_MODEL`, budget via `SITEPROOF_VLM_MAX_CALLS_PER_RUN` / `SITEPROOF_VLM_MAX_USD_PER_RUN`;
   `SITEPROOF_VLM=claude` is a legacy alias, still gated. The prompt is fixed and never contains an expected value. Its
   value enters fusion as engine `vlm:<provider>`: it can break a tie at most to CONF2, a contradiction stays DISAGREE,
   and a vision-only value is advisory (`Read.value` stays empty). Tested only against mocks: NOT live-tested.

## Results on the synthetic media set (30 images, `uv run python tests/test_perception.py`)

Exact match = value equals the printed truth (upper-case, whitespace-collapsed). "Degraded" fields are physically
destroyed in the image (the serial under the I6 glare blob, the whole G6 slip). Those must NOT come back as a
confident, agreeing read.

| group | fields scored | exact | confident-but-wrong (agree & conf >= 0.6) |
|---|---|---|---|
| plate / scene (15 images, 11 fields) | 164 | 164 (100%) | 0 |
| slip header + lines (7 readable slips) | 73 | 73 (100%) | 0 |
| cargo labels + zone (7 images, 11 labels) | 84 | 84 (100%) | 0 |
| **total non-degraded** | **321** | **321 (100%)** | **0** |
| degraded fields (I6 serial, G6 slip: 15) | 15 | n/a | 0 (all `None`/conf 0 or disagreeing) |

Engine agreement is not perfect. The per-field `agree` column printed by the test shows where engines disagreed (e.g.
G1 qty: RapidOCR `1`, Tesseract `4`; G1 slip serial: `4482Q9012` vs `448299012`; I9 approval tag: `SUB-23-6400 R1` vs
`SUB-33-6400 R1`). Those values are still correct (the primary engine wins the tie), but conf is about 0.25-0.45, so the
engine downstream treats them as unverified. This is intended behaviour, not something to tune away.

Caveat: the images are our own renders, and the parsers were tuned while looking at them, so 100% here is an upper
bound. Real photos will be worse (see failure modes). The fusion and abstention behaviour is the part that should
carry over.

## Latency (this machine: 24 logical cores, CPU only, RapidOCR 1.4.4 / onnxruntime 1.32, Tesseract 5.5)

| call | n | mean ms | p95 ms | max ms |
|---|---|---|---|---|
| perceive_plate (incl. scenes) | 15 | 1507 | 1733 | 1777 |
| perceive_slip (1350x1800) | 8 | 2724 | 4210 | 4210 |
| perceive_cargo | 7 | 1977 | 2905 | 2905 |

Stage breakdown for a typical plate (I2): privacy 21, det 201, Tesseract full 407, RapidOCR full rec 582,
RapidOCR crop rec 383, Tesseract crop strip 265, parse 5 ms. RapidOCR model load (lazy singleton, once per process)
takes 438 ms.

The biggest win was the ONNX Runtime thread count. The default (all logical cores) thrashes: 21 line recognitions took
4.0 s at the default and 0.9 s with 8 intra-op threads. The thread count can be overridden with `SITEPROOF_ORT_THREADS`.

## Failure modes found (honest list)

* **Tesseract and isolated digits.** A lone Arial `1` in a table cell is read as `4` (or `a`) at every psm we tried,
  even with a digit whitelist. The result is qty disagreement and low conf (G1 line 2).
* **Q vs 9, slashed or dotted zeros.** Tesseract reads `Q` as `9` (`448299012`). The first label font (Consolas,
  dotted zero) made both engines confuse `0`/`O`/`@`/`G` on almost every serial. We switched the labels to Courier
  Bold; real labels with slashed-zero fonts will show the same problem, and it surfaces as disagreement.
* **RapidOCR drops spaces** (`HELIXTHERMALDELIVERYNOTE`). Keys are matched without spaces, and pure-whitespace
  differences pick the spaced variant. RapidOCR sometimes emits Chinese glyphs on texture noise; these never parse
  as a field.
* **Stencil fonts** (I9 approval stencil). RapidOCR reads `APPR0VALTAG`, which the fuzzy key handles. Tesseract
  misreads a digit (`SUB-33`), so the value comes back with `engines_disagree` and conf about 0.27, even though both
  engines agree on the revision `R1`.
* **Heavy glare** (I6). The value under the blob is gone: serial = None, conf 0, with notes
  `key_visible_value_unreadable` and `glare_overlap:0.82`. Mild glare away from text (I15) only sets the GLARE flag.
* **Tilt.** Tesseract's full-image pass fails on 15-degree tilt (I14); the rectified crop pass recovers it.
  Larger rotations (> 30 degrees) are untested.
* **Blur metric.** It is global. A sharp background with a blurred plate would not be flagged; field-level conf still
  drops because the engines disagree.
* **Zone markers** rely on the project zone-id format (`ZONE_RE`). A placard in another format is not recognised, so
  zone_marker is None (fail-safe).
* **Privacy detectors** are classical (Haar frontal only). They miss partial or side-on people and can false-fire on
  textures. No false positives occurred on the 30 renders (tested); recall on real people was not measured (no real
  people allowed in the dataset).

## Files

`types.py` (contract models; extras: `Read.notes`, `*.timing_ms`, `*.engines_used`, `SlipLine.line_read/serials_read`,
`Label.crate`), `privacy.py`, `quality.py`, `ocr.py`, `normalize.py`, `parse_plate.py`, `parse_label.py`,
`parse_slip.py`, `fuse.py`, `pipeline.py`, `vlm.py`. Renderer: `scripts/make_images.py`. Tests: `tests/test_perception.py`.
