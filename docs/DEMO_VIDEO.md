# Demo video plan (limit: 5 minutes, target 4:30)

Record the screen with voice-over. Everything shown is synthetic ("Project Helios", fictional vendors) and says so on screen.
Pitch deck: `docs/SiteProof_pitch.pptx` (10 slides; speaker notes carry the narration).

## Prep (5 minutes before recording)

1. `uv sync --extra dev --extra speech` (once), then `uv run python scripts/demo_amber_mcp.py` one time so models are cached. First run is slower (about 7 s on the gate call); later runs are about 2 s per call.
2. Open a terminal with a large font (18 pt+), dark theme, window about 120 columns wide.
3. Open the deck in slideshow mode. Keep the terminal on a second desktop or window.
4. Optional second take of step 3 with the field UI: `uv run python -m siteproof.webapp`, then http://127.0.0.1:8080.

## Shot list

| Time | On screen | Say (about) |
|---|---|---|
| 0:00 to 0:20 | Slide 1, then slide 2 | "On a site, the records say where equipment should be and the site shows where it is. Nobody reconciles them before the crane lifts. SiteProof is an MCP server Amber calls to do that, and to say clearly when it should not proceed." |
| 0:20 to 0:45 | Slide 3 | "Six tools: gate delivery check, pre-install check, voice site notes, an ignorance-aware query, and a human handoff queue. Four verdicts. Every check is pass, fail or unknown, and unknown never passes." |
| 0:45 to 1:05 | Slide 4 | "Models only read. RapidOCR, Tesseract and faster-whisper, all local. A deterministic engine makes every judgement, and a citation gate re-checks every source. Cost per run is zero." |
| 1:05 to 3:30 | Terminal: `uv run python scripts/demo_amber_mcp.py` (pause on each block, about 25 s each) | See below |
| 3:30 to 4:00 | Slide 7 | "60 labelled cases, 60 correct, no unsafe proceed on the 36 hold-or-abstain cases. On 34 real public photos everything defers, nothing is wrongly approved. 88 degraded photos: as quality drops, answers move to human review, never to a wrong PROCEED." |
| 4:00 to 4:25 | Slide 9 | "What we have not proven: these are our own renders, the Claude vision reader is untested live, damage and counting are not automated. The real-photo run identified only 2 of 7 plates, so those cases defer. With one OCR engine accuracy is 92.1% on the original 38 cases and the misses all abstain." |
| 4:25 to 4:40 | Slide 10 | "Three commands reproduce all of it. Repo and team are in the submission." |

### Terminal narration (the demo client prints six numbered blocks)

1. **Gate** ("signature with footnotes"): "Amber discovers eight tools over real MCP. At the gate, the slip says two vibration kits and one is physically present, so the clerk can sign with footnotes. The chiller is received but quarantined because its FAT is on hold. A shortage claim is drafted for a human to approve, with an honest replacement-time range."
2. **Voice note**: "A site walk voice note says CH-04 was moved to the Level 3 plant room. SiteProof transcribes it, links CH-04, and flags HOLD because the approved room is L4-PR-02. The spoken report is stored as reported, not observed."
3. **Pre-install photo**: "The crew photographs the nameplate. Identity, spec and submittal pass. FAT release, location and a stale prerequisite fail. HOLD, with the last responsible moment before the crane booking." Point at the citations: PDF page, drawing, photo box.
4. **Abstention**: "Glare covers the serial. It does not guess. It marks spec and FAT unknown and asks for one macro photo of the serial."
5. **Query**: "Asked where CH-04 is, it shows every fact with its age and grade, and lists what it does not know."
6. **Handoff**: "A superintendent resolves the handoff. The ledger is hash chained and verifies."

## Rules to keep in the video

- Say "synthetic" once clearly, early.
- Do not quote statistics from the research notes as facts; use only numbers from `eval/RESULTS.md` and `eval/ROBUSTNESS.md`.
- Do not claim live Claude vision results. The optional Claude reader is off by default and untested live.
- If a call is slow on first run, cut the pause in editing rather than speeding up the voice.
