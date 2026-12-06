# utellcore demo: voice-over script

Total video length about 4:20. About 2 words per second; the timings below are scene starts (mm:ss). Read each block while its scene is on screen. A slower pace is fine: stretch a scene by editing its duration in `scripts/make_demo_video.py` and re-running.

Add your voice: `uv run python scripts/make_demo_video.py --voice my_voice.wav` (music ducks under your voice), or mix it in any editor over `docs/media/utellcore_music_bed.mp3`.

## 0:00  title  (15s, 23 words)

utellcore is an MCP server for Amber, the construction assistant. Its promise is simple: when the site can't prove it, utellcore says so.

## 0:15  problem  (24s, 54 words)

Amber knows every purchase order and submittal, but it can't see the job site. A photo of a nameplate or a delivery slip is evidence nobody checks in time. A wrong go-ahead costs days of rework. A wrong 'not sure' costs one phone call. So we built an agent that prefers the phone call.

## 0:39  question  (15s, 30 words)

Our question: can an agent act on site photos and voice notes while never approving what it can't prove? Every check is pass, fail, or unknown, and unknown never passes.

## 0:54  how  (25s, 52 words)

Models only read. OCR, speech-to-text, QR and AprilTag anchors and a privacy guard turn a photo into values with a confidence. Then fixed rules compare those values with the project records, and they make the decision. Every citation is re-verified against the records. Amber reaches all of this through eight MCP tools.

## 1:19  hold  (21s, 47 words)

This is the Field Companion app. The photo shows chiller CH-04 in plant room L3-PR-01, but the records say it belongs in L4-PR-02. The verdict is HOLD, with the unit that is approved for this room, the owner of the decision, and a confidence of ninety-five percent.

## 1:40  review  (18s, 31 words)

When glare hides the serial number, utellcore doesn't guess. It says needs human review, and asks for the exact retake: tilt the phone, switch off the flash, frame only the nameplate.

## 1:58  gate  (19s, 40 words)

At the gate, a delivery slip is checked against the purchase order. The answer is: sign with footnotes. Line two is received but quarantined, and line three is not fully observed. Damage and carton counts stay human checklists, by design.

## 2:17  offline  (12s, 23 words)

No signal on site? The capture is queued on the phone and clearly marked as not checked. It syncs when the connection returns.

## 2:29  terminal  (19s, 42 words)

For Amber, everything goes through real MCP. This demo imports a project it has never seen, then runs the whole lifecycle: delivery, a voice note, an install check, an asset query, a handoff resolved by a named role, and an evidence pack.

## 2:48  result1  (18s, 30 words)

On sixty synthetic cases: sixty correct, every planted mismatch held, every unreadable case deferred, and zero unsafe proceeds. These are our own renders, so treat this as an upper bound.

## 3:06  result2  (22s, 45 words)

The honest test is thirty-four real public photos. Nothing was wrongly approved, but everything was deferred to a human, and only two of seven plates were identified. None of the five planted mismatches came back as HOLD. Safe, but not yet useful on real photos.

## 3:28  robust  (18s, 22 words)

In a sweep of eighty-eight degraded photos, heavier blur pushes the answer to human review, and none turned into an unsafe proceed.

## 3:46  discuss  (14s, 32 words)

Reading real photos is our open problem, and the vision reader has only been tested against a mock. The next step is a field pilot with the printed QR and AprilTag kit.

## 4:00  end  (20s, 35 words)

To sum up: models read, fixed rules decide, and every citation is verified. Zero unsafe proceeds across all our tests. The code, the data and the benchmark are in the repository on screen. Thank you.
