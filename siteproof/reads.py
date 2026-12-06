"""How much a perception `Read` may be trusted. Pure functions, unit-tested.

Levels
  EXACT2    >=2 engines, identical strings
  CONF2     >=2 engines, equal only after collapsing look-alike glyphs (0/O, 1/I, 5/S, 8/B ...)
  PASS2     one model, its full-frame and crop passes agree exactly (weaker than EXACT2: correlated errors)
  SINGLE    exactly one engine produced a value (others silent or only one engine installed)
  DISAGREE  >=2 engines produced different values -> never silently pick one
  NONE      nothing read
"""
from __future__ import annotations

import re

from .util import confusable_key

REL = {"EXACT2": 1.0, "PASS2": 0.9, "CONF2": 0.9, "SINGLE": 0.75, "DISAGREE": 0.35, "NONE": 0.0}


def level(read) -> str:
    if read is None or not getattr(read, "value", None):
        return "NONE"
    vals = [v for v in (read.engines or {}).values() if v]
    if len(vals) <= 1:
        return "SINGLE"
    same_model = all(k.startswith("rapidocr_") for k in (read.engines or {}))
    if len({v for v in vals}) == 1:
        return "PASS2" if same_model else "EXACT2"
    if len({confusable_key(v) for v in vals}) == 1:
        return "SINGLE" if same_model else "CONF2"
    # Vision-reader tie-break (perception/fuse.merge_vlm marks it with the note "vlm_tiebreak"): the `vlm:*` value
    # confusable-equals at least as many OCR engines as dissent. The dissent stays in `engines` (never hidden) and the
    # grade is capped at CONF2, never EXACT2. Without the explicit note a contradicting VLM is plain DISAGREE.
    if "vlm_tiebreak" in (getattr(read, "notes", None) or []):
        eng = read.engines or {}
        vk = {confusable_key(v) for k, v in eng.items() if k.startswith("vlm:") and v}
        ocr = [confusable_key(v) for k, v in eng.items() if not k.startswith("vlm:") and v]
        if len(vk) == 1:
            sup = sum(1 for o in ocr if o in vk)
            if sup >= 1 and sup >= len(ocr) - sup:
                return "CONF2"
    return "DISAGREE"


def trust(read) -> float:
    """0..1 multiplier combining engine agreement and the perception layer's own confidence."""
    lv = level(read)
    c = float(getattr(read, "conf", 0.0) or 0.0)
    return round(min(c if c > 0 else 0.5, 1.0) * REL[lv] if lv != "NONE" else 0.0, 3)


def usable(read, min_trust: float = 0.3) -> bool:
    return level(read) in ("EXACT2", "PASS2", "CONF2", "SINGLE") and trust(read) >= min_trust


def to_int(read_or_str) -> int | None:
    v = getattr(read_or_str, "value", read_or_str)
    if v is None:
        return None
    m = re.search(r"\d+", str(v).replace(",", ""))
    return int(m.group()) if m else None


def engine_values(read) -> list[str]:
    return sorted({v for v in (getattr(read, "engines", None) or {}).values() if v}) or ([read.value] if getattr(read, "value", None) else [])
