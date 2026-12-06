"""Guided retake: the machine-readable 'take this photo again, like this' object.

Plain, glove-friendly instructions (one or two sentences). The engine decides WHEN a retake is needed (an input was
unreadable, occluded, glared, too blurry, rejected by the privacy guard, or a required anchor is missing); this module
only words it. next_best_observations stays the human-readable twin: the first retake is mirrored there.
"""
from __future__ import annotations

from .schemas import GuidedRetake, NextObservation

_WHAT = {"slip": "the delivery note", "nameplate_closeup": "the nameplate", "zone_placard": "the zone placard", "cargo_wide": "the crate labels and gate tag"}

INSTRUCTION = {
    "GLARE_ON_SERIAL": "Glare on the serial number: tilt the phone about 15 degrees down, switch off the flash and frame only the nameplate.",
    "GLARE": "Light is reflecting off {what}: tilt the phone about 15 degrees and switch off the flash, then shoot again.",
    "BLUR": "The photo of {what} is blurred: hold the phone still with both hands (or brace it on something) and tap the screen to focus before shooting.",
    "LOW_RES": "{What} is too small in the photo: step closer until it fills most of the screen, then shoot again.",
    "DARK": "The photo of {what} is too dark: switch on a work light or move it into better light (no flash straight on), then shoot again.",
    "OVEREXPOSED": "The photo of {what} is washed out: step out of direct sunlight or shade it with your hand, then shoot again.",
    "SERIAL_UNREADABLE": "The serial number could not be read: shoot the S/N line close-up, square-on, from about 30 cm.",
    "SLIP_UNREADABLE": "The delivery note could not be read: lay it flat in good light and photograph the whole page square-on.",
    "ZONE_ANCHOR_MISSING": "No room placard is visible: step back and take one wide photo with the zone placard (QR sign) and the unit in the same frame.",
    "ZONE_ANCHOR_CONFLICT": "The placard codes and the printed zone disagree: photograph the zone placard on its own, straight-on, and tell your supervisor if it looks wrong.",
    "ZONE_ANCHOR_UNKNOWN": "This zone placard is not in the project records: photograph the official placard of this room, or report the sign to your supervisor.",
    "QR_UNDECODED": "A QR code is visible but could not be read: move closer so the code fills about a quarter of the screen and hold still.",
    "TAG_UNREADABLE": "The gate tag sticker could not be read: move closer to the sticker, keep it flat and in focus, and shoot again.",
    "TAG_BINDING_AMBIGUOUS": "The gate tag cannot be tied to one crate: photograph the gate tag and that crate's label together in one frame.",
    "PRIVACY_REJECTED": "A person fills the photo: wait until nobody is in front of {what}, then photograph only {what}.",
}


def make(needed_shot: str, reason_code: str, *, image_id: str | None = None, target_bbox: list[int] | None = None,
         resolves: list[str] | None = None) -> GuidedRetake:
    what = _WHAT.get(needed_shot, "the item")
    text = INSTRUCTION[reason_code].format(what=what, What=what[0].upper() + what[1:])
    return GuidedRetake(needed_shot=needed_shot, reason_code=reason_code, worker_instruction=text,
                        target_bbox=[int(v) for v in target_bbox] if target_bbox else None, image_id=image_id, resolves=resolves or [])


def quality_reason(q) -> str | None:
    """Most limiting quality code of a QualityReport (or None)."""
    if q is None:
        return None
    for c in ("BLUR", "DARK", "LOW_RES", "OVEREXPOSED", "GLARE"):
        if c in (q.reason_codes or []):
            return c
    return None


def attach(res, retakes: list[GuidedRetake]) -> None:
    """Set guided_retake(s) on a ToolResult and keep next_best_observations consistent (retake mirrored first)."""
    seen, uniq = set(), []
    for r in retakes:
        k = (r.needed_shot, r.reason_code)
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    res.guided_retakes = uniq
    res.guided_retake = uniq[0] if uniq else None
    if uniq:
        r = uniq[0]
        if not any(n.request == r.worker_instruction for n in res.next_best_observations):
            res.next_best_observations.insert(0, NextObservation(
                request=r.worker_instruction, resolves=r.resolves, discriminates=[],
                why=f"guided retake ({r.reason_code}) of the {r.needed_shot} shot; see guided_retake for the target area"))
