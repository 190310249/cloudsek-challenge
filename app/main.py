"""
HTTP Metadata Inventory Service — FastAPI application entry point.

Lifespan events handle DB connection and graceful shutdown.
"""

import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.db.mongo import MongoDB
from app.api.routes import router
from app.core.config import get_settings

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    stream=sys.stdout,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Connect to MongoDB on startup; close on shutdown."""
    settings = get_settings()
    logger.info("Starting HTTP Metadata Inventory Service [env=%s]", settings.app_env)

    retries = 5
    for attempt in range(1, retries + 1):
        try:
            await MongoDB.connect()
            break
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "MongoDB connection attempt %d/%d failed: %s", attempt, retries, exc
            )
            if attempt == retries:
                logger.error("Could not connect to MongoDB after %d attempts.", retries)
                raise
            import asyncio
            await asyncio.sleep(3)

    yield

    await MongoDB.close()
    logger.info("Service shut down.")


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(
    title="HTTP Metadata Inventory Service",
    description=(
        "Collects and stores HTTP headers, cookies, and page source "
        "for any given URL. Supports synchronous POST collection and "
        "asynchronous background fetching on GET cache-miss."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)


@app.get("/health", tags=["Health"], summary="Health check")
async def health_check() -> dict:
    """Returns service health status."""
    return {"status": "ok", "service": "metadata-inventory"}
