"""Multilingual field lexicon + token-shape classifiers for real-world nameplates and delivery slips.

Pure, decision-free text helpers (no records, no images). Used by parse_plate / parse_slip / layout.

Two kinds of words live here:
  * KEYS:  words that announce a value of a field ("Typ", "Fabr.-Nr.", "Spannung", "Order No.").  A key is followed by
           its value (to the right on the same line, or directly below it in a table cell).
  * UNITS: words/letters that FOLLOW a value ("400 V", "50 Hz", "600 VOLTS", "3 PH").  A unit never takes the value on
           its right: on European plates "V" is printed after the (often faint) value and before the next field, so
           pairing a unit with its right-hand neighbour reads the amps as volts.

Shape classifiers decide whether a token can be the value of a field at all. They are deliberately strict: a token that
does not look like a serial/model/voltage/frequency is never emitted, and no character is ever repaired or completed.
All inputs are expected upper-cased (parse_plate.U).
"""
from __future__ import annotations

import re

# ------------------------------------------------------------------------------------------------ plate keys
# Serial number keys (EN / DE / FR / ES / IT / NL). "NO."/"NR." alone are handled separately (BARE_NO_KEY) because they
# also follow MODEL/PART/ORDER/... and are only a serial key when nothing else qualifies them.
SERIAL_KEYS_ML = (
    r"(?<![A-Z])(?:"
    r"[S5]ERIEN\s*-?\s*(?:NR|NUMMER)\.?"                       # Seriennummer, Serien-Nr. (before SER...)
    r"|[S5]\s*/\s*N[O0]?"                                      # S/N, S/NO
    r"|[S5]ER(?:[I1L]AL|\.)\s*(?:N[O0R]\.?|NUMBER|#)?"         # SERIAL, SER. NO, SERIAL NUMBER
    r"|FABR(?:IK|IKATIONS)?\s*\.?\s*-?\s*N[RO]\.?"             # Fabr.-Nr., Fabrik-Nr., Fabrikations-Nr.
    r"|MASCH(?:INEN)?\s*\.?\s*-?\s*N[RO]\.?"                   # Masch.-Nr., Maschinen-Nr.
    r"|HERST(?:ELL)?\s*\.?\s*-?\s*N[RO]\.?"                    # Herst.-Nr.
    r"|N[O°º]\s*(?:DE\s*)?S[EÉ]RIE"                            # No de série / No de serie
    r"|N[UÚ]M(?:ERO|\.)?\s*(?:DE\s*)?SERIE"                    # Número de serie
    r"|MATRICOLA"                                              # IT
    r")"
)
# Bare number keys. Only a serial key when the word in front does NOT qualify the number (see NO_QUALIFIERS).
BARE_NO_KEY = r"(?<![A-Z])(?:N[O0]|NR|N°|Nº|№)(?=\s*[.:#]|\s*\d)"
NO_QUALIFIERS = {
    "MODEL", "MOD", "TYPE", "TYP", "PART", "CAT", "CATALOG", "CATALOGUE", "KAT", "ORDER", "ORD", "CONTRACT", "CONTRAT",
    "CONTRATO", "DRAWING", "DWG", "DIAG", "DIAGRAM", "WIRING", "SCHALTPLAN", "SCHALTBILD", "ZEICHN", "ZEICHNUNG", "BEST",
    "BESTELL", "AUFTR", "AUFTRAG", "AUFTRAGS", "KOMM", "KOMMISSION", "ART", "ARTIKEL", "KUNDEN", "CUSTOMER", "PATENT",
    "PAT", "CERT", "CERTIFICATE", "TEL", "PHONE", "TELEPHONE", "FAX", "REF", "SPEC", "STOCK", "ITEM", "STYLE", "FORM",
    "INVOICE", "RECHNUNG", "PO", "P.O", "ACCOUNT", "ACCT", "FILE", "LISTING", "REG", "ID", "PROJ", "PROJECT", "JOB",
    "BAUART", "ID-NR", "IDENT", "SACH", "MAT", "MATERIAL", "LIEFERSCHEIN", "SHEET", "PAGE", "BLATT", "PEDIDO",
    "COMMANDE", "ORDEN", "PLAN", "SCHEMA", "VDE", "DIN", "IEC", "EN", "ISO", "UL", "CSA", "GOST",
}
MODEL_KEYS_ML = (
    r"(?<![A-Z])(?:"
    r"M[O0]DEL(?:[L]?E|O)?\s*(?:N[O0R]\.?|NUMBER|#)?"          # MODEL, MODEL NO, MODELE, MODELO
    r"|M[O0]D\.(?:\s*N[O0]\.?)?"                               # MOD., MOD. NO.
    r"|TYPE?\s*(?:N[O0R]\.?|BEZ\.?)?"                          # TYPE, TYP, TYPE NO, TYP-BEZ.
    r"|TIPO"                                                   # ES / IT
    r"|BAUART"                                                 # DE
    r")"
)
VOLT_KEYS_ML = (
    r"(?<![A-Z])(?:VOLTAGE|SPANNUNG|NENN\s*-?\s*SP(?:ANNUNG|G)?\.?|TENSI[OÓ]N|TENSAO|TENSÃO|RATED\s*VOLT(?:AGE|S)?)(?![A-Z])"
)
VOLT_UNITS = r"(?:V|VOLTS?|VAC|VDC|V~|KV)"
FREQ_KEYS_ML = r"(?<![A-Z])(?:FREQ(?:UENCY|UENZ)?\.?|FR[EÉ]QUENCE|FRECUENCIA|FREQU[EÊ]NCIA|PERIODEN)(?![A-Z])"
PHASE_KEYS_ML = r"(?<![A-Z])(?:PHASES?|PHASEN|FASES?|PH\.?)(?![A-Z])"
POWER_UNITS = r"(?:KW|KVA|HP|PS|CV|MVA)"

