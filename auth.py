from datetime import datetime, timedelta, timezone
import os
import sqlite3
from uuid import uuid4

from jose import JWTError, jwt
from passlib.context import CryptContext

from database import get_connection

ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = 24
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("Set JWT_SECRET to a random secret of at least 32 characters.")
    return secret


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    if len(plain.encode("utf-8")) > 72:
        return False
    return pwd_context.verify(plain, hashed)


def create_token(user_id: int) -> str:
    payload = {
        "sub": str(user_id),
        "jti": str(uuid4()),
        "exp": datetime.now(timezone.utc) + timedelta(hours=TOKEN_EXPIRE_HOURS),
    }
    return jwt.encode(payload, jwt_secret(), algorithm=ALGORITHM)


def decode_token(token: str):
    try:
        payload = jwt.decode(
            token, jwt_secret(), algorithms=[ALGORITHM],
            options={"require_exp": True, "require_sub": True, "require_jti": True},
        )
        user_id = int(payload["sub"])
        if user_id < 1 or not payload["jti"]:
            return None
        return payload
    except (JWTError, ValueError, TypeError, KeyError):
        return None


def get_user_by_id(user_id: int):
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, email, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def register_user(name: str, email: str, password: str):
    if not name.strip() or not email.strip() or not 8 <= len(password.encode("utf-8")) <= 72:
        return {"success": False, "message": "Provide a name, email and password of 8–72 bytes."}
    conn = get_connection()
    try:
        # A public registration is always a customer, never an administrator.
        conn.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'customer')",
            (name.strip(), email.strip().lower(), hash_password(password)),
        )
        conn.commit()
        return {"success": True, "message": "Registered successfully"}
    except sqlite3.IntegrityError:
        return {"success": False, "message": "Email already exists"}
    finally:
        conn.close()


def login_user(email: str, password: str):
    conn = get_connection()
    try:
        user = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        ).fetchone()
    finally:
        conn.close()
    if not user or not verify_password(password, user["password_hash"]):
        return {"success": False, "message": "Invalid email or password"}
    return {
        "success": True, "token": create_token(user["id"]),
        "role": user["role"], "name": user["name"],
    }


def seed_demo_user() -> int:
    """Create the dedicated demo account on a fresh database; keep it a customer."""
    email = os.getenv("DEMO_EMAIL", "demo@example.com").strip().lower()
    password = os.getenv("DEMO_PASSWORD", "")
    if not email or not 8 <= len(password.encode("utf-8")) <= 72:
        raise RuntimeError("Set DEMO_EMAIL and a DEMO_PASSWORD of 8–72 bytes.")
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, role, password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()
        if row is None:
            cursor = conn.execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'customer')",
                ("Demo Customer", email, hash_password(password)),
            )
            user_id = cursor.lastrowid
        else:
            if row["role"] != "customer":
                raise RuntimeError("DEMO_EMAIL must be a dedicated customer account.")
            user_id = row["id"]
            if not verify_password(password, row["password_hash"]):
                conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                             (hash_password(password), user_id))
        for order_id, product_id in [("ORD001", "P001"), ("ORD002", "P002"), ("ORD003", "P003")]:
            conn.execute(
                "UPDATE orders SET user_id = ?, product_id = COALESCE(product_id, ?) "
                "WHERE id = ? AND user_id IS NULL",
                (user_id, product_id, order_id),
            )
            # Backfill a missing product link on an existing demo-owned order only.
            conn.execute(
                "UPDATE orders SET product_id = ? WHERE id = ? AND user_id = ? AND product_id IS NULL",
                (product_id, order_id, user_id),
            )
        conn.commit()
        return user_id
    finally:
        conn.close()
