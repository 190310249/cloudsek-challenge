"""
Metadata service — business logic layer.

Sits between API routes and the database/worker layers. All MongoDB
interaction and orchestration decisions live here.
"""

import logging
from datetime import datetime, timezone

import httpx

from app.db.mongo import MongoDB, MetadataDocument
from app.core.config import get_settings
from app.workers.collector import schedule_collection, fetch_and_store

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; MetadataInventoryBot/1.0; "
        "+https://cloudsek.com)"
    )
}


async def collect_and_store(url: str) -> MetadataDocument:
    """
    Eagerly collect metadata for *url* and persist it.
    Called by the POST endpoint — response blocks until collection completes.

    Returns the stored MetadataDocument.
    Raises ValueError for unreachable / malformed URLs.
    """
    settings = get_settings()
    collection = MongoDB.get_collection()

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

    except httpx.TimeoutException:
        fetch_error = f"Request timed out after {settings.request_timeout}s"
    except httpx.TooManyRedirects:
        fetch_error = "Too many redirects"
    except httpx.RequestError as exc:
        fetch_error = f"Network error: {exc}"

    document = MetadataDocument(
        url=url,
        headers=headers,
        cookies=cookies,
        page_source=page_source,
        status_code=status_code,
        collected_at=datetime.now(tz=timezone.utc),
        fetch_error=fetch_error,
    )

    await collection.replace_one(
        {"url": url},
        document.model_dump(),
        upsert=True,
    )
    logger.info("POST: Stored metadata for %s (status=%s)", url, status_code)
    return document


async def get_metadata(url: str) -> MetadataDocument | None:
    """
    Retrieve metadata for *url* from the inventory.

    Returns MetadataDocument if the record exists, otherwise None.
    A None result signals the caller to trigger a background collection.
    """
    collection = MongoDB.get_collection()
    record = await collection.find_one({"url": url, "collected_at": {"$ne": None}})
    if record is None:
        return None

    record.pop("_id", None)
    return MetadataDocument(**record)


def trigger_background_collection(url: str) -> None:
    """
    Schedule an async background task to collect metadata for *url*.

    Delegates to the worker module. This call returns immediately.
    """
    logger.info("GET cache-miss: scheduling background collection for %s", url)
    schedule_collection(url)
