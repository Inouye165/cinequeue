"""Regression tests for Firestore TV progress mutations, spoiler policy, and partial-cache resilience."""

from __future__ import annotations

from copy import deepcopy
from functools import wraps
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from google.api_core.exceptions import Aborted
import pytest

from app.auth import CurrentUser, get_current_user
from app.firestore_repo import FirestoreWatchlistRepository
from app.services import episode_progress_service, spoiler_policy
from app.sqlite_repo import SqliteWatchlistRepository


BIG_BANG_ID = 1418


class Snapshot:
    def __init__(self, doc_id: str, value):
        self.id = doc_id
        self.value = value
        self.exists = value is not None

    def to_dict(self):
        return deepcopy(self.value)


class Reference:
    def __init__(self, db, path=()):
        self.db, self.path = db, path

    @property
    def id(self):
        return self.path[-1] if self.path else ""

    @property
    def reference(self):
        return self

    def collection(self, name):
        return Reference(self.db, (*self.path, name))

    def document(self, name):
        return Reference(self.db, (*self.path, name))

    def get(self, *, transaction=None):
        doc_id = self.path[-1] if self.path else ""
        if transaction is not None:
            transaction.read()
            return Snapshot(doc_id, transaction.snapshot.get(self.path))
        return Snapshot(doc_id, deepcopy(self.db.documents.get(self.path)))

    def set(self, data, merge=False):
        if merge and self.path in self.db.documents and isinstance(self.db.documents[self.path], dict):
            self.db.documents[self.path] = {**self.db.documents[self.path], **deepcopy(data)}
        else:
            self.db.documents[self.path] = deepcopy(data)

    def order_by(self, field, direction=None):
        return self

    def stream(self, *, transaction=None):
        source = self.db.documents
        if transaction is not None:
            transaction.read()
            source = transaction.snapshot
        return [
            Snapshot(key[-1], value)
            for key, value in source.items()
            if len(key) == len(self.path) + 1 and key[:-1] == self.path
        ]


class Transaction:
    def __init__(self, db):
        self.db = db
        self.writes = []
        self.snapshot = None

    def read(self):
        assert not self.writes, "Firestore forbids reads after writes"
        if self.snapshot is None:
            self.snapshot = deepcopy(self.db.documents)

    def set(self, ref, data, merge=False):
        self.writes.append(("set", ref.path, deepcopy(data), merge))

    def update(self, ref, data):
        self.writes.append(("update", ref.path, deepcopy(data), True))

    def delete(self, ref):
        self.writes.append(("delete", ref.path, None, False))

    def commit(self):
        updated = deepcopy(self.db.documents)
        for kind, path, data, merge in self.writes:
            if kind == "delete":
                updated.pop(path, None)
            elif kind == "update":
                if path not in updated:
                    raise KeyError(f"Document not found for update: {path}")
                updated[path] = {**updated[path], **data}
            else:
                updated[path] = {**updated.get(path, {}), **data} if merge else data
        self.db.documents = updated
        self.db.commits.append(self.writes)


class Database:
    def __init__(self):
        self.documents = {}
        self.commits = []

    def collection(self, name):
        return Reference(self, (name,))

    def transaction(self):
        return Transaction(self)

    def batch(self):
        db = self

        class _Batch:
            def __init__(self):
                self._deletes = []

            def delete(self, ref):
                self._deletes.append(ref.path)

            def commit(self):
                for p in self._deletes:
                    db.documents.pop(p, None)

        return _Batch()


def transactional(callback):
    @wraps(callback)
    def run(transaction, *args, **kwargs):
        result = callback(transaction, *args, **kwargs)
        transaction.commit()
        return result

    return run


