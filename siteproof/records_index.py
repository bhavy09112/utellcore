"""Document understanding index for the SYNTHETIC Project Helios paperwork (PyMuPDF).

The engine cites documents as (file, page[, row]); every citation is validated through this module so a verdict can
never point at a page that does not actually say what the verdict claims.

    idx = DocIndex()                                           # data/helios/documents by default (or $SITEPROOF_DOCS)
    idx.find_text("SUB-23-6400_R2.pdf", 4, "Model: HT-AC300")  -> True/False   (page numbers are 1-based)
    idx.extract_submittal_items("SUB-23-6400_R2.pdf")          -> [{model, voltage_v, freq_hz, capacity, weight_kg, revision, page, ...}]
    idx.fat_row("FAT-2026-091.pdf", 11, 3)                     -> {serial, tag, status, report_id, page, row, open_punch, ...}  ({} if absent)
    idx.drawing_info("M-401.pdf")                              -> {drawing_id, rev, title, status, zone_id, placements}

Design rules: absence is never approval. Missing file / page / row / field gives False, {} or None, never a guess and never
an exception for a bad citation. Only horizontal text is used (the diagonal SYNTHETIC watermark is ignored).
"""
from __future__ import annotations

import os
import pathlib
import re
from typing import Any

import pymupdf

DEFAULT_DOCS_DIR = pathlib.Path(__file__).resolve().parents[1] / "data" / "helios" / "documents"

_WS = re.compile(r"\s+")


def _norm(s: str, case_sensitive: bool = False) -> str:
    s = _WS.sub(" ", s).strip()
    return s if case_sensitive else s.casefold()


def _is_horizontal(direction: tuple[float, float]) -> bool:
    return abs(direction[1]) < 0.02 and direction[0] > 0.98


