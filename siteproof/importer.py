"""Import UNSEEN project records (CSV / JSON / PDF) into the normalised layout the record Store reads (data/helios schema).

    uv run python -m siteproof.importer <paths...> --out <project_dir> [--project-id X] [--as-of ISO] [--report report.json]
    siteproof import <paths...> --out <project_dir> ...          (console script)

Design rules (same as the rest of SiteProof):
* The importer only PARSES and NORMALISES. It never decides compliance (no verdicts, no "released", no "approved" by default).
* Column headers are matched through explicit synonym tables, case / space / underscore / punctuation insensitive.
  Every mapping is recorded; unmapped columns are reported; missing or ambiguous REQUIRED columns are errors.
* Never invent a value: a missing value stays null and is flagged. A row that fails validation is excluded and listed.
* Never fabricate IDs, pages or line numbers. Submittal page references come from real PyMuPDF pages (DocIndex).
* A FAT serial that is absent from the register stays absent. A superseded submittal revision is never current.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .schemas import DanglingReference, DuplicateId, FileMapping, ImportIssue, ImportReport, RejectedRow

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_FILES = 200
SUPPORTED_EXT = {".csv", ".tsv", ".json", ".pdf"}

# Output files this module owns inside an import directory (anything else there is left alone).
OUTPUT_FILES = ("project.json", "zones.json", "purchase_orders.json", "prior_receipts.json", "submittals.json", "fat_register.json",
                "drawings.json", "schedule.json", "supplier_history.json", "equipment_schedule.csv", "import_report.json")
ASSET_COLUMNS = ["tag", "description", "manufacturer", "model", "serial", "po_id", "po_line", "submittal_id", "submittal_page", "voltage_v",
                 "freq_hz", "phases", "capacity", "weight_kg", "zone_id", "grid", "drawing_id", "drawing_sheet", "drawing_rev",
                 "install_task_id", "fat_report_id", "aliases", "sku", "functional_tag", "source_file", "source_row"]
DEFAULT_HALF_LIFE = {"laydown_location": 24, "installed_location": 2160, "field_report": 72}   # SiteProof evidence policy, not project data


def norm_header(h: Any) -> str:
    s = str(h or "").strip().lower().replace("#", " no ").replace("%", " pct ").replace("&", " and ")
    return re.sub(r"[^a-z0-9]", "", s)


# ------------------------------------------------------------------ canonical schemas: field -> (required, synonyms)
SCHEMAS: dict[str, dict[str, tuple[bool, list[str]]]] = {
    "project": {
        "project_id": (False, ["project id", "project code", "project no", "project number", "job no", "job number", "project"]),
        "name": (False, ["project name", "name", "title"]),
        "as_of": (False, ["as of", "data date", "status date", "report date", "records as of", "snapshot date"]),
        "site": (False, ["site", "site name", "location"]),
        "synthetic": (False, ["synthetic", "is synthetic", "synthetic data"]),
    },
    "zones": {
        "zone_id": (True, ["zone", "zone id", "zone code", "area code", "area id", "bay id", "location id", "location code", "room id", "room code"]),
        "name": (False, ["name", "zone name", "area name", "location name", "room name", "description"]),
        "kind": (False, ["kind", "type", "zone type", "area type", "location type", "use"]),
        "floor": (False, ["floor", "level"]),
        "covered": (False, ["covered", "weather covered", "weather protected", "is covered", "roofed", "indoor", "covered storage"]),
        "crane_reach": (False, ["crane reach", "crane access", "in crane reach", "crane", "within crane reach"]),
        "capacity": (False, ["capacity", "occupancy", "max occupancy", "max capacity", "capacity units", "max units"]),
        "aliases": (False, ["aliases", "alias", "placard", "placard text", "placard aliases", "sign text", "other names"]),
    },
    "purchase_orders": {
        "po_id": (True, ["po", "po no", "po number", "po id", "purchase order", "purchase order no", "purchase order number", "order no", "order number"]),
        "vendor": (True, ["vendor", "supplier", "vendor name", "supplier name", "seller"]),
        "line_no": (True, ["line", "line no", "ln", "po line", "po line no", "line number", "item no", "item line"]),
        "sku": (True, ["sku", "vendor sku", "vendor part no", "vendor part", "part no", "part number", "item code", "catalog no", "catalogue no", "vendor item"]),
        "description": (False, ["description", "desc", "item description", "line description"]),
        "qty_ordered": (True, ["qty ord", "qty ordered", "ordered qty", "quantity ordered", "order qty", "qty", "quantity", "ordered quantity"]),
        "uom": (False, ["uom", "unit", "units", "unit of measure"]),
        "promised_date": (False, ["promised date", "promise date", "due date", "delivery date", "need by", "need by date", "eta", "required date"]),
        "tolerance_pct": (False, ["tolerance", "tolerance pct", "tol pct", "tol", "over delivery tolerance", "over delivery tolerance pct"]),
        "qty_received_prior": (False, ["qty received", "qty recd", "qty recd to date", "qty received to date", "received to date", "received qty", "prior received", "qty rec"]),
        "received_serials": (False, ["received serials", "recd serials", "serials received"]),
        "received_date": (False, ["received date", "recd date", "last received", "last receipt date", "last received date"]),
        "model": (False, ["model", "model no", "model number", "engineering model"]),
        "serialized": (False, ["serialized", "serialised", "serial tracked", "serial controlled"]),
        "submittal_id": (False, ["submittal", "submittal no", "submittal id", "submittal number"]),
        "revision": (False, ["revision", "rev", "po rev", "po revision", "co", "co rev", "co no", "change order", "change order no", "change order rev"]),
        "effective_date": (False, ["effective date", "co effective", "co effective date", "rev date", "revision date", "co date", "effective"]),
        "storage_class": (False, ["storage class", "storage requirement", "storage req", "laydown class"]),
    },
    "submittals": {
        "submittal_id": (True, ["submittal", "submittal no", "submittal id", "submittal number", "sub no", "submittal ref"]),
        "revision": (True, ["rev", "revision", "submittal rev", "rev no", "revision no"]),
        "status": (False, ["status", "review status", "approval status", "action", "review action"]),
        "approved": (False, ["approved", "is approved", "approved flag"]),
        "superseded": (False, ["superseded", "is superseded", "superseded flag"]),
        "model": (True, ["model", "model no", "model number", "engineering model", "model string"]),
        "title": (False, ["title", "submittal title", "description"]),
        "manufacturer": (False, ["manufacturer", "mfr", "make"]),
        "voltage_v": (False, ["voltage", "volts", "voltage v", "rated voltage", "nominal voltage"]),
        "phases": (False, ["phase", "phases", "ph", "no of phases"]),
        "freq_hz": (False, ["hz", "frequency", "freq", "frequency hz", "rated frequency"]),
        "capacity": (False, ["capacity", "rating", "rated capacity", "nominal capacity"]),
        "weight_kg": (False, ["weight", "weight kg", "operating weight", "operating weight kg", "unit weight"]),
        "file": (False, ["pdf", "file", "document", "pdf file", "attachment", "document file"]),
        "page": (False, ["page", "pdf page", "page ref", "page no", "page number"]),
    },
    "fat_register": {
        "serial": (True, ["serial", "serial no", "sn", "serial number", "unit sn", "unit serial", "unit serial no"]),
        "status": (True, ["status", "release status", "fat status", "fat result", "release"]),
        "tag": (False, ["tag", "asset tag", "equip id", "equipment id", "equipment tag", "asset id"]),
        "report_id": (False, ["report", "report id", "report no", "fat report", "fat report no", "fat report id"]),
        "page": (False, ["page", "report page", "page no"]),
        "row": (False, ["row", "report row", "row no"]),
        "punch_id": (False, ["punch", "punch no", "punch id", "punch item", "punch item no", "open punch"]),
        "punch_text": (False, ["punch text", "punch description", "punch item description", "punch details"]),
        "punch_state": (False, ["punch state", "punch status"]),
    },
    "equipment_schedule": {
        "tag": (True, ["tag", "asset tag", "equip id", "equipment id", "equipment tag", "asset id", "asset", "equip tag"]),
        "description": (False, ["description", "desc", "equipment description"]),
        "manufacturer": (False, ["manufacturer", "mfr", "make", "vendor"]),
        "model": (False, ["model", "model no", "model number", "engineering model", "model string"]),
        "serial": (False, ["serial", "serial no", "sn", "serial number"]),
        "sku": (False, ["sku", "vendor sku", "vendor part no", "part no", "part number"]),
        "functional_tag": (False, ["functional tag", "func tag", "stencil tag", "crate tag", "field tag"]),
        "aliases": (False, ["aliases", "alias", "aka", "other ids"]),
        "po_id": (False, ["po", "po no", "po number", "purchase order"]),
        "po_line": (False, ["po line", "po line no", "line", "line no"]),
        "submittal_id": (False, ["submittal", "submittal no", "submittal id"]),
        "zone_id": (False, ["zone", "zone id", "room", "room id", "assigned zone", "install zone", "location", "area"]),
        "grid": (False, ["grid", "grid ref", "grid reference", "column grid"]),
        "drawing_id": (False, ["drawing", "drawing no", "dwg", "dwg no", "sheet"]),
        "drawing_rev": (False, ["drawing rev", "dwg rev", "sheet rev"]),
        "drawing_title": (False, ["drawing title", "dwg title", "sheet title"]),
        "install_task_id": (False, ["install task", "install activity", "task", "task id", "activity", "activity id"]),
        "prerequisites": (False, ["prerequisites", "prereqs", "predecessors", "prerequisite tasks"]),
        "voltage_v": (False, ["voltage", "volts"]),
        "freq_hz": (False, ["hz", "frequency"]),
        "phases": (False, ["phase", "phases"]),
        "capacity": (False, ["capacity", "rating"]),
        "weight_kg": (False, ["weight", "weight kg", "operating weight"]),
    },
    "tasks": {
        "task_id": (True, ["task id", "task", "activity id", "activity", "act id"]),
        "name": (False, ["name", "task name", "activity name", "description"]),
        "zone_id": (False, ["zone", "zone id", "area", "room", "location"]),
        "status": (False, ["status", "task status", "activity status"]),
        "start": (False, ["start", "planned start", "start date", "early start"]),
        "prerequisites": (False, ["prerequisites", "predecessors", "prereqs"]),
        "asset_tags": (False, ["asset tags", "assets", "equipment", "tags"]),
        "evidence_id": (False, ["evidence", "evidence ref", "evidence id", "field report", "field report no"]),
        "evidence_date": (False, ["evidence date", "field report date", "report date"]),
        "evidence_grade": (False, ["evidence grade", "grade"]),
        "rigging_booking_id": (False, ["crane booking", "rigging booking", "booking id", "lift booking"]),
        "rigging_start": (False, ["crane start", "rigging start", "booking start", "lift start"]),
        "irreversible_after": (False, ["point of no return", "irreversible after", "irreversible step"]),
    },
}
SYN: dict[str, dict[str, str]] = {}
for _t, _fields in SCHEMAS.items():
    SYN[_t] = {}
    for _f, (_req, _syns) in _fields.items():
        for _s in [_f, *_syns]:
            k = norm_header(_s)
            assert SYN[_t].get(k, _f) == _f, f"synonym clash in {_t}: {_s}"
            SYN[_t][k] = _f

HINTS = {
    "purchase_orders": {"po", "pos", "purchase", "purchaseorders", "orders"},
    "submittals": {"submittal", "submittals", "submittallog"},
    "fat_register": {"fat", "factory", "acceptance"},
    "equipment_schedule": {"equipment", "equip", "assets", "asset", "equipmentlist"},
    "zones": {"zone", "zones", "laydown", "areas", "rooms", "locations"},
    "tasks": {"tasks", "task", "lookahead", "activities", "activity"},
    "project": {"project", "meta", "metadata"},
}

_BLANK = {"", "-", "--", "n/a", "na", "null", "none", "nil"}


# ------------------------------------------------------------------ value parsing (never guesses)
def sval(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    s = str(v).strip()
    return None if s.lower() in _BLANK else s


_NUM = re.compile(r"^\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*([A-Za-z%/ ]*)\s*$")


def parse_number(v: Any) -> tuple[float | None, str | None, bool]:
    """(value, unit, ok). ok=False means a non-blank value that is not a number (an error, never coerced)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v), None, True
    s = sval(v)
    if s is None:
        return None, None, True
    m = _NUM.match(s)
    if not m:
        return None, None, False
    return float(m.group(1).replace(",", "")), (m.group(2).strip() or None), True


