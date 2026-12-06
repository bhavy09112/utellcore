"""export_evidence_pack: the Goods Receipt / L2 SAT Evidence Pack as an MCP tool and as a pure function over the ledger."""
from __future__ import annotations

import asyncio
import re
import sqlite3

import pytest
from mcp.client.client import Client
from PIL import Image

from siteproof.engine import Engine
from siteproof.evidence_pack import build_pack, export, pack_markdown
from siteproof.schemas import EvidencePack
from siteproof.server import build
from tests.test_engine_logic import good


def sc(res):
    return getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)


@pytest.fixture()
def eng(tmp_path):
    e = Engine(db_path=str(tmp_path / "pack.db"), perceive={"plate": lambda d: good()})
    p = tmp_path / "x.png"
    Image.new("RGB", (1600, 1200)).save(p)
    e.img = str(p)
    return e


def test_json_pack_shape_for_seeded_asset(eng):
    r = export(eng, "CH-03", "json")
    assert r.format == "json" and r.markdown is None and r.asset_tag == "CH-03"
    p = r.pack
    assert isinstance(p, EvidencePack) and p.schema_id == "siteproof.evidence_pack/1" and p.synthetic is True
    assert p.identity.tag == "CH-03" and p.identity.serial == "4471K3307"
    po = p.purchase_order
    assert po.po_id and po.receipts and po.received_to_date == sum(x.qty for x in po.receipts) and po.remaining == po.ordered - po.received_to_date
    assert p.fat.known and p.fat.status == "SIGNED_RELEASED"
    assert p.location.history and p.location.last_seen == p.location.history[-1]
    assert p.tag_bindings and p.tag_bindings[0].event_seq                      # the seeded signed receipt stuck a gate tag on this unit
    assert p.events and all(e.hash and e.prev_hash and e.citation.source_type == "LEDGER" and e.citations == [e.citation] for e in p.events)
    assert [e.seq for e in p.events] == sorted(e.seq for e in p.events)
    assert any(e.kind == "TAG_BOUND" for e in p.events)                          # the binding event is part of the asset's evidence
    assert p.readiness.checks and all(c.citations for c in p.readiness.checks if c.category in ("FAT_RELEASE", "LOCATION"))
    assert p.not_held and any("handoffs are attributed" in u for u in p.unknowns)
    assert r.event_count == len(p.events) and r.unknown_count == len(p.unknowns)


def test_serial_resolves_and_unknown_asset_is_an_error(eng):
    assert export(eng, "4471K3307", "json").asset_tag == "CH-03"
    for bad in ("NOT-AN-ASSET", "L3-PR-01"):                                     # a zone is not an asset
        with pytest.raises(ValueError):
            export(eng, bad, "json")
    with pytest.raises(ValueError):
        export(eng, "CH-03", "pdf")


def test_hash_chain_status_and_tamper_detection(eng, tmp_path):
    p = export(eng, "CH-03").pack
    assert p.chain.verified is True and p.chain.events_total == eng.ledger.count() and len(p.chain.head_hash) == 64
    assert p.chain.head_hash == eng.ledger.head_hash() and p.chain.asset_events == len(p.events)
    # tamper with a stored payload behind the ledger's back: the pack must say the chain no longer verifies
    path = eng.ledger.path
    eng.ledger.db.close()
    con = sqlite3.connect(path)
    con.execute("UPDATE events SET payload = REPLACE(payload, 'seeded', 'forged') WHERE seq = (SELECT MIN(seq) FROM events WHERE kind='ASSET_RECEIVED')")
    con.commit()
    con.close()
    eng2 = Engine(db_path=path)
    q = export(eng2, "CH-03")
    assert q.chain_verified is False and q.pack.chain.verified is False
    assert "Hash chain verified: **False**" in pack_markdown(build_pack(eng2.store, eng2.ledger, eng2.query_asset("CH-03").model_dump(mode="json")))


def test_asset_without_events_is_honestly_nearly_empty(eng):
    p = export(eng, "CH-04").pack
    assert p.location.last_seen is None and p.location.history == [] and p.events == [] and p.tag_bindings == [] and p.handoffs == []
    assert p.purchase_order.receipts == [] and p.chain.asset_events == 0 and p.chain.verified is True
    joined = " | ".join(p.unknowns)
    for needle in ("no ASSET_RECEIVED event", "no custody event", "no gate tag", "no INSTALL_CHECK event", "handoffs are attributed"):
        assert needle in joined, needle
    assert p.identity.tag == "CH-04" and p.identity.serial          # identity still comes from the records, nothing invented around it


