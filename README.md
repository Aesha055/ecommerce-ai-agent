# E-Commerce AI Support Agent (ShopAI)

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Gemini](https://img.shields.io/badge/Google%20Gemini-8E75F7?style=for-the-badge&logo=google&logoColor=white)
![Google ADK](https://img.shields.io/badge/Google%20ADK-4285F4?style=for-the-badge&logo=google&logoColor=white)

A customer-support agent built with Python, FastAPI, Google ADK, Gemini and FastMCP. It uses tool calling to search a SQLite product catalog, check stock, look up orders, record demo returns and answer FAQs.

**This is a portfolio demo, not a production store.** Products, inventory, orders and policies are sample data. Return requests are recorded in the demo database; no real refunds or payments are processed.

## Live demo

- [Backend API](https://ecommerce-ai-agent-89mb.onrender.com/)
- [Interactive Swagger API documentation](https://ecommerce-ai-agent-89mb.onrender.com/docs)

The URL remains the same across releases. The instructions below describe the updated code in this repository. If the deployed API does not yet expose `/login`, it is still running an older revision.

## Features

- **Authentication:** bcrypt password hashing, signed JWTs with expiration, and customer-only public registration.
- **Multi-turn chat:** unique UUID v4 sessions associated with an authenticated user and their login. Another user or a separate login cannot reuse the session.
- **Product search and inventory:** parameterized SQLite queries for names, categories, product details and current demo stock.
- **Order ownership:** order lookup and return tools require the authenticated customer to own the order.
- **Returns:** only Delivered orders may be returned. A nonempty reason is required; a database transaction and primary key prevent duplicate requests.
- **FAQs:** supports variants such as `returns`, `cancellation`, capitalization and punctuation.
- **Private MCP:** loopback-only MCP service, protected by a process-local random key. Each chat request uses its own authenticated tool connection.
- **Reliability:** authenticated MCP tool discovery at startup, graceful shutdown, a 45-second chat timeout, safe error responses and account-level rate limiting (10 requests per 60 seconds).

## Architecture

```text
Client / Swagger UI
        |
        v
FastAPI (JWT authentication, rate limit, session ownership)
        |
        v
Google ADK Runner + Gemini
        |
        v
Private FastMCP server (127.0.0.1:8765, authenticated connection)
        |
        +--> SQLite: users, products, orders, return_requests
        |
        +--> FAQ policy lookup
```

The application uses Google ADK's in-memory session service for conversations. The LLM receives tool descriptions and arguments, not the user's token or internal MCP key. Order permissions are enforced by backend code, not by the LLM's prompt.

### MCP tools

| Tool | Purpose |
|---|---|
| `search_products(query)` | Case-insensitive product name/category search |
| `get_product_details(product_id)` | Product price, category and stock |
| `check_stock(product_id)` | Availability and quantity |
| `check_order_status(order_id)` | Status of the authenticated user's order |
| `process_return_request(order_id, reason)` | Record one demo return for an owned Delivered order |
| `get_faq(topic)` | Shipping, returns, payment and cancellation policies |

## Local setup

Tested with **Python 3.12**. The dependency versions in `requirements.txt` are pinned to the tested versions.

1. Clone the repository:

   ```bash
   git clone https://github.com/Aesha055/ecommerce-ai-agent.git
   cd ecommerce-ai-agent
   ```

2. Create a virtual environment and install dependencies.

   Windows PowerShell:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

   macOS/Linux:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install -r requirements.txt
   cp .env.example .env
   ```

3. Generate a random JWT secret (use the virtual environment's Python):

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

   Edit the local `.env` file:

   ```dotenv
   GEMINI_API_KEY=your_own_gemini_api_key
   JWT_SECRET=replace_with_the_generated_random_secret
   DEMO_EMAIL=demo@example.com
   DEMO_PASSWORD=DemoShop-demo-only-2027
   ```

   Replace the API key and JWT secret placeholders. The example demo password is intentionally public and is only for a disposable, local demo account; it is not a real or personal password. Use a different dedicated value for any non-public environment. Never commit actual keys, a JWT signing secret, private passwords or `.env`.

4. Start the API. The environment file is explicitly loaded by Uvicorn.

   Windows PowerShell:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn main:app --env-file .env --port 8000
   ```

   macOS/Linux (with the virtual environment activated):

   ```bash
   python -m uvicorn main:app --env-file .env --port 8000
   ```

   Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs). Startup creates the SQLite file (default `ecommerce.db`), seeds missing demo records and checks that all six MCP tools are ready. Use a single app process for this demo.

## Demo login and API usage

With the example local environment above, the seeded **customer** account is:

- Email: `demo@example.com`
- Password: `DemoShop-demo-only-2027` (public local-demo example only)

In Swagger UI:

1. Open `POST /login`, select **Try it out**, enter the demo email and configured demo password, then execute.
2. Copy the returned `token`. Click **Authorize**, paste the token alone (Swagger adds the Bearer prefix), and authorize.
3. Execute `GET /me` to confirm your customer identity.
4. For a new conversation, execute `POST /chat` with:

   ```json
   {
     "message": "Find electronics"
   }
   ```

   The response includes `reply` and a generated `session_id`. For the next message, reuse **the same login token** and the returned session ID:

   ```json
   {
     "message": "Check stock for P002",
     "session_id": "<session_id from the first response>"
   }
   ```

   A new login or a server restart requires a new conversation. Register a separate customer through `POST /register` to explore account isolation; newly registered accounts have no demo orders assigned to them.

| Endpoint | Authentication |
|---|---|
| `GET /`, `GET /docs` | None |
| `POST /register`, `POST /login` | None |
| `GET /me`, `POST /chat` | Bearer JWT |

### Seeded demo catalog

| ID | Product | Price (INR) | Initial stock |
|---|---|---:|---:|
| P001 | Nike Air Max | 4,999 | 15 |
| P002 | Samsung 55 TV | 49,999 | 3 |
| P003 | Leather Laptop Bag | 1,999 | 20 |
| P004 | Wireless Earbuds | 2,499 | 8 |

The demo customer owns these orders on a fresh database:

| Order | Item | Initial status |
|---|---|---|
| ORD001 | Nike Shoes | Shipped |
| ORD002 | Samsung TV | Delivered |
| ORD003 | Laptop Bag | Processing |

Try prompts like:

- "Do you have any electronics?"
- "What is the status of order ORD001?"
- "I want to return ORD002 because it arrived damaged."
- "What is your cancellation policy?"

Expected backend behavior: only ORD002 is initially return-eligible; a second return for the same order is rejected. These are example prompts, not captured live Gemini responses. The wording of model responses can vary.

## Tests

Install development dependencies in the activated virtual environment:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
```

To measure application line coverage:

```bash
python -m pytest -q --cov=main --cov=auth --cov=database --cov=faq --cov=rate_limit --cov-report=term-missing tests
```

Verified in a fresh Python 3.12 virtual environment: **77 passed, 97% line coverage**. Three deprecation warnings came from the ADK/MCP dependencies; `pip check` reported no broken requirements.

The tests cover session ownership, JWT validation, private MCP access, rate limits, return eligibility and concurrency, FAQ variants, startup/shutdown, failure responses and SQLite persistence. Integration tests run real FastAPI, ADK, MCP and SQLite while replacing Gemini's responses with deterministic mocks. No paid Gemini API call is required for the automated tests.

## Render deployment configuration

Keep the existing Render service and URL. Configure the following environment variables before deploying the updated code:

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Existing Gemini API key; keep private |
| `JWT_SECRET` | Required random signing secret, at least 32 characters |
| `DEMO_EMAIL` | Dedicated demo account email (default `demo@example.com`) |
| `DEMO_PASSWORD` | Required demo-only password (8–72 UTF-8 bytes) |
| `DATABASE_PATH` | Optional SQLite file path (default `ecommerce.db`) |

Build command: `pip install -r requirements.txt`

Start command (single process): `python main.py` (uses Render's `PORT` automatically).

For an intentionally public reviewer demo, configure an explicitly shared demo-only password and provide that credential to reviewers; never share the JWT signing secret or real account passwords. Use this public demo account only with fictional data.

## Limitations

- Information comes from a seeded demo database, not live retailer systems.
- A shared demo account shares demo orders and its rate-limit allowance, though each login has separate chat sessions. Returns are simulated records, not financial transactions.
- Chat sessions and rate limits are in memory and do not survive process restarts. The implementation is intended for a single app process, not a distributed production service.
- SQLite changes survive only while the database file is retained. Without persistent storage, Render may recreate the demo database on restart/redeploy.
- The automated tests use mocked Gemini responses. Actual model quality, availability and API billing depend on the configured Gemini account.
- This is not a production authentication system. Production use would require tighter CORS, login-abuse controls, token revocation, persistent storage and further security review.

## Repository structure

```text
main.py                 FastAPI, ADK and private MCP tools
auth.py                 Password hashing, JWTs, registration and demo login
database.py             SQLite schema, seeds, product/order/return operations
faq.py                  FAQ policies and normalized keyword matching
rate_limit.py           In-memory sliding-window chat limit
tests/                  Unit, API and real MCP/ADK integration tests
requirements.txt        Pinned runtime dependencies
requirements-dev.txt    Test and coverage dependencies
.env.example            Environment variable template (no real secrets)
README.md               Setup and project documentation
```
