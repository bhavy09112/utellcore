"""Privacy guard - runs FIRST on every image.

* Decoding through PIL and keeping only pixels drops EXIF/GPS metadata (exif_stripped=True); EXIF orientation is applied.
* A vendored Haar frontal-face cascade (numpy-evaluated; OpenCV 5.x has no stock Haar/HOG) finds faces; those regions are blurred in the
  in-memory working copy. The original bytes are never written anywhere by this package.
Detectors are injectable for tests (`detect_persons` / `detect_faces` arguments).

Extended guard (this file, lower half): `sanitize_image()` runs the local detector chain (YuNet if a model file is present,
else OpenCV Haar frontal+profile faces, else the vendored pure-numpy Haar evaluator), pixelates+blurs every region
irreversibly, re-encodes through Pillow with NO metadata (EXIF/GPS/ICC dropped) and returns the cleaned bytes plus a
`privacy_guard` dict {status, persons_detected, redaction_applied, exif_stripped, regions, detector}. It is a BEST-EFFORT
local guard: Haar cascades and HOG are weak, old detectors (frontal upright faces, decent light; misses small, rotated,
masked, partially hidden or dark faces; also fires on face-like textures). A CLEAN status means "nothing detected",
never "no person present". `detector` always says what actually ran, including "none" when no detector was available.

NOTE for OpenCV 5.x: the 5.x wheels no longer contain `cv2.CascadeClassifier`, `cv2.HOGDescriptor` or the cascade XML
files, so the original `haar_faces` / `hog_persons` silently returned nothing there. `haar_faces` now falls back to the
vendored cascade (siteproof/perception/models/, OpenCV's Intel-licensed Haar XML) evaluated in numpy. HOG people
detection has no fallback (its SVM weights ship only inside cv2<5).
"""
from __future__ import annotations

import glob
import io
import os
import pathlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageOps

from .types import Privacy

Box = tuple[int, int, int, int]  # x1, y1, x2, y2

_HOG = None
_FACE = None


def load_image(image) -> np.ndarray | None:
    """str/PathLike/bytes -> BGR uint8 (EXIF applied then discarded). Returns None if undecodable."""
    try:
        if isinstance(image, (bytes, bytearray, memoryview)):
            pil = Image.open(io.BytesIO(bytes(image)))
        else:
            pil = Image.open(str(image))
        pil = ImageOps.exif_transpose(pil).convert("RGB")
        return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR).copy()
    except Exception:
        return None


def _hog():
    global _HOG
    if _HOG is None:
        _HOG = cv2.HOGDescriptor()
        _HOG.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
    return _HOG


def _face():
    global _FACE
    if _FACE is None:
        _FACE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    return _FACE


def hog_persons(img: np.ndarray, min_weight: float = 1.0) -> list[Box]:
    h, w = img.shape[:2]
    s = min(1.0, 800.0 / max(h, w))
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
    rects, weights = _hog().detectMultiScale(small, winStride=(8, 8), padding=(8, 8), scale=1.05)
    out = []
    for (x, y, rw, rh), wt in zip(rects, np.ravel(weights) if len(rects) else []):
        if float(wt) >= min_weight:
            out.append((int(x / s), int(y / s), int((x + rw) / s), int((y + rh) / s)))
    return out


def haar_faces(img: np.ndarray) -> list[Box]:
    """Frontal Haar faces (min 40 px at a 1000-px copy, minNeighbors=7). Uses cv2.CascadeClassifier when this OpenCV has
    it (4.x); on OpenCV 5.x (class removed) falls back to the vendored cascade evaluated in numpy."""
    if hasattr(cv2, "CascadeClassifier") and os.path.exists(cv2.data.haarcascades + "haarcascade_frontalface_default.xml"):
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        h, w = g.shape
        s = min(1.0, 1000.0 / max(h, w))
        gs = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else g
        faces = _face().detectMultiScale(gs, scaleFactor=1.1, minNeighbors=7, minSize=(40, 40))
        return [(int(x / s), int(y / s), int((x + fw) / s), int((y + fh) / s)) for (x, y, fw, fh) in faces]
    if os.environ.get("SITEPROOF_NO_NP_HAAR") == "1":     # opt-out: the numpy fallback costs ~0.5 s per 1000-px image
        return []
    boxes, _ = _haar_boxes(img, profile=False, min_neighbors=7)
    return boxes


