"""Smoke tests for the Field Companion web client: real Engine, temp DB, real sample media (no stubs)."""
from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("httpx")      # TestClient dependency
from fastapi.testclient import TestClient  # noqa: E402

from siteproof.engine import Engine  # noqa: E402
from siteproof.webapp import MEDIA_DIR, create_app  # noqa: E402

pytestmark = pytest.mark.skipif(not (MEDIA_DIR / "I1.jpg").exists(), reason="sample media not generated")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db = tmp_path_factory.mktemp("web") / "web.db"
    return TestClient(create_app(Engine(db_path=str(db))))


def test_index_and_samples(client):
    r = client.get("/")
    assert r.status_code == 200 and "Field Companion" in r.text
    assert not re.search(r"https?://(?!127\.0\.0\.1|localhost)", r.text.replace("http://www.w3.org", "")), "page must work offline (no CDN)"
    s = client.get("/api/samples").json()
    assert "I1.jpg" in s["plates"] and "G1_slip.jpg" in s["slips"] and "G1_cargo.jpg" in s["cargo"]
    assert any(a.endswith("V1.wav") for a in s["audio"]) and any(c["id"] == "I1" for c in s["cases"])
    assert s["defaults"]["device_id"] == "DEV-SYN-04" and s["defaults"]["driver_id"] == "DRV-SYN-19"


def test_media_is_confined(client):
    assert client.get("/api/media/I1.jpg").status_code == 200
    assert client.get("/api/media/audio/V1.wav").status_code == 200
    for bad in ("../../pyproject.toml", "..%2F..%2Fpyproject.toml", "../manifest.json", "manifest.json", "%2e%2e/%2e%2e/siteproof/engine.py"):
        assert client.get(f"/api/media/{bad}").status_code == 404, bad


