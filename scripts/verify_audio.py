"""Transcribe every synthetic clip with faster-whisper and report word error rate vs the ground-truth script.
Run:  uv run python scripts/verify_audio.py [model]   (default base.en, cpu, int8)"""
from __future__ import annotations
import json, pathlib, re, sys, wave
import numpy as np
ROOT = pathlib.Path(__file__).resolve().parents[1]
AUDIO = ROOT / "data" / "helios" / "media" / "audio"
DIG = "zero one two three four five six seven eight nine".split()

def norm(t: str, join_letters: bool) -> list[str]:
    t = t.lower().replace("-", " ")
    t = re.sub(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", t)
    t = re.sub(r"\d", lambda m: " " + DIG[int(m.group())] + " ", t)
    t = re.sub(r"[^a-z ]", " ", t)
    toks = t.split()
    if not join_letters:
        return toks
    out, run = [], []
    for w in toks + [""]:
        if len(w) == 1 and w not in ("a",) or (len(w) == 1 and run):
            run.append(w)
        else:
            if run: out.append("".join(run)); run = []
            if w: out.append(w)
    return out

def wer(ref: list[str], hyp: list[str]) -> tuple[float, int]:
    d = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev, d[0] = d[0], i
        for j, h in enumerate(hyp, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r != h))
            prev, d[j] = d[j], cur
    return d[len(hyp)] / max(1, len(ref)), len(ref)

def main() -> None:
    from faster_whisper import WhisperModel
    name = sys.argv[1] if len(sys.argv) > 1 else "base.en"
    model = WhisperModel(name, device="cpu", compute_type="int8")
    man = json.loads((AUDIO / "audio_manifest.json").read_text(encoding="utf-8"))
    print(f"model={name}\n{'clip':6}{'WER_raw':>9}{'WER_norm':>10}  transcript")
    tot_e = tot_n = 0.0
    for e in man:
        if not e.get("audio"): continue
        with wave.open(str(AUDIO / e["file"]), "rb") as w:   # decode ourselves (avoids PyAV-version issues)
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        segs, _ = model.transcribe(pcm, language="en", beam_size=5)
        hyp = " ".join(s.text.strip() for s in segs)
        raw, _ = wer(norm(e["script"], False), norm(hyp, False))
        nrm, n = wer(norm(e["script"], True), norm(hyp, True))
        tot_e += nrm * n; tot_n += n
        e["whisper"] = {"model": name, "transcript": hyp, "wer_raw": round(raw, 3), "wer_norm": round(nrm, 3)}
        print(f"{e['file']:6}{raw:9.3f}{nrm:10.3f}  {hyp}")
    print(f"overall normalised WER = {tot_e / max(1, tot_n):.3f}")
    (AUDIO / "whisper_check.json").write_text(json.dumps({e["file"]: e.get("whisper") for e in man}, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()
