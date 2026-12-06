"""Field Companion: a thin web client of the SAME Engine the MCP server wraps. No business logic lives here.

* `/` is the phone-first Field PWA (siteproof/web/app.js). It decides nothing: every verdict, reason and action it shows comes
  from the tool result. `/console` is the older reviewer console.
* `POST /api/field/call` and `/api/field/sync` call the tools through the REAL MCP server object (`server.build(engine)`)
  using the MCP SDK's in-memory client transport: JSON-RPC `tools/call` framing, argument validation and structured
  output are exactly what an MCP client gets, but it is in-process (no network MCP connection).

Run:  uv run python -m siteproof.webapp     ->  http://127.0.0.1:8080   (see docs/FIELD_APP.md for phone / HTTPS)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from .engine import AUDIO_EXT, IMG_EXT, Engine

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"
MEDIA_DIR = ROOT / "data" / "helios" / "media"
CASES_FILE = ROOT / "eval" / "cases.json"
MAX_UPLOAD = 25 * 1024 * 1024


# ---------------------------------------------------------------------------------------------- traffic-light mapping
# Presentation only. app.js carries the same table (tests/test_webapp.py asserts they match). Anything not listed, a
# missing verdict, or a tool error is GREY ("No decision, ask a human"): a missing field never maps to green.
VERDICT_LIGHT: dict[str, str] = {"PROCEED": "green", "PROCEED_WITH_NOTES": "green", "NEEDS_HUMAN_REVIEW": "amber", "HOLD": "red"}


def traffic_light(verdict: Any) -> str:
    return VERDICT_LIGHT.get(verdict, "grey") if isinstance(verdict, str) else "grey"


# ---------------------------------------------------------------------------------------------- field tool gateway
FIELD_TOOLS: dict[str, set[str]] = {
    "check_install": {"image", "zone_id", "device_id", "lift_weight_kg", "evidence"},
    "check_delivery": {"slip_image", "cargo_images", "gate_id", "driver_id", "po_hint", "manual_counts", "damage_notes", "commit", "evidence"},
    "log_site_note": {"audio", "transcript", "device_id", "zone_id"},
    "query_asset": {"query"},
    "list_handoffs": {"status", "severity"},
    "resolve_handoff": {"handoff_id", "reviewer_role", "decision", "notes"},
}   # import_project_records is deliberately NOT exposed to the browser (it reads server-side paths)
IDEM_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")
MAX_BODY = 60 * 1024 * 1024
MAX_SYNC_ITEMS = 50
_B64 = re.compile(r"[A-Za-z0-9+/=\s]+")


def _b64_len(ref: str) -> int:
    payload = ref.split(",", 1)[-1]
    return max(0, len(payload) * 3 // 4 - payload[-4:].count("="))


def _is_blob(v: Any) -> bool:
    return isinstance(v, str) and (v.startswith("data:") or (len(v) > 512 and _B64.fullmatch(v[:512]) is not None))


def redact_args(v: Any) -> Any:
    """Copy of a tool-argument tree with every embedded image/audio replaced by `<base64 N bytes>` (what the inspector shows)."""
    if isinstance(v, dict):
        return {k: redact_args(x) for k, x in v.items()}
    if isinstance(v, list):
        return [redact_args(x) for x in v]
    if _is_blob(v):
        return f"<base64 {_b64_len(v)} bytes>"
    return v


class IdemStore:
    """Idempotency keys -> the response already returned for them. A replayed key never re-runs a tool (so a retried queue
    item cannot double-post a check or a receipt). SQLite file next to the ledger (or in memory for :memory: ledgers)."""

    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS idem(k TEXT PRIMARY KEY, tool TEXT NOT NULL, created TEXT NOT NULL, response TEXT NOT NULL)")
        self.db.commit()

    def get(self, key: str) -> tuple[str, dict] | None:
        r = self.db.execute("SELECT tool, response FROM idem WHERE k=?", (key,)).fetchone()
        return (r[0], json.loads(r[1])) if r else None

    def put(self, key: str, tool: str, response: dict) -> None:
        self.db.execute("INSERT OR IGNORE INTO idem VALUES(?,?,?,?)", (key, tool, time.strftime("%Y-%m-%dT%H:%M:%S"), json.dumps(response, default=str)))
        self.db.commit()

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM idem").fetchone()[0])


# ---------------------------------------------------------------------------------------------- evidence pack (markdown)
def _cell(v: Any) -> str:
    if v is None or v == "":
        return "unknown"
    if isinstance(v, (dict, list)):
        v = json.dumps(v, sort_keys=True, default=str)
    return str(v).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    if not rows:
        return ["_none on record_", ""]
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out + [""]


def pack_markdown(p: dict) -> str:
    i, po, fat, loc, ch = p["identity"], p["purchase_order"], p["fat"], p["location"], p["chain"]
    L: list[str] = [f"# {p['title']}: {i['tag']}", "",
                    f"SYNTHETIC DATA. Project {_cell(p['project'].get('project_id'))} ({_cell(p['project'].get('name'))}), record as of {_cell(p['record_as_of'])}.",
                    "Only what the SiteProof ledger and record store hold is listed. Anything else is shown as `unknown`.", "",
                    "## 1. Identity", ""]
    L += _table(["field", "value"], [[k, i.get(k)] for k in ("tag", "model", "serial", "vendor", "approved_zone", "grid", "submittal", "install_task", "po")])
    L += ["## 2. Purchase order line and cumulative receipts", ""]
    L += _table(["field", "value"], [[k, po.get(k)] for k in ("po_id", "po_line", "vendor", "sku", "ordered", "received_to_date", "remaining", "promised_date")])
    L += ["Receipts on this PO line (seeded history and live commits):", ""]
    L += _table(["receipt_id", "qty", "serials", "zone", "status", "source"], [[r.get("receipt_id"), r.get("qty"), ", ".join(r.get("serials") or []), r.get("zone_id"), r.get("status"), r.get("source")] for r in po["receipts"]])
    L += ["## 3. FAT status for this serial", ""]
    L += _table(["field", "value"], [["serial", i.get("serial")], ["fat_status", fat.get("status")], ["open_punch", "; ".join(f"{x.get('punch_id')} {x.get('text')}" for x in fat.get("open_punch") or []) or ("none" if fat.get("known") else None)]])
    L += ["## 4. Location history (with evidence grades)", ""]
    L += [f"Approved zone: {_cell(loc['approved_zone'])}. Last seen: {_cell((loc['last_seen'] or {}).get('zone_id'))} (grade {_cell((loc['last_seen'] or {}).get('grade'))}).", ""]
    L += _table(["seq", "ts", "kind", "zone", "grade", "reported_only", "source"], [[e["seq"], e["ts"], e["kind"], e.get("zone_id"), e.get("grade"), e.get("reported_only"), e.get("source")] for e in loc["history"]])
    L += ["## 5. Readiness and checks (query_asset)", "", f"Readiness: **{p['readiness']['readiness']}**; verdict {p['readiness']['verdict']}. {p['readiness']['summary']}", ""]
    L += _table(["check", "status", "grade", "observed", "citations"], [[c["check_id"], c["status"], c["evidence_grade"], c.get("observed"), "; ".join(f"{x['source_type']}:{x['id']} {x['ref']}" for x in c.get("citations", []))] for c in p["readiness"]["checks"]])
    L += ["## 6. Human handoffs and resolutions", ""]
    L += _table(["handoff", "created", "severity", "reason", "status", "resolution"], [[h["handoff_id"], h["created"], h["severity"], h["reason"], h["status"], h.get("resolution")] for h in p["handoffs"]])
    L += ["## 7. Gate tag bindings", ""]
    L += _table(["tag", "po", "line", "asset", "serial", "event_seq", "ts"], [[b.get("tag_id"), b.get("po_id"), b.get("po_line"), b.get("asset_tag"), b.get("serial"), b.get("event_seq"), b.get("ts")] for b in p["tag_bindings"]])
    L += ["## 8. Ledger events for this asset", ""]
    L += _table(["seq", "ts", "kind", "actor", "hash", "citation", "payload"], [[e["seq"], e["ts"], e["kind"], e["actor"], e["hash"], f"{e['citation']['source_type']} {e['citation']['ref']}", e["payload"]] for e in p["events"]])
    L += ["## 9. Chain verification", "", f"Hash chain verified: **{ch['verified']}** ({ch['events_total']} events in the ledger, {ch['asset_events']} for this asset). Head hash: `{_cell(ch['head_hash'])}`.", "",
          "## 10. Unknowns (explicit)", ""] + [f"- {u}" for u in p["unknowns"]] + ["", "## 11. Not held by SiteProof", ""] + [f"- {u}" for u in p["not_held"]] + [""]
    return "\n".join(L)


class Trace:
    """Ring buffer of the last tool calls, so the page can show what Amber's MCP calls would look like."""

    def __init__(self, n: int = 20):
        self.items: deque[dict] = deque(maxlen=n)

    def add(self, tool: str, args: dict, t0: float, verdict: str | None, error: str | None = None) -> None:
        self.items.appendleft({"ts": time.strftime("%H:%M:%S"), "tool": tool, "args": args,
                               "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "verdict": verdict, "error": error})


def create_app(engine: Engine | None = None, media_dir: Path | None = None) -> FastAPI:
    media = Path(media_dir or MEDIA_DIR).resolve()
    if engine is None:
        db = os.environ.get("SITEPROOF_DB") or str(Path(tempfile.mkdtemp(prefix="siteproof-web-")) / "web.db")
        engine = Engine(db_path=db)
    eng = engine
    trace = Trace()
    lock = threading.Lock()          # the OCR / ASR singletons are not thread-safe: one tool call at a time
    app = FastAPI(title="SiteProof Field Companion", docs_url=None, redoc_url=None)

    # ------------------------------------------------------------------ helpers
    def call(tool: str, args: dict, fn) -> JSONResponse:
        t0 = time.perf_counter()
        try:
            with lock:
                res = fn()
        except (ValueError, FileNotFoundError) as e:
            trace.add(tool, args, t0, None, str(e))
            return JSONResponse({"error": str(e)}, status_code=400)
        d = res.model_dump(mode="json")
        trace.add(tool, args, t0, d.get("verdict") or d.get("status"))
        return JSONResponse(d)

    def sample_path(name: str, exts: set[str]) -> Path:
        p = (media / name).resolve()
        if not p.is_relative_to(media) or not p.is_file() or p.suffix.lower() not in exts:
            raise ValueError(f"unknown sample {name!r}")
        return p

    async def save_upload(up: UploadFile, tmp: Path, exts: set[str]) -> Path:
        ext = Path(up.filename or "").suffix.lower()
        if ext not in exts:
            raise ValueError(f"unsupported file type {ext!r}")
        data = await up.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise ValueError("file too large")
        p = tmp / f"upload-{uuid.uuid4().hex[:8]}{ext}"
        p.write_bytes(data)
        return p

    async def resolve_one(up: UploadFile | None, sample: str | None, tmp: Path, exts: set[str]) -> str | None:
        if up is not None and getattr(up, "filename", None):
            return str(await save_upload(up, tmp, exts))
        if sample:
            return str(sample_path(sample, exts))
        return None

    def opt(v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None

    # ------------------------------------------------------------------ pages / media
    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html", media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/console")
    def console():
        return FileResponse(WEB_DIR / "console.html", media_type="text/html")

    # PWA shell: a fixed whitelist (sw.js must live at the root to control the whole origin)
    static_files = {"app.js": "text/javascript", "styles.css": "text/css", "sw.js": "text/javascript",
                    "manifest.webmanifest": "application/manifest+json"}

    @app.get("/{name}")
    def static_root(name: str):
        if name not in static_files or not (WEB_DIR / name).is_file():
            raise HTTPException(404, "not found")
        h = {"Cache-Control": "no-cache"}
        if name == "sw.js":
            h["Service-Worker-Allowed"] = "/"
        return FileResponse(WEB_DIR / name, media_type=static_files[name], headers=h)

    @app.get("/icons/{name}")
    def icon(name: str):
        p = (WEB_DIR / "icons" / name).resolve()
        if not p.is_relative_to(WEB_DIR / "icons") or not p.is_file() or p.suffix.lower() not in (".png", ".svg"):
            raise HTTPException(404, "not found")
        return FileResponse(p, headers={"Cache-Control": "no-cache"})

    @app.get("/api/samples")
    def samples():
        files = sorted(p.name for p in media.glob("*") if p.suffix.lower() in IMG_EXT)
        audio = sorted(f"audio/{p.name}" for p in (media / "audio").glob("*") if p.suffix.lower() in AUDIO_EXT)
        cases = []
        if CASES_FILE.exists():
            cases = [{"id": c["id"], "tool": c["tool"], "args": c.get("args", {}), "why": c.get("why", ""),
                      "expect_verdict": c.get("expect_verdict")} for c in json.loads(CASES_FILE.read_text(encoding="utf-8"))]
        return {"plates": [f for f in files if f.startswith("I")], "slips": [f for f in files if f.endswith("_slip.jpg")],
                "cargo": [f for f in files if f.endswith("_cargo.jpg")], "audio": audio, "cases": cases,
                "defaults": {"device_id": "DEV-SYN-04", "driver_id": "DRV-SYN-19", "gate_id": "GATE-1"}}

    @app.get("/api/media/{name:path}")
    def media_file(name: str):
        p = (media / name).resolve()
        if not p.is_relative_to(media) or not p.is_file() or p.suffix.lower() not in (IMG_EXT | AUDIO_EXT):
            raise HTTPException(404, "not found")
        return FileResponse(p)

    # ------------------------------------------------------------------ tools (thin pass-through to Engine)
    @app.post("/api/check_install")
    async def check_install(image: UploadFile | None = File(None), sample: str | None = Form(None), zone_id: str | None = Form(None),
                            device_id: str | None = Form(None), lift_weight_kg: str | None = Form(None)):
        tmp = Path(tempfile.mkdtemp(prefix="sp-up-"))
        try:
            try:
                img = await resolve_one(image, sample, tmp, IMG_EXT)
                if not img:
                    raise ValueError("provide an image upload or a sample name")
                lift = float(lift_weight_kg) if opt(lift_weight_kg) else None
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            args = {"image": sample or "upload", "zone_id": opt(zone_id), "device_id": opt(device_id), "lift_weight_kg": lift}
            return call("check_install", args, lambda: eng.check_install(img, opt(zone_id), opt(device_id), lift))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @app.post("/api/check_delivery")
    async def check_delivery(slip: UploadFile | None = File(None), cargo: list[UploadFile] = File(default=[]),
                             slip_sample: str | None = Form(None), cargo_samples: str | None = Form(None),
                             gate_id: str | None = Form(None), driver_id: str | None = Form(None), po_hint: str | None = Form(None),
                             manual_counts: str | None = Form(None), damage_notes: str | None = Form(None), commit: str | None = Form(None)):
        tmp = Path(tempfile.mkdtemp(prefix="sp-up-"))
        try:
            try:
                slip_p = await resolve_one(slip, slip_sample, tmp, IMG_EXT)
                if not slip_p:
                    raise ValueError("provide a delivery-note image upload or a slip sample name")
                cargo_ps = [str(await save_upload(u, tmp, IMG_EXT)) for u in cargo if getattr(u, "filename", None)]
                cargo_ps += [str(sample_path(n.strip(), IMG_EXT)) for n in (cargo_samples or "").split(",") if n.strip()]
                counts = {str(k): int(v) for k, v in json.loads(manual_counts).items()} if opt(manual_counts) else None
            except (ValueError, TypeError, AttributeError) as e:   # includes JSONDecodeError
                return JSONResponse({"error": f"bad input: {e}"}, status_code=400)
            do_commit = (commit or "").lower() in ("1", "true", "on", "yes")
            args = {"slip_image": slip_sample or "upload", "cargo_images": [Path(c).name if not Path(c).name.startswith("upload-") else "upload" for c in cargo_ps],
                    "gate_id": opt(gate_id), "driver_id": opt(driver_id), "po_hint": opt(po_hint), "manual_counts": counts,
                    "damage_notes": opt(damage_notes), "commit": do_commit}
            return call("check_delivery", args, lambda: eng.check_delivery(slip_p, cargo_ps, opt(gate_id), opt(driver_id), opt(po_hint),
                                                                          counts, opt(damage_notes), do_commit))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @app.post("/api/log_site_note")
    async def log_site_note(audio: UploadFile | None = File(None), sample: str | None = Form(None), transcript: str | None = Form(None),
                            device_id: str | None = Form(None), zone_id: str | None = Form(None)):
        tmp = Path(tempfile.mkdtemp(prefix="sp-up-"))
        try:
            try:
                a = await resolve_one(audio, sample, tmp, {".wav"})
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            if not a and not opt(transcript):
                return JSONResponse({"error": "provide an audio upload, a sample name or transcript text"}, status_code=400)
            args = {"audio": sample or ("upload" if a else None), "transcript": (opt(transcript) or "")[:80] or None,
                    "device_id": opt(device_id), "zone_id": opt(zone_id)}
            return call("log_site_note", args, lambda: eng.log_site_note(a, None if a else opt(transcript), opt(device_id), opt(zone_id)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @app.get("/api/query")
    def query(q: str = ""):
        return call("query_asset", {"query": q}, lambda: eng.query_asset(q))

    @app.get("/api/handoffs")
    def handoffs(status: str | None = None, severity: str | None = None):
        return call("list_handoffs", {"status": status, "severity": severity}, lambda: eng.list_handoffs(status, severity))

    @app.post("/api/handoffs/resolve")
    async def resolve(request: Request):
        try:
            b = await request.json()
            hid, role, dec = str(b["handoff_id"]), str(b["reviewer_role"]), str(b["decision"])
        except (ValueError, KeyError):
            return JSONResponse({"error": "handoff_id, reviewer_role and decision are required"}, status_code=400)
        notes = str(b.get("notes", ""))
        return call("resolve_handoff", {"handoff_id": hid, "reviewer_role": role, "decision": dec, "notes": notes[:80]},
                    lambda: eng.resolve_handoff(hid, role, dec, notes))

    @app.get("/api/trace")
    def get_trace():
        return list(trace.items)

    @app.get("/api/meta")
    def meta():
        from .handoffs import DECISIONS, ROLES
        return {"roles": sorted(ROLES), "decisions": sorted(DECISIONS)}


    # ================================================================== Field PWA gateway (real MCP server object, in-memory transport)
    from . import server as server_mod
    mcp_server = server_mod.build(eng)          # the same tool functions an MCP client discovers
    try:
        from mcp.client.client import Client as _McpClient
    except ImportError:                       # MCP SDK 1.x: no in-memory Client here -> direct Engine calls, labelled as such
        _McpClient = None
    transport = "mcp-in-memory" if _McpClient else "engine-direct"
    transport_note = ("Real MCP server object (siteproof.server.build) called through the MCP SDK's in-memory client transport: JSON-RPC tools/call, "
                      "argument validation and structured output are what an MCP client receives. It is in-process, not a network MCP connection."
                      if _McpClient else "MCP SDK in-memory client not available: the Engine tool methods are called directly (no MCP framing).")
    ledger_path = str(getattr(eng.ledger, "path", ":memory:"))
    idem = IdemStore(os.environ.get("SITEPROOF_FIELD_DB") or (":memory:" if ledger_path == ":memory:" else str(Path(ledger_path).with_name(Path(ledger_path).stem + "_field_idem.db"))))

    def _mcp_raw(tool: str, args: dict) -> tuple[dict | None, bool, str | None]:
        """One tool call. Caller holds `lock`. Returns (structured result, is_error, error text)."""
        server_mod._engine = eng              # build() keeps a module-global engine: pin it to THIS app's engine
        if _McpClient is None:
            try:
                r = getattr(eng, tool)(**args)
                return r.model_dump(mode="json"), False, None
            except (ValueError, FileNotFoundError, TypeError) as e:
                return None, True, str(e)

        async def go():
            async with _McpClient(mcp_server) as c:
                return await c.call_tool(tool, args)
        r = asyncio.run(go())
        sc = getattr(r, "structured_content", None) or getattr(r, "structuredContent", None)
        is_err = bool(getattr(r, "is_error", None) or getattr(r, "isError", None))
        if is_err or sc is None:
            text = " ".join(getattr(c, "text", "") for c in (r.content or [])) or "tool returned no structured result"
            return None, True, text
        return sc, False, None

    def run_tool(tool: str, args: dict) -> tuple[dict | None, bool, str | None]:
        with lock:
            return _mcp_raw(tool, args)

    def _ref(ref: Any, exts: set[str], where: str) -> str:
        """Browser-supplied image/audio ref: an embedded data URI, or the name of a bundled sample. Never an arbitrary server path."""
        if not isinstance(ref, str) or not ref:
            raise ValueError(f"{where}: image/audio must be a data URI or a sample name")
        if ref.startswith("data:"):
            return ref
        return str(sample_path(ref, exts))

    def prepare(tool: str, args: dict, tmpdir: Path) -> dict:
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
        extra = set(args) - FIELD_TOOLS[tool]
        if extra:
            raise ValueError(f"unknown argument(s) for {tool}: {sorted(extra)}")
        a = dict(args)
        if tool == "check_install" and a.get("image"):
            a["image"] = _ref(a["image"], IMG_EXT, "image")
        if tool == "check_delivery":
            if a.get("slip_image"):
                a["slip_image"] = _ref(a["slip_image"], IMG_EXT, "slip_image")
            if a.get("cargo_images"):
                a["cargo_images"] = [_ref(x, IMG_EXT, "cargo_images") for x in a["cargo_images"]]
        if tool in ("check_install", "check_delivery") and a.get("evidence"):
            if not isinstance(a["evidence"], list):
                raise ValueError("evidence must be a list")
            a["evidence"] = [{**it, "images": [_ref(x, IMG_EXT, "evidence.images") for x in it.get("images", [])]} if isinstance(it, dict) else it for it in a["evidence"]]
        if tool == "log_site_note" and a.get("audio"):
            ref = _ref(a["audio"], {".wav"}, "audio")
            if ref.startswith("data:"):
                raw = base64.b64decode(ref.split(",", 1)[-1], validate=False)
                if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
                    raise ValueError("audio must be a WAV (the browser converts the recording to 16-bit PCM WAV)")
                if len(raw) > 20 * 1024 * 1024:
                    raise ValueError("audio too large")
                p = tmpdir / f"note-{uuid.uuid4().hex[:8]}.wav"
                p.write_bytes(raw)
                ref = str(p)           # log_site_note takes a path: the temp WAV is deleted right after the call
            a["audio"] = ref
        return a

    def process_call(body: Any, force_preview: bool = False) -> tuple[int, dict]:
        """One field call: validate -> idempotency check -> real MCP tool call -> store the response under the key."""
        if not isinstance(body, dict):
            return 400, {"error": "JSON object expected"}
        tool, args, key = body.get("tool"), body.get("arguments") or {}, body.get("idempotency_key")
        if tool not in FIELD_TOOLS:
            return 400, {"error": f"unknown or unavailable tool {tool!r}; allowed: {sorted(FIELD_TOOLS)}"}
        if key is not None and not (isinstance(key, str) and IDEM_KEY.fullmatch(key)):
            return 400, {"error": "idempotency_key must be 8-100 chars of [A-Za-z0-9._:-]"}
        tmpdir = Path(tempfile.mkdtemp(prefix="sp-field-"))
        try:
            try:
                view_args = redact_args(args)
                exec_args = prepare(tool, args, tmpdir)
            except (ValueError, TypeError, AttributeError, FileNotFoundError) as e:
                return 400, {"error": f"bad input: {e}"}
            notes: list[str] = []
            if force_preview and tool == "check_delivery" and exec_args.get("commit"):
                exec_args["commit"], view_args["commit"] = False, False
                notes.append("commit forced to false: queued captures replay as previews (the capture time is not carried into the ledger)")
            t0 = time.perf_counter()
            with lock:
                if key:
                    prev = idem.get(key)
                    if prev:
                        if prev[0] != tool:
                            return 409, {"error": f"idempotency_key already used for {prev[0]}"}
                        trace.add(tool, view_args, t0, (prev[1].get("result") or {}).get("verdict"), "replayed " + key)
                        return 200, {**prev[1], "replayed": True}
                result, is_err, err = _mcp_raw(tool, exec_args)
                payload = {"ok": not is_err, "tool": tool, "idempotency_key": key, "replayed": False, "transport": transport, "transport_note": transport_note,
                           "request": {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": tool, "arguments": view_args}},
                           "result": result, "is_error": is_err, "error": err, "notes": notes,
                           "ui": {"light": traffic_light((result or {}).get("verdict"))},
                           "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "captured_at": body.get("captured_at")}
                if key:
                    idem.put(key, tool, payload)
            trace.add(tool, view_args, t0, (result or {}).get("verdict"), err)
            return 200, payload
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    async def read_json(request: Request) -> Any:
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            raise ValueError("request too large")
        try:
            return await request.json()
        except ValueError:
            raise ValueError("body must be JSON") from None

    @app.get("/api/field/status")
    def field_status():
        p = eng.store.project
        return {"project_id": p.get("project_id"), "project_name": p.get("name"), "as_of": p.get("as_of"), "transport": transport,
                "transport_note": transport_note, "tools": sorted(FIELD_TOOLS), "idempotency_keys_stored": idem.count(),
                "traffic_light": VERDICT_LIGHT, "synthetic_ids_only": True}

    @app.post("/api/field/call")
    async def field_call(request: Request):
        try:
            body = await read_json(request)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        code, payload = await run_in_threadpool(process_call, body)
        return JSONResponse(payload, status_code=code)

    @app.post("/api/field/sync")
    async def field_sync(request: Request):
        """Replay a queued batch IN ORDER. Each item carries its own idempotency key, so re-sending a batch (lost response,
        double tap) returns the stored results and runs nothing twice. Per item: status done | rejected (permanent, do not retry)."""
        try:
            body = await read_json(request)
            items = body["items"]
            if not isinstance(items, list) or len(items) > MAX_SYNC_ITEMS:
                raise ValueError(f"items must be a list of at most {MAX_SYNC_ITEMS}")
        except (ValueError, KeyError, TypeError) as e:
            return JSONResponse({"error": f"bad sync request: {e}"}, status_code=400)
        results = []
        for it in items:
            if not isinstance(it, dict) or not it.get("idempotency_key"):
                results.append({"idempotency_key": (it or {}).get("idempotency_key") if isinstance(it, dict) else None, "status": "rejected", "error": "queued items need an idempotency_key"})
                continue
            code, payload = await run_in_threadpool(process_call, it, True)
            if code == 200:
                results.append({"idempotency_key": it["idempotency_key"], "status": "done", "response": payload})
            else:
                results.append({"idempotency_key": it["idempotency_key"], "status": "rejected", "http_status": code, "error": payload.get("error")})
        return {"results": results, "synced": sum(r["status"] == "done" for r in results)}

    # ------------------------------------------------------------------ asset timeline + evidence pack
    def asset_query(tag: str) -> dict:
        q, is_err, err = _mcp_raw("query_asset", {"query": tag})
        if is_err or not q:
            raise HTTPException(502, err or "query_asset failed")
        if not (q.get("subject") or {}).get("tag") or (q["subject"]["tag"] not in eng.store.assets):
            raise HTTPException(404, f"{tag!r} is not a known asset tag or serial (query_asset verdict {q.get('verdict')}: {q.get('summary')})")
        return q

    @app.get("/api/asset/{tag}/timeline")
    def asset_timeline(tag: str):
        t0 = time.perf_counter()
        with lock:
            q = asset_query(tag)
            chain = eng.ledger.verify_chain()
        trace.add("query_asset", {"query": tag, "via": "timeline"}, t0, q.get("verdict"))
        return {"tag": q["subject"]["tag"], "request_id": q["request_id"], "verdict": q["verdict"], "summary": q["summary"], "readiness": q["readiness"],
                "subject": q["subject"], "custody": q["custody"], "unknowns": q["unknowns"], "next_best_observations": q.get("next_best_observations", []),
                "record_as_of": q.get("record_as_of"), "ledger_chain_ok": chain, "source": "query_asset"}

    LOC_KINDS = ("ASSET_RECEIVED", "ASSET_OBSERVED", "ASSET_MOVED_REPORTED")

    def make_pack(q: dict) -> dict:
        store, ledger = eng.store, eng.ledger
        tag = q["subject"]["tag"]
        a = store.assets[tag]
        po_id = a.get("po_id") or None
        pl_no = int(a["po_line"]) if str(a.get("po_line") or "").strip().isdigit() else None
        po = store.pos.get(po_id) if po_id else None
        ln = store.po_line.get((po_id, pl_no)) if po_id and pl_no else None
        events = ledger.events_for(tag, 1000)
        receipts: list[dict] = []
        if po_id and pl_no:
            for r in store.prior_receipts:
                if r["po_id"] == po_id and r["po_line"] == pl_no:
                    receipts.append({"receipt_id": r["receipt_id"], "qty": r["qty"], "serials": r["serials"], "zone_id": r.get("zone_id"), "status": "ACCEPTED",
                                     "source": r.get("source") or f"signed gate receipt (slip {r.get('slip_no')})"})
            for r in ledger.db.execute("SELECT receipt_id, qty, serials, zone_id, status FROM received WHERE po_id=? AND po_line=? ORDER BY id", (po_id, pl_no)):
                if not any(x["receipt_id"] == r["receipt_id"] for x in receipts):
                    receipts.append({"receipt_id": r["receipt_id"], "qty": r["qty"], "serials": json.loads(r["serials"] or "[]"), "zone_id": r["zone_id"], "status": r["status"], "source": "ledger receiving table"})
        received = ledger.received_qty(po_id, pl_no) if po_id and pl_no else None
        fr = store.fat.get(a.get("serial") or "")
        history = [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "zone_id": e["payload"].get("zone_id"), "grade": e["payload"].get("grade"),
                    "observed_at": e["payload"].get("observed_at"), "reported_only": bool(e["payload"].get("reported_only")), "source": e["payload"].get("source")}
                   for e in events if e["kind"] in LOC_KINDS]
        handoffs = []
        for h in ledger.list_handoffs():
            if h["subject"] == tag:
                handoffs.append({**{k: h[k] for k in ("handoff_id", "created", "tool", "request_id", "severity", "reason", "owner_role", "status", "subject")},
                                 "resolution": json.loads(h["resolution"]) if h["resolution"] else None})
        binds = [dict(r) for r in ledger.db.execute("SELECT * FROM tag_bindings WHERE asset_tag=? OR (serial IS NOT NULL AND serial=?) ORDER BY event_seq", (tag, a.get("serial") or ""))]
        head = ledger.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        unknowns = list(q.get("unknowns") or [])
        if not po or not ln:
            unknowns.append("PO line: the asset has no resolvable PO line in the records")
        if fr is None:
            unknowns.append(f"FAT status: no register entry for serial {a.get('serial') or '(no serial on record)'}")
        if not any(e["kind"] == "ASSET_RECEIVED" for e in events):
            unknowns.append("goods receipt: no ASSET_RECEIVED event for this asset in the ledger")
        if not history:
            unknowns.append("location: no custody event (receipt, sighting or reported move) for this asset")
        if not binds:
            unknowns.append("gate tag: no gate tag (TAG:SP-xxxx) is bound to this asset")
        if not any(e["kind"] == "INSTALL_CHECK" for e in events):
            unknowns.append("install check: no INSTALL_CHECK event attributed to this asset")
        unknowns.append("handoffs are attributed to an asset only when the handoff subject equals the asset tag; handoffs without a subject are not listed here")
        events_out = [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "actor": e["actor"], "hash": e["hash"], "prev_hash": e["prev_hash"], "payload": e["payload"],
                       "citation": {"source_type": "LEDGER", "id": "ledger", "ref": f"event #{e['seq']}"}} for e in events]
        return {
            "schema": "siteproof.evidence_pack/1", "title": "Goods Receipt / L2 SAT Evidence Pack", "synthetic": True,
            "project": {"project_id": store.project.get("project_id"), "name": store.project.get("name")}, "record_as_of": q.get("record_as_of"),
            "identity": {"tag": tag, "model": a.get("model"), "serial": a.get("serial") or None, "vendor": (po or {}).get("vendor"), "approved_zone": a.get("zone_id"),
                         "grid": a.get("grid"), "submittal": q["subject"].get("submittal"), "install_task": a.get("install_task_id") or None, "po": q["subject"].get("po")},
            "purchase_order": {"po_id": po_id, "po_line": pl_no, "vendor": (po or {}).get("vendor"), "sku": (ln or {}).get("sku"), "ordered": (ln or {}).get("qty_ordered"),
                               "received_to_date": received, "remaining": (ln["qty_ordered"] - received) if ln and received is not None else None,
                               "promised_date": (ln or {}).get("promised_date"), "receipts": receipts},
            "fat": {"known": fr is not None, "status": (fr or {}).get("status"), "open_punch": (fr or {}).get("open_punch") or [], "record": fr},
            "location": {"approved_zone": a.get("zone_id"), "last_seen": history[-1] if history else None, "history": history},
            "readiness": {"readiness": q["readiness"], "verdict": q["verdict"], "summary": q["summary"], "request_id": q["request_id"],
                          "checks": [{k: c.get(k) for k in ("check_id", "category", "status", "expected", "observed", "explanation", "evidence_grade", "citations")} for c in q["checks"]]},
            "handoffs": handoffs, "tag_bindings": binds, "events": events_out,
            "chain": {"verified": ledger.verify_chain(), "events_total": ledger.count(), "asset_events": len(events), "head_hash": head["hash"] if head else None},
            "unknowns": unknowns,
            "not_held": ["Photographs: only redacted in-memory working copies exist during a check; no image is stored by SiteProof.",
                         "Signatures or sign-offs: the receipt is a DRAFT pending clerk approval; no signature is held.",
                         "L2 SAT test results (readings, witness sign-off): SiteProof holds receipt, location and install-readiness evidence only."]}

    @app.get("/api/asset/{tag}/evidence-pack")
    def evidence_pack(tag: str, format: str = "json"):
        if format not in ("json", "md"):
            raise HTTPException(400, "format must be json or md")
        t0 = time.perf_counter()
        with lock:
            q = asset_query(tag)
            pack = make_pack(q)
        trace.add("query_asset", {"query": tag, "via": "evidence-pack"}, t0, q.get("verdict"))
        name = f"evidence-pack-{pack['identity']['tag']}"
        if format == "md":
            return PlainTextResponse(pack_markdown(pack), media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}.md"'})
        return Response(json.dumps(pack, indent=1, default=str), media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{name}.json"'})

    app.state.field_idem = idem

    app.state.engine = eng
    return app


def __getattr__(name: str):          # `siteproof.webapp:app` still works for uvicorn, but importing create_app has no side effects
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)


_app: FastAPI | None = None


def main() -> None:
    import uvicorn
    ap = argparse.ArgumentParser(description="SiteProof Field PWA + reviewer console")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"), help="0.0.0.0 to reach it from a phone on the same Wi-Fi (no authentication: synthetic data only)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    ap.add_argument("--ssl-certfile", help="PEM certificate (camera needs HTTPS off localhost)")
    ap.add_argument("--ssl-keyfile", help="PEM private key")
    a = ap.parse_args()
    uvicorn.run(create_app(), host=a.host, port=a.port, log_level="info", ssl_certfile=a.ssl_certfile, ssl_keyfile=a.ssl_keyfile)


if __name__ == "__main__":
    main()
