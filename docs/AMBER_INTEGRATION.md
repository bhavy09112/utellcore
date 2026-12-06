# Connecting Amber (or any MCP client) to utellcore

utellcore is a standard MCP server (`siteproof.server`). Amber, Claude Desktop, Cursor or any other MCP client connects over stdio
(default) or streamable HTTP, runs `tools/list`, and calls typed tools. Every tool advertises a JSON `outputSchema` and returns
`structuredContent` that validates against it. All data is synthetic (device IDs `DEV-SYN-xx`, driver IDs `DRV-SYN-xx`).

The snippets below were run against this repository (MCP Python SDK 2.3). Replace `<path>` with the absolute path of the `siteproof` folder.

## 1. stdio (what a desktop client launches)

```json
{
  "mcpServers": {
    "siteproof": {
      "command": "uv",
      "args": ["run", "--directory", "<path>", "python", "-m", "siteproof.server"],
      "env": {
        "SITEPROOF_DB": "<path>/state/amber.db",
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

`uv run` creates / syncs the environment on first launch. The process starts in about 1.3 s and answers `tools/list` immediately:
the speech model (faster-whisper) and the OCR models (RapidOCR / ONNX Runtime, Tesseract) are loaded lazily, once, on the first tool
call that needs them (a voice note, or a photo check). Expect the first photo or audio call to take a few seconds longer than later ones.

## 2. Streamable HTTP

```
uv run --directory <path> python -m siteproof.server --http --port 8765
```

The endpoint is `http://127.0.0.1:8765/mcp` (no authentication: synthetic data, local use). Point an HTTP-capable client at that URL.

## 3. Tools

| tool | inputs | output (typed, with outputSchema) |
|---|---|---|
| `check_install` | `image` or `evidence[]` (`nameplate_closeup` / `zone_placard` / `cargo_wide`), `zone_id?`, `device_id?` (DEV-SYN-xx), `lift_weight_kg?` | `InstallResult`: verdict, calibrated confidence, three-valued checks with citations, next best observation, `guided_retake`, handoff id, telemetry |
| `check_delivery` | `slip_image` + `cargo_images[]` or `evidence[]` (`slip` / `cargo_wide`), `gate_id?`, `driver_id?` (DRV-SYN-xx), `po_hint?`, `manual_counts?`, `damage_notes?`, `commit=false` | `DeliveryResult`: per-line reconciliation against the cumulative PO ledger, serial/FAT state, laydown zone, receipt draft, gate-tag bindings |
| `log_site_note` | `audio` (WAV path) or `transcript`, `device_id?`, `zone_id?` | `NoteResult`: transcript, typed events with audio timestamps, conflicts with the records, verdict |
| `query_asset` | `query` (asset tag, alias, serial, PO number or zone) | `QueryResult`: custody timeline from the ledger (grades, ages), readiness, explicit `unknowns` |
| `list_handoffs` | `status?` (OPEN / RESOLVED), `severity?` | `HandoffList`: items, `open_count`, `ledger_chain_ok` |
| `resolve_handoff` | `handoff_id`, `reviewer_role` (a role, never a name), `decision` (CONFIRM_VERDICT / OVERRIDE / RETAKE_REQUESTED / DISMISS_FALSE_ALARM), `notes` | `HandoffItem` with the resolution; appends a new hash-chained ledger event |
| `import_project_records` | `path` (local file or directory), `project_id?`, `activate=true` | `ImportReport`: status, counts, column mappings, warnings, rejected rows, duplicates, dangling references |
| `export_evidence_pack` | `asset_tag` (tag, alias or serial), `format` = `json` or `markdown` | `EvidencePackResult`: the Goods Receipt / L2 SAT pack (identity, PO line and cumulative receipts, FAT status, location history, handoffs and resolutions, tag bindings, every ledger event with seq / hash / citation, chain verification, explicit `unknowns`). `pack` is set for json, `markdown` for markdown. Read-only |

