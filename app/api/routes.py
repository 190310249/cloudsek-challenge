"""
API routes — transport layer only.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import JSONResponse

from app.db.mongo import (
    URLInput,
    MetadataResponse,
    AcceptedResponse,
)
from app.services.metadata import (
    collect_and_store,
    get_metadata,
    trigger_background_collection,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/metadata", tags=["Metadata"])


@router.post(
    "/",
    response_model=MetadataResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Collect and store metadata for a URL",
    description=(
        "Fetches HTTP headers, cookies, and page source for the given URL "
        "and stores the record in the inventory. If a record already exists "
        "it is replaced with fresh data."
    ),
)
async def create_metadata(payload: URLInput) -> MetadataResponse:
    """POST /metadata/ — collect metadata synchronously and store it."""
    doc = await collect_and_store(payload.url)
    return MetadataResponse(
        url=doc.url,
        headers=doc.headers,
        cookies=doc.cookies,
        page_source=doc.page_source,
        status_code=doc.status_code,
        collected_at=doc.collected_at.isoformat(),
        fetch_error=doc.fetch_error,
    )


@router.get(
    "/",
    summary="Retrieve metadata for a URL",
    description=(
        "Returns the stored metadata if available (200). "
        "If not found, schedules a background collection and returns 202."
    ),
)
async def retrieve_metadata(url: str) -> JSONResponse:
    """GET /metadata/?url=<url> — return record or schedule background fetch."""
    if not url.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query parameter 'url' must not be empty.",
        )
    if not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="URL must begin with http:// or https://",
        )

    doc = await get_metadata(url)

    if doc is not None:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=MetadataResponse(
                url=doc.url,
                headers=doc.headers,
                cookies=doc.cookies,
                page_source=doc.page_source,
                status_code=doc.status_code,
                collected_at=doc.collected_at.isoformat(),
                fetch_error=doc.fetch_error,
            ).model_dump(),
        )

    # Cache miss — schedule background collection and acknowledge immediately
    trigger_background_collection(url)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=AcceptedResponse(
            message=(
                "Metadata not found in inventory. "
                "Collection has been scheduled — retry shortly."
            ),
            url=url,
        ).model_dump(),
    )
