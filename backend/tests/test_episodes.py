"""Tests for the database-cached TV episodes viewer endpoints and service."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def episodes_client():
    from app.main import app

    mock_tmdb = AsyncMock()
    mock_tmdb.get_details.return_value = {
        "id": 1418,
        "media_type": "tv",
        "title": "The Big Bang Theory",
        "seasons": [
            {"season_number": 0, "name": "Specials", "air_date": None, "episode_count": 0},
            {"season_number": 1, "name": "Season 1", "air_date": "2007-09-24", "episode_count": 17, "poster_path": "/s1.jpg"},
            {"season_number": 2, "name": "Season 2", "air_date": "2008-09-22", "episode_count": 23, "poster_path": "/s2.jpg"},
        ],
    }
    mock_tmdb.get_tv_season.return_value = {
        "tmdb_id": 1418,
        "season_number": 1,
        "name": "Season 1",
        "air_date": "2007-09-24",
        "year": "2007",
        "episode_count": 2,
        "poster_url": "https://image.tmdb.org/t/p/w500/s1.jpg",
        "episodes": [
            {
                "episode_number": 1,
                "season_number": 1,
                "name": "Pilot",
                "overview": "Leonard and Sheldon meet Penny.",
                "air_date": "2007-09-24",
                "runtime": 22,
                "vote_average": 7.8,
                "still_url": "https://image.tmdb.org/t/p/w500/ep1.jpg",
                "guest_stars": [],
            },
            {
                "episode_number": 2,
                "season_number": 1,
                "name": "The Big Bran Hypothesis",
                "overview": "Sheldon cleans Penny's apartment.",
                "air_date": "2007-10-01",
                "runtime": 22,
                "vote_average": 7.7,
                "still_url": None,
                "guest_stars": [],
            },
        ],
    }

    many_guests = [
        {
            "id": 2000 + i,
            "name": f"Guest Actor {i}",
            "character": f"Guest Role {i}",
            "profile_url": f"https://image.tmdb.org/t/p/w185/g{i}.jpg" if i % 2 == 0 else None,
            "order": i,
        }
        for i in range(1, 16)
    ]
    mock_tmdb.get_tv_episode_details.return_value = {
        "tmdb_id": 1418,
        "season_number": 1,
        "episode_number": 1,
        "name": "Pilot",
        "overview": "Leonard and Sheldon meet Penny when she moves in across the hall.",
        "air_date": "2007-09-24",
        "runtime": 22,
        "vote_average": 7.8,
        "still_url": "https://image.tmdb.org/t/p/w780/ep1.jpg",
        "cast": [
            {"id": 1, "name": "Johnny Galecki", "character": "Leonard Hofstadter", "profile_url": None, "order": 0},
            {"id": 2, "name": "Jim Parsons", "character": "Sheldon Cooper", "profile_url": None, "order": 1},
        ],
        "guest_stars": many_guests,
    }

    with TestClient(app) as client:
        repo = getattr(app.state, "watchlist_repo", None)
        if repo and hasattr(repo, "_connection"):
            with repo._connection() as conn:
                conn.execute("DELETE FROM tv_seasons_cache")
                conn.execute("DELETE FROM tv_episodes_cache")
        app.state.tmdb = mock_tmdb
        yield client, mock_tmdb


def test_tv_seasons_cached_in_db(episodes_client):
    client, mock_tmdb = episodes_client

    # First call hits TMDB and stores in SQLite
    r1 = client.get("/api/tv/1418/seasons")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cached"] is False
    assert [s["year"] for s in d1["seasons"]] == ["2007", "2008"]
    assert mock_tmdb.get_details.await_count == 1

    # Second call reads directly from SQLite without hitting TMDB
    r2 = client.get("/api/tv/1418/seasons")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["cached"] is True
    assert [s["year"] for s in d2["seasons"]] == ["2007", "2008"]
    assert mock_tmdb.get_details.await_count == 1


def test_tv_season_episodes_cached_in_db_and_preserves_summary(episodes_client):
    client, mock_tmdb = episodes_client

    # Populate season episodes
    r1 = client.get("/api/tv/1418/seasons/1")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cached"] is False
    assert len(d1["episodes"]) == 2
    assert d1["episodes"][0]["still_url"] == "https://image.tmdb.org/t/p/w500/ep1.jpg"
    assert mock_tmdb.get_tv_season.await_count == 1

    # Calling /seasons again must NOT wipe out cached episodes_json
    client.get("/api/tv/1418/seasons")

    # Second season call must return cached episodes without calling TMDB
    r2 = client.get("/api/tv/1418/seasons/1")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["cached"] is True
    assert len(d2["episodes"]) == 2
    assert mock_tmdb.get_tv_season.await_count == 1


def test_tv_episode_detail_ai_enriched_and_db_cached(episodes_client):
    client, mock_tmdb = episodes_client

    ai_json = (
        '{"summary": "Physicists Leonard and Sheldon welcome their new neighbor Penny.", '
        '"easter_eggs": ["Whiteboard equations match real physics formulas.", "Barenaked Ladies theme debut."], '
        '"expanded_description": "Paragraph one details.\\n\\nParagraph two details."}'
    )
    mock_ai = AsyncMock(
        return_value=SimpleNamespace(provider="gemini", text=ai_json)
    )

    with patch("app.config.ENABLE_AI_CALLS", True), patch("app.config.GEMINI_API_KEY", "test-key"), patch(
        "app.services.episode_service.AiAgentService._call_gemini_api", mock_ai
    ):
        r1 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["ai_enriched"] is True
        assert d1["summary"] == "Physicists Leonard and Sheldon welcome their new neighbor Penny."
        assert len(d1["easter_eggs"]) == 2
        assert "Paragraph two details." in d1["expanded_description"]
        assert len(d1["cast"]) == 2
        # All 15 guest actors are preserved without truncation
        assert len(d1["guest_stars"]) == 15
        assert d1["guest_stars"][-1]["name"] == "Guest Actor 15"
        assert mock_tmdb.get_tv_episode_details.await_count == 1
        assert mock_ai.await_count == 1

        # Second call returns instantaneously from DB without calling TMDB or Gemini
        r2 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["summary"] == d1["summary"]
        assert len(d2["guest_stars"]) == 15
        assert mock_tmdb.get_tv_episode_details.await_count == 1
        assert mock_ai.await_count == 1


def test_tv_episode_detail_graceful_fallback_without_ai_or_bad_json(episodes_client):
    client, mock_tmdb = episodes_client

    # Case 1: AI disabled, Wikipedia unavailable -> metadata-expanded description distinct from summary
    with patch("app.config.ENABLE_AI_CALLS", False), patch("app.config.GEMINI_API_KEY", ""), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info", AsyncMock(return_value=(None, []))
    ):
        r1 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ai_enriched"] is False
        assert "Leonard and Sheldon meet Penny" in d1["summary"]
        assert d1["expanded_description"] != d1["summary"]
        assert "originally aired 2007-09-24" in d1["expanded_description"]
        assert d1["easter_eggs"] == []
        assert len(d1["guest_stars"]) == 15

    # Case 2: AI enabled but returns malformed JSON
    mock_bad_ai = AsyncMock(
        return_value=SimpleNamespace(provider="gemini", text="not valid json at all")
    )
    with patch("app.config.ENABLE_AI_CALLS", True), patch("app.config.GEMINI_API_KEY", "test-key"), patch(
        "app.services.episode_service.AiAgentService._call_gemini_api", mock_bad_ai
    ), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info", AsyncMock(return_value=(None, []))
    ):
        r2 = client.get("/api/tv/1418/seasons/1/episodes/1?force_refresh=true")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["ai_enriched"] is False
        assert "Leonard and Sheldon meet Penny" in d2["summary"]
        assert d2["easter_eggs"] == []


def test_parse_wikipedia_extract_and_wikipedia_caching(episodes_client):
    from app.services.episode_service import _parse_wikipedia_extract

    sample_extract = (
        "Intro text.\n"
        "== Plot ==\n"
        "Leonard and Sheldon visit a high-IQ sperm bank before meeting their new neighbor Penny.\n\n"
        "Sheldon insists on sitting in his specific spot on the couch.\n"
        "== Cultural references ==\n"
        "The episode references Stephen Hawking and features a whiteboard with quantum equations.\n"
        "It also includes a nod to Battlestar Galactica.\n"
        "== Reception ==\n"
        "Critics praised the pilot.\n"
    )
    plot, trivia = _parse_wikipedia_extract(sample_extract)
    assert plot is not None
    assert "high-IQ sperm bank" in plot
    assert "specific spot on the couch" in plot
    assert len(trivia) == 2
    assert "Stephen Hawking" in trivia[0]

    client, mock_tmdb = episodes_client
    wiki_mock = AsyncMock(return_value=(plot, trivia))
    with patch("app.config.ENABLE_AI_CALLS", False), patch("app.config.GEMINI_API_KEY", ""), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info", wiki_mock
    ):
        r1 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert "high-IQ sperm bank" in d1["expanded_description"]
        assert d1["expanded_description"] != d1["summary"]
        assert len(d1["easter_eggs"]) == 2
        assert wiki_mock.await_count == 1

        # Second call returns cached Wikipedia-enriched data from SQLite
        r2 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["expanded_description"] == d1["expanded_description"]
        assert wiki_mock.await_count == 1