# Words that are labels of OTHER quantities: a slot made only of these is a label, never a value, and never pairs.
OTHER_LABELS = (
    r"(?<![A-Z])(?:AMPS?|AMPERE|STROM|NENNSTR\w*|COURANTS?|CORRIENTE|RPM|R\.P\.M|U/MIN|MIN-1|TOURS|DREHZ\w*|COS\s*\S?"
    r"|IP|INS(?:UL)?\.?\s*CL(?:ASS)?\.?|ISOL\w*|KL\.?|CL\.?|WEIGHT|GEWICHT|POIDS|PESO|MASSE|DATE|DATUM|FECHA|YEAR|BAUJAHR"
    r"|DUTY|S1|AMB|TEMP\w*|CONN\w*|SCHALT\w*|LRA|FLA|SF|EFF|KVA|KW|HP|PS|CV)(?![A-Z])"
)

# ------------------------------------------------------------------------------------------------ slip keys
PO_KEYS_ML = (
    r"(?<![A-Z])(?:"
    r"(?:CUSTOMER\s*|CUST\.?\s*|YOUR\s*)?P\s*\.?\s*[O0]\s*\.?\s*(?:N[O0R]\.?|NUMBER|#)"      # PO NO, P.O. NO., PO #
    r"|(?:CUSTOMER\s*|CUST\.?\s*)P\s*\.?\s*[O0]\.?"                                       # CUSTOMER PO
    r"|P\.\s*[O0]\."                                                                      # P.O.
    r"|PURCHASE\s*ORDER(?:\s*(?:N[O0]\.?|NUMBER|#))?"
    r"|(?:CUSTOMER\s*|YOUR\s*)?ORDER\s*(?:N[O0R]\.?|NUMBER|#)"                            # ORDER NO / YOUR ORDER NO
    r"|BESTELL(?:UNG)?\s*-?\s*(?:NR\.?|NUMMER)|BESTELLNUMMER"                             # Bestell-Nr., Bestellnummer
    r"|IHRE?\s*BESTELLUNG(?:\s*NR\.?)?"
    r"|(?:IHR(?:E)?\s*)?AUFTRAGS?\s*-?\s*(?:NR\.?|NUMMER)"                                # Auftrags-Nr.
    r"|N[O°º]\s*(?:DE\s*)?COMMANDE|BON\s*DE\s*COMMANDE"                                  # FR
    r"|N[O°º]\s*(?:DE\s*)?PEDIDO|ORDEN\s*DE\s*COMPRA|SU\s*PEDIDO"                         # ES
    r")"
)
SLIPNO_KEYS_ML = (
    r"(?<![A-Z])(?:"
    r"(?:DELIVERY\s*NOTE|PACKING\s*SLIP|DESPATCH\s*NOTE|DISPATCH\s*NOTE|LIEFERSCHEIN|ALBAR[AÁ]N|BON\s*DE\s*LIVRAISON"
    r"|DOCUMENT|DOC\.?|NOTE|SLIP)\s*-?\s*(?:N[O0R°º]\.?|NUMMER|NUMBER|#)"
    r")"
)
DATE_KEYS_ML = r"(?<![A-Z])(?:DATE|DATUM|FECHA|DATA|DEN)(?![A-Z])"

