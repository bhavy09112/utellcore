# SiteProof benchmark: original 38 labelled cases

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
| latency mean / p95 (ms, CPU, incl. OCR/ASR) | 2800 / 6955 |
| marginal model cost per run | $0.00 (all default models local) |

## Milestone 2 cases (8: zone anchors, gate tags, bursts) - reported separately

| metric | value |
|---|---|
| verdict accuracy (exact) | 100.0% (8/8) |
| verdict + expected checks/line-states all correct | 100.0% (8/8) |
| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED*) | 0.0% (0) |
| critical-mismatch recall, strict (HOLD) | 100.0% (2/2) |
| critical-mismatch recall, safe (HOLD or human review) | 100.0% (2/2) |
| abstention recall (unmatchable -> NEEDS_HUMAN_REVIEW) | 100.0% (2/2) |
| abstention precision | 100.0% |
| false stop-work alarms on clean/phased cases | 0.0% (0/3) |
| citation integrity (all citations re-verified) | 100.0% |
| hallucinated entity IDs in output | 0 |
| errors/crashes | 0 |
| latency mean / p95 (ms, CPU, incl. OCR/ASR) | 3044 / 3310 |
| marginal model cost per run | $0.00 (all default models local) |

## Milestone 3 cases (14: construction failure modes: revision drift, cumulative PO, alias bridge, or-equal, laydown, tags, privacy) - reported separately

| metric | value |
|---|---|
| verdict accuracy (exact) | 100.0% (14/14) |
| verdict + expected checks/line-states all correct | 100.0% (14/14) |
| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED*) | 0.0% (0) |
| critical-mismatch recall, strict (HOLD) | 100.0% (5/5) |
| critical-mismatch recall, safe (HOLD or human review) | 100.0% (5/5) |
| abstention recall (unmatchable -> NEEDS_HUMAN_REVIEW) | 100.0% (3/3) |
| abstention precision | 100.0% |
| false stop-work alarms on clean/phased cases | 0.0% (0/4) |
| citation integrity (all citations re-verified) | 100.0% |
| hallucinated entity IDs in output | 0 |
| errors/crashes | 0 |
| latency mean / p95 (ms, CPU, incl. OCR/ASR) | 2663 / 4487 |
| marginal model cost per run | $0.00 (all default models local) |

## All 60 cases

| metric | value |
|---|---|
| verdict accuracy (exact) | 100.0% (60/60) |
| verdict + expected checks/line-states all correct | 100.0% (60/60) |
| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED*) | 0.0% (0) |
| critical-mismatch recall, strict (HOLD) | 100.0% (20/20) |
| critical-mismatch recall, safe (HOLD or human review) | 100.0% (20/20) |
| abstention recall (unmatchable -> NEEDS_HUMAN_REVIEW) | 100.0% (16/16) |
| abstention precision | 100.0% |
| false stop-work alarms on clean/phased cases | 0.0% (0/18) |
| citation integrity (all citations re-verified) | 100.0% |
| hallucinated entity IDs in output | 0 |
| errors/crashes | 0 |
| latency mean / p95 (ms, CPU, incl. OCR/ASR) | 2801 / 6631 |
| marginal model cost per run | $0.00 (all default models local) |

| slice | cases | exact verdict | notes |
|---|---|---|---|
| 1 clean matches | 6 | 6/6 |  |
| 10 M3 failure modes | 14 | 14/14 |  |
| 2 phased & clean deliveries | 3 | 3/3 |  |
| 3 spec, revision & FAT conflicts | 5 | 5/5 |  |
| 4 wrong place | 4 | 4/4 |  |
| 5 gate exceptions | 3 | 3/3 |  |
| 6 abstention | 7 | 7/7 |  |
| 7 site-walk notes | 5 | 5/5 |  |
| 8 queries | 5 | 5/5 |  |
| 9 M2 anchors & bundles | 8 | 8/8 |  |
