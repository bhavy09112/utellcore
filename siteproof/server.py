"""utellcore MCP server: the agent Amber calls. `uv run python -m siteproof.server` (stdio) or `--http` (streamable HTTP).

Every tool returns a typed pydantic model, so MCP clients receive a JSON outputSchema + structuredContent.
"""
from __future__ import annotations

import argparse
import json
from typing import Literal

try:                                    # MCP python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    _SDK2 = True
except ImportError:                     # SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    _SDK2 = False

from .engine import Engine
from .schemas import (DeliveryResult, EvidenceItem, EvidencePackResult, HandoffItem, HandoffList, ImportReport, InstallResult, NoteResult,
                      QueryResult)

INSTRUCTIONS = """utellcore gives Amber eyes and ears on the job site. It reads photos/paperwork/voice notes, then DETERMINISTICALLY
reconciles them with the project records. Verdicts: PROCEED | PROCEED_WITH_NOTES | HOLD | NEEDS_HUMAN_REVIEW.
Missing evidence is never approval. Every check cites its source (PO line, submittal page, FAT row, drawing grid, photo bbox, audio seconds).
Only synthetic device/driver IDs are accepted; no person is identified, tracked or stored."""

_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine


def import_and_activate(path: str, project_id: str | None = None, activate: bool = True) -> ImportReport:
    """Run the importer on a local file/dir; if it did not FAIL and activate=True, switch the engine to the imported store.

    Isolation: the imported project gets its own directory AND its own ledger file (named by project id + input hash),
    next to the current ledger, so Helios history and imported history never mix. Re-importing identical inputs resumes
    the same ledger; changed inputs get a fresh one. Helios stays the default when nothing is imported."""
    from pathlib import Path

    from .importer import _slug, expand_inputs, hash_inputs, import_records, safe_input_path
    from .ledger import STATE_DIR
    from .store import Store

    global _engine
    cur = engine()
    src = safe_input_path(path)
    in_mem = cur.ledger.path == ":memory:"
    base = STATE_DIR if in_mem else Path(cur.ledger.path).resolve().parent
    digest = hash_inputs(expand_inputs([src]))[:10]
    out = base / "imports" / f"{_slug(project_id or src.stem)}_{digest}"
    rep = import_records([src], out, project_id=project_id)
    rep.active_project = cur.store.project.get("project_id")
    if activate and rep.status != "FAILED" and rep.out_dir:
        store = Store(rep.out_dir)
        db = ":memory:" if in_mem else str(Path(rep.out_dir) / "ledger.db")
        new = Engine(store=store, db_path=db, perceive=getattr(cur, "_perceive", None))
        owner = new.ledger.kv_get("project_id")
        if owner is None:
            new.ledger.kv_set("project_id", store.project["project_id"])
        elif owner != store.project["project_id"]:
            raise ValueError(f"ledger {db} belongs to project {owner}; refusing to mix histories")
        _engine = new
        rep.activated, rep.active_project, rep.ledger_path = True, store.project["project_id"], db
    return rep


