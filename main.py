import os
import asyncio
import threading
import secrets
import logging
from contextlib import asynccontextmanager, aclosing
import uvicorn
from fastmcp import FastMCP, Client
from fastmcp.client.transports import SSETransport
from fastmcp.server.dependencies import get_http_headers
from starlette.responses import JSONResponse
from httpx2 import AsyncClient, Timeout
from fastapi import FastAPI, Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Literal
from uuid import uuid4
from auth import (jwt_secret, seed_demo_user, register_user, login_user,
                  decode_token, get_user_by_id)
from database import init_db, get_owned_order, create_return_request
from rate_limit import ChatRateLimiter
from faq import answer_faq
from google.adk.agents import Agent
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import SseConnectionParams
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

os.environ["GOOGLE_API_KEY"] = os.getenv("GEMINI_API_KEY", "")

logger = logging.getLogger("uvicorn.error")
CHAT_TIMEOUT_SECONDS = 45


@asynccontextmanager
async def lifespan(app):
    try:
        jwt_secret()
        init_db()
        seed_demo_user()
        await start_agent()
    except Exception as exc:
        logger.error("Application startup failed (%s)", type(exc).__name__)
        await stop_agent()
        raise
    try:
        yield
    finally:
        await stop_agent()


app = FastAPI(title="E-Commerce AI Agent", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

products = {
    "P001": {"name": "Nike Air Max",       "price": 4999,  "stock": 15, "category": "Shoes"},
    "P002": {"name": "Samsung 55 TV",      "price": 49999, "stock": 3,  "category": "Electronics"},
    "P003": {"name": "Leather Laptop Bag", "price": 1999,  "stock": 20, "category": "Accessories"},
    "P004": {"name": "Wireless Earbuds",   "price": 2499,  "stock": 8,  "category": "Electronics"},
}

mcp = FastMCP("ecommerce-product-catalog")

@mcp.tool()
def search_products(query: str) -> dict:
    """Search for products by name or category."""
    results = [{"id": pid, **p} for pid, p in products.items()
               if query.lower() in p["name"].lower() or query.lower() in p["category"].lower()]
    return {"results": results if results else "No products found."}

@mcp.tool()
def get_product_details(product_id: str) -> dict:
    """Get full details of a product by its ID."""
    p = products.get(product_id.upper())
    return {"product_id": product_id, **p} if p else {"error": f"Product {product_id} not found."}

@mcp.tool()
def check_stock(product_id: str) -> dict:
    """Check if a product is in stock."""
    p = products.get(product_id.upper())
    if p:
        return {"product_id": product_id, "name": p["name"], "in_stock": p["stock"] > 0, "quantity": p["stock"]}
    return {"error": f"Product {product_id} not found."}

def mcp_user_id() -> int | None:
    # Identity comes from the authenticated HTTP connection, not a model argument.
    headers = get_http_headers(include={"authorization"})
    if not secrets.compare_digest(headers.get("x-internal-mcp-key", "").encode(), INTERNAL_MCP_KEY.encode()):
        return None
    authorization = headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        return None
    payload = decode_token(authorization.removeprefix("Bearer "))
    user = get_user_by_id(int(payload["sub"])) if payload else None
    return user["id"] if user else None


def owned_order(order_id: str):
    user_id = mcp_user_id()
    return get_owned_order(order_id, user_id) if user_id is not None else None


@mcp.tool()
def check_order_status(order_id: str) -> dict:
    """Check the status of the authenticated customer's own order."""
    order = owned_order(order_id)
    if order is None:
        return {"status": "error", "message": "Order not found."}
    return {"status": "success", "order_id": order["id"], "item": order["item"],
            "order_status": order["status"], "eta": order["eta"]}


@mcp.tool()
def process_return_request(order_id: str, reason: str) -> dict:
    """Record a demo return request for the authenticated customer's Delivered order."""
    user_id = mcp_user_id()
    if user_id is None:
        return {"status": "error", "message": "Order not found."}
    return create_return_request(order_id, user_id, reason)


@mcp.tool()
def get_faq(topic: str) -> dict:
    """Answer FAQs about shipping, payment, returns, cancellations."""
    return answer_faq(topic)

# Random, process-local key: never exposed to callers or sent to the model.
INTERNAL_MCP_KEY = secrets.token_urlsafe(32)
MCP_PORT = 8765
MCP_URL = f"http://127.0.0.1:{MCP_PORT}/sse"
MCP_STARTUP_TIMEOUT = 10
mcp_app = mcp.http_app(transport="sse")


async def internal_mcp_app(scope, receive, send):
    if scope["type"] == "http":
        headers = dict(scope["headers"])
        supplied = headers.get(b"x-internal-mcp-key", b"")
        if not secrets.compare_digest(supplied, INTERNAL_MCP_KEY.encode()):
            await JSONResponse({"detail": "Forbidden"}, status_code=403)(scope, receive, send)
            return
    await mcp_app(scope, receive, send)


session_service = InMemorySessionService()
agent_ready = False
chat_limiter = ChatRateLimiter()
mcp_server = None
mcp_thread = None

EXPECTED_TOOLS = {
    "search_products", "get_product_details", "check_stock",
    "check_order_status", "process_return_request", "get_faq",
}


async def probe_mcp():
    """Perform an authenticated MCP handshake and discover the expected tools."""
    transport = SSETransport(
        MCP_URL, headers={"X-Internal-MCP-Key": INTERNAL_MCP_KEY},
        httpx_client_factory=internal_http_client,
    )
    async with Client(transport, timeout=2) as client:
        tools = await client.list_tools()
        if not EXPECTED_TOOLS <= {tool.name for tool in tools}:
            raise RuntimeError("MCP tools missing")


async def wait_for_mcp(server, thread, timeout):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not thread.is_alive():
            raise RuntimeError("MCP server stopped before becoming ready")
        if server.started:
            try:
                remaining = deadline - asyncio.get_running_loop().time()
                await asyncio.wait_for(probe_mcp(), timeout=min(2, remaining))
                return
            except Exception as exc:
                # Log only the type; upstream error details may contain credentials.
                logger.debug("MCP readiness pending (%s)", type(exc).__name__)
        await asyncio.sleep(0.1)
    raise RuntimeError("MCP readiness timed out")


async def start_agent():
    global agent_ready, mcp_server, mcp_thread
    agent_ready = False
    # No public /mcp mount; only a loopback listener.
    mcp_server = uvicorn.Server(uvicorn.Config(
        internal_mcp_app, host="127.0.0.1", port=MCP_PORT,
        log_config=None, access_log=False, timeout_graceful_shutdown=3,
    ))
    mcp_thread = threading.Thread(target=mcp_server.run, daemon=True)
    mcp_thread.start()
    await wait_for_mcp(mcp_server, mcp_thread, MCP_STARTUP_TIMEOUT)
    agent_ready = True
    logger.info("MCP is ready; all expected tools discovered")


async def stop_agent():
    global agent_ready, mcp_server, mcp_thread
    agent_ready = False
    if mcp_server is not None and mcp_thread is not None:
        mcp_server.should_exit = True
        await asyncio.to_thread(mcp_thread.join, 5)
        if mcp_thread.is_alive():
            logger.warning("MCP shutdown timed out; forcing exit")
            mcp_server.force_exit = True
            await asyncio.to_thread(mcp_thread.join, 2)
        if mcp_thread.is_alive():
            logger.error("MCP server thread did not exit")
            return
        logger.info("MCP server stopped")
        mcp_server = None
        mcp_thread = None


def internal_http_client(headers=None, timeout=None, auth=None):
    # Internal credentials must never be sent through a system HTTP proxy.
    return AsyncClient(headers=headers, timeout=timeout or Timeout(30, read=300),
                       auth=auth, trust_env=False)


@asynccontextmanager
async def user_runner(access_token: str):
    # Each request has its own MCP connection and verified account's credentials.
    # Do not modify a shared toolset's headers; concurrent users could be mixed.
    mcp_toolset = McpToolset(
        connection_params=SseConnectionParams(
            url=MCP_URL,
            httpx_client_factory=internal_http_client,
            headers={"X-Internal-MCP-Key": INTERNAL_MCP_KEY,
                     "Authorization": f"Bearer {access_token}"},
        )
    )
    agent = Agent(
        name="ecommerce_support_agent",
        model="gemini-flash-latest",
        description="AI customer support agent for an e-commerce store.",
        instruction="""
            You are a friendly customer support agent for an online store called ShopAI.
            Help customers with order status, returns, product search, stock checks, and FAQs.
            Returns are demo requests only; never promise a real refund.
            Always be polite and concise.
            If you cannot help, say: 'Let me connect you to a human agent.'
        """,
        tools=[mcp_toolset],
    )
    runner = Runner(agent=agent, app_name="ecommerce_agent", session_service=session_service)
    try:
        yield runner
    finally:
        await runner.close()


security = HTTPBearer(auto_error=False)


def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(security)):
    payload = decode_token(credentials.credentials) if credentials else None
    user = get_user_by_id(int(payload["sub"])) if payload else None
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"})
    # Same account can log in multiple times; a demo login does not share sessions.
    return {**user, "login_id": payload["jti"], "access_token": credentials.credentials}


