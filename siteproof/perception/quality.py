"""Quality gate: blur (variance of Laplacian), glare (near-saturated fraction), resolution, darkness. Never raises.

Two layers live here:
* `assess` / `quality_factor` / `glare_near`: the original gate used by `pipeline.py` (unchanged behaviour).
* `assess_quality` / `pick_best_frame` / `QualityReport`: the richer report (glare BLOB location, named thresholds, boolean
  *_ok flags, reason codes BLUR / GLARE / LOW_RES / DARK / OVEREXPOSED). Observables only: nothing here decides compliance.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

import cv2
import numpy as np

from .types import Quality

BLUR_MIN = 5.0         # Laplacian variance of a 1000-px, sigma-1.2-denoised gray copy; below -> BLURRY
                       # (denoising first stops sensor noise from masking defocus; measured: sharp 31-75, I14 9.2, G6 1.8)
GLARE_MAX = 0.004      # fraction of pixels >= 250 in all channels; above -> GLARE
DARK_MEAN = 70.0       # mean gray; below -> DARK
MIN_SIDE = 480         # px; below -> LOW_RES


def assess(img: np.ndarray | None) -> Quality:
    if img is None or img.size == 0:
        return Quality(ok=False, flags=["LOW_RES"])
    h, w = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    s = 1000.0 / max(h, w)
    gs = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else g
    blur = float(cv2.Laplacian(cv2.GaussianBlur(gs, (0, 0), 1.2), cv2.CV_64F).var())
    sat = (img >= 250).all(axis=2) if img.ndim == 3 else (img >= 250)
    glare = float(sat.mean())
    bright = float(g.mean())
    flags = []
    if blur < BLUR_MIN:
        flags.append("BLURRY")
    if glare > GLARE_MAX:
        flags.append("GLARE")
    if min(h, w) < MIN_SIDE:
        flags.append("LOW_RES")
    if bright < DARK_MEAN:
        flags.append("DARK")
    ok = not ({"BLURRY", "LOW_RES"} & set(flags)) and not ("DARK" in flags and blur < 2 * BLUR_MIN)
    return Quality(ok=ok, blur=round(blur, 2), glare_frac=round(glare, 5), width=w, height=h, flags=flags,
                   brightness=round(bright, 1))


def quality_factor(q: Quality) -> float:
    f = 1.0
    if "BLURRY" in q.flags:
        f *= 0.5
    if "DARK" in q.flags:
        f *= 0.85
    if "LOW_RES" in q.flags:
        f *= 0.7
    if "GLARE" in q.flags:
        f *= 0.95
    return f


def glare_near(img: np.ndarray, bbox: list[int], extend_right: float = 3.0) -> float:
    """Saturated fraction inside the bbox extended to the right (where a value sits after its key)."""
    if img is None or not bbox:
        return 0.0
    x1, y1, x2, y2 = bbox
    h = max(1, y2 - y1)
    X2 = int(min(img.shape[1], x2 + extend_right * h))
    x1, y1, y2 = max(0, x1), max(0, y1), min(img.shape[0], y2)
    roi = img[y1:y2, x1:X2]
    if roi.size == 0:
        return 0.0
    return float((roi >= 250).all(axis=2).mean()) if roi.ndim == 3 else float((roi >= 250).mean())


# ---------------------------------------------------------------------------------------------------------------
# Rich report (calibration numbers: docs/PHYSICAL_KIT.md)
# ---------------------------------------------------------------------------------------------------------------
SAT_LEVEL = 250               # a pixel is "near-saturated" when all channels >= this
GLARE_FILL_MIN = 0.70         # a saturated component is a specular BLOB when it fills >= 70% of its bbox. White paper
                              # also saturates, but its component is full of text holes (measured fill 0.40-0.60);
                              # glare blobs are solid (measured 0.77-0.81).
GLARE_RING_MAX = 218.0        # ...and the ring around it (0.35 x blob diameter) must be darker than this mean gray: a glare
                              # blob sits on a darker surface with a halo (I6 ring 174, I15 205), a blown-out white-paper cell
                              # has a bright ring (G8 slip 230). Known limit: glare ON white paper is not separable this way.
GLARE_BLOB_MIN_FRAC = 0.002   # largest solid blob must cover >= 0.2% of the frame to count as glare (I6: 0.8%, I15: 1.6%)
OVEREXPOSED_MEAN = 225.0      # mean gray at or above -> OVEREXPOSED
OVEREXPOSED_SAT_FRAC = 0.25   # or this fraction of near-saturated pixels
GLARE_BLOB_MIN_PX = 30        # ignore components smaller than this many pixels on the 1000-px working copy

REASON_CODES = ("BLUR", "GLARE", "LOW_RES", "DARK", "OVEREXPOSED")
_LEGACY = {"BLUR": "BLURRY", "GLARE": "GLARE", "LOW_RES": "LOW_RES", "DARK": "DARK"}


@dataclass(frozen=True)
class QualityReport:
    width: int = 0
    height: int = 0
    blur_score: float = 0.0               # Laplacian variance (1000-px, sigma-1.2 denoised gray); higher = sharper
    saturated_ratio: float = 0.0          # fraction of near-saturated pixels (all channels >= SAT_LEVEL)
    glare_ratio: float = 0.0              # fraction of the frame covered by SOLID saturated blobs (specular glare)
    glare_bbox: list[int] | None = None   # [x1,y1,x2,y2] original pixels of the largest glare blob, else None
    brightness: float = 0.0               # mean gray 0..255
    blur_ok: bool = False
    glare_ok: bool = False
    resolution_ok: bool = False
    exposure_ok: bool = False
    reason_codes: list[str] = field(default_factory=list)   # subset of REASON_CODES
    # filled by pick_best_frame
    score: float | None = None
    why: str = ""

    @property
    def ok(self) -> bool:
        return self.blur_ok and self.resolution_ok and self.exposure_ok

    @property
    def all_ok(self) -> bool:
        return self.ok and self.glare_ok

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ok"], d["all_ok"] = self.ok, self.all_ok
        return d

    def to_legacy_quality(self) -> Quality:
        """Map onto the contract `Quality` model (BLUR -> BLURRY; OVEREXPOSED has no legacy flag)."""
        flags = [_LEGACY[c] for c in self.reason_codes if c in _LEGACY]
        return Quality(ok=self.ok, blur=round(self.blur_score, 2), glare_frac=round(self.saturated_ratio, 5),
                       width=self.width, height=self.height, flags=flags, brightness=round(self.brightness, 1))


def _glare_blob(img_small: np.ndarray, scale: float, gray_small: np.ndarray) -> tuple[float, list[int] | None]:
    """Largest solid saturated component -> (frame fraction of all solid blobs, bbox in original px)."""
    sat = ((img_small >= SAT_LEVEL).all(axis=2) if img_small.ndim == 3 else (img_small >= SAT_LEVEL)).astype(np.uint8)
    if not sat.any():
        return 0.0, None
    n, lab, st, _ = cv2.connectedComponentsWithStats(sat, connectivity=8)
    total, best, best_area = 0, None, 0
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < GLARE_BLOB_MIN_PX or a / float(max(1, w * h)) < GLARE_FILL_MIN:
            continue
        d = int(max(6, 0.35 * np.sqrt(4 * a / np.pi)))
        m = (lab[y:y + h, x:x + w] == i)
        pad = d + 1
        canvas = np.zeros((h + 2 * pad, w + 2 * pad), np.uint8)
        canvas[pad:pad + h, pad:pad + w] = m
        ring = cv2.dilate(canvas, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * d + 1, 2 * d + 1))) - canvas
        ys, xs = np.nonzero(ring)
        ys, xs = ys + y - pad, xs + x - pad
        ok = (ys >= 0) & (ys < gray_small.shape[0]) & (xs >= 0) & (xs < gray_small.shape[1])
        if not ok.any() or float(gray_small[ys[ok], xs[ok]].mean()) >= GLARE_RING_MAX:
            continue      # no surroundings (the whole frame is bright: OVEREXPOSED, not a blob) or a bright paper plateau
        total += a
        if a > best_area:
            best_area, best = a, [x, y, x + w, y + h]
    if best is None:
        return 0.0, None
    inv = 1.0 / scale
    return total / float(sat.size), [int(round(v * inv)) for v in best]


def assess_quality(image_bgr: np.ndarray | None) -> QualityReport:
    """Blur / glare / resolution / exposure report for one frame. Never raises; a bad frame reports LOW_RES and not-ok."""
    try:
        if image_bgr is None or not isinstance(image_bgr, np.ndarray) or image_bgr.size == 0:
            return QualityReport(reason_codes=["LOW_RES"])
        img = image_bgr if image_bgr.dtype == np.uint8 else np.clip(image_bgr, 0, 255).astype(np.uint8)
        if img.ndim == 3 and img.shape[2] == 4:
            img = img[:, :, :3]
        h, w = img.shape[:2]
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        s = min(1.0, 1000.0 / max(h, w))
        gs = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else g
        ims = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
        blur = float(cv2.Laplacian(cv2.GaussianBlur(gs, (0, 0), 1.2), cv2.CV_64F).var())
        sat_ratio = float(((img >= SAT_LEVEL).all(axis=2) if img.ndim == 3 else (img >= SAT_LEVEL)).mean())
        glare_ratio, bbox = _glare_blob(ims, s, gs)
        bright = float(g.mean())
        blur_ok = blur >= BLUR_MIN
        glare_ok = glare_ratio < GLARE_BLOB_MIN_FRAC
        res_ok = min(h, w) >= MIN_SIDE
        dark = bright < DARK_MEAN
        over = bright >= OVEREXPOSED_MEAN or sat_ratio > OVEREXPOSED_SAT_FRAC
        codes = []
        if not blur_ok:
            codes.append("BLUR")
        if not glare_ok:
            codes.append("GLARE")
        if not res_ok:
            codes.append("LOW_RES")
        if dark:
            codes.append("DARK")
        if over:
            codes.append("OVEREXPOSED")
        return QualityReport(width=w, height=h, blur_score=round(blur, 2), saturated_ratio=round(sat_ratio, 5),
                             glare_ratio=round(glare_ratio, 5), glare_bbox=bbox if not glare_ok else None,
                             brightness=round(bright, 1), blur_ok=blur_ok, glare_ok=glare_ok, resolution_ok=res_ok,
                             exposure_ok=not (dark or over), reason_codes=codes)
    except Exception:
        return QualityReport(reason_codes=["LOW_RES"])


_PENALTY = {"BLUR": 3.0, "LOW_RES": 3.0, "GLARE": 2.0, "DARK": 2.0, "OVEREXPOSED": 2.0}


def pick_best_frame(frames: list[np.ndarray]) -> tuple[int, list[QualityReport]]:
    """Choose the best frame of a burst: fewest/lightest reason codes first, then the sharpest, then the lowest glare.

    Returns (index, reports). Every report carries `score` (higher is better) and `why`; the winner's `why` explains the
    choice, the others say what ranked them lower. Empty burst -> (-1, []). Ties break to the earlier frame.
    """
    reports = [assess_quality(f) for f in frames]
    if not reports:
        return -1, []
    keyed = []
    for i, r in enumerate(reports):
        pen = sum(_PENALTY[c] for c in r.reason_codes)
        comp = float(np.log1p(r.blur_score)) - 40.0 * r.glare_ratio
        keyed.append((pen, -comp, i))
    order = sorted(keyed)
    best = order[0][2]
    out = []
    for i, r in enumerate(reports):
        pen, ncomp, _ = keyed[i]
        score = round(-pen + (-ncomp), 3)
        if i == best:
            others = [reports[j] for j in range(len(reports)) if j != i]
            if r.reason_codes:
                why = f"best of {len(reports)} but still flagged {','.join(r.reason_codes)}"
            elif others:
                why = (f"selected: sharpest (blur {r.blur_score}) with lowest glare ({r.glare_ratio:.4f}) among "
                       f"{len(reports)} frames; no quality flags")
            else:
                why = "only frame; no quality flags"
        else:
            bits = []
            if r.reason_codes:
                bits.append("flagged " + ",".join(r.reason_codes))
            b = reports[best]
            if r.blur_score < b.blur_score:
                bits.append(f"blur {r.blur_score} < {b.blur_score}")
            if r.glare_ratio > b.glare_ratio:
                bits.append(f"glare {r.glare_ratio:.4f} > {b.glare_ratio:.4f}")
            why = "not selected: " + ("; ".join(bits) if bits else "ranked below frame %d" % best)
        out.append(replace(r, score=score, why=why))
    return best, out
