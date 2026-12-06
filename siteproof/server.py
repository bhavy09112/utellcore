"""SiteProof MCP server: the agent Amber calls. `uv run python -m siteproof.server` (stdio) or `--http` (streamable HTTP).

Every tool returns a typed pydantic model, so MCP clients receive a JSON outputSchema + structuredContent.
"""
from __future__ import annotations

import argparse
import json

try:                                    # MCP python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:                     # SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from .engine import Engine
from .schemas import DeliveryResult, HandoffItem, HandoffList, InstallResult, NoteResult, QueryResult

INSTRUCTIONS = """SiteProof gives Amber eyes and ears on the job site. It reads photos/paperwork/voice notes, then DETERMINISTICALLY
reconciles them with the project records. Verdicts: PROCEED | PROCEED_WITH_NOTES | HOLD | NEEDS_HUMAN_REVIEW.
Missing evidence is never approval. Every check cites its source (PO line, submittal page, FAT row, drawing grid, photo bbox, audio seconds).
Only synthetic device/driver IDs are accepted; no person is identified, tracked or stored."""

_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine


def build(eng: Engine | None = None) -> _Server:
    if eng is not None:
        global _engine
        _engine = eng
    mcp = _Server("siteproof", instructions=INSTRUCTIONS)

    @mcp.tool(description="PRE-INSTALL CHECK. Given a phone photo of an equipment nameplate (ideally with the room placard in frame), decide whether this exact unit is the right "
                          "asset, matches the approved submittal, is FAT-released, is in its approved zone and has its prerequisites done. Returns a three-valued check sheet with citations, "
                          "calibrated confidence, the last responsible moment, and the single next-best observation when evidence is missing.")
    def check_install(image: str, zone_id: str | None = None, device_id: str | None = None, lift_weight_kg: float | None = None) -> InstallResult:
        """image: file path or base64/data-URI. zone_id: optional zone reported by the device. device_id: synthetic ID like DEV-SYN-04. lift_weight_kg: optional load-cell/weighbridge reading used as an independent check."""
        return engine().check_install(image, zone_id, device_id, lift_weight_kg)

    @mcp.tool(description="GATE DELIVERY CHECK. Photo of the delivery note + photos of crate labels -> per-line reconciliation against the cumulative PO ledger (phased deliveries are not "
                          "false shortages), serial/FAT status, laydown zone, shortage forecast ranges, and a 'signature with footnotes'. Nothing is written to the PO ledger unless commit=true "
                          "AND the verdict allows it.")
    def check_delivery(slip_image: str, cargo_images: list[str] | None = None, gate_id: str | None = None, driver_id: str | None = None, po_hint: str | None = None,
                       manual_counts: dict[str, int] | None = None, damage_notes: str | None = None, commit: bool = False) -> DeliveryResult:
        """manual_counts: {slip_line_number: counted quantity} entered by the receiving clerk. driver_id must be synthetic (DRV-SYN-xx). damage_notes: clerk-reported text (damage is not auto-detected)."""
        return engine().check_delivery(slip_image, cargo_images, gate_id, driver_id, po_hint, manual_counts, damage_notes, commit)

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
    ap = argparse.ArgumentParser(description="SiteProof MCP server")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP on --port instead of stdio")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    mcp = build()
    if a.http:
        mcp.settings.port = a.port if hasattr(mcp, "settings") else None
        mcp.run("streamable-http")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
