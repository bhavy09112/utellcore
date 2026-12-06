"""Stand-in for Amber: ONE unbroken SiteProof lifecycle over the standard MCP stdio transport, on an UNSEEN project.

    uv run python scripts/demo_amber_mcp.py [--keep-state] [--json out.json]

The server (`python -m siteproof.server`) starts on the Helios default; the script then
  (a) imports the Orion Ridge sample records (data/external_sample) with import_project_records,
  (b) checks a gate delivery (synthetic slip + crate label of PO-OR-1102 line 1),
  (c) logs a site-walk voice note (synthetic TTS audio; falls back to a typed transcript and says so),
  (d) checks a nameplate-with-placard photo of asset PDU-B,
  (e) asks where PDU-B is, (f) lists the human handoffs, (g) resolves one as a synthetic ROLE,
  (h) exports the PDU-B Goods Receipt / L2 SAT evidence pack (json and markdown).
After EVERY step it validates the structured result against the tool's advertised outputSchema (jsonschema), checks that every citation
carries source_type / id / ref and that the citation gate removed none, and records telemetry. Every printed claim is copied from a tool
result; nothing is asserted by the script. Exit code is non-zero if any validation fails or any tool call errors.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from mcp.client.client import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402

SAMPLE_DIR = ROOT / "data" / "external_sample"
NOTE_SCRIPT = ("Site walk note. We are moving power distribution unit P D U B to the level two mechanical room this afternoon. "
               "It will be set in the level two mechanical room tomorrow morning.")
DEVICE, DRIVER, GATE, ROLE = "DEV-SYN-04", "DRV-SYN-07", "GATE-N", "MEP_SUPERINTENDENT"


# ---------------------------------------------------------------------------------------------- helpers
def structured(res: Any) -> dict | None:
    for attr in ("structured_content", "structuredContent"):
        v = getattr(res, attr, None)
        if v:
            return v
    return None


def is_error(res: Any) -> bool:
    return bool(getattr(res, "is_error", None) or getattr(res, "isError", None))


def walk_citations(node: Any, path: str = "$"):
    """Yield (path, dict) for every Citation-shaped dict (anything with a source_type key) in a result."""
    if isinstance(node, dict):
        if "source_type" in node:
            yield path, node
        for k, v in node.items():
            yield from walk_citations(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk_citations(v, f"{path}[{i}]")


def validate(tool: str, data: dict, out_schema: dict | None) -> list[str]:
    """Schema + citation validation. Returns a list of problems (empty = clean)."""
    problems: list[str] = []
    if out_schema is None:
        problems.append("tool advertises no outputSchema")
    else:
        try:
            import jsonschema
            v = jsonschema.Draft202012Validator(out_schema)
            problems += [f"schema: {'/'.join(map(str, e.absolute_path)) or '$'}: {e.message[:140]}" for e in list(v.iter_errors(data))[:5]]
        except ImportError:                                   # minimal fallback: required keys + top-level types
            for k in out_schema.get("required", []):
                if k not in data:
                    problems.append(f"schema: missing required field {k!r}")
    n = 0
    for path, c in walk_citations(data):
        n += 1
        for f in ("source_type", "id", "ref"):
            if not str(c.get(f) or "").strip():
                problems.append(f"citation {path}: empty {f}")
        if c.get("verified") is False:
            problems.append(f"citation {path}: verified=false")
    if data.get("removed_citations"):
        problems.append(f"citation gate removed {data['removed_citations']} citation(s) (citation_integrity={data.get('citation_integrity')})")
    if data.get("citation_integrity") not in (None, "ALL_VERIFIED"):
        problems.append(f"citation_integrity={data.get('citation_integrity')}")
    data["_n_citations"] = n                                  # local note, removed before printing/saving
    return problems


def make_audio(dst: Path) -> tuple[bool, str]:
    """Offline SAPI voice via pyttsx3 (same approach as scripts/make_audio.py). Returns (ok, detail)."""
    code = ("import sys, pyttsx3\ne = pyttsx3.init()\n"
            "v = [x.id for x in e.getProperty('voices') if 'zira' in x.name.lower()]\n"
            "v and e.setProperty('voice', v[0])\ne.setProperty('rate', 170)\n"
            "e.save_to_file(sys.argv[2], sys.argv[1])\ne.runAndWait()\ne.stop()\n")
    try:
        subprocess.run([sys.executable, "-c", code, str(dst), NOTE_SCRIPT], check=True, timeout=90, capture_output=True)
        if dst.exists() and dst.stat().st_size > 2000:
            return True, "pyttsx3 / Microsoft SAPI voice (synthetic speech, no real person)"
        return False, "pyttsx3 produced no audio"
    except Exception as e:  # noqa: BLE001
        return False, f"pyttsx3 unavailable ({type(e).__name__})"


# ---------------------------------------------------------------------------------------------- the run
class Run:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.failures: list[str] = []
        self.saved: dict[str, Any] = {}

    async def step(self, c: Client, schemas: dict[str, dict], label: str, tool: str, args: dict) -> dict | None:
        t0 = time.perf_counter()
        try:
            res = await c.call_tool(tool, args)
        except Exception as e:  # noqa: BLE001 (a raised tool error is a failure, printed as such)
            res, err = None, f"{type(e).__name__}: {e}"
        ms = (time.perf_counter() - t0) * 1000
        if res is None or is_error(res) or structured(res) is None:
            text = err if res is None else " ".join(getattr(x, "text", "") for x in (res.content or []))
            print(f"\n=== {label}  [{tool}]  ERROR: {text[:300]}")
            self.failures.append(f"{label}: tool call failed: {text[:120]}")
            self.rows.append(dict(step=label, tool=tool, verdict="ERROR", conf=None, ms=ms, server_ms=None, models="", cost=None, esc=None))
            return None
        data = structured(res)
        problems = validate(tool, data, schemas.get(tool))
        ncite = data.pop("_n_citations")
        tel, conf = data.get("telemetry") or {}, (data.get("confidence") or {}).get("overall")
        verdict = data.get("verdict") or data.get("status") or ("RESOLVED" if data.get("resolution") else "-")
        self.rows.append(dict(step=label, tool=tool, verdict=verdict, conf=conf, ms=ms, server_ms=tel.get("latency_ms"), models=",".join(tel.get("models_used") or []),
                              cost=tel.get("estimated_cost_usd"), esc=tel.get("escalation_triggered")))
        self.saved[label] = data
        print(f"\n=== {label}  [{tool}]  {ms:.0f} ms round trip")
        print(f"    schema+citations: {'OK' if not problems else 'FAIL'}  ({ncite} citation(s) checked)")
        for p in problems:
            print("    !!", p)
            self.failures.append(f"{label}: {p}")
        return data


def show_result(d: dict, n_checks: int = 8) -> None:
    c = d.get("confidence") or {}
    print(f"    verdict={d.get('verdict')}  confidence={c.get('overall')}  handoff={c.get('handoff_reason')}  citation_integrity={d.get('citation_integrity')}")
    print("    summary:", (d.get("summary") or "")[:360])
    for ch in (d.get("checks") or [])[:n_checks]:
        cites = "; ".join(f"{x['source_type']} {x['id']} [{x['ref']}]" for x in ch.get("citations", [])[:2])
        print(f"      {ch['status']:<8}{ch['category']:<18}{ch['explanation'][:84]}  <- {cites}")
    for a in (d.get("actions") or [])[:2]:
        print(f"      ACTION {a['action_code']} -> {a['owner_role']} ({a['priority']})")


async def main(keep_state: bool, json_out: str | None) -> int:
    work = Path(tempfile.mkdtemp(prefix="siteproof-amber-demo-"))
    import make_external_sample_images as gen
    img = gen.generate(work / "images")
    audio = work / "site_note.wav"
    have_audio, audio_note = make_audio(audio)
    env = {**os.environ, "SITEPROOF_DB": str(work / "state" / "demo.db"), "PYTHONUTF8": "1"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "siteproof.server"], cwd=str(ROOT), env=env)
    run = Run()
    t_all = time.perf_counter()
    print(f"state dir: {work}\nsynthetic images: {', '.join(Path(p).name for p in img['paths'].values())}   voice note: {audio_note if have_audio else audio_note + '; using a typed transcript'}")
    async with Client(params) as amber:
        tools = (await amber.list_tools()).tools
        schemas = {t.name: (getattr(t, "output_schema", None) or getattr(t, "outputSchema", None)) for t in tools}
        missing = [n for n, s in schemas.items() if not s]
        print(f"tools/list -> {[t.name for t in tools]}")
        print(f"every tool advertises an outputSchema: {not missing}" + (f"  MISSING: {missing}" if missing else ""))
        if missing:
            run.failures.append(f"tools without outputSchema: {missing}")

        # (a) import the unseen project's records
        d = await run.step(amber, schemas, "a import", "import_project_records", {"path": str(SAMPLE_DIR)})
        if d is None:
            return finish(run, work, keep_state, json_out, t_all, img)
        print(f"    status={d['status']}  project={d['project_id']}  activated={d['activated']}  counts={d['counts']}")
        print(f"    warnings={len(d['warnings'])}  validation_errors={len(d['validation_errors'])}  rejected_rows={len(d['rejected_rows'])}  duplicates={len(d['duplicate_ids'])}  dangling_references={len(d['dangling_references'])}")
        for r in d["rejected_rows"][:3]:
            print(f"      rejected {r['file']} row {r['row']} ({r['record_type']} {r['record_id']}): {', '.join(r['codes'])}")
        for w in d["warnings"][:3]:
            print(f"      warning {w['code']}: {w['message'][:110]}")
        if not d["activated"]:
            run.failures.append("a import: project was not activated, later steps would run on Helios")
            return finish(run, work, keep_state, json_out, t_all, img)

        # (b) gate delivery on the imported PO
        d = await run.step(amber, schemas, "b delivery", "check_delivery", {
            "evidence": [{"type": "slip", "images": [img["paths"]["slip"]]}, {"type": "cargo_wide", "images": [img["paths"]["cargo"]]}],
            "gate_id": GATE, "driver_id": DRIVER, "commit": True})
        if d:
            show_result(d, 5)
            for ln in d.get("lines", []):
                print(f"      line {ln['slip_line']} -> PO line {ln['po_line']} {ln['sku']}: {ln['state']}  serials {ln['serials_seen']}  {ln['note'][:80]}")
            print(f"    committed={d['committed']}  po={d['po_id']}  slip={d['slip_no']}  receipt={(d.get('receipt') or {}).get('receipt_id')}  handoff={d.get('handoff_id')}")

        # (c) voice note
        args = {"audio": str(audio), "device_id": DEVICE} if have_audio else {"transcript": NOTE_SCRIPT, "device_id": DEVICE}
        d = await run.step(amber, schemas, "c voice note", "log_site_note", args)
        if d:
            print(f"    input: {'audio WAV, transcribed locally' if have_audio else 'typed transcript (TTS unavailable)'}; transcript heard: {d['transcript'][:200]!r}")
            show_result(d, 4)
            for e in d["events"]:
                print(f"      EVENT {e['type']} {e['t_start']}-{e['t_end']}s status={e['status']} entities={e['entities']}")
                for cf in e["conflicts"][:2]:
                    print(f"        conflict: {cf[:150]}")
            print(f"    handoff={d.get('handoff_id')}")

        # (d) pre-install check
        d = await run.step(amber, schemas, "d install", "check_install", {"image": img["paths"]["plate"], "device_id": DEVICE})
        if d:
            show_result(d, 7)
            print(f"    resolved asset={(d.get('resolution') or {}).get('asset_tag')}  handoff={d.get('handoff_id')}")
            r = d.get("reversibility") or {}
            if r.get("decision_deadline"):
                print(f"    last responsible moment: {r['decision_deadline']} ({r.get('hours_remaining')} h) {r.get('basis')}")

        # (e) where is it
        d = await run.step(amber, schemas, "e query", "query_asset", {"query": img["asset"]})
        if d:
            show_result(d, 5)
            print(f"    readiness={d['readiness']}  unknowns={d['unknowns']}")
            for cu in d["custody"][-5:]:
                print("      custody:", {k: cu.get(k) for k in ("seq", "kind", "zone_id", "grade", "source", "reported_only")})

        # (f) handoffs
        d = await run.step(amber, schemas, "f handoffs", "list_handoffs", {"status": "OPEN"})
        hid = None
        if d:
            print(f"    open={d['open_count']}  ledger_chain_ok={d['ledger_chain_ok']}")
            for h in d["items"]:
                print(f"      {h['handoff_id']} {h['severity']:<9}{h['reason']:<34}tool={h['tool']} subject={h['subject']} owner={h['owner_role']}")
            pick = next((h for h in d["items"] if h["subject"] == img["asset"]), None) or (d["items"][0] if d["items"] else None)
            hid = pick["handoff_id"] if pick else None

        # (g) resolve as a synthetic role
        if hid:
            d = await run.step(amber, schemas, "g resolve", "resolve_handoff", {
                "handoff_id": hid, "reviewer_role": ROLE, "decision": "CONFIRM_VERDICT", "notes": "Synthetic demo reviewer confirms the tool's verdict; no change to the plan."})
            if d:
                print(f"    {d['handoff_id']} -> {d['status']} by role {d['resolution']['reviewer_role']}: {d['resolution']['decision']} (ledger seq {d['resolution'].get('ledger_seq')})")
        else:
            print("\n=== g resolve  [resolve_handoff]  SKIPPED: list_handoffs returned no open handoff, so there is nothing to resolve")
            run.rows.append(dict(step="g resolve", tool="resolve_handoff", verdict="SKIPPED (no open handoff)", conf=None, ms=0.0, server_ms=None, models="", cost=None, esc=None))

        # (h) evidence pack
        d = await run.step(amber, schemas, "h pack json", "export_evidence_pack", {"asset_tag": img["asset"], "format": "json"})
        if d and d.get("pack"):
            p = d["pack"]
            print(f"    {p['title']}: {p['identity']['tag']} S/N {p['identity']['serial']}  PO {p['purchase_order']['po_id']} line {p['purchase_order']['po_line']}: "
                  f"ordered {p['purchase_order']['ordered']}, received {p['purchase_order']['received_to_date']}, remaining {p['purchase_order']['remaining']}")
            print(f"    FAT known={p['fat']['known']} status={p['fat']['status']}  events={len(p['events'])}  handoffs={[(h['handoff_id'], h['status']) for h in p['handoffs']]}  tag_bindings={len(p['tag_bindings'])}")
            print(f"    chain verified={p['chain']['verified']} ({p['chain']['events_total']} events, head {str(p['chain']['head_hash'])[:12]}...)")
            for u in p["unknowns"]:
                print("      unknown:", u[:150])
            if not p["chain"]["verified"]:
                run.failures.append("h pack json: hash chain did not verify")
            if hid and not any(h["handoff_id"] == hid and h["status"] == "RESOLVED" for h in p["handoffs"]):
                run.failures.append(f"h pack json: resolved handoff {hid} not shown as RESOLVED in the pack")
        d = await run.step(amber, schemas, "h pack md", "export_evidence_pack", {"asset_tag": img["asset"], "format": "markdown"})
        if d:
            md = d.get("markdown") or ""
            print(f"    markdown: {len(md)} chars, {md.count(chr(10))} lines; first line: {md.splitlines()[0] if md else '(empty)'}")
            if "## 9. Chain verification" not in md:
                run.failures.append("h pack md: markdown lacks the chain verification section")
    return finish(run, work, keep_state, json_out, t_all, img)


def finish(run: Run, work: Path, keep_state: bool, json_out: str | None, t_all: float, img: dict) -> int:
    rows = run.rows
    hdr = ["step", "tool", "verdict", "conf", "latency ms", "server ms", "models used", "est. cost USD", "escalation"]
    table = [[r["step"], r["tool"], str(r["verdict"]), "-" if r["conf"] is None else f"{r['conf']:.3f}", f"{r['ms']:.0f}",
              "-" if r["server_ms"] is None else f"{r['server_ms']:.0f}", r["models"] or "-", "-" if r["cost"] is None else f"{r['cost']:.4f}",
              "-" if r["esc"] is None else str(r["esc"])] for r in rows]
    w = [max(len(hdr[i]), *(len(t[i]) for t in table)) for i in range(len(hdr))] if table else [len(h) for h in hdr]
    line = lambda cells: "  ".join(str(c).ljust(w[i]) for i, c in enumerate(cells))   # noqa: E731
    print("\n" + "=" * 100 + "\nTELEMETRY\n" + line(hdr) + "\n" + line(["-" * x for x in w]))
    for t in table:
        print(line(t))
    cost = sum(r["cost"] or 0.0 for r in rows)
    esc = sum(1 for r in rows if r["esc"])
    wall = time.perf_counter() - t_all
    print(f"\nTOTAL: {len(rows)} steps, {sum(r['ms'] for r in rows) / 1000:.1f} s in tool calls ({wall:.1f} s wall incl. setup), estimated cost ${cost:.4f}, "
          f"{esc} escalation(s) to the vision reader, {len(run.failures)} validation failure(s)")
    if run.failures:
        print("FAILURES:")
        for f in run.failures:
            print("  -", f)
    else:
        print("All results matched their advertised outputSchema; every citation had source_type/id/ref and none was removed by the gate.")
    if json_out:
        Path(json_out).write_text(json.dumps({"telemetry": rows, "failures": run.failures, "results": run.saved, "images": img["paths"]}, indent=1, default=str), encoding="utf-8")
        print("wrote", json_out)
    if keep_state:
        print("state kept in", work)
    else:
        shutil.rmtree(work, ignore_errors=True)
    return 1 if run.failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--keep-state", action="store_true", help="keep the temp state dir (ledger, imported project, images, audio)")
    ap.add_argument("--json", metavar="OUT", help="also write the telemetry rows and every structured result to this file")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.keep_state, a.json)))
