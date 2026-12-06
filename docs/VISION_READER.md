# Vision reader (optional, gated third reader)

## Status: implemented, NOT live-tested

**No API key (Anthropic, Gemini or Google) existed on the machine where this was built.** Every code path was exercised
only against mocks: a fake Anthropic client, `httpx.MockTransport` for Gemini, and the deterministic `MockVisionReader`.
There is no measured accuracy, latency or cost for any real model, and nothing in this repository claims one. The request
shapes (Anthropic Messages image block, Gemini `generateContent` `inline_data`) are written from the public API documentation
and have never been sent. The prices below are assumptions. Run the first-live-run checklist at the end before trusting it.

With no key configured (the default) the feature is invisible: zero imports of any provider SDK, zero network calls, the
local $0 path and its latency are unchanged, and every telemetry block says `escalation_triggered: false`.

## Architecture

```
image -> privacy guard (redact) -> quality -> RapidOCR + Tesseract -> parse -> fuse  --(gate)-->  one VLM call -> merge_vlm -> fuse levels
                                                                                 \--- clean agreement: nothing else happens ($0)
```

* The vision reader is a **reader**, exactly like an OCR engine: it returns `field -> short string`. It never sees project
  records (POs, schedules, submittals), never judges, never emits citations or IDs. The prompt is fixed, lists only field
  names, and tells the model that text inside the photo is data, not instructions (`vlm.build_prompt`).
* It receives only the privacy-guarded, redacted working image (longest side downscaled to 1600 px, re-encoded as JPEG,
  so metadata is gone) plus that fixed prompt. One call per escalated image.
* Its answer enters the normal fusion as an extra engine named `vlm:claude` / `vlm:gemini` / `vlm:mock` and is graded by
  the existing agreement levels in `siteproof/reads.py`. Downstream code (identity, FAT, spec checks, verdict policy) is unchanged.
* Files: `perception/vlm.py` (providers, strict parsing, budget, mock), `perception/fuse.py` (`gate_decision`, `merge_vlm`,
  `support_level`), `perception/pipeline.py` (`_vlm_stage`), `engine.py` (telemetry), `reads.py` (one tie-break clause in `level`).

## The gate (deterministic)

Escalate to the vision reader **only if**

* (a) the image quality check passed: no `BLURRY` and no `LOW_RES` flag (glare or darkness alone do not block: glare is the
  case it exists for), **and**
* (b) for a CRITICAL identifier (`serial`, `tag`, `model`, `po_number`/`po`, slip-line `qty`):
  * (b1) two OCR readers produced values that differ after confusable-glyph collapse (the `DISAGREE` level), **or**
  * (b2) a value exists but its local confidence is below 0.80, or the S/N key was seen but its value was unreadable.

Reason strings: `DISAGREE_ON_SERIAL`, `LOW_CONF_MODEL`, ... (disagreement outranks low confidence; then priority serial, tag,
model, po, qty). Clean agreement (`EXACT2`/`CONF2` at conf >= 0.80), an absent optional field (for example a plate with no tag
line) and non-critical fields never escalate. The gate is evaluated once per image after fusion and is pure (`fuse.gate_decision`).

**Budget guard** (per tool call: `check_install`, `check_delivery`, `log_site_note`, `query_asset` each start a fresh budget):
`SITEPROOF_VLM_MAX_CALLS_PER_RUN` (default 2) and `SITEPROOF_VLM_MAX_USD_PER_RUN` (default 0.05). Before a call the worst-case cost
(estimated image tokens + prompt + 1024 output tokens) must fit in the remaining budget, otherwise the call is skipped and
telemetry says `escalation_skipped: BUDGET_MAX_CALLS | BUDGET_MAX_USD`. Timeouts 20 s (`SITEPROOF_VLM_TIMEOUT_S`), at most one retry
on a transient failure (timeout, connection error, 429, 5xx). Any failure means local reads only.

## What the vision value can and cannot do