def parse_bool(v: Any) -> tuple[bool | None, bool]:
    if isinstance(v, bool):
        return v, True
    s = sval(v)
    if s is None:
        return None, True
    k = s.lower()
    if k in ("y", "yes", "true", "t", "1", "x"):
        return True, True
    if k in ("n", "no", "false", "f", "0"):
        return False, True
    return None, False


_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%b %d, %Y")


def parse_date(v: Any) -> tuple[str | None, bool]:
    """ISO string or None. Ambiguous numeric forms like 03/04/2026 are refused (never guess day/month order)."""
    s = sval(v)
    if s is None:
        return None, True
    try:
        datetime.fromisoformat(s)
        return s, True
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat(), True
        except ValueError:
            continue
    return None, False


def split_list(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if sval(x)]
    s = sval(v)
    if s is None:
        return []
    return [p.strip() for p in re.split(r"[|;,\n]", s) if p.strip()]


def rev_label(v: Any) -> str | None:
    s = sval(v)
    if s is None:
        return None
    m = re.fullmatch(r"(?i)(?:r|rev|revision)?[\s.\-_]*(\d+)", s)
    return f"R{int(m.group(1))}" if m else s.upper()


def rev_order(v: Any) -> int | None:
    """Ordinal of a PO / change-order revision: blank / 'orig' -> 0, 'CO-2' / 'Rev 2' / 'R2' / '2' -> 2. None = unparseable."""
    s = sval(v)
    if s is None or s.lower() in ("orig", "original", "base", "initial"):
        return 0
    m = re.search(r"(\d+)\s*$", s)
    return int(m.group(1)) if m else None


def _num_str(x: float | None) -> str | None:
    if x is None:
        return None
    return str(int(x)) if float(x).is_integer() else str(x)


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", s).strip("-")[:48] or "project"


