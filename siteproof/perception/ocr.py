"""OCR engines: RapidOCR (primary, always) + Tesseract via subprocess (secondary, optional).

Design (see docs/PERCEPTION.md):
  1. RapidOCR text *detection* on a downscaled copy of the full image -> quadrilateral boxes ("slots").
  2. Boxes on the same text row are merged (plates / labels) or kept as cells (slips).
  3. Full-image pass:  RapidOCR recognises each rectified slot from the original pixels; Tesseract runs once on the whole
     image (TSV) and its words are assigned to slots geometrically. Tesseract lines that hit no slot become new slots.
  4. Crop pass: every slot is rectified, upscaled to ~48 px text height and CLAHE-equalised; RapidOCR recognises each
     crop, Tesseract reads all crops in ONE call (crops stacked into a strip, words mapped back by y-range).
Each slot therefore carries four independent texts: rapidocr full/crop, tesseract full/crop.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field

import cv2
import numpy as np

_RAPID = None
_RAPID_LOCK = threading.Lock()


def get_rapid():
    """Lazy singleton RapidOCR instance (model load ~0.3 s, done once per process)."""
    global _RAPID
    if _RAPID is None:
        with _RAPID_LOCK:
            if _RAPID is None:
                from rapidocr_onnxruntime import RapidOCR
                # ONNX Runtime's default (all logical cores) thrashes on many-core CPUs: measured 4.0 s -> 0.9 s for
                # 21 line crops with 8 intra-op threads on the dev box (24 logical cores).
                n = int(os.environ.get("SITEPROOF_ORT_THREADS", min(8, os.cpu_count() or 4)))
                _RAPID = RapidOCR(intra_op_num_threads=n, inter_op_num_threads=1)
    return _RAPID


def tesseract_path() -> str | None:
    if os.environ.get("SITEPROOF_NO_TESSERACT"):
        return None
    p = shutil.which("tesseract")
    if p:
        return p
    for cand in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if os.path.exists(cand):
            return cand
    return None


def ocr_engines_available() -> list[str]:
    out = ["rapidocr"]
    if tesseract_path():
        out.append("tesseract")
    return out


# ------------------------------------------------------------------------------------------------ geometry
@dataclass
class Slot:
    quad: np.ndarray                 # 4x2 float32, original image coords (tl, tr, br, bl)
    texts: dict[str, str] = field(default_factory=dict)   # rapidocr_full, rapidocr_crop, tesseract_full, tesseract_crop
    confs: dict[str, float] = field(default_factory=dict)
    source: str = "rapidocr_det"

    @property
    def bbox(self) -> list[int]:
        x1, y1 = self.quad.min(0)
        x2, y2 = self.quad.max(0)
        return [int(x1), int(y1), int(x2), int(y2)]

    @property
    def height(self) -> float:
        return float((np.linalg.norm(self.quad[3] - self.quad[0]) + np.linalg.norm(self.quad[2] - self.quad[1])) / 2)

    @property
    def width(self) -> float:
        return float((np.linalg.norm(self.quad[1] - self.quad[0]) + np.linalg.norm(self.quad[2] - self.quad[3])) / 2)

    @property
    def center(self) -> np.ndarray:
        return self.quad.mean(0)

    def text(self, engine: str) -> str:
        """Engine view of this slot: crop text if non-empty, else full-image text."""
        c = self.texts.get(f"{engine}_crop", "").strip()
        return c if c else self.texts.get(f"{engine}_full", "").strip()

    def conf(self, engine: str) -> float:
        c = self.texts.get(f"{engine}_crop", "").strip()
        return self.confs.get(f"{engine}_crop" if c else f"{engine}_full", 0.0)


def order_quad(pts) -> np.ndarray:
    pts = np.asarray(pts, np.float32).reshape(-1, 2)
    rect = cv2.minAreaRect(pts)
    box = cv2.boxPoints(rect)
    # order: tl, tr, br, bl with text running left->right
    s = box.sum(1)
    d = np.diff(box, axis=1).ravel()
    tl, br = box[np.argmin(s)], box[np.argmax(s)]
    tr, bl = box[np.argmin(d)], box[np.argmax(d)]
    return np.array([tl, tr, br, bl], np.float32)


def angle_of(q: np.ndarray) -> float:
    v = q[1] - q[0]
    return float(np.degrees(np.arctan2(v[1], v[0])))


def rectify(img: np.ndarray, q: np.ndarray, pad_x=0.35, pad_y=0.18) -> np.ndarray:
    """Perspective-crop the quad (with padding relative to its height) into an axis-aligned patch."""
    h = max(4.0, float((np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2))
    w = max(4.0, float((np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2))
    ux = (q[1] - q[0]) / max(1e-6, np.linalg.norm(q[1] - q[0]))
    uy = (q[3] - q[0]) / max(1e-6, np.linalg.norm(q[3] - q[0]))
    px, py = pad_x * h, pad_y * h
    src = np.array([q[0] - ux * px - uy * py, q[1] + ux * px - uy * py, q[2] + ux * px + uy * py, q[3] - ux * px + uy * py],
                   np.float32)
    W, H = int(round(w + 2 * px)), int(round(h + 2 * py))
    dst = np.array([[0, 0], [W, 0], [W, H], [0, H]], np.float32)
    M = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def enhance_crop(patch: np.ndarray, target_h=48) -> np.ndarray:
    """Upscale to ~target_h text height + CLAHE; returns single-channel uint8, dark text on light."""
    g = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    s = float(np.clip(target_h * 1.36 / max(1, g.shape[0]), 1.0, 4.0))
    if s > 1.01:
        g = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(1, max(1, g.shape[1] // max(1, g.shape[0]))))
    g = clahe.apply(g)
    if np.median(g) < 100:   # light text on dark plate -> invert
        g = 255 - g
    return remove_border_rules(g)


def remove_border_rules(g: np.ndarray) -> np.ndarray:
    """Table ruling lines caught at the edge of a cell/line crop read as '|', 'I', '1', '4'... Whiten near-solid dark
    columns/rows in the outer 15% of the crop (a glyph never spans >80% of the padded crop height in one column)."""
    g = g.copy()
    h, w = g.shape
    thr = min(int(np.median(g)) - 40, 140)
    dark = g < thr
    bg = int(np.median(g))
    col_frac = dark.mean(0)
    for x in list(range(0, max(1, int(w * 0.15)))) + list(range(int(w * 0.85), w)):
        if col_frac[x] > 0.8:
            g[:, max(0, x - 1): x + 2] = bg
    row_frac = dark.mean(1)
    for y in list(range(0, max(1, int(h * 0.15)))) + list(range(int(h * 0.85), h)):
        if row_frac[y] > 0.8:
            g[max(0, y - 1): y + 2, :] = bg
    return g


# ------------------------------------------------------------------------------------------------ rapidocr
def rapid_detect(img: np.ndarray, max_side=1280) -> list[np.ndarray]:
    eng = get_rapid()
    h, w = img.shape[:2]
    s = min(1.0, max_side / max(h, w))
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
    res, _ = eng(small, use_det=True, use_cls=False, use_rec=False)
    out = []
    for q in res or []:
        q = np.asarray(q, np.float32).reshape(4, 2) / s
        out.append(q)
    return out


def rapid_rec(patches: list[np.ndarray]) -> list[tuple[str, float]]:
    eng = get_rapid()
    out = []
    for p in patches:
        if p is None or p.size == 0 or min(p.shape[:2]) < 4:
            out.append(("", 0.0))
            continue
        if p.ndim == 2:
            p = cv2.cvtColor(p, cv2.COLOR_GRAY2BGR)
        try:
            res, _ = eng(p, use_det=False, use_cls=False, use_rec=True)
        except Exception:
            res = None
        if res:
            txt, sc = res[0][0], float(res[0][1])
            out.append((str(txt), sc))
        else:
            out.append(("", 0.0))
    return out


# ------------------------------------------------------------------------------------------------ tesseract
@dataclass
class TWord:
    text: str
    conf: float
    box: tuple[int, int, int, int]   # x, y, w, h
    line_key: tuple


def _run_tesseract(gray: np.ndarray, psm: int, timeout=20) -> list[TWord]:
    exe = tesseract_path()
    if not exe:
        return []
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        cv2.imwrite(path, gray)
        r = subprocess.run([exe, path, "stdout", "--psm", str(psm), "-l", "eng", "tsv"], capture_output=True,
                           timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        txt = r.stdout.decode("utf-8", "replace")
    except Exception:
        return []
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    words = []
    for line in txt.splitlines()[1:]:
        p = line.split("\t")
        if len(p) < 12 or not p[11].strip():
            continue
        try:
            conf = float(p[10])
        except ValueError:
            continue
        if conf < 0:
            continue
        words.append(TWord(p[11].strip(), conf / 100.0, (int(p[6]), int(p[7]), int(p[8]), int(p[9])),
                           (int(p[2]), int(p[3]), int(p[4]))))
    return words


def tess_full(img: np.ndarray) -> list[TWord]:
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return _run_tesseract(g, psm=11)


def tess_strip(patches: list[np.ndarray], gap=28) -> list[tuple[str, float]]:
    """Read many line crops with ONE tesseract call: stack them vertically, then map words back by y-range."""
    if not patches or not tesseract_path():
        return [("", 0.0)] * len(patches)
    patches = [binarize(p) for p in patches]
    W = max(p.shape[1] for p in patches) + 2 * gap
    ranges, rows, y = [], [], gap
    for p in patches:
        canvas = np.full((p.shape[0] + gap, W), 255, np.uint8)
        canvas[: p.shape[0], gap: gap + p.shape[1]] = p
        rows.append(canvas)
        ranges.append((y, y + p.shape[0]))
        y += p.shape[0] + gap
    strip = np.vstack([np.full((gap, W), 255, np.uint8)] + rows)
    words = _run_tesseract(strip, psm=6, timeout=30)
    buckets: list[list[TWord]] = [[] for _ in patches]
    for wd in words:
        cy = wd.box[1] + wd.box[3] / 2
        for i, (a, b) in enumerate(ranges):
            if a - gap * 0.4 <= cy <= b + gap * 0.4:
                buckets[i].append(wd)
                break
    out = []
    for b in buckets:
        b.sort(key=lambda w: w.box[0])
        if not b:
            out.append(("", 0.0))
        else:
            out.append((join_words(b), float(np.mean([w.conf for w in b]))))
    return out


def binarize(g: np.ndarray) -> np.ndarray:
    """Otsu binarisation of a single-line crop -> black text on white (Tesseract page layout needs a clean background)."""
    b = cv2.GaussianBlur(g, (3, 3), 0)
    _, th = cv2.threshold(b, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if th.mean() < 127:
        th = 255 - th
    return th


def join_words(ws: list[TWord]) -> str:
    return " ".join(w.text for w in ws).strip()


# ------------------------------------------------------------------------------------------------ slots
def merge_rows(quads: list[np.ndarray], gap_factor=2.2) -> list[np.ndarray]:
    """Merge detection boxes that sit on the same text row and are close horizontally (rotation-aware)."""
    if not quads:
        return []
    ang = float(np.median([angle_of(order_quad(q)) for q in quads]))
    th = np.radians(-ang)
    R = np.array([[np.cos(th), -np.sin(th)], [np.sin(th), np.cos(th)]], np.float32)
    items = []
    for q in quads:
        r = q @ R.T
        items.append(dict(q=q, x1=r[:, 0].min(), x2=r[:, 0].max(), y1=r[:, 1].min(), y2=r[:, 1].max()))
    items.sort(key=lambda d: (d["y1"] + d["y2"]) / 2)
    used = [False] * len(items)
    merged = []
    for i, a in enumerate(items):
        if used[i]:
            continue
        group = [a]
        used[i] = True
        changed = True
        while changed:
            changed = False
            gx1 = min(g["x1"] for g in group); gx2 = max(g["x2"] for g in group)
            gy1 = min(g["y1"] for g in group); gy2 = max(g["y2"] for g in group)
            gh = gy2 - gy1
            for j, b in enumerate(items):
                if used[j]:
                    continue
                bh = b["y2"] - b["y1"]
                h = min(gh, bh)
                ov = min(gy2, b["y2"]) - max(gy1, b["y1"])
                if ov < 0.55 * h or max(gh, bh) > 1.6 * h:
                    continue
                gap = max(b["x1"] - gx2, gx1 - b["x2"])
                if gap <= gap_factor * h:
                    group.append(b)
                    used[j] = True
                    changed = True
        pts = np.vstack([g["q"] for g in group])
        merged.append(order_quad(pts) if len(group) > 1 else order_quad(group[0]["q"]))
    return merged


def point_in_quad(pt, q, pad=0.0) -> bool:
    c = q.mean(0)
    qq = c + (q - c) * (1 + pad)
    return cv2.pointPolygonTest(qq.reshape(-1, 1, 2).astype(np.float32), (float(pt[0]), float(pt[1])), False) >= 0


def build_slots(img: np.ndarray, merge=True, use_tesseract=True, return_words=False):
    """Full-image + crop passes for both engines. Returns slots and timing info (ms)."""
    import time
    t = {}
    t0 = time.perf_counter()
    quads = rapid_detect(img)
    t["rapid_det_ms"] = (time.perf_counter() - t0) * 1000
    quads = merge_rows(quads) if merge else [order_quad(q) for q in quads]
    slots = [Slot(q) for q in quads]

    # tesseract full pass
    twords: list[TWord] = []
    if use_tesseract and tesseract_path():
        t0 = time.perf_counter()
        twords = tess_full(img)
        t["tess_full_ms"] = (time.perf_counter() - t0) * 1000
    assigned = [False] * len(twords)
    for s in slots:
        mine = []
        for k, w in enumerate(twords):
            cx, cy = w.box[0] + w.box[2] / 2, w.box[1] + w.box[3] / 2
            if not assigned[k] and point_in_quad((cx, cy), s.quad, pad=0.08):
                mine.append(w)
                assigned[k] = True
        if mine:
            mine.sort(key=lambda w: w.box[0])
            s.texts["tesseract_full"] = join_words(mine)
            s.confs["tesseract_full"] = float(np.mean([w.conf for w in mine]))
    # tesseract lines that no rapid box covers become extra slots (rapid gets a second look in the crop pass)
    lines: dict[tuple, list[TWord]] = {}
    for k, w in enumerate(twords):
        if not assigned[k] and sum(ch.isalnum() for ch in w.text) >= 3 and w.conf > 0.6:
            lines.setdefault(w.line_key, []).append(w)
    for ws in lines.values():
        x1 = min(w.box[0] for w in ws); y1 = min(w.box[1] for w in ws)
        x2 = max(w.box[0] + w.box[2] for w in ws); y2 = max(w.box[1] + w.box[3] for w in ws)
        if (y2 - y1) < 8:
            continue
        q = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], np.float32)
        s = Slot(q, source="tesseract_det")
        ws.sort(key=lambda w: w.box[0])
        s.texts["tesseract_full"] = join_words(ws)
        s.confs["tesseract_full"] = float(np.mean([w.conf for w in ws]))
        slots.append(s)

    t.update(read_slots(img, slots, use_tesseract=use_tesseract))
    slots.sort(key=lambda s: (s.center[1], s.center[0]))
    if return_words:
        return slots, t, twords
    return slots, t


def assign_words(slot: Slot, twords: list[TWord]) -> None:
    """Tesseract full-image words whose centres fall inside the slot quad -> slot's tesseract_full text."""
    mine = [w for w in twords if point_in_quad((w.box[0] + w.box[2] / 2, w.box[1] + w.box[3] / 2), slot.quad)]
    if mine:
        mine.sort(key=lambda w: w.box[0])
        slot.texts["tesseract_full"] = join_words(mine)
        slot.confs["tesseract_full"] = float(np.mean([w.conf for w in mine]))


