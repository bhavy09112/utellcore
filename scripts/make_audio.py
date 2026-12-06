"""Generate the SYNTHETIC site voice-note clips for Project Helios.

Voices are offline Microsoft SAPI5 text-to-speech voices driven through pyttsx3 (no real people, no recordings).
Output: data/helios/media/audio/V*.wav (16 kHz mono PCM16) + audio_manifest.json (ground-truth scripts + expected events).
A faint seeded site-noise bed is mixed in so the clips are not studio-clean (deterministic: seed stored per entry).
If no TTS engine is available the manifest is still written (transcript-only; entries get "audio": false).

Run:  uv run python scripts/make_audio.py [--no-noise]
"""
from __future__ import annotations
import argparse, json, pathlib, shutil, subprocess, sys, tempfile, wave
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "helios" / "media" / "audio"
SR = 16000

# script text is the ground truth transcript (digits spelled out as a person would say them to a phone)
CLIPS = [
    dict(file="V1.wav", device_id="DEV-SYN-01", role="site engineer (synthetic voice)", voice="zira", rate=170, seed=1101,
         script="Site walk, level one. We are moving chiller C H zero four up to level three today to clear the crane lane. "
                "It will be set in plant room three zero one tomorrow morning.",
         expected_events=[dict(type="RELOCATION", tag="CH-04", zone="L3-PR-01", when="tomorrow morning", reason="clear the crane lane")]),
    dict(file="V2.wav", device_id="DEV-SYN-02", role="gate receiving clerk (synthetic voice)", voice="david", rate=170, seed=1102,
         script="Gate one call. The breaker lug kits on purchase order zero eight two one, line two, are delayed until Thursday. "
                "Switchgear S W G two A may be affected.",
         expected_events=[dict(type="DELAY", po="PO-2026-0821", line=2, sku="VP-LUG-KIT-4", until="Thursday", zone="GATE-1", affects=["SWG-2A"])]),
    dict(file="V3.wav", device_id="DEV-SYN-03", role="electrical supervisor (synthetic voice)", voice="david", rate=165, seed=1103,
         script="Hold switchgear S W G two A. Do not set it until revised drawing E two zero one arrives.",
         expected_events=[dict(type="INSTALL_HOLD", tag="SWG-2A", zone="L2-EL-01", drawing="E-201", until="revised drawing E-201 arrives")]),
    dict(file="V4.wav", device_id="DEV-SYN-04", role="rigging foreman (synthetic voice)", voice="zira", rate=175, seed=1104,
         script="Move that unit over to the other bay before lunch.",
         expected_events=[], abstain=True,
         note="No resolvable referent for 'that unit' or 'the other bay': the engine must abstain, not guess."),
    dict(file="V5.wav", device_id="DEV-SYN-05", role="gate receiving clerk (synthetic voice)", voice="zira", rate=170, seed=1105,
         script="Crate for UPS zero three has a crushed corner at gate one. Photos to follow.",
         expected_events=[dict(type="DAMAGE_REPORT", tag="UPS-03", serial="VU12-A0419", zone="GATE-1", damage="crushed corner", photos="to follow")]),
    # Milestone 3: moisture-sensitive switchgear reported moved to an OPEN yard (YARD-C1, covered=false)
    dict(file="V6.wav", device_id="DEV-SYN-06", role="yard foreman (synthetic voice)", voice="david", rate=165, seed=1106,
         script="Site walk note. Switchgear S W G two A was moved to yard C one this morning to free up the staging bay.",
         expected_events=[dict(type="RELOCATION", tag="SWG-2A", zone="YARD-C1", conflict="indoor_dry storage class in an uncovered zone")]),
]


def _voice_ids(engine) -> dict[str, str]:
    out = {}
    for v in engine.getProperty("voices"):
        n = v.name.lower()
        for key in ("zira", "david"):
            if key in n:
                out[key] = v.id
    return out


