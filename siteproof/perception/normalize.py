"""Text normalisation helpers shared by the parsers."""
from __future__ import annotations

import re

_CONF_MAP = str.maketrans({"O": "0", "Q": "0", "D": "0", "@": "0",
                           "I": "1", "L": "1", "|": "1", "!": "1",
                           "S": "5", "B": "8", "Z": "2", "G": "6"})


def confusable_key(s: str | None) -> str:
    """SPEC: uppercase, drop spaces/hyphens/dots, map O,Q,D,@->0 ; I,L,|,!->1 ; S->5 ; B->8 ; Z->2 ; G->6."""
    if s is None:
        return ""
    s = str(s).upper()
    s = re.sub(r"[\s\-.‐-―_]", "", s)
    return s.translate(_CONF_MAP)


_DASHES = re.compile(r"[‐-―−~=]")


def clean_text(s: str) -> str:
    """Light, lossless-in-spirit cleanup of an OCR line: unify dashes, collapse whitespace. No character guessing."""
    s = _DASHES.sub("-", s)
    s = s.replace(" ", " ")
    s = re.sub(r"\s*-\s*(?=[A-Z0-9])", "-", s) if re.search(r"[A-Z0-9]\s*-\s*[A-Z0-9]", s) else s
    s = re.sub(r"\s+", " ", s).strip()
    return s


def norm_token(s: str | None) -> str | None:
    """Uppercase + strip surrounding punctuation/whitespace; keep inner characters exactly as read."""
    if s is None:
        return None
    s = s.strip().strip(".,;:'\"`|_").strip()
    s = re.sub(r"\s+", " ", s)
    return s.upper() if s else None
