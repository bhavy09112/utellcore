"""Quality gate: blur (variance of Laplacian), glare (near-saturated fraction), resolution, darkness. Never raises."""
from __future__ import annotations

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
