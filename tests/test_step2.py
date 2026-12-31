import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import SSETransport

import main
import rate_limit
from rate_limit import ChatRateLimiter
from test_step1 import settings, client, login, chat


def new_user(client):
    data = {"name": "Other", "email": "other@example.com", "password": "test-only-password"}
    assert client.post("/register", json=data).status_code == 200
    return login(client, data["email"], data["password"])


def test_public_mcp_removed(client):
    for path in ("/mcp", "/mcp/sse", "/mcp/messages"):
        assert client.get(path).status_code == 404
        assert client.post(path, json={}).status_code == 404
    assert client.get("/docs").status_code == 200


def test_rate_limit_per_account(client, settings):
    first = login(client)
    for _ in range(10):
        assert chat(client, first).status_code == 200
    # Re-login doesn't bypass the limit.
    rejected = chat(client, login(client))
    assert rejected.status_code == 429
    assert 1 <= int(rejected.headers["Retry-After"]) <= 60
    # A different account has its own allowance.
    assert chat(client, new_user(client)).status_code == 200
    assert len(settings.calls) == 11


def test_rate_limit_window_recovers(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(rate_limit, "monotonic", lambda: clock[0])
    limiter = ChatRateLimiter(limit=2, window=60)
    assert limiter.retry_after(1) == 0
    assert limiter.retry_after(1) == 0
    assert limiter.retry_after(1) == 60
    assert limiter.retry_after(2) == 0
    clock[0] += 60
    assert limiter.retry_after(1) == 0


@pytest.fixture
def mcp_server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    # Use an OS-assigned loopback port to test the real HTTP transport.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.internal_mcp_app, log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 8
        while not server.started and time.monotonic() < deadline:
            time.sleep(.05)
        assert server.started
        yield f"http://127.0.0.1:{port}/sse"
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        sock.close()


def test_private_mcp_rejects_direct_access(mcp_server, client):
    with httpx.Client(trust_env=False) as http:
        assert http.get(mcp_server).status_code == 403
        auth = login(client)
        assert http.get(mcp_server, headers=auth).status_code == 403
        assert http.get(mcp_server, headers={"X-Internal-MCP-Key": "wrong"}).status_code == 403


async def tool_call(url, auth, tool, args):
    headers = {"X-Internal-MCP-Key": main.INTERNAL_MCP_KEY, **auth}
    async with Client(SSETransport(url, headers=headers, httpx_client_factory=main.internal_http_client)) as mcp_client:
        result = await mcp_client.call_tool(tool, args)
        return result.data


def test_real_mcp_checks_order_ownership(client, mcp_server):
    owner = login(client)
    other = new_user(client)

    async def run():
        order = await tool_call(mcp_server, owner, "check_order_status", {"order_id": "ord002"})
        assert order["status"] == "success"
        assert order["order_status"] == "Delivered"
        inaccessible = await tool_call(mcp_server, other, "check_order_status", {"order_id": "ORD002"})
        missing = await tool_call(mcp_server, other, "check_order_status", {"order_id": "does-not-exist"})
        assert inaccessible == missing == {"status": "error", "message": "Order not found."}
        for headers in (other, {}, {"Authorization": "Bearer forged"}):
            result = await tool_call(mcp_server, headers, "process_return_request",
                                     {"order_id": "ORD002", "reason": "test"})
            assert result == inaccessible
        result = await tool_call(mcp_server, owner, "process_return_request",
                                 {"order_id": "ORD002", "reason": "test"})
        assert result["status"] == "success"

    asyncio.run(run())


def test_rate_limit_prevents_model_call(client, settings, monkeypatch):
    monkeypatch.setattr(main, "chat_limiter", ChatRateLimiter(limit=1, window=60))
    headers = login(client)
    assert chat(client, headers).status_code == 200
    assert chat(client, headers).status_code == 429
    assert len(settings.calls) == 1


def test_mcp_tool_schema_does_not_accept_identity(client, mcp_server):
    async def run():
        headers = {"X-Internal-MCP-Key": main.INTERNAL_MCP_KEY, **login(client)}
        async with Client(SSETransport(mcp_server, headers=headers, httpx_client_factory=main.internal_http_client)) as mc:
            tools = {t.name: t for t in await mc.list_tools()}
            assert set(tools["check_order_status"].input_schema["properties"]) == {"order_id"}
            assert set(tools["process_return_request"].input_schema["properties"]) == {"order_id", "reason"}
    asyncio.run(run())


# Use the real factory saved before the shared test fixture replaces it.
real_user_runner = main.user_runner


def test_adk_creates_private_request_scoped_toolset(client, mcp_server, monkeypatch):
    monkeypatch.setattr(main, "MCP_URL", mcp_server)
    first = login(client)["Authorization"].removeprefix("Bearer ")
    second = new_user(client)["Authorization"].removeprefix("Bearer ")

    async def run():
        async with real_user_runner(first) as a, real_user_runner(second) as b:
            assert a is not b
            a_tools = a.agent.tools[0]
            b_tools = b.agent.tools[0]
            assert a_tools is not b_tools
            a_list, b_list = await asyncio.gather(a_tools.get_tools(), b_tools.get_tools())
            assert {"check_order_status", "process_return_request"} <= {t.name for t in a_list}
            assert {"check_order_status", "process_return_request"} <= {t.name for t in b_list}
    asyncio.run(run())
