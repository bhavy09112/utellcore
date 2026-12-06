"""Pre-OCR intake for EVERY image (path or base64), run by the engine before any perception model sees the pixels:

    privacy guard (sanitize_image)  ->  quality report  ->  physical anchors (QR / AprilTag)  ->  burst frame choice
    -> PreparedImage (redacted working copy) handed to the OCR perceivers.

Read-only like the rest of perception: this module reports observables and never decides compliance.
* A REJECTED frame (privacy) is dropped before quality/anchors/OCR; if every frame of a shot is rejected the shot carries
  no image at all and the tool must ask for a retake.
* Only the redacted working copy exists after the guard; nothing here writes pixels to disk. A tiny in-memory LRU keyed
  by the SHA-256 of the input bytes avoids re-running the face detector on the same frame (bursts re-sent, retries).
* Deskew: geometry is NOT rewritten before OCR. Citations must carry bboxes in the original pixels and the OCR layer
  already rectifies every text slot; `deskew_by_anchor` is only used to describe anchors, never to alter the evidence.
"""
from __future__ import annotations

import hashlib
import os
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from .schemas import AnchorRead, AnchorSummary, FrameChoice, ImageEvidence, ImageQuality, PrivacyGuard

_CACHE: "OrderedDict[str, Any]" = OrderedDict()
_CACHE_MAX = 8
PROFILE_FACES = os.environ.get("SITEPROOF_PRIVACY_PROFILE", "0") == "1"   # + profile cascades (about +0.4 s per image)


