"""Persistent, append-only, hash-chained evidence ledger (SQLite).

* survives restarts (state lives in a file), so an agent can pick up after a crash
* tamper-evident: every event commits to the previous event's hash (`verify_chain`)
* nothing is ever overwritten: a human override is a NEW event that points at the old one
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

from .store import Store

STATE_DIR = Path(__file__).resolve().parent.parent / "state"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT, subject TEXT,
  payload TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ev_subject ON events(subject);
CREATE TABLE IF NOT EXISTS received(
  id INTEGER PRIMARY KEY AUTOINCREMENT, receipt_id TEXT, po_id TEXT, po_line INTEGER, qty INTEGER, serials TEXT, zone_id TEXT, status TEXT);
CREATE INDEX IF NOT EXISTS rc_po ON received(po_id, po_line);
CREATE TABLE IF NOT EXISTS handoffs(
  handoff_id TEXT PRIMARY KEY, created TEXT, tool TEXT, request_id TEXT, severity TEXT, reason TEXT, owner_role TEXT,
  subject TEXT, status TEXT, payload TEXT, resolution TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS tag_bindings(
  tag_id TEXT PRIMARY KEY, project_id TEXT, po_id TEXT, po_line INTEGER, asset_tag TEXT, serial TEXT, event_seq INTEGER, ts TEXT);
"""


def _h(prev: str, ts: str, kind: str, actor: str | None, subject: str | None, payload: str) -> str:
    return hashlib.sha256("|".join([prev, ts, kind, actor or "", subject or "", payload]).encode()).hexdigest()