def _build_tbbt_tmdb(*, ended: bool = True, missing_s1e1_air_date: bool = False):
    s1_eps = [
        {
            "episode_number": 1,
            "season_number": 1,
            "name": "Pilot",
            "overview": "Leonard and Sheldon meet Penny.",
            "air_date": None if missing_s1e1_air_date else "2007-09-24",
            "runtime": 23,
            "vote_average": 8.0,
            "still_url": "https://image.tmdb.org/t/p/w500/tbbt_s1e1.jpg",
            "guest_stars": [],
        },
        {
            "episode_number": 2,
            "season_number": 1,
            "name": "The Big Bran Hypothesis",
            "overview": "Sheldon sneaks into Penny's apartment to clean it.",
            "air_date": "2007-10-01",
            "runtime": 22,
            "vote_average": 8.1,
            "still_url": "https://image.tmdb.org/t/p/w500/tbbt_s1e2.jpg",
            "guest_stars": [],
        },
    ]
    s2_eps = [
        {
            "episode_number": 1,
            "season_number": 2,
            "name": "The Bad Fish Paradigm",
            "overview": "Penny confides a secret to Sheldon.",
            "air_date": "2008-09-22",
            "runtime": 22,
            "vote_average": 8.2,
            "still_url": "https://image.tmdb.org/t/p/w500/tbbt_s2e1.jpg",
            "guest_stars": [],
        }
    ]
    mock_tmdb = AsyncMock()

    async def get_details(media_type, tmdb_id):
        return {
            "id": tmdb_id,
            "media_type": "tv",
            "title": "The Big Bang Theory",
            "overview": "A sitcom about physicists and their neighbor Penny.",
            "tagline": "Smart is the new sexy.",
            "poster_url": "https://image.tmdb.org/t/p/w342/tbbt_poster.jpg",
            "poster_path": "/tbbt_poster.jpg",
            "backdrop_url": "https://image.tmdb.org/t/p/w1280/tbbt_bg.jpg",
            "release_date": "2007-09-24",
            "status": "Ended" if ended else "Returning Series",
            "number_of_seasons": 2,
            "number_of_episodes": 3,
            "genres": ["Comedy"],
            "seasons": [
                {"season_number": 1, "name": "Season 1", "air_date": "2007-09-24", "episode_count": 2, "poster_path": "/s1.jpg"},
                {"season_number": 2, "name": "Season 2", "air_date": "2008-09-22", "episode_count": 1, "poster_path": "/s2.jpg"},
            ],
            "next_episode_to_air": None,
        }

    async def get_tv_season(tmdb_id, season_number):
        eps = s1_eps if season_number == 1 else s2_eps
        return {
            "tmdb_id": tmdb_id,
            "season_number": season_number,
            "name": f"Season {season_number}",
            "air_date": "2007-09-24" if season_number == 1 else "2008-09-22",
            "year": "2007" if season_number == 1 else "2008",
            "episode_count": len(eps),
            "poster_url": f"https://image.tmdb.org/t/p/w500/s{season_number}.jpg",
            "episodes": eps,
        }

    async def get_tv_episode_details(tmdb_id, season_number, episode_number):
        source = s1_eps if season_number == 1 else s2_eps
        ep = next((e for e in source if e["episode_number"] == episode_number), source[0])
        return {
            **ep,
            "tmdb_id": tmdb_id,
            "cast": [],
            "directors": ["Mark Cendrowski"],
            "writers": ["Chuck Lorre"],
        }

    mock_tmdb.get_details.side_effect = get_details
    mock_tmdb.get_tv_season.side_effect = get_tv_season
    mock_tmdb.get_tv_episode_details.side_effect = get_tv_episode_details
    mock_tmdb.get_watch_providers.return_value = {"categories": {}}
    mock_tmdb.get_reviews.return_value = [{"author": "Fan", "rating": 9, "content": "Series finale spoiler!"}]
    mock_tmdb.get_release_info.return_value = {}
    mock_tmdb.get_videos.return_value = [{"key": "abc123", "name": "Season 12 Finale Trailer"}]
    mock_tmdb.get_next_season = MagicMock(return_value=None)
    mock_tmdb.get_season_cast_changes.return_value = None
    return mock_tmdb


@pytest.fixture
def fs_env(monkeypatch):
    from app.main import app

    db = Database()
    monkeypatch.setattr("app.config.AUTH_ENABLED", False)
    active_user = {"uid": "fs_user_1", "email": "fs@example.com"}

    def override_user():
        return CurrentUser(uid=active_user["uid"], email=active_user["email"], display_name="FS User")

    app.dependency_overrides[get_current_user] = override_user
    mock_tmdb = _build_tbbt_tmdb()
    try:
        with patch("app.firestore_repo.firestore.Client", return_value=db), patch(
            "app.firestore_repo.firestore.transactional", side_effect=transactional
        ), patch("app.services.tmdb.fetch_news", AsyncMock(return_value=[])):
            fs_repo = FirestoreWatchlistRepository(project="tv-progress-test")
            with TestClient(app) as client:
                app.state.watchlist_repo = fs_repo
                app.state.tmdb = mock_tmdb
                yield SimpleNamespace(client=client, app=app, repo=fs_repo, db=db, tmdb=mock_tmdb)
    finally:
        app.dependency_overrides.clear()