def _digest(data) -> str:
    if isinstance(data, (bytes, bytearray)):
        return hashlib.sha256(bytes(data)).hexdigest()
    with open(data, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _sanitize(data):
    from .perception.privacy import sanitize_image
    try:
        key = _digest(data)
    except OSError:
        key = None
    if key and key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    g = sanitize_image(data, profile=PROFILE_FACES)
    if key:
        _CACHE[key] = g
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return g


@dataclass
class Shot:
    """One typed capture after intake (one selected frame of a burst)."""
    role: str
    image_id: str | None
    prepared: Any = None                    # perception.types.PreparedImage (redacted) or None when rejected
    quality: Any = None                     # perception.quality.QualityReport of the selected frame
    anchors: Any = None                     # perception.anchors.AnchorResult or None (not run)
    guard: dict = field(default_factory=dict)
    reject_reason: str | None = None
    evidence: ImageEvidence | None = None
    timing_ms: dict = field(default_factory=dict)

    @property
    def rejected(self) -> bool:
        return self.prepared is None


def _quality_model(q) -> ImageQuality:
    if q is None:
        return ImageQuality()
    return ImageQuality(width=q.width, height=q.height, blur_score=q.blur_score, glare_ratio=q.glare_ratio, glare_bbox=q.glare_bbox,
                        saturated_ratio=q.saturated_ratio, brightness=q.brightness, reason_codes=list(q.reason_codes), ok=q.ok)


def anchor_summary(a, zone_alias: dict[str, str]) -> AnchorSummary | None:
    if a is None:
        return None
    from .util import alnum_key
    z = zone_alias.get(alnum_key(a.observed_zone)) if a.observed_zone else None
    return AnchorSummary(observed_zone=a.observed_zone, zone_in_records=z, physical_tag_id=a.physical_tag_id, conflict=a.conflict,
                         conflict_detail=list(a.conflict_detail), undecoded_qr=a.undecoded_qr,
                         anchors=[AnchorRead(kind=x.kind, payload=x.payload, recognized=x.recognized, confidence=x.confidence, bbox=list(x.bbox),
                                             reason=x.reason) for x in a.anchors])


def take_shot(eng, refs: list[str], role: str, ctx: dict, want_anchors: bool) -> Shot:
    """Run intake on one shot (1 frame, or a burst). Records every frame's pixel size in ctx for the citation gate and
    every decoded anchor in ctx['anchors'] so ANCHOR citations can be re-verified."""
    from .perception.quality import assess_quality, pick_best_frame
    from .perception.types import PreparedImage
    t0 = time.perf_counter()
    if not refs:
        raise ValueError(f"evidence item '{role}' has no images")
    frames = []        # (image_id, GuardResult)
    for ref in refs:
        data, img_id = eng.load_image(ref, ctx)
        frames.append((img_id, _sanitize(data)))
    t_priv = (time.perf_counter() - t0) * 1000
    ok = [(i, fid, g) for i, (fid, g) in enumerate(frames) if g.image is not None]
    choices = [FrameChoice(frame_index=i, image_id=fid, why="privacy guard rejected this frame (" + str(g.reject_reason) + "): not used",
                           privacy_status="REJECTED") for i, (fid, g) in enumerate(frames) if g.image is None]
    t1 = time.perf_counter()
    if not ok:
        i0, (fid0, g0) = 0, frames[0]
        pg = PrivacyGuard(status="REJECTED", persons_detected=g0.privacy_guard.get("persons_detected", 0), redaction_applied=False,
                          exif_stripped=True, regions=len(g0.privacy_guard.get("regions", [])), detector=g0.privacy_guard.get("detector", ""),
                          reject_reason=g0.reject_reason)
        ev = ImageEvidence(role=role, image_id=fid0, frames_received=len(frames), selected_frame=None,
                           selection_reason="every frame was rejected by the privacy guard; no OCR was run", frames=choices, privacy_guard=pg, ocr_run=False)
        return Shot(role=role, image_id=fid0, guard=g0.privacy_guard, reject_reason=g0.reject_reason or "REJECTED", evidence=ev,
                    timing_ms={"privacy_ms": round(t_priv, 1)})
    if len(ok) == 1:
        sel, q = 0, assess_quality(ok[0][2].image)
        reports = [q]
        why = "single frame" if len(frames) == 1 else "only frame that passed the privacy guard"
    else:
        sel, reports = pick_best_frame([g.image for _, _, g in ok])
        q = reports[sel]
        why = reports[sel].why
    for k, (i, fid, g) in enumerate(ok):
        r = reports[k]
        choices.append(FrameChoice(frame_index=i, image_id=fid, score=r.score, why=r.why or why, reason_codes=list(r.reason_codes),
                                   privacy_status=g.privacy_guard["status"]))
    choices.sort(key=lambda c: c.frame_index)
    idx, fid, g = ok[sel]
    t_q = (time.perf_counter() - t1) * 1000
    t2 = time.perf_counter()
    anchors = None
    if want_anchors:
        from .perception.anchors import decode_anchors
        anchors = decode_anchors(g.image, quick=True)
        ctx.setdefault("anchors", {})[fid] = [(a.payload, list(a.bbox)) for a in anchors.anchors if a.recognized]
    t_a = (time.perf_counter() - t2) * 1000
    pgd = g.privacy_guard
    pg = PrivacyGuard(status=pgd["status"], persons_detected=pgd["persons_detected"], redaction_applied=pgd["redaction_applied"],
                      exif_stripped=pgd["exif_stripped"], regions=len(pgd["regions"]), detector=pgd["detector"])
    ev = ImageEvidence(role=role, image_id=fid, frames_received=len(frames), selected_frame=idx, selection_reason=why if len(frames) > 1 else "single frame",
                       frames=choices if len(frames) > 1 else [], privacy_guard=pg, quality=_quality_model(q),
                       anchors=anchor_summary(anchors, eng.store.zone_alias), ocr_run=False)
    return Shot(role=role, image_id=fid, prepared=PreparedImage(g.image, g.to_privacy(), fid), quality=q, anchors=anchors, guard=pgd,
                evidence=ev, timing_ms={"privacy_ms": round(t_priv, 1), "quality_ms": round(t_q, 1), "anchors_ms": round(t_a, 1)})


def worst_privacy(shots: list[Shot]) -> PrivacyGuard | None:
    evs = [s.evidence.privacy_guard for s in shots if s.evidence is not None]
    if not evs:
        return None
    rank = {"CLEAN": 0, "REDACTED": 1, "REJECTED": 2}
    worst = max(evs, key=lambda p: rank[p.status])
    return PrivacyGuard(status=worst.status, persons_detected=sum(p.persons_detected for p in evs), redaction_applied=any(p.redaction_applied for p in evs),
                        exif_stripped=all(p.exif_stripped for p in evs), regions=sum(p.regions for p in evs),
                        detector="+".join(sorted({p.detector for p in evs if p.detector})) or "none",
                        reject_reason=next((p.reject_reason for p in evs if p.reject_reason), None))


def normalize_evidence(evidence) -> list[tuple[str, list[str]]]:
    """Accept EvidenceItem models or plain dicts -> [(type, [image refs])]. Validates the type."""
    from .schemas import EvidenceItem
    out = []
    for it in evidence or []:
        m = it if isinstance(it, EvidenceItem) else EvidenceItem.model_validate(it)
        out.append((m.type, list(m.images)))
    return out
