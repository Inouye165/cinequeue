"""Regression tests for detail-view resilience and poster_path propagation."""
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.models import enrich_media_item
from app.services.tmdb import TmdbUpstreamError


@pytest.fixture
def details_app():
    from app.main import app

    tmdb = AsyncMock()
    tmdb.get_details.return_value = {
        "id": 42,
        "media_type": "movie",
        "title": "Resilient Movie",
        "overview": "",
        "poster_url": None,
        "backdrop_url": None,
        "release_date": "2024-01-01",
    }
    tmdb.get_watch_providers.return_value = {
        "link": "https://example.com/watch",
        "categories": {"streaming": [{"name": "Netflix", "logo_url": None}], "free": [], "rent": [], "buy": []},
    }
    tmdb.get_reviews.return_value = [{"author": "A", "content": "Great"}]
    tmdb.get_release_info.return_value = {"theatrical": "2024-01-01", "digital": None}
    tmdb.get_videos.return_value = [{"key": "abc", "name": "Trailer"}]
    original_tmdb = getattr(app.state, "tmdb", None)
    app.state.tmdb = tmdb
    with patch("app.routers.movies.fetch_news", new=AsyncMock(return_value=[])):
        yield app, tmdb
    app.state.tmdb = original_tmdb


def test_details_survive_secondary_tmdb_failures(details_app):
    """A rate-limited reviews/providers call must not turn the whole detail view into a 502."""
    app, tmdb = details_app
    tmdb.get_reviews.side_effect = TmdbUpstreamError(429, "rate limited")
    tmdb.get_watch_providers.side_effect = TmdbUpstreamError(503, "unavailable")

    response = TestClient(app).get("/api/movie/42")

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Resilient Movie"
    assert data["reviews"] == []
    assert data["watch_providers"]["categories"]["streaming"] == []
    assert data["watch_providers"]["is_free_streaming"] is False
    # Sections that succeeded are still returned.
    assert data["release_info"]["theatrical"] == "2024-01-01"
    assert data["trailers"] == [{"key": "abc", "name": "Trailer"}]


def test_details_still_fail_when_core_details_fail(details_app):
    app, tmdb = details_app
    tmdb.get_details.side_effect = TmdbUpstreamError(404, "missing")

    response = TestClient(app).get("/api/movie/42")

    assert response.status_code == 404


def test_enrich_media_item_keeps_raw_poster_path():
    """Agent, quiz and batch-rating flows persist poster_path from enriched TMDB results."""
    enriched = enrich_media_item(
        {"id": 7, "title": "Poster Movie", "poster_path": "/abc123.jpg", "release_date": "2020-01-01"},
        "movie",
    )

    assert enriched["poster_path"] == "/abc123.jpg"
    assert enriched["poster_url"].endswith("/abc123.jpg")


def test_enrich_media_item_handles_missing_poster():
    enriched = enrich_media_item({"id": 8, "name": "No Poster Show"}, "tv")

    assert enriched["poster_path"] is None
    assert enriched["poster_url"] is None
