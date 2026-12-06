"""Small shared helpers: confusable-aware keys, synthetic-ID validation, spoken-number normalisation."""
from __future__ import annotations

import re

# Glyphs OCR engines (and tired humans) routinely swap on stamped/etched metal.
_CONFUSE = {"O": "0", "Q": "0", "D": "0", "@": "0", "I": "1", "L": "1", "|": "1", "!": "1",
            "S": "5", "B": "8", "Z": "2", "G": "6"}


def alnum_key(s: str | None) -> str:
    """Upper-case, keep only A-Z0-9 (so 'L4-CH04' == 'L4 CH 04')."""
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def confusable_key(s: str | None) -> str:
    """Collapse look-alike glyphs. Two serials with the same confusable_key are 'twins' that
    a single OCR slip could turn into each other."""
    up = (s or "").upper()
    return "".join(_CONFUSE.get(ch, ch) for ch in re.sub(r"[\s\-\.]", "", up))


def confusable_distance(a: str | None, b: str | None) -> int:
    """Levenshtein distance over confusable keys (so 0/O costs nothing)."""
    x, y = confusable_key(a), confusable_key(b)
    if x == y:
        return 0
    prev = list(range(len(y) + 1))
    for i, cx in enumerate(x, 1):
        cur = [i]
        for j, cy in enumerate(y, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (cx != cy)))
        prev = cur
    return prev[-1]


SYN_ID = re.compile(r"^(DEV|DRV|GATE|OPS)-SYN-[A-Za-z0-9]{1,8}$")


def validate_synthetic_id(value: str | None, kind: str) -> str:
    """Track 02 forbids tracking real people. Only synthetic device/driver IDs are accepted."""
    if value is None or value == "":
        return f"{ 'DEV' if kind != 'driver' else 'DRV' }-SYN-00"
    if not SYN_ID.match(value):
        raise ValueError(
            f"{kind}_id must be a synthetic ID like 'DEV-SYN-04' / 'DRV-SYN-19'. "
            "SiteProof refuses names, phone numbers, plates or any identifier that could point at a real person.")
    return value


_NUM_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
              "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_TEENS = {"ten": "10", "eleven": "11", "twelve": "12"}


def spoken_to_compact(text: str) -> str:
    """'chiller C H zero four' -> 'chiller CH04'; 'order zero eight two one' -> 'order 0821'.
    Adjacent single letters / digits are fused. Used for voice-note entity linking."""
    toks = re.findall(r"[A-Za-z]+|\d+", text.replace("-", " "))
    mapped: list[str] = []
    for t in toks:
        low = t.lower()
        if low in _NUM_WORDS:
            mapped.append(_NUM_WORDS[low])
        elif low in _TEENS:
            mapped.append(_TEENS[low])
        else:
            mapped.append(t.upper() if len(t) == 1 else t)
    out: list[str] = []
    buf = ""
    for t in mapped:
        if len(t) == 1 or t.isdigit():
            buf += t
        else:
            if buf:
                out.append(buf)
                buf = ""
            out.append(t)
    if buf:
        out.append(buf)
    return " ".join(out)