def test_firestore_tv_progress_and_spoiler_preferences_end_to_end(fs_env):
    """Reproduces and verifies the fix for PUT /api/tv/1418/progress/episode 500 in Firestore."""
    c = fs_env.client

    # 1. PUT /api/tv/1418/progress/episode (previously crashed with TypeError in _run_tx)
    r1 = c.put(
        f"/api/tv/{BIG_BANG_ID}/progress/episode",
        json={
            "season_number": 1,
            "episode_number": 1,
            "status": "watched",
            "series_title": "The Big Bang Theory",
            "idempotency_key": "ep-key-1",
        },
    )
    assert r1.status_code == 200, r1.text
    p1 = r1.json()["progress"]
    assert p1["status"] == "watching"
    assert p1["watched_episodes"] == [{"season_number": 1, "episode_number": 1}]
    assert p1["next_episode"]["season_number"] == 1
    assert p1["next_episode"]["episode_number"] == 2

    # Idempotency replay returns cached result without bumping revision
    r1_replay = c.put(
        f"/api/tv/{BIG_BANG_ID}/progress/episode",
        json={
            "season_number": 1,
            "episode_number": 1,
            "status": "watched",
            "series_title": "The Big Bang Theory",
            "idempotency_key": "ep-key-1",
        },
    )
    assert r1_replay.status_code == 200
    assert r1_replay.json()["progress"]["revision"] == p1["revision"]

    # Skip and unwatch also work cleanly
    r_skip = c.put(
        f"/api/tv/{BIG_BANG_ID}/progress/episode",
        json={"season_number": 1, "episode_number": 2, "status": "skipped"},
    )
    assert r_skip.status_code == 200
    assert r_skip.json()["progress"]["skipped_episodes"] == [{"season_number": 1, "episode_number": 2}]

    r_unwatch = c.put(
        f"/api/tv/{BIG_BANG_ID}/progress/episode",
        json={"season_number": 1, "episode_number": 1, "status": "unwatched"},
    )
    assert r_unwatch.status_code == 200
    assert r_unwatch.json()["progress"]["watched_episodes"] == []

    # 2. Spoiler preferences save (also previously crashed in _run_tx)
    sp_put = c.put("/api/spoiler-preferences", json={"hide_unwatched_titles": False})
    assert sp_put.status_code == 200, sp_put.text
    assert sp_put.json()["hide_unwatched_titles"] is False
    assert c.get("/api/spoiler-preferences").json()["hide_unwatched_titles"] is False

    # 3. Initialize (beginning, midway, completed), mark-through, undo, rewatch, settings, continue-watching
    r_init = c.post(
        f"/api/tv/{BIG_BANG_ID}/progress/initialize",
        json={"mode": "midway", "season_number": 1, "episode_number": 2, "series_title": "The Big Bang Theory"},
    )
    assert r_init.status_code == 200
    assert r_init.json()["progress"]["next_episode"]["season_number"] == 2

    r_cw = c.get("/api/tv/continue-watching")
    assert r_cw.status_code == 200
    assert len(r_cw.json()["items"]) == 1
    assert r_cw.json()["items"][0]["tmdb_id"] == BIG_BANG_ID

    r_mt = c.post(
        f"/api/tv/{BIG_BANG_ID}/progress/mark-through",
        json={"season_number": 2, "episode_number": 1},
    )
    assert r_mt.status_code == 200
    assert r_mt.json()["progress"]["status"] == "completed"
    prev_state = r_mt.json()["previous_state"]

    r_undo = c.post(f"/api/tv/{BIG_BANG_ID}/progress/undo", json={"previous_state": prev_state})
    assert r_undo.status_code == 200
    assert r_undo.json()["progress"]["status"] == "watching"

    r_settings = c.patch(f"/api/tv/{BIG_BANG_ID}/progress/settings", json={"on_hold": True, "spoiler_override": "on"})
    assert r_settings.status_code == 200
    assert r_settings.json()["status"] == "on_hold"
    assert r_settings.json()["spoiler_override"] == "on"

    r_rewatch = c.post(f"/api/tv/{BIG_BANG_ID}/progress/rewatch")
    assert r_rewatch.status_code == 200
    assert r_rewatch.json()["progress"]["rewatch_count"] == 1
    assert r_rewatch.json()["progress"]["current_rewatch_number"] == 1


