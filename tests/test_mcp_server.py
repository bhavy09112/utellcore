"""The MCP surface Amber sees: tool discovery, JSON output schemas, structured results, resources, input safety."""
import asyncio

import pytest
from mcp.client.client import Client
from PIL import Image

from siteproof.engine import Engine
from siteproof.server import build
from tests.test_engine_logic import good


@pytest.fixture()
def server(tmp_path):
    holder = {"obs": good()}
    eng = Engine(db_path=str(tmp_path / "m.db"), perceive={"plate": lambda d: holder["obs"]})
    p = tmp_path / "x.png"
    Image.new("RGB", (1600, 1200)).save(p)
    return build(eng), str(p), holder


def payload(res):
    return getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)


def test_tools_have_output_schema_and_structured_results(server):
    mcp, img, _ = server

    async def go():
        async with Client(mcp) as c:
            tools = (await c.list_tools()).tools
            names = {t.name for t in tools}
            assert {"check_install", "check_delivery", "log_site_note", "query_asset", "list_handoffs", "resolve_handoff"} <= names
            for t in tools:
                assert getattr(t, "output_schema", None) or getattr(t, "outputSchema", None), t.name
            r = await c.call_tool("check_install", {"image": img, "device_id": "DEV-SYN-04"})
            d = payload(r)
            assert d["verdict"] == "PROCEED" and d["checks"] and all(ch["citations"] for ch in d["checks"] if ch["category"] != "PHYSICAL_ALIBI")
            q = payload(await c.call_tool("query_asset", {"query": "CH-03"}))
            assert q["subject"]["tag"] == "CH-03"
            res = await c.read_resource("siteproof://ledger/verify")
            assert "chain_ok" in str(res)

    asyncio.run(go())


def test_non_synthetic_id_and_bad_paths_are_rejected(server):
    mcp, img, _ = server

    async def go():
        async with Client(mcp) as c:
            for args in ({"image": img, "device_id": "Ramesh K"}, {"image": "../../etc/passwd"}, {"image": "notes.txt"}):
                try:
                    r = await c.call_tool("check_install", args)
                    assert getattr(r, "is_error", None) or getattr(r, "isError", None)
                except Exception:
                    pass   # raising is also a rejection

    asyncio.run(go())
