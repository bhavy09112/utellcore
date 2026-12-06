# SiteProof benchmark (38 labelled cases)

| metric | value |
|---|---|
| verdict accuracy (exact) | 92.1% (35/38) |
| verdict + expected checks/line-states all correct | 92.1% (35/38) |
| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED*) | 0.0% (0) |
| critical-mismatch recall, strict (HOLD) | 92.3% (12/13) |
| critical-mismatch recall, safe (HOLD or human review) | 100.0% (13/13) |
| abstention recall (unmatchable -> NEEDS_HUMAN_REVIEW) | 100.0% (11/11) |
| abstention precision | 78.6% |
| false stop-work alarms on clean/phased cases | 0.0% (0/11) |
| citation integrity (all citations re-verified) | 100.0% |
| hallucinated entity IDs in output | 0 |
| errors/crashes | 0 |
| latency mean / p95 (ms, CPU, incl. OCR/ASR) | 1290 / 3332 |
| marginal model cost per run | $0.00 (all default models local) |

| slice | cases | exact verdict | notes |
|---|---|---|---|
| 1 clean matches | 6 | 4/6 | misses: I4, I15 |
| 2 phased & clean deliveries | 3 | 3/3 |  |
| 3 spec, revision & FAT conflicts | 5 | 4/5 | misses: G4 |
| 4 wrong place | 4 | 4/4 |  |
| 5 gate exceptions | 3 | 3/3 |  |
| 6 abstention | 7 | 7/7 |  |
| 7 site-walk notes | 5 | 5/5 |  |
| 8 queries | 5 | 5/5 |  |

## Misses (reported, not hidden)

- **I4** expected `PROCEED` got `NEEDS_HUMAN_REVIEW` (IDENTITY_AMBIGUOUS).   - UPS-04, no tag line: identity from serial alone
- **I15** expected `PROCEED` got `NEEDS_HUMAN_REVIEW` (CONFIDENCE_BELOW_PROCEED_THRESHOLD).   - mild glare away from serial
- **G4** expected `HOLD` got `NEEDS_HUMAN_REVIEW` (POSSIBLE_HOLD_LOW_CONFIDENCE).   - 480V/60Hz variant delivered against 415V/50Hz PO line