class RegisterRequest(BaseModel):
    name: str
    email: str
    password: str
    role: Literal["customer"] = "customer"


class LoginRequest(BaseModel):
    email: str
    password: str


@app.post("/register")
def register(req: RegisterRequest):
    result = register_user(req.name, req.email, req.password)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@app.post("/login")
def login(req: LoginRequest):
    result = login_user(req.email, req.password)
    if not result["success"]:
        raise HTTPException(status_code=401, detail=result["message"])
    return result


@app.get("/me")
def me(user: dict = Depends(current_user)):
    return {key: user[key] for key in ("id", "name", "email", "role")}


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None

class ChatResponse(BaseModel):
    reply: str
    session_id: str

@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, user: dict = Depends(current_user)):
    # Never derive identity from a client-provided session ID.
    owner = f'{user["id"]}:{user["login_id"]}'
    if not agent_ready or (mcp_thread is not None and not mcp_thread.is_alive()):
        raise HTTPException(status_code=503, detail="Agent is still starting up. Please try again.")
    retry_after = chat_limiter.retry_after(user["id"])
    if retry_after:
        raise HTTPException(status_code=429, detail="Too many chat requests. Try again later.",
                            headers={"Retry-After": str(retry_after)})
    try:
        if req.session_id is None:
            session_id = str(uuid4())
            await session_service.create_session(
                app_name="ecommerce_agent", user_id=owner, session_id=session_id,
            )
        else:
            session_id = req.session_id
            session = await session_service.get_session(
                app_name="ecommerce_agent", user_id=owner, session_id=session_id,
            )
            if session is None:
                raise HTTPException(status_code=404, detail="Session not found. Start a new chat.")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Session storage failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Session service unavailable. Try again.") from None

    content = types.Content(role="user", parts=[types.Part(text=req.message)])
    reply_text = ""
    try:
        async with asyncio.timeout(CHAT_TIMEOUT_SECONDS):
            async with user_runner(user["access_token"]) as runner:
                events = runner.run_async(user_id=owner, session_id=session_id, new_message=content)
                async with aclosing(events):
                    async for event in events:
                        if event.is_final_response() and event.content and event.content.parts:
                            reply_text = " ".join(
                                part.text for part in event.content.parts
                                if isinstance(part.text, str) and part.text.strip()
                            )
                            if reply_text:
                                break
    except TimeoutError:
        logger.warning("Agent request exceeded time limit")
        raise HTTPException(status_code=504, detail="Agent took too long. Try again.") from None
    except Exception as exc:
        logger.error("Agent request failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="AI service unavailable. Try again.") from None
    if not reply_text:
        logger.warning("Agent returned no final text response")
        raise HTTPException(status_code=502, detail="AI service returned no response. Try again.")
    return ChatResponse(reply=reply_text, session_id=session_id)

@app.get("/")
def home():
    return {"status": "E-Commerce AI Agent is running!", "chat_endpoint": "POST /chat", "docs": "/docs"}

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