def test_check_install_sample_and_trace(client):
    r = client.post("/api/check_install", data={"sample": "I1.jpg", "device_id": "DEV-SYN-04"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["tool"] == "check_install" and d["verdict"] in {"PROCEED", "PROCEED_WITH_NOTES", "HOLD", "NEEDS_HUMAN_REVIEW"}
    assert d["checks"] and d["observed"]["serial"]["bbox"] and len(d["observed"]["serial"]["bbox"]) == 4
    tr = client.get("/api/trace").json()
    assert tr[0]["tool"] == "check_install" and tr[0]["verdict"] == d["verdict"] and tr[0]["latency_ms"] > 0
    assert tr[0]["args"]["image"] == "I1.jpg"


def test_check_install_upload_not_kept(client):
    import glob
    import tempfile
    before = set(glob.glob(tempfile.gettempdir() + "/sp-up-*"))
    with open(MEDIA_DIR / "I2.jpg", "rb") as f:
        r = client.post("/api/check_install", files={"image": ("phone.jpg", f, "image/jpeg")}, data={"device_id": "DEV-SYN-04"})
    assert r.status_code == 200, r.text
    assert set(glob.glob(tempfile.gettempdir() + "/sp-up-*")) == before


def test_bad_inputs_are_400(client):
    assert client.post("/api/check_install", data={}).status_code == 400
    assert client.post("/api/check_install", data={"sample": "../../pyproject.toml"}).status_code == 400
    assert client.post("/api/check_install", files={"image": ("x.exe", b"MZ", "application/octet-stream")}).status_code == 400
    assert client.post("/api/check_install", data={"sample": "I1.jpg", "device_id": "Jane Doe"}).status_code == 400   # real-name IDs refused by the engine
    assert client.post("/api/check_delivery", data={"slip_sample": "G1_slip.jpg", "manual_counts": "{oops"}).status_code == 400
    assert client.post("/api/log_site_note", data={}).status_code == 400
    assert client.post("/api/handoffs/resolve", json={}).status_code == 400


def test_delivery_note_query_and_handoff_loop(client):
    d = client.post("/api/check_delivery", data={"slip_sample": "G7_slip.jpg", "cargo_samples": "G7_cargo.jpg", "manual_counts": json.dumps({"2": 4}),
                                                  "driver_id": "DRV-SYN-19"}).json()
    assert d["tool"] == "check_delivery" and d["lines"] is not None and "receipt" in d

    n = client.post("/api/log_site_note", data={"transcript": "We are moving chiller CH-04 to plant room 301 tomorrow morning.", "device_id": "DEV-SYN-04"})
    assert n.status_code == 200 and n.json()["tool"] == "log_site_note"

    q = client.get("/api/query", params={"q": "CH-04"}).json()
    assert q["tool"] == "query_asset" and "unknowns" in q

    h = client.get("/api/handoffs").json()
    assert "open_count" in h and h["ledger_chain_ok"] is True
    meta = client.get("/api/meta").json()
    open_items = [i for i in h["items"] if i["status"] == "OPEN"]
    if open_items:    # the install above on I1 is a HOLD -> must have opened a handoff
        hid = open_items[0]["handoff_id"]
        r = client.post("/api/handoffs/resolve", json={"handoff_id": hid, "reviewer_role": meta["roles"][0], "decision": "CONFIRM_VERDICT", "notes": "ok"})
        assert r.status_code == 200 and r.json()["status"] == "RESOLVED"
        assert client.post("/api/handoffs/resolve", json={"handoff_id": hid, "reviewer_role": meta["roles"][0], "decision": "CONFIRM_VERDICT"}).status_code == 400
        assert client.post("/api/handoffs/resolve", json={"handoff_id": hid, "reviewer_role": "Jane Doe", "decision": "CONFIRM_VERDICT"}).status_code == 400
    tr = client.get("/api/trace").json()
    assert len(tr) <= 20 and {"ts", "tool", "args", "latency_ms", "verdict"} <= set(tr[0])


# ====================================================================================== Field PWA (siteproof/web/app.js + /api/field/*)
import base64  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

from siteproof import webapp as W  # noqa: E402

WEB = W.WEB_DIR


@pytest.fixture()
def fresh():
    return TestClient(create_app(Engine(db_path=":memory:")))


def _uri(name: str) -> str:
    return "data:image/jpeg;base64," + base64.b64encode((MEDIA_DIR / name).read_bytes()).decode()


def test_traffic_light_mapping_and_js_mirror():
    assert W.VERDICT_LIGHT == {"PROCEED": "green", "PROCEED_WITH_NOTES": "green", "NEEDS_HUMAN_REVIEW": "amber", "HOLD": "red"}
    for v in ("PROCEED", "PROCEED_WITH_NOTES"):
        assert W.traffic_light(v) == "green"
    assert W.traffic_light("NEEDS_HUMAN_REVIEW") == "amber" and W.traffic_light("HOLD") == "red"
    # unknown / missing / malformed verdicts are GREY, never green
    for bad in (None, "", "proceed", "PROCEED ", "MAYBE", "APPROVED", 0, 1, True, [], {}, ["PROCEED"]):
        assert W.traffic_light(bad) == "grey", bad
    # the browser carries a mirror of the same table: it must be identical and unknown must fall through to grey
    js = (WEB / "app.js").read_text(encoding="utf-8")
    m = re.search(r"const VERDICT_LIGHT = (\{[^}]*\});", js)
    assert m and json.loads(m.group(1)) == W.VERDICT_LIGHT
    assert 'hasOwnProperty.call(VERDICT_LIGHT, verdict)) ? VERDICT_LIGHT[verdict] : "grey"' in js
    assert 'resp.is_error || !r ? "grey" : light(r.verdict)' in js
    assert "No decision, ask a human" in js and "QUEUED, WILL SYNC" in js
    # the server also ships the table so a client can compare
    assert client_status()["traffic_light"] == W.VERDICT_LIGHT


def client_status():
    return TestClient(create_app(Engine(db_path=":memory:"))).get("/api/field/status").json()


def test_js_contract_strings():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for needle in ("getUserMedia", "BarcodeDetector", "zone lock unavailable on this browser", "MediaRecorder", "indexedDB", "/api/field/sync", "/api/field/call",
                   "idempotency_key", "serviceWorker", "facingMode", "Amber MCP Inspector", "guided_retake", "worker_instruction", "human_checklist"):
        assert needle in js, needle
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for needle in ("Gate Check", "Install Check", "Voice Note", 'capture="environment"', 'rel="manifest"', "/app.js"):
        assert needle in html, needle
    assert "http://" not in html and "https://" not in html and "http://" not in js.replace("http://www.w3.org", "")   # no CDN, works offline


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_app_js_and_sw_parse():
    for f in ("app.js", "sw.js"):
        r = subprocess.run(["node", "--check", str(WEB / f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_redact_args_hides_blobs():
    args = {"evidence": [{"type": "slip", "images": [_uri("G1_slip.jpg"), "G1_slip.jpg"]}], "audio": "data:audio/wav;base64," + "QUJD" * 200, "device_id": "DEV-SYN-04"}
    red = W.redact_args(args)
    assert re.fullmatch(r"<base64 \d+ bytes>", red["evidence"][0]["images"][0]) and red["evidence"][0]["images"][1] == "G1_slip.jpg"
    assert red["audio"] == "<base64 600 bytes>" and red["device_id"] == "DEV-SYN-04"
    assert "base64," not in json.dumps(red)


def test_static_assets_and_pwa_files(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200 and "manifest" in r.headers["content-type"]
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/" and {i["sizes"] for i in m["icons"]} >= {"192x192", "512x512"}
    for ic in m["icons"]:
        assert client.get(ic["src"]).status_code == 200, ic
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and sw.headers.get("service-worker-allowed") == "/"
    assert 'startsWith("/api/")' in sw.text and "caches.open" in sw.text and '"/app.js"' in sw.text    # shell cached, API never cached
    for p in ("/app.js", "/styles.css"):
        assert client.get(p).status_code == 200, p
    home = client.get("/")
    assert home.status_code == 200 and "Gate Check" in home.text and "Voice Note" in home.text
    assert "reviewer console" in client.get("/console").text.lower()
    for bad in ("/nope.txt", "/index.html", "/console.html", "/icons/..%2Fapp.js", "/icons/..%2F..%2Fwebapp.py", "/icons/missing.png"):
        assert client.get(bad).status_code == 404, bad


def test_field_call_goes_through_mcp_and_redacts_request(client):
    ev = [{"type": "nameplate_closeup", "images": [_uri("I2.jpg"), _uri("I2.jpg"), _uri("I2.jpg")]}]
    r = client.post("/api/field/call", json={"tool": "check_install", "idempotency_key": "test-key-0001", "arguments": {"evidence": ev, "device_id": "DEV-SYN-04"}})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["transport"] in ("mcp-in-memory", "engine-direct") and "in-process" in d["transport_note"] or d["transport"] == "engine-direct"
    assert d["request"]["method"] == "tools/call" and d["request"]["params"]["name"] == "check_install"
    sent = d["request"]["params"]["arguments"]["evidence"][0]["images"]
    assert len(sent) == 3 and all(re.fullmatch(r"<base64 \d+ bytes>", s) for s in sent)
    assert "/9j/" not in json.dumps(d["request"])                       # no JPEG payload leaks into the inspector view
    res = d["result"]
    assert res["tool"] == "check_install" and res["verdict"] in W.VERDICT_LIGHT and d["ui"]["light"] == W.traffic_light(res["verdict"])
    assert res["evidence_summary"] and res["evidence_summary"][0]["frames_received"] == 3 and res["privacy_guard"] and res["telemetry"]["models_used"] is not None
    assert d["replayed"] is False and d["is_error"] is False


def test_field_call_rejects_unsafe_input(client):
    def post(body):
        return client.post("/api/field/call", json=body)
    assert post({"tool": "import_project_records", "arguments": {"path": "."}}).status_code == 400          # not exposed to the browser
    assert post({"tool": "nope"}).status_code == 400
    assert post({"tool": "check_install", "arguments": {"image": "/etc/passwd"}}).status_code == 400          # arbitrary server paths refused
    assert post({"tool": "check_install", "arguments": {"image": "../../pyproject.toml"}}).status_code == 400
    assert post({"tool": "check_install", "arguments": {"evidence": [{"type": "nameplate_closeup", "images": ["C:/Windows/win.ini"]}]}}).status_code == 400
    assert post({"tool": "check_install", "arguments": {"bogus": 1}}).status_code == 400
    assert post({"tool": "log_site_note", "arguments": {"audio": "data:audio/wav;base64," + base64.b64encode(b"not a wav at all").decode()}}).status_code == 400
    assert post({"tool": "query_asset", "arguments": {"query": "CH-03"}, "idempotency_key": "short"}).status_code == 400
    assert client.post("/api/field/call", content=b"{oops", headers={"content-type": "application/json"}).status_code == 400


def test_tool_error_is_grey_not_green(client):
    r = client.post("/api/field/call", json={"tool": "check_install", "arguments": {"image": "I2.jpg", "device_id": "Jane Doe"}})
    assert r.status_code == 200
    d = r.json()
    assert d["is_error"] is True and d["result"] is None and d["ui"]["light"] == "grey" and d["error"]
    bad_type = client.post("/api/field/call", json={"tool": "check_install", "arguments": {"evidence": [{"type": "bogus", "images": ["I2.jpg"]}]}}).json()
    assert bad_type["is_error"] and bad_type["ui"]["light"] == "grey"


def test_idempotency_key_replay_never_double_posts(client):
    eng = client.app.state.engine
    body = {"tool": "log_site_note", "idempotency_key": "replay-key-0001", "arguments": {"transcript": "We are moving chiller CH-04 to plant room 301 tomorrow morning.", "device_id": "DEV-SYN-04"}}
    first = client.post("/api/field/call", json=body).json()
    n = eng.ledger.count()
    assert first["replayed"] is False and first["result"]["tool"] == "log_site_note" and first["result"]["ledger_seq"]
    again = client.post("/api/field/call", json=body).json()
    assert again["replayed"] is True and again["result"] == first["result"] and again["latency_ms"] == first["latency_ms"]
    assert eng.ledger.count() == n                                       # no second ledger event
    # a different argument set under the SAME key still returns the stored answer (the key, not the payload, identifies the item)
    other = client.post("/api/field/call", json={**body, "arguments": {"transcript": "Something else entirely.", "device_id": "DEV-SYN-04"}}).json()
    assert other["replayed"] is True and other["result"]["request_id"] == first["result"]["request_id"] and eng.ledger.count() == n
    # the same key cannot be reused for another tool
    assert client.post("/api/field/call", json={"tool": "query_asset", "idempotency_key": "replay-key-0001", "arguments": {"query": "CH-03"}}).status_code == 409
    assert client.app.state.field_idem.count() >= 1


def test_offline_queue_sync_endpoint_replays_in_order_once(client):
    eng = client.app.state.engine
    items = [
        {"idempotency_key": "queue-item-0001", "tool": "log_site_note", "captured_at": "2026-12-06T04:00:00Z",
         "arguments": {"transcript": "Pump P-12 is delayed until Friday.", "device_id": "DEV-SYN-04"}},
        {"idempotency_key": "queue-item-0002", "tool": "check_delivery", "captured_at": "2026-12-06T04:01:00Z",
         "arguments": {"evidence": [{"type": "slip", "images": ["G7_slip.jpg"]}, {"type": "cargo_wide", "images": ["G7_cargo.jpg"]}], "commit": True, "driver_id": "DRV-SYN-19"}},
        {"tool": "query_asset", "arguments": {"query": "CH-03"}},                    # no idempotency key: not replay-safe -> refused
        {"idempotency_key": "queue-item-0003", "tool": "check_install", "arguments": {"image": "/etc/passwd"}},   # permanent rejection
    ]
    r = client.post("/api/field/sync", json={"items": items})
    assert r.status_code == 200, r.text
    out = r.json()["results"]
    assert [x["idempotency_key"] for x in out] == ["queue-item-0001", "queue-item-0002", None, "queue-item-0003"]
    assert [x["status"] for x in out] == ["done", "done", "rejected", "rejected"]
    deliv = out[1]["response"]
    assert deliv["request"]["params"]["arguments"]["commit"] is False and deliv["result"]["committed"] is False   # queued captures never commit
    assert any("commit forced to false" in n for n in deliv["notes"])
    assert out[0]["response"]["captured_at"] == "2026-12-06T04:00:00Z"
    n = eng.ledger.count()
    again = client.post("/api/field/sync", json={"items": items[:2]}).json()["results"]                  # the whole batch is re-sent (lost response)
    assert [x["response"]["replayed"] for x in again] == [True, True] and eng.ledger.count() == n
    assert again[1]["response"]["result"]["request_id"] == deliv["result"]["request_id"]
    assert client.post("/api/field/sync", json={"items": "x"}).status_code == 400
    assert client.post("/api/field/sync", json={"items": [{}] * 51}).status_code == 400


def test_asset_timeline(client):
    t = client.get("/api/asset/CH-03/timeline")
    assert t.status_code == 200
    d = t.json()
    assert d["tag"] == "CH-03" and d["source"] == "query_asset" and d["custody"] and {"seq", "ts", "kind"} <= set(d["custody"][0])
    assert d["ledger_chain_ok"] is True and isinstance(d["unknowns"], list)
    assert client.get("/api/asset/4471K3307/timeline").json()["tag"] == "CH-03"                        # serial resolves to its tag
    assert client.get("/api/asset/NOT-AN-ASSET/timeline").status_code == 404
    assert client.get("/api/asset/L3-PR-01/timeline").status_code == 404                                # a zone is not an asset


def test_evidence_pack_json_shape_and_explicit_unknowns(client, fresh):
    r = client.get("/api/asset/CH-03/evidence-pack", params={"format": "json"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    p = r.json()
    assert p["schema"] == "siteproof.evidence_pack/1" and p["synthetic"] is True and p["identity"]["tag"] == "CH-03" and p["identity"]["serial"] == "4471K3307"
    po = p["purchase_order"]
    assert po["po_id"] and po["ordered"] is not None and po["received_to_date"] == sum(x["qty"] for x in po["receipts"]) and po["remaining"] == po["ordered"] - po["received_to_date"]
    assert p["fat"]["known"] is True and p["fat"]["status"] == "SIGNED_RELEASED"
    assert p["location"]["history"] and p["location"]["last_seen"] == p["location"]["history"][-1]
    assert all({"seq", "hash", "prev_hash", "citation", "payload"} <= set(e) and e["citation"]["source_type"] == "LEDGER" for e in p["events"]) and p["events"]
    assert p["chain"]["verified"] is True and p["chain"]["asset_events"] == len(p["events"]) and len(p["chain"]["head_hash"]) == 64
    assert p["readiness"]["checks"] and all("citations" in c for c in p["readiness"]["checks"])
    assert isinstance(p["handoffs"], list) and isinstance(p["tag_bindings"], list) and p["not_held"]
    assert any("handoffs are attributed" in u for u in p["unknowns"])                                  # known limit is listed, not hidden
    # an asset the ledger knows nothing about: unknowns are spelled out, nothing is invented (fresh ledger: no earlier test touched CH-04)
    q = fresh.get("/api/asset/CH-04/evidence-pack").json()
    assert q["location"]["last_seen"] is None and q["location"]["history"] == [] and q["purchase_order"]["receipts"] == []
    joined = " | ".join(q["unknowns"])
    assert "no ASSET_RECEIVED event" in joined and "no custody event" in joined and "no gate tag" in joined
    assert client.get("/api/asset/NOPE/evidence-pack").status_code == 404
    assert client.get("/api/asset/CH-03/evidence-pack", params={"format": "pdf"}).status_code == 400


def test_evidence_pack_markdown(client, fresh):
    r = fresh.get("/api/asset/CH-04/evidence-pack", params={"format": "md"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown") and ".md" in r.headers["content-disposition"]
    md = r.text
    assert md.startswith("# Goods Receipt / L2 SAT Evidence Pack: CH-04") and "SYNTHETIC" in md
    for h in ("## 1. Identity", "## 2. Purchase order line", "## 3. FAT status", "## 4. Location history", "## 6. Human handoffs", "## 7. Gate tag bindings",
              "## 8. Ledger events", "## 9. Chain verification", "## 10. Unknowns (explicit)", "## 11. Not held by utellcore"):
        assert h in md, h
    assert "Hash chain verified: **True**" in md and "- goods receipt: no ASSET_RECEIVED event" in md and "_none on record_" in md
    ok = client.get("/api/asset/CH-03/evidence-pack", params={"format": "md"}).text
    assert re.search(r"\| \d+ \| .* \| ASSET_RECEIVED \|", ok) and re.search(r"[0-9a-f]{64}", ok)           # events keep their seq and hash


def test_field_status_names_the_project(client):
    s = client.get("/api/field/status").json()
    assert s["project_id"] == "HELIOS" and s["project_name"] and s["synthetic_ids_only"] is True and "import_project_records" not in s["tools"]
    assert "in-process" in s["transport_note"] or s["transport"] == "engine-direct"
