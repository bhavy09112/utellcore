"""Physical anchors: local decoding of QR codes and AprilTags (OpenCV only, no network, no new dependencies).

Perception is READ-ONLY. This module only reports what is visible, with a confidence. It never decides whether a
zone or tag is acceptable, and a failed decode is an explicit "not found" (empty anchor list), never a guess.

What the physical kit prints (see docs/PHYSICAL_KIT.md):
    * Zone placards:  QR with payload ``ZONE:<zone id>`` + one corner AprilTag (36h11).
    * Gate tags:      QR with payload ``TAG:SP-xxxx`` + one AprilTag (36h11).

Strict payload grammar: ``(ZONE|TAG):[A-Z0-9][A-Z0-9-]{1,30}`` (full match, no trailing newline allowed, no
upper-casing, no trimming). Anything else that decodes is reported as an UNRECOGNIZED anchor (``recognized=False``)
and never contributes to ``observed_zone`` / ``physical_tag_id``. An AprilTag id that is not in
``APRILTAG_REGISTRY`` is likewise unrecognized (it carries no payload).

Detectors used (all from the installed opencv-python-headless): ``cv2.QRCodeDetector``,
``cv2.QRCodeDetectorAruco`` (when present) and ``cv2.aruco`` with ``DICT_APRILTAG_36h11`` (587 ids, min Hamming
distance 11, so random clutter almost never validates). pyzbar was deliberately not added (needs the zbar DLL on
Windows). Hard images get a multi-pass retry: native scale, 2x upscale, 0.5x, 1.5x with CLAHE, 3x with unsharp mask.

Confidence is a readability heuristic, not a calibrated probability: QR payloads carry Reed-Solomon checks and
AprilTags a Hamming code, so a decoded payload is almost always right; what varies is how close to the limit the
decode was (anchor size in pixels, and how many independent detector/scale passes agree).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

# ---------------------------------------------------------------------------------------------------------------
# Grammar and registry
# ---------------------------------------------------------------------------------------------------------------
PAYLOAD_RE = re.compile(r"(ZONE|TAG):[A-Z0-9][A-Z0-9-]{1,30}")  # used with fullmatch (never `$`, which allows "\n")

APRILTAG_FAMILY = "DICT_APRILTAG_36h11"

#: AprilTag 36h11 id -> payload. Ids are printed by scripts/generate_physical_kit.py and documented in
#: docs/PHYSICAL_KIT.md. Zone placards use ids 0-9; gate tags SP-0001..SP-0099 use ids 100-198 (id = 99 + n).
APRILTAG_REGISTRY: dict[int, str] = {
    0: "ZONE:L3-PR-01",
    1: "ZONE:L4-PR-02",
    2: "ZONE:YARD-B2",
    3: "ZONE:GATE-NORTH",
    **{99 + n: f"TAG:SP-{n:04d}" for n in range(1, 100)},
}


def apriltag_id_for(payload: str) -> int | None:
    """Reverse lookup used by the kit generator."""
    for k, v in APRILTAG_REGISTRY.items():
        if v == payload:
            return k
    return None


# ---------------------------------------------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Anchor:
    kind: str                      # 'QR' | 'APRILTAG'
    payload: str | None            # grammar-valid payload (QR text or registry payload); None if unrecognized
    corners: list[list[float]]     # 4x2, original-image pixels, order TL,TR,BR,BL relative to the code itself
    confidence: float              # 0..1 readability heuristic (see module docstring)
    bbox: list[int]                # [x1, y1, x2, y2] axis-aligned, original-image pixels
    recognized: bool = True        # False -> decoded but not accepted (bad grammar / unknown AprilTag id)
    raw: str | None = None         # QR text as decoded (sanitised, truncated) or 'apriltag:<id>'
    apriltag_id: int | None = None
    reason: str | None = None      # why unrecognized: PAYLOAD_GRAMMAR | UNKNOWN_APRILTAG_ID
    support: int = 1               # number of independent (detector, scale) hits merged into this anchor
    side_px: float = 0.0           # mean side length of the quad in original pixels

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AnchorResult:
    anchors: list[Anchor] = field(default_factory=list)
    observed_zone: str | None = None        # e.g. 'L3-PR-01' (None on conflict or when no ZONE anchor decoded)
    physical_tag_id: str | None = None      # e.g. 'SP-0042'
    conflict: bool = False                  # two different ZONE anchors (or two different TAG anchors) in one frame
    conflict_detail: list[str] = field(default_factory=list)
    zone_candidates: list[str] = field(default_factory=list)
    tag_candidates: list[str] = field(default_factory=list)
    zone_support: int = 0                   # number of recognized anchors that agree on observed_zone
    undecoded_qr: int = 0                   # QR-like patterns located but not decodable (too small/blurred)
    passes_run: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return any(a.recognized for a in self.anchors)

    @property
    def unrecognized(self) -> list[Anchor]:
        return [a for a in self.anchors if not a.recognized]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["found"] = self.found
        return d


# ---------------------------------------------------------------------------------------------------------------
# Detection plumbing
# ---------------------------------------------------------------------------------------------------------------
_MAX_WORK_SIDE = 3000   # never run detectors on frames larger than this (phone photos get downsized once)
_ARUCO = None
_QR = None
_QR_ARUCO = None


def _aruco_detector():
    global _ARUCO
    if _ARUCO is None:
        d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, APRILTAG_FAMILY))
        p = cv2.aruco.DetectorParameters()
        p.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        p.adaptiveThreshWinSizeMax = 53
        p.adaptiveThreshWinSizeStep = 6
        p.minMarkerPerimeterRate = 0.02
        p.errorCorrectionRate = 0.6
        _ARUCO = cv2.aruco.ArucoDetector(d, p)
    return _ARUCO


def _qr_detectors():
    global _QR, _QR_ARUCO
    if _QR is None:
        _QR = cv2.QRCodeDetector()
        _QR_ARUCO = cv2.QRCodeDetectorAruco() if hasattr(cv2, "QRCodeDetectorAruco") else None
    return _QR, _QR_ARUCO


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def _variant(gray: np.ndarray, how: str) -> np.ndarray:
    if how == "clahe":
        return cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)
    if how == "sharp":
        blur = cv2.GaussianBlur(gray, (0, 0), 2.0)
        return cv2.addWeighted(gray, 2.2, blur, -1.2, 0)
    return gray


def _sanitize(s: str, n: int = 120) -> str:
    return "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in s)[:n]


def _side_px(c: np.ndarray) -> float:
    return float(np.mean([np.linalg.norm(c[i] - c[(i + 1) % 4]) for i in range(4)]))


def _qr_hits(gray: np.ndarray) -> tuple[list[tuple[str, np.ndarray, str]], int]:
    """-> ([(decoded text, 4x2 corners in `gray` px, source)], number of located-but-undecoded codes)."""
    hits: list[tuple[str, np.ndarray, str]] = []
    undecoded = 0
    qr, qra = _qr_detectors()
    for name, det in (("qr", qr), ("qr_aruco", qra)):
        if det is None:
            continue
        try:
            ok, infos, pts, _ = det.detectAndDecodeMulti(gray)
        except cv2.error:
            continue
        if pts is None:
            continue
        pts = np.asarray(pts, dtype=np.float32).reshape(-1, 4, 2)
        infos = list(infos) if infos is not None and not isinstance(infos, str) else []
        for i, p in enumerate(pts):
            txt = infos[i] if i < len(infos) else ""
            if txt:
                hits.append((txt, p, name))
            else:
                undecoded += 1
    if not hits:  # single-code path occasionally succeeds where the multi path does not
        try:
            txt, p, _ = qr.detectAndDecode(gray)
            if txt and p is not None:
                hits.append((txt, np.asarray(p, dtype=np.float32).reshape(4, 2), "qr_single"))
        except cv2.error:
            pass
    return hits, undecoded


def _tag_hits(gray: np.ndarray) -> list[tuple[int, np.ndarray]]:
    try:
        corners, ids, _ = _aruco_detector().detectMarkers(gray)
    except cv2.error:
        return []
    if ids is None:
        return []
    return [(int(i), np.asarray(c, dtype=np.float32).reshape(4, 2)) for i, c in zip(ids.ravel(), corners)]


def _plans(work_max: int) -> list[tuple[float, str]]:
    """(scale, preprocessing). Scales that would push the frame past _MAX_WORK_SIDE are dropped."""
    plans = [(1.0, "raw"), (2.0, "raw"), (0.5, "raw"), (1.5, "clahe"), (3.0, "sharp"), (1.0, "sharp")]
    return [(s, v) for s, v in plans if s <= 1.0 or work_max * s <= _MAX_WORK_SIDE]


def _merge(hits: list[dict]) -> list[Anchor]:
    """Merge hits of the same (kind, raw) whose centres are close; average corners; build Anchors."""
    groups: list[list[dict]] = []
    for h in hits:
        c = h["corners"].mean(axis=0)
        for g in groups:
            g0 = g[0]
            if g0["kind"] == h["kind"] and g0["raw"] == h["raw"] and \
                    np.linalg.norm(g0["corners"].mean(axis=0) - c) < 0.6 * max(h["side"], g0["side"]):
                g.append(h)
                break
        else:
            groups.append([h])
    anchors: list[Anchor] = []
    for g in groups:
        corners = np.mean([h["corners"] for h in g], axis=0)
        side = float(np.mean([h["side"] for h in g]))
        n_pass = len({(h["scale"], h["variant"], h["source"]) for h in g})
        base = 0.90 if g[0]["kind"] == "QR" else 0.85
        size_f = 0.70 if side < 40 else 0.85 if side < 80 else 1.0
        conf = min(0.99, base * size_f + 0.03 * min(3, n_pass - 1))
        x1, y1 = corners.min(axis=0)
        x2, y2 = corners.max(axis=0)
        raw = g[0]["raw"]
        if g[0]["kind"] == "QR":
            ok = PAYLOAD_RE.fullmatch(raw) is not None
            payload, reason, tid = (raw if ok else None), (None if ok else "PAYLOAD_GRAMMAR"), None
            raw_out = _sanitize(raw)
        else:
            tid = int(raw)
            payload = APRILTAG_REGISTRY.get(tid)
            ok, reason = payload is not None, (None if payload is not None else "UNKNOWN_APRILTAG_ID")
            raw_out = f"apriltag:{tid}"
        anchors.append(Anchor(kind=g[0]["kind"], payload=payload,
                              corners=[[round(float(x), 2), round(float(y), 2)] for x, y in corners],
                              confidence=round(conf if ok else min(conf, 0.5), 3),
                              bbox=[int(np.floor(x1)), int(np.floor(y1)), int(np.ceil(x2)), int(np.ceil(y2))],
                              recognized=ok, raw=raw_out, apriltag_id=tid, reason=reason, support=len(g),
                              side_px=round(side, 1)))
    anchors.sort(key=lambda a: (a.bbox[1], a.bbox[0]))
    return anchors


def decode_anchors(image_bgr: np.ndarray | None, *, thorough: bool = False, quick: bool = False) -> AnchorResult:
    """Decode every QR / AprilTag in a BGR (or gray) frame. Never raises; undecodable input -> empty result.

    The first two passes (native, 2x) always run; later passes (0.5x, 1.5x+CLAHE, 3x+unsharp, native+unsharp) run only
    while nothing has been decoded, or always when ``thorough=True``.
    ``quick=True`` (engine intake, latency budget): only the native pass, plus the 2x pass when a QR-like pattern was
    located but not decoded. Frames without any code then cost ~0.1 s instead of ~1 s.
    """
    res = AnchorResult()
    if image_bgr is None or not isinstance(image_bgr, np.ndarray) or image_bgr.size == 0 or image_bgr.ndim not in (2, 3):
        res.notes.append("NO_IMAGE")
        return res
    try:
        gray0 = _to_gray(image_bgr)
        if gray0.dtype != np.uint8:
            gray0 = cv2.normalize(gray0, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        h0, w0 = gray0.shape[:2]
        f0 = min(1.0, _MAX_WORK_SIDE / max(h0, w0))
        gray = cv2.resize(gray0, None, fx=f0, fy=f0, interpolation=cv2.INTER_AREA) if f0 < 1 else gray0
        work_max = max(gray.shape[:2])
        hits: list[dict] = []
        undecoded = 0
        for k, (scale, how) in enumerate(_plans(work_max)):
            if k >= 2 and not thorough and any(h for h in hits):
                break
            if quick and (k >= 2 or (k == 1 and (hits or not undecoded))):
                break
            g = gray if scale == 1.0 else cv2.resize(
                gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
            g = _variant(g, how)
            res.passes_run += 1
            inv = 1.0 / (scale * f0)
            q, u = _qr_hits(g)
            undecoded = max(undecoded, u) if not hits else undecoded
            for txt, p, src in q:
                c = p * inv
                hits.append(dict(kind="QR", raw=txt, corners=c, side=_side_px(c), scale=scale, variant=how, source=src))
            for tid, p in _tag_hits(g):
                c = p * inv
                hits.append(dict(kind="APRILTAG", raw=str(tid), corners=c, side=_side_px(c), scale=scale, variant=how,
                                 source="apriltag"))
        res.anchors = _merge(hits)
        # Located-but-undecodable codes only count if no decoded QR was found anywhere (otherwise they are the same code
        # seen at a worse scale).
        res.undecoded_qr = 0 if any(a.kind == "QR" for a in res.anchors) else undecoded
    except Exception as e:  # defensive: perception must never raise on a bad frame
        res.anchors = []
        res.notes.append(f"DECODE_ERROR:{type(e).__name__}")
        return res

    zones = sorted({a.payload.split(":", 1)[1] for a in res.anchors if a.recognized and a.payload.startswith("ZONE:")})
    tags = sorted({a.payload.split(":", 1)[1] for a in res.anchors if a.recognized and a.payload.startswith("TAG:")})
    res.zone_candidates, res.tag_candidates = zones, tags
    if len(zones) > 1:
        res.conflict = True
        res.conflict_detail.append("CONFLICTING_ZONES:" + ",".join(zones))
    if len(tags) > 1:
        res.conflict = True
        res.conflict_detail.append("CONFLICTING_TAGS:" + ",".join(tags))
    if len(zones) == 1:
        res.observed_zone = zones[0]
        res.zone_support = sum(1 for a in res.anchors if a.recognized and a.payload == f"ZONE:{zones[0]}")
    if len(tags) == 1:
        res.physical_tag_id = tags[0]
    if res.unrecognized:
        res.notes.append("UNRECOGNIZED_ANCHOR")
    if res.undecoded_qr:
        res.notes.append("QR_LOCATED_BUT_UNREADABLE")
    return res


# ---------------------------------------------------------------------------------------------------------------
# Rectification
# ---------------------------------------------------------------------------------------------------------------
def deskew_by_anchor(image: np.ndarray, anchor: Anchor | np.ndarray | list, out_size: int | tuple[int, int] = 512,
                     context: float = 0.0) -> np.ndarray:
    """Perspective-rectify the plane containing an anchor using its 4 corners.

    ``context`` extends the rectified region outward by that fraction of the anchor size on every side (same plane),
    e.g. ``context=1.0`` returns the anchor plus one anchor-width of surroundings, handy for reading the human text
    printed beside a code. ``out_size`` is the side (int) or (w, h) of the output. Raises ValueError on bad corners.
    """
    corners = np.asarray(anchor.corners if isinstance(anchor, Anchor) else anchor, dtype=np.float32).reshape(4, 2)
    w, h = (out_size, out_size) if isinstance(out_size, int) else (int(out_size[0]), int(out_size[1]))
    if w < 4 or h < 4 or not np.isfinite(corners).all():
        raise ValueError("bad out_size or corners")
    m = max(0.0, float(context))
    mx, my = w * m / (1 + 2 * m), h * m / (1 + 2 * m)
    dst = np.array([[mx, my], [w - 1 - mx, my], [w - 1 - mx, h - 1 - my], [mx, h - 1 - my]], dtype=np.float32)
    H = cv2.getPerspectiveTransform(corners, dst)
    return cv2.warpPerspective(image, H, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


@dataclass
class DeskewResult:
    image: np.ndarray               # rectified document, or the ORIGINAL image when applied is False
    applied: bool
    quad: list[list[float]] | None  # 4x2 corners TL,TR,BR,BL in original pixels (None when not applied)
    reason: str                     # 'OK' or why the fallback was used
    area_fraction: float = 0.0


def _order_quad(pts: np.ndarray) -> np.ndarray:
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def deskew_document(image: np.ndarray | None, min_area_frac: float = 0.25) -> DeskewResult:
    """Rectify a photographed sheet (packing slip, label) via the largest convex quadrilateral contour.

    Safe fallback: if no convincing quadrilateral is found (area < ``min_area_frac`` of the frame, or it is the
    whole frame (>97%), or its aspect ratio is implausible) the original image is returned with ``applied=False``. This only
    changes geometry; it never alters or invents content.
    """
    if image is None or not isinstance(image, np.ndarray) or image.size == 0:
        return DeskewResult(image=image, applied=False, quad=None, reason="NO_IMAGE")
    try:
        H0, W0 = image.shape[:2]
        s = min(1.0, 900.0 / max(H0, W0))
        small = cv2.resize(image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else image
        g = cv2.GaussianBlur(_to_gray(small), (5, 5), 0)
        area_img = float(g.shape[0] * g.shape[1])
        cands: list[tuple[float, np.ndarray]] = []
        filled = False
        masks = []
        edges = cv2.Canny(g, 40, 120)
        masks.append(cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2))
        _, otsu = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        k = np.ones((7, 7), np.uint8)
        masks.append(cv2.morphologyEx(otsu, cv2.MORPH_OPEN, k))
        masks.append(cv2.morphologyEx(255 - otsu, cv2.MORPH_OPEN, k))
        for m in masks:
            cnts, _ = cv2.findContours(m, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
            for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:5]:
                a = cv2.contourArea(c)
                if a < min_area_frac * area_img:
                    continue
                hull = cv2.convexHull(c)
                per = cv2.arcLength(hull, True)
                for eps in (0.02, 0.03, 0.05):
                    ap = cv2.approxPolyDP(hull, eps * per, True)
                    if len(ap) == 4 and cv2.isContourConvex(ap):
                        q = ap.reshape(4, 2).astype(np.float32)
                        qa = cv2.contourArea(q)
                        # a real sheet fills most of its own hull
                        if qa > 0.97 * area_img:
                            filled = True          # the frame itself (or a mask of it), not a sheet in it
                        elif qa >= min_area_frac * area_img and a / max(qa, 1.0) > 0.8:
                            cands.append((qa, q))
                        break
        if not cands:
            return DeskewResult(image=image, applied=False, quad=None,
                                reason="ALREADY_FILLS_FRAME" if filled else "NO_QUADRILATERAL")
        qa, q = max(cands, key=lambda t: t[0])
        frac = qa / area_img
        quad = _order_quad(q) / s
        wd = max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[3] - quad[2]))
        ht = max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2]))
        if min(wd, ht) < 80 or not (0.25 < wd / ht < 4.0):
            return DeskewResult(image=image, applied=False, quad=None, reason="IMPLAUSIBLE_ASPECT", area_fraction=frac)
        dst = np.array([[0, 0], [wd - 1, 0], [wd - 1, ht - 1], [0, ht - 1]], dtype=np.float32)
        M = cv2.getPerspectiveTransform(quad, dst)
        out = cv2.warpPerspective(image, M, (int(round(wd)), int(round(ht))), flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_REPLICATE)
        return DeskewResult(image=out, applied=True, quad=[[round(float(x), 1), round(float(y), 1)] for x, y in quad],
                            reason="OK", area_fraction=round(float(frac), 3))
    except Exception as e:
        return DeskewResult(image=image, applied=False, quad=None, reason=f"ERROR:{type(e).__name__}")
