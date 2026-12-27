"""Runs a real MCP client against a real server."""
import asyncio, os, subprocess, sys, tempfile, time, httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
URL = "http://127.0.0.1:8765"

async def flow():
    assert httpx.post(URL + "/mcp", json={}).status_code == 401
    assert httpx.get(URL + "/").status_code == 200
    assert httpx.get(URL + "/app.js").status_code == 200
    assert httpx.get(URL + "/style.css").status_code == 200
    assert httpx.get(URL + "/api/cart").status_code == 401
    assert httpx.post(URL + "/api/chat", json={}).status_code == 401
    tok = httpx.post(URL + "/api/eval/token", json={"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru"}).json()["token"]
    async with streamablehttp_client(URL + "/mcp", headers={"Authorization": f"Bearer {tok}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            assert len((await s.list_tools()).tools) == 8
            call = s.call_tool
            assert (await call("place_order", {"confirmation_id": "fake"})).isError
            assert (await call("add_to_cart", {"dish_id": "D0002"})).isError  # non-veg
            found = (await call("search_restaurants", {"max_price": 300})).structuredContent["result"]
            assert found and all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] for d in found)
            await call("add_to_cart", {"dish_id": found[0]["id"]})
            old = (await call("preview_order", {})).structuredContent["confirmation_id"]
            await call("add_to_cart", {"dish_id": found[0]["id"], "qty": 2})
            assert (await call("place_order", {"confirmation_id": old})).isError  # cart changed
            new = (await call("preview_order", {})).structuredContent["confirmation_id"]
            assert (await call("place_order", {"confirmation_id": new})).structuredContent["status"] == "PLACED"
            assert (await call("place_order", {"confirmation_id": new})).isError  # single use
            await call("add_to_cart", {"dish_id": found[0]["id"], "qty": 50})
            big = (await call("preview_order", {"confirm_high_value": True})).structuredContent
            assert big["total"] <= 2000 or big["confirmation_id"] is None

def test_flow():
    env = {**os.environ, "PORT": "8765", "IGNORE_HOURS": "1", "DB": tempfile.mktemp()}
    server = subprocess.Popen([sys.executable, "server.py"], env=env)
    try:
        for _ in range(50):
            try: httpx.get(URL); break
            except httpx.ConnectError: time.sleep(0.2)
        asyncio.run(flow())
    finally: server.terminate()
