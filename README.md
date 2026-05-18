# HTTP Metadata Inventory Service

A production-grade FastAPI service that collects and stores HTTP metadata (headers, cookies, page source) for any given URL, backed by MongoDB with asynchronous background collection.

---

## Architecture

```
app/
├── main.py              # FastAPI app entry point, lifespan events
├── core/
│   └── config.py        # Pydantic Settings (env-based config)
├── db/
│   └── mongo.py         # MongoDB client, models, index setup
├── api/
│   └── routes.py        # Transport layer — HTTP routes only
├── services/
│   └── metadata.py      # Business logic layer
└── workers/
    └── collector.py     # Async background collection worker
tests/
└── test_metadata.py     # 25 unit + integration tests
```

**Design principles:**
- Clear separation: transport → business logic → data
- Background collection via `asyncio.create_task()` — no threads, no HTTP self-calls
- Resilient startup: retries MongoDB connection on container cold-start
- All config via environment variables

---

## Quick Start

### Prerequisites
- Docker & Docker Compose

### Run the service

```bash
git clone <your-repo-url>
cd cloudsek-challenge
docker-compose up --build
```

The API will be available at `http://localhost:8000`.

Swagger UI: `http://localhost:8000/docs`  
ReDoc: `http://localhost:8000/redoc`

---

## API Reference

### `POST /metadata/`

Collects and stores metadata for a URL synchronously.

**Request body:**
```json
{ "url": "https://example.com" }
```

**Response `201 Created`:**
```json
{
  "url": "https://example.com",
  "headers": { "content-type": "text/html", "server": "nginx" },
  "cookies": {},
  "page_source": "<!DOCTYPE html>...",
  "status_code": 200,
  "collected_at": "2024-01-15T12:00:00+00:00",
  "fetch_error": null
}
```

**Errors:**
- `422` — invalid or missing URL

---

### `GET /metadata/?url=<url>`

Retrieves metadata for a URL.

**If the record exists — `200 OK`:**
Returns the full metadata document (same shape as POST response).

**If the record is not found — `202 Accepted`:**
```json
{
  "status": "accepted",
  "message": "Metadata not found in inventory. Collection has been scheduled — retry shortly.",
  "url": "https://example.com"
}
```
A background task is automatically triggered to collect and store the metadata. A subsequent GET will return the full document once collection completes.

**Errors:**
- `400` — empty URL
- `422` — invalid scheme

---

### `GET /health`

```json
{ "status": "ok", "service": "metadata-inventory" }
```

---

## Running Tests

```bash
# Install dependencies (Python 3.11+)
pip install -r requirements.txt

# Run tests
pytest tests/ -v
```

All 25 tests run without a live MongoDB or external HTTP access (fully mocked).

---

## Configuration

Copy `.env.example` to `.env` and adjust as needed:

| Variable           | Default                    | Description                      |
|--------------------|----------------------------|----------------------------------|
| `MONGO_URI`        | `mongodb://mongo:27017`    | MongoDB connection string        |
| `MONGO_DB`         | `metadata_inventory`       | Database name                    |
| `MONGO_COLLECTION` | `url_metadata`             | Collection name                  |
| `REQUEST_TIMEOUT`  | `15`                       | HTTP fetch timeout in seconds    |
| `APP_ENV`          | `development`              | Environment label                |

---

## Background Worker

On a GET cache-miss, `asyncio.create_task()` schedules `fetch_and_store()` within the running uvicorn event loop. This:

- Returns the `202` response immediately (no blocking)
- Runs the HTTP fetch independently
- Upserts the result into MongoDB when done
- Logs errors without crashing the service

**No external queues, no self-HTTP calls, no threads** — pure asyncio.

---

## MongoDB Schema

Each document in the `url_metadata` collection:

```json
{
  "url": "https://example.com",          // string, unique index
  "headers": { "key": "value" },         // dict
  "cookies": { "name": "value" },        // dict
  "page_source": "<!DOCTYPE html>...",   // string
  "status_code": 200,                    // int
  "collected_at": "2024-01-15T12:00:00Z",// datetime
  "fetch_error": null                    // string | null
}
```

**Indexes:**
- `url` — unique, for O(1) lookups
- `collected_at` — for time-based queries and sorting

---

## Extending the Service

- **Scheduled refresh**: add a background scheduler (APScheduler) to re-collect stale records
- **Distributed workers**: swap `asyncio.create_task()` for Celery/ARQ with Redis — the worker module's interface stays unchanged
- **Rate limiting**: add `slowapi` middleware to the FastAPI app
- **Auth**: add `fastapi-users` or a custom API-key dependency to the router
