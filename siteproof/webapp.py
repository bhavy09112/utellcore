"""Field Companion: a thin web client of the SAME Engine the MCP server wraps. No business logic lives here.

Run:  uv run python -m siteproof.webapp     ->  http://127.0.0.1:8080
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from .engine import AUDIO_EXT, IMG_EXT, Engine

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"
MEDIA_DIR = ROOT / "data" / "helios" / "media"
CASES_FILE = ROOT / "eval" / "cases.json"
MAX_UPLOAD = 25 * 1024 * 1024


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
        return FileResponse(WEB_DIR / "index.html", media_type="text/html")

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
    uvicorn.run(create_app(), host="127.0.0.1", port=int(os.environ.get("PORT", "8080")), log_level="info")


if __name__ == "__main__":
    main()
