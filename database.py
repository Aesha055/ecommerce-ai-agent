import sqlite3
import os
import logging

DB_PATH = "ecommerce.db"

def get_connection():
    conn = sqlite3.connect(os.getenv("DATABASE_PATH", DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    conn = get_connection()
    try:
        cur = conn.cursor()

        cur.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT DEFAULT 'customer',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            price REAL NOT NULL CHECK (price >= 0),
            stock INTEGER NOT NULL CHECK (typeof(stock) = 'integer' AND stock >= 0),
            category TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            user_id INTEGER,
            product_id TEXT,
            item TEXT NOT NULL,
            status TEXT DEFAULT 'Processing',
            eta TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (product_id) REFERENCES products(id)
        );

        CREATE TABLE IF NOT EXISTS return_requests (
            order_id TEXT PRIMARY KEY NOT NULL,
            user_id INTEGER NOT NULL,
            reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES orders(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            role TEXT,
            message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        """)

        cur.executemany("""
            INSERT INTO products (id, name, price, stock, category)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
        """, [
            ("P001", "Nike Air Max", 4999, 15, "Shoes"),
            ("P002", "Samsung 55 TV", 49999, 3, "Electronics"),
            ("P003", "Leather Laptop Bag", 1999, 20, "Accessories"),
            ("P004", "Wireless Earbuds", 2499, 8, "Electronics"),
        ])

        cur.executemany("""
            INSERT INTO orders (id, product_id, item, status, eta)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
        """, [
            ("ORD001", "P001", "Nike Shoes", "Shipped", "Tomorrow"),
            ("ORD002", "P002", "Samsung TV", "Delivered", "Done"),
            ("ORD003", "P003", "Laptop Bag", "Processing", "3 days"),
        ])

        conn.commit()
    finally:
        conn.close()
    logging.getLogger("uvicorn.error").info("Database ready")


def get_owned_order(order_id: str, user_id: int):
    """Return only an order belonging to this verified account."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, item, status, eta FROM orders WHERE id = ? AND user_id = ?",
            (order_id.strip().upper(), user_id),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_return_request(order_id: str, user_id: int, reason: str) -> dict:
    """Validate ownership and eligibility, then insert one return per order."""
    order_id = order_id.strip().upper()
    reason = reason.strip()
    conn = get_connection()
    try:
        # Lock the write transaction before checking order status and inserting.
        # Concurrent requests cannot both pass the check and create a return.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            order = conn.execute(
                "SELECT status FROM orders WHERE id = ? AND user_id = ?",
                (order_id, user_id),
            ).fetchone()
            if order is None:
                return {"status": "error", "message": "Order not found."}
            if order["status"] != "Delivered":
                return {"status": "error", "message": "Only Delivered orders can be returned."}
            if not reason:
                return {"status": "error", "message": "A return reason is required."}
            cursor = conn.execute(
                "INSERT INTO return_requests (order_id, user_id, reason) VALUES (?, ?, ?) "
                "ON CONFLICT(order_id) DO NOTHING",
                (order_id, user_id, reason),
            )
            if cursor.rowcount == 0:
                return {"status": "error", "message": "A return request already exists for this order."}
            return {
                "status": "success",
                "order_id": order_id,
                "message": "Demo return request recorded. No real refund has been issued.",
            }
    finally:
        conn.close()



def search_catalog_products(query: str) -> list[dict]:
    """Case-insensitive literal substring search across name and category."""
    query = query.strip().lower()
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT id, name, price, stock, category FROM products "
            "WHERE instr(lower(name), ?) > 0 OR instr(lower(category), ?) > 0 "
            "ORDER BY id",
            (query, query),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_catalog_product(product_id: str):
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, price, stock, category FROM products WHERE id = ?",
            (product_id.strip().upper(),),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
