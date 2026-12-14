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
        "directors": ["James Burrows"],
        "writers": ["Chuck Lorre", "Bill Prady"],
    }

    with TestClient(app) as client:
        repo = getattr(app.state, "watchlist_repo", None)
        if repo and hasattr(repo, "_connection"):
            with repo._connection() as conn:
                conn.execute("DELETE FROM tv_seasons_cache")
                conn.execute("DELETE FROM tv_episodes_cache")
                conn.execute("DELETE FROM user_spoiler_preferences")
                conn.execute("DELETE FROM tv_series_progress")
                conn.execute("DELETE FROM tv_episode_progress")
                conn.execute("DELETE FROM tv_progress_receipts")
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

    # Populate season episodes: by default, unwatched episode artwork/titles are redacted
    r1 = client.get("/api/tv/1418/seasons/1")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cached"] is False
    assert len(d1["episodes"]) == 2
    assert d1["episodes"][0]["still_url"] is None
    assert d1["episodes"][0]["name"] == "Episode 1"
    assert d1["episodes"][0]["spoiler_protected"] is True
    assert mock_tmdb.get_tv_season.await_count == 1

    # Calling /seasons again must NOT wipe out cached episodes_json
    client.get("/api/tv/1418/seasons")

    # Mark Episode 1 watched -> still_url and title unlock while Episode 2 remains protected
    w_res = client.put(
        "/api/tv/1418/progress/episode",
        json={"season_number": 1, "episode_number": 1, "status": "watched"},
    )
    assert w_res.status_code == 200

    # Second season call must return cached episodes without calling TMDB
    r2 = client.get("/api/tv/1418/seasons/1")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["cached"] is True
    assert len(d2["episodes"]) == 2
    assert d2["episodes"][0]["still_url"] == "https://image.tmdb.org/t/p/w500/ep1.jpg"
    assert d2["episodes"][0]["name"] == "Pilot"
    assert d2["episodes"][1]["still_url"] is None
    assert d2["episodes"][1]["name"] == "Episode 2"
    assert mock_tmdb.get_tv_season.await_count == 1


def test_tv_episode_detail_ai_enriched_and_db_cached(episodes_client):
    client, mock_tmdb = episodes_client

    ai_json = (
        '{"summary": "Physicists Leonard and Sheldon welcome their new neighbor Penny.", '
        '"spoiler_recap": "Full spoiler paragraph one.\\n\\nFull spoiler paragraph two.", '
        '"funny_lines": ["Sheldon: That is my spot.", "Leonard: Our babies will be smart and beautiful."], '
        '"future_references": ["The spot on the couch becomes a recurring rule throughout the series."], '
        '"contradictions": ["Sheldon visits a sperm bank, contradicting his later germophobia and lack of interest in sex."], '
        '"easter_eggs": ["Whiteboard equations match real physics formulas.", "Barenaked Ladies theme debut."], '
        '"production_notes": "Reworked from an unaired 2006 pilot."}'
    )
    mock_ai = AsyncMock(
        return_value=SimpleNamespace(provider="gemini", text=ai_json)
    )
    empty_wiki = {"plot": None, "easter_eggs": [], "contradictions": [], "production_notes": ""}

    with patch("app.config.ENABLE_AI_CALLS", True), patch("app.config.GEMINI_API_KEY", "test-key"), patch(
        "app.services.episode_service.AiAgentService._call_gemini_api", mock_ai
    ), patch("app.services.episode_service._fetch_wikipedia_episode_info", AsyncMock(return_value=empty_wiki)):
        # Default unwatched call without reveal=true returns protected shell and avoids Gemini AI cost
        r_prot = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r_prot.status_code == 200
        d_prot = r_prot.json()
        assert d_prot["spoiler_protected"] is True
        assert d_prot["can_reveal"] is True
        assert d_prot["still_url"] is None
        assert d_prot["summary"] == ""
        assert mock_ai.await_count == 0

        # Explicit reveal=true fetches, enriches via Gemini, caches, and suppresses future_references/contradictions while series incomplete
        r1 = client.get("/api/tv/1418/seasons/1/episodes/1?reveal=true")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["ai_enriched"] is True
        assert d1["enrichment_version"] == 2
        assert d1["summary"] == "Physicists Leonard and Sheldon welcome their new neighbor Penny."
        assert "Full spoiler paragraph two." in d1["expanded_description"]
        assert len(d1["funny_lines"]) == 2
        assert d1["future_references"] == []
        assert d1["contradictions"] == []
        assert d1["future_ai_suppressed"] is True
        assert len(d1["easter_eggs"]) == 2
        assert "James Burrows" in d1["production_notes"]
        assert "Reworked from an unaired 2006 pilot." in d1["production_notes"]
        assert len(d1["cast"]) == 2
        # All 15 guest actors are preserved without truncation
        assert len(d1["guest_stars"]) == 15
        assert d1["guest_stars"][-1]["name"] == "Guest Actor 15"
        assert mock_tmdb.get_tv_episode_details.await_count == 2
        assert mock_ai.await_count == 1

        # Second revealed call returns instantaneously from DB without calling TMDB or Gemini
        r2 = client.get("/api/tv/1418/seasons/1/episodes/1?reveal=true")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["summary"] == d1["summary"]
        assert d2["funny_lines"] == d1["funny_lines"]
        assert d2["future_references"] == []
        assert d2["contradictions"] == []
        assert len(d2["guest_stars"]) == 15
        assert mock_tmdb.get_tv_episode_details.await_count == 2
        assert mock_ai.await_count == 1

        # Turning off spoiler protection for this series unlocks future_references & contradictions
        client.patch("/api/tv/1418/progress/settings", json={"spoiler_override": "off"})
        r3 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["cached"] is True
        assert len(d3["future_references"]) == 1
        assert len(d3["contradictions"]) == 1


