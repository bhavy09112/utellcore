"""Project record store: the 'what Amber already knows' side. Loads the Helios records, builds the alias graph,
reads submittal specs from the PDFs when a DocIndex is available, and re-resolves every citation."""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .schemas import Citation
from .util import alnum_key, confusable_key

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "helios"


def _load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


class Store:
    def __init__(self, data_dir: Path | str | None = None, use_documents: bool = True):
        self.dir = Path(data_dir or os.environ.get("SITEPROOF_DATA") or DEFAULT_DATA)
        d = self.dir
        self.project = _load(d / "project.json")
        self.zones = {z["zone_id"]: z for z in _load(d / "zones.json")}
        self.pos = {p["po_id"]: p for p in _load(d / "purchase_orders.json")}
        self.prior_receipts = _load(d / "prior_receipts.json")
        self.submittals = {s["submittal_id"]: s for s in _load(d / "submittals.json")}
        self.fat = {f["serial"]: f for f in _load(d / "fat_register.json")}
        self.drawings = {x["drawing_id"]: x for x in _load(d / "drawings.json")}
        sched = _load(d / "schedule.json")
        self.tasks = {t["task_id"]: t for t in sched["tasks"]}
        self.supplier_history = _load(d / "supplier_history.json")
        # optional Milestone-3 records (an imported project may not have them: empty, never invented)
        self.change_orders = {c["co_id"]: c for c in (_load(d / "change_orders.json") if (d / "change_orders.json").is_file() else [])}
        self.bridge = {b["bridge_id"]: b for b in (_load(d / "alias_bridge.json") if (d / "alias_bridge.json").is_file() else [])}
        with open(d / "equipment_schedule.csv", newline="", encoding="utf-8") as f:
            self.assets = {r["tag"]: r for r in csv.DictReader(f)}
        self.as_of = datetime.fromisoformat(self.project["as_of"])
        self.docs = None
        if use_documents:
            try:  # worker-A document index (PyMuPDF). Optional: falls back to JSON records.
                from .records_index import DocIndex
                docdir = d / "documents"
                if docdir.exists():
                    self.docs = DocIndex(docdir)
            except Exception:  # noqa: BLE001 - never let an optional index break the server
                self.docs = None
        self._index()

    # ------------------------------------------------------------------ indexes
    def _index(self) -> None:
        self.by_serial = {a["serial"]: a for a in self.assets.values() if a.get("serial")}   # imported rows may lack a serial
        self.alias_to_tag: dict[str, str] = {}
        for tag, a in self.assets.items():
            for al in [tag, *[x for x in (a.get("aliases") or "").split("|") if x]]:
                self.alias_to_tag[alnum_key(al)] = tag
        self.twins: dict[str, list[str]] = {}
        for tag, a in self.assets.items():
            if a.get("serial"):
                self.twins.setdefault(confusable_key(a["serial"]), []).append(tag)
        self.zone_alias: dict[str, str] = {}
        for zid, z in self.zones.items():
            for al in [zid, *z.get("aliases", [])]:
                self.zone_alias[alnum_key(al)] = zid
        self.po_line: dict[tuple[str, int], dict] = {}
        self.sku_index: dict[str, tuple[str, int]] = {}
        for pid, po in self.pos.items():
            for ln in po["lines"]:
                self.po_line[(pid, ln["line_no"])] = ln
                self.sku_index.setdefault(alnum_key(ln["sku"]), (pid, ln["line_no"]))
        self.model_assets: dict[str, list[str]] = {}
        for tag, a in self.assets.items():
            self.model_assets.setdefault(a["model"], []).append(tag)
        self.serial_to_tag = {s: a["tag"] for s, a in self.by_serial.items()}
        # alias bridge: exact alnum key of every identifier spelling -> (bridge_id, field, spelling as written in the record)
        self.bridge_keys: dict[str, tuple[str, str, str]] = {}
        for bid, b in self.bridge.items():
            for fld in ("engineering_model", "vendor_skus", "factory_models"):
                vals = b.get(fld) or []
                for v in ([vals] if isinstance(vals, str) else vals):
                    self.bridge_keys.setdefault(alnum_key(v), (bid, fld, v))

    # ------------------------------------------------------------------ Milestone 3 helpers
    def bridge_lookup(self, text: str | None) -> tuple[dict, str, str] | None:
        """Exact (alnum) lookup of a printed model / SKU in the alias bridge -> (row, field, spelling). Never fuzzy."""
        hit = self.bridge_keys.get(alnum_key(text)) if text else None
        return (self.bridge[hit[0]], hit[1], hit[2]) if hit else None

    def bridge_prefix(self, text: str | None) -> list[tuple[dict, str, str]]:
        """Bridge spellings that START with a partial printed string (>= 3 alnum chars) but are longer than it."""
        k = alnum_key(text)
        if len(k) < 3:
            return []
        return [(self.bridge[bid], fld, v) for kk, (bid, fld, v) in self.bridge_keys.items() if kk.startswith(k) and kk != k]

    def storage_class(self, po_id: str | None, line: int | None) -> str | None:
        """Storage requirement of a PO line: indoor_dry | covered | outdoor_ok (None = not on record)."""
        try:
            return (self.po_line.get((po_id, int(line))) or {}).get("storage_class")
        except (TypeError, ValueError):
            return None

    def needs_cover(self, po_id: str | None, line: int | None) -> bool | None:
        sc = self.storage_class(po_id, line)
        return None if sc is None else sc in ("indoor_dry", "covered")

    def superseding_change_order(self, submittal_id: str, old_rev: str) -> dict | None:
        for c in self.change_orders.values():
            af = c.get("affects") or {}
            if af.get("submittal_id") == submittal_id and af.get("superseded_rev") == old_rev:
                return c
        return None

    # ------------------------------------------------------------------ lookups
    def asset_by_key(self, tag: str | None = None, serial: str | None = None) -> dict | None:
        if serial and serial in self.by_serial:
            return self.by_serial[serial]
        if tag and alnum_key(tag) in self.alias_to_tag:
            return self.assets[self.alias_to_tag[alnum_key(tag)]]
        return None

    def current_rev(self, submittal_id: str) -> dict | None:
        s = self.submittals.get(submittal_id)
        if not s:
            return None
        approved = [r for r in s["revisions"] if r["status"] == "APPROVED"]
        return approved[-1] if approved else None

    def submittal_item(self, submittal_id: str, rev: str, model: str) -> tuple[dict | None, str]:
        """Spec attributes for `model` in a submittal revision. Prefers values parsed from the PDF itself."""
        s = self.submittals.get(submittal_id)
        if not s:
            return None, "none"
        r = next((x for x in s["revisions"] if x["rev"] == rev), None)
        if not r:
            return None, "none"
        item = next((i for i in r["items"] if i["model"] == model), None)
        if item is None:
            return None, "none"
        if self.docs is not None and r.get("file"):
            try:
                parsed = [i for i in self.docs.extract_submittal_items(self.dir / "documents" / r["file"]) if i.get("model") == model]
                if parsed:
                    p = parsed[0]
                    merged = dict(item)
                    for k in ("voltage_v", "freq_hz", "capacity", "weight_kg", "page"):
                        if p.get(k) not in (None, ""):
                            merged[k] = p[k]
                    merged["pdf_json_consistent"] = all(str(p.get(k)) == str(item.get(k)) for k in ("voltage_v", "freq_hz", "page"))
                    return merged, "pdf"
            except Exception:  # noqa: BLE001
                pass
        return item, "json"

    def installed_prior_qty(self, po_id: str, line: int) -> int:
        return sum(r["qty"] for r in self.prior_receipts if r["po_id"] == po_id and r["po_line"] == line)

    def drawing_for(self, tag: str) -> tuple[dict | None, dict | None]:
        for d in self.drawings.values():
            for p in d["placements"]:
                if p["tag"] == tag:
                    return d, p
        return None, None

    # ------------------------------------------------------------------ citation builders
    def cite_po(self, po_id: str, line: int | None = None) -> Citation:
        ref = f"Line {line}" + (f" (SKU {self.po_line[(po_id, line)]['sku']})" if (po_id, line) in self.po_line else "") if line else "header"
        return Citation(source_type="PURCHASE_ORDER", id=po_id, ref=ref)

    def cite_submittal(self, sub_id: str, rev: str, page: int, quote: str | None = None) -> Citation:
        return Citation(source_type="SUBMITTAL", id=f"{sub_id} {rev}", ref=f"Page {page}", quote=quote)

    def _fat_register_ref(self, f: dict) -> str | None:
        """Imported FAT rows with no report PDF in documents/ are cited by their register file + row (never an invented page)."""
        if not f.get("source_file"):
            return None
        pdf_ok = f.get("report_id") and f.get("page") and f.get("row") and (self.dir / "documents" / f"{f['report_id']}.pdf").is_file()
        return None if pdf_ok else f"Register {f['source_file']} row {f.get('source_row')}"

    def cite_fat(self, serial: str) -> Citation | None:
        f = self.fat.get(serial)
        if not f:
            return None
        reg = self._fat_register_ref(f)
        if reg:
            return Citation(source_type="FAT_REPORT", id=f.get("report_id") or f["source_file"], ref=f"{reg} (S/N {serial})")
        return Citation(source_type="FAT_REPORT", id=f["report_id"], ref=f"Page {f['page']}, Row {f['row']} (S/N {serial})")

    def cite_drawing(self, tag: str) -> Citation | None:
        d, p = self.drawing_for(tag)
        if not d:
            return None
        return Citation(source_type="DRAWING", id=f"{d['drawing_id']} rev {d['rev']}", ref=f"{d['title']}, grid {p['grid']} (tag {tag})")

    def cite_schedule(self, tag: str) -> Citation:
        return Citation(source_type="EQUIPMENT_SCHEDULE", id="equipment_schedule.csv", ref=f"Row {tag}")

    def cite_task(self, task_id: str) -> Citation:
        t = self.tasks.get(task_id, {})
        return Citation(source_type="SCHEDULE_TASK", id=task_id, ref=t.get("name", ""))

    def cite_zone(self, zone_id: str) -> Citation:
        return Citation(source_type="ZONE", id=zone_id, ref=self.zones.get(zone_id, {}).get("name", ""))

    def cite_change_order(self, co_id: str) -> Citation:
        c = self.change_orders.get(co_id, {})
        af = c.get("affects") or {}
        return Citation(source_type="CHANGE_ORDER", id=co_id, ref=f"supersedes {af.get('submittal_id')} {af.get('superseded_rev')} with {af.get('new_rev')}", quote=c.get("title"))

    def cite_bridge(self, bridge_id: str, field: str, spelling: str) -> Citation:
        b = self.bridge.get(bridge_id, {})
        return Citation(source_type="ALIAS_BRIDGE", id=bridge_id, ref=f"{field}={spelling} -> engineering_model={b.get('engineering_model')}", quote=b.get("source"))

    # ------------------------------------------------------------------ citation integrity gate
    def verify_citation(self, c: Citation, ctx: dict[str, Any] | None = None) -> bool:
        """Re-resolve a citation against the stores/documents. Anything that cannot be resolved is rejected."""
        ctx = ctx or {}
        t = c.source_type
        try:
            if t == "PURCHASE_ORDER":
                if c.id not in self.pos:
                    return False
                if c.ref.startswith("Line "):
                    return (c.id, int(c.ref.split()[1])) in self.po_line
                return True
            if t == "SUBMITTAL":
                sid, rev = c.id.rsplit(" ", 1)
                page = int(c.ref.split()[1])
                s = self.submittals.get(sid)
                r = next((x for x in (s or {"revisions": []})["revisions"] if x["rev"] == rev), None)
                if not r:
                    return False
                items = [i for i in r["items"] if i["page"] == page]
                if not items or not r.get("file"):
                    return False
                if self.docs is not None:
                    return any(self.docs.find_text(self.dir / "documents" / r["file"], page, i["model"]) for i in items)
                return True
            if t == "FAT_REPORT":
                serial = c.ref.split("S/N ")[1].rstrip(")")
                f = self.fat.get(serial)
                if not f:
                    return False
                reg = self._fat_register_ref(f)
                if reg:   # imported register row: must name exactly that register row
                    return c.id == (f.get("report_id") or f["source_file"]) and c.ref == f"{reg} (S/N {serial})"
                if f["report_id"] != c.id:
                    return False
                if self.docs is not None:
                    row = self.docs.fat_row(self.dir / "documents" / f"{f['report_id']}.pdf", f["page"], f["row"])
                    return bool(row) and serial in json.dumps(row)
                return True
            if t == "DRAWING":
                did = c.id.split(" rev ")[0]
                d = self.drawings.get(did)
                return bool(d) and d["rev"] == c.id.split(" rev ")[1]
            if t == "EQUIPMENT_SCHEDULE":
                return c.ref.replace("Row ", "") in self.assets
            if t == "SCHEDULE_TASK":
                return c.id in self.tasks
            if t == "FIELD_REPORT":
                return any((tk.get("evidence") or {}).get("id") == c.id for tk in self.tasks.values())
            if t == "ZONE":
                return c.id in self.zones
            if t in ("SITE_PHOTO", "PACKING_SLIP"):
                dims = ctx.get("images", {}).get(c.id)
                if dims is None:
                    return False
                import re as _re
                m = _re.search(r"bbox \[(-?\d+), ?(-?\d+), ?(-?\d+), ?(-?\d+)\]", c.ref)
                if m:
                    x1, y1, x2, y2 = map(int, m.groups())
                    return 0 <= x1 < x2 <= dims[0] and 0 <= y1 < y2 <= dims[1]
                return True
            if t == "ANCHOR":   # decoded QR/AprilTag: must be one of the anchors decoded from that very image in this request
                import re as _re
                m = _re.match(r"((?:ZONE|TAG):[A-Z0-9][A-Z0-9-]{1,30}) \w+ bbox \[(-?\d+), ?(-?\d+), ?(-?\d+), ?(-?\d+)\]$", c.ref)
                dims = ctx.get("images", {}).get(c.id)
                if not m or dims is None:
                    return False
                payload, bbox = m.group(1), [int(v) for v in m.groups()[1:]]
                if not any(p == payload and list(b) == bbox for p, b in ctx.get("anchors", {}).get(c.id, [])):
                    return False
                if payload.startswith("ZONE:") and alnum_key(payload[5:]) not in self.zone_alias:
                    return False
                x1, y1, x2, y2 = bbox
                return 0 <= x1 < x2 <= dims[0] and 0 <= y1 < y2 <= dims[1]
            if t == "TAG_BINDING":   # gate tag binding: must be a TAG_BOUND event in this project's hash-chained ledger
                led = ctx.get("ledger")
                seq = int(c.ref.split("seq ")[1].split(":")[0].split()[0])
                ev = led.event(seq) if led is not None else None
                return bool(ev) and ev["kind"] == "TAG_BOUND" and ev["payload"].get("tag_id") == c.id
            if t == "CHANGE_ORDER":   # must be a loaded change-order row that really supersedes that revision
                co = self.change_orders.get(c.id)
                af = (co or {}).get("affects") or {}
                return bool(co) and c.ref == f"supersedes {af.get('submittal_id')} {af.get('superseded_rev')} with {af.get('new_rev')}"
            if t == "ALIAS_BRIDGE":   # the exact bridge key used must exist in that loaded bridge row
                b = self.bridge.get(c.id)
                left, right = c.ref.split(" -> engineering_model=")
                fld, spelling = left.split("=", 1)
                vals = (b or {}).get(fld)
                vals = [vals] if isinstance(vals, str) else (vals or [])
                return bool(b) and spelling in vals and right == b.get("engineering_model")
            if t == "AUDIO":
                return c.id in ctx.get("audio", {})
            if t == "LEDGER":
                return True
            if t == "SUPPLIER_HISTORY":
                return c.id in self.supplier_history["series"]
        except Exception:  # noqa: BLE001 - malformed citation == unverifiable == rejected
            return False
        return False

    def gate_citations(self, citations: list[Citation], ctx: dict[str, Any] | None = None) -> tuple[list[Citation], int]:
        ok, bad = [], 0
        for c in citations:
            if self.verify_citation(c, ctx):
                c.verified = True
                ok.append(c)
            else:
                bad += 1
        return ok, bad
