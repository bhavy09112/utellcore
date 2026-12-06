"""Held-out robustness sweep: degrade benchmark photos in ways the parsers were NOT tuned on and watch the failure DIRECTION.
Good behaviour = verdicts degrade toward NEEDS_HUMAN_REVIEW, never toward a wrong PROCEED.
`uv run python eval/robustness.py [--md eval/ROBUSTNESS.md]`"""
from __future__ import annotations
import argparse, io, os, sys, tempfile, random
from collections import Counter
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import numpy as np
from PIL import Image, ImageFilter, ImageEnhance
from siteproof.engine import Engine
from siteproof.store import Store

MEDIA = ROOT / "data" / "helios" / "media"
# image -> verdict it deserves when readable
TRUTH = {"I2": "PROCEED", "I3": "PROCEED", "I4": "PROCEED", "I14": "PROCEED", "I1": "HOLD", "I8": "HOLD", "I13": "HOLD", "I12": "HOLD"}

def jpeg(im, q):
    b = io.BytesIO(); im.save(b, "JPEG", quality=q); b.seek(0); return Image.open(b).convert("RGB")
def noise(im, s, seed):
    a = np.asarray(im).astype("float32"); r = np.random.default_rng(seed); return Image.fromarray(np.clip(a + r.normal(0, s, a.shape), 0, 255).astype("uint8"))
def occlude(im, seed):      # a random opaque bar (a finger / strap) across the frame
    r = random.Random(seed); w, h = im.size; x = r.randint(0, w // 2); y = r.randint(h // 3, 2 * h // 3)
    im = im.copy(); im.paste((40, 40, 40), (x, y, x + w // 3, y + h // 12)); return im
PERT = {
    "blur s=1.5": lambda im, s: im.filter(ImageFilter.GaussianBlur(1.5)),
    "blur s=3": lambda im, s: im.filter(ImageFilter.GaussianBlur(3)),
    "blur s=6": lambda im, s: im.filter(ImageFilter.GaussianBlur(6)),
    "dark x0.35": lambda im, s: ImageEnhance.Brightness(im).enhance(0.35),
    "overexposed x2.2": lambda im, s: ImageEnhance.Brightness(im).enhance(2.2),
    "rotate 12deg": lambda im, s: im.rotate(12, expand=True, fillcolor=(90, 90, 90)),
    "downscale x0.35": lambda im, s: im.resize((int(im.width * .35), int(im.height * .35))).resize(im.size),
    "jpeg q=12": lambda im, s: jpeg(im, 12),
    "noise sigma=25": lambda im, s: noise(im, 25, s),
    "occlusion bar": lambda im, s: occlude(im, s),
    "blur+dark+jpeg": lambda im, s: jpeg(ImageEnhance.Brightness(im.filter(ImageFilter.GaussianBlur(2.5))).enhance(0.5), 25),
}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--md"); a = ap.parse_args()
    store = Store(); rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        eng = Engine(store=store, db_path=str(Path(tmp) / "r.db"))
        for iid, truth in TRUTH.items():
            base = Image.open(MEDIA / f"{iid}.jpg").convert("RGB")
            for name, fn in PERT.items():
                p = Path(tmp) / f"{iid}_{name.replace(' ', '_').replace('=', '')}.jpg"
                fn(base, hash((iid, name)) % 1000).convert("RGB").save(p, quality=90)
                r = eng.check_install(str(p), device_id="DEV-SYN-04")
                rows.append((iid, truth, name, r.verdict, r.confidence.overall))
                print(f"{iid:<4}{name:<18}truth={truth:<8} got={r.verdict:<19} conf={r.confidence.overall:.2f}", flush=True)
    wrong_proceed = [r for r in rows if r[1] == "HOLD" and r[3] in ("PROCEED", "PROCEED_WITH_NOTES")]
    flipped_hold = [r for r in rows if r[1] == "PROCEED" and r[3] == "HOLD"]
    by = {}
    for iid, truth, name, v, c in rows: by.setdefault(name, Counter())[v] += 1
    out = ["# Held-out robustness sweep", "", f"{len(rows)} degraded photos ({len(TRUTH)} images x {len(PERT)} perturbations the parsers were not tuned on).", "",
           f"* **HOLD cases turned into PROCEED (unsafe): {len(wrong_proceed)}**", f"* clean cases that became a false HOLD (alarm): {len(flipped_hold)}",
           f"* verdict overall: {dict(Counter(r[3] for r in rows))}", "", "| perturbation | PROCEED | HOLD | NEEDS_HUMAN_REVIEW |", "|---|---|---|---|"]
    for k, c in by.items(): out.append(f"| {k} | {c['PROCEED']} | {c['HOLD']} | {c['NEEDS_HUMAN_REVIEW']} |")
    if wrong_proceed: out += ["", "## Unsafe flips"] + [f"- {r}" for r in wrong_proceed]
    if flipped_hold: out += ["", "## False HOLDs"] + [f"- {r}" for r in flipped_hold]
    print("\n" + "\n".join(out))
    if a.md: Path(a.md).write_text("\n".join(out) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
