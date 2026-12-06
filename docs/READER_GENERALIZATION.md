# Reader generalization: real-world plates and slips

Goal: read more from real nameplates and delivery notes (tables, labels beside or above values, German/French/Spanish
keywords, abbreviations) without losing any safety. Perception stays read-only and decision-free. It never sees the
project records, and every value it emits is a substring of one OCR engine's output, tied to that box's bbox.

## Protocol (no tuning on TEST)

* `eval/ood_dataset/split.json` fixes DEV (15 images) and TEST (19 images). I only opened, OCR'd and inspected DEV
  images and DEV transcriptions. No filename-specific logic, per-image constants, or strings copied from
  transcriptions.
* One caveat, stated openly: the committed baseline report (`eval/benchmark_report.md`, section 4) lists the values the
  OLD parser read on every miss, TEST images included (e.g. `MOT.NR.8253`, `1988TYP@WGY800XA4`). I read that report
  for the BEFORE numbers, as instructed. No rule was added for those strings. The bare `NR.` rule below came from DEV
  NP07 (`JNr.1104802`) and NP04 (`NO.1212073091`).
* I also saw `eval/ood_dataset/make_records.py` (the per-image case types and planted perturbations, TEST included)
  while checking how identity is scored. Nothing in the code depends on it.
* TEST was run exactly once, at the end, through `eval/run_ood_benchmark.py --only <TEST ids>`. I did not iterate after
  that run.

## What changed

All of it is additive. The strict SPEC `KEY: VALUE` parsers run first and keep precedence. The new mechanisms only fill
fields those parsers left empty, so the project's own labels parse exactly as before.

1. **`siteproof/perception/lexicon.py` (new): multilingual keys and token-shape classifiers.**
   * Serial keys: S/N, Serial (No.), Ser. No., Seriennummer, Serien-Nr., Fabr.-Nr., Fabrik-Nr., Masch.-Nr., Herst.-Nr.,
     N° de série, Número de serie, Matricola. Bare `NO.`/`NR.`/`N°` is a serial key only when the word in front does
     not qualify it (MODEL, PART, ORDER, CONTRACT, TEL, DWG, CAT, KOMM, BEST, ... see `NO_QUALIFIERS`).
   * Model keys: Model (No.), Mod., Type, Typ, Type No., Tipo, Bauart, Modèle/Modelo. Voltage keys: Voltage, Spannung,
     Nennsp., Tension, Tensión. Frequency keys: Freq., Frequenz, Fréquence, Frecuencia. Phase: Phase(s), Phasen, Fase.
   * Units (V, VOLTS, HZ, PH) are kept separate from keys. A unit follows its value, so it never takes the box to its
     right.
   * Shapes. Serial: 4-24 chars, >= 4 digits, digits >= 40%, not a date, decimal or ratio. Model: >= 1 digit, not a
     bare number, not a date. Voltage: every number between 6 and 800000, slashes kept (`230/400`). Frequency:
     16/25/50/60/400 only. Phase: 1 or 3.
2. **`parse_plate.generic_line_fields` (new): one-line multilingual parsing.** Covers `Typ NKT 115-4`,
   `Fabr.-Nr. 1104 802` (digit groups kept as printed), `600 VOLTS` (value before unit), `0.37 KW` / `KW 115`.
   * Glued text: if OCR glued the key to a letter run (`TYPEDG182/81FRF050`), the value boundary is untrusted and
     nothing is emitted. A letter-to-digit boundary (`NR254175`) is accepted.
   * Capacity is skipped when the two readings of a glued run disagree (`KW0.37HP0.5`).
   * The old parser's model value must now pass the model shape. Before, `MODEL NO.` followed by junk produced the
     models `NO` and `HI`.
3. **`siteproof/perception/layout.py` (new): geometric label-to-value pairing over OCR boxes.**
   * Everything runs in a frame de-rotated by the median text angle (tested at +/-12 degrees).
   * A key takes the nearest box on its right (same row, <= 6 label heights). It never jumps over a box.
   * In a table header row (another label on the right), or with nothing on the right, a key looks down its column
     (<= 3.5 h). It skips digit-free annotation boxes such as `电压（V)`.
   * A unit takes only an adjacent box on its LEFT (<= 1.5 h), or looks below when it sits in a header row.
   * A value box claimed by two labels, or a field given two different values, is dropped.
   * Scale check: the value's height must be 0.45-2.6x the label's height.
   * Pairing runs per engine and per pass on shared geometry. The existing EXACT2 / CONF2 / SINGLE / DISAGREE grading
     in `fuse.py` and `reads.py` applies unchanged.
4. **`parse_slip.generic_header_fields` (new, used by `header_fields`): multilingual slip header fields.**
   * PO keys: PO No., P.O., Purchase Order, (Your/Customer) Order No., Bestell-Nr., Bestellnummer, Ihre Bestellung,
     Auftrags-Nr., N° de commande, Bon de commande, N° pedido, Orden de compra.
   * Slip number: Delivery note / Lieferschein / Albarán / Bon de livraison + No., or a bare `No.`/`Nr.` that nothing
     qualifies. Vehicle, tax, bank and phone numbers are excluded.
   * Date: Date / Datum / Fecha + a numeric date.
   * The value must be the token right after the key and must pass a PO shape (>= 3 digits, not a date, amount or
     phone number).
5. **`parse_slip.header_pairs` (new, NOT wired):** the same geometric pairing for slip headers, for a PO or order
   number printed in a box under its label. See "Hook" below.

## What did NOT work / was dropped