def test_tv_episode_detail_graceful_fallback_without_ai_or_bad_json(episodes_client):
    client, mock_tmdb = episodes_client
    empty_wiki = {"plot": None, "easter_eggs": [], "contradictions": [], "production_notes": ""}

    # Case 1: AI disabled, Wikipedia unavailable -> empty expanded_description (not duplicate) + credits in production_notes
    with patch("app.config.ENABLE_AI_CALLS", False), patch("app.config.GEMINI_API_KEY", ""), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info", AsyncMock(return_value=empty_wiki)
    ):
        r1 = client.get("/api/tv/1418/seasons/1/episodes/1?reveal=true")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ai_enriched"] is False
        assert "Leonard and Sheldon meet Penny" in d1["summary"]
        assert d1["expanded_description"] == ""
        assert "Directed by James Burrows" in d1["production_notes"]
        assert d1["easter_eggs"] == []
        assert len(d1["guest_stars"]) == 15

    # Case 2: AI enabled but returns malformed JSON
    mock_bad_ai = AsyncMock(
        return_value=SimpleNamespace(provider="gemini", text="not valid json at all")
    )
    with patch("app.config.ENABLE_AI_CALLS", True), patch("app.config.GEMINI_API_KEY", "test-key"), patch(
        "app.services.episode_service.AiAgentService._call_gemini_api", mock_bad_ai
    ), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info", AsyncMock(return_value=empty_wiki)
    ):
        r2 = client.get("/api/tv/1418/seasons/1/episodes/1?force_refresh=true&reveal=true")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["ai_enriched"] is False
        assert "Leonard and Sheldon meet Penny" in d2["summary"]
        assert d2["easter_eggs"] == []


def test_parse_wikipedia_extract_and_auto_upgrade_from_v1(episodes_client):
    from app.main import app
    from app.services.episode_service import _parse_wikipedia_extract

    sample_extract = (
        "The Big Bang Theory pilot intro.\n"
        "== Plot ==\n"
        "Leonard and Sheldon visit a high-IQ sperm bank before meeting their new neighbor Penny.\n\n"
        "Sheldon insists on sitting in his specific spot on the couch.\n"
        "== Unaired pilot ==\n"
        "An earlier unaired pilot featured Amanda Walsh as Katie before Kaley Cuoco was cast.\n"
        "== Cultural references ==\n"
        "The episode references Stephen Hawking and features a whiteboard with quantum equations.\n"
        "== Continuity ==\n"
        "Sheldon's visit to the high-IQ sperm bank contradicts his later aversion to intimacy.\n"
        "== References ==\n"
        "Citation 1 should be ignored completely.\n"
    )
    parsed = _parse_wikipedia_extract(sample_extract)
    assert parsed["plot"] is not None
    assert "high-IQ sperm bank" in parsed["plot"]
    assert "specific spot on the couch" in parsed["plot"]
    assert any("Stephen Hawking" in item for item in parsed["easter_eggs"])
    assert not any("Citation 1" in item for item in parsed["easter_eggs"])
    assert len(parsed["contradictions"]) == 1

    # Seed a legacy v1 row in SQLite and verify it automatically upgrades to v2 on next read
    repo = app.state.watchlist_repo
    repo.save_tv_episode_detail(
        1418,
        1,
        1,
        {
            "name": "Pilot",
            "summary": "Legacy summary",
            "expanded_description": "Legacy summary",
            "easter_eggs": [],
            "cast": [],
            "guest_stars": [],
            "enrichment_version": 1,
            "ai_enriched": False,
        },
    )

    client, mock_tmdb = episodes_client
    client.patch("/api/tv/1418/progress/settings", json={"spoiler_override": "off"})
    wiki_mock = AsyncMock(return_value=parsed)
    with patch("app.config.ENABLE_AI_CALLS", False), patch("app.config.GEMINI_API_KEY", ""), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info", wiki_mock
    ):
        r1 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["enrichment_version"] == 2
        assert "high-IQ sperm bank" in d1["expanded_description"]
        assert d1["expanded_description"] != d1["summary"]
        assert len(d1["contradictions"]) == 1
        assert wiki_mock.await_count == 1

        # Subsequent read comes directly from SQLite cache without hitting Wikipedia or TMDB
        r2 = client.get("/api/tv/1418/seasons/1/episodes/1")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["expanded_description"] == d1["expanded_description"]
        assert wiki_mock.await_count == 1
