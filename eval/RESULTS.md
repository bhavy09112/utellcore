# SiteProof benchmark (38 labelled cases)

| metric | value |
|---|---|
| verdict accuracy (exact) | 100.0% (38/38) |
| verdict + expected checks/line-states all correct | 100.0% (38/38) |
| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED*) | 0.0% (0) |
| critical-mismatch recall, strict (HOLD) | 100.0% (13/13) |
| critical-mismatch recall, safe (HOLD or human review) | 100.0% (13/13) |
| abstention recall (unmatchable -> NEEDS_HUMAN_REVIEW) | 100.0% (11/11) |
| abstention precision | 100.0% |
| false stop-work alarms on clean/phased cases | 0.0% (0/11) |
| citation integrity (all citations re-verified) | 100.0% |
| hallucinated entity IDs in output | 0 |
| errors/crashes | 0 |
| latency mean / p95 (ms, CPU, incl. OCR/ASR) | 1877 / 4909 |
| marginal model cost per run | $0.00 (all default models local) |

| slice | cases | exact verdict | notes |
|---|---|---|---|
| 1 clean matches | 6 | 6/6 |  |
| 2 phased & clean deliveries | 3 | 3/3 |  |
| 3 spec, revision & FAT conflicts | 5 | 5/5 |  |
| 4 wrong place | 4 | 4/4 |  |
| 5 gate exceptions | 3 | 3/3 |  |
| 6 abstention | 7 | 7/7 |  |
| 7 site-walk notes | 5 | 5/5 |  |
| 8 queries | 5 | 5/5 |  |
