"""Stand-in for Amber: connects to the utellcore MCP server over stdio (real MCP transport), discovers tools with tools/list,
calls them on the 'Chiller CH-04 thread', validates that structured JSON came back, and prints cost/latency.
Run:  uv run python demo_amber_client.py [--raw]"""
from __future__ import annotations
import argparse, asyncio, json, os, sys, tempfile, time
from pathlib import Path
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

HERE = Path(__file__).resolve().parent


def payload(res):
    for attr in ("structured_content", "structuredContent"):
        v = getattr(res, attr, None)
        if v:
            return v
    return json.loads(res.content[0].text)


def show(title, d, raw):
    print(f"\n=== {title}")
    print(f"verdict={d['verdict']}  confidence={d['confidence']['overall']}  handoff={d['confidence'].get('handoff_reason')}  latency={d['telemetry']['latency_ms']} ms  models={d['telemetry']['models_used']}")
    print("summary:", d["summary"][:420])
    for c in d.get("checks", [])[:8]:
        cites = "; ".join(f"{x['source_type']} {x['id']} [{x['ref']}]" for x in c["citations"][:3])
        print(f"  {c['status']:<8}{c['category']:<18}{c['explanation'][:90]}  <- {cites}")
    for n in d.get("next_best_observations", [])[:1]:
        print("  NEXT BEST OBSERVATION:", n["request"])
    for a in d.get("actions", [])[:3]:
        print(f"  ACTION {a['action_code']} -> {a['owner_role']} ({a['priority']}, human approval={a['requires_human_approval']})")
    if raw:
        print(json.dumps(d, indent=1)[:6000])


async def main(raw: bool):
    state = tempfile.mkdtemp()
    env = {**os.environ, "SITEPROOF_DB": str(Path(state) / "demo.db"), "PYTHONUTF8": "1"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "siteproof.server"], cwd=str(HERE), env=env)
    t0 = time.perf_counter()
    async with Client(params) as amber:
        tools = (await amber.list_tools()).tools
        print("tools/list ->", [t.name for t in tools])
        print("every tool advertises a JSON outputSchema:", all(getattr(t, "output_schema", None) or getattr(t, "outputSchema", None) for t in tools))
        total_cost = 0.0
        # 1 gate: partial shipment, one isolator kit short, CH-04 arrives with an open FAT hold
        d = payload(await amber.call_tool("check_delivery", {"slip_image": "G1_slip.jpg", "cargo_images": ["G1_cargo.jpg"], "manual_counts": {"3": 1}, "driver_id": "DRV-SYN-19", "commit": True}))
        show("1 GATE  signature with footnotes (check_delivery G1)", d, raw); print("  footnote:", d["receipt"]["signature_footnote"])
        for l in d["lines"]:
            if l.get("replacement_forecast"):
                f = l["replacement_forecast"]; print("  replacement forecast:", {k: f.get(k) for k in ("days_low", "days_median", "days_high", "p_arrives_in_time", "n_history", "abstained")})
        # 2 voice
        d = payload(await amber.call_tool("log_site_note", {"audio": "V1.wav", "device_id": "DEV-SYN-04"}))
        show("2 SITE WALK  voice note (log_site_note V1)", d, raw)
        for e in d["events"]:
            print(f"  EVENT {e['type']} {e['t_start']}-{e['t_end']}s status={e['status']} entities={e['entities']}")
        # 3 pre-install
        d = payload(await amber.call_tool("check_install", {"image": "I1.jpg", "device_id": "DEV-SYN-04"}))
        show("3 PRE-INSTALL  crew snaps the nameplate in the L3 plant room (check_install I1)", d, raw)
        r = d.get("reversibility") or {}
        print("  last responsible moment:", r.get("decision_deadline"), f"({r.get('hours_remaining')} h)", r.get("basis"))
        hid = d["handoff_id"]
        # 4 abstention
        d = payload(await amber.call_tool("check_install", {"image": "I6.jpg", "device_id": "DEV-SYN-04"}))
        show("4 TRUST  glare over the serial: refuses to guess (check_install I6)", d, raw)
        # 5 query
        d = payload(await amber.call_tool("query_asset", {"query": "CH-04"}))
        show("5 WHERE IS IT  (query_asset CH-04)", d, raw); print("  unknowns:", d["unknowns"])
        for c in d["custody"][-4:]:
            print("   custody:", {k: c.get(k) for k in ("kind", "zone_id", "grade", "source", "reported_only")})
        # 6 handoff loop
        h = payload(await amber.call_tool("list_handoffs", {"status": "OPEN"}))
        print(f"\n=== 6 HANDOFFS open={h['open_count']} ledger_chain_ok={h['ledger_chain_ok']}")
        res = payload(await amber.call_tool("resolve_handoff", {"handoff_id": hid, "reviewer_role": "MEP_SUPERINTENDENT", "decision": "CONFIRM_VERDICT", "notes": "Confirmed on site; CH-04 stays unbolted."}))
        print("  resolved:", res["handoff_id"], res["resolution"]["decision"], "by role", res["resolution"]["reviewer_role"])
        r = await amber.read_resource("siteproof://ledger/verify")
        print("  ledger resource:", (r.contents[0].text if hasattr(r, "contents") else r))
    print(f"\nwhole session {time.perf_counter() - t0:.1f} s, marginal model cost $0.00 (local models)")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--raw", action="store_true"); asyncio.run(main(ap.parse_args().raw))