def test_firestore_run_tx_retries_aborted_with_extra_args(fs_env):
    calls = {"count": 0}

    def flaky_tx(transaction, ref):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ValueError("tx aborted") from Aborted("conflict")
        return f"ok:{ref.id}"

    with patch("app.firestore_repo.time.sleep"):
        result = fs_env.repo._run_tx(flaky_tx, fs_env.db.collection("test").document("doc_1418"))
    assert result == "ok:doc_1418"
    assert calls["count"] == 2


def test_nonfatal_cache_and_receipt_write_failures_and_midway_missing_air_date(fs_env, monkeypatch):
    c = fs_env.client
    fs_env.app.state.tmdb = _build_tbbt_tmdb(ended=True, missing_s1e1_air_date=True)

    # Simulate Firestore 1 MiB write failure on receipt + season cache writes
    monkeypatch.setattr(
        fs_env.repo,
        "save_tv_progress_receipt",
        MagicMock(side_effect=RuntimeError("Document exceeds 1 MiB limit")),
    )
    monkeypatch.setattr(
        fs_env.repo,
        "save_tv_season_episodes",
        MagicMock(side_effect=RuntimeError("Document exceeds 1 MiB limit")),
    )

    # Episode status update still succeeds with 200!
    r = c.put(
        f"/api/tv/{BIG_BANG_ID}/progress/episode",
        json={"season_number": 1, "episode_number": 2, "status": "watched", "idempotency_key": "k-big"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["progress"]["watched_episodes"] == [{"season_number": 1, "episode_number": 2}]

    # Midway setup to S01E02 succeeds even though S01E01 has air_date=None
    r_mid = c.post(
        f"/api/tv/{BIG_BANG_ID}/progress/initialize",
        json={"mode": "midway", "season_number": 1, "episode_number": 2},
    )
    assert r_mid.status_code == 200, r_mid.text
    assert r_mid.json()["progress"]["watched_episodes"] == [{"season_number": 1, "episode_number": 2}]


def test_watchlist_redaction_id_extraction_and_partial_cache_completion_guard(tmp_path, monkeypatch):
    """Verify SQLite PK id/string doc id don't shadow tmdb_id and partial season cache never leaks spoilers."""
    import asyncio

    monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "wl_guard.db")
    repo = SqliteWatchlistRepository()
    user_id = "user_guard"
    # Seed show with 2 seasons in summary + ended status, but ONLY season 1 cached
    repo.save_tv_seasons_summary(
        BIG_BANG_ID,
        [
            {"season_number": 1, "name": "Season 1", "episode_count": 2},
            {"season_number": 2, "name": "Season 2", "episode_count": 1},
        ],
    )
    repo.save_tv_season_episodes(
        BIG_BANG_ID,
        1,
        {
            "tmdb_id": BIG_BANG_ID,
            "season_number": 1,
            "name": "Season 1",
            "episodes": [
                {"episode_number": 1, "season_number": 1, "name": "Pilot", "air_date": "2007-09-24"},
                {"episode_number": 2, "season_number": 1, "name": "Bran", "air_date": "2007-10-01"},
            ],
        },
    )
    repo.save_tv_series_progress_atomic(
        user_id,
        BIG_BANG_ID,
        {"tracking_initialized": True, "series_title": "The Big Bang Theory"},
        [
            {"season_number": 1, "episode_number": 1, "status": "watched", "watch_count": 1, "rewatch_watched_run": 0},
            {"season_number": 1, "episode_number": 2, "status": "watched", "watch_count": 1, "rewatch_watched_run": 0},
        ],
        replace_episodes=True,
    )

    items = [
        # SQLite row has integer PK id=1 and tmdb_id=1418
        {
            "id": 1,
            "tmdb_id": BIG_BANG_ID,
            "media_type": "tv",
            "title": "The Big Bang Theory",
            "poster_url": "https://image.tmdb.org/t/p/w342/tbbt.jpg",
            "overview": "Spoiler overview",
            "last_episode_to_air": {"season_number": 1, "episode_number": 2, "name": "Bran"},
        },
        # Firestore-like item with non-numeric string id="tv_1418"
        {
            "id": "tv_1418",
            "tmdb_id": BIG_BANG_ID,
            "media_type": "tv",
            "title": "The Big Bang Theory",
            "poster_url": "https://image.tmdb.org/t/p/w342/tbbt.jpg",
            "overview": "Spoiler overview",
        },
    ]

    redacted = asyncio.run(spoiler_policy.redact_tv_items_for_user(repo, user_id, items))
    # First item uses tmdb_id=1418 (not SQLite row id=1), so S01E02 teaser name is preserved as watched,
    # while partial season cache keeps is_series_completed=False so overview/backdrop remain protected and cover poster shows.
    assert redacted[0]["last_episode_to_air"]["name"] == "Bran"
    assert redacted[0]["poster_url"] == "https://image.tmdb.org/t/p/w342/tbbt.jpg"
    assert redacted[0]["backdrop_url"] is None
    assert redacted[0]["artwork_protected"] is True
    assert redacted[0]["overview"] == ""
    # Second item did not crash on int("tv_1418") and stayed protected
    assert redacted[1]["poster_url"] == "https://image.tmdb.org/t/p/w342/tbbt.jpg"
    assert redacted[1]["backdrop_url"] is None
    assert redacted[1]["artwork_protected"] is True
    assert redacted[1]["overview"] == ""


def test_details_partial_cache_never_marks_completed_and_seasons_summary_refreshes(fs_env):
    c = fs_env.client
    # Pre-seed ONLY Season 1 in repo cache (simulating user previously viewing only Season 1)
    fs_env.repo.save_tv_seasons_summary(
        BIG_BANG_ID,
        [{"season_number": 1, "name": "Season 1", "episode_count": 2}],
    )
    fs_env.repo.save_tv_season_episodes(
        BIG_BANG_ID,
        1,
        {
            "tmdb_id": BIG_BANG_ID,
            "season_number": 1,
            "name": "Season 1",
            "episodes": [
                {"episode_number": 1, "season_number": 1, "name": "Pilot", "air_date": "2007-09-24"},
                {"episode_number": 2, "season_number": 1, "name": "Bran", "air_date": "2007-10-01"},
            ],
        },
    )
    fs_env.repo.save_tv_series_progress_atomic(
        "fs_user_1",
        BIG_BANG_ID,
        {"tracking_initialized": True, "series_title": "The Big Bang Theory"},
        [
            {"season_number": 1, "episode_number": 1, "status": "watched", "watch_count": 1, "rewatch_watched_run": 0},
            {"season_number": 1, "episode_number": 2, "status": "watched", "watch_count": 1, "rewatch_watched_run": 0},
        ],
        replace_episodes=True,
    )

    # Details endpoint sees 2 seasons from TMDB (Ended), only Season 1 in cache -> must NOT leak spoilers!
    details_res = c.get(f"/api/tv/{BIG_BANG_ID}")
    assert details_res.status_code == 200
    d_body = details_res.json()
    assert d_body["poster_url"] == "https://image.tmdb.org/t/p/w342/s1.jpg"
    assert d_body["backdrop_url"] is None
    assert d_body["artwork_protected"] is True
    assert d_body["overview"] == ""
    assert d_body["reviews"] == []

    # load_show_metadata_and_seasons refreshes incomplete seasons_summary from TMDB so Season 2 is loaded!
    import asyncio

    _, _, seasons_loaded = asyncio.run(
        episode_progress_service.load_show_metadata_and_seasons(
            fs_env.tmdb,
            fs_env.repo,
            BIG_BANG_ID,
            include_specials=False,
            required_season=2,
        )
    )
    assert sorted(int(s["season_number"]) for s in seasons_loaded) == [1, 2]