def read_slots(img: np.ndarray, slots: list[Slot], use_tesseract=True, cell=False) -> dict:
    """RapidOCR full-pass rec + crop pass (RapidOCR + one Tesseract strip call) for the given slots.
    cell=True: the quad is a whole table cell (no padding beyond it)."""
    import time
    t = {}
    if not slots:
        return t
    px, py = (0.0, 0.0) if cell else (0.12, 0.08)
    t0 = time.perf_counter()
    raw = [rectify(img, s.quad, pad_x=px, pad_y=py) for s in slots]
    for s, (txt, c) in zip(slots, rapid_rec(raw)):
        s.texts["rapidocr_full"], s.confs["rapidocr_full"] = txt, c
    t["rapid_full_rec_ms"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    crops = [enhance_crop(rectify(img, s.quad, *((0.0, 0.0) if cell else (0.35, 0.18)))) for s in slots]
    for s, (txt, c) in zip(slots, rapid_rec(crops)):
        s.texts["rapidocr_crop"], s.confs["rapidocr_crop"] = txt, c
    t["rapid_crop_rec_ms"] = (time.perf_counter() - t0) * 1000
    if use_tesseract and tesseract_path():
        t0 = time.perf_counter()
        for s, (txt, c) in zip(slots, tess_strip(crops)):
            s.texts["tesseract_crop"], s.confs["tesseract_crop"] = txt, c
        t["tess_crop_ms"] = (time.perf_counter() - t0) * 1000
    return t


def ocr_lines(slots: list[Slot]):
    """Flatten slots into contract OcrLine objects (one per engine view)."""
    from .types import OcrLine
    out = []
    for s in slots:
        for eng in ("rapidocr", "tesseract"):
            txt = s.text(eng)
            if txt:
                out.append(OcrLine(text=txt, conf=round(s.conf(eng), 3), bbox=s.bbox, engine=eng))
    return out


_WS = re.compile(r"\s+")