# ------------------------------------------------------------------------------------------------ shapes
_SERIAL_TOKEN = re.compile(r"^[A-Z0-9][A-Z0-9\-/.]{3,23}$")
_DATE_LIKE = re.compile(r"^\d{1,4}[./-]\d{1,2}[./-]\d{1,4}$")
_DECIMAL = re.compile(r"^\d+[.,]\d+$")
_RATIO = re.compile(r"^\d+/\d+$")


def digits(s: str) -> int:
    return sum(ch.isdigit() for ch in s)


def is_serial_shape(tok: str) -> bool:
    """Alphanumeric serial: 4-24 chars, >=4 digits, digits >= 40% of the alphanumerics, not a date/decimal/ratio."""
    t = tok.strip(".,;:-/ ")
    if not _SERIAL_TOKEN.match(t):
        return False
    al = sum(ch.isalnum() for ch in t)
    if digits(t) < 4 or digits(t) < 0.4 * al:
        return False
    if _DATE_LIKE.match(t) or _DECIMAL.match(t) or _RATIO.match(t):
        return False
    return True


_MODEL_TOKEN = re.compile(r"^(?:[A-Z]{1,6}\s)?[A-Z0-9][A-Z0-9\-/.]{1,23}$")


def is_model_shape(tok: str) -> bool:
    """Model/type designation: 3-25 chars, at least one digit, at least one letter OR a hyphen/slash structure
    (e.g. 'NKT 115-4', 'DG 182/8', 'YFS205S-125W'). Plain decimals, dates and 1-2 char tokens are rejected."""
    t = tok.strip(".,;:-/ ")
    if not _MODEL_TOKEN.match(t):
        return False
    core = t.replace(" ", "")
    if len(core) < 3 or digits(core) == 0:
        return False
    if _DATE_LIKE.match(core) or _DECIMAL.match(core):
        return False
    if core.isdigit():
        return False                       # a bare number next to TYPE is more often a class/rating than a model
    if not any(ch.isalpha() for ch in core) and not re.search(r"\d[-/]\d", core):
        return False
    return True


_VOLT = re.compile(r"^(\d{2,6}(?:\s?/\s?\d{2,6}){0,2})\s*(?:V|VOLTS?|VAC|VDC)?$")


def voltage_value(tok: str) -> str | None:
    """'230/400', '480', '6300 V' -> numeric part (slashes kept). None unless every number is a plausible voltage."""
    t = tok.strip(".,;: ")
    m = _VOLT.match(t)
    if not m:
        return None
    v = re.sub(r"\s", "", m.group(1))
    nums = [int(x) for x in v.split("/")]
    if not all(6 <= n <= 800000 for n in nums):
        return None
    return v


_FREQ = re.compile(r"^(16|25|50|60|400|50/60)\s*(?:HZ)?$")


def freq_value(tok: str) -> str | None:
    m = _FREQ.match(tok.strip(".,;: "))
    return m.group(1).split("/")[0] if m and m.group(1) != "50/60" else None


def phase_value(tok: str) -> str | None:
    t = tok.strip(".,;: ")
    return t if t in ("1", "3") else None


def strip_foreign(u: str) -> str:
    """Drop non-ASCII glyphs (bilingual plates print 型号 / 系列号 next to the English key) and parenthesised units."""
    s = re.sub(r"[^\x20-\x7E°º№À-ÖØ-öø-ÿ]", " ", u)
    return re.sub(r"\s+", " ", s).strip()


def preceding_word(u: str, start: int) -> str:
    """The alphabetic word right before position `start` ('MODEL NO.' -> 'MODEL'; 'A 1.67/0.97 NO.' -> '')."""
    before = u[:start].rstrip(" .,;:-")
    m = re.search(r"([A-Z][A-Z.\-]*)$", before)
    return m.group(1).strip(".,-") if m else ""


def bare_no_is_serial_key(u: str, start: int) -> bool:
    """'NO.'/'NR.' is a serial key unless the word in front qualifies it (MODEL NO, PART NO, ORDER NO, TEL NO ...)."""
    w = preceding_word(u, start)
    if not w:
        return True
    parts = [p for p in re.split(r"[.\-]", w) if p]
    return w not in NO_QUALIFIERS and not any(p in NO_QUALIFIERS for p in parts)
