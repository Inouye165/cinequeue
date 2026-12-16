"""Comprehensive regression tests for TV episode tracking and automatic spoiler protection."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from app.auth import CurrentUser, get_current_user
from app.sqlite_repo import SqliteWatchlistRepository


AURELIA_ID = 99001
MOVIE_ID = 550


def _build_aurelia_tmdb(today_str: str, future_str: str, include_s5_ep9: bool = False):
    """Build synthetic 'Chronicles of Aurelia' TMDB mock with Captain Mara Vance in S01E01 and S05E08."""
    s1_eps = [
        {
            "episode_number": 1,
            "season_number": 1,
            "name": "The Iron Gate",
            "overview": "Captain Mara Vance arrives at the border outpost.",
            "air_date": "2020-01-10",
            "runtime": 48,
            "vote_average": 8.4,
            "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s1e1.jpg",
            "guest_stars": [
                {"id": 7001, "name": "Elena Rostova", "character": "Captain Mara Vance", "profile_url": "https://image.tmdb.org/t/p/w185/mara.jpg"}
            ],
        },
        {
            "episode_number": 2,
            "season_number": 1,
            "name": "Ashes of Old Aurelia",
            "overview": "The council fractures after a secret betrayal.",
            "air_date": "2020-01-17",
            "runtime": 45,
            "vote_average": 8.1,
            "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s1e2.jpg",
            "guest_stars": [],
        },
        {
            "episode_number": 3,
            "season_number": 1,
            "name": "Winter Crossing",
            "overview": "A deadly ambush leaves the citadel burning.",
            "air_date": "2020-01-24",
            "runtime": 47,
            "vote_average": 8.6,
            "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s1e3.jpg",
            "guest_stars": [],
        },
    ]
    s5_eps = [
        {
            "episode_number": 7,
            "season_number": 5,
            "name": "The Empty Throne",
            "overview": "The survivors march toward the capital.",
            "air_date": today_str,
            "runtime": 52,
            "vote_average": 8.9,
            "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s5e7.jpg",
            "guest_stars": [],
        },
        {
            "episode_number": 8,
            "season_number": 5,
            "name": "Return of the Commander",
            "overview": "Captain Mara Vance returns alive to reclaim Aurelia.",
            "air_date": today_str,
            "runtime": 58,
            "vote_average": 9.3,
            "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s5e8_mara_returns.jpg",
            "guest_stars": [
                {"id": 7001, "name": "Elena Rostova", "character": "Captain Mara Vance", "profile_url": "https://image.tmdb.org/t/p/w185/mara_s5.jpg"}
            ],
        },
    ]
    if include_s5_ep9:
        s5_eps.append(
            {
                "episode_number": 9,
                "season_number": 5,
                "name": "Dawn of the Crown",
                "overview": "A brand new episode just released.",
                "air_date": today_str,
                "runtime": 55,
                "vote_average": 9.1,
                "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s5e9.jpg",
                "guest_stars": [],
            }
        )
    else:
        s5_eps.append(
            {
                "episode_number": 9,
                "season_number": 5,
                "name": "Unreleased Finale",
                "overview": "Secret finale plot twist.",
                "air_date": future_str,
                "runtime": 60,
                "vote_average": None,
                "still_url": "https://image.tmdb.org/t/p/w500/aurelia_s5e9_future.jpg",
                "guest_stars": [],
            }
        )

    specials_eps = [
        {
            "episode_number": 1,
            "season_number": 0,
            "name": "Behind the Gates Special",
            "overview": "Cast interviews from Season 5.",
            "air_date": "2020-02-01",
            "runtime": 30,
            "vote_average": 7.5,
            "still_url": "https://image.tmdb.org/t/p/w500/aurelia_special1.jpg",
            "guest_stars": [],
        }
    ]

    mock_tmdb = AsyncMock()
    mock_tmdb.state_flags = {"ended": False, "include_s5_ep9": include_s5_ep9}

    async def get_details(media_type, tmdb_id):
        if media_type == "movie":
            return {
                "id": tmdb_id,
                "media_type": "movie",
                "title": "Fight Club",
                "overview": "An insomniac office worker.",
                "poster_url": "https://image.tmdb.org/t/p/w342/fight_club.jpg",
                "poster_path": "/fight_club.jpg",
                "backdrop_url": "https://image.tmdb.org/t/p/w1280/fight_club_bg.jpg",
                "release_date": "1999-10-15",
                "vote_average": 8.4,
                "genres": ["Drama"],
                "tagline": "Mischief. Mayhem. Soap.",
            }
        return {
            "id": AURELIA_ID,
            "media_type": "tv",
            "title": "Chronicles of Aurelia",
            "overview": "After Captain Mara Vance survives the Season 4 massacre, she returns in Season 5.",
            "tagline": "Captain Mara Vance rises again in Season 5.",
            "poster_url": "https://image.tmdb.org/t/p/w342/aurelia_s5_poster.jpg",
            "poster_path": "/aurelia_s5_poster.jpg",
            "backdrop_url": "https://image.tmdb.org/t/p/w1280/aurelia_s5_backdrop.jpg",
            "release_date": "2020-01-10",
            "status": "Ended" if mock_tmdb.state_flags["ended"] else "Returning Series",
            "number_of_seasons": 2,
            "number_of_episodes": 6,
            "genres": ["Drama", "Fantasy"],
            "seasons": [
                {"season_number": 0, "name": "Specials", "air_date": "2020-02-01", "episode_count": 1},
                {"season_number": 1, "name": "Season 1", "air_date": "2020-01-10", "episode_count": 3, "poster_path": "/s1.jpg"},
                {"season_number": 5, "name": "Season 5", "air_date": today_str, "episode_count": 3, "poster_path": "/s5_mara.jpg"},
            ],
            "next_episode_to_air": {
                "season_number": 5,
                "episode_number": 9,
                "name": "Dawn of the Crown" if mock_tmdb.state_flags["include_s5_ep9"] else "Unreleased Finale",
                "air_date": today_str if mock_tmdb.state_flags["include_s5_ep9"] else future_str,
            },
        }

    async def get_tv_season(tmdb_id, season_number):
        if season_number == 1:
            return {
                "tmdb_id": AURELIA_ID,
                "season_number": 1,
                "name": "Season 1",
                "air_date": "2020-01-10",
                "year": "2020",
                "episode_count": len(s1_eps),
                "poster_url": "https://image.tmdb.org/t/p/w500/s1.jpg",
                "episodes": s1_eps,
            }
        if season_number == 5:
            eps = list(s5_eps)
            if mock_tmdb.state_flags["include_s5_ep9"]:
                eps[-1] = {**eps[-1], "name": "Dawn of the Crown", "air_date": today_str}
            return {
                "tmdb_id": AURELIA_ID,
                "season_number": 5,
                "name": "Season 5",
                "air_date": today_str,
                "year": today_str[:4],
                "episode_count": len(eps),
                "poster_url": "https://image.tmdb.org/t/p/w500/s5_mara.jpg",
                "episodes": eps,
            }
        return {
            "tmdb_id": AURELIA_ID,
            "season_number": 0,
            "name": "Specials",
            "air_date": "2020-02-01",
            "year": "2020",
            "episode_count": len(specials_eps),
            "poster_url": "https://image.tmdb.org/t/p/w500/specials.jpg",
            "episodes": specials_eps,
        }

    async def get_tv_episode_details(tmdb_id, season_number, episode_number):
        source = s1_eps if season_number == 1 else (s5_eps if season_number == 5 else specials_eps)
        ep = next((e for e in source if e["episode_number"] == episode_number), source[0])
        return {
            "tmdb_id": AURELIA_ID,
            "season_number": season_number,
            "episode_number": episode_number,
            "name": ep["name"],
            "overview": ep["overview"],
            "air_date": ep["air_date"],
            "runtime": ep["runtime"],
            "vote_average": ep["vote_average"],
            "still_url": ep["still_url"],
            "cast": [{"id": 7001, "name": "Elena Rostova", "character": "Captain Mara Vance", "profile_url": None}],
            "guest_stars": ep["guest_stars"],
            "directors": ["A. Director"],
            "writers": ["B. Writer"],
        }

    mock_tmdb.get_details.side_effect = get_details
    mock_tmdb.get_tv_season.side_effect = get_tv_season
    mock_tmdb.get_tv_episode_details.side_effect = get_tv_episode_details
    mock_tmdb.get_watch_providers.return_value = {"categories": {}}
    mock_tmdb.get_reviews.return_value = [
        {"author": "Reviewer", "rating": 9, "content": "Loved when Captain Mara Vance returned in Season 5!"}
    ]
    mock_tmdb.get_release_info.return_value = {
        "next_episode": {"season_number": 5, "episode_number": 9, "name": "Unreleased Finale", "air_date": future_str}
    }
    mock_tmdb.get_videos.return_value = [{"key": "dQw4w9WgXcQ", "name": "Season 5 Mara Vance Return Trailer"}]
    mock_tmdb.get_next_season = MagicMock(return_value={"season_number": 5, "name": "Season 5", "air_date": today_str})
    mock_tmdb.get_season_cast_changes.return_value = {
        "prev_season": 4,
        "next_season": 5,
        "returning_with_new_actors": [{"character": "Captain Mara Vance", "old_actor": "Elena Rostova", "new_actor": "New Actor"}],
        "written_out": [{"character": "King Alden", "actor": "Actor X"}],
    }
    mock_tmdb.search.return_value = [
        {
            "id": AURELIA_ID,
            "media_type": "tv",
            "title": "Chronicles of Aurelia",
            "overview": "Captain Mara Vance returns in Season 5.",
            "poster_url": "https://image.tmdb.org/t/p/w342/aurelia_s5_poster.jpg",
            "poster_path": "/aurelia_s5_poster.jpg",
            "backdrop_url": "https://image.tmdb.org/t/p/w780/aurelia_s5_backdrop.jpg",
            "release_date": "2020-01-10",
            "next_episode_to_air": {"season_number": 5, "episode_number": 8, "name": "Return of the Commander"},
        }
    ]
    mock_tmdb.trending.side_effect = mock_tmdb.search
    mock_tmdb.on_air_tv.side_effect = mock_tmdb.search
    mock_tmdb.get_recommendations.return_value = [
        {
            "id": AURELIA_ID,
            "media_type": "tv",
            "title": "Chronicles of Aurelia",
            "overview": "Captain Mara Vance survives the ambush and returns in Season 5.",
        }
    ]
    return mock_tmdb


@pytest.fixture
def tv_env(tmp_path, monkeypatch):
    from app.main import app

    monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "test_tv_progress.db")
    monkeypatch.setattr("app.config.AUTH_ENABLED", False)

    today_str = date.today().isoformat()
    future_str = (date.today() + timedelta(days=30)).isoformat()
    mock_tmdb = _build_aurelia_tmdb(today_str, future_str)

    active_user = {"uid": "user_alpha", "email": "alpha@example.com"}

    def override_user():
        return CurrentUser(uid=active_user["uid"], email=active_user["email"], display_name=active_user["uid"])

    app.dependency_overrides[get_current_user] = override_user
    try:
        with patch("app.services.tmdb.fetch_news", AsyncMock(return_value=[{"title": "Captain Mara Vance shock return in S05!", "url": "https://news.example.com/1"}])):
            with TestClient(app) as client:
                app.state.tmdb = mock_tmdb
                yield SimpleNamespace(
                    client=client,
                    app=app,
                    repo=app.state.watchlist_repo,
                    tmdb=mock_tmdb,
                    active_user=active_user,
                    db_path=tmp_path / "test_tv_progress.db",
                    today_str=today_str,
                    future_str=future_str,
                )
    finally:
        app.dependency_overrides.clear()


def test_default_spoiler_protection_and_captain_mara_vance_fixture(tv_env):
    c = tv_env.client

    # 1. New users receive spoiler protection by default
    prefs = c.get("/api/spoiler-preferences").json()
    assert prefs["enabled"] is True
    assert prefs["hide_unwatched_images"] is True
    assert prefs["hide_unwatched_titles"] is True
    assert prefs["hide_future_summaries"] is True
    assert prefs["hide_future_season_artwork"] is True
    assert prefs["hide_future_cast"] is True
    assert prefs["protect_ai_content"] is True

    # 2. Unknown progress remains protected across search, details, seasons, and episode endpoints
    search_items = c.get("/api/search?q=Aurelia").json()
    assert len(search_items) == 1
    tv_item = search_items[0]
    assert tv_item["poster_url"] == "https://image.tmdb.org/t/p/w342/aurelia_s5_poster.jpg"
    assert tv_item["backdrop_url"] is None
    assert tv_item["overview"] == ""
    assert tv_item["artwork_protected"] is True
    assert "Mara Vance" not in json.dumps(tv_item)

    details = c.get(f"/api/tv/{AURELIA_ID}").json()
    assert details["poster_url"] == "https://image.tmdb.org/t/p/w342/s1.jpg"
    assert details["backdrop_url"] is None
    assert details["overview"] == ""
    assert details["tagline"] == ""
    assert details["cast_changes"] is None
    assert details["cast_changes_protected"] is True
    assert details["trailers"] == []
    assert details["reviews"] == []
    assert details["news"] == []
    assert "Mara Vance" not in json.dumps(details)
    assert "Unreleased Finale" not in json.dumps(details)

    # Season 5 episodes hide Mara Vance's return title, still, guest star, and overview
    s5 = c.get(f"/api/tv/{AURELIA_ID}/seasons/5").json()
    assert s5["poster_url"] is None
    for ep in s5["episodes"]:
        assert ep["still_url"] is None
        assert ep["name"] == f"Episode {ep['episode_number']}"
        assert ep["overview"] == ""
        assert ep["guest_stars"] == []
    assert "Mara Vance" not in json.dumps(s5)

    # 35. Movie functionality remains completely unchanged
    movie_det = c.get(f"/api/movie/{MOVIE_ID}").json()
    assert movie_det["title"] == "Fight Club"
    assert movie_det["poster_url"] == "https://image.tmdb.org/t/p/w342/fight_club.jpg"
    assert movie_det["overview"] == "An insomniac office worker."


def test_progress_lifecycle_init_advance_season_completion_and_undo(tv_env):
    c = tv_env.client

    # 3. Start from Episode 1
    init_beg = c.post(f"/api/tv/{AURELIA_ID}/progress/initialize", json={"mode": "beginning"}).json()["progress"]
    assert init_beg["tracking_initialized"] is True
    assert init_beg["next_episode"]["season_number"] == 1
    assert init_beg["next_episode"]["episode_number"] == 1
    assert init_beg["overall_progress"]["watched_episodes"] == 0

    # 5. Mark watched advances exactly one episode (S1E1 -> S1E2)
    step1 = c.put(
        f"/api/tv/{AURELIA_ID}/progress/episode",
        json={"season_number": 1, "episode_number": 1, "status": "watched", "idempotency_key": "k-1"},
    ).json()
    assert step1["progress"]["next_episode"]["season_number"] == 1
    assert step1["progress"]["next_episode"]["episode_number"] == 2
    assert step1["progress"]["overall_progress"]["watched_episodes"] == 1

    # 20. Idempotent retry with same idempotency_key does not double-advance
    step1_dup = c.put(
        f"/api/tv/{AURELIA_ID}/progress/episode",
        json={"season_number": 1, "episode_number": 1, "status": "watched", "idempotency_key": "k-1"},
    ).json()
    assert step1_dup["progress"]["overall_progress"]["watched_episodes"] == 1
    assert step1_dup["progress"]["next_episode"]["episode_number"] == 2

    # 11. Undo restores previous progress
    undone = c.post(
        f"/api/tv/{AURELIA_ID}/progress/undo",
        json={"previous_state": step1["previous_state"]},
    ).json()["progress"]
    assert undone["overall_progress"]["watched_episodes"] == 0
    assert undone["next_episode"]["season_number"] == 1
    assert undone["next_episode"]["episode_number"] == 1

    # 4. Initialize midway (through S1E2 -> next is S1E3)
    mid = c.post(
        f"/api/tv/{AURELIA_ID}/progress/initialize",
        json={"mode": "midway", "season_number": 1, "episode_number": 2},
    ).json()["progress"]
    assert mid["overall_progress"]["watched_episodes"] == 2
    assert mid["next_episode"]["season_number"] == 1
    assert mid["next_episode"]["episode_number"] == 3

    # 6. Season completion advances cleanly from S1E3 to S5E7
    s1_done = c.put(
        f"/api/tv/{AURELIA_ID}/progress/episode",
        json={"season_number": 1, "episode_number": 3, "status": "watched"},
    ).json()["progress"]
    assert s1_done["season_progress"][0]["completed"] is True
    assert s1_done["next_episode"]["season_number"] == 5
    assert s1_done["next_episode"]["episode_number"] == 7

    # 10. Unreleased episodes cannot be marked watched (S5E9 is in future)
    bad_unreleased = c.put(
        f"/api/tv/{AURELIA_ID}/progress/episode",
        json={"season_number": 5, "episode_number": 9, "status": "watched"},
    )
    assert bad_unreleased.status_code == 400

    # 8. "I've watched everything" marks only released episodes and yields caught_up for returning series
    all_rel = c.post(f"/api/tv/{AURELIA_ID}/progress/initialize", json={"mode": "completed"}).json()["progress"]
    assert all_rel["overall_progress"]["watched_episodes"] == 5  # 3 in S1 + 2 released in S5
    assert all_rel["status"] == "caught_up"
    assert all_rel["next_episode"] is None

    # 9. Newly released episode becomes available automatically -> new_episode_available
    tv_env.tmdb.state_flags["include_s5_ep9"] = True
    tv_env.repo.save_tv_season_episodes(
        AURELIA_ID,
        5,
        asyncio.run(tv_env.tmdb.get_tv_season(AURELIA_ID, 5)),
    )
    refreshed = c.get(f"/api/tv/{AURELIA_ID}/progress").json()
    assert refreshed["status"] == "new_episode_available"
    assert refreshed["next_episode"]["season_number"] == 5
    assert refreshed["next_episode"]["episode_number"] == 9

    # 7. Series completion when ended and all episodes watched
    tv_env.tmdb.state_flags["ended"] = True
    c.put(
        f"/api/tv/{AURELIA_ID}/progress/episode",
        json={"season_number": 5, "episode_number": 9, "status": "watched"},
    )
    completed = c.get(f"/api/tv/{AURELIA_ID}/progress").json()
    assert completed["status"] == "completed"
    assert completed["is_series_completed"] is True


def test_skipped_specials_bulk_rewatch_and_reveal_rules(tv_env):
    c = tv_env.client

    # 13. Bulk mark watched through S1E3
    bulk = c.post(
        f"/api/tv/{AURELIA_ID}/progress/mark-through",
        json={"season_number": 1, "episode_number": 3},
    ).json()["progress"]
    assert bulk["overall_progress"]["watched_episodes"] == 3

    # 12 & 14. Mark S1E2 unwatched and S1E3 skipped -> S1E3 remains protected, S1E2 becomes next
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 2, "status": "unwatched"})
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 3, "status": "skipped"})
    s1 = c.get(f"/api/tv/{AURELIA_ID}/seasons/1").json()
    assert s1["episodes"][0]["watched"] is True
    assert s1["episodes"][0]["name"] == "The Iron Gate"
    assert s1["episodes"][1]["watched"] is False
    assert s1["episodes"][1]["spoiler_protected"] is True
    assert s1["episodes"][1]["name"] == "Episode 2"
    assert s1["episodes"][2]["skipped"] is True
    assert s1["episodes"][2]["watched"] is False
    assert s1["episodes"][2]["spoiler_protected"] is True  # Skipped remains protected!

    # 15. Specials (Season 0) do not disrupt regular progression
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 0, "episode_number": 1, "status": "watched"})
    prog = c.get(f"/api/tv/{AURELIA_ID}/progress").json()
    assert prog["specials_progress"]["watched_episodes"] == 1
    assert prog["next_episode"]["season_number"] == 1
    assert prog["next_episode"]["episode_number"] == 2

    # 27 & 28. Revealing S5E8 does NOT mark it watched and does NOT reveal S5E7
    s5_e8_rev = c.get(f"/api/tv/{AURELIA_ID}/seasons/5/episodes/8?reveal=true").json()
    assert s5_e8_rev["revealed"] is True
    assert s5_e8_rev["watched"] is False
    assert s5_e8_rev["name"] == "Return of the Commander"
    s5_e7 = c.get(f"/api/tv/{AURELIA_ID}/seasons/5/episodes/7").json()
    assert s5_e7["spoiler_protected"] is True
    assert s5_e7["name"] == "Episode 7"

    # 16. Starting a rewatch preserves historical first_watched_at & watch_count
    ep1_before = tv_env.repo.get_tv_episode_progress_map("user_alpha", AURELIA_ID)[(1, 1)]
    first_ts = ep1_before["first_watched_at"]
    assert ep1_before["watch_count"] == 1

    rewatch = c.post(f"/api/tv/{AURELIA_ID}/progress/rewatch").json()["progress"]
    assert rewatch["rewatch_count"] == 1
    assert rewatch["overall_progress"]["watched_episodes"] == 0
    assert rewatch["next_episode"]["season_number"] == 1
    assert rewatch["next_episode"]["episode_number"] == 1
    ep1_after_start = tv_env.repo.get_tv_episode_progress_map("user_alpha", AURELIA_ID)[(1, 1)]
    assert ep1_after_start["first_watched_at"] == first_ts
    assert ep1_after_start["watch_count"] == 1

    # Re-watching S1E1 increments watch_count while keeping original first_watched_at
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 1, "status": "watched"})
    ep1_rewatched = tv_env.repo.get_tv_episode_progress_map("user_alpha", AURELIA_ID)[(1, 1)]
    assert ep1_rewatched["first_watched_at"] == first_ts
    assert ep1_rewatched["watch_count"] == 2


def test_account_isolation_restart_persistence_concurrency_and_watchlist(tv_env):
    c = tv_env.client

    # 36. Adding to watchlist or rating does NOT auto-complete episodes
    c.post("/api/watchlist", json={"media_type": "tv", "tmdb_id": AURELIA_ID, "title": "Chronicles of Aurelia"})
    c.post("/api/ratings", json={"media_type": "tv", "tmdb_id": AURELIA_ID, "title": "Chronicles of Aurelia", "rating": 5})
    prog_after_rate = c.get(f"/api/tv/{AURELIA_ID}/progress").json()
    assert prog_after_rate["overall_progress"]["watched_episodes"] == 0
    assert prog_after_rate["status"] == "not_started"

    # Alpha marks S1E1 watched and customizes preferences
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 1, "status": "watched"})
    c.put("/api/spoiler-preferences", json={"hide_unwatched_titles": False})

    # 17. Switch to User Beta -> zero leakage of Alpha's progress or preferences
    tv_env.active_user["uid"] = "user_beta"
    tv_env.active_user["email"] = "beta@example.com"
    beta_prefs = c.get("/api/spoiler-preferences").json()
    assert beta_prefs["hide_unwatched_titles"] is True
    beta_prog = c.get(f"/api/tv/{AURELIA_ID}/progress").json()
    assert beta_prog["overall_progress"]["watched_episodes"] == 0
    beta_s1 = c.get(f"/api/tv/{AURELIA_ID}/seasons/1").json()
    assert beta_s1["episodes"][0]["watched"] is False
    assert beta_s1["episodes"][0]["name"] == "Episode 1"
    assert c.get("/api/tv/continue-watching").json()["items"] == []

    # 18. Survives application restart (instantiate a fresh SqliteWatchlistRepository on same DB)
    fresh_repo = SqliteWatchlistRepository()
    alpha_prog = fresh_repo.get_tv_series_progress("user_alpha", AURELIA_ID)
    assert alpha_prog is not None
    assert alpha_prog["tracking_initialized"] is True
    assert (1, 1) in fresh_repo.get_tv_episode_progress_map("user_alpha", AURELIA_ID)

    # 19. Concurrent updates remain consistent
    async def run_concurrent():
        from app.services import episode_progress_service
        await asyncio.gather(
            episode_progress_service.set_episode_status(
                fresh_repo, tv_env.tmdb, "user_alpha", AURELIA_ID, season_number=1, episode_number=2, status="watched"
            ),
            episode_progress_service.set_episode_status(
                fresh_repo, tv_env.tmdb, "user_alpha", AURELIA_ID, season_number=1, episode_number=3, status="watched"
            ),
        )

    asyncio.run(run_concurrent())
    ep_map = fresh_repo.get_tv_episode_progress_map("user_alpha", AURELIA_ID)
    assert ep_map[(1, 2)]["status"] == "watched"
    assert ep_map[(1, 3)]["status"] == "watched"


def test_ai_spoiler_protection_and_cache_isolation(tv_env):
    c = tv_env.client

    # Seed shared tv_episodes_cache with AI future_references mentioning Captain Mara Vance
    ai_json = json.dumps({
        "summary": "Mara arrives at the border outpost.",
        "spoiler_recap": "Full plot of S01E01.",
        "funny_lines": ["Guard: Watch the gate."],
        "future_references": ["Captain Mara Vance fakes her death in S04 and returns in S05E08."],
        "contradictions": ["In Season 5 Mara claims she never visited the gate."],
        "easter_eggs": ["Iron crest motif."],
        "production_notes": "Filmed in Iceland.",
    })
    with patch("app.config.ENABLE_AI_CALLS", True), patch("app.config.GEMINI_API_KEY", "test-key"), patch(
        "app.services.episode_service.AiAgentService._call_gemini_api",
        AsyncMock(return_value=SimpleNamespace(provider="gemini", text=ai_json)),
    ), patch(
        "app.services.episode_service._fetch_wikipedia_episode_info",
        AsyncMock(return_value={"plot": None, "easter_eggs": [], "contradictions": [], "production_notes": ""}),
    ):
        # User Alpha watches S01E01 -> allowed to see S01E01 summary, MUST NOT see future_references or contradictions!
        c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 1, "status": "watched"})
        alpha_ep1 = c.get(f"/api/tv/{AURELIA_ID}/seasons/1/episodes/1").json()
        assert alpha_ep1["summary"] == "Mara arrives at the border outpost."
        assert alpha_ep1["future_references"] == []
        assert alpha_ep1["contradictions"] == []
        assert alpha_ep1["future_ai_suppressed"] is True
        assert "S05E08" not in json.dumps(alpha_ep1)

        # User Beta has NOT watched S01E01 -> shared cache MUST NOT leak anything to Beta
        tv_env.active_user["uid"] = "user_beta"
        beta_ep1 = c.get(f"/api/tv/{AURELIA_ID}/seasons/1/episodes/1").json()
        assert beta_ep1["spoiler_protected"] is True
        assert beta_ep1["summary"] == ""
        assert beta_ep1["expanded_description"] == ""
        assert beta_ep1["future_references"] == []

    # 33 & 34. Chat AI receives strict anti-spoiler context and exact watched boundary (skipped episodes excluded),
    # and briefing cache key isolates protected vs unprotected runs
    from app.decision_models import build_stable_daily_cache_key
    k_prot = build_stable_daily_cache_key("user_alpha", "2026-12-13", spoiler_protected=True)
    k_open = build_stable_daily_cache_key("user_alpha", "2026-12-13", spoiler_protected=False)
    assert k_prot != k_open

    tv_env.active_user["uid"] = "user_alpha"
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 3, "status": "watched"})
    c.post("/api/watchlist", json={"media_type": "tv", "tmdb_id": AURELIA_ID, "title": "Chronicles of Aurelia", "user_rating": 5})

    captured_calls = []

    async def fake_gemini(**kwargs):
        captured_calls.append(kwargs)
        from app.services.agent_service import AgentResult
        return AgentResult(
            text="I recommend watching Chronicles of Aurelia!",
            provider="gemini",
            model_requested="gemini-3.6-flash",
            model_used="gemini-3.6-flash",
            gemini_called=True,
            fallback_used=False,
            fallback_reason=None,
            http_status=200,
            request_duration_ms=10.0,
            actions_taken=[],
            caller="chat_processor",
            prompt_token_count=10,
            response_token_count=10,
            total_token_count=20,
            estimated_cost_usd=0.0,
        )

    with patch("app.services.agent_service.AiAgentService._call_gemini_api", side_effect=fake_gemini):
        res = c.post("/api/agent/chat", json={"message": "Can you recommend a show like Chronicles of Aurelia?"})
        assert res.status_code == 200
        assert len(captured_calls) == 1
        ctx = "\n".join(captured_calls[0]["context_notes"])
        assert "SPOILER PROTECTION POLICY" in ctx
        assert "S1E1, S1E3" in ctx
        assert "S1E2" not in ctx  # Skipped/unwatched S1E2 was NOT assumed watched!
        assert "survives the ambush and returns in Season 5" not in ctx


def test_legacy_sqlite_migration_preserves_existing_data(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        """
        CREATE TABLE watchlist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            media_type TEXT NOT NULL,
            tmdb_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            added_at TEXT NOT NULL,
            UNIQUE(user_id, media_type, tmdb_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO watchlist (user_id, media_type, tmdb_id, title, added_at) VALUES (?, ?, ?, ?, ?)",
        ("legacy_user", "tv", 1234, "Legacy Show", "2024-01-01T00:00:00Z"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.sqlite_repo.DB_PATH", db_file)
    repo = SqliteWatchlistRepository()

    # Existing row is preserved intact and new spoiler/progress tables work immediately
    items = repo.list_items("legacy_user")
    assert len(items) == 1
    assert items[0]["title"] == "Legacy Show"
    assert repo.get_spoiler_preferences("legacy_user")["enabled"] is True
    saved = repo.save_tv_series_progress_atomic(
        "legacy_user",
        1234,
        {"tracking_initialized": True, "series_title": "Legacy Show"},
        [],
    )
    assert saved["tracking_initialized"] is True


def test_review_regressions_caught_up_watchlist_chat_nested_and_undo_validation(tv_env):
    c = tv_env.client

    # 1. Caught-up returning show MUST keep is_series_completed=False and protect cast_changes/trailers/reviews/news
    caught = c.post(f"/api/tv/{AURELIA_ID}/progress/initialize", json={"mode": "completed"}).json()["progress"]
    assert caught["status"] == "caught_up"
    assert caught["is_series_completed"] is False
    details = c.get(f"/api/tv/{AURELIA_ID}").json()
    assert details["cast_changes"] is None
    assert details["cast_changes_protected"] is True
    assert details["trailers"] == []
    assert details["reviews"] == []
    assert details["news"] == []

    # 2. Regressing from caught_up (unwatching S1E1) clears caught-up anchor so new releases don't falsely say new_episode_available
    c.put(f"/api/tv/{AURELIA_ID}/progress/episode", json={"season_number": 1, "episode_number": 1, "status": "unwatched"})
    series_row = tv_env.repo.get_tv_series_progress("user_alpha", AURELIA_ID)
    assert series_row["last_caught_up_at"] is None
    assert series_row["last_known_released_count"] == 0

    # 3. GET /api/watchlist uses Season 1 cover poster while redacting overviews and next_episode_to_air names
    c.post("/api/watchlist", json={"media_type": "tv", "tmdb_id": AURELIA_ID, "title": "Chronicles of Aurelia"})
    wl = c.get("/api/watchlist").json()
    tv_wl = next(i for i in wl if i["tmdb_id"] == AURELIA_ID)
    assert tv_wl["poster_url"] == "https://image.tmdb.org/t/p/w342/s1.jpg"
    assert tv_wl["artwork_protected"] is True
    assert tv_wl["overview"] == ""
    assert "Mara Vance" not in json.dumps(tv_wl)

    # 4. Malformed undo payload returns 400 (never 500)
    bad_undo = c.post(f"/api/tv/{AURELIA_ID}/progress/undo", json={"previous_state": {"episodes": [{"season_number": 1}]}})
    assert bad_undo.status_code == 400

    # 5. Per-series spoiler_override="on" enforces AI chat protection even when global enabled=False,
    # and movie_search nested TV results are redacted
    c.put("/api/spoiler-preferences", json={"enabled": False})
    c.patch(f"/api/tv/{AURELIA_ID}/progress/settings", json={"spoiler_override": "on", "series_title": "Chronicles of Aurelia"})

    from app.services.agent_service import AgentResult
    captured_calls = []

    async def fake_gemini(**kwargs):
        captured_calls.append(kwargs)
        return AgentResult(
            text="Found Chronicles of Aurelia!",
            provider="gemini",
            model_requested="gemini-3.6-flash",
            model_used="gemini-3.6-flash",
            gemini_called=True,
            fallback_used=False,
            fallback_reason=None,
            http_status=200,
            request_duration_ms=10.0,
            actions_taken=[],
            caller="chat_processor",
            prompt_token_count=10,
            response_token_count=10,
            total_token_count=20,
            estimated_cost_usd=0.0,
        )

    with patch("app.services.agent_service.AiAgentService._call_gemini_api", side_effect=fake_gemini):
        res = c.post("/api/agent/chat", json={"message": "Search for Chronicles of Aurelia"})
        assert res.status_code == 200
        data = res.json()
        search_actions = [a for a in data["actions_taken"] if a.get("action") == "movie_search"]
        if search_actions:
            for nested in search_actions[0]["results"]:
                if nested.get("media_type") == "tv":
                    assert nested["poster_url"] is None
                    assert nested["overview"] == ""
        ctx = "\n".join(captured_calls[0]["context_notes"])
        assert "SPOILER PROTECTION POLICY" in ctx
        assert "Chronicles of Aurelia" in ctx