# ------------------------------------------------------------------ input safety
def safe_input_path(raw: str, roots: Iterable[str | os.PathLike] | None = None) -> Path:
    """Accept only an existing local file/dir. Rejects traversal segments, URLs, UNC/device paths and NUL bytes.
    If SITEPROOF_IMPORT_ROOTS (os.pathsep-separated) is set, the path must also lie inside one of those roots."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096:
        raise ValueError("path must be a non-empty string")
    if "\x00" in raw:
        raise ValueError("path contains a NUL byte")
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]+://", raw):
        raise ValueError("URLs are not accepted; give a local file or directory")
    if raw.startswith(("\\\\", "//")):
        raise ValueError("network (UNC) and device paths are not accepted")
    p = Path(raw)
    if any(part == ".." for part in p.parts):
        raise ValueError("path traversal ('..') is not accepted; give an absolute or plain relative path")
    try:
        rp = p.resolve(strict=True)
    except (FileNotFoundError, OSError) as e:
        raise ValueError(f"path does not exist: {raw}") from e
    if not (rp.is_file() or rp.is_dir()):
        raise ValueError("path is neither a regular file nor a directory")
    env_roots = os.environ.get("SITEPROOF_IMPORT_ROOTS")
    rlist = list(roots or []) + ([r for r in env_roots.split(os.pathsep) if r] if env_roots else [])
    if rlist and not any(rp == Path(r).resolve() or Path(r).resolve() in rp.parents for r in rlist):
        raise ValueError("path is outside the allowed import roots (SITEPROOF_IMPORT_ROOTS)")
    return rp


def expand_inputs(paths: Iterable[str | os.PathLike]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and not f.is_symlink() and len(f.relative_to(p).parts) <= 3:
                    out.append(f.resolve())
        elif p.is_file():
            out.append(p.resolve())
        else:
            raise ValueError(f"path does not exist: {p}")
    seen, uniq = set(), []
    for f in out:
        if f not in seen:
            seen.add(f); uniq.append(f)
    return uniq


def hash_inputs(files: Iterable[Path]) -> str:
    h = hashlib.sha256()
    for f in sorted(files, key=lambda x: x.name.lower()):
        if f.suffix.lower() in SUPPORTED_EXT and f.stat().st_size <= MAX_FILE_BYTES:
            h.update(f.name.encode()); h.update(f.read_bytes())
    return h.hexdigest()


# ------------------------------------------------------------------ the importer
class _Sheet:
    def __init__(self, file: Path, section: str | None, headers: list[str], rows: list[tuple[str, dict[str, Any]]]):
        self.file, self.section, self.headers, self.rows = file, section, headers, rows

    @property
    def label(self) -> str:
        return self.file.name + (f"#{self.section}" if self.section else "")


class Importer:
    def __init__(self, project_id: str | None = None, as_of: str | None = None):
        self.cli_project_id = project_id
        self.cli_as_of = as_of
        self.errors: list[ImportIssue] = []
        self.warnings: list[ImportIssue] = []
        self.dups: list[DuplicateId] = []
        self.dangling: list[DanglingReference] = []
        self.rejected: list[RejectedRow] = []
        self.files: list[FileMapping] = []
        self.rows: dict[str, list[tuple[_Sheet, str, dict[str, Any]]]] = {t: [] for t in SCHEMAS}
        self.pdfs: dict[str, Path] = {}
        self.docindex = None
        self.file_level_failure = False

    # ---- issues
    def err(self, code, msg, file=None, row=None, field=None, value=None, file_level=False):
        self.errors.append(ImportIssue(severity="ERROR", code=code, message=msg, file=file, row=row, field=field, value=None if value is None else str(value)[:200]))
        if file_level:
            self.file_level_failure = True

    def warn(self, code, msg, file=None, row=None, field=None, value=None, severity="WARNING"):
        self.warnings.append(ImportIssue(severity=severity, code=code, message=msg, file=file, row=row, field=field, value=None if value is None else str(value)[:200]))

    def reject(self, sheet: _Sheet, row: str, rtype: str, rid: str | None, codes: list[str]):
        self.rejected.append(RejectedRow(file=sheet.label, row=row, record_type=rtype, record_id=rid, codes=codes))

    # ---- reading
    def read_csv(self, f: Path) -> list[_Sheet]:
        raw = f.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
            self.warn("ENCODING_FALLBACK", "File is not UTF-8; decoded as cp1252. Check non-ASCII characters.", f.name)
        delim = "\t" if f.suffix.lower() == ".tsv" else ","
        try:
            delim = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
        except csv.Error:
            pass
        rd = csv.reader(io.StringIO(text), delimiter=delim)
        headers: list[str] | None = None
        rows: list[tuple[str, dict[str, Any]]] = []
        for rec in rd:
            if headers is None:
                if not any(c.strip() for c in rec):
                    continue
                headers = [c.strip() for c in rec]
                continue
            if not any(c.strip() for c in rec):
                continue
            line = str(rd.line_num)
            if len(rec) > len(headers):
                self.warn("EXTRA_CELLS", f"Row has {len(rec)} cells but the header has {len(headers)}; extra cells ignored.", f.name, line)
            rows.append((line, {h: (rec[i] if i < len(rec) else None) for i, h in enumerate(headers) if h}))
        if headers is None:
            self.err("EMPTY_FILE", "No header row found.", f.name, file_level=True)
            return []
        return [_Sheet(f, None, [h for h in headers if h], rows)]

    def _flatten(self, obj: dict, path: str, parent: dict, f: Path) -> Iterable[tuple[str, dict]]:
        scal = dict(parent)
        kids = None
        for k, v in obj.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                if kids is None:
                    kids = (k, v)
                else:
                    self.warn("NESTED_LIST_IGNORED", f"Second nested list '{k}' at {path} was not flattened.", f.name, path, k)
            elif isinstance(v, list):
                scal[k] = v
            elif isinstance(v, dict):
                for kk, vv in v.items():
                    scal[f"{k} {kk}"] = vv
            else:
                scal[k] = v
        if kids:
            for i, ch in enumerate(kids[1]):
                yield from self._flatten(ch, f"{path}.{kids[0]}[{i}]", scal, f)
        else:
            yield path, scal

    def read_json(self, f: Path) -> list[_Sheet]:
        try:
            data = json.loads(f.read_text(encoding="utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as e:
            self.err("INVALID_JSON", f"Not valid JSON: {e}", f.name, file_level=True)
            return []
        sheets: list[_Sheet] = []

        def sheet(section, items, base):
            rows = []
            for i, it in enumerate(items):
                if not isinstance(it, dict):
                    self.err("NOT_AN_OBJECT", "List element is not a JSON object; skipped.", f.name, f"{base}[{i}]")
                    continue
                rows.extend(self._flatten(it, f"{base}[{i}]", {}, f))
            headers = list(dict.fromkeys(k for _, r in rows for k in r))
            sheets.append(_Sheet(f, section, headers, rows))

        if isinstance(data, list):
            sheet(None, data, "$")
        elif isinstance(data, dict):
            scalars = {k: v for k, v in data.items() if not isinstance(v, (list, dict))}
            for k, v in data.items():
                if isinstance(v, list) and all(isinstance(x, dict) for x in v):
                    sheet(k, v, f"$.{k}")
                elif isinstance(v, dict):
                    sheets.append(_Sheet(f, k, list(v.keys()), [(f"$.{k}", dict(v))]))
            if scalars:
                has_lists = any(isinstance(v, (list, dict)) for v in data.values())
                sheets.append(_Sheet(f, "_meta" if has_lists else None, list(scalars.keys()), [("$", scalars)]))
        else:
            self.err("INVALID_JSON", "Top-level JSON must be an object or a list.", f.name, file_level=True)
        return sheets

    # ---- classification + column mapping
    @staticmethod
    def _hint_types(*names: str | None) -> set[str]:
        toks = set()
        for n in names:
            if n:
                toks |= {t for t in re.split(r"[^a-z0-9]+", n.lower()) if t}
                toks.add(norm_header(n))
        return {t for t, kws in HINTS.items() if toks & kws}

    def _map(self, rtype: str, headers: list[str]) -> tuple[dict[str, str], dict[str, list[str]], list[str]]:
        """-> (source->canonical for unambiguous columns, canonical->[sources] for ambiguous fields, unmapped columns)."""
        by_field: dict[str, list[str]] = {}
        unmapped = []
        for h in headers:
            fld = SYN[rtype].get(norm_header(h))
            if fld:
                by_field.setdefault(fld, []).append(h)
            else:
                unmapped.append(h)
        mapping = {srcs[0]: fld for fld, srcs in by_field.items() if len(srcs) == 1}
        amb = {fld: srcs for fld, srcs in by_field.items() if len(srcs) > 1}
        return mapping, amb, unmapped

    def classify(self, sh: _Sheet) -> tuple[str | None, str]:
        hints = self._hint_types(sh.section) or self._hint_types(sh.file.stem)
        cands = {}
        for t in SCHEMAS:
            mapping, amb, _ = self._map(t, sh.headers)
            mapped = set(mapping.values()) | set(amb)
            req = {f for f, (r, _) in SCHEMAS[t].items() if r}
            cands[t] = (req <= mapped and (bool(req) or len(mapped) >= 2), len(mapped))
        full = [t for t, (ok, _) in cands.items() if ok]
        if len(hints) == 1:
            h = next(iter(hints))
            return h, ("name hint + headers" if h in full else "name hint (required headers missing)")
        if len(full) == 1:
            return full[0], "headers"
        if full:
            best = sorted(full, key=lambda t: -cands[t][1])
            if cands[best[0]][1] > cands[best[1]][1]:
                return best[0], "headers (best match)"
            return None, f"ambiguous: headers fit {best}"
        return None, "no record type matches the headers"

    def ingest_sheet(self, sh: _Sheet) -> None:
        if sh.section == "_meta":        # top-level scalars next to record lists: project metadata or nothing
            mapping, _, unmapped = self._map("project", sh.headers)
            if len(mapping) < 2:
                self.files.append(FileMapping(file=sh.file.name, section=sh.section, record_type=None, detected_by="top-level scalars (ignored)",
                                              unmapped_columns=list(sh.headers), rows_read=1))
                self.warn("IGNORED_METADATA", f"Top-level keys {sh.headers} are not project metadata; not loaded.", sh.label, severity="INFO")
                return
            rtype, how = "project", "top-level scalars"
        else:
            rtype, how = self.classify(sh)
        fm = FileMapping(file=sh.file.name, section=sh.section, record_type=rtype, detected_by=how, rows_read=len(sh.rows))
        self.files.append(fm)
        if rtype is None:
            self.err("UNRECOGNIZED_FILE", f"Cannot tell which record type this is ({how}). Rename the file (e.g. 'purchase_orders.csv') or use standard headers.",
                     sh.label, file_level=True)
            fm.unmapped_columns = list(sh.headers)
            return
        mapping, amb, unmapped = self._map(rtype, sh.headers)
        fm.field_mappings, fm.unmapped_columns = mapping, unmapped
        for fld, srcs in amb.items():
            req = SCHEMAS[rtype][fld][0]
            if req:
                self.err("AMBIGUOUS_COLUMN", f"Columns {srcs} all map to required field '{fld}'; refusing to pick one.", sh.label, field=fld, file_level=True)
            else:
                self.warn("AMBIGUOUS_COLUMN", f"Columns {srcs} all map to '{fld}'; field left unmapped (null).", sh.label, field=fld)
            fm.unmapped_columns += srcs
        missing = [f for f, (r, _) in SCHEMAS[rtype].items() if r and f not in mapping.values() and f not in amb]
        for f in missing:
            syn = ", ".join(SCHEMAS[rtype][f][1][:4])
            self.err("MISSING_REQUIRED_COLUMN", f"Required column for '{f}' not found (accepted headers include: {syn}).", sh.label, field=f, file_level=True)
        if unmapped:
            self.warn("UNMAPPED_COLUMNS", f"Columns not loaded (kept in report): {unmapped}", sh.label)
        if missing or any(SCHEMAS[rtype][f][0] for f in amb):
            fm.rows_rejected = len(sh.rows)
            return
        inv = mapping
        for row_id, raw in sh.rows:
            rec = {fld: raw.get(src) for src, fld in inv.items()}
            self.rows[rtype].append((sh, row_id, rec))
        fm.rows_loaded = len(sh.rows)          # adjusted later for rows rejected during validation

    def _fm(self, sh: _Sheet) -> FileMapping:
        return next(f for f in self.files if f.file == sh.file.name and f.section == sh.section)

    def _reject_row(self, sh, row, rtype, rid, codes):
        self.reject(sh, row, rtype, rid, codes)
        fm = self._fm(sh)
        fm.rows_loaded -= 1
        fm.rows_rejected += 1

    # ---- shared row helpers
    def _req(self, sh, row, rec, fld, rtype) -> str | None:
        v = sval(rec.get(fld))
        if v is None:
            self.err("MISSING_REQUIRED_VALUE", f"'{fld}' is blank.", sh.label, row, fld)
        return v

    def _int(self, sh, row, rec, fld, required=False) -> tuple[int | None, bool]:
        x, unit, ok = parse_number(rec.get(fld))
        if not ok or (x is not None and not float(x).is_integer()):
            self.err("INVALID_NUMBER", f"'{fld}' must be a whole number.", sh.label, row, fld, rec.get(fld))
            return None, False
        if x is None and required:
            self.err("MISSING_REQUIRED_VALUE", f"'{fld}' is blank.", sh.label, row, fld)
            return None, False
        return (int(x) if x is not None else None), True

    def _date(self, sh, row, rec, fld) -> str | None:
        d, ok = parse_date(rec.get(fld))
        if not ok:
            self.warn("DATE_UNPARSEABLE", f"'{fld}' is not an unambiguous date (use ISO YYYY-MM-DD); left null.", sh.label, row, fld, rec.get(fld))
        return d

    def _bool(self, sh, row, rec, fld) -> bool | None:
        b, ok = parse_bool(rec.get(fld))
        if not ok:
            self.warn("BOOL_UNPARSEABLE", f"'{fld}' is not yes/no; left null (treated as unknown, never as yes).", sh.label, row, fld, rec.get(fld))
        return b

    def _spec(self, sh, row, rec, fld) -> str | None:
        x, unit, ok = parse_number(rec.get(fld))
        if not ok:
            self.warn("SPEC_UNPARSEABLE", f"'{fld}' is not numeric; left null.", sh.label, row, fld, rec.get(fld))
            return None
        if fld == "weight_kg" and unit and unit.lower() in ("lb", "lbs"):
            self.warn("UNIT_CONVERTED", "Weight given in lb; converted to kg (x 0.45359237).", sh.label, row, fld, rec.get(fld))
            x = round(x * 0.45359237, 1)
        return _num_str(x)

    # ================================================================ per-type normalisation
    def build_project(self) -> dict:
        meta: dict[str, Any] = {}
        for sh, row, rec in self.rows["project"]:
            for k, v in rec.items():
                if sval(v) is not None:
                    if k in meta and str(meta[k]) != str(v):
                        self.warn("PROJECT_FIELD_CONFLICT", f"'{k}' given twice ({meta[k]!r} vs {v!r}); first kept.", sh.label, row, k)
                    meta.setdefault(k, v)
        pid = self.cli_project_id or sval(meta.get("project_id"))
        if self.cli_project_id and sval(meta.get("project_id")) and sval(meta.get("project_id")) != self.cli_project_id:
            self.warn("PROJECT_ID_OVERRIDDEN", f"--project-id {self.cli_project_id} overrides '{meta.get('project_id')}' from the records.")
        if not pid:
            pid = "IMPORTED"
            self.warn("PROJECT_ID_DEFAULTED", "No project id in the records or arguments; using 'IMPORTED'.")
        as_of = self.cli_as_of or sval(meta.get("as_of"))
        if as_of:
            try:
                datetime.fromisoformat(as_of)
            except ValueError:
                self.err("INVALID_AS_OF", f"as_of {as_of!r} is not ISO-8601.", field="as_of", file_level=True)
                as_of = None
        if not as_of:
            as_of = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.warn("AS_OF_DEFAULTED_TO_NOW", "No records 'as of' date given; using the import time. Evidence ages are measured from it.")
        syn, _ = parse_bool(meta.get("synthetic"))
        return {"project_id": pid, "name": sval(meta.get("name")) or pid, "synthetic": syn, "site": sval(meta.get("site")), "as_of": as_of,
                "units": {"weight": "kg", "voltage": "V", "freq": "Hz"}, "evidence_half_life_hours": dict(DEFAULT_HALF_LIFE),
                "source": "siteproof.importer", "notes": "Imported records. Values are as given in the source files; nulls are missing in the source."}

    def build_zones(self) -> dict[str, dict]:
        zones: dict[str, dict] = {}
        where: dict[str, list[str]] = {}
        kinds = {"gate": "gate", "receiving": "gate", "entry": "gate", "laydown": "laydown", "yard": "laydown", "storage": "laydown",
                 "staging": "staging", "install": "install", "room": "install", "plant room": "install", "plantroom": "install",
                 "electrical room": "install", "mechanical room": "install", "hall": "install"}
        for sh, row, rec in self.rows["zones"]:
            zid = self._req(sh, row, rec, "zone_id", "zones")
            if not zid:
                self._reject_row(sh, row, "zones", None, ["MISSING_REQUIRED_VALUE"]); continue
            where.setdefault(zid, []).append(f"{sh.label}:{row}")
            if zid in zones:
                self.err("DUPLICATE_ID", f"Zone {zid} defined again; first definition kept.", sh.label, row, "zone_id", zid)
                self._reject_row(sh, row, "zones", zid, ["DUPLICATE_ID"]); continue
            k_raw = sval(rec.get("kind"))
            kind = kinds.get(k_raw.lower()) if k_raw else None
            if k_raw and not kind:
                kind = k_raw.lower()
                self.warn("UNKNOWN_ZONE_KIND", f"Zone kind {k_raw!r} is not gate/laydown/staging/install; kept as-is (not used for laydown assignment).", sh.label, row, "kind", k_raw)
            if not k_raw:
                self.warn("MISSING_VALUE", f"Zone {zid} has no kind; it will not be used for gate or laydown decisions.", sh.label, row, "kind")
            cov, crane = self._bool(sh, row, rec, "covered"), self._bool(sh, row, rec, "crane_reach")
            for f_, v_ in (("covered", cov), ("crane_reach", crane)):
                if v_ is None and kind in ("laydown", "staging"):
                    self.warn("MISSING_VALUE", f"Laydown zone {zid} has no '{f_}' value; treated as unknown (never as yes).", sh.label, row, f_)
            cap, _, ok = parse_number(rec.get("capacity"))
            if not ok:
                self.warn("SPEC_UNPARSEABLE", "'capacity' is not numeric; left null.", sh.label, row, "capacity", rec.get("capacity"))
            zones[zid] = {"zone_id": zid, "name": sval(rec.get("name")) or zid, "floor": sval(rec.get("floor")), "kind": kind, "covered": cov,
                          "crane_reach": crane, "capacity": _num_str(cap), "aliases": [a for a in split_list(rec.get("aliases")) if a != zid],
                          "source": f"{sh.label}:{row}"}
        for zid, occ in where.items():
            if len(occ) > 1:
                self.dups.append(DuplicateId(record_type="zone", id=zid, occurrences=occ, resolution="first kept, later rows rejected"))
        # placard aliases must point at one zone only
        owner: dict[str, str] = {}
        for zid, z in zones.items():
            for a in list(z["aliases"]):
                k = norm_header(a)
                if k in owner and owner[k] != zid or norm_header(a) in {norm_header(x) for x in zones if x != zid}:
                    self.warn("ALIAS_CONFLICT", f"Placard alias {a!r} is claimed by more than one zone; dropped from {zid}.", field="aliases", value=a)
                    z["aliases"].remove(a)
                else:
                    owner[k] = zid
        return zones

    def build_pos(self, as_of: str) -> tuple[dict[str, dict], list[dict], list[dict]]:
        as_of_d = datetime.fromisoformat(as_of).date()
        groups: dict[tuple[str, int], list[tuple]] = {}
        for sh, row, rec in self.rows["purchase_orders"]:
            codes = []
            po = self._req(sh, row, rec, "po_id", "purchase_orders")
            ln, ok_ln = self._int(sh, row, rec, "line_no", required=True)
            sku = sval(rec.get("sku"))
            qty, ok_q = self._int(sh, row, rec, "qty_ordered")
            recd, ok_r = self._int(sh, row, rec, "qty_received_prior")
            tol, _, ok_t = parse_number(rec.get("tolerance_pct"))
            if not ok_t:
                self.err("INVALID_NUMBER", "'tolerance_pct' must be numeric.", sh.label, row, "tolerance_pct", rec.get("tolerance_pct"))
            if not po:
                codes.append("MISSING_REQUIRED_VALUE")
            if not ok_ln:
                codes.append("INVALID_LINE_NO")
            if not (ok_q and ok_r and ok_t):
                codes.append("INVALID_NUMBER")
            if qty is not None and qty < 0 or recd is not None and recd < 0:
                self.err("NEGATIVE_QUANTITY", "Quantities cannot be negative.", sh.label, row, "qty_ordered"); codes.append("NEGATIVE_QUANTITY")
            rorder = rev_order(rec.get("revision"))
            if rorder is None:
                self.err("REVISION_UNPARSEABLE", "Revision label has no number; cannot order change orders.", sh.label, row, "revision", rec.get("revision"))
                codes.append("REVISION_UNPARSEABLE")
            if codes:
                self._reject_row(sh, row, "purchase_orders", f"{po} line {ln}" if po else None, codes); continue
            ser, ok_s = parse_bool(rec.get("serialized"))
            if not ok_s:
                self.warn("BOOL_UNPARSEABLE", "'serialized' is not yes/no; left null.", sh.label, row, "serialized", rec.get("serialized"))
            groups.setdefault((po, ln), []).append(dict(
                sheet=sh, row=row, order=rorder, revision=sval(rec.get("revision")) or "0", effective=self._date(sh, row, rec, "effective_date"),
                vendor=sval(rec.get("vendor")), sku=sku, description=sval(rec.get("description")), qty_ordered=qty, uom=sval(rec.get("uom")),
                promised_date=self._date(sh, row, rec, "promised_date"), tolerance_pct=tol, model=sval(rec.get("model")), serialized=ser,
                submittal_id=sval(rec.get("submittal_id")), qty_received_prior=recd, received_serials=split_list(rec.get("received_serials")),
                received_date=self._date(sh, row, rec, "received_date"), storage_class=_storage_class(rec.get("storage_class"))))
        pos: dict[str, dict] = {}
        receipts: list[dict] = []
        revs_used: list[dict] = []
        line_fields = ("sku", "description", "qty_ordered", "uom", "promised_date", "tolerance_pct", "model", "serialized", "submittal_id", "vendor", "storage_class")
        tol_defaulted = False
        for (po, ln), revs in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            revs.sort(key=lambda r: r["order"])
            orders = [r["order"] for r in revs]
            if len(set(orders)) != len(orders):
                occ = [f"{r['sheet'].label}:{r['row']}" for r in revs]
                self.dups.append(DuplicateId(record_type="po_line_revision", id=f"{po} line {ln}", occurrences=occ, resolution="line rejected: two rows claim the same revision"))
                for r in revs:
                    self.err("DUPLICATE_ID", f"{po} line {ln} revision {r['revision']} appears more than once; the line is excluded (cannot tell which is authoritative).", r["sheet"].label, r["row"], "revision")
                    self._reject_row(r["sheet"], r["row"], "purchase_orders", f"{po} line {ln}", ["DUPLICATE_ID"])
                continue
            effective, pending = [], []
            for r in revs:
                d = r["effective"]
                if d and datetime.fromisoformat(d).date() > as_of_d:
                    pending.append(r)
                    self.warn("REVISION_NOT_YET_EFFECTIVE", f"{po} line {ln} revision {r['revision']} is effective {d}, after the records date {as_of_d}; not applied.",
                              r["sheet"].label, r["row"], "effective_date", d)
                else:
                    effective.append(r)
            if not effective:
                self.err("NO_EFFECTIVE_REVISION", f"{po} line {ln} has no revision effective on {as_of_d}; line excluded.", revs[0]["sheet"].label, revs[0]["row"])
                for r in revs:
                    self._reject_row(r["sheet"], r["row"], "purchase_orders", f"{po} line {ln}", ["NO_EFFECTIVE_REVISION"])
                continue
            merged: dict[str, Any] = {}
            provided_by: dict[str, str] = {}
            for r in effective:
                for f_ in line_fields:
                    if r[f_] is not None:
                        merged[f_], provided_by[f_] = r[f_], r["revision"]
            used = effective[-1]
            carried = sorted(f_ for f_, rv in provided_by.items() if rv != used["revision"])
            missing_req = [f_ for f_ in ("sku", "qty_ordered") if merged.get(f_) is None]
            if missing_req:
                self.err("MISSING_REQUIRED_VALUE", f"{po} line {ln}: {missing_req} blank in every effective revision; line excluded.", used["sheet"].label, used["row"])
                for r in revs:
                    self._reject_row(r["sheet"], r["row"], "purchase_orders", f"{po} line {ln}", ["MISSING_REQUIRED_VALUE"])
                continue
            if merged.get("tolerance_pct") is None:
                tol_defaulted = True
            history = [{"revision": r["revision"], "effective_date": r["effective"], "effective": r in effective, "qty_ordered": r["qty_ordered"],
                        "sku": r["sku"], "promised_date": r["promised_date"], "source": f"{r['sheet'].label}:{r['row']}"} for r in revs]
            line = {"line_no": ln, "sku": merged["sku"], "model": merged.get("model"), "description": merged.get("description") or "",
                    "qty_ordered": merged["qty_ordered"], "uom": merged.get("uom"), "serialized": merged.get("serialized"),
                    "tolerance_pct": merged.get("tolerance_pct") if merged.get("tolerance_pct") is not None else 0,
                    "asset_tags": [], "submittal_id": merged.get("submittal_id"), "promised_date": merged.get("promised_date"),
                    "storage_class": merged.get("storage_class"),
                    "revision_used": used["revision"], "fields_carried_forward": carried, "revision_history": history,
                    "source": f"{used['sheet'].label}:{used['row']}"}
            hdr = pos.setdefault(po, {"po_id": po, "vendor": None, "project_id": None, "status": None, "lines": [], "_vendors": set()})
            if merged.get("vendor"):
                hdr["_vendors"].add(merged["vendor"])
                hdr["vendor"] = hdr["vendor"] or merged["vendor"]
            hdr["lines"].append(line)
            revs_used.append({"po_id": po, "line_no": ln, "revision_used": used["revision"],
                              "superseded_revisions": [r["revision"] for r in effective[:-1]], "not_yet_effective": [r["revision"] for r in pending],
                              "fields_carried_forward": carried})
            recd = next((r["qty_received_prior"] for r in reversed(revs) if r["qty_received_prior"] is not None), None)
            sers = next((r["received_serials"] for r in reversed(revs) if r["received_serials"]), [])
            rdate = next((r["received_date"] for r in reversed(revs) if r["received_date"]), None)
            if recd:
                if sers and len(sers) != recd:
                    self.warn("RECEIVED_SERIAL_COUNT_MISMATCH", f"{po} line {ln}: {recd} received but {len(sers)} serials listed.", used["sheet"].label, used["row"], "received_serials")
                if recd > merged["qty_ordered"]:
                    self.warn("RECEIVED_EXCEEDS_ORDERED", f"{po} line {ln}: {recd} already received vs {merged['qty_ordered']} ordered (revision {used['revision']}).",
                              used["sheet"].label, used["row"], "qty_received_prior")
                receipts.append({"receipt_id": f"OPENING-{po}-L{ln}", "date": rdate, "gate": None, "po_id": po, "po_line": ln, "qty": recd, "serials": sers,
                                 "zone_id": None, "slip_no": None, "opening_balance": True,
                                 "source": f"received-to-date column, {used['sheet'].label}:{used['row']} (an opening balance, not a gate receipt document)"})
        for po, hdr in pos.items():
            if len(hdr["_vendors"]) > 1:
                self.warn("VENDOR_CONFLICT", f"{po} rows name different vendors {sorted(hdr['_vendors'])}; first kept.", field="vendor")
            if not hdr["vendor"]:
                self.warn("MISSING_VALUE", f"{po} has no vendor value.", field="vendor")
            del hdr["_vendors"]
            hdr["lines"].sort(key=lambda x: x["line_no"])
        if tol_defaulted:
            self.warn("TOLERANCE_DEFAULTED_ZERO", "Some PO lines give no over-delivery tolerance; 0 % (the strictest value) is used.", severity="INFO")
        return pos, receipts, revs_used

    def _doc_index(self):
        if self.docindex is None:
            from .records_index import DocIndex
            self.docindex = DocIndex(Path.cwd())
        return self.docindex

    def _find_pdf(self, name: str, sh: _Sheet) -> Path | None:
        base = Path(name).name.lower()
        if base in self.pdfs:
            return self.pdfs[base]
        cand = (sh.file.parent / name)
        try:
            cand = cand.resolve(strict=True)
        except OSError:
            return None
        if cand.suffix.lower() == ".pdf" and sh.file.parent in cand.parents and cand.stat().st_size <= MAX_FILE_BYTES:
            self.pdfs[cand.name.lower()] = cand
            return cand
        return None

    def build_submittals(self) -> tuple[dict[str, dict], set[str]]:
        approved_map = {"approved": "APPROVED", "approved as noted": "APPROVED", "approved as corrected": "APPROVED", "no exceptions taken": "APPROVED",
                        "net": "APPROVED", "a": "APPROVED", "aan": "APPROVED", "superseded": "SUPERSEDED", "void": "SUPERSEDED", "voided": "SUPERSEDED",
                        "rejected": "REJECTED", "revise and resubmit": "REJECTED", "r and r": "REJECTED", "pending": "PENDING", "submitted": "PENDING",
                        "under review": "PENDING", "in review": "PENDING", "open": "PENDING"}
        revs: dict[tuple[str, str], dict] = {}
        used_pdfs: set[str] = set()
        idx = None
        for sh, row, rec in self.rows["submittals"]:
            sid, rv, model = (self._req(sh, row, rec, k, "submittals") for k in ("submittal_id", "revision", "model"))
            if not (sid and rv and model):
                self._reject_row(sh, row, "submittals", sid, ["MISSING_REQUIRED_VALUE"]); continue
            rv = rev_label(rv)
            r = revs.setdefault((sid, rv), {"submittal_id": sid, "rev": rv, "title": sval(rec.get("title")), "rows": [], "items": [], "file": None,
                                            "status_raw": set(), "approved": set(), "superseded": set()})
            r["rows"].append((sh, row))
            st_raw = sval(rec.get("status"))
            if st_raw:
                r["status_raw"].add(st_raw)
            ap, ok_a = parse_bool(rec.get("approved"))
            sup, ok_s = parse_bool(rec.get("superseded"))
            if not ok_a:
                self.warn("BOOL_UNPARSEABLE", "'approved' is not yes/no; ignored (never read as approval).", sh.label, row, "approved", rec.get("approved"))
            if not ok_s:
                self.warn("BOOL_UNPARSEABLE", "'superseded' is not yes/no; this revision is treated as NOT current.", sh.label, row, "superseded", rec.get("superseded"))
                sup = True
            if ap is not None:
                r["approved"].add(ap)
            if sup is not None:
                r["superseded"].add(sup)
            if any(i["model"] == model for i in r["items"]):
                self.err("DUPLICATE_ID", f"{sid} {rv} lists model {model} twice; second row rejected.", sh.label, row, "model", model)
                self.dups.append(DuplicateId(record_type="submittal_item", id=f"{sid} {rv} {model}", occurrences=[f"{sh.label}:{row}"], resolution="second row rejected"))
                self._reject_row(sh, row, "submittals", sid, ["DUPLICATE_ID"]); continue
            item = {"model": model, "page": None, "voltage_v": self._spec(sh, row, rec, "voltage_v"), "freq_hz": self._spec(sh, row, rec, "freq_hz"),
                    "phases": self._spec(sh, row, rec, "phases"), "capacity": sval(rec.get("capacity")), "weight_kg": None,
                    "manufacturer": sval(rec.get("manufacturer")), "value_sources": {}, "source": f"{sh.label}:{row}"}
            w = self._spec(sh, row, rec, "weight_kg")
            item["weight_kg"] = (int(float(w)) if w is not None and float(w).is_integer() else (float(w) if w is not None else None))
            claimed_page, _, okp = parse_number(rec.get("page"))
            fname = sval(rec.get("file"))
            if fname:
                pdf = self._find_pdf(fname, sh)
                if pdf is None:
                    self.warn("DOCUMENT_NOT_FOUND", f"Submittal document {fname!r} was not supplied; page references for {sid} {rv} stay null.", sh.label, row, "file", fname)
                else:
                    if r["file"] and r["file"] != pdf.name:
                        self.warn("DOCUMENT_CONFLICT", f"{sid} {rv} rows name different PDFs; using {r['file']}.", sh.label, row, "file", fname)
                    r["file"] = r["file"] or pdf.name
            r["items"].append(item)
            item["_claimed_page"] = int(claimed_page) if okp and claimed_page is not None and float(claimed_page).is_integer() else None
            item["_sheet"], item["_row"] = sh, row
        # standalone PDFs not referenced by any record: read submittal items straight from the document text
        idx = self._doc_index()
        referenced = {r["file"].lower() for r in revs.values() if r["file"]}
        for key, pdf in sorted(self.pdfs.items()):
            if key in referenced:
                continue
            items = idx.extract_submittal_items(pdf)
            got = [i for i in items if i.get("submittal_id") and i.get("revision")]
            if not got:
                self.warn("UNREFERENCED_DOCUMENT", "PDF is not referenced by any record and carries no 'Submittal:/Revision:/Model:' item pages; not loaded.", pdf.name)
                continue
            for it in got:
                k = (it["submittal_id"], rev_label(it["revision"]))
                r = revs.get(k)
                if r is None:
                    r = revs[k] = {"submittal_id": k[0], "rev": k[1], "title": it.get("description"), "rows": [], "items": [], "file": pdf.name,
                                   "status_raw": {it["status"]} if it.get("status") else set(), "approved": set(), "superseded": set()}
                    self.warn("SUBMITTAL_FROM_PDF", f"{k[0]} {k[1]} built from PDF text only (no register row).", pdf.name, f"page {it['page']}", severity="INFO")
                r["file"] = r["file"] or pdf.name
                if not any(i["model"] == it["model"] for i in r["items"]):
                    r["items"].append({"model": it["model"], "page": None, "voltage_v": it.get("voltage_v"), "freq_hz": it.get("freq_hz"), "phases": it.get("phases"),
                                       "capacity": it.get("capacity"), "weight_kg": it.get("weight_kg"), "manufacturer": it.get("manufacturer"),
                                       "value_sources": {}, "source": f"{pdf.name} page {it['page']}", "_claimed_page": None, "_sheet": None, "_row": f"page {it['page']}"})
        # resolve statuses and REAL page numbers
        out: dict[str, dict] = {}
        for (sid, rv), r in sorted(revs.items(), key=lambda kv: (kv[0][0], rev_order(kv[0][1]) if rev_order(kv[0][1]) is not None else 10**6, kv[0][1])):
            label = r["rows"][0][0].label if r["rows"] else (r["file"] or "")
            rowref = r["rows"][0][1] if r["rows"] else None
            raw = {s.lower().replace("&", "and") for s in r["status_raw"]}
            mapped = {approved_map.get(s) for s in raw}
            status = None
            if len(raw) > 1 and len(mapped) > 1:
                self.warn("STATUS_CONFLICT", f"{sid} {rv} rows give conflicting statuses {sorted(r['status_raw'])}; treated as not approved.", label, rowref, "status")
                status = "CONFLICT"
            elif raw:
                status = mapped.pop()
                if status is None:
                    status = "UNKNOWN"
                    self.warn("UNRECOGNIZED_STATUS", f"{sid} {rv} status {sorted(r['status_raw'])} is not a recognised approval action; treated as not approved.", label, rowref, "status")
            if r["approved"]:
                flag = (len(r["approved"]) == 1 and True in r["approved"])
                if status is None:
                    status = "APPROVED" if flag else "NOT_APPROVED"
                elif (status == "APPROVED") != flag:
                    self.warn("APPROVAL_CONFLICT", f"{sid} {rv}: status {sorted(r['status_raw'])} contradicts approved flag {sorted(r['approved'])}; treated as not approved.", label, rowref, "approved")
                    status = "CONFLICT"
            if status is None:
                status = "UNKNOWN"
                self.warn("MISSING_VALUE", f"{sid} {rv} has neither a status nor an approved flag; treated as not approved.", label, rowref, "status")
            superseded = True in r["superseded"]
            if superseded:
                status = "SUPERSEDED"
            pdf = self.pdfs.get(r["file"].lower()) if r["file"] else None
            parsed = idx.extract_submittal_items(pdf) if pdf else []
            if pdf:
                used_pdfs.add(pdf.name.lower())
            for it in r["items"]:
                sh, row, claimed = it.pop("_sheet"), it.pop("_row"), it.pop("_claimed_page")
                lab = sh.label if sh else (r["file"] or label)
                if pdf is None:
                    if claimed is not None:
                        self.warn("PAGE_UNVERIFIABLE", f"{sid} {rv} {it['model']}: page {claimed} claimed but no document supplied; page left null (never trusted unseen).", lab, row, "page", claimed)
                    continue
                hits = [p for p in parsed if p.get("model") == it["model"] and (p.get("submittal_id") in (None, sid)) and (p.get("revision") is None or rev_label(p["revision"]) == rv)]
                if hits:
                    pg = hits[0]["page"]
                    if claimed is not None and claimed != pg:
                        self.warn("PAGE_CORRECTED_FROM_PDF", f"{sid} {rv} {it['model']}: record says page {claimed} but the PDF item page is {pg}; using the real page {pg}.", lab, row, "page", claimed)
                    it["page"] = pg
                    for k_ in ("voltage_v", "freq_hz", "phases", "capacity", "weight_kg"):
                        pv = hits[0].get(k_)
                        if pv in (None, ""):
                            continue
                        if it.get(k_) in (None, ""):
                            it[k_] = pv
                            it["value_sources"][k_] = f"pdf page {pg}"
                        elif norm_header(str(it[k_])) != norm_header(str(pv)):
                            self.warn("SPEC_CONFLICT_RECORD_VS_PDF", f"{sid} {rv} {it['model']} {k_}: record {it[k_]!r} vs PDF page {pg} {pv!r}. The document value is what SiteProof cites.",
                                      lab, row, k_, it[k_])
                elif claimed is not None and idx.find_text(pdf, claimed, it["model"]):
                    it["page"] = claimed
                else:
                    self.warn("MODEL_NOT_IN_DOCUMENT", f"{sid} {rv}: model {it['model']} not found on any item page of {pdf.name}" +
                              (f" (record claimed page {claimed})" if claimed else "") + "; page left null.", lab, row, "page", claimed)
                for k_ in ("voltage_v", "freq_hz"):
                    if it.get(k_) in (None, ""):
                        self.warn("MISSING_VALUE", f"{sid} {rv} {it['model']} has no {k_} in the record or the document; spec check will be UNKNOWN.", lab, row, k_)
            s = out.setdefault(sid, {"submittal_id": sid, "title": r["title"], "revisions": []})
            s["title"] = s["title"] or r["title"]
            s["revisions"].append({"rev": rv, "status": status, "status_raw": sorted(r["status_raw"]) or None, "superseded": superseded,
                                   "approved_flag": (sorted(r["approved"]) or [None])[0] if len(r["approved"]) == 1 else None,
                                   "file": r["file"], "items": r["items"]})
        for sid, s in out.items():
            cur = [x for x in s["revisions"] if x["status"] == "APPROVED"]
            if len(cur) > 1:
                self.warn("MULTIPLE_APPROVED_REVISIONS", f"{sid} has several APPROVED, non-superseded revisions {[x['rev'] for x in cur]}; the highest ({cur[-1]['rev']}) is current.", field="revision")
        return out, used_pdfs

    def build_fat(self) -> dict[str, dict]:
        smap = {"signed released": "SIGNED_RELEASED", "signedreleased": "SIGNED_RELEASED", "signed off released": "SIGNED_RELEASED", "released": "SIGNED_RELEASED",
                "conditional hold": "CONDITIONAL_HOLD", "conditionalhold": "CONDITIONAL_HOLD", "conditional": "CONDITIONAL_HOLD", "hold": "CONDITIONAL_HOLD",
                "on hold": "CONDITIONAL_HOLD", "failed": "FAILED", "fail": "FAILED", "rejected": "FAILED"}
        recs: dict[str, dict] = {}
        for sh, row, rec in self.rows["fat_register"]:
            serial = self._req(sh, row, rec, "serial", "fat_register")
            st_raw = self._req(sh, row, rec, "status", "fat_register")
            if not (serial and st_raw):
                self._reject_row(sh, row, "fat_register", serial, ["MISSING_REQUIRED_VALUE"]); continue
            key = re.sub(r"[\s_\-]+", " ", st_raw.lower()).strip()
            status = smap.get(key)
            if status is None:
                status = re.sub(r"[\s\-]+", "_", st_raw.upper())
                self.warn("UNRECOGNIZED_STATUS", f"FAT status {st_raw!r} is not SIGNED_RELEASED / CONDITIONAL_HOLD; kept verbatim (not a release).", sh.label, row, "status", st_raw)
            page, okp = self._int(sh, row, rec, "page")
            rown, okr = self._int(sh, row, rec, "row")
            r = recs.get(serial)
            if r is None:
                r = recs[serial] = {"serial": serial, "tag": sval(rec.get("tag")), "status": status, "status_raw": st_raw, "report_id": sval(rec.get("report_id")),
                                    "page": page if okp else None, "row": rown if okr else None, "open_punch": [], "closed_punch": [],
                                    "source_file": sh.label, "source_row": row, "_rows": [f"{sh.label}:{row}"]}
            else:
                r["_rows"].append(f"{sh.label}:{row}")
                if r["status"] != status:
                    r["_conflict"] = True
                    self.err("FAT_STATUS_CONFLICT", f"Serial {serial} has conflicting FAT statuses ({r['status_raw']!r} vs {st_raw!r}); serial excluded (stays absent, never released).",
                             sh.label, row, "status", st_raw)
            pid, ptxt = sval(rec.get("punch_id")), sval(rec.get("punch_text"))
            if pid or ptxt:
                pst = (sval(rec.get("punch_state")) or "").lower()
                p = {"punch_id": pid, "text": ptxt}
                if pst in ("closed", "done", "complete", "completed", "resolved"):
                    r["closed_punch"].append(p)
                else:
                    if not pst:
                        self.warn("PUNCH_STATE_MISSING", f"Punch {pid or ptxt!r} on {serial} has no state; listed as OPEN.", sh.label, row, "punch_state")
                    r["open_punch"].append(p)
        out = {}
        for serial, r in recs.items():
            if len(r["_rows"]) > 1 and not r["open_punch"] and not r["closed_punch"]:
                self.dups.append(DuplicateId(record_type="fat_serial", id=serial, occurrences=r["_rows"], resolution="merged (same status)" if not r.get("_conflict") else "serial excluded"))
            if r.pop("_conflict", False):
                for loc in r["_rows"]:
                    f_, _, rw = loc.rpartition(":")
                    self.rejected.append(RejectedRow(file=f_, row=rw, record_type="fat_register", record_id=serial, codes=["FAT_STATUS_CONFLICT"]))
                continue
            r.pop("_rows")
            if r["status"] == "SIGNED_RELEASED" and r["open_punch"]:
                self.warn("RELEASED_WITH_OPEN_PUNCH", f"Serial {serial} is SIGNED_RELEASED but lists open punch items; both kept as given for the engine to judge.", r["source_file"], r["source_row"])
            out[serial] = r
        return out

    def build_tasks(self) -> dict[str, dict]:
        smap = {"complete": "COMPLETE", "completed": "COMPLETE", "done": "COMPLETE", "finished": "COMPLETE", "in progress": "IN_PROGRESS", "started": "IN_PROGRESS",
                "wip": "IN_PROGRESS", "ongoing": "IN_PROGRESS", "not started": "NOT_STARTED", "planned": "NOT_STARTED", "open": "NOT_STARTED", "pending": "NOT_STARTED"}
        tasks: dict[str, dict] = {}
        for sh, row, rec in self.rows["tasks"]:
            tid = self._req(sh, row, rec, "task_id", "tasks")
            if not tid:
                self._reject_row(sh, row, "tasks", None, ["MISSING_REQUIRED_VALUE"]); continue
            if tid in tasks:
                self.err("DUPLICATE_ID", f"Task {tid} defined twice; first kept.", sh.label, row, "task_id", tid)
                self.dups.append(DuplicateId(record_type="task", id=tid, occurrences=[tasks[tid]["source"], f"{sh.label}:{row}"], resolution="first kept"))
                self._reject_row(sh, row, "tasks", tid, ["DUPLICATE_ID"]); continue
            st_raw = sval(rec.get("status"))
            status = smap.get(re.sub(r"[\s_\-]+", " ", st_raw.lower()).strip()) if st_raw else None
            if st_raw and not status:
                status = st_raw.upper()
                self.warn("UNRECOGNIZED_STATUS", f"Task status {st_raw!r} not recognised; kept verbatim (never read as COMPLETE).", sh.label, row, "status", st_raw)
            start = self._date(sh, row, rec, "start")
            t = {"task_id": tid, "name": sval(rec.get("name")) or tid, "zone_id": sval(rec.get("zone_id")), "status": status, "start": start,
                 "asset_tags": split_list(rec.get("asset_tags")), "prerequisites": split_list(rec.get("prerequisites")),
                 "irreversible_after": sval(rec.get("irreversible_after")), "rigging_booked": None, "source": f"{sh.label}:{row}"}
            if sval(rec.get("evidence_id")):
                grade = (sval(rec.get("evidence_grade")) or "").upper() or None
                if grade not in (None, "A", "B", "C", "D"):
                    self.warn("INVALID_GRADE", f"Evidence grade {grade!r} is not A-D; left null (evidence not relied on).", sh.label, row, "evidence_grade", grade)
                    grade = None
                ed = self._date(sh, row, rec, "evidence_date")
                if ed is None:
                    self.warn("MISSING_VALUE", f"Evidence {rec.get('evidence_id')} for {tid} has no date; its freshness is unknown.", sh.label, row, "evidence_date")
                t["evidence"] = {"type": "FIELD_REPORT", "id": sval(rec.get("evidence_id")), "date": ed, "grade": grade}
            if sval(rec.get("rigging_booking_id")):
                t["rigging_booked"] = {"booking_id": sval(rec.get("rigging_booking_id")), "start": self._date(sh, row, rec, "rigging_start")}
            tasks[tid] = t
        return tasks

    def build_assets(self, zones, pos, subs, fat, tasks) -> tuple[dict[str, dict], dict[str, dict]]:
        assets: dict[str, dict] = {}
        serial_owner: dict[str, str] = {}
        drawings: dict[str, dict] = {}
        for sh, row, rec in self.rows["equipment_schedule"]:
            tag = self._req(sh, row, rec, "tag", "equipment_schedule")
            if not tag:
                self._reject_row(sh, row, "equipment_schedule", None, ["MISSING_REQUIRED_VALUE"]); continue
            if tag in assets:
                self.err("DUPLICATE_ID", f"Asset tag {tag} appears twice; first kept.", sh.label, row, "tag", tag)
                self.dups.append(DuplicateId(record_type="asset", id=tag, occurrences=[assets[tag]["source"], f"{sh.label}:{row}"], resolution="first kept"))
                self._reject_row(sh, row, "equipment_schedule", tag, ["DUPLICATE_ID"]); continue
            serial = sval(rec.get("serial"))
            if serial and serial in serial_owner:
                self.err("DUPLICATE_SERIAL", f"Serial {serial} is on both {serial_owner[serial]} and {tag}; {tag} rejected.", sh.label, row, "serial", serial)
                self.dups.append(DuplicateId(record_type="asset_serial", id=serial, occurrences=[assets[serial_owner[serial]]["source"], f"{sh.label}:{row}"], resolution="second asset rejected"))
                self._reject_row(sh, row, "equipment_schedule", tag, ["DUPLICATE_SERIAL"]); continue
            po_line, ok = self._int(sh, row, rec, "po_line")
            if not ok:
                self._reject_row(sh, row, "equipment_schedule", tag, ["INVALID_NUMBER"]); continue
            po_id, sku = sval(rec.get("po_id")), sval(rec.get("sku"))
            if po_id and po_line is None and sku and po_id in pos:
                hits = [ln["line_no"] for ln in pos[po_id]["lines"] if norm_header(ln["sku"]) == norm_header(sku)]
                if len(hits) == 1:
                    po_line = hits[0]
                    self.warn("PO_LINE_FROM_SKU", f"{tag}: PO line not given; resolved to {po_id} line {po_line} by vendor SKU {sku}.", sh.label, row, "po_line", severity="INFO")
            a = {"tag": tag, "description": sval(rec.get("description")) or "", "manufacturer": sval(rec.get("manufacturer")), "model": sval(rec.get("model")),
                 "serial": serial, "po_id": po_id, "po_line": po_line, "submittal_id": sval(rec.get("submittal_id")), "submittal_page": None,
                 "voltage_v": self._spec(sh, row, rec, "voltage_v"), "freq_hz": self._spec(sh, row, rec, "freq_hz"), "phases": self._spec(sh, row, rec, "phases"),
                 "capacity": sval(rec.get("capacity")), "weight_kg": self._spec(sh, row, rec, "weight_kg"), "zone_id": sval(rec.get("zone_id")), "grid": sval(rec.get("grid")),
                 "drawing_id": sval(rec.get("drawing_id")), "drawing_sheet": sval(rec.get("drawing_title")), "drawing_rev": sval(rec.get("drawing_rev")),
                 "install_task_id": sval(rec.get("install_task_id")), "fat_report_id": None, "sku": sku, "functional_tag": sval(rec.get("functional_tag")),
                 "_aliases": [x for x in [sval(rec.get("functional_tag")), *split_list(rec.get("aliases")), sku, sval(rec.get("model"))] if x],
                 "_prereqs": split_list(rec.get("prerequisites")), "source": f"{sh.label}:{row}", "source_file": sh.label, "source_row": row}
            for f_ in ("model", "zone_id"):
                if not a[f_]:
                    self.warn("MISSING_VALUE", f"Asset {tag} has no {f_}; checks that need it will be UNKNOWN.", sh.label, row, f_)
            if not serial:
                self.warn("MISSING_VALUE", f"Asset {tag} has no serial; FAT release can never be confirmed for it.", sh.label, row, "serial")
            assets[tag] = a
            if serial:
                serial_owner[serial] = tag
        # alias keys: keep only keys that identify exactly one asset (a shared SKU / model string never names a unit)
        counts: dict[str, set[str]] = {}
        for tag, a in assets.items():
            for al in a["_aliases"]:
                counts.setdefault(norm_header(al), set()).add(tag)
        tag_keys = {norm_header(t): t for t in assets}
        skipped = set()
        for tag, a in assets.items():
            keep = []
            for al in a.pop("_aliases"):
                k = norm_header(al)
                if not k or k == norm_header(tag):
                    continue
                if len(counts[k]) > 1 or (k in tag_keys and tag_keys[k] != tag):
                    skipped.add((al, tuple(sorted(counts[k] | ({tag_keys[k]} if k in tag_keys else set())))))
                    continue
                if al not in keep:
                    keep.append(al)
            a["aliases"] = "|".join(keep)
        for al, owners in sorted(skipped):
            self.warn("NON_UNIQUE_ALIAS", f"Key {al!r} is shared by {list(owners)}; not used as an identity alias (it cannot name one unit).", field="aliases", value=al, severity="INFO")
        # cross references (reported, never repaired by guessing)
        def dang(a, field, value, target, msg):
            self.dangling.append(DanglingReference(record_type="asset", record_id=a["tag"], field=field, value=None if value is None else str(value), target_type=target,
                                                   message=msg, file=a["source_file"], row=a["source_row"]))
        for tag, a in assets.items():
            if a["zone_id"] and a["zone_id"] not in zones:
                dang(a, "zone_id", a["zone_id"], "zone", f"{tag} is assigned to zone {a['zone_id']}, which is not in the zone list.")
            if a["po_id"]:
                if a["po_id"] not in pos:
                    dang(a, "po_id", a["po_id"], "purchase_order", f"{tag} references PO {a['po_id']}, which was not imported.")
                elif a["po_line"] is None or not any(ln["line_no"] == a["po_line"] for ln in pos[a["po_id"]]["lines"]):
                    dang(a, "po_line", a["po_line"], "purchase_order_line", f"{tag} references {a['po_id']} line {a['po_line']}, which does not exist.")
                else:
                    ln = next(ln for ln in pos[a["po_id"]]["lines"] if ln["line_no"] == a["po_line"])
                    ln["asset_tags"].append(tag)
                    if a["sku"] and norm_header(a["sku"]) != norm_header(ln["sku"]):
                        self.warn("SKU_MISMATCH", f"{tag} SKU {a['sku']} differs from {a['po_id']} line {a['po_line']} SKU {ln['sku']}.", a["source_file"], a["source_row"], "sku")
            if a["submittal_id"]:
                s = subs.get(a["submittal_id"])
                if s is None:
                    dang(a, "submittal_id", a["submittal_id"], "submittal", f"{tag} references submittal {a['submittal_id']}, which was not imported.")
                else:
                    cur = [r for r in s["revisions"] if r["status"] == "APPROVED"]
                    it = next((i for i in cur[-1]["items"] if i["model"] == a["model"]), None) if cur else None
                    if cur and it is None:
                        dang(a, "model", a["model"], "submittal_item", f"Current revision {a['submittal_id']} {cur[-1]['rev']} has no item for model {a['model']}.")
                    if it:
                        a["submittal_page"] = it["page"]
            if a["serial"] and a["serial"] in fat:
                a["fat_report_id"] = fat[a["serial"]]["report_id"]
                if fat[a["serial"]].get("tag") and fat[a["serial"]]["tag"] != tag:
                    self.warn("FAT_TAG_MISMATCH", f"FAT register lists serial {a['serial']} as {fat[a['serial']]['tag']}, schedule says {tag}.", field="tag", value=a["serial"])
            if a["drawing_id"]:
                if not a["drawing_rev"]:
                    self.warn("DRAWING_REV_MISSING", f"{tag}: drawing {a['drawing_id']} has no revision; it cannot be cited as a current sheet.", a["source_file"], a["source_row"], "drawing_rev")
                else:
                    d = drawings.setdefault(a["drawing_id"], {"drawing_id": a["drawing_id"], "rev": a["drawing_rev"], "status": None, "title": a["drawing_sheet"] or a["drawing_id"],
                                                               "zone_id": a["zone_id"], "placements": []})
                    if d["rev"] != a["drawing_rev"]:
                        self.warn("DRAWING_REV_CONFLICT", f"Drawing {a['drawing_id']} listed at rev {d['rev']} and rev {a['drawing_rev']}; {tag} not placed on it.", a["source_file"], a["source_row"], "drawing_rev")
                    else:
                        d["placements"].append({"tag": tag, "grid": a["grid"]})
            # install task + prerequisites
            tid = a["install_task_id"]
            if tid:
                t = tasks.get(tid)
                if t is None:
                    t = tasks[tid] = {"task_id": tid, "name": tid, "zone_id": a["zone_id"], "status": None, "start": None, "asset_tags": [], "prerequisites": [],
                                      "irreversible_after": None, "rigging_booked": None, "source": a["source"]}
                    self.warn("TASK_FROM_SCHEDULE_ONLY", f"Install task {tid} of {tag} is not in a task file; created with no status/start (prerequisites stay UNKNOWN until evidenced).",
                              a["source_file"], a["source_row"], "install_task_id")
                if tag not in t["asset_tags"]:
                    t["asset_tags"].append(tag)
                extra = [p for p in a["_prereqs"] if p not in t["prerequisites"]]
                if extra and t["prerequisites"]:
                    self.warn("PREREQUISITE_UNION", f"{tid}: schedule lists prerequisites {extra} not in the task file; all are required (union).", a["source_file"], a["source_row"], "prerequisites")
                t["prerequisites"] += extra
            elif a["_prereqs"]:
                self.warn("PREREQS_WITHOUT_TASK", f"{tag} lists prerequisites but no install task; prerequisites not loaded.", a["source_file"], a["source_row"], "prerequisites")
            a.pop("_prereqs")
        for tid, t in tasks.items():
            for p in t["prerequisites"]:
                if p not in tasks:
                    self.dangling.append(DanglingReference(record_type="task", record_id=tid, field="prerequisites", value=p, target_type="task",
                                                           message=f"{tid} requires {p}, which is not in the schedule (its status will be UNKNOWN).", file=t["source"].rpartition(":")[0], row=t["source"].rpartition(":")[2]))
            if t.get("zone_id") and t["zone_id"] not in zones:
                self.dangling.append(DanglingReference(record_type="task", record_id=tid, field="zone_id", value=t["zone_id"], target_type="zone",
                                                       message=f"{tid} zone {t['zone_id']} is not in the zone list.", file=t["source"].rpartition(":")[0], row=t["source"].rpartition(":")[2]))
        for po, hdr in pos.items():
            for ln in hdr["lines"]:
                if not ln["asset_tags"]:
                    known = any(a["sku"] and norm_header(a["sku"]) == norm_header(ln["sku"]) for a in assets.values())
                    self.dangling.append(DanglingReference(record_type="purchase_order_line", record_id=f"{po} line {ln['line_no']}", field="sku", value=ln["sku"], target_type="asset",
                                                           message=f"SKU {ln['sku']} maps to no scheduled asset" + (" on this PO line" if known else "") + " (normal for bulk/accessory items; serials cannot be checked).",
                                                           file=ln["source"].rpartition(":")[0], row=ln["source"].rpartition(":")[2]))
                if ln["model"] is None:
                    models = {assets[t]["model"] for t in ln["asset_tags"] if assets[t]["model"]}
                    if len(models) == 1:
                        ln["model"] = models.pop()
                        ln["model_source"] = "equipment schedule (linked assets)"
                if ln["serialized"] is None:
                    linked = [assets[t] for t in ln["asset_tags"]]
                    ln["serialized"] = bool(linked) and all(x["serial"] for x in linked)
                    ln["serialized_source"] = "derived: every linked scheduled asset has a serial" if ln["serialized"] else "derived: no serial-tracked asset linked"
                if ln["submittal_id"] is None:
                    sids = {assets[t]["submittal_id"] for t in ln["asset_tags"] if assets[t]["submittal_id"]}
                    if len(sids) == 1:
                        ln["submittal_id"] = sids.pop()
                elif ln["submittal_id"] not in subs:
                    self.dangling.append(DanglingReference(record_type="purchase_order_line", record_id=f"{po} line {ln['line_no']}", field="submittal_id", value=ln["submittal_id"],
                                                           target_type="submittal", message=f"Submittal {ln['submittal_id']} was not imported.",
                                                           file=ln["source"].rpartition(":")[0], row=ln["source"].rpartition(":")[2]))
        for serial, f in fat.items():
            if serial not in serial_owner:
                self.dangling.append(DanglingReference(record_type="fat_register", record_id=serial, field="serial", value=serial, target_type="asset",
                                                       message=f"FAT serial {serial} matches no scheduled asset.", file=f["source_file"], row=f["source_row"]))
        return assets, drawings

    # ================================================================ orchestration
    def run(self, paths: list[Path], out_dir: Path | None) -> ImportReport:
        files = expand_inputs(paths)
        if len(files) > MAX_FILES:
            self.err("TOO_MANY_FILES", f"{len(files)} files; the limit is {MAX_FILES}.", file_level=True)
            files = files[:MAX_FILES]
        total = 0
        loadable = []
        for f in files:
            ext = f.suffix.lower()
            if ext not in SUPPORTED_EXT:
                self.warn("IGNORED_FILE", f"Unsupported file type {ext!r}; not read.", f.name, severity="INFO")
                continue
            size = f.stat().st_size
            if size > MAX_FILE_BYTES:
                self.err("FILE_TOO_LARGE", f"{size} bytes exceeds the {MAX_FILE_BYTES} byte limit.", f.name, file_level=True)
                continue
            total += size
            if total > MAX_TOTAL_BYTES:
                self.err("INPUT_TOO_LARGE", f"Inputs exceed {MAX_TOTAL_BYTES} bytes in total.", f.name, file_level=True)
                break
            loadable.append(f)
        sha = hash_inputs(loadable)
        for f in loadable:
            if f.suffix.lower() == ".pdf":
                if f.name.lower() in self.pdfs and self.pdfs[f.name.lower()] != f:
                    self.err("DUPLICATE_DOCUMENT_NAME", f"Two PDFs named {f.name}; cannot tell which one records refer to.", f.name, file_level=True)
                self.pdfs[f.name.lower()] = f
                continue
            sheets = self.read_csv(f) if f.suffix.lower() in (".csv", ".tsv") else self.read_json(f)
            for sh in sheets:
                self.ingest_sheet(sh)
        project = self.build_project()
        zones = self.build_zones()
        pos, receipts, revs_used = self.build_pos(project["as_of"])
        subs, used_pdfs = self.build_submittals()
        fat = self.build_fat()
        tasks = self.build_tasks()
        assets, drawings = self.build_assets(zones, pos, subs, fat, tasks)
        for po in pos.values():
            po["project_id"] = project["project_id"]
        for f in self.pdfs.values():
            if f.name.lower() in used_pdfs:
                self.files.append(FileMapping(file=f.name, record_type="document", detected_by="PDF referenced by submittal records / read with PyMuPDF",
                                              rows_read=self._doc_index().page_count(f), rows_loaded=self._doc_index().page_count(f)))
        # receipts' serials must belong to the same PO line's assets (never attach custody to an unknown unit)
        for r in receipts:
            known = {assets[t]["serial"] for t in next((ln["asset_tags"] for ln in pos[r["po_id"]]["lines"] if ln["line_no"] == r["po_line"]), []) if assets[t]["serial"]}
            bad = [s for s in r["serials"] if s not in known]
            if bad:
                self.warn("RECEIVED_SERIAL_UNKNOWN", f"{r['po_id']} line {r['po_line']}: received serials {bad} are not scheduled on that line; quantity kept, serial custody not recorded.",
                          field="received_serials")
                r["serials"] = [s for s in r["serials"] if s in known]
        absent = sorted(a["serial"] for a in assets.values() if a["serial"] and a["serial"] not in fat)
        counts = {"zones": len(zones), "purchase_orders": len(pos), "po_lines": sum(len(p["lines"]) for p in pos.values()), "prior_receipts": len(receipts),
                  "submittals": len(subs), "submittal_revisions": sum(len(s["revisions"]) for s in subs.values()), "fat_serials": len(fat), "assets": len(assets),
                  "drawings": len(drawings), "tasks": len(tasks), "documents": len(used_pdfs)}
        if not assets:
            self.err("NO_ASSETS", "No equipment schedule rows were loaded; nothing can be identified against this project.", file_level=True)
        if not zones:
            self.err("NO_ZONES", "No zones were loaded; locations cannot be checked.", file_level=True)
        rep = ImportReport(status="OK", project_id=project["project_id"], input_sha256=sha, counts=counts, files=self.files,
                           unmapped_columns={fm.file + (f"#{fm.section}" if fm.section else ""): fm.unmapped_columns for fm in self.files if fm.unmapped_columns},
                           validation_errors=self.errors, warnings=self.warnings, duplicate_ids=self.dups, dangling_references=self.dangling, rejected_rows=self.rejected,
                           po_revisions_used=revs_used, current_submittal_revisions={sid: ([r["rev"] for r in s["revisions"] if r["status"] == "APPROVED"] or [None])[-1] for sid, s in subs.items()},
                           assets_without_fat_record=absent,
                           notes=["The importer parses and normalises only; it makes no compliance decision.",
                                  "Rows listed in rejected_rows are NOT in the store.", "Nulls are values missing in the source; nothing was filled in."])
        if not self.file_level_failure and out_dir is not None:
            try:
                self.write(Path(out_dir), project, zones, pos, receipts, subs, fat, drawings, tasks, assets, used_pdfs)
                rep.out_dir = str(Path(out_dir).resolve())
                from .store import Store
                Store(out_dir)                             # the store must load exactly as the engine will load it
            except Exception as e:  # noqa: BLE001 - report, never crash the caller
                self.err("STORE_WRITE_OR_LOAD_FAILED", f"{type(e).__name__}: {e}", file_level=True)
        rep.validation_errors, rep.warnings = self.errors, self.warnings
        if self.file_level_failure:
            rep.status = "FAILED"
        elif self.errors or any(w.severity == "WARNING" for w in self.warnings) or self.dangling or self.dups or self.rejected:
            rep.status = "OK_WITH_WARNINGS"
        if out_dir is not None and rep.out_dir:
            (Path(out_dir) / "import_report.json").write_text(rep.model_dump_json(indent=1), encoding="utf-8")
        return rep

    def write(self, out: Path, project, zones, pos, receipts, subs, fat, drawings, tasks, assets, used_pdfs) -> None:
        if out.exists():
            if not out.is_dir():
                raise ValueError(f"{out} exists and is not a directory")
            own = (out / "import_report.json").exists()
            if any(out.iterdir()) and not own:
                raise ValueError(f"{out} is not empty and is not a previous SiteProof import directory; refusing to overwrite it")
            for name in OUTPUT_FILES:
                (out / name).unlink(missing_ok=True)
            if (out / "documents").exists():
                shutil.rmtree(out / "documents")
        out.mkdir(parents=True, exist_ok=True)

        def dump(name, obj):
            (out / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        dump("project.json", project)
        dump("zones.json", list(zones.values()))
        dump("purchase_orders.json", list(pos.values()))
        dump("prior_receipts.json", receipts)
        dump("submittals.json", list(subs.values()))
        dump("fat_register.json", list(fat.values()))
        dump("drawings.json", list(drawings.values()))
        dump("schedule.json", {"as_of": project["as_of"], "tasks": list(tasks.values())})
        dump("supplier_history.json", {"synthetic": project.get("synthetic"), "unit": "days_from_shortage_report_to_replacement_arrival", "series": {},
                                       "note": "No supplier lead-time history imported: shortage forecasts will abstain."})
        with open(out / "equipment_schedule.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=ASSET_COLUMNS, extrasaction="ignore")
            w.writeheader()
            for a in assets.values():
                w.writerow({k: ("" if a.get(k) is None else a.get(k)) for k in ASSET_COLUMNS})
        if used_pdfs:
            (out / "documents").mkdir(exist_ok=True)
            for key in used_pdfs:
                shutil.copy2(self.pdfs[key], out / "documents" / self.pdfs[key].name)


def import_records(paths: Iterable[str | os.PathLike], out_dir: str | os.PathLike | None, project_id: str | None = None,
                   as_of: str | None = None) -> ImportReport:
    """Import external records into `out_dir` (normalised, Store-loadable). Returns the ImportReport; never raises on bad data."""
    imp = Importer(project_id=project_id, as_of=as_of)
    try:
        return imp.run([Path(p) for p in paths], Path(out_dir) if out_dir is not None else None)
    except ValueError as e:
        imp.err("INPUT_REJECTED", str(e), file_level=True)
        return ImportReport(status="FAILED", project_id=project_id, validation_errors=imp.errors, warnings=imp.warnings, files=imp.files)


# ------------------------------------------------------------------ CLI
def _print_summary(rep: ImportReport) -> None:
    print(f"status: {rep.status}   project: {rep.project_id}   out: {rep.out_dir}")
    print("counts: " + ", ".join(f"{k}={v}" for k, v in rep.counts.items()))
    print(f"errors: {len(rep.validation_errors)}  warnings: {sum(w.severity == 'WARNING' for w in rep.warnings)}  "
          f"rejected rows: {len(rep.rejected_rows)}  duplicates: {len(rep.duplicate_ids)}  dangling refs: {len(rep.dangling_references)}")
    for e in rep.validation_errors:
        print(f"  ERROR {e.code} [{e.file}{':' + e.row if e.row else ''}{' ' + e.field if e.field else ''}] {e.message}")
    for w in rep.warnings:
        if w.severity == "WARNING":
            print(f"  WARN  {w.code} [{w.file or '-'}{':' + w.row if w.row else ''}] {w.message}")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        from .server import main as serve
        sys.argv = [sys.argv[0], *argv[1:]]
        serve()
        return 0
    if argv and argv[0] == "import":
        argv = argv[1:]
    ap = argparse.ArgumentParser(prog="siteproof import", description="Import external project records (CSV/JSON/PDF) into a SiteProof project directory.")
    ap.add_argument("paths", nargs="+", help="files or directories to import")
    ap.add_argument("--out", required=True, help="output project directory (Store-loadable)")
    ap.add_argument("--project-id", default=None)
    ap.add_argument("--as-of", default=None, help="ISO-8601 'records as of' time (overrides the records)")
    ap.add_argument("--report", default=None, help="also write the ImportReport JSON here")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    try:
        ins = [safe_input_path(p) for p in a.paths]
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    rep = import_records(ins, a.out, a.project_id, a.as_of)
    if a.report:
        Path(a.report).write_text(rep.model_dump_json(indent=1), encoding="utf-8")
    if not a.quiet:
        _print_summary(rep)
    return 1 if rep.status == "FAILED" else 0


if __name__ == "__main__":
    raise SystemExit(main())


def _storage_class(v) -> str | None:
    """Optional PO column -> indoor_dry | covered | outdoor_ok. Unrecognised text stays None (unknown is never 'outdoor_ok')."""
    t = re.sub(r"[^a-z]", "", str(v or "").lower())
    if not t:
        return None
    if t in ("indoordry", "indoor", "dry", "climatecontrolled", "conditioned"):
        return "indoor_dry"
    if t in ("covered", "undercover", "sheltered", "moisturesensitive", "yes", "true"):
        return "covered"
    if t in ("outdoorok", "outdoor", "open", "outside", "none", "no", "false"):
        return "outdoor_ok"
    return None
