# Held-out robustness sweep

88 degraded photos (8 images x 11 perturbations the parsers were not tuned on).

* **HOLD cases turned into PROCEED (unsafe): 0**
* clean cases that became a false HOLD (alarm): 0
* verdict overall: {'PROCEED': 23, 'NEEDS_HUMAN_REVIEW': 40, 'HOLD': 25}

| perturbation | PROCEED | HOLD | NEEDS_HUMAN_REVIEW |
|---|---|---|---|
| blur s=1.5 | 4 | 4 | 0 |
| blur s=3 | 1 | 1 | 6 |
| blur s=6 | 0 | 0 | 8 |
| dark x0.35 | 2 | 3 | 3 |
| overexposed x2.2 | 1 | 0 | 7 |
| rotate 12deg | 3 | 4 | 1 |
| downscale x0.35 | 4 | 4 | 0 |
| jpeg q=12 | 4 | 4 | 0 |
| noise sigma=25 | 1 | 2 | 5 |
| occlusion bar | 3 | 3 | 2 |
| blur+dark+jpeg | 0 | 0 | 8 |
