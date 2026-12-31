"""Exercise real FastAPI, ADK, MCP and SQLite, replacing only Gemini's response."""
import json

import pytest
from fastapi.testclient import TestClient
from google.adk.models.google_llm import Gemini
from google.adk.models.llm_response import LlmResponse
from google.genai import types

import main
from database import get_connection
from test_step1 import settings, login
from test_step2 import new_user, real_user_runner
from test_step5 import configure_private_port


@pytest.fixture
def real_client(settings, monkeypatch):
    configure_private_port(monkeypatch)
    monkeypatch.setattr(main, "user_runner", real_user_runner)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-only-not-a-real-key")
    observed_calls = []

    async def fake_gemini(self, llm_request, stream=False):
        contents = llm_request.contents
        latest = contents[-1]
        # ADK really executes the tool and supplies its result on the next model turn.
        for part in latest.parts or []:
            if part.function_response is not None:
                response = part.function_response
                observed_calls.append(response.name)
                yield LlmResponse(content=types.Content(
                    role="model", parts=[types.Part.from_text(
                        text=json.dumps(response.response, ensure_ascii=False))]
                ), turn_complete=True)
                return

        prompt = " ".join(part.text for part in latest.parts or [] if part.text)
        requested_tools = {
            "Find electronics": ("search_products", {"query": "electronics"}),
            "Check my order": ("check_order_status", {"order_id": "ORD002"}),
            "Return my order": ("process_return_request", {"order_id": "ORD002", "reason": "damaged"}),
            "Return policy": ("get_faq", {"topic": "returns"}),
        }
        if prompt in requested_tools:
            name, args = requested_tools[prompt]
            assert name in llm_request.tools_dict
            yield LlmResponse(content=types.Content(
                role="model", parts=[types.Part.from_function_call(name=name, args=args)]
            ))
            return

        if prompt == "What did I say before?":
            history = [p.text for c in contents[:-1] for p in c.parts or [] if p.text]
            answer = "context-present" if "Remember blue shoes" in history else "context-absent"
        else:
            answer = "recorded"
        yield LlmResponse(content=types.Content(
            role="model", parts=[types.Part.from_text(text=answer)]
        ), turn_complete=True)

    monkeypatch.setattr(Gemini, "generate_content_async", fake_gemini)
    with TestClient(main.app) as c:
        yield c, observed_calls


def send(client, headers, message, session=None):
    data = {"message": message}
    if session is not None:
        data["session_id"] = session
    response = client.post("/chat", json=data, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_real_adk_catalog_and_faq(real_client):
    client, tools = real_client
    headers = login(client)
    products = send(client, headers, "Find electronics")
    assert "Samsung 55 TV" in products["reply"]
    assert "Wireless Earbuds" in products["reply"]
    assert "Nike Air Max" not in products["reply"]
    assert "30 days" in send(client, headers, "Return policy")["reply"]
    assert tools == ["search_products", "get_faq"]


def test_real_adk_order_ownership_and_returns(real_client):
    client, tools = real_client
    owner, other = login(client), new_user(client)
    assert "Delivered" in send(client, owner, "Check my order")["reply"]
    assert "Order not found" in send(client, other, "Check my order")["reply"]
    first = send(client, owner, "Return my order")["reply"]
    assert "Demo return request recorded" in first
    assert "already exists" in send(client, owner, "Return my order")["reply"]
    assert "Order not found" in send(client, other, "Return my order")["reply"]
    assert tools == ["check_order_status", "check_order_status",
                     "process_return_request", "process_return_request", "process_return_request"]
    conn = get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM return_requests").fetchone()[0] == 1
    finally:
        conn.close()


def test_real_adk_keeps_context_only_for_owned_session(real_client):
    client, _ = real_client
    first = login(client)
    session_id = send(client, first, "Remember blue shoes")["session_id"]
    assert send(client, first, "What did I say before?", session_id)["reply"] == "context-present"
    assert send(client, first, "What did I say before?")["reply"] == "context-absent"
    second = login(client)
    assert client.post("/chat", headers=second,
                       json={"message": "What did I say before?", "session_id": session_id}).status_code == 404


def test_real_adk_model_failure_returns_safe_error(real_client, monkeypatch):
    client, _ = real_client

    async def failed_gemini(self, llm_request, stream=False):
        if False:
            yield None
        raise RuntimeError("test-only-private-api-key")

    monkeypatch.setattr(Gemini, "generate_content_async", failed_gemini)
    response = client.post("/chat", headers=login(client), json={"message": "hello"})
    assert response.status_code == 502
    assert "test-only-private-api-key" not in response.text