Verdicts are `PROCEED`, `PROCEED_WITH_NOTES`, `HOLD`, `NEEDS_HUMAN_REVIEW`. Missing evidence is never approval. Resources:
`siteproof://project/{project_id}/asset/{tag}`, `.../handoffs/pending`, `.../zone/{zone_id}`, `siteproof://ledger/verify`.
A tool failure (unknown handoff, non-synthetic ID, unknown asset for the pack, bad path) comes back as an MCP tool error (`isError`).

## 4. Switching projects (known limitation)

The server starts on the bundled Helios project. `import_project_records` with `activate=true` (default) and a status other than
`FAILED` switches ALL other tools to the imported project, which gets its own directory and its own ledger file
(`<ledger dir>/imports/<project>_<input hash>/ledger.db`); Helios history and imported history never mix. Re-importing identical
inputs resumes the same ledger. **No tool switches back to Helios: restart the server.** `activate=false` only validates and reports.
`ImportReport.active_project` / `telemetry.active_project` tell the client which project a result was checked against.

## 5. Environment variables

| variable | effect |
|---|---|
| `SITEPROOF_DB` | evidence ledger file (default `state/siteproof.db`); imported projects get their own ledger next to it |
| `SITEPROOF_CLOCK=real` | use the wall clock instead of the frozen project clock |
| `SITEPROOF_DATA` | alternative record folder to load at start (default: bundled Helios data) |
| `SITEPROOF_IMPORT_ROOTS` | `os.pathsep`-separated allow-list of folders `import_project_records` may read |
| `SITEPROOF_WHISPER` | faster-whisper model name (default `base.en`) |
| `SITEPROOF_NO_TESSERACT`, `SITEPROOF_ORT_THREADS` | disable the Tesseract engine; ONNX Runtime thread count |
| `SITEPROOF_VLM_PROVIDER` | optional gated vision reader: `claude` / `gemini` / `mock` / `off`. Default is `claude` only if `ANTHROPIC_API_KEY` is set, otherwise off |
| `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` / `GOOGLE_API_KEY` | credentials for that reader (not needed: the local path costs $0) |
| `SITEPROOF_VLM_MODEL`, `SITEPROOF_VLM_GEMINI_MODEL`, `SITEPROOF_VLM_TIMEOUT_S`, `SITEPROOF_VLM_MAX_CALLS_PER_RUN`, `SITEPROOF_VLM_MAX_USD_PER_RUN`, `SITEPROOF_VLM_PRICE_IN_PER_MTOK`, `SITEPROOF_VLM_PRICE_OUT_PER_MTOK` | model choice, timeout, per-request call and cost budget, price table for the cost estimate |

The vision reader is implemented but untested against a live API; `telemetry.escalation_triggered` says whether it was called.

## 6. Minimal Python client

```python
import asyncio, sys
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

params = StdioServerParameters(command="uv", args=["run", "--directory", "<path>", "python", "-m", "siteproof.server"])

async def main():
    async with Client(params) as amber:                      # for HTTP: Client("http://127.0.0.1:8765/mcp")
        tools = (await amber.list_tools()).tools
        assert all(t.output_schema for t in tools)           # every tool advertises an outputSchema
        r = await amber.call_tool("query_asset", {"query": "CH-03"})
        d = r.structured_content                             # validated structured JSON
        print(d["verdict"], d["readiness"], d["unknowns"])
        p = await amber.call_tool("export_evidence_pack", {"asset_tag": "CH-03"})
        print(p.structured_content["pack"]["chain"])

asyncio.run(main())
```

## 7. End-to-end demo

`uv run python scripts/demo_amber_mcp.py [--keep-state] [--json out.json]` runs one unbroken lifecycle over stdio on the imported
Orion Ridge sample project (import, gate delivery, voice note, nameplate check, query, handoffs, resolve as a role, evidence pack),
validates every result against its `outputSchema`, checks every citation, and prints a telemetry table. It exits non-zero if any
validation fails. Photos and audio are generated synthetically for the run (`scripts/make_external_sample_images.py`; speech via
the offline Windows SAPI voice, with a typed-transcript fallback that the script announces).
