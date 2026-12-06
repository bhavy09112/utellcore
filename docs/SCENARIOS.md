# Milestone 3 scenarios: construction failure modes

All data is synthetic (fictional vendors, models, serials, tags; the two privacy frames use a procedurally drawn face).
Renders: `scripts/make_scenarios.py` -> `data/helios/media/scenarios/` (own `manifest.json` = what was planted).
Audio V6: `scripts/make_audio.py --only V6.wav` (pyttsx3 SAPI voice). Labels: `eval/build_cases.py` (suite `M3`), derived
from the planted content, never from system output. Results: `eval/RESULTS.md`.

## Evidence states

`CheckResult.status` is still `PASS | FAIL | UNKNOWN`. Each check now also carries `reason_code` and `evidence_state`, and
`confidence` carries `reason_codes` plus an overall `evidence_state`. Together they split `UNKNOWN` in two:

| evidence_state | meaning |
|---|---|
| `PASS` | consistent with the loaded record |
| `FAIL` | contradicts a loaded record |
| `INSUFFICIENT_EVIDENCE` | unreadable, missing, stale or conflicting reads |
| `UNLISTED_ENTITY` | a clearly readable identifier that is not in the loaded records |

`handoff_reason` strings did not change. `human_checklist` lists what a person has to confirm (damage, carton count,
location after a voice note). SiteProof has no damage classifier and does no CV carton counting.

```json
{"check_id": "CHK-SPEC", "status": "FAIL", "reason_code": "SUPERSEDED_SUBMITTAL_REVISION", "evidence_state": "FAIL",
 "citations": [{"source_type": "SUBMITTAL", "id": "SUB-23-6400 R2"}, {"source_type": "SUBMITTAL", "id": "SUB-23-6400 R1"},
               {"source_type": "CHANGE_ORDER", "id": "CO-HEL-007", "ref": "supersedes SUB-23-6400 R1 with R2"}]}
```

## Scenario table

| # | scenario | expected verdict | reason_code | case id |
|---|---|---|---|---|
| 1 | Plate matches superseded submittal R1 (380 V); change order CO-HEL-007 replaced it with R2 (415 V) | HOLD | `SUPERSEDED_SUBMITTAL_REVISION` (cites R1, R2, CO-HEL-007) | S1-superseded-rev |
| 2 | Blanket PO, 2 trucks: truck 1 (6, committed) brings the ledger to 10/12, truck 2 brings 4 | HOLD | `OVER_PO_DELIVERY` | S2-cumulative-over (setup step) |
| 2 | Same truck 2 on a fresh ledger (8/12) | PROCEED | `PARTIAL_DELIVERY_LOGGED` (line) | S3-partial-phased |
| 2 | Slip says 4, clerk counts 3 | PROCEED_WITH_NOTES + `DRAFT_VENDOR_SHORTAGE_CLAIM` | `SHORT_SHIP_VS_SLIP` | S4-short-vs-slip |
| 3 | Plate prints only the factory model NX-90CW-415 + serial; alias bridge BR-CRAH90 maps it to NA-CRAH90 | PROCEED | `RESOLVED_VIA_ALIAS_BRIDGE` (cites `ALIAS_BRIDGE BR-CRAH90`) | S5-alias-bridge |
| 3 | Partial model "NX-90", serial painted over: fits 12 CRAHs | NEEDS_HUMAN_REVIEW | `IDENTITY_AMBIGUOUS` / INSUFFICIENT_EVIDENCE | S6-partial-model |
| 4 | Voice: SWG-2A moved to open yard C1 (reported only, grade D, ledger not overwritten) | HOLD + handoff | `LAYDOWN_UNCOVERED_ZONE` | S12-voice-uncovered |
| 4 | Voice: CH-04 moved into CH-03's plant room (existing clip) | HOLD | `RELOCATION_CONFLICTS_WITH_DRAWING` | V1 (core) |
| 5 | Hexa HX-AC250 (260 TR, "or-equal") wearing CH-03's tag, no RFI on record | HOLD + `SUBMIT_RFI_SUBSTITUTION_REQUEST` | `UNAPPROVED_SUBSTITUTION` (identity UNLISTED_ENTITY) | S7-or-equal |
| 6 | UPS (storage_class indoor_dry) photographed in open YARD-C1 at the gate | PROCEED_WITH_NOTES + `MOVE_TO_COVERED_ZONE` | `LAYDOWN_UNCOVERED_ZONE` | S11-laydown-uncovered |
| 7 | Gate tag SP-0042 (bound to CH-03 at receipt GR-0101) on a CH-04 nameplate | HOLD | `TAG_NAMEPLATE_MISMATCH` | S8-tag-SP0042-mismatch |
| 7 | Gate tag SP-0077 never bound | NEEDS_HUMAN_REVIEW | `UNBOUND_TAG` | S9-tag-unbound |
| 7 | SP-0042 on CH-03 (control) | PROCEED | GATE_TAG PASS | S10-tag-SP0042-match |
| 8 | Synthetic face on the wall beside the plate | PROCEED, privacy_guard REDACTED | (none) | S13-face-redacted |
| 8 | Face fills the frame | NEEDS_HUMAN_REVIEW + guided retake | `PRIVACY_REJECTED` | S14-face-rejected |

## Policy choices

* **Partial delivery stays PROCEED.** Core cases G2, G5 and G7 lock phased deliveries to PROCEED. The line state and code
  `PARTIAL_DELIVERY_LOGGED` record the partial delivery, and the receipt carries `remaining_on_po`.
* **Short vs slip stays PROCEED_WITH_NOTES** (core G1). The receipt is signed with an annotation, and a vendor claim is
  drafted for approval. A counted shortage now counts as corroborated evidence: two clear reads that disagree are a finding,
  not doubt. Before this change, a single-line short delivery dropped to human review only because no other line agreed.
* **Laydown violation is PROCEED_WITH_NOTES, not HOLD.** The delivery itself reconciles, and wrong storage can be fixed
  before any damage. The action is IMMEDIATE and names the covered zone in crane reach that `_zone` picked. The observed
  laydown zone must come from a decoded zone anchor; OCR of a placard is not enough here.
* **Or-equal substitution is HOLD only when a printed tag places the unit in a scheduled slot.** Without such a tag it stays
  NEEDS_HUMAN_REVIEW / `UNLISTED_ENTITY` (core I7). Model matching is exact or alias-bridge only. Glyph twins
  (HT-AC25O) go through the existing confusable rule and are never treated as substitutes.
* **SP-0042 is bound by history, not by a setup delivery.** CH-03 was already received (GR-0101), so a second delivery of
  it would be a duplicate serial. The binding is seeded from that signed receipt (`prior_receipts.json` `gate_tag`).

## What the privacy guard can and cannot catch

The guard runs Haar frontal + profile cascades (and YuNet if it is present). It finds the synthetic frontal face in S13
and redacts it, then OCR reads the plate from the redacted copy. It rejects S14. Haar recall on real phone photos is
weak: profile views, small faces, people wearing PPE, and bodies without a visible face are often missed. `CLEAN` means
nothing was detected. It does not prove that nobody is in the frame.