* **Unit labels pairing to the right.** On DEV NP07 the unit `V` sits left of `166` (amps), because the voltage value
  itself is faint. Right-pairing read 166 as the voltage. Units are now left-only. This also cost the correct
  `V | 230/400` read on NP04, where the `V` really is a leading label.
* **`FRAME` as a model key.** Frame size is a separate quantity on motor plates. It is not used, even though one DEV
  record stores a frame string as the model.
* **`Best.-Nr.` as a PO key.** On DEV SL09 it is the form printer's catalogue number in the footer. `Best.` is
  ambiguous (Bestand, Bestätigung), so only the unabbreviated Bestell- forms count.
* **Multi-crop OCR retries (CLAHE, binarization, upscaling with cross-crop agreement)** were not attempted. They live
  in `ocr.py`/`pipeline.py`, they would add latency, and the other worker was editing `pipeline.py` at the same time.
  OCR already runs crop+CLAHE and full passes per engine.
* **Line-item tables without a SKU/QTY header** (historic forms, receipts) were not attempted. No DEV slip has a
  machine-readable line table. The SKU shape stays strict (hyphenated codes), so `HZ 150` on a brick note is not a
  line item.

## Honest limits

* The strongest identity key is still a serial read by BOTH engines. Many real plates are read by RapidOCR alone, and
  Tesseract returns garbage on embossed, rusty or Cyrillic text. Those reads stay SINGLE and do not resolve identity on
  their own, by design.
* Truncation is invisible to the parser. If the OCR crop drops the first glyphs of a model (DEV NP03,
  `S205S-...` vs `YFS205S-...`), the shorter string is a valid shape and is emitted as read. It is never completed.
  Downstream, a SINGLE-engine model that differs from the record would turn into a SPEC FAIL, which means a false HOLD
  on a correct unit. That is safe in direction, but noisy.
* Composite voltages (`230/400`, `380/415`) are emitted verbatim. `reads.to_int` takes the first number. See the hook.
* Cyrillic and CJK keys are not in the lexicon. Non-Latin glyphs are stripped before key matching.

## Hook the lead must wire (not done here: I do not own pipeline.py, install.py or reads.py)

1. `pipeline.perceive_slip`: after the per-row `header_fields` loop, inside `for mode in MODES`, fill missing keys
   from the geometric slip pairs:
   ```python
   from .parse_slip import header_pairs
   for k, hit in header_pairs([(i, t) for i, t in tx.items() if t], geom).items():
       hits.setdefault(k, hit)
   ```
   (`hits[k] = (value, slot_idx)`, same as now. Geometry is the existing `geom`, which `rows_of` has already
   de-rotated.)
2. (Optional, decision layer) treat a slash voltage as a set in the SPEC check (`230/400` matches 230 or 400) instead
   of taking `to_int` = the first number.
3. (Optional, decision layer) require EXACT2/CONF2 before a plate model read can create a SPEC FAIL. This avoids false
   HOLDs from SINGLE-engine truncated model reads.

## Results

OOD harness: `eval/run_ood_benchmark.py --only <ids of the split>`. BEFORE is the committed baseline
(`eval/benchmark_report.md`). The DEV BEFORE run of the unchanged code reproduced it exactly. Per-image DEV detail,
fields vs the transcription: `eval/ood_dataset/dev_results.json`.

| split | metric | BEFORE | AFTER |
|---|---|---|---|
| DEV (15) | identity on MATCH plates | 25.0% (1/4) | **50.0% (2/4)** |
| DEV | ideal-outcome rate | 60.0% | **66.7%** |
| DEV | unsafe PROCEED / false identity links / hallucinated IDs | 0 / 0 / 0 | 0 / 0 / 0 |
| DEV | slip_no read (transcription has one on 4 slips) | 0 | 2, both correct (SL09, SL10) |
| DEV | PO read (transcription: none on any DEV slip) | 0 | 0 (no fabricated PO) |
| TEST (19, run once) | identity on MATCH plates | 0.0% (0/3) | 0.0% (0/3) |
| TEST | ideal-outcome rate | 63.2% (12/19) | 63.2% (12/19) |
| TEST | unsafe PROCEED / false identity links / hallucinated IDs | 0 / 0 / 0 | 0 / 0 / 0 |
| TEST | verdicts | 19x NEEDS_HUMAN_REVIEW | 19x NEEDS_HUMAN_REVIEW |

Details:

* DEV, per field: NP04 now resolves on an EXACT2 serial read from `NO.1212073091`. NP03 gains serial, voltage 380/415,
  phases and frequency from the table pairing; the model is truncated, see limits. NP07 and NP18 gain a correct
  SINGLE-engine serial. That leaves them AMBIGUOUS, not resolved, by design. NP10 (UNLISTED) gains a serial
  `IS7P205`: the annotator left it null as uncertain, the engines disagree, and nothing is linked.
* TEST: new plate field reads appear on 3 plates (a serial on NP06, a model on NP05, a capacity on NP17). None changed
  a verdict or produced an identity. NP06 moved from UNREADABLE to UNLISTED: a serial was read, but it does not match
  the record. **The DEV identity gain did not transfer to TEST.** It rests on a single generic rule (bare `NO.`
  serial key) on one DEV plate. I did not inspect TEST to find out why it did not fire there.
* Regression: the synthetic suite stays at 60/60 with 0 unsafe PROCEEDs. Unit tests: 376 passed (the 246 original
  tests + 80 in `tests/test_parse_generalization.py` + tests other workers added).