def _tts_all(tmp: pathlib.Path) -> dict[str, pathlib.Path]:
    import pyttsx3
    eng = pyttsx3.init()
    ids = _voice_ids(eng)
    if not ids:
        raise RuntimeError("no SAPI voices found")
    made = {}
    for c in CLIPS:
        p = tmp / (pathlib.Path(c["file"]).stem + "_raw.wav")
        eng.setProperty("voice", ids.get(c["voice"], next(iter(ids.values()))))
        eng.setProperty("rate", c["rate"])
        eng.save_to_file(c["script"], str(p))
        made[c["file"]] = p
    eng.runAndWait()
    eng.stop()
    return made


def _to_16k_mono(src: pathlib.Path, dst: pathlib.Path) -> None:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not on PATH")
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(src), "-ar", str(SR), "-ac", "1", "-sample_fmt", "s16", str(dst)], check=True)


def _add_noise(path: pathlib.Path, seed: int, snr_db: float = 28.0) -> None:
    """Mix a faint seeded low-passed noise bed (site ambience) into a 16 kHz mono PCM16 wav."""
    with wave.open(str(path), "rb") as w:
        n, sr = w.getnframes(), w.getframerate()
        x = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float64)
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(len(x))
    k = np.ones(8) / 8                      # crude low-pass so it sounds like rumble/hiss, not digital static
    noise = np.convolve(noise, k, mode="same")
    p_sig = np.mean(x ** 2) + 1e-9
    noise *= np.sqrt(p_sig / (10 ** (snr_db / 10)) / (np.mean(noise ** 2) + 1e-12))
    y = np.clip(x + noise, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(y.tobytes())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-noise", action="store_true")
    ap.add_argument("--only", help="comma-separated clip files to (re)generate, e.g. V6.wav; other clips and manifest entries are kept as they are")
    args = ap.parse_args()
    global CLIPS
    keep = []
    if args.only:
        want = set(args.only.split(","))
        mpath = OUT / "audio_manifest.json"
        old = json.loads(mpath.read_text(encoding="utf-8")) if mpath.is_file() else []
        keep = [e for e in old if e["file"] not in want]
        CLIPS = [c for c in CLIPS if c["file"] in want]
    OUT.mkdir(parents=True, exist_ok=True)
    have_audio = True
    engine_name = "pyttsx3/SAPI5 (offline Microsoft desktop voices)"
    try:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="siteproof_tts_"))
        raw = _tts_all(tmp)
    except Exception as e:                  # TTS impossible -> transcript-only, documented
        print("TTS unavailable, writing transcript-only manifest:", e, file=sys.stderr)
        have_audio, raw, engine_name = False, {}, "none (transcript-only)"
    manifest = list(keep)
    for c in CLIPS:
        entry = {k: c[k] for k in ("file", "script", "device_id", "role", "expected_events")}
        for k in ("abstain", "note"):
            if k in c:
                entry[k] = c[k]
        entry["seed"] = c["seed"]
        entry["synthetic"] = True
        entry["tts"] = {"engine": engine_name, "voice": c["voice"], "rate": c["rate"]}
        entry["audio"] = False
        if have_audio and raw.get(c["file"]) and raw[c["file"]].exists() and raw[c["file"]].stat().st_size > 1000:
            dst = OUT / c["file"]
            _to_16k_mono(raw[c["file"]], dst)
            if not args.no_noise:
                _add_noise(dst, c["seed"])
                entry["tts"]["noise_snr_db"] = 28.0
            with wave.open(str(dst), "rb") as w:
                entry["duration_s"] = round(w.getnframes() / w.getframerate(), 2)
                entry["sample_rate"], entry["channels"] = w.getframerate(), w.getnchannels()
            entry["audio"] = True
        manifest.append(entry)
    (OUT / "audio_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote", [e["file"] for e in manifest if e["audio"]], "manifest ->", OUT / "audio_manifest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
