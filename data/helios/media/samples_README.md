# SiteProof media samples (SYNTHETIC)

All images in this folder are **synthetic renders** produced by `scripts/make_images.py` (PIL + a seeded phone-camera
simulation). Vendors (Helix Thermal, Voltara Power, Nordair Systems, Linkwell Electrical, Zenoxa Trading, Branvik Pumps),
models, serial numbers and PO numbers are **fictional**. There are no people, faces or real brands in any image.

Every image gets: slight perspective warp, rotation (+/-2 deg, plus scenario tilt), uneven lighting gradient, vignette,
gaussian sensor noise and JPEG re-encoding (q 70-88). Some get defocus / motion blur, low light, or a specular glare blob.
Re-running the script reproduces byte-identical files (the seed of each image is in `manifest.json`).

`manifest.json` holds, for each file: `kind` (slip | cargo | plate | scene), `scenario_id`, `seed`, `truth` (field values
exactly as printed), `degradation`, and `unreadable_fields` (fields physically destroyed by the degradation, e.g. the
serial under the I6 glare blob; `*` = whole image). `zone_placards/` holds one clean placard render per zone.

| file | kind | content | key degradation | scenario note |
|---|---|---|---|---|
| `G1_slip.jpg` | slip | delivery note HT-DN-88231 for PO-2026-0814, line 2 HT-AC300-415V50 x1; line 3 HT-VIB-KIT-02 x2 | standard phone sim |  |
| `G1_cargo.jpg` | cargo | HT-AC300-415V50 crate 1/1 S/N 4482Q9012; HT-VIB-KIT-02 crate 1/2 | standard phone sim |  |
| `G2_slip.jpg` | slip | delivery note VP-DN-55102 for PO-2026-0830, line 1 VP-UPS1200-415V50 x2 | standard phone sim |  |
| `G2_cargo.jpg` | cargo | VP-UPS1200-415V50 crate 1/2 S/N VU12-A0419; VP-UPS1200-415V50 crate 2/2 S/N VU12-A0420; placard GATE-1 | standard phone sim |  |
| `G3_slip.jpg` | slip | delivery note NA-DN-21040 for PO-2026-0842, line 1 NA-CRAH90-CW x10 | standard phone sim |  |
| `G3_cargo.jpg` | cargo | NA-CRAH90-CW crate 1/10; NA-CRAH90-CW crate 2/10 | standard phone sim |  |
| `G4_slip.jpg` | slip | delivery note VP-DN-55120 for PO-2026-0821, line 1 VP-SG4000-480V60 x1 | standard phone sim |  |
| `G4_cargo.jpg` | cargo | VP-SG4000-480V60 crate 1/1 S/N VP4000-7732 | standard phone sim |  |
| `G5_slip.jpg` | slip | delivery note LW-DN-7703 for PO-2026-0855, line 1 LW-BUS-800A-3M x60; line 2 LW-BUS-EF-800 x2 | standard phone sim |  |
| `G5_cargo.jpg` | cargo | LW-BUS-800A-3M crate 1/1; LW-BUS-EF-800 crate 1/1 | standard phone sim |  |
| `G6_slip.jpg` | slip | delivery note HT-DN-88231 for PO-2026-0814, line 2 HT-AC300-415V50 x1; line 3 HT-VIB-KIT-02 x2 | low_light:0.35, defocus_sigma:7.0, motion_px:25 |  |
| `G7_slip.jpg` | slip | delivery note VP-DN-55121 for PO-2026-0821, line 2 VP-LUG-KIT-4 x4 | standard phone sim |  |
| `G7_cargo.jpg` | cargo | VP-LUG-KIT-4 crate 1/1 | standard phone sim |  |
| `G8_slip.jpg` | slip | delivery note ZX-DN-0412 for PO-2026-0999, line 1 ZX-100 x1 | standard phone sim |  |
| `G8_cargo.jpg` | cargo | ZX-100 crate 1/1 | standard phone sim |  |
| `I1.jpg` | scene | HT-AC300 S/N 4482Q9012, tag L4-CH04, placard L3-PR-01 | standard phone sim | CH-04 seen in L3-PR-01 (wrong room) -> expected HOLD |
| `I2.jpg` | scene | HT-AC250 S/N 4471K3307, tag L3-CH03, placard L3-PR-01 | standard phone sim | CH-03 in its room -> expected PROCEED |
| `I3.jpg` | scene | VP-UPS1200 S/N VU12-A0419, tag UPS03, placard L2-UPS-01 | standard phone sim | UPS-03 -> expected PROCEED |
| `I4.jpg` | scene | VP-UPS1200 S/N VU12-A0420, no tag line, placard L2-UPS-01 | standard phone sim | UPS-04, no tag line -> expected PROCEED |
| `I5.jpg` | plate | HT-AC250 S/N 4471K3307, tag L3-CH03, no placard | standard phone sim | plate only, no placard -> location unknown -> NEEDS_HUMAN_REVIEW |
| `I6.jpg` | scene | HT-AC250 S/N 4471K3307, tag L3-CH03, placard L3-PR-01 | specular_glare_over:serial | CH-03 in its own room, heavy specular glare over the serial digits -> NEEDS_HUMAN_REVIEW (identity unverifiable) |
| `I7.jpg` | scene | PM-45 S/N PM45-90031, tag P-12, placard L3-PR-01 | standard phone sim | auxiliary pump not in any record -> UNLISTED |
| `I8.jpg` | scene | HT-AC250 S/N 4471K3307, tag L3-CH03, placard L3-PR-01 | standard phone sim | CH-03 plate printed 480 V / 60 Hz -> HOLD (spec mismatch) |
| `I9.jpg` | scene | HT-AC250 S/N 4471K3307, tag L3-CH03, placard L3-PR-01, stencil APPROVAL TAG SUB-23-6400 R1 | standard phone sim | stencil APPROVAL TAG: SUB-23-6400 R1 (superseded) -> HOLD |
| `I10.jpg` | scene | VP-UPS1200 S/N VU12-B8812, no tag line, placard L2-UPS-01 | standard phone sim | UPS-05 VU12-B8812, no tag -> NEEDS_HUMAN_REVIEW (confusable twin, no FAT) |
| `I11.jpg` | scene | VP-SG4000 S/N VP4000-7731, tag L2-SWG2A, placard L2-EL-01 | standard phone sim | SWG-2A -> NEEDS_HUMAN_REVIEW (stale prerequisite evidence) |
| `I12.jpg` | scene | VP-SG4000 S/N VP4000-7732, tag L2-SWG2B, placard L2-EL-01 | standard phone sim | SWG-2B -> HOLD (T-214 in progress) |
| `I13.jpg` | scene | HT-AC300 S/N 4482Q9012, tag L4-CH04, placard L4-PR-02 | standard phone sim | CH-04 in its room but FAT CONDITIONAL_HOLD -> HOLD |
| `I14.jpg` | scene | HT-AC250 S/N 4471K3307, tag L3-CH03, placard L3-PR-01 | low_light:0.55, defocus_sigma:1.1 | dim light + 15 deg tilt + slight blur, still readable -> PROCEED |
| `I15.jpg` | scene | HT-AC250 S/N 4471K3307, tag L3-CH03, placard L3-PR-01 | specular_glare_mild:top_right_corner | mild glare blob away from the serial -> PROCEED |