def build(eng: Engine | None = None) -> _Server:
    if eng is not None:
        global _engine
        _engine = eng
    mcp = _Server("siteproof", instructions=INSTRUCTIONS)

    @mcp.tool(description="PRE-INSTALL CHECK. Given a phone photo of an equipment nameplate (ideally with the room placard in frame), decide whether this exact unit is the right "
                          "asset, matches the approved submittal, is FAT-released, is in its approved zone and has its prerequisites done. Returns a three-valued check sheet with citations, "
                          "calibrated confidence, the last responsible moment, and the single next-best observation when evidence is missing. Pass either `image` or a typed "
                          "`evidence` bundle (nameplate_closeup / zone_placard / cargo_wide, each one photo or a burst). Zone QR/AprilTag anchors and gate-tag stickers are "
                          "decoded locally; every image is privacy-guarded first. Unreadable input returns a machine-readable `guided_retake`.")
    def check_install(image: str | None = None, zone_id: str | None = None, device_id: str | None = None, lift_weight_kg: float | None = None,
                      evidence: list[EvidenceItem] | None = None) -> InstallResult:
        """image: file path or base64/data-URI (single photo, backward compatible). evidence: typed bundle, e.g.
        [{"type": "nameplate_closeup", "images": ["a.jpg", "b.jpg"]}, {"type": "zone_placard", "images": ["p.jpg"]}].
        zone_id: optional zone reported by the device. device_id: synthetic ID like DEV-SYN-04. lift_weight_kg: optional load-cell/weighbridge reading used as an independent check."""
        return engine().check_install(image, zone_id, device_id, lift_weight_kg, evidence)

    @mcp.tool(description="GATE DELIVERY CHECK. Photo of the delivery note + photos of crate labels -> per-line reconciliation against the cumulative PO ledger (phased deliveries are not "
                          "false shortages), serial/FAT status, laydown zone, shortage forecast ranges, and a 'signature with footnotes'. Nothing is written to the PO ledger unless commit=true "
                          "AND the verdict allows it. Gate-tag stickers (TAG:SP-xxxx) seen on cargo are bound to the PO line/asset in the hash-chained ledger; a tag already "
                          "bound elsewhere is a HOLD. Pass either slip_image/cargo_images or a typed `evidence` bundle (slip / cargo_wide / nameplate_closeup).")
    def check_delivery(slip_image: str | None = None, cargo_images: list[str] | None = None, gate_id: str | None = None, driver_id: str | None = None, po_hint: str | None = None,
                       manual_counts: dict[str, int] | None = None, damage_notes: str | None = None, commit: bool = False,
                       evidence: list[EvidenceItem] | None = None) -> DeliveryResult:
        """manual_counts: {slip_line_number: counted quantity} entered by the receiving clerk. driver_id must be synthetic (DRV-SYN-xx). damage_notes: clerk-reported text (damage is not auto-detected).
        evidence: typed bundle, e.g. [{"type": "slip", "images": ["s1.jpg", "s2.jpg"]}, {"type": "cargo_wide", "images": ["c.jpg"]}] (several images in one item = burst)."""
        return engine().check_delivery(slip_image, cargo_images, gate_id, driver_id, po_hint, manual_counts, damage_notes, commit, evidence)

    @mcp.tool(description="SITE-WALK NOTE. Synthetic-voice WAV (or transcript text) -> typed events (relocation, hold, delay, damage) with audio timestamps, linked to POs/tags/tasks and "
                          "checked against the records. Decisions that contradict the records return HOLD; sentences with no resolvable referent are flagged, not guessed.")
    def log_site_note(audio: str | None = None, transcript: str | None = None, device_id: str | None = None, zone_id: str | None = None) -> NoteResult:
        return engine().log_site_note(audio, transcript, device_id, zone_id)

    @mcp.tool(description="WHERE IS IT / IS IT READY. Query by asset tag, serial, PO number or zone. Returns custody history with evidence grades and ages, approved vs last-seen location, "
                          "readiness for its install task and an explicit list of unknowns (stale or missing facts) with the next best observation.")
    def query_asset(query: str) -> QueryResult:
        return engine().query_asset(query)

    @mcp.tool(description="List low-confidence / HOLD items waiting for a human, newest last. Includes whether the evidence ledger's hash chain is intact.")
    def list_handoffs(status: str | None = None, severity: str | None = None) -> HandoffList:
        return engine().list_handoffs(status, severity)

    @mcp.tool(description="Close a human handoff (decision: CONFIRM_VERDICT | OVERRIDE | RETAKE_REQUESTED | DISMISS_FALSE_ALARM). Appends to the audit ledger; reviewer_role is a role, never a name.")
    def resolve_handoff(handoff_id: str, reviewer_role: str, decision: str, notes: str = "") -> HandoffItem:
        return engine().resolve_handoff(handoff_id, reviewer_role, decision, notes)

    @mcp.tool(description="IMPORT PROJECT RECORDS. Load an unseen project's records (POs with change orders, approved submittals + PDFs, FAT register, equipment schedule, "
                          "zones, optional look-ahead tasks) from a local CSV/JSON/PDF file or directory. Headers are mapped through explicit synonyms; the strict ImportReport lists "
                          "every column mapping, unmapped column, rejected row, duplicate and dangling reference. Nothing is guessed. If activate=true and status != FAILED, the "
                          "other tools switch to the imported project (with its own isolated ledger).")
    def import_project_records(path: str, project_id: str | None = None, activate: bool = True) -> ImportReport:
        """path: existing local file or directory (no URLs, no '..'). project_id: optional override of the id found in the records."""
        return import_and_activate(path, project_id, activate)

    @mcp.tool(description="EXPORT EVIDENCE PACK. The Goods Receipt / L2 SAT Evidence Pack for one asset (tag, alias or serial): identity, PO line with cumulative receipts, FAT status for the serial, "
                          "location history with evidence grades, human handoffs and their resolutions, gate-tag bindings, EVERY ledger event of the asset with seq, hash and a LEDGER citation, "
                          "the hash-chain verification result and an explicit `unknowns` list. Holds only what the ledger and records hold; gaps are listed, never filled. "
                          "format='json' returns the typed `pack`; format='markdown' returns the same pack rendered as a document in `markdown`. Read-only: nothing is appended to the ledger.")
    def export_evidence_pack(asset_tag: str, format: Literal["json", "markdown"] = "json") -> EvidencePackResult:
        """asset_tag: equipment tag (e.g. CH-04), its alias or its serial number. Unknown assets are an error, never an empty guess."""
        from .evidence_pack import export
        return export(engine(), asset_tag, format)

    @mcp.resource("siteproof://project/{project_id}/asset/{tag}", mime_type="application/json", description="Canonical asset record + custody chain")
    def asset_resource(project_id: str, tag: str) -> str:
        return engine().query_asset(tag).model_dump_json(indent=1)

    @mcp.resource("siteproof://project/{project_id}/handoffs/pending", mime_type="application/json", description="Open human handoffs")
    def handoffs_resource(project_id: str) -> str:
        return engine().list_handoffs("OPEN").model_dump_json(indent=1)

    @mcp.resource("siteproof://project/{project_id}/zone/{zone_id}", mime_type="application/json", description="What was last seen in a zone and what is planned there")
    def zone_resource(project_id: str, zone_id: str) -> str:
        return engine().query_asset(zone_id).model_dump_json(indent=1)

    @mcp.resource("siteproof://ledger/verify", mime_type="application/json", description="Hash-chain integrity of the evidence ledger")
    def ledger_resource() -> str:
        e = engine()
        return json.dumps({"events": e.ledger.count(), "chain_ok": e.ledger.verify_chain()})

    return mcp


def main() -> None:
    ap = argparse.ArgumentParser(description="utellcore MCP server")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP on --port instead of stdio")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    mcp = build()
    if a.http:
        if _SDK2:                                       # SDK 2.x (MCPServer): transport options are run() keywords
            mcp.run("streamable-http", port=a.port)
        else:                                           # SDK 1.x (FastMCP): port lives in settings
            mcp.settings.port = a.port
            mcp.run("streamable-http")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
