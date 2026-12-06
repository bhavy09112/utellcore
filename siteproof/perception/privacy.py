"""Privacy guard - runs FIRST on every image.

* Decoding through PIL and keeping only pixels drops EXIF/GPS metadata (exif_stripped=True); EXIF orientation is applied.
* OpenCV HOG people detector + Haar frontal-face cascade find persons/faces; those regions are blurred in the
  in-memory working copy. The original bytes are never written anywhere by this package.
Detectors are injectable for tests (`detect_persons` / `detect_faces` arguments).
"""
from __future__ import annotations

import io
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
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    s = min(1.0, 1000.0 / max(h, w))
    gs = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else g
    faces = _face().detectMultiScale(gs, scaleFactor=1.1, minNeighbors=7, minSize=(40, 40))
    return [(int(x / s), int(y / s), int((x + fw) / s), int((y + fh) / s)) for (x, y, fw, fh) in faces]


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
