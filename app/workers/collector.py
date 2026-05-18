"""
Background worker for async metadata collection.
"""

import asyncio
import logging
from datetime import datetime, timezone

import httpx
from pymongo import ReturnDocument

from app.db.mongo import MongoDB
from app.core.config import get_settings

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; MetadataInventoryBot/1.0; "
        "+https://cloudsek.com)"
    )
}


async def fetch_and_store(url: str) -> None:
    """
    Fetch HTTP metadata for *url* and upsert into MongoDB.
    """
    settings = get_settings()
    collection = MongoDB.get_collection()

    logger.info("[worker] Starting collection for: %s", url)

    # Mark as in-progress so parallel tasks don't double-fetch
    await collection.update_one(
        {"url": url},
        {"$setOnInsert": {"url": url, "status": "pending", "collected_at": None}},
        upsert=True,
    )

    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    page_source: str = ""
    status_code: int = 0
    fetch_error: str | None = None

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=settings.request_timeout,
            headers=HEADERS,
        ) as client:
            response = await client.get(url)
            status_code = response.status_code
            headers = dict(response.headers)
            cookies = dict(response.cookies)
            page_source = response.text

    except httpx.TimeoutException as exc:
        fetch_error = f"Request timed out after {settings.request_timeout}s: {exc}"
        logger.warning("[worker] Timeout for %s: %s", url, fetch_error)

    except httpx.TooManyRedirects as exc:
        fetch_error = f"Too many redirects: {exc}"
        logger.warning("[worker] Redirect loop for %s", url)

    except httpx.RequestError as exc:
        fetch_error = f"HTTP request error: {exc}"
        logger.error("[worker] Request error for %s: %s", url, exc)

    except Exception as exc:  # noqa: BLE001
        fetch_error = f"Unexpected error: {exc}"
        logger.exception("[worker] Unexpected failure for %s", url)

    document = {
        "url": url,
        "headers": headers,
        "cookies": cookies,
        "page_source": page_source,
        "status_code": status_code,
        "collected_at": datetime.now(tz=timezone.utc),
        "fetch_error": fetch_error,
    }

    await collection.replace_one({"url": url}, document, upsert=True)
    logger.info("[worker] Stored metadata for: %s (status=%s)", url, status_code)


def schedule_collection(url: str) -> None:
    """
    Fire-and-forget: schedules fetch_and_store as an asyncio background task.

    Uses asyncio.get_event_loop() to stay within the running loop owned by
    the FastAPI/uvicorn process — no threads, no subprocesses.
    """
    loop = asyncio.get_event_loop()
    task = loop.create_task(fetch_and_store(url))

    # Attach a done-callback for structured error logging
    def _on_done(t: asyncio.Task) -> None:
        if t.cancelled():
            logger.warning("[worker] Task cancelled for %s", url)
        elif exc := t.exception():
            logger.error("[worker] Task raised for %s: %s", url, exc)

    task.add_done_callback(_on_done)
