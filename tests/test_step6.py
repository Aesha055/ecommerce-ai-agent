import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

import main
from database import get_connection, get_catalog_product, search_catalog_products
from test_step1 import settings, client, login
from test_step2 import mcp_server, tool_call


def test_seeded_products_and_order_links(client):
    assert [p["id"] for p in search_catalog_products("")] == ["P001", "P002", "P003", "P004"]
    user_id = client.get("/me", headers=login(client)).json()["id"]
    conn = get_connection()
    try:
        rows = conn.execute("SELECT id, product_id, user_id FROM orders ORDER BY id").fetchall()
        assert [tuple(row) for row in rows] == [
            ("ORD001", "P001", user_id), ("ORD002", "P002", user_id), ("ORD003", "P003", user_id)
        ]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("query,expected", [
    ("  ELECTRONICS  ", ["P002", "P004"]),
    ("Samsung", ["P002"]),
    ("laptop", ["P003"]),
    ("wireless", ["P004"]),
    ("Shoes", ["P001"]),
    ("refrigerator", []),
    ("%", []),
    ("_", []),
    ("' OR 1=1 --", []),
])
def test_catalog_search(client, query, expected):
    assert [p["id"] for p in search_catalog_products(query)] == expected


def test_product_lookup_by_normalized_id(client):
    product = get_catalog_product(" p002 ")
    assert product == {"id": "P002", "name": "Samsung 55 TV", "price": 49999,
                       "stock": 3, "category": "Electronics"}
    assert get_catalog_product("missing") is None
    assert get_catalog_product("' OR 1=1 --") is None


def test_real_mcp_catalog_reads_current_database(client, mcp_server):
    headers = login(client)
    conn = get_connection()
    try:
        conn.execute("UPDATE products SET stock = 0, price = 45000 WHERE id = 'P002'")
        conn.execute("INSERT INTO products VALUES (?, ?, ?, ?, ?)",
                     ("P005", "USB Charger", 999, 10, "Electronics"))
        conn.execute("UPDATE orders SET status = 'Delivered', eta = 'Done' WHERE id = 'ORD001'")
        conn.commit()
    finally:
        conn.close()

    async def run():
        search = await tool_call(mcp_server, headers, "search_products", {"query": "Electronics"})
        assert [p["id"] for p in search["results"]] == ["P002", "P004", "P005"]
        assert await tool_call(mcp_server, headers, "search_products", {"query": "refrigerator"}) == {
            "results": "No products found."
        }
        details = await tool_call(mcp_server, headers, "get_product_details", {"product_id": "p002"})
        assert details["price"] == 45000 and details["stock"] == 0
        assert await tool_call(mcp_server, headers, "check_stock", {"product_id": "P002"}) == {
            "product_id": "P002", "name": "Samsung 55 TV", "in_stock": False, "quantity": 0
        }
        stock = await tool_call(mcp_server, headers, "check_stock", {"product_id": "p005"})
        assert stock["in_stock"] is True and stock["quantity"] == 10
        for tool in ("get_product_details", "check_stock"):
            missing = await tool_call(mcp_server, headers, tool, {"product_id": "P999"})
            assert "not found" in missing["error"]
        order = await tool_call(mcp_server, headers, "check_order_status", {"order_id": "ORD001"})
        assert order["order_status"] == "Delivered"
    asyncio.run(run())


def test_restart_seeds_missing_without_overwriting_changes(settings):
    with TestClient(main.app):
        conn = get_connection()
        try:
            conn.execute("UPDATE products SET stock = 0, price = 1234 WHERE id = 'P001'")
            conn.execute("UPDATE orders SET status = 'Delivered' WHERE id = 'ORD001'")
            conn.execute("DELETE FROM products WHERE id = 'P004'")
            conn.commit()
        finally:
            conn.close()

    with TestClient(main.app):
        assert get_catalog_product("P001")["stock"] == 0
        assert get_catalog_product("P001")["price"] == 1234
        assert get_catalog_product("P004")["stock"] == 8
        conn = get_connection()
        try:
            assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 4
            assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 3
            assert conn.execute("SELECT status FROM orders WHERE id = 'ORD001'").fetchone()[0] == "Delivered"
        finally:
            conn.close()


@pytest.mark.parametrize("price,stock", [(-1, 1), (1, -1), (1, 1.5)])
def test_new_database_rejects_invalid_product_values(client, price, stock):
    conn = get_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO products VALUES (?, ?, ?, ?, ?)",
                         ("P999", "Bad product", price, stock, "Test"))
    finally:
        conn.close()