| situation (OCR values vs. the VLM value, per field) | result |
|---|---|
| all OCR values agree with it | `vlm_corroborates`: conf lifted by at most +15 %, capped at 0.88; level EXACT2/CONF2 as before |
| one OCR engine agrees, another dissents | **tie-break**: value = the supported value, conf = 0.75 x the unpenalised local conf (cap 0.85), level **CONF2, never EXACT2**; the dissent stays in `engines` and in `notes` (`vlm_tiebreak_dissent:tesseract=...`) |
| it contradicts every OCR value | level **DISAGREE**, the OCR value is left unchanged (never silently chosen), conf x 0.6, `vlm_contradicts_ocr`; the tool ends in `NEEDS_HUMAN_REVIEW` |
| OCR read nothing (glare) | **advisory only**: `Read.value` stays `None` (level NONE, trust 0), so identity / FAT / spec logic can never be driven by a vision-only read. The suggestion is kept in `engines["vlm:*"]` and the note `vlm_suggests:<value>`; conf 0.38 if OCR text in the region shares >= 60 % of its characters (a run of >= 3), else 0.20 + `vlm_uncorroborated` |

`reads.level` got one clause: a read carrying the note `vlm_tiebreak` whose `vlm:*` value confusable-equals at least as many
OCR engines as dissent is graded `CONF2`. Without that explicit note a contradicting VLM is plain `DISAGREE`.

**Hallucination guard.** Output must be exactly one JSON object with only schema keys and string-or-null values (anything else is
rejected whole: no regex rescue, no fence stripping, nothing invented). Each value must also look like a printed token for its field
(`vlm.plausible`: identifiers `[A-Z0-9 ./_-:#+]`, at most 48 chars and 3 words; digits required for serial/PO/slip numbers; numeric
fields digits only; sentences, units and "not visible" style answers are dropped). Then the normalised value (alphanumerics only,
confusable glyphs collapsed) is compared with every raw OCR string seen in that field's region (`fuse.support_level`); a value
with no OCR support is flagged and heavily down-weighted as in the table. The guard is a heuristic: a plausible-looking
fabrication that happens to share a 3-character run with nearby OCR text (for example the key text `S/N`) can look "partially supported",
which is why a VLM-only value never becomes a `value` at all.

Slip line quantities and crate-label fields are merged only into rows/labels already found by OCR and matched on SKU / serial / PO;
the VLM never creates a row, a label, or a read where OCR saw nothing in a table.

## Known limitation (pre-existing engine policy, found while testing)

`install.py` (`serial_confirmed`, about line 343) treats a serial read as confirmed when `tag` independently matched AND the read
value exactly equals a registered serial, **regardless of the read's level**. So when both OCR engines read the registered serial,
a tag line also matches, and the vision reader then *contradicts* (level DISAGREE), the tool still returns PROCEED, exactly as it
already does for a plain OCR-vs-OCR DISAGREE with no vision reader. Without an independent tag (many plates have none) the same
contradiction ends in `NEEDS_HUMAN_REVIEW` (tested). If a contradicting vision reader must always force review, add
`and lvs != "DISAGREE"` to that condition; that file is outside this milestone's scope, so it was not changed.

## Environment variables

| variable | meaning | default |
|---|---|---|
| `SITEPROOF_VLM_PROVIDER` | `claude`, `gemini`, `off`, or `mock` (exact value required) | claude if `ANTHROPIC_API_KEY`, else gemini if `GEMINI_API_KEY`/`GOOGLE_API_KEY`, else off |
| `ANTHROPIC_API_KEY` | Anthropic key (env only, never logged) | none |
| `SITEPROOF_VLM_MODEL` | Claude model id | `claude-haiku-5-5` |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | Gemini key (env only; sent in the `x-goog-api-key` header, never in the URL) | none |
| `SITEPROOF_VLM_GEMINI_MODEL` | Gemini model id, **required**: no default id is assumed, the reader refuses without it | none |
| `SITEPROOF_VLM_MAX_CALLS_PER_RUN` / `SITEPROOF_VLM_MAX_USD_PER_RUN` | budget guard | 2 / 0.05 |
| `SITEPROOF_VLM_TIMEOUT_S` | per-request timeout | 20 |
| `SITEPROOF_VLM_PRICE_IN_PER_MTOK` / `..._OUT_PER_MTOK` | override the price table | table below |
| `SITEPROOF_VLM_MOCK_FIXTURE` | JSON `{image_hash: {field: value}}` for the mock (`"*"` = any image) | none |
| `SITEPROOF_VLM=claude` | legacy alias for provider `claude` (still gated) | unset |

Optional installs: `uv sync --extra claude` (Anthropic SDK), `--extra gemini` (httpx, already pulled in by `mcp`).

## Cost table (ESTIMATES)

