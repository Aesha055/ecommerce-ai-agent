import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from google.adk.sessions import InMemorySessionService
from jose import jwt

import main
from auth import create_token
from database import get_connection
from rate_limit import ChatRateLimiter

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "test-only-demo-password"


class FakeRunner:
    """Stand-in for the Gemini runner; does not use the network."""

    def __init__(self):
        self.calls = []

    async def run_async(self, *, user_id, session_id, new_message):
        self.calls.append((user_id, session_id))
        yield SimpleNamespace(
            is_final_response=lambda: True,
            content=SimpleNamespace(parts=[SimpleNamespace(text="Mock reply")]),
        )


@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("DEMO_EMAIL", DEMO_EMAIL)
    monkeypatch.setenv("DEMO_PASSWORD", DEMO_PASSWORD)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))
    runner = FakeRunner()
    monkeypatch.setattr(main, "session_service", InMemorySessionService())
    monkeypatch.setattr(main, "agent_ready", False)
    monkeypatch.setattr(main, "chat_limiter", ChatRateLimiter())

    async def fake_start():
        main.agent_ready = True

    @asynccontextmanager
    async def fake_runner(access_token):
        yield runner

    monkeypatch.setattr(main, "user_runner", fake_runner)

    monkeypatch.setattr(main, "start_agent", fake_start)
    return runner


@pytest.fixture
def client(settings):
    with TestClient(main.app) as c:
        yield c


def login(client, email=DEMO_EMAIL, password=DEMO_PASSWORD):
    response = client.post("/login", json={"email": email, "password": password})
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "customer"
    return {"Authorization": "Bearer " + body["token"]}


def chat(client, headers, session_id=None):
    body = {"message": "hello"}
    if session_id is not None:
        body["session_id"] = session_id
    return client.post("/chat", headers=headers, json=body)


def test_missing_jwt_secret_fails_startup(settings, monkeypatch):
    monkeypatch.delenv("JWT_SECRET")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        with TestClient(main.app):
            pass


def test_short_jwt_secret_fails_startup(settings, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "insecure")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        with TestClient(main.app):
            pass


def test_demo_seed_and_docs(client):
    assert client.get("/").status_code == 200
    assert client.get("/docs").status_code == 200
    schema = client.get("/openapi.json").json()
    assert "HTTPBearer" in schema["components"]["securitySchemes"]
    assert "/login" in schema["paths"] and "/chat" in schema["paths"]
    profile = client.get("/me", headers=login(client)).json()
    assert profile["email"] == DEMO_EMAIL and profile["role"] == "customer"
    conn = get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM orders WHERE user_id = ?", (profile["id"],)).fetchone()[0] == 3
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_seed_is_idempotent(settings):
    for _ in range(2):
        with TestClient(main.app) as client:
            login(client)
    conn = get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 3
    finally:
        conn.close()


def test_missing_demo_password_fails_startup(settings, monkeypatch):
    monkeypatch.delenv("DEMO_PASSWORD")
    with pytest.raises(RuntimeError, match="DEMO_PASSWORD"):
        with TestClient(main.app):
            pass


def test_register_customer_and_reject_admin(client):
    data = {"name": "New User", "email": "new@example.com", "password": "test-only-password"}
    assert client.post("/register", json={**data, "role": "admin"}).status_code == 422
    assert client.post("/register", json=data).status_code == 200
    assert client.post("/register", json=data).status_code == 400
    profile = client.get("/me", headers=login(client, data["email"], data["password"])).json()
    assert profile["role"] == "customer"
    conn = get_connection()
    try:
        password_hash = conn.execute("SELECT password_hash FROM users WHERE email = ?", (data["email"],)).fetchone()[0]
        assert password_hash != data["password"]
    finally:
        conn.close()


def test_invalid_password(client):
    assert client.post("/login", json={"email": DEMO_EMAIL, "password": "wrong"}).status_code == 401


def test_requires_auth(client):
    assert client.get("/me").status_code == 401
    assert client.post("/chat", json={"message": "hello"}).status_code == 401
    assert chat(client, {"Authorization": "Bearer invalid"}).status_code == 401


def test_only_existing_user_accepted(client):
    headers = {"Authorization": "Bearer " + create_token(9999)}
    assert client.get("/me", headers=headers).status_code == 401
    assert chat(client, headers).status_code == 401


def test_invalid_and_expired_jwt(client, monkeypatch):
    import os
    profile = client.get("/me", headers=login(client)).json()
    payload = {"sub": str(profile["id"]), "jti": str(uuid4()),
               "exp": datetime.now(timezone.utc) - timedelta(seconds=1)}
    expired = jwt.encode(payload, os.environ["JWT_SECRET"], algorithm="HS256")
    forged = jwt.encode({**payload, "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                        secrets.token_urlsafe(48), algorithm="HS256")
    missing_exp = jwt.encode({"sub": payload["sub"], "jti": payload["jti"]},
                             os.environ["JWT_SECRET"], algorithm="HS256")
    for token in (expired, forged, missing_exp):
        assert chat(client, {"Authorization": "Bearer " + token}).status_code == 401


def test_unique_uuid_sessions_and_same_login_reuse(client, settings):
    headers = login(client)
    first = chat(client, headers)
    second = chat(client, headers)
    assert first.status_code == second.status_code == 200
    a, b = first.json()["session_id"], second.json()["session_id"]
    assert UUID(a).version == UUID(b).version == 4 and a != b
    assert first.json()["reply"] == "Mock reply"
    followup = chat(client, headers, a)
    assert followup.status_code == 200 and followup.json()["session_id"] == a
    assert len(settings.calls) == 3
    assert settings.calls[0] == settings.calls[2]


def test_unknown_and_cross_user_sessions_are_rejected(client, settings):
    first = login(client)
    session_id = chat(client, first).json()["session_id"]
    assert client.post("/register", json={"name":"Other", "email":"other@example.com",
                                         "password":"test-only-password"}).status_code == 200
    other = login(client, "other@example.com", "test-only-password")
    for headers, sid in [(first, str(uuid4())), (first, "default"), (other, session_id),
                         (login(client), session_id)]:
        assert chat(client, headers, sid).status_code == 404
    # Only the original authorized chat reached Gemini's stand-in.
    assert len(settings.calls) == 1
