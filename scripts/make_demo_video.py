"""Build the utellcore demo video from repo assets: designed-deck slide PNGs, real Field Companion screenshots and the real demo transcript.

    uv run python scripts/make_demo_video.py                       # silent narration track: music bed only
    uv run python scripts/make_demo_video.py --voice my_voice.wav  # mixes your voice-over on top and ducks the music under it

Outputs (docs/media/): utellcore_demo.mp4, utellcore_music_bed.mp3, and docs/VOICEOVER_SCRIPT.md (timed narration).
The music is synthesized here (numpy) so there is no third-party audio and no licence to attribute.
Needs: ffmpeg on PATH (or FFMPEG env var), numpy, Pillow. Windows fonts (Cambria, Calibri, Consolas) are used when present.
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "docs" / "media"
W, H, FPS, XF = 1920, 1080, 30, 0.7
INK, YEL, PAPER = (18, 26, 38), (255, 194, 14), (246, 243, 236)
RED, GREEN, AMBER, SLATE, BLUE = (185, 28, 28), (23, 127, 64), (245, 158, 11), (51, 80, 107), (29, 78, 216)
FONTS = Path("C:/Windows/Fonts")

# (id, kind, source, duration seconds, narration)
SCENES = [
    ("title", "slide", 1, 15, "utellcore is an MCP server for Amber, the construction assistant. Its promise is simple: when the site can't prove it, utellcore says so."),
    ("problem", "slide", 2, 24, "Amber knows every purchase order and submittal, but it can't see the job site. A photo of a nameplate or a delivery slip is evidence nobody checks in time. A wrong go-ahead costs days of rework. A wrong 'not sure' costs one phone call. So we built an agent that prefers the phone call."),
    ("question", "slide", 3, 15, "Our question: can an agent act on site photos and voice notes while never approving what it can't prove? Every check is pass, fail, or unknown, and unknown never passes."),
    ("how", "slide", 4, 25, "Models only read. OCR, speech-to-text, QR and AprilTag anchors and a privacy guard turn a photo into values with a confidence. Then fixed rules compare those values with the project records, and they make the decision. Every citation is re-verified against the records. Amber reaches all of this through eight MCP tools."),
    ("hold", "phone", "pwa-02-hold-wrong-room.png", 21, "This is the Field Companion app. The photo shows chiller CH-04 in plant room L3-PR-01, but the records say it belongs in L4-PR-02. The verdict is HOLD, with the unit that is approved for this room, the owner of the decision, and a confidence of ninety-five percent."),
    ("review", "phone", "pwa-03-needs-review-guided-retake.png", 18, "When glare hides the serial number, utellcore doesn't guess. It says needs human review, and asks for the exact retake: tilt the phone, switch off the flash, frame only the nameplate."),
    ("gate", "phone", "pwa-04-gate-proceed-with-notes.png", 19, "At the gate, a delivery slip is checked against the purchase order. The answer is: sign with footnotes. Line two is received but quarantined, and line three is not fully observed. Damage and carton counts stay human checklists, by design."),
    ("offline", "phone", "pwa-05-offline-queued.png", 12, "No signal on site? The capture is queued on the phone and clearly marked as not checked. It syncs when the connection returns."),
    ("terminal", "terminal", "demo_transcript.txt", 19, "For Amber, everything goes through real MCP. This demo imports a project it has never seen, then runs the whole lifecycle: delivery, a voice note, an install check, an asset query, a handoff resolved by a named role, and an evidence pack."),
    ("result1", "slide", 5, 18, "On sixty synthetic cases: sixty correct, every planted mismatch held, every unreadable case deferred, and zero unsafe proceeds. These are our own renders, so treat this as an upper bound."),
    ("result2", "slide", 6, 22, "The honest test is thirty-four real public photos. Nothing was wrongly approved, but everything was deferred to a human, and only two of seven plates were identified. None of the five planted mismatches came back as HOLD. Safe, but not yet useful on real photos."),
    ("robust", "slide", 7, 18, "In a sweep of eighty-eight degraded photos, heavier blur pushes the answer to human review, and none turned into an unsafe proceed."),
    ("discuss", "slide", 8, 14, "Reading real photos is our open problem, and the vision reader has only been tested against a mock. The next step is a field pilot with the printed QR and AprilTag kit."),
    ("end", "slide", 9, 20, "To sum up: models read, fixed rules decide, and every citation is verified. Zero unsafe proceeds across all our tests. The code, the data and the benchmark are in the repository on screen. Thank you."),
]

PHONE_COPY = {
    "hold": ("HOLD", RED, "Wrong room. Stop before the lift.",
             "CH-04 sits in L3-PR-01 but is approved for L4-PR-02, grid D4. The app names the unit that is approved for this room, and who owns the decision.",
             ["Owner: MEP_SUPERINTENDENT", "Confidence 95%", "Handoff HO-0001"]),
    "review": ("NEEDS HUMAN REVIEW", AMBER, "Unreadable? It asks for the exact retake, not a guess.",
               "Glare on the serial number: tilt the phone about 15 degrees down, switch off the flash and frame only the nameplate.",
               ["Confidence 76%", "Handoff HO-0002", "Missing proof stays UNKNOWN"]),
    "gate": ("PROCEED WITH NOTES", GREEN, "Delivery slip vs purchase order, with footnotes.",
             "Sign with footnotes on PO-2026-0814: line 2 is received and quarantined; line 3 is not fully observed.",
             ["Damage: human checklist", "Carton counts: human checklist", "No computer-vision counting"]),
    "offline": ("QUEUED, NOT CHECKED", SLATE, "No signal on site? It never pretends it checked.",
                "The capture is saved on the phone, marked as not checked, and syncs automatically when the connection returns.",
                ["Offline queue", "Auto-sync", "Synthetic device ID only"]),
}


def font(name: str, size: int):
    p = FONTS / name
    return ImageFont.truetype(str(p), size) if p.exists() else ImageFont.load_default()


def wrap(draw, text, fnt, width):
    out, line = [], ""
    for w in text.split():
        t = (line + " " + w).strip()
        if draw.textlength(t, font=fnt) <= width:
            line = t
        else:
            out.append(line)
            line = w
    return out + ([line] if line else [])


def dot_grid(d, x, y, cols, rows, gap, color, r=4):
    for i in range(cols):
        for j in range(rows):
            d.ellipse([x + i * gap - r, y + j * gap - r, x + i * gap + r, y + j * gap + r], fill=color)


def phone_scene(key: str, shot: str, out: Path):
    kicker, kcol, head, body, chips = PHONE_COPY[key]
    im = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(im)
    dot_grid(d, 70, 930, 14, 5, 30, (42, 55, 72))
    d.ellipse([60, 130, 800, 870], fill=YEL) if False else None
    d.ellipse([130, 170, 830, 870], fill=YEL)
    shot_im = Image.open(MEDIA / shot).convert("RGB")
    ph = 980
    ih = ph - 32
    iw = int(ih * shot_im.width / shot_im.height)
    pw = iw + 32
    px, py = 480 - pw // 2, (H - ph) // 2
    d.rounded_rectangle([px + 10, py + 14, px + pw + 10, py + ph + 14], 52, fill=(8, 12, 18))  # shadow
    d.rounded_rectangle([px, py, px + pw, py + ph], 52, fill=(11, 15, 22), outline=(58, 70, 86), width=4)
    im.paste(shot_im.resize((iw, ih), Image.LANCZOS), (px + 16, py + 16))
    # right-hand copy
    x0, wmax = 980, 840
    kf = font("calibrib.ttf", 34)
    kw = int(d.textlength(kicker, font=kf)) + 56
    d.rounded_rectangle([x0, 170, x0 + kw, 226], 28, fill=kcol)
    d.text((x0 + 28, 176), kicker, font=kf, fill=INK if kcol in (AMBER, YEL) else (255, 255, 255))
    hf, bf, cf = font("cambriab.ttf", 66), font("calibri.ttf", 38), font("calibrib.ttf", 30)
    y = 270
    for ln in wrap(d, head, hf, wmax):
        d.text((x0, y), ln, font=hf, fill=(255, 255, 255))
        y += 80
    y += 20
    for ln in wrap(d, body, bf, wmax):
        d.text((x0, y), ln, font=bf, fill=(213, 217, 222))
        y += 52
    y += 36
    cx = x0
    for c in chips:
        cw = int(d.textlength(c, font=cf)) + 44
        if cx + cw > x0 + wmax:
            cx, y = x0, y + 70
        d.rounded_rectangle([cx, y, cx + cw, y + 54], 27, fill=(30, 42, 58), outline=YEL, width=2)
        d.text((cx + 22, y + 9), c, font=cf, fill=YEL)
        cx += cw + 16
    d.text((980, 1010), "utellcore Field Companion  |  synthetic Project Helios data", font=font("calibri.ttf", 26), fill=(120, 132, 148))
    im.save(out)


def terminal_scene(out: Path):
    lines = (MEDIA / "demo_transcript.txt").read_text(encoding="utf-8", errors="replace").splitlines()
    i0 = next(i for i, l in enumerate(lines) if l.startswith("step") and "tool" in l)
    rows = [l for l in lines[i0:i0 + 11]]
    total = next((l for l in lines if l.startswith("TOTAL")), "")
    if "estimated" in total:
        total = total.split(" (")[0] + ", " + total[total.index("estimated"):].split(",")[0]
    rows = [r[:112] for r in rows if r.strip() and not set(r.replace(" ", "")) <= set("-")] + ["", total[:112]]
    im = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(im)
    dot_grid(d, 1400, 40, 16, 2, 30, (42, 55, 72))
    d.text((80, 70), "One unbroken MCP lifecycle, on a project it has never seen", font=font("cambriab.ttf", 56), fill=(255, 255, 255))
    d.text((80, 150), "scripts/demo_amber_mcp.py: real MCP over stdio, schema-checked, every citation verified", font=font("calibri.ttf", 32), fill=(213, 217, 222))
    d.rounded_rectangle([80, 230, 1840, 990], 24, fill=(13, 17, 23), outline=(48, 54, 61), width=3)
    for k, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse([112 + k * 38, 262, 134 + k * 38, 284], fill=c)
    mono = font("consola.ttf", 25)
    y = 320
    for r in rows:
        col = (201, 209, 217)
        if r.startswith("step"):
            col = YEL
        elif r.startswith("TOTAL"):
            col = (126, 231, 135)
        elif " HOLD " in r:
            col = (255, 140, 140)
        elif " PROCEED " in r:
            col = (126, 231, 135)
        d.text((112, y), r, font=mono, fill=col)
        y += 42
    im.save(out)


def synth_music(seconds: float, out: Path):
    sr = 44100
    n = int((seconds + 2) * sr)
    L, R = np.zeros(n), np.zeros(n)
    bpm = 78
    beat = 60 / bpm
    bar = beat * 4
    midi = lambda m: 440.0 * 2 ** ((m - 69) / 12)
    prog = [([45, 52, 57, 60, 64], 33), ([41, 48, 53, 57, 60], 29), ([48, 55, 60, 64, 67], 36), ([43, 50, 55, 59, 62], 31)]  # Am F C G
    nbars = int(seconds / bar) + 2
    rng = np.random.default_rng(7)
    for b in range(nbars):
        notes, bass = prog[b % 4]
        t0 = b * bar
        dur = bar + 1.6
        t = np.arange(int(dur * sr)) / sr
        env = np.minimum(t / 1.1, 1) * np.clip((dur - t) / 1.6, 0, 1)
        pad = np.zeros_like(t)
        for k, m in enumerate(notes):
            f = midi(m)
            pad += (np.sin(2 * np.pi * f * t) + 0.6 * np.sin(2 * np.pi * f * 1.004 * t) + 0.25 * np.sin(2 * np.pi * 2 * f * t)) * 0.035
        pad *= env
        sub = np.sin(2 * np.pi * midi(bass) * t) * 0.09 * np.minimum(t / 0.4, 1) * np.clip((dur - t) / 1.2, 0, 1)
        i0 = int(t0 * sr)
        if i0 >= n:
            break
        seg = slice(i0, min(n, i0 + len(t)))
        m = seg.stop - seg.start
        L[seg] += (pad + sub)[:m] * 1.0
        R[seg] += (pad * 0.96 + sub)[:m]
        # arpeggio plucks, eighth notes
        pattern = [0, 2, 3, 2, 1, 3, 4, 3]
        for s, idx in enumerate(pattern):
            ts = t0 + s * beat / 2
            f = midi(notes[idx] + 12)
            tt = np.arange(int(0.9 * sr)) / sr
            pl = np.sin(2 * np.pi * f * tt) * np.exp(-tt * 5.5) * 0.05 + np.sin(2 * np.pi * 2 * f * tt) * np.exp(-tt * 9) * 0.012
            j = int(ts * sr)
            if j >= n:
                continue
            e = min(n, j + len(tt))
            pan = 0.35 + 0.3 * ((s % 2))
            L[j:e] += pl[: e - j] * (1 - pan)
            R[j:e] += pl[: e - j] * pan
    # feedback delay for width (block-vectorised), then a gentle one-pole low-pass
    for ch, dl in ((L, int(0.375 * sr)), (R, int(0.5 * sr))):
        for i in range(dl, n, dl):
            ch[i:i + dl] += ch[i - dl:i][: len(ch[i:i + dl])] * 0.28

    def lp(x, a=0.18):
        k = a * (1 - a) ** np.arange(80)  # truncated one-pole impulse response
        return np.convolve(x, k)[: len(x)]

    L, R = lp(L), lp(R)
    peak = max(np.abs(L).max(), np.abs(R).max(), 1e-6)
    L, R = L / peak * 0.25, R / peak * 0.25  # quiet bed: sits under a spoken voice-over
    total = int(seconds * sr)
    fade_in, fade_out = int(2.5 * sr), int(5 * sr)
    g = np.ones(n)
    g[:fade_in] = np.linspace(0, 1, fade_in)
    g[total - fade_out:total] = np.linspace(1, 0, fade_out)
    g[total:] = 0
    stereo = np.stack([L * g, R * g], axis=1)[:total]
    pcm = (stereo * 32767).astype("<i2")
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("ffmpeg failed:\n" + r.stderr[-1500:])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--voice", help="your recorded voice-over (wav/mp3/m4a); mixed on top of the music, which ducks under it")
    ap.add_argument("--out", default=str(MEDIA / "utellcore_demo.mp4"))
    ap.add_argument("--keep", action="store_true", help="keep the temp folder")
    ap.add_argument("--reuse", action="store_true", help="reuse already rendered scene clips and video track in the temp folder")
    a = ap.parse_args()
    ff = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if not ff:
        raise SystemExit("ffmpeg not found (put it on PATH or set FFMPEG)")
    tmp = ROOT / "state" / "video_tmp"
    if not a.reuse:
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    stills = []
    for sid, kind, src, dur, _ in SCENES:
        p = tmp / f"{sid}.png"
        if kind == "slide":
            Image.open(MEDIA / "slides" / f"Slide{src}.PNG").convert("RGB").resize((W, H), Image.LANCZOS).save(p)
        elif kind == "phone":
            phone_scene(sid, src, p)
        else:
            terminal_scene(p)
        stills.append(p)

    clips = []
    for i, ((sid, _, _, dur, _), still) in enumerate(zip(SCENES, stills)):
        c = tmp / f"{sid}.mp4"
        clips.append(c)
        if a.reuse and c.exists():
            continue
        d = dur + XF  # overlap is consumed by the cross-fade
        z = "1+0.045*t/%f" % d if i % 2 == 0 else "1.045-0.045*t/%f" % d
        vf = f"scale=w='trunc({W}*({z})/2)*2':h=-2:eval=frame,crop={W}:{H},fps={FPS},format=yuv420p"
        run([ff, "-y", "-loop", "1", "-t", f"{d:.3f}", "-i", str(still), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-an", str(c)])

    # cross-fade chain
    cmd = [ff, "-y"]
    for c in clips:
        cmd += ["-i", str(c)]
    parts, last = [], "[0:v]"
    for k in range(1, len(clips)):
        off = sum(sc[3] for sc in SCENES[:k])  # each clip carries XF extra seconds that the fade consumes
        tr = "fadeblack" if k == len(clips) - 1 else "fade"
        outl = f"[v{k}]"
        parts.append(f"{last}[{k}:v]xfade=transition={tr}:duration={XF}:offset={off:.3f}{outl}")
        last = outl
    total = sum(sc[3] for sc in SCENES) + XF
    vid = tmp / "video_only.mp4"
    cmd += ["-filter_complex", ";".join(parts), "-map", last, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(vid)]
    if not (a.reuse and vid.exists()):
        run(cmd)

    music = tmp / "music_bed.wav"
    synth_music(total + 1.0, music)
    run([ff, "-y", "-i", str(music), "-b:a", "160k", str(MEDIA / "utellcore_music_bed.mp3")])

    out = Path(a.out)
    if a.voice:
        fc = ("[1:a]aformat=sample_rates=44100:channel_layouts=stereo,apad,asplit=2[v1][v2];"
              "[2:a]aformat=sample_rates=44100:channel_layouts=stereo[m];[m][v1]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=600[duck];"
              "[duck][v2]amix=inputs=2:duration=first:weights=1 1.4:normalize=0[aout]")
        run([ff, "-y", "-i", str(vid), "-i", a.voice, "-i", str(music), "-filter_complex", fc, "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", str(out)])
    else:
        run([ff, "-y", "-i", str(vid), "-i", str(music), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out)])

    # timed voice-over script
    t = 0.0
    lines = ["# utellcore demo: voice-over script", "",
             f"Total video length about {int(total // 60)}:{int(total % 60):02d}. About 2 words per second; the timings below are scene starts (mm:ss). "
             "Read each block while its scene is on screen. A slower pace is fine: stretch a scene by editing its duration in `scripts/make_demo_video.py` and re-running.", "",
             "Add your voice: `uv run python scripts/make_demo_video.py --voice my_voice.wav` (music ducks under your voice), or mix it in any editor over `docs/media/utellcore_music_bed.mp3`.", ""]
    for sid, kind, src, dur, narr in SCENES:
        lines += [f"## {int(t // 60)}:{int(t % 60):02d}  {sid}  ({dur}s, {len(narr.split())} words)", "", narr, ""]
        t += dur
    (ROOT / "docs" / "VOICEOVER_SCRIPT.md").write_text("\n".join(lines), encoding="utf-8")
    if not a.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB), approx {total:.1f}s; music utellcore_music_bed.mp3; script docs/VOICEOVER_SCRIPT.md")


if __name__ == "__main__":
    main()
