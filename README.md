# Shgarde Store WhatsApp Chat API (`agent_whatsbots`)

FastAPI-powered conversational AI customer service backend for **Shgarde Store (متجر شقردي)** ([shgarde.com](https://shgarde.com)), helping customers inquire about products, prices (in **KWD / د.ك**), stock availability, active deals, and direct ordering via WhatsApp.

---

## Key Features

- **Instant Greeting & Store Info Handler**: Detects Arabic and English greetings or general store inquiries (`is_greeting`) and replies immediately with the official Shgarde welcome message (website, deals page, iOS/Android app links, hotline, and customer service WhatsApp) without an LLM call.
- **LLM-Powered Product Search & Pagination**: Uses function/tool calling (`search_products`, `get_offers_and_deals`, `next_product`) with multi-step fallback (query + filters → query alone → brand/category alone) and per-user pagination (`SEARCH_STATE`).
- **Arabic E-Commerce Synonym & Slot Extraction**: Normalizes Arabic text and numerals, extracts brands, categories, budgets, and sort preferences, and expands colloquial terms (e.g., `بلاك`, `باور بانك`, `واير`, `كفر`, `لزقة`) when querying the catalog.
- **Live MySQL Catalog & Config Cache**: Dynamically queries active categories, brands, products, discounts, and price ranges from MySQL with a 60-second in-memory cache (`CACHE_TTL = 60`), and logs chat turns (`log_chat_turn`).
- **Dual LLM Provider Support**: Works with **DeepSeek** (including configurable `DEEPSEEK_THINKING` mode) and **OpenAI** (`gpt-4o`) through the OpenAI-compatible SDK.
- **WhatsApp-Native Formatting & Tolerant Webhook Parsing**: Enforces single-asterisk bold (`*text*`), strips emojis outside the official welcome message, unwraps Markdown links to plain URLs, appends canonical `shgarde.com` product links, and tolerantly parses webhook payloads (`phone`/`senderMobile`, `message`/`senderMessage`).

---

## Project Structure

```text
.
├── app/
│   ├── api/
│   │   ├── routes.py            # FastAPI endpoints (/chat, /webhook, /endpoint, /session/reset, /test-db, /health, /)
│   │   └── schemas.py           # Pydantic request/response models & validation
│   ├── core/
│   │   └── config.py            # Environment, LLM provider & MySQL database configuration
│   ├── db/
│   │   ├── database.py          # SQLAlchemy MySQL engine, product/offers queries & chat logging
│   │   └── seed_data.py         # Live store config cache (categories, brands, price ranges)
│   ├── services/
│   │   ├── apartment_types.py   # Legacy classification & Arabic text helpers
│   │   ├── chat_service.py      # Greeting detection, session state, slot extraction & LLM tool loop
│   │   └── prompts.py           # Official welcome message, system prompt & tool schemas
│   └── main.py                  # FastAPI application entrypoint, CORS & lifespan handler
├── tests/
│   └── test_app.py              # Unit tests for formatting, greeting detection, schemas & session state
├── main.py                      # Local Uvicorn runner
├── passenger_wsgi.py            # cPanel / Passenger WSGI adapter (via a2wsgi)
├── start_uvicorn.sh             # Production cron/daemon startup script
├── .cpanel.yml                  # cPanel deployment tasks
├── requirements.txt             # Python dependencies
└── .env.example                 # Example environment variables template
```

---

## Quick Start

### 1. Install Dependencies

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure Environment

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

Key settings in `.env`:
- `PORT`: Server port (default `8000`)
- `LLM_PROVIDER`: `deepseek` or `openai`
- `LLM_MODEL` / `DEEPSEEK_MODEL` / `OPENAI_MODEL`
- `DEEPSEEK_API_KEY` or `OPENAI_API_KEY` (or generic `LLM_API_KEY`)
- `DEEPSEEK_THINKING`: `enabled` or `disabled` (optional, for DeepSeek thinking mode)
- `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` (or `DATABASE_URL`)

### 3. Run the Server

```bash
python main.py
# Or directly with Uvicorn:
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 4. Run Tests

```bash
python -m unittest discover -s tests -v
```

---

## API Endpoints

### `POST /chat` (aliases: `/webhook`, `/endpoint`, `/`)
Process an incoming WhatsApp message and return the assistant's reply. Tolerantly accepts standard JSON as well as webhook payloads using `senderMobile` / `senderMessage`.

**Request Body:**
```json
{
  "phone": "+96566907790",
  "message": "السلام عليكم، أبي شاحن أنكر"
}
```

**Response Body:**
```json
{
  "status": "success",
  "reply": "...",
  "res": "...",
  "images": []
}
```

### `POST /session/reset`
Clear the in-memory conversation history, search results, and extracted criteria for a specific phone number.

**Request Body:**
```json
{
  "phone": "+96566907790"
}
```

### `GET /test-db` & `POST /test-db`
Verify the MySQL database connection and inspect available tables.

### `GET /health` & `GET /`
Health check returning service status and active LLM provider/model.