class DocIndex:
    """Lazy, cached, per-page text index over the PDFs in ``docs_dir``."""

    def __init__(self, docs_dir: str | os.PathLike | None = None):
        self.docs_dir = pathlib.Path(docs_dir or os.environ.get("SITEPROOF_DOCS") or DEFAULT_DOCS_DIR)
        self._pages: dict[pathlib.Path, list[str]] = {}
        self._cells: dict[tuple[pathlib.Path, int], list[tuple[float, float, str]]] = {}

    # ------------------------------------------------------------------ file / page access
    def path(self, doc_file: str | os.PathLike) -> pathlib.Path:
        p = pathlib.Path(doc_file)
        return p if p.is_absolute() or p.exists() else self.docs_dir / p

    def exists(self, doc_file: str | os.PathLike) -> bool:
        return self.path(doc_file).is_file()

    def _open(self, doc_file) -> pymupdf.Document | None:
        p = self.path(doc_file)
        if not p.is_file():
            return None
        try:
            return pymupdf.open(p)
        except Exception:                                  # corrupt / not a PDF: treat as absent
            return None

    def pages(self, doc_file: str | os.PathLike) -> list[str]:
        """Plain text of every page (index 0 = page 1). Empty list if the file is missing or unreadable."""
        p = self.path(doc_file)
        if p not in self._pages:
            doc = self._open(p)
            self._pages[p] = [pg.get_text("text") for pg in doc] if doc else []
            if doc:
                doc.close()
        return self._pages[p]

    def page_count(self, doc_file) -> int:
        return len(self.pages(doc_file))

    def page_text(self, doc_file, page: int) -> str:
        """Text of 1-based ``page``; '' when the page does not exist."""
        pg = self.pages(doc_file)
        return pg[page - 1] if isinstance(page, int) and 1 <= page <= len(pg) else ""

    # ------------------------------------------------------------------ text search
    def find_text(self, doc_file, page: int, needle: str, case_sensitive: bool = False) -> bool:
        """True iff ``needle`` occurs on that exact 1-based page (whitespace-normalised; exact characters, no fuzzy match)."""
        if not needle:
            return False
        return _norm(needle, case_sensitive) in _norm(self.page_text(doc_file, page), case_sensitive)

    def find_pages(self, doc_file, needle: str, case_sensitive: bool = False) -> list[int]:
        n = _norm(needle, case_sensitive)
        return [i for i, t in enumerate(self.pages(doc_file), 1) if n and n in _norm(t, case_sensitive)]

    def snippet(self, doc_file, page: int, needle: str, width: int = 80) -> str | None:
        """Short quote around the first hit (for citations); None if not on that page."""
        t = _WS.sub(" ", self.page_text(doc_file, page))
        i = t.casefold().find(_WS.sub(" ", needle).strip().casefold())
        if i < 0 or not needle.strip():
            return None
        return t[max(0, i - width // 2): i + len(needle) + width // 2].strip()

    # ------------------------------------------------------------------ positional cells (horizontal text only)
    def _horizontal_cells(self, doc_file, page: int) -> list[tuple[float, float, str]]:
        """[(x0, y_mid, text)] for horizontal lines of a page; skips the rotated watermark."""
        p = self.path(doc_file)
        key = (p, page)
        if key not in self._cells:
            out: list[tuple[float, float, str]] = []
            doc = self._open(p)
            if doc and 1 <= page <= len(doc):
                for b in doc[page - 1].get_text("dict")["blocks"]:
                    for ln in b.get("lines", []):
                        if not _is_horizontal(ln["dir"]):
                            continue
                        for sp in ln["spans"]:
                            if sp["text"].strip():
                                x0, y0, _, y1 = sp["bbox"]
                                out.append((x0, (y0 + y1) / 2, sp["text"].strip()))
            if doc:
                doc.close()
            self._cells[key] = out
        return self._cells[key]

    def table_rows(self, doc_file, page: int, xmin: float = 0.0, ytol: float = 3.0) -> list[list[str]]:
        """Group horizontal cells into visual rows (top to bottom, each left to right). Cells left of ``xmin`` are ignored."""
        cells = sorted((c for c in self._horizontal_cells(doc_file, page) if c[0] >= xmin), key=lambda c: (c[1], c[0]))
        rows: list[list[tuple[float, float, str]]] = []
        for c in cells:
            if rows and abs(rows[-1][0][1] - c[1]) <= ytol:
                rows[-1].append(c)
            else:
                rows.append([c])
        return [[t for _, _, t in sorted(r, key=lambda c: c[0])] for r in rows]

    # ------------------------------------------------------------------ submittals
    _SUB_FIELDS = {
        "submittal_id": re.compile(r"^Submittal:\s*(SUB-\d+-\d+)\s*$", re.M),
        "revision": re.compile(r"^Revision:\s*(R\d+)\s*$", re.M),
        "status": re.compile(r"^Status:\s*([A-Z_]+)\s*$", re.M),
        "model": re.compile(r"^Model:\s*(\S+)\s*$", re.M),
        "description": re.compile(r"^Description:\s*(.+?)\s*$", re.M),
        "manufacturer": re.compile(r"^Manufacturer:\s*(.+?)\s*$", re.M),
        "voltage_v": re.compile(r"^Voltage:\s*(\d+(?:\.\d+)?)\s*V\s*$", re.M),
        "freq_hz": re.compile(r"^Frequency:\s*(\d+(?:\.\d+)?)\s*Hz\s*$", re.M),
        "phases": re.compile(r"^Phases:\s*(\d+)\s*$", re.M),
        "capacity": re.compile(r"^Capacity:\s*(.+?)\s*$", re.M),
        "weight_kg": re.compile(r"^Weight:\s*(\d+(?:\.\d+)?)\s*kg\s*$", re.M),
    }

    def extract_submittal_items(self, pdf_path) -> list[dict[str, Any]]:
        """One dict per item data page (a page that carries a ``Model:`` line), in page order.

        Keys: model, voltage_v (str, as printed), freq_hz (str), capacity (str, e.g. '300 TR'), weight_kg (int),
        revision, page (1-based), plus submittal_id, status, description, manufacturer, phases (None when not printed).
        """
        items = []
        for i, text in enumerate(self.pages(pdf_path), 1):
            m = self._SUB_FIELDS["model"].search(text)
            if not m:
                continue
            it: dict[str, Any] = {"page": i}
            for k, rx in self._SUB_FIELDS.items():
                mm = rx.search(text)
                it[k] = mm.group(1) if mm else None
            if it["weight_kg"] is not None:
                w = float(it["weight_kg"])
                it["weight_kg"] = int(w) if w.is_integer() else w
            items.append(it)
        return items

    def submittal_item(self, pdf_path, model: str, page: int | None = None) -> dict[str, Any] | None:
        """The item for ``model`` (optionally pinned to ``page``); None if the document does not contain it there."""
        for it in self.extract_submittal_items(pdf_path):
            if it["model"] == model and (page is None or it["page"] == page):
                return it
        return None

    # ------------------------------------------------------------------ FAT reports
    _PUNCH = re.compile(r"Punch\s+(FP-\d+):\s*(.+?)\s*\(S/N\s+(\S+)\)\s*-\s*(OPEN|CLOSED)\b")
    _SERIAL_LIKE = re.compile(r"^[A-Z0-9][A-Z0-9-]{4,}$")

    def fat_punch_items(self, report_pdf, page: int) -> list[dict[str, str]]:
        return [{"punch_id": a, "text": b, "serial": c, "state": d}
                for a, b, c, d in self._PUNCH.findall(_WS.sub(" ", self.page_text(report_pdf, page)))]

    def fat_row(self, report_pdf, page: int, row: int) -> dict[str, Any]:
        """Row ``row`` (1-based, as printed AND as ordered) of the unit release register on ``page``.

        Returns {} when the page/row does not exist, is not a register row, or its printed number disagrees with its position.
        """
        data_rows = []
        for cells in self.table_rows(report_pdf, page):
            if len(cells) >= 4 and cells[0].isdigit() and self._SERIAL_LIKE.match(cells[1]):
                data_rows.append(cells)
        if not isinstance(row, int) or not 1 <= row <= len(data_rows):
            return {}
        cells = data_rows[row - 1]
        if int(cells[0]) != row:
            return {}
        report_id = None
        m = re.search(r"FAT-\d{4}-\d{3}", self.page_text(report_pdf, 1) or "") or re.search(r"FAT-\d{4}-\d{3}", pathlib.Path(report_pdf).name)
        if m:
            report_id = m.group(0)
        serial = cells[1]
        punches = [{"punch_id": p["punch_id"], "text": p["text"]} for p in self.fat_punch_items(report_pdf, page)
                   if p["serial"] == serial and p["state"] == "OPEN"]
        return {
            "report_id": report_id, "page": page, "row": row, "serial": serial, "tag": cells[2],
            "status": re.sub(r"[\s-]+", "_", cells[3].upper()),
            "signoff": cells[4] if len(cells) > 4 else None,
            "remarks": " ".join(cells[5:]) or None,
            "open_punch": punches,
        }

    def fat_rows(self, report_pdf) -> list[dict[str, Any]]:
        """Every register row in the report (all pages), for cross-checking."""
        out = []
        for pg in range(1, self.page_count(report_pdf) + 1):
            r = 1
            while (row := self.fat_row(report_pdf, pg, r)):
                out.append(row); r += 1
        return out

    # ------------------------------------------------------------------ drawings
    _KEY_ROW = re.compile(r"^((?:[A-Z]+-)+\w+)\s+([A-Z]\d{1,2})\s+(.*)$")

    def drawing_info(self, doc_file) -> dict[str, Any]:
        """Title-block fields and equipment placements of a drawing sheet PDF ({} if unreadable)."""
        w = None
        doc = self._open(doc_file)
        if not doc or not len(doc):
            return {}
        w = doc[0].rect.width
        doc.close()
        info: dict[str, Any] = {"placements": []}
        for cells in self.table_rows(doc_file, 1, xmin=0.77 * w):
            line = " ".join(cells)
            for key, field in (("DRAWING NO:", "drawing_id"), ("REV:", "rev"), ("TITLE:", "title"), ("STATUS:", "status"), ("ZONE:", "zone_id")):
                if line.startswith(key):
                    info[field] = line[len(key):].strip()
            m = self._KEY_ROW.match(line)
            if m:
                info["placements"].append({"tag": m.group(1), "grid": m.group(2)})
        return info if "drawing_id" in info else {}


_default: DocIndex | None = None


def default_index() -> DocIndex:
    global _default
    if _default is None:
        _default = DocIndex()
    return _default
