"""SiteProof perception: privacy guard -> quality gate -> dual-engine OCR -> KEY: VALUE parsing.

Public API (SPEC.md "Perception contract"):
    perceive_plate(image) -> PlateObs
    perceive_slip(image)  -> SlipObs
    perceive_cargo(image) -> CargoObs
    confusable_key(s) -> str
    ocr_engines_available() -> list[str]
`image` is a file path (str / PathLike) or raw encoded bytes (JPEG/PNG).
"""
from __future__ import annotations

from .types import (CargoObs, Label, OcrLine, PLATE_FIELDS, PlateObs, Privacy, Quality, Read, SlipLine,  # noqa: F401
                    SlipObs)
from .normalize import confusable_key  # noqa: F401


def ocr_engines_available() -> list[str]:
    from .ocr import ocr_engines_available as _f
    return _f()


def perceive_plate(image) -> PlateObs:
    from .pipeline import perceive_plate as _f
    return _f(image)


def perceive_slip(image) -> SlipObs:
    from .pipeline import perceive_slip as _f
    return _f(image)


def perceive_cargo(image) -> CargoObs:
    from .pipeline import perceive_cargo as _f
    return _f(image)


__all__ = ["perceive_plate", "perceive_slip", "perceive_cargo", "confusable_key", "ocr_engines_available",
           "Read", "Quality", "Privacy", "OcrLine", "PlateObs", "SlipLine", "SlipObs", "Label", "CargoObs",
           "PLATE_FIELDS"]
