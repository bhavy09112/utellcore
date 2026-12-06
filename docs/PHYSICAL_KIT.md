# SiteProof physical kit and perception add-ons

Everything here is SYNTHETIC (fictional vendors, models, serials, zones; no real people). Perception stays READ-ONLY:
these modules report observables with a confidence and never decide compliance. A failed decode is an explicit
"not found", never a guess.

* `siteproof/perception/anchors.py`: local QR + AprilTag decoding, zone/tag parsing, rectification.
* `siteproof/perception/quality.py`: `assess_quality` / `pick_best_frame` (the original `assess` is unchanged).
* `siteproof/perception/privacy.py`: extended guard `sanitize_image` (the original `guard` API is unchanged).
* `scripts/generate_physical_kit.py`: print-ready kit. Tests: `tests/test_anchors.py`, `tests/test_quality_privacy.py`,
  `tests/test_physical_kit.py`.

## 1. The kit (`data/physical_kit/SiteProof_physical_kit.pdf`, A4, 10 pages)

Regenerate: `uv run --extra docs python scripts/generate_physical_kit.py [--out DIR]` (reportlab is in the `docs`
extra; QR codes come from `cv2.QRCodeEncoder`, AprilTags from `cv2.aruco.generateImageMarker`, both drawn as vector
modules; no new dependency). Also writes `data/physical_kit/png/` (28 PNGs: each QR and AprilTag) and
`data/physical_kit/kit_manifest.json` (page index and rectangle in PDF points of every anchor item).

| page | content |
|---|---|
| 1 | instructions, 100 mm ruler, contents |
| 2-5 | Zone Placards, A4 landscape, yellow like `data/helios/media/zone_placards`: QR `ZONE:L3-PR-01`, `ZONE:L4-PR-02`, `ZONE:YARD-B2`, `ZONE:GATE-NORTH` + corner AprilTag + big human-readable text |
| 6 | sticker sheet: ten peel-and-stick Gate Tags `TAG:SP-0001` .. `TAG:SP-0010`, each QR + AprilTag + big text |
| 7-8 | test nameplates (text identical to the synthetic photos): CH-04 `S/N: 4482Q9012` (`TAG: L4-CH04`), CH-03 `4471K3307` (`TAG: L3-CH03`), UPS-05 `VU12-B8812`, UPS-06 `VU12-88812` (confusable twins, no tag line) |
| 9 | Helix Thermal delivery note `HT-DN-88231`, PO-2026-0814 (scenario G1) |
| 10 | crate labels: CH-04 crate (CRATE 1 OF 1, approval tag R2) and `HT-VIB-KIT-02` (CRATE 1 OF 2; its twin deliberately absent) |

Every page carries "SYNTHETIC SAMPLE". `GATE-NORTH` is listed as a placard alias of record zone `GATE-1`
(data/build_records.py -> zones.json); any other zone code that is not in the loaded records is treated as UNKNOWN
(`ZONE_ANCHOR_UNKNOWN`), never mapped.

### Two-minute phone test

1. Print at 100% / "Actual size" on A4 (the ruler on page 1 must measure 100 mm). Matt paper is better than glossy.
2. Tape a placard flat on a wall at chest height. Put a nameplate page next to it or hold it in frame.
3. Phone 40-80 cm away, roughly square-on (10-25 degrees off-axis decodes), QR and AprilTag fully inside the frame,
   no light reflecting off the paper. Take 2-3 frames (burst), SiteProof picks the sharpest.
4. Try: L3-PR-01 placard + CH-03 plate (right room), + CH-04 plate (wrong room / FAT hold), the UPS twins one after the other,
   the packing slip, the crate labels. Cover the QR with a thumb: the AprilTag alone still gives the zone.

## 2. Payload grammar and AprilTag id registry

Accepted QR payloads match `(ZONE|TAG):[A-Z0-9][A-Z0-9-]{1,30}` with `fullmatch` (no trimming, no case folding,
no trailing newline; `\n`-terminated or lowercase payloads are rejected). Anything else that decodes is returned as an
anchor with `recognized=False`, `payload=None`, `reason="PAYLOAD_GRAMMAR"` and never feeds `observed_zone` /
`physical_tag_id`. AprilTag family: `DICT_APRILTAG_36h11` (587 ids, min Hamming distance 11). An id outside the registry is
`recognized=False`, `reason="UNKNOWN_APRILTAG_ID"`.