def test_pack_grows_with_ledger_events_and_handoffs(eng):
    before = export(eng, "CH-03").pack
    d = eng.check_install(eng.img, device_id="DEV-SYN-04")
    pack = export(eng, "CH-03").pack
    assert len(pack.events) > len(before.events) and pack.events[-1].seq == d.ledger_seq   # the new check's ledger event is in the pack
    assert pack.chain.events_total > before.chain.events_total and pack.chain.head_hash != before.chain.head_hash
    if d.handoff_id:
        eng.resolve_handoff(d.handoff_id, "MEP_SUPERINTENDENT", "CONFIRM_VERDICT", "pack test")
        again = export(eng, "CH-03").pack
        hs = [h for h in again.handoffs if h.handoff_id == d.handoff_id]
        assert hs and hs[0].status == "RESOLVED" and hs[0].resolution["reviewer_role"] == "MEP_SUPERINTENDENT"
        assert "HANDOFF_RESOLVED" in [e.kind for e in again.events]


def test_markdown_rendering(eng):
    r = export(eng, "CH-04", "markdown")
    assert r.format == "markdown" and r.pack is None
    md = r.markdown
    assert md.startswith("# Goods Receipt / L2 SAT Evidence Pack: CH-04") and "SYNTHETIC" in md
    for h in ("## 1. Identity", "## 2. Purchase order line", "## 3. FAT status", "## 4. Location history", "## 5. Readiness", "## 6. Human handoffs", "## 7. Gate tag bindings",
              "## 8. Ledger events", "## 9. Chain verification", "## 10. Unknowns (explicit)", "## 11. Not held by utellcore"):
        assert h in md, h
    assert "Hash chain verified: **True**" in md and "- goods receipt: no ASSET_RECEIVED event" in md and "_none on record_" in md
    ok = export(eng, "CH-03", "markdown").markdown
    assert re.search(r"\| \d+ \| .* \| ASSET_RECEIVED \|", ok) and re.search(r"[0-9a-f]{64}", ok)


def test_ledger_accessors(eng):
    led, st = eng.ledger, eng.store
    a = st.assets["CH-03"]
    rc = led.receipts_for(a["po_id"], int(a["po_line"]))
    assert rc and {"receipt_id", "qty", "serials", "zone_id", "status"} <= set(rc[0]) and isinstance(rc[0]["serials"], list)
    assert led.receipts_for("PO-NOPE", 1) == []
    b = led.tag_bindings_for("CH-03", a["serial"])
    assert b and b[0]["asset_tag"] == "CH-03"
    assert led.tag_bindings_for("CH-04", st.assets["CH-04"]["serial"]) == [] and led.tag_bindings_for("NOPE", None) == []
    assert led.head_hash() == led.event(led.count())["hash"]


def test_query_asset_custody_is_the_complete_ledger_timeline(eng):
    eng.check_install(eng.img, device_id="DEV-SYN-04")
    q = eng.query_asset("CH-03")
    seqs = [c["seq"] for c in q.custody]
    own = [e["seq"] for e in eng.ledger.events_for("CH-03", 1000)]
    assert seqs == own and {"seq", "ts", "kind", "actor"} <= set(q.custody[0])     # every event whose subject is the asset, oldest first


def test_mcp_tool_advertises_schema_and_returns_structured_pack(eng):
    async def go():
        async with Client(build(eng)) as c:
            t = next(x for x in (await c.list_tools()).tools if x.name == "export_evidence_pack")
            osch = getattr(t, "output_schema", None) or getattr(t, "outputSchema", None)
            assert osch and {"pack", "markdown", "asset_tag", "chain_verified"} <= set(osch["properties"])
            d = sc(await c.call_tool("export_evidence_pack", {"asset_tag": "CH-03"}))
            assert d["format"] == "json" and d["markdown"] is None and d["pack"]["schema"] == "siteproof.evidence_pack/1"
            assert d["pack"]["identity"]["tag"] == "CH-03" and d["pack"]["chain"]["verified"] is True
            m = sc(await c.call_tool("export_evidence_pack", {"asset_tag": "CH-03", "format": "markdown"}))
            assert m["pack"] is None and m["markdown"].startswith("# Goods Receipt")
            bad = await c.call_tool("export_evidence_pack", {"asset_tag": "NOPE"})
            assert getattr(bad, "is_error", None) or getattr(bad, "isError", None)
            bad = await c.call_tool("export_evidence_pack", {"asset_tag": "CH-03", "format": "pdf"})
            assert getattr(bad, "is_error", None) or getattr(bad, "isError", None)

    asyncio.run(go())