def redact(img: np.ndarray, boxes: list[Box]) -> np.ndarray:
    out = img.copy()
    H, W = out.shape[:2]
    for x1, y1, x2, y2 in boxes:
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(W, x2), min(H, y2)
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        roi = out[y1:y2, x1:x2]
        k = max(15, (min(x2 - x1, y2 - y1) // 3) | 1)
        small = cv2.resize(roi, (max(1, (x2 - x1) // 12), max(1, (y2 - y1) // 12)), interpolation=cv2.INTER_AREA)
        roi = cv2.resize(small, (x2 - x1, y2 - y1), interpolation=cv2.INTER_NEAREST)
        out[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), 0)
    return out


def guard(img: np.ndarray | None,
          detect_persons: Callable[[np.ndarray], list[Box]] | None = None,
          detect_faces: Callable[[np.ndarray], list[Box]] | None = None) -> tuple[np.ndarray | None, Privacy]:
    if img is None:
        return None, Privacy(persons=0, faces=0, redacted=False, exif_stripped=True, engine="none")
    dp = detect_persons or hog_persons
    df = detect_faces or haar_faces
    try:
        persons = dp(img)
    except Exception:
        persons = []
    try:
        faces = df(img)
    except Exception:
        faces = []
    boxes = list(persons) + list(faces)
    work = redact(img, boxes) if boxes else img
    eng = "opencv-hog+haar" if detect_persons is None and detect_faces is None else "custom"
    return work, Privacy(persons=len(persons), faces=len(faces), redacted=bool(boxes), exif_stripped=True, engine=eng)


# ===============================================================================================================
# Extended guard: local detector chain + irreversible redaction + EXIF stripping + privacy_guard dict
# ===============================================================================================================
MODELS_DIR = pathlib.Path(__file__).resolve().parent / "models"
FACE_REJECT_FRAC = 0.35     # one redaction region this large (share of the frame) -> REJECTED (photo of a person)
UNION_REJECT_FRAC = 0.50    # all redaction regions together this large -> REJECTED (redaction would destroy the photo)
FACE_MARGIN = 0.20          # faces are redacted with +20% each side (hair, ears, chin)
JPEG_QUALITY = 92


class _NpHaar:
    """Stump-based Haar cascade (OpenCV new-format XML) evaluated with numpy.

    Reproduces cv2.CascadeClassifier for stump cascades (frontalface_default, profileface). Verified against
    OpenCV 4.10 on raw candidates (minNeighbors=0): >97% of OpenCV's window set is reproduced, including its quirk of
    rejecting windows whose grey-level std is below 10. Not bit-exact (rounding), good enough for a privacy guard.
    """

    def __init__(self, path: str | os.PathLike):
        root = ET.parse(str(path)).getroot().find("cascade")
        self.w, self.h = int(root.find("width").text), int(root.find("height").text)
        feats = []
        for f in root.find("features"):
            rects = [[float(v) for v in r.text.split()] for r in f.find("rects")]
            while len(rects) < 3:
                rects.append([0, 0, 0, 0, 0.0])
            feats.append(rects)
        self.feats = np.asarray(feats, np.float64)
        self.stages = []
        for st in root.find("stages"):
            fi, th, l0, l1 = [], [], [], []
            for wk in st.find("weakClassifiers"):
                n = wk.find("internalNodes").text.split()
                if len(n) != 4:
                    raise ValueError("only stump cascades are supported")
                lv = wk.find("leafValues").text.split()
                fi.append(int(n[2])), th.append(float(n[3])), l0.append(float(lv[0])), l1.append(float(lv[1]))
            self.stages.append((float(st.find("stageThreshold").text), np.array(fi), np.array(th), np.array(l0),
                                np.array(l1)))

    def _scan(self, gray: np.ndarray, step: int) -> np.ndarray:
        H, W = gray.shape
        w, h = self.w, self.h
        if W < w or H < h:
            return np.zeros((0, 2), int)
        S, SQ = cv2.integral2(gray, sdepth=cv2.CV_32S, sqdepth=cv2.CV_64F)
        fS, fQ = S.astype(np.int64).ravel(), SQ.ravel()
        stride = W + 1
        ys, xs = np.mgrid[0:H - h + 1:step, 0:W - w + 1:step]
        ys, xs = ys.ravel(), xs.ravel()
        base0 = ys * stride + xs
        off = lambda x, y: y * stride + x  # noqa: E731
        tl, bl, tr, br = off(1, 1), off(1, h - 1), off(w - 1, 1), off(w - 1, h - 1)   # normalisation rect = window - 1px
        area = float((w - 2) * (h - 2))
        sm = fS[base0 + br] - fS[base0 + tr] - fS[base0 + bl] + fS[base0 + tl]
        sq = fQ[base0 + br] - fQ[base0 + tr] - fQ[base0 + bl] + fQ[base0 + tl]
        nf = area * sq - sm.astype(np.float64) ** 2
        nf = np.where(nf > 0, np.sqrt(np.maximum(nf, 0)), 1.0)
        alive = np.nonzero(nf >= 10.0 * area)[0]
        rx, ry, rw, rh, wt = (self.feats[:, :, k] for k in range(5))
        rx, ry, rw, rh = (a.astype(np.int64) for a in (rx, ry, rw, rh))
        OFF = np.stack([(ry + rh) * stride + rx + rw, ry * stride + rx + rw, (ry + rh) * stride + rx, ry * stride + rx], axis=2)
        for thr, fi, th, l0, l1 in self.stages:
            if alive.size == 0:
                break
            tot = np.zeros(alive.size)
            chunk = max(1, 2_000_000 // len(fi))
            for c0 in range(0, alive.size, chunk):
                al = alive[c0:c0 + chunk]
                bs = base0[al][:, None]
                val = np.zeros((al.size, len(fi)))
                for r in range(3):
                    wr = wt[fi, r]
                    if not wr.any():
                        continue
                    O = OFF[fi, r]
                    val += (fS[bs + O[None, :, 0]] - fS[bs + O[None, :, 1]] - fS[bs + O[None, :, 2]]
                            + fS[bs + O[None, :, 3]]) * wr[None, :]
                tot[c0:c0 + chunk] = np.where(val < th[None, :] * nf[al][:, None], l0[None, :], l1[None, :]).sum(1)
            alive = alive[tot >= thr]
        return np.stack([xs[alive], ys[alive]], 1)

    def detect_raw(self, gray: np.ndarray, scale_factor: float, min_size: int) -> list[tuple[int, int, int, int]]:
        H, W = gray.shape
        out, s = [], 1.0
        while self.w * s <= min(W, H) and self.h * s <= min(W, H):
            ww, hh = self.w * s, self.h * s
            if ww >= min_size:
                g = cv2.resize(gray, (int(round(W / s)), int(round(H / s))), interpolation=cv2.INTER_LINEAR)
                for x, y in self._scan(g, 2):
                    out.append((int(round(x * s)), int(round(y * s)), int(round(ww)), int(round(hh))))
            s *= scale_factor
        return out


def _group_rects(rects: list[tuple[int, int, int, int]], min_neighbors: int, eps: float = 0.2):
    """Cluster raw candidates like cv2.groupRectangles; keep clusters with more than `min_neighbors` members."""
    n = len(rects)
    if n == 0:
        return []
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        a = rects[i]
        for j in range(i + 1, n):
            b = rects[j]
            d = eps * (min(a[2], b[2]) + min(a[3], b[3])) * 0.5
            if (abs(a[0] - b[0]) <= d and abs(a[1] - b[1]) <= d and abs(a[0] + a[2] - b[0] - b[2]) <= d
                    and abs(a[1] + a[3] - b[1] - b[3]) <= d):
                parent[find(j)] = find(i)
    clusters: dict[int, list[int]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(i)
    kept = []
    for idx in clusters.values():
        if len(idx) > min_neighbors:
            r = np.mean([rects[i] for i in idx], axis=0)
            kept.append((r, len(idx)))
    out = []
    for i, (r1, c1) in enumerate(kept):   # drop a rect sitting inside a better-supported one
        inside = False
        for j, (r2, c2) in enumerate(kept):
            if i == j:
                continue
            dx, dy = r2[2] * 0.2, r2[3] * 0.2
            if (r1[0] >= r2[0] - dx and r1[1] >= r2[1] - dy and r1[0] + r1[2] <= r2[0] + r2[2] + dx
                    and r1[1] + r1[3] <= r2[1] + r2[3] + dy and (c2 > max(3, c1) or c1 < 3)):
                inside = True
                break
        if not inside:
            out.append(tuple(int(round(v)) for v in r1))
    return out


_NP_CASCADES: dict[str, "_NpHaar | None"] = {}
_CV_CASCADES: dict[str, "cv2.CascadeClassifier | None"] = {}


def _cascade_file(name: str) -> str | None:
    for d in (cv2.data.haarcascades if hasattr(cv2, "data") else "", str(MODELS_DIR)):
        f = os.path.join(d, name)
        if d and os.path.exists(f):
            return f
    return None


def _np_cascade(name: str) -> "_NpHaar | None":
    if name not in _NP_CASCADES:
        f = _cascade_file(name)
        try:
            _NP_CASCADES[name] = _NpHaar(f) if f else None
        except Exception:
            _NP_CASCADES[name] = None
    return _NP_CASCADES[name]


def _cv_cascade(name: str):
    if name not in _CV_CASCADES:
        f = _cascade_file(name)
        c = cv2.CascadeClassifier(f) if (f and hasattr(cv2, "CascadeClassifier")) else None
        _CV_CASCADES[name] = c if (c is not None and not c.empty()) else None
    return _CV_CASCADES[name]


def _haar_boxes(img: np.ndarray, profile: bool, min_neighbors: int = 5) -> tuple[list[Box], str]:
    """Frontal (+ profile, both facing directions) Haar faces -> ([(x1,y1,x2,y2)], detector name or '')."""
    g0 = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    H0, W0 = g0.shape
    boxes: list[Box] = []
    used: list[str] = []
    jobs = [("haarcascade_frontalface_default.xml", False, 640, 28)]
    if profile:
        jobs += [("haarcascade_profileface.xml", False, 480, 24), ("haarcascade_profileface.xml", True, 480, 24)]
    for name, flip, side, min_size in jobs:
        sc = min(1.0, side / max(H0, W0))
        g = cv2.resize(g0, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA) if sc < 1 else g0
        if flip:
            g = cv2.flip(g, 1)
        native = _cv_cascade(name)
        try:
            if native is not None:
                rects = [tuple(int(v) for v in r) for r in native.detectMultiScale(g, 1.1, min_neighbors, minSize=(min_size,) * 2)]
                tag = "opencv-haar"
            else:
                npc = _np_cascade(name)
                if npc is None:
                    continue
                rects = _group_rects(npc.detect_raw(g, 1.25, min_size), min_neighbors)
                tag = "numpy-haar"
        except Exception:
            continue
        label = f"{tag}-{'profile' if 'profile' in name else 'frontal'}"
        if label not in used:
            used.append(label)
        Wg = g.shape[1]
        for (x, y, w, h) in rects:
            if flip:
                x = Wg - x - w
            boxes.append((int(x / sc), int(y / sc), int((x + w) / sc), int((y + h) / sc)))
    return boxes, "+".join(used)


def _yunet_model() -> str | None:
    p = os.environ.get("SITEPROOF_YUNET_MODEL")
    if p and os.path.exists(p):
        return p
    hits = sorted(glob.glob(str(MODELS_DIR / "*yunet*.onnx")))
    return hits[0] if hits else None


_YUNET: dict[str, object] = {}


def _yunet_boxes(img: np.ndarray) -> list[Box] | None:
    """YuNet via cv2.FaceDetectorYN. None when unavailable (no model file / class). NOT exercised by the unit tests:
    the model could not be obtained offline on the dev box (see docs/PHYSICAL_KIT.md)."""
    model = _yunet_model()
    if model is None or not hasattr(cv2, "FaceDetectorYN"):
        return None
    try:
        h, w = img.shape[:2]
        sc = min(1.0, 960.0 / max(h, w))
        small = cv2.resize(img, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA) if sc < 1 else img
        det = _YUNET.get(model)
        if det is None:
            det = _YUNET[model] = cv2.FaceDetectorYN.create(model, "", (small.shape[1], small.shape[0]), 0.7, 0.3, 5000)
        det.setInputSize((small.shape[1], small.shape[0]))
        _, faces = det.detect(small)
        if faces is None:
            return []
        return [(int(f[0] / sc), int(f[1] / sc), int((f[0] + f[2]) / sc), int((f[1] + f[3]) / sc)) for f in faces]
    except Exception:
        return None


def available_detectors() -> list[str]:
    """What the extended guard can run on this install, e.g. ['numpy-haar-frontal', 'numpy-haar-profile']."""
    out = []
    if _yunet_model() and hasattr(cv2, "FaceDetectorYN"):
        out.append("yunet")
    for name, tag in (("haarcascade_frontalface_default.xml", "frontal"), ("haarcascade_profileface.xml", "profile")):
        if _cv_cascade(name) is not None:
            out.append(f"opencv-haar-{tag}")
        elif _np_cascade(name) is not None:
            out.append(f"numpy-haar-{tag}")
    if hasattr(cv2, "HOGDescriptor"):
        out.append("opencv-hog")
    return out


def detect_people(img: np.ndarray, profile: bool = True) -> tuple[list[tuple[Box, str]], str]:
    """Run the detector chain. -> ([(box, 'face'|'person')], detector name). Name is 'none' if nothing could run."""
    found: list[tuple[Box, str]] = []
    names: list[str] = []
    yn = _yunet_boxes(img)
    if yn is not None:
        found += [(b, "face") for b in yn]
        names.append("yunet")
    else:
        hb, hn = _haar_boxes(img, profile=profile)
        found += [(b, "face") for b in hb]
        if hn:
            names.append(hn)
    if hasattr(cv2, "HOGDescriptor"):
        try:
            found += [(b, "person") for b in hog_persons(img)]
            names.append("opencv-hog")
        except Exception:
            pass
    return found, ("+".join(names) if names else "none")


def _iou_or_contain(a: Box, b: Box) -> bool:
    ix1, iy1, ix2, iy2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return False
    aa, ab = (a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])
    return inter / float(aa + ab - inter) > 0.25 or inter / float(min(aa, ab)) > 0.7


def _merge_regions(boxes: list[Box]) -> list[Box]:
    regs = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        for i in range(len(regs)):
            for j in range(i + 1, len(regs)):
                if _iou_or_contain(tuple(regs[i]), tuple(regs[j])):
                    a, b = regs[i], regs[j]
                    regs[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    del regs[j]
                    changed = True
                    break
            if changed:
                break
    return [tuple(r) for r in regs]


def redact_irreversible(img: np.ndarray, boxes: list[Box]) -> np.ndarray:
    """Pixelate each box to at most ~6 cells across its short side, then Gaussian-blur. The detail is destroyed, not
    hidden: the output contains no more information about the region than a 6x6 colour grid."""
    out = img.copy()
    H, W = out.shape[:2]
    for x1, y1, x2, y2 in boxes:
        x1, y1, x2, y2 = max(0, int(x1)), max(0, int(y1)), min(W, int(x2)), min(H, int(y2))
        w, h = x2 - x1, y2 - y1
        if w < 2 or h < 2:
            continue
        cell = max(4, min(w, h) // 6)
        small = cv2.resize(out[y1:y2, x1:x2], (max(1, w // cell), max(1, h // cell)), interpolation=cv2.INTER_AREA)
        roi = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
        k = (cell | 1) + 2
        out[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), cell / 2.0)
    return out


def encode_clean(img_bgr: np.ndarray, fmt: str = "JPEG") -> bytes:
    """BGR pixels -> bytes via Pillow with NO metadata (no EXIF/GPS/ICC/XMP; orientation already applied)."""
    buf = io.BytesIO()
    pil = Image.fromarray(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB))
    if fmt.upper() == "PNG":
        pil.save(buf, "PNG")
    else:
        pil.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


@dataclass
class GuardResult:
    image: np.ndarray | None            # redacted BGR working copy (None when REJECTED: nothing is handed on)
    clean_bytes: bytes | None           # JPEG/PNG without metadata, redaction baked in (None when REJECTED)
    privacy_guard: dict                 # exactly the 6 keys documented in sanitize_image
    reject_reason: str | None = None
    faces: int = 0
    persons: int = 0
    extra: dict = field(default_factory=dict)

    def to_privacy(self) -> Privacy:
        """Contract `Privacy` model (SPEC.md) for the existing pipeline/engine."""
        pg = self.privacy_guard
        return Privacy(persons=self.persons, faces=self.faces, redacted=pg["redaction_applied"],
                       exif_stripped=pg["exif_stripped"], engine=pg["detector"])


def sanitize_image(image, *, profile: bool = True, fmt: str = "JPEG",
                   detector: Callable[[np.ndarray], list[tuple[Box, str]]] | None = None) -> GuardResult:
    """Privacy-guard one image (path / bytes / BGR ndarray). Never raises.

    privacy_guard = {"status": "CLEAN"|"REDACTED"|"REJECTED", "persons_detected": int, "redaction_applied": bool,
                     "exif_stripped": bool, "regions": [[x, y, w, h], ...], "detector": str}

    * CLEAN: nothing detected (NOT proof that nobody is in frame, see the module docstring on detector recall).
    * REDACTED: every detected region was pixelated+blurred in `image` / `clean_bytes`.
    * REJECTED: the photo cannot be made safe/useful by redaction (a redaction region covers >= FACE_REJECT_FRAC of the
      frame, or all regions together >= UNION_REJECT_FRAC, or the file is undecodable). `image`/`clean_bytes` are None.
    * clean_bytes is always re-encoded through Pillow without metadata, so EXIF/GPS are gone (exif_stripped=True).
    * `detector` names what actually ran ("none" if no detector was available, so the caller can tell).
    `detector=` injects a callable returning [(box_xyxy, 'face'|'person')] (tests).
    """
    def pg(status, regions, applied, det, n):
        return {"status": status, "persons_detected": int(n), "redaction_applied": bool(applied), "exif_stripped": True,
                "regions": [[int(x1), int(y1), int(x2 - x1), int(y2 - y1)] for x1, y1, x2, y2 in regions], "detector": det}
    try:
        img = image.copy() if isinstance(image, np.ndarray) else load_image(image)
        if img is None or img.ndim != 3 or img.size == 0:
            return GuardResult(None, None, pg("REJECTED", [], False, "none", 0), reject_reason="UNDECODABLE")
        H, W = img.shape[:2]
        if detector is not None:
            dets, det_name = detector(img), "custom"
        else:
            dets, det_name = detect_people(img, profile=profile)
        faces = [b for b, k in dets if k == "face"]
        persons = [b for b, k in dets if k == "person"]
        regions = []
        for (x1, y1, x2, y2), kind in dets:
            if kind == "face":
                mx, my = (x2 - x1) * FACE_MARGIN, (y2 - y1) * FACE_MARGIN
                x1, y1, x2, y2 = x1 - mx, y1 - my, x2 + mx, y2 + my
            regions.append((max(0, int(x1)), max(0, int(y1)), min(W, int(x2)), min(H, int(y2))))
        regions = _merge_regions(regions)
        if not regions:
            return GuardResult(img, encode_clean(img, fmt), pg("CLEAN", [], False, det_name, 0), faces=0, persons=0)
        frame = float(W * H)
        areas = [(x2 - x1) * (y2 - y1) / frame for x1, y1, x2, y2 in regions]
        mask = np.zeros((H, W), np.uint8)
        for x1, y1, x2, y2 in regions:
            mask[y1:y2, x1:x2] = 1
        union = float(mask.mean())
        if max(areas) >= FACE_REJECT_FRAC or union >= UNION_REJECT_FRAC:
            why = "PERSON_FILLS_FRAME" if max(areas) >= FACE_REJECT_FRAC else "REDACTION_COVERS_FRAME"
            return GuardResult(None, None, pg("REJECTED", regions, False, det_name, len(regions)), reject_reason=why,
                               faces=len(faces), persons=len(persons))
        red = redact_irreversible(img, regions)
        return GuardResult(red, encode_clean(red, fmt), pg("REDACTED", regions, True, det_name, len(regions)),
                           faces=len(faces), persons=len(persons))
    except Exception as e:  # defensive: fail closed, hand nothing on
        return GuardResult(None, None, pg("REJECTED", [], False, "none", 0), reject_reason=f"ERROR:{type(e).__name__}")
