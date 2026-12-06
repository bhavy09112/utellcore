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