class Ledger:
    def __init__(self, store: Store, path: str | Path | None = None):
        self.store = store
        p = path or os.environ.get("SITEPROOF_DB") or (STATE_DIR / "siteproof.db")
        self.path = str(p)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        if not self.db.execute("SELECT 1 FROM events LIMIT 1").fetchone():
            self._seed()

    # ------------------------------------------------------------------ clock
    def now(self) -> str:
        """Frozen project clock (+1 s per event) keeps benchmark output reproducible; SITEPROOF_CLOCK=real for live use."""
        if os.environ.get("SITEPROOF_CLOCK") == "real":
            from datetime import datetime, timezone
            return datetime.now(timezone.utc).isoformat(timespec="seconds")
        n = self.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        return (self.store.as_of + timedelta(seconds=n)).isoformat(timespec="seconds")

    # ------------------------------------------------------------------ events
    def append(self, kind: str, subject: str | None, payload: dict[str, Any], actor: str | None = None) -> int:
        with self._lock:
            row = self.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row["hash"] if row else "GENESIS"
            ts = self.now()
            body = json.dumps(payload, sort_keys=True, default=str)
            cur = self.db.execute("INSERT INTO events(ts,kind,actor,subject,payload,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
                                  (ts, kind, actor, subject, body, prev, _h(prev, ts, kind, actor, subject, body)))
            self.db.commit()
            return int(cur.lastrowid)

    def events_for(self, subject: str, limit: int = 50) -> list[dict]:
        rows = self.db.execute("SELECT * FROM events WHERE subject=? ORDER BY seq DESC LIMIT ?", (subject, limit)).fetchall()
        return [dict(r, payload=json.loads(r["payload"])) for r in rows][::-1]

    def verify_chain(self) -> bool:
        prev = "GENESIS"
        for r in self.db.execute("SELECT * FROM events ORDER BY seq"):
            if r["prev_hash"] != prev or r["hash"] != _h(prev, r["ts"], r["kind"], r["actor"], r["subject"], r["payload"]):
                return False
            prev = r["hash"]
        return True

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]

    def head_hash(self) -> str | None:
        """Hash of the newest event (the chain head), or None for an empty ledger."""
        r = self.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return r["hash"] if r else None

    def event(self, seq: int) -> dict | None:
        r = self.db.execute("SELECT * FROM events WHERE seq=?", (int(seq),)).fetchone()
        return dict(r, payload=json.loads(r["payload"])) if r else None

    # ------------------------------------------------------------------ physical gate tags (TAG:SP-xxxx stickers)
    def tag_binding(self, tag_id: str) -> dict | None:
        """Current binding of a gate tag in THIS project's ledger (None = never bound). The TAG_BOUND event in the
        hash chain is the source of truth; the table is its index (rebuilt from events if it is ever missing a row)."""
        r = self.db.execute("SELECT * FROM tag_bindings WHERE tag_id=?", (tag_id,)).fetchone()
        if r:
            return dict(r)
        for e in self.db.execute("SELECT * FROM events WHERE kind='TAG_BOUND' AND subject=? ORDER BY seq DESC LIMIT 1", (f"TAG:{tag_id}",)):
            p = json.loads(e["payload"])
            return {"tag_id": tag_id, "project_id": p.get("project_id"), "po_id": p.get("po_id"), "po_line": p.get("po_line"),
                    "asset_tag": p.get("asset_tag"), "serial": p.get("serial"), "event_seq": e["seq"], "ts": e["ts"]}
        return None

    def tag_bindings_for(self, asset_tag: str, serial: str | None = None) -> list[dict]:
        """Every gate-tag binding that names this asset tag or serial, oldest event first. The tag_bindings table is the index;
        a TAG_BOUND event in the chain that the table lacks is still returned (the event is the source of truth)."""
        rows = [dict(r) for r in self.db.execute(
            "SELECT * FROM tag_bindings WHERE asset_tag=? OR (serial IS NOT NULL AND serial<>'' AND serial=?) ORDER BY event_seq", (asset_tag, serial or ""))]
        seen = {r["tag_id"] for r in rows}
        for e in self.db.execute("SELECT * FROM events WHERE kind='TAG_BOUND' ORDER BY seq"):
            p = json.loads(e["payload"])
            tid = p.get("tag_id")
            if tid and tid not in seen and (p.get("asset_tag") == asset_tag or (serial and p.get("serial") == serial)):
                seen.add(tid)
                rows.append({"tag_id": tid, "project_id": p.get("project_id"), "po_id": p.get("po_id"), "po_line": p.get("po_line"),
                             "asset_tag": p.get("asset_tag"), "serial": p.get("serial"), "event_seq": e["seq"], "ts": e["ts"]})
        return sorted(rows, key=lambda r: (r.get("event_seq") or 0))

    def bind_tag(self, tag_id: str, po_id: str, po_line: int, asset_tag: str | None, serial: str | None, source: dict, actor: str | None = None) -> int:
        """Append a hash-chained TAG_BOUND event and index it. Caller must have checked for conflicts first."""
        with self._lock:
            pid = self.store.project.get("project_id")
            seq = self.append("TAG_BOUND", f"TAG:{tag_id}", {"tag_id": tag_id, "project_id": pid, "po_id": po_id, "po_line": po_line,
                                                             "asset_tag": asset_tag, "serial": serial, **source}, actor=actor)
            self.db.execute("INSERT OR REPLACE INTO tag_bindings VALUES(?,?,?,?,?,?,?,?)",
                            (tag_id, pid, po_id, po_line, asset_tag, serial, seq, self.event(seq)["ts"]))
            self.db.commit()
            return seq

    # ------------------------------------------------------------------ cumulative receiving ledger (3-way-match side)
    def received_qty(self, po_id: str, line: int) -> int:
        r = self.db.execute("SELECT COALESCE(SUM(qty),0) q FROM received WHERE po_id=? AND po_line=? AND status!='REJECTED'", (po_id, line)).fetchone()
        return int(r["q"])

    def receipts_for(self, po_id: str, line: int) -> list[dict]:
        """Receipts recorded in the cumulative receiving table for one PO line, in insertion order (REJECTED ones included, with their status)."""
        return [{"receipt_id": r["receipt_id"], "qty": r["qty"], "serials": json.loads(r["serials"] or "[]"), "zone_id": r["zone_id"], "status": r["status"]}
                for r in self.db.execute("SELECT receipt_id, qty, serials, zone_id, status FROM received WHERE po_id=? AND po_line=? ORDER BY id", (po_id, line))]

    def received_serials(self, po_id: str, line: int) -> dict[str, str]:
        out: dict[str, str] = {}
        for r in self.db.execute("SELECT receipt_id, serials FROM received WHERE po_id=? AND po_line=? AND status!='REJECTED'", (po_id, line)):
            for s in json.loads(r["serials"] or "[]"):
                out[s] = r["receipt_id"]
        return out

    def commit_receipt(self, receipt_id: str, po_id: str, po_line: int, qty: int, serials: list[str], zone_id: str | None, status: str = "ACCEPTED") -> None:
        with self._lock:
            self.db.execute("INSERT INTO received(receipt_id,po_id,po_line,qty,serials,zone_id,status) VALUES(?,?,?,?,?,?,?)",
                            (receipt_id, po_id, po_line, qty, json.dumps(serials), zone_id, status))
            self.db.commit()

    # ------------------------------------------------------------------ asset observations (custody)
    def last_location(self, tag: str) -> dict | None:
        evs = [e for e in self.events_for(tag, 200) if e["kind"] in ("ASSET_RECEIVED", "ASSET_OBSERVED", "ASSET_MOVED_REPORTED")]
        return evs[-1] if evs else None

    def zone_contents(self, zone_id: str) -> list[dict]:
        latest: dict[str, dict] = {}
        for r in self.db.execute("SELECT * FROM events WHERE kind IN ('ASSET_RECEIVED','ASSET_OBSERVED','ASSET_MOVED_REPORTED') ORDER BY seq"):
            p = json.loads(r["payload"])
            latest[r["subject"]] = dict(tag=r["subject"], zone_id=p.get("zone_id"), ts=r["ts"], kind=r["kind"], grade=p.get("grade"), seq=r["seq"])
        return [v for v in latest.values() if v["zone_id"] == zone_id]

    # ------------------------------------------------------------------ handoffs
    def open_handoff(self, tool: str, request_id: str, severity: str, reason: str, owner_role: str, subject: str | None, payload: dict) -> str:
        with self._lock:
            n = self.db.execute("SELECT COUNT(*) c FROM handoffs").fetchone()["c"] + 1
            hid = f"HO-{n:04d}"
            self.db.execute("INSERT INTO handoffs VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                            (hid, self.now(), tool, request_id, severity, reason, owner_role, subject, "OPEN", json.dumps(payload, default=str)))
            self.db.commit()
        return hid

    def list_handoffs(self, status: str | None = None, severity: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM handoffs WHERE 1=1", []
        if status:
            q += " AND status=?"; args.append(status)
        if severity:
            q += " AND severity=?"; args.append(severity)
        return [dict(r) for r in self.db.execute(q + " ORDER BY created, handoff_id", args)]

    def get_handoff(self, hid: str) -> dict | None:
        r = self.db.execute("SELECT * FROM handoffs WHERE handoff_id=?", (hid,)).fetchone()
        return dict(r) if r else None

    def resolve_handoff(self, hid: str, resolution: dict) -> None:
        with self._lock:
            self.db.execute("UPDATE handoffs SET status='RESOLVED', resolution=? WHERE handoff_id=?", (json.dumps(resolution), hid))
            self.db.commit()

    # ------------------------------------------------------------------ kv (speech cache)
    def kv_get(self, k: str) -> Any:
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else None

    def kv_set(self, k: str, v: Any) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v)))
            self.db.commit()

    # ------------------------------------------------------------------ seed from signed historic receipts
    def _seed(self) -> None:
        for r in self.store.prior_receipts:
            self.commit_receipt(r["receipt_id"], r["po_id"], r["po_line"], r["qty"], r["serials"], r["zone_id"], "ACCEPTED")
            for s in r["serials"]:
                tag = self.store.serial_to_tag.get(s)
                if tag:
                    self.append("ASSET_RECEIVED", tag, {"zone_id": r["zone_id"], "receipt_id": r["receipt_id"], "serial": s, "grade": "B",
                                                       "observed_at": (r["date"] + "T09:00:00+05:30") if r.get("date") else None,
                                                       "source": r.get("source") or f"signed gate receipt {r['receipt_id']} (slip {r['slip_no']})", "seeded": True}, actor="SEED")
            self.append("RECEIPT_SEEDED", r["po_id"], {"receipt_id": r["receipt_id"], "po_line": r["po_line"], "qty": r["qty"]}, actor="SEED")
            if r.get("gate_tag") and len(r["serials"]) == 1:   # gate tag stuck on at that signed receipt (one unit -> one tag)
                s = r["serials"][0]
                self.bind_tag(r["gate_tag"], r["po_id"], r["po_line"], self.store.serial_to_tag.get(s), s,
                              {"receipt_id": r["receipt_id"], "slip_no": r.get("slip_no"), "gate_id": r.get("gate"), "basis": f"signed gate receipt {r['receipt_id']}", "seeded": True},
                              actor="SEED")
