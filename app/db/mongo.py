import logging
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import IndexModel, ASCENDING
from pydantic import BaseModel, HttpUrl, field_validator

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class MetadataDocument(BaseModel):
    """Represents a stored metadata record."""
    url: str
    headers: dict[str, str]
    cookies: dict[str, str]
    page_source: str
    status_code: int
    collected_at: datetime
    fetch_error: str | None = None

    model_config = {"json_encoders": {datetime: lambda v: v.isoformat()}}


class MetadataResponse(BaseModel):
    """API response shape for a metadata record."""
    url: str
    headers: dict[str, str]
    cookies: dict[str, str]
    page_source: str
    status_code: int
    collected_at: str
    fetch_error: str | None = None


class AcceptedResponse(BaseModel):
    """Response when a background job is triggered."""
    status: str = "accepted"
    message: str
    url: str


class URLInput(BaseModel):
    """Input validation for URL submissions."""
    url: str

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must begin with http:// or https://")
        return v


# ---------------------------------------------------------------------------
# Database client lifecycle
# ---------------------------------------------------------------------------

class MongoDB:
    client: AsyncIOMotorClient | None = None
    db: AsyncIOMotorDatabase | None = None

    @classmethod
    async def connect(cls) -> None:
        settings = get_settings()
        logger.info("Connecting to MongoDB at %s", settings.mongo_uri)
        cls.client = AsyncIOMotorClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
        )
        cls.db = cls.client[settings.mongo_db]
        await cls._ensure_indexes()
        logger.info("MongoDB connection established.")

    @classmethod
    async def close(cls) -> None:
        if cls.client:
            cls.client.close()
            logger.info("MongoDB connection closed.")

    @classmethod
    async def _ensure_indexes(cls) -> None:
        """Create indexes for fast URL lookups."""
        collection = cls.db[get_settings().mongo_collection]
        await collection.create_indexes([
            IndexModel([("url", ASCENDING)], unique=True, name="url_unique"),
            IndexModel([("collected_at", ASCENDING)], name="collected_at_idx"),
        ])
        logger.info("MongoDB indexes ensured.")

    @classmethod
    def get_collection(cls):
        settings = get_settings()
        if cls.db is None:
            raise RuntimeError("Database not initialised. Call MongoDB.connect() first.")
        return cls.db[settings.mongo_collection]
