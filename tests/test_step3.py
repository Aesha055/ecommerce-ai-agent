import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

import main
from database import create_return_request, get_connection
from test_step1 import settings, client, login
from test_step2 import mcp_server, tool_call, new_user


def demo_id(client):
    return client.get("/me", headers=login(client)).json()["id"]


def return_count():
    conn = get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM return_requests").fetchone()[0]
    finally:
        conn.close()


def test_only_delivered_can_be_returned(client, mcp_server):
    headers = login(client)

    async def run():
        for order in ("ORD001", "ORD003"):
            response = await tool_call(mcp_server, headers, "process_return_request",
                                       {"order_id": order, "reason": "damaged"})
            assert response == {"status": "error", "message": "Only Delivered orders can be returned."}
        assert return_count() == 0
        success = await tool_call(mcp_server, headers, "process_return_request",
                                  {"order_id": " ord002 ", "reason": "damaged"})
        assert success["status"] == "success" and success["order_id"] == "ORD002"
        assert "No real refund" in success["message"]
        assert return_count() == 1

    asyncio.run(run())


def test_duplicate_return_across_login_sessions(client, mcp_server):
    first, second = login(client), login(client)
    other = new_user(client)

    async def run():
        args = {"order_id": "ORD002", "reason": "damaged"}
        result = await tool_call(mcp_server, first, "process_return_request", args)
        assert result["status"] == "success"
        duplicate = await tool_call(mcp_server, second, "process_return_request",
                                    {"order_id": "ord002", "reason": "changed mind"})
        assert duplicate == {"status": "error", "message": "A return request already exists for this order."}
        forbidden = await tool_call(mcp_server, other, "process_return_request", args)
        assert forbidden == {"status": "error", "message": "Order not found."}
        missing = await tool_call(mcp_server, first, "process_return_request",
                                  {"order_id": "missing", "reason": "test"})
        assert missing == forbidden

    asyncio.run(run())
    conn = get_connection()
    try:
        rows = conn.execute("SELECT order_id, user_id, reason FROM return_requests").fetchall()
        assert len(rows) == 1
        assert dict(rows[0]) == {"order_id": "ORD002", "user_id": demo_id(client), "reason": "damaged"}
    finally:
        conn.close()


def test_empty_reason_rejected(client):
    result = create_return_request("ORD002", demo_id(client), "  ")
    assert result == {"status": "error", "message": "A return reason is required."}
    assert return_count() == 0


def test_concurrent_requests_create_only_one_record(client):
    user_id = demo_id(client)
    barrier = Barrier(2)

    def request_return():
        barrier.wait(timeout=5)
        return create_return_request("ORD002", user_id, "damaged")

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(request_return) for _ in range(2)]
        statuses = [r.result(timeout=10)["status"] for r in results]
    assert sorted(statuses) == ["error", "success"]
    assert return_count() == 1


def test_return_record_survives_app_restart(settings):
    with TestClient(main.app) as first:
        user_id = demo_id(first)
        assert create_return_request("ORD002", user_id, "damaged")["status"] == "success"
    with TestClient(main.app) as second:
        assert demo_id(second) == user_id
        assert create_return_request("ORD002", user_id, "second try")["status"] == "error"
        assert return_count() == 1
