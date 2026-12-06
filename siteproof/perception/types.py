"""Perception contract (SPEC.md, "Perception contract"). Pydantic v2 models shared with the reconciliation engine.

Field names are exactly those in SPEC.md. Extras (all optional, defaulted) are marked `# extra`.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class Read(BaseModel):
    """One extracted field."""
    value: str | None = None
    engines: dict[str, str | None] = Field(default_factory=dict)  # per OCR engine raw value
    agree: bool = False          # True iff >=2 engines ran AND values equal after confusable-normalisation
    exact_agree: bool = False    # True iff >=2 engines ran AND values are string-equal
    conf: float = 0.0            # 0..1, penalised by blur/glare/disagreement
    bbox: list[int] | None = None  # [x1,y1,x2,y2] in ORIGINAL image pixels
    notes: list[str] = Field(default_factory=list)  # extra: e.g. "single_engine", "engines_disagree", "glare_overlap"


class Quality(BaseModel):
    ok: bool = False
    blur: float = 0.0            # variance of Laplacian (higher = sharper)
    glare_frac: float = 0.0      # fraction of near-saturated pixels
    width: int = 0
    height: int = 0
    flags: list[str] = Field(default_factory=list)  # BLURRY, GLARE, LOW_RES, DARK
    brightness: float | None = None  # extra: mean gray 0..255


class Privacy(BaseModel):
    persons: int = 0
    faces: int = 0
    redacted: bool = False
    exif_stripped: bool = False
    engine: str = ""


class OcrLine(BaseModel):
    text: str
    conf: float
    bbox: list[int]
    engine: str


PLATE_FIELDS = ("manufacturer", "tag", "model", "serial", "voltage_v", "freq_hz", "phases", "capacity",
                "weight_kg", "zone_marker", "approval_tag")


class PlateObs(BaseModel):
    image_id: str
    quality: Quality
    privacy: Privacy
    fields: dict[str, Read]      # keys: PLATE_FIELDS (always all present; missing -> Read(value=None, conf=0))
    lines: list[OcrLine] = Field(default_factory=list)
    timing_ms: dict[str, float] = Field(default_factory=dict)  # extra (SPEC: per-call wall ms)
    engines_used: list[str] = Field(default_factory=list)      # extra


class SlipLine(BaseModel):
    slip_line: int
    sku: Read
    qty: Read
    uom: str | None = None
    serials: list[str] = Field(default_factory=list)
    description: str = ""
    bbox: list[int] | None = None
    line_read: Read | None = None                           # extra: engine detail for slip_line (-1 = unreadable)
    serials_read: list[Read] = Field(default_factory=list)  # extra: per-serial engine detail (same order as serials)


class SlipObs(BaseModel):
    image_id: str
    quality: Quality
    privacy: Privacy
    po_number: Read
    slip_no: Read
    vendor: Read
    date: Read
    lines: list[SlipLine] = Field(default_factory=list)
    lines_raw: list[OcrLine] = Field(default_factory=list)
    timing_ms: dict[str, float] = Field(default_factory=dict)  # extra
    engines_used: list[str] = Field(default_factory=list)      # extra


class Label(BaseModel):
    po: Read
    po_line: Read
    sku: Read
    serial: Read
    crate_no: int | None = None
    crate_of: int | None = None
    gross_wt_kg: Read
    approval_tag: Read
    bbox: list[int] | None = None
    crate: Read | None = None    # extra: "n/m" with engine detail; crate_no/crate_of are parsed from its value


class CargoObs(BaseModel):
    image_id: str
    quality: Quality
    privacy: Privacy
    labels: list[Label] = Field(default_factory=list)
    zone_marker: Read
    lines: list[OcrLine] = Field(default_factory=list)
    timing_ms: dict[str, float] = Field(default_factory=dict)  # extra
    engines_used: list[str] = Field(default_factory=list)      # extra


class PreparedImage:
    """An image that already went through the engine's intake (privacy guard FIRST, then quality/anchors).

    `bgr` is the REDACTED working copy (never the original pixels when anything was detected); `privacy` is the guard's
    report. perceive_* accept it in place of a path/bytes and then skip their own privacy pass (it already ran)."""
    __slots__ = ("bgr", "privacy", "source_id")

    def __init__(self, bgr, privacy: Privacy, source_id: str):
        self.bgr, self.privacy, self.source_id = bgr, privacy, source_id


__all__ = ["PreparedImage", "Read", "Quality", "Privacy", "OcrLine", "PlateObs", "SlipLine", "SlipObs", "Label", "CargoObs",
           "PLATE_FIELDS"]