| AprilTag id | payload | printed on |
|---|---|---|
| 0 | `ZONE:L3-PR-01` | placard page 2 |
| 1 | `ZONE:L4-PR-02` | placard page 3 |
| 2 | `ZONE:YARD-B2` | placard page 4 |
| 3 | `ZONE:GATE-NORTH` | placard page 5 |
| 100 .. 109 | `TAG:SP-0001` .. `TAG:SP-0010` (id = 99 + n) | sticker sheet |
| 110 .. 198 | `TAG:SP-0011` .. `TAG:SP-0099` | reserved in the registry, not printed |

The registry is `APRILTAG_REGISTRY` in `anchors.py`; the kit generator and the tests read it, so they cannot drift.

## 3. API

```python
from siteproof.perception.anchors import decode_anchors, deskew_by_anchor, deskew_document
res = decode_anchors(image_bgr, thorough=False)   # -> AnchorResult
res.anchors            # [Anchor(kind='QR'|'APRILTAG', payload, corners 4x2, confidence, bbox, recognized, raw, apriltag_id, reason, support, side_px)]
res.observed_zone      # 'L3-PR-01' or None (None on conflict)      res.physical_tag_id  # 'SP-0042' or None
res.conflict, res.conflict_detail, res.zone_candidates, res.tag_candidates, res.zone_support
res.undecoded_qr       # QR-like pattern located but unreadable (ask for a closer photo)
res.found, res.unrecognized, res.to_dict()
deskew_by_anchor(image, anchor, out_size=512, context=0.0) -> ndarray   # plane rectified via the 4 corners; context>0 adds surroundings
deskew_document(image) -> DeskewResult(image, applied, quad, reason, area_fraction)   # largest convex quad; else original, applied=False

from siteproof.perception.quality import assess_quality, pick_best_frame, QualityReport
rep = assess_quality(image_bgr)   # blur_score, saturated_ratio, glare_ratio, glare_bbox, brightness, width, height,
                                  # blur_ok, glare_ok, resolution_ok, exposure_ok, reason_codes (BLUR GLARE LOW_RES DARK OVEREXPOSED)
idx, reports = pick_best_frame([f0, f1, f2])   # reports[i].score / .why; reports[i].to_legacy_quality() -> types.Quality

from siteproof.perception.privacy import sanitize_image, available_detectors
g = sanitize_image(path_or_bytes_or_bgr)       # GuardResult(image, clean_bytes, privacy_guard, reject_reason, faces, persons)
g.privacy_guard  # {status: CLEAN|REDACTED|REJECTED, persons_detected, redaction_applied, exif_stripped, regions [[x,y,w,h]], detector}
g.to_privacy()   # contract Privacy model
```

`decode_anchors` runs passes native, 2x, then (only if nothing decoded, or `thorough=True`) 0.5x, 1.5x + CLAHE, 3x +
unsharp, native + unsharp, using `cv2.QRCodeDetector`, `cv2.QRCodeDetectorAruco` and `cv2.aruco` (36h11). Hits of the same
payload at the same place are merged (`support` = independent detector/scale passes). `confidence` is a readability
heuristic (0.90 QR / 0.85 AprilTag base, x0.85 below 80 px, x0.70 below 40 px, +0.03 per corroborating pass), not a
calibrated probability. pyzbar was not added (needs the zbar DLL on Windows; OpenCV was sufficient). Timing on the dev box: about
0.3-0.5 s for a frame with anchors, about 1.2 s for a frame with none (all passes run).

Wiring (done in Milestone 2, see section 8): feed `observed_zone` (only when `conflict` is False and the zone exists in
the records) as the placard evidence that `zone_marker` OCR gives today, with `zone_support` and `confidence` as the
confidence inputs; treat `conflict`, `unrecognized` and `undecoded_qr` as reasons to ask for another photo, never as
a verdict; use `physical_tag_id` as an identity cue that still has to be linked to an asset by the records.

## 4. Quality calibration (30 images in `data/helios/media`)

Thresholds are named constants in `quality.py`; the blur metric is the Laplacian variance of a 1000-px, sigma-1.2
denoised gray copy (the same one the pipeline already used).

| constant | value | meaning |
|---|---|---|
| `BLUR_MIN` | 5.0 | below -> BLUR |
| `MIN_SIDE` | 480 px | below -> LOW_RES |
| `DARK_MEAN` | 70 | mean gray below -> DARK |
| `OVEREXPOSED_MEAN` / `OVEREXPOSED_SAT_FRAC` | 225 / 0.25 | mean gray at or above, or this saturated fraction -> OVEREXPOSED |
| `SAT_LEVEL` | 250 | near-saturated pixel: all channels >= 250 |
| `GLARE_FILL_MIN` | 0.70 | a saturated component is a specular blob if it fills >= 70% of its bbox |
| `GLARE_RING_MAX` | 218 | and the ring around it (0.35 x diameter) is darker than this mean gray |
| `GLARE_BLOB_MIN_FRAC` | 0.002 | and solid blobs cover >= 0.2% of the frame |

