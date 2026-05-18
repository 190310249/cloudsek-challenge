"""
Pytest test suite for HTTP Metadata Inventory Service.

Covers:
- Unit tests: URL validation, model behaviour, service layer logic
- Integration tests: POST and GET endpoints with mocked MongoDB and HTTP
- Background worker: scheduling and execution

All MongoDB and external HTTP calls are mocked — no live services required.
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import status
from httpx import AsyncClient, ASGITransport

# ---------------------------------------------------------------------------
# App import (deferred to avoid import-time side effects in CI)
# ---------------------------------------------------------------------------

from app.main import app
from app.db.mongo import MetadataDocument, URLInput
from app.core.config import get_settings


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SAMPLE_DOC = MetadataDocument(
    url="https://example.com",
    headers={"content-type": "text/html", "server": "nginx"},
    cookies={"session": "abc123"},
    page_source="<html><body>Hello</body></html>",
    status_code=200,
    collected_at=datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
    fetch_error=None,
)


@pytest_asyncio.fixture
async def client():
    """Async test client with mocked MongoDB startup."""
    with (
        patch("app.main.MongoDB.connect", new_callable=AsyncMock),
        patch("app.main.MongoDB.close", new_callable=AsyncMock),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac


# ---------------------------------------------------------------------------
# Unit tests: URL validation
# ---------------------------------------------------------------------------

class TestURLValidation:
    def test_valid_https_url(self):
        payload = URLInput(url="https://example.com")
        assert payload.url == "https://example.com"

    def test_valid_http_url(self):
        payload = URLInput(url="http://example.com")
        assert payload.url == "http://example.com"

    def test_strips_whitespace(self):
        payload = URLInput(url="  https://example.com  ")
        assert payload.url == "https://example.com"

    def test_rejects_missing_scheme(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            URLInput(url="example.com")

    def test_rejects_ftp_scheme(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            URLInput(url="ftp://example.com")

    def test_rejects_empty_string(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            URLInput(url="")


# ---------------------------------------------------------------------------
# Unit tests: MetadataDocument model
# ---------------------------------------------------------------------------

class TestMetadataDocument:
    def test_creates_from_valid_data(self):
        doc = SAMPLE_DOC
        assert doc.url == "https://example.com"
        assert doc.status_code == 200
        assert doc.fetch_error is None

    def test_fetch_error_field_optional(self):
        doc = MetadataDocument(
            url="https://broken.com",
            headers={},
            cookies={},
            page_source="",
            status_code=0,
            collected_at=datetime.now(tz=timezone.utc),
            fetch_error="Connection refused",
        )
        assert doc.fetch_error == "Connection refused"

    def test_serialises_to_dict(self):
        data = SAMPLE_DOC.model_dump()
        assert data["url"] == "https://example.com"
        assert "headers" in data
        assert "page_source" in data


# ---------------------------------------------------------------------------
# Integration tests: POST /metadata/
# ---------------------------------------------------------------------------

class TestPostEndpoint:
    @pytest.mark.asyncio
    async def test_post_returns_201_with_metadata(self, client):
        with (
            patch(
                "app.api.routes.collect_and_store",
                new_callable=AsyncMock,
                return_value=SAMPLE_DOC,
            ),
        ):
            resp = await client.post(
                "/metadata/", json={"url": "https://example.com"}
            )
        assert resp.status_code == status.HTTP_201_CREATED
        body = resp.json()
        assert body["url"] == "https://example.com"
        assert body["status_code"] == 200
        assert "headers" in body
        assert "page_source" in body

    @pytest.mark.asyncio
    async def test_post_returns_422_for_invalid_url(self, client):
        resp = await client.post("/metadata/", json={"url": "not-a-url"})
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.asyncio
    async def test_post_returns_422_for_missing_url(self, client):
        resp = await client.post("/metadata/", json={})
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.asyncio
    async def test_post_stores_fetch_error_on_timeout(self, client):
        error_doc = MetadataDocument(
            url="https://slow.example.com",
            headers={},
            cookies={},
            page_source="",
            status_code=0,
            collected_at=datetime.now(tz=timezone.utc),
            fetch_error="Request timed out after 15s",
        )
        with patch(
            "app.api.routes.collect_and_store",
            new_callable=AsyncMock,
            return_value=error_doc,
        ):
            resp = await client.post(
                "/metadata/", json={"url": "https://slow.example.com"}
            )
        assert resp.status_code == status.HTTP_201_CREATED
        assert "timed out" in resp.json()["fetch_error"]


# ---------------------------------------------------------------------------
# Integration tests: GET /metadata/
# ---------------------------------------------------------------------------

class TestGetEndpoint:
    @pytest.mark.asyncio
    async def test_get_returns_200_when_record_exists(self, client):
        with patch(
            "app.api.routes.get_metadata",
            new_callable=AsyncMock,
            return_value=SAMPLE_DOC,
        ):
            resp = await client.get(
                "/metadata/", params={"url": "https://example.com"}
            )
        assert resp.status_code == status.HTTP_200_OK
        body = resp.json()
        assert body["url"] == "https://example.com"
        assert body["status_code"] == 200

    @pytest.mark.asyncio
    async def test_get_returns_202_on_cache_miss(self, client):
        with (
            patch(
                "app.api.routes.get_metadata",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch("app.api.routes.trigger_background_collection") as mock_trigger,
        ):
            resp = await client.get(
                "/metadata/", params={"url": "https://new.example.com"}
            )
        assert resp.status_code == status.HTTP_202_ACCEPTED
        body = resp.json()
        assert body["status"] == "accepted"
        assert "scheduled" in body["message"].lower()
        mock_trigger.assert_called_once_with("https://new.example.com")

    @pytest.mark.asyncio
    async def test_get_returns_400_for_empty_url(self, client):
        resp = await client.get("/metadata/", params={"url": ""})
        assert resp.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.asyncio
    async def test_get_returns_422_for_invalid_scheme(self, client):
        resp = await client.get(
            "/metadata/", params={"url": "ftp://example.com"}
        )
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.asyncio
    async def test_get_does_not_trigger_worker_when_record_found(self, client):
        with (
            patch(
                "app.api.routes.get_metadata",
                new_callable=AsyncMock,
                return_value=SAMPLE_DOC,
            ),
            patch(
                "app.api.routes.trigger_background_collection"
            ) as mock_trigger,
        ):
            await client.get(
                "/metadata/", params={"url": "https://example.com"}
            )
        mock_trigger.assert_not_called()


# ---------------------------------------------------------------------------
# Integration tests: Health endpoint
# ---------------------------------------------------------------------------

class TestHealthEndpoint:
    @pytest.mark.asyncio
    async def test_health_returns_ok(self, client):
        resp = await client.get("/health")
        assert resp.status_code == status.HTTP_200_OK
        assert resp.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Unit tests: Service layer
# ---------------------------------------------------------------------------

class TestMetadataService:
    @pytest.mark.asyncio
    async def test_get_metadata_returns_none_when_not_found(self):
        mock_collection = AsyncMock()
        mock_collection.find_one = AsyncMock(return_value=None)
        with patch("app.services.metadata.MongoDB.get_collection", return_value=mock_collection):
            from app.services.metadata import get_metadata
            result = await get_metadata("https://notfound.com")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_metadata_returns_doc_when_found(self):
        raw = SAMPLE_DOC.model_dump()
        raw["_id"] = "mongo_id_123"
        mock_collection = AsyncMock()
        mock_collection.find_one = AsyncMock(return_value=raw)
        with patch("app.services.metadata.MongoDB.get_collection", return_value=mock_collection):
            from app.services.metadata import get_metadata
            result = await get_metadata("https://example.com")
        assert result is not None
        assert result.url == "https://example.com"
        assert result.status_code == 200

    @pytest.mark.asyncio
    async def test_collect_and_store_upserts_document(self):
        mock_collection = AsyncMock()
        mock_collection.replace_one = AsyncMock()

        import httpx
        mock_response = MagicMock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "text/html"}
        mock_response.cookies = {}
        mock_response.text = "<html>test</html>"

        with (
            patch("app.services.metadata.MongoDB.get_collection", return_value=mock_collection),
            patch("app.services.metadata.httpx.AsyncClient") as mock_client_cls,
        ):
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            from app.services.metadata import collect_and_store
            doc = await collect_and_store("https://example.com")

        assert doc.url == "https://example.com"
        assert doc.status_code == 200
        mock_collection.replace_one.assert_called_once()

    @pytest.mark.asyncio
    async def test_collect_and_store_handles_timeout(self):
        mock_collection = AsyncMock()
        mock_collection.replace_one = AsyncMock()

        import httpx
        with (
            patch("app.services.metadata.MongoDB.get_collection", return_value=mock_collection),
            patch("app.services.metadata.httpx.AsyncClient") as mock_client_cls,
        ):
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(
                side_effect=httpx.TimeoutException("timed out")
            )
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            from app.services.metadata import collect_and_store
            doc = await collect_and_store("https://slow.example.com")

        assert doc.fetch_error is not None
        assert "timed out" in doc.fetch_error.lower()
        mock_collection.replace_one.assert_called_once()


# ---------------------------------------------------------------------------
# Unit tests: Background worker
# ---------------------------------------------------------------------------

class TestBackgroundWorker:
    @pytest.mark.asyncio
    async def test_fetch_and_store_success(self):
        mock_collection = AsyncMock()
        mock_collection.update_one = AsyncMock()
        mock_collection.replace_one = AsyncMock()

        import httpx
        mock_response = MagicMock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.headers = {"x-custom": "value"}
        mock_response.cookies = {}
        mock_response.text = "<html>worker</html>"

        with (
            patch("app.workers.collector.MongoDB.get_collection", return_value=mock_collection),
            patch("app.workers.collector.httpx.AsyncClient") as mock_client_cls,
        ):
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            from app.workers.collector import fetch_and_store
            await fetch_and_store("https://example.com")

        mock_collection.replace_one.assert_called_once()
        call_args = mock_collection.replace_one.call_args
        stored_doc = call_args[0][1]
        assert stored_doc["url"] == "https://example.com"
        assert stored_doc["status_code"] == 200

    @pytest.mark.asyncio
    async def test_fetch_and_store_handles_network_error(self):
        mock_collection = AsyncMock()
        mock_collection.update_one = AsyncMock()
        mock_collection.replace_one = AsyncMock()

        import httpx
        with (
            patch("app.workers.collector.MongoDB.get_collection", return_value=mock_collection),
            patch("app.workers.collector.httpx.AsyncClient") as mock_client_cls,
        ):
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(
                side_effect=httpx.RequestError("connection refused")
            )
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            from app.workers.collector import fetch_and_store
            # Should NOT raise — errors are stored, not propagated
            await fetch_and_store("https://unreachable.com")

        mock_collection.replace_one.assert_called_once()
        stored_doc = mock_collection.replace_one.call_args[0][1]
        assert stored_doc["fetch_error"] is not None
