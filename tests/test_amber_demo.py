"""scripts/demo_amber_mcp.py (the Amber stand-in) and the lazy-startup promise of the MCP server."""
from __future__ import annotations

import asyncio
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import demo_amber_mcp as demo  # noqa: E402
import make_external_sample_images as gen  # noqa: E402

HEAVY = ["faster_whisper", "ctranslate2", "onnxruntime", "rapidocr_onnxruntime", "cv2", "siteproof.perception.ocr", "siteproof.perception.pipeline", "siteproof.notes"]


def test_server_import_and_tools_list_do_not_load_models(tmp_path):
    """build() must not import the ASR / OCR stacks: they load on the first tool that needs them."""
    code = ("import sys, siteproof.server as s\ns.build()\n"
            f"print([m for m in {HEAVY!r} if m in sys.modules])")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, env={**os.environ, "SITEPROOF_DB": str(tmp_path / "s.db")})
    assert r.returncode == 0, r.stderr[-500:]
    assert r.stdout.strip().splitlines()[-1] == "[]", r.stdout


def test_stdio_server_answers_tools_list_quickly(tmp_path):
    params = StdioServerParameters(command=sys.executable, args=["-m", "siteproof.server"], cwd=str(ROOT),
                                   env={**os.environ, "SITEPROOF_DB": str(tmp_path / "s.db"), "PYTHONUTF8": "1"})

    async def go():
        t0 = time.perf_counter()
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
        return names, time.perf_counter() - t0

    names, secs = asyncio.run(go())
    assert {"check_install", "check_delivery", "log_site_note", "query_asset", "list_handoffs", "resolve_handoff", "import_project_records", "export_evidence_pack"} <= names
    assert secs < 15, f"cold start + tools/list took {secs:.1f}s (generous CI bound; ~1.2 s on the dev box)"


def test_sample_images_are_drawn_from_the_sample_records(tmp_path):
    info = gen.generate(tmp_path)
    assert all(Path(p).stat().st_size > 10_000 for p in info["paths"].values())
    with open(ROOT / "data" / "external_sample" / "orion_purchase_orders.csv", encoding="utf-8-sig", newline="") as f:
        po_rows = list(csv.DictReader(f))
    assert any(r["PO Number"] == info["po"] and r["Ln"] == str(info["po_line"]) and r["Vendor Part No"] == info["sku"] for r in po_rows)
    with open(ROOT / "data" / "external_sample" / "equipment_list.csv", encoding="utf-8-sig", newline="") as f:
        eq = [r for r in csv.DictReader(f) if r["Serial No"] == info["serial"]]
    assert eq and eq[0]["Equip ID"] == info["asset"] == "PDU-B" and eq[0]["PO"] == info["po"]
    assert info["synthetic"] is True and info["zone"] == eq[0]["Room"]


def test_validate_flags_schema_and_citation_problems():
    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"]}
    good = {"verdict": "PROCEED", "checks": [{"citations": [{"source_type": "PURCHASE_ORDER", "id": "PO-1", "ref": "line 1", "verified": True}]}]}
    assert demo.validate("t", good, schema) == [] and good["_n_citations"] == 1
    bad = {"verdict": 7, "removed_citations": 2, "citation_integrity": "UNVERIFIED_REMOVED", "checks": [{"citations": [{"source_type": "ZONE", "id": "Z", "ref": ""}]}]}
    probs = " | ".join(demo.validate("t", bad, schema))
    assert "schema:" in probs and "empty ref" in probs and "removed 2 citation" in probs and "UNVERIFIED_REMOVED" in probs
    assert any("no outputSchema" in p for p in demo.validate("t", {"verdict": "X"}, None))


def test_end_to_end_lifecycle_exits_zero_and_prints_telemetry(tmp_path):
    """The whole Amber lifecycle on the imported sample project (real OCR, real ASR when the voice is available)."""
    out = tmp_path / "demo.json"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo_amber_mcp.py"), "--json", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=420,
                       env={**os.environ, "PYTHONUTF8": "1"}, encoding="utf-8", errors="replace")
    assert r.returncode == 0, (r.stdout[-2500:], r.stderr[-800:])
    assert "TELEMETRY" in r.stdout and "TOTAL:" in r.stdout and "0 validation failure(s)" in r.stdout
    d = json.loads(out.read_text(encoding="utf-8"))
    assert [row["tool"] for row in d["telemetry"]][:2] == ["import_project_records", "check_delivery"] and d["failures"] == []
    steps = {row["step"]: row for row in d["telemetry"]}
    assert steps["a import"]["verdict"] in ("OK", "OK_WITH_WARNINGS") and {"d install", "e query", "f handoffs", "h pack json"} <= set(steps)
    assert d["results"]["a import"]["active_project"] == "ORION-RIDGE" and d["results"]["h pack json"]["pack"]["chain"]["verified"] is True