Measured (1000-px working copy):

| set | blur_score | saturated_ratio | glare_ratio | brightness | result |
|---|---|---|---|---|---|
| 27 clean images (plates, scenes, slips, cargo) | 9.2 - 74.6 | 0 - 0.049 | <= 0.0004 (no blob) | 88 - 179 | no reason codes |
| I14 (dim, 15 deg tilt, sigma 1.1) | 9.2 | 0 | 0 | 88.4 | passes (readable by design) |
| I6 (heavy glare over serial) | 33.8 | 0.0081 | 0.0080, bbox `[749,776,1003,853]` | 161 | GLARE |
| I15 (mild glare, not over text) | 33.8 | 0.0154 | 0.0154, bbox `[661,536,851,728]` | 162 | GLARE |
| G6 (defocus 7 + low light) | 1.8 | 0 | 0 | 61.2 | BLUR, DARK |

Why a blob test instead of the plain saturated fraction: the white paper slips (G4/G7/G8) saturate 3-5% of the frame
(`saturated_ratio` above) purely from paper white plus the lighting gradient, more than I6's real glare (0.8%), so a
ratio threshold cannot pass the slips and flag I6. Paper plateaus are full of text holes (component fill 0.40-0.60) and have a
bright ring (>= 225); glare blobs are solid (0.77-0.81) with a darker ring (174-205). Known limit: glare on white paper that
destroys no surrounding contrast is not separable this way; the field-level `glare_near` / OCR agreement checks stay the safeguard.

Blur sweep on I2 (1600x1200), `GaussianBlur(sigma)`: 0 -> 33.2, 1.1 -> 22.2, 2 -> 11.1, 3 -> 5.0 (BLUR), 5 -> 1.9,
7 -> 1.4. Brightness x0.25 -> 40 (DARK), x0.35 -> 56 (DARK), x0.5 -> 81 (ok).

The old `assess()` keeps flagging the paper slips with GLARE (it counts all saturated pixels); `assess_quality(...).
to_legacy_quality()` gives the same `Quality` model without that false flag if the lead wants to swap it in.

## 5. Anchor decode statistics (simulated phone photos of the printed kit)

`tests/test_physical_kit.py` renders the generated PDF with PyMuPDF at 150 dpi and photographs each of the 14 items
(4 placards, 10 tags) in simulation: 10-25 deg tilt about a random axis, in-plane roll +-15 deg, anchors 40-85% of a
1280x960 frame, gaussian blur sigma 0-1.5, JPEG q 60-85, lighting gradient, sensor noise, cluttered background. Each
shot must return exactly the printed payload and nothing else (`conflict=False`).

| run | shots | exact | QR decoded | AprilTag decoded | wrong payloads |
|---|---|---|---|---|---|
| test (4 shots/item, seed 1234) | 56 | 100% (asserted >= 90%) | all | all | 0 |
| stress "baseline" (6/item, other seed) | 84 | 84/84 | 84 | 84 | 0 |
| stress "hard" (frame 35-60% of the above, extra blur 0.5-1.2, JPEG q 40-70) | 84 | 84/84 | 84 | 84 | 0 |
| stress "extreme" (frame 18-30%: anchors ~100-200 px, extra blur 0.8-1.6) | 84 | 84/84 | **28** | 84 | 0 |

In the extreme run the QR alone would have failed 67% of the time, the AprilTag carried every shot. That is why every
placard and tag carries both. The negative tests (noise, random binary patterns, three real synthetic photos, undecodable
smear) return no anchors; a QR with a bad grammar returns an unrecognized anchor; two different ZONE anchors set `conflict`.
These are simulated photos of the printed PDF, not real handset shots: print it and try it.

## 6. Privacy guard: what it is and is not

`sanitize_image` runs the detector chain, pixelates (at most about 6 cells across the short side) and blurs every region so the
detail is destroyed at the stored resolution, then re-encodes through Pillow with no metadata (EXIF/GPS/ICC/XMP gone,
orientation applied first) and returns the cleaned bytes. Faces get a 20% margin. REJECTED (image and bytes are
withheld, `reject_reason` says why): one region covers >= 35% of the frame (`PERSON_FILLS_FRAME`), all regions together
>= 50% (`REDACTION_COVERS_FRAME`), the file is undecodable, or any internal error (fail closed).