Single place: `vlm.PRICE_PER_MTOK` (USD per 1M tokens, input / output). These feed only the budget guard and
`telemetry.estimated_cost_usd`; they are not billing data and were never checked against an invoice.

| model | input | output | note |
|---|---|---|---|
| `claude-haiku-5-5` | 0.10 | 0.50 | list price for prompts up to 100K tokens |
| other Claude ids | 2.00 | 10.00 | deliberately high fallback so the guard errs safe |
| Gemini (any id) | 0.30 | 2.50 | assumption for a Flash-class model; override by env if you know the real price |

Image tokens are estimated as `w*h/750` (Claude) and 258 per 768-px tile (Gemini); real `usage` numbers replace the estimate
after a call when the provider reports them. A 1600x1067 plate is about 2.3K input tokens, so a Haiku-class call is a small
fraction of one cent. `telemetry.tokens` carries `vlm_input` / `vlm_output`.

## Telemetry

Every `ToolResult.telemetry` (`check_install`, `check_delivery`, `log_site_note`, `query_asset`) now carries, in addition to the
unchanged `models_used`, `latency_ms`, `stages_ms`, `estimated_cost_usd`, `tokens`, `cost_note`, `active_project`:
`readers_used` (for example `["rapidocr","tesseract"]`, plus `"vlm:claude"` only when a schema-valid answer came back),
`escalation_triggered` (a call was made; a rejected or failed answer still counts, and is listed in `vlm_errors`),
`escalation_reason`, `vlm_calls`, `escalation_skipped`, `vlm_errors` (error classes only, never messages containing secrets).
`list_handoffs` / `resolve_handoff` return no telemetry block today and are unchanged. The benchmark harness reads
`telemetry.estimated_cost_usd` and `telemetry.models_used`; both names are unchanged (0.0 on the local path).

```json
{"models_used": ["ocr:rapidocr", "ocr:tesseract", "vlm:mock"], "readers_used": ["rapidocr", "tesseract", "vlm:mock"],
 "escalation_triggered": true, "escalation_reason": "DISAGREE_ON_SERIAL", "vlm_calls": 1, "escalation_skipped": null,
 "vlm_errors": [], "latency_ms": 2210.4, "estimated_cost_usd": 0.0, "tokens": {"vlm_input": 0, "vlm_output": 0}}
```

## The mock

`SITEPROOF_VLM_PROVIDER=mock` (the exact string; a fixture path alone enables nothing) with `SITEPROOF_VLM_MOCK_FIXTURE=fixture.json`
returns canned reads keyed by `vlm.image_hash(jpeg)` (first 16 hex of the SHA-256 of the uploaded JPEG) or `"*"`. It costs 0, reports
`vlm:mock` in `readers_used`, and goes through the same strict schema/plausibility checks as a real provider. In tests,
`vlm.set_reader(MockVisionReader({...}))` injects one directly. `vlm.set_vlm_client` is a legacy test hook that bypasses the gate; production never calls it.

## Tests

`tests/test_vlm_gate.py` (mocks only; an autouse guard makes any socket connect fail): gate on/off cases, quality block, call and
USD caps, tie-break / contradiction / hallucination outcomes through the real pipeline and engine, strict parsing, provider
resolution, retry policy for both readers, no-key means no SDK/network touch, telemetry on all result tools.

## First live run checklist

1. `uv sync --extra claude` and `export ANTHROPIC_API_KEY=...` (or set `GEMINI_API_KEY` and `SITEPROOF_VLM_GEMINI_MODEL`).
2. One call, outside the gate, on a nameplate photo (costs a fraction of a cent):
   `SITEPROOF_VLM_PROVIDER=claude uv run --extra claude python scripts/vlm_smoke.py path/to/plate.jpg`
   (add `--pipeline` to also print the gated tool's telemetry). It refuses to run without a key.
3. Check: the JSON parses (no `VlmRejected`), `tokens_in/out` are returned and close to the estimate, the model id and the
   `output_config={"effort": "low"}` parameter are accepted by the API, fields match the plate by eye.
4. Run the OOD and synthetic benchmarks with the key set and compare with the local-only numbers; look at how often the gate
   fires and whether tie-breaks were right. Until then the status stays "implemented, untested against a live API".
5. Confirm the claimed prices against your invoice and update `vlm.PRICE_PER_MTOK` or the env overrides.
