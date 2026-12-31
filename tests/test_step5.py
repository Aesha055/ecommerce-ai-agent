import asyncio
from contextlib import asynccontextmanager
import socket
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
from test_step1 import settings, client, login, chat


real_start_agent = main.start_agent


def configure_private_port(monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(main, "MCP_PORT", port)
    monkeypatch.setattr(main, "MCP_URL", f"http://127.0.0.1:{port}/sse")
    monkeypatch.setattr(main, "start_agent", real_start_agent)


def test_real_startup_checks_mcp_and_shutdown(settings, monkeypatch):
    configure_private_port(monkeypatch)
    with TestClient(main.app) as c:
        assert main.agent_ready is True
        thread = main.mcp_thread
        assert thread.is_alive()
        assert c.get("/").status_code == 200
        assert c.get("/docs").status_code == 200
        assert c.get("/mcp").status_code == 404
        login(c)
    assert not main.agent_ready
    assert not thread.is_alive()
    assert main.mcp_server is None and main.mcp_thread is None


def test_startup_fails_when_expected_tool_missing(settings, monkeypatch):
    configure_private_port(monkeypatch)
    monkeypatch.setattr(main, "MCP_STARTUP_TIMEOUT", 1)
    monkeypatch.setattr(main, "EXPECTED_TOOLS", main.EXPECTED_TOOLS | {"nonexistent_tool"})
    with pytest.raises(RuntimeError, match="MCP readiness timed out"):
        with TestClient(main.app):
            pytest.fail("Server must not accept traffic before MCP is ready")
    assert not main.agent_ready
    assert main.mcp_thread is None


def test_wait_for_mcp_retries_failed_probe(monkeypatch):
    attempts = []

    async def probe():
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("temporarily unavailable")

    monkeypatch.setattr(main, "probe_mcp", probe)
    asyncio.run(main.wait_for_mcp(SimpleNamespace(started=True),
                                 SimpleNamespace(is_alive=lambda: True), 1))
    assert len(attempts) == 2


def test_wait_for_mcp_stops_if_thread_exits():
    with pytest.raises(RuntimeError, match="MCP server stopped"):
        asyncio.run(main.wait_for_mcp(SimpleNamespace(started=False),
                                     SimpleNamespace(is_alive=lambda: False), 1))


def set_fake_runner(monkeypatch, runner, closed=None):
    @asynccontextmanager
    async def factory(access_token):
        try:
            yield runner
        finally:
            if closed is not None:
                closed.append(True)
    monkeypatch.setattr(main, "user_runner", factory)


def test_upstream_error_is_logged_without_secret(client, monkeypatch, caplog):
    class BrokenRunner:
        async def run_async(self, **kwargs):
            if False:
                yield None
            raise RuntimeError("secret-from-upstream-must-not-leak")

    closed = []
    set_fake_runner(monkeypatch, BrokenRunner(), closed)
    response = chat(client, login(client))
    assert response.status_code == 502
    assert "secret-from-upstream" not in response.text + caplog.text
    assert "Agent request failed (RuntimeError)" in caplog.text
    assert closed == [True]


def test_chat_timeout_and_cleanup(client, monkeypatch, caplog):
    class SlowRunner:
        async def run_async(self, **kwargs):
            await asyncio.sleep(1)
            yield None

    closed = []
    set_fake_runner(monkeypatch, SlowRunner(), closed)
    monkeypatch.setattr(main, "CHAT_TIMEOUT_SECONDS", .02)
    response = chat(client, login(client))
    assert response.status_code == 504
    assert "Agent request exceeded time limit" in caplog.text
    assert closed == [True]


def test_no_final_text_returns_error(client, monkeypatch, caplog):
    class EmptyRunner:
        async def run_async(self, **kwargs):
            yield SimpleNamespace(is_final_response=lambda: True,
                                  content=SimpleNamespace(parts=[SimpleNamespace(text=None)]))

    set_fake_runner(monkeypatch, EmptyRunner())
    response = chat(client, login(client))
    assert response.status_code == 502
    assert "no final text" in caplog.text


def test_multiple_final_text_parts(client, monkeypatch):
    class MultiPartRunner:
        async def run_async(self, **kwargs):
            yield SimpleNamespace(is_final_response=lambda: True, content=SimpleNamespace(
                parts=[SimpleNamespace(text=None), SimpleNamespace(text="Hello"),
                       SimpleNamespace(text="world")]))
    set_fake_runner(monkeypatch, MultiPartRunner())
    assert chat(client, login(client)).json()["reply"] == "Hello world"


def test_session_storage_failure(client, monkeypatch, caplog):
    async def fail(**kwargs):
        raise RuntimeError("storage secret")
    monkeypatch.setattr(main, "session_service", SimpleNamespace(create_session=fail))
    response = chat(client, login(client))
    assert response.status_code == 503
    assert "Session storage failed (RuntimeError)" in caplog.text
    assert "storage secret" not in caplog.text + response.text


def test_unavailable_agent_returns_503(client, monkeypatch):
    monkeypatch.setattr(main, "agent_ready", False)
    assert chat(client, login(client)).status_code == 503