Important finding: the installed OpenCV is 5.1.0, and the 5.x wheels contain no `cv2.CascadeClassifier`, no
`cv2.HOGDescriptor` and no Haar XML files. The pre-existing `privacy.guard` therefore swallowed an AttributeError and
detected nothing on this install. Now:

* YuNet (`cv2.FaceDetectorYN`) is used when a model file exists (`SITEPROOF_YUNET_MODEL` or
  `siteproof/perception/models/*yunet*.onnx`). The model could not be fetched offline on the dev box, so this path is
  implemented but NOT exercised by tests.
* Otherwise Haar frontal + profile (profile also on the mirrored image). With OpenCV 4.x the stock `cv2.CascadeClassifier` is used;
  with 5.x a vendored copy of OpenCV's `haarcascade_frontalface_default.xml` / `haarcascade_profileface.xml`
  (`siteproof/perception/models/`, Intel license header kept, 1.7 MB) is evaluated in numpy. The numpy evaluator was checked
  against OpenCV 4.10 `detectMultiScale(minNeighbors=0)`: it reproduces >97% of OpenCV's raw window set (frontal and
  profile), including OpenCV's rejection of windows with grey-level std < 10; it is not bit-exact.
* HOG people detection has no fallback (its SVM weights ship only inside cv2 < 5); `detector` names what actually ran
  (`"none"` if nothing could).
* The original `guard()` now also gets frontal faces on 5.x through the same fallback (about +0.5 s per 1000-px image;
  `SITEPROOF_NO_NP_HAAR=1` turns that off). `sanitize_image` costs about 0.6-0.8 s per image (frontal + both profile passes);
  `profile=False` is about 0.45 s.

Recall caveats, honestly: Haar cascades are 2001-era detectors. They find upright, roughly frontal faces larger than about 40 px
(at 1000 px) in decent light; they miss small, rotated, masked, hard-hatted, side-on (profile is weak), backlit or partly
hidden faces, and can fire on face-like texture. Verified here: a procedural synthetic face at three sizes is redacted;
no false positive on any of the 30 equipment/paper renders; recall on real people was NOT measured (no real people allowed
in the dataset). `CLEAN` means nothing was detected, not that nobody is in frame.

## 7. Dependencies

None added. `reportlab` (already in the `docs` extra) is needed only to generate the kit; PyMuPDF (already a dependency)
renders it in the tests. The tests skip the kit tests if reportlab is missing. New data files: the two Haar XML files in
`siteproof/perception/models/`.

## 8. Engine integration (Milestone 2)

`siteproof/intake.py` runs on EVERY image before OCR: `sanitize_image` (frontal Haar, `SITEPROOF_PRIVACY_PROFILE=1`
adds the profile cascades, about +0.4 s) -> `assess_quality` -> `decode_anchors(quick=True)` (native pass, plus 2x only
if a QR was located but not decoded; skipped for slips) -> burst choice (`pick_best_frame`) -> a redacted
`PreparedImage` handed to `perceive_*` (which then skip their own guard). REJECTED frames never reach OCR. Results carry
`privacy_guard`, `evidence_summary` (per shot: selected frame and why, quality, anchors, used_for), `guided_retake(s)`.

* Zone: anchor (in records, no conflict) > printed placard OCR > device `zone_id`. Any disagreement, including a printed
  zone id elsewhere in the frame, makes LOCATION UNKNOWN with `ZONE_ANCHOR_CONFLICT`. Anchor citations use source type
  `ANCHOR` (image id + payload + bbox) and are re-verified against the anchors decoded in the same request.
* Gate tags: `check_delivery` binds `TAG:SP-xxxx` -> PO line / asset / serial (hash-chained `TAG_BOUND` event + `tag_bindings`
  index, per-project ledger) only when exactly one accepted line is in the photo and the verdict is PROCEED*; a tag bound
  elsewhere -> HOLD `DUPLICATE_TAG_BINDING`. `check_install` cross-checks a visible tag: mismatch -> HOLD
  `TAG_NAMEPLATE_MISMATCH` (cites `TAG_BINDING` + plate bbox), never bound -> NEEDS_HUMAN_REVIEW `UNBOUND_TAG`, no tag -> no check.
* Deskew is not applied to OCR input (citations must stay in original pixels; OCR rectifies each text slot already).
* Scenario renders: `scripts/make_anchor_scenarios.py` -> `data/helios/media/anchors/` (own manifest, so the clean-media
  sweeps in the older tests are unaffected). Benchmark cases A1-A8 in `eval/build_cases.py`.
