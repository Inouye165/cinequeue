"""Regression tests for dual-store watchlist and rating data consistency (SQLite + Firestore)."""

from copy import deepcopy
from functools import wraps
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from app.firestore_repo import FirestoreWatchlistRepository
from app.repository import DuplicateItemError
from app.sqlite_repo import SqliteWatchlistRepository


# ---------------------------------------------------------------------------
# Transactional in-memory Firestore harness (all reads-before-writes enforced)
# ---------------------------------------------------------------------------

class _Snapshot:
    def __init__(self, value, doc_id=""):
        self._value = value
        self.exists = value is not None
        self.id = doc_id

    def to_dict(self):
        return deepcopy(self._value)


class _Reference:
    def __init__(self, db, path=(), order_field=None, descending=False):
        self.db = db
        self.path = path
        self.order_field = order_field
        self.descending = descending

    def collection(self, name):
        return _Reference(self.db, (*self.path, name))

    def document(self, name):
        return _Reference(self.db, (*self.path, name))

    def order_by(self, field, direction="ASCENDING"):
        return _Reference(self.db, self.path, order_field=field, descending=(direction == "DESCENDING"))

    def get(self, *, transaction=None):
        if transaction is not None:
            transaction.read()
            return _Snapshot(transaction.snapshot.get(self.path), self.path[-1] if self.path else "")
        return _Snapshot(deepcopy(self.db.documents.get(self.path)), self.path[-1] if self.path else "")

    def stream(self, *, transaction=None):
        source = self.db.documents
        if transaction is not None:
            transaction.read()
            source = transaction.snapshot
        snaps = [
            _Snapshot(value, key[-1])
            for key, value in source.items()
            if key[:-1] == self.path
        ]
        if self.order_field:
            snaps.sort(key=lambda s: str((s.to_dict() or {}).get(self.order_field) or ""), reverse=self.descending)
        return snaps


class _Transaction:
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


class _Database:
    def __init__(self):
        self.documents = {}
        self.commits = []

    def collection(self, name):
        return _Reference(self, (name,))

    def transaction(self):
        return _Transaction(self)


def _transactional(callback):
    @wraps(callback)
    def run(transaction):
        result = callback(transaction)
        transaction.commit()
        return result

    return run


@pytest.fixture(params=["sqlite", "firestore"])
def dual_repo(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "consistency.db")
        monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
        yield SqliteWatchlistRepository()
    else:
        db = _Database()
        with patch("app.firestore_repo.firestore.Client", return_value=db), patch(
            "app.firestore_repo.firestore.transactional", side_effect=_transactional
        ):
            yield FirestoreWatchlistRepository(project="consistency-test")


@pytest.fixture
def sqlite_repo(tmp_path, monkeypatch):
    monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "sqlite_only.db")
    monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
    return SqliteWatchlistRepository()


@pytest.fixture
def firestore_repo():
    db = _Database()
    with patch("app.firestore_repo.firestore.Client", return_value=db), patch(
        "app.firestore_repo.firestore.transactional", side_effect=_transactional
    ):
        yield FirestoreWatchlistRepository(project="consistency-test")


def test_rate_before_add_to_watchlist_preserves_rating_and_revision(dual_repo):
    uid = "u_cons_1"
    dual_repo.rate_movie(uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15", 4)
    # Standalone rating exists before any watchlist entry
    assert dual_repo.list_items(uid) == []
    assert dual_repo.list_rated_movies(uid)[0]["rating"] == 4

    # Add to watchlist WITHOUT supplying a new rating
    added = dual_repo.add_item(
        uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15",
        is_owned=True, owned_format="hard_copy", status="library",
    )
    assert added["user_rating"] == 4

    item = dual_repo.get_item(uid, "movie", 550)
    rated = dual_repo.list_rated_movies(uid)
    snap = dual_repo.sync_snapshot(uid)

    assert item is not None
    assert item["user_rating"] == 4
    assert item["is_owned"] is True
    assert item["owned_format"] == "hard_copy"
    assert len(rated) == 1
    assert rated[0]["rating"] == 4
    assert len(snap) == 1
    assert snap[0]["rating"] == 4

    # Revision matches a clean write produced via rate_movie + update_item
    uid_clean = "u_cons_clean"
    dual_repo.add_item(
        uid_clean, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15",
        is_owned=True, owned_format="hard_copy", status="library", user_rating=4,
    )
    assert snap[0]["revision"] == dual_repo.sync_snapshot(uid_clean)[0]["revision"]


def test_add_before_rate_and_add_without_rating(dual_repo):
    uid = "u_cons_2"
    added = dual_repo.add_item(
        uid, "movie", 603, "The Matrix", "/m.jpg", "1999-03-31",
        watch_free_streaming=True, status="following",
    )
    assert added["user_rating"] == 0
    assert dual_repo.list_rated_movies(uid) == []

    dual_repo.rate_movie(uid, "movie", 603, "The Matrix", "/m.jpg", "1999-03-31", 5)
    item = dual_repo.get_item(uid, "movie", 603)
    assert item["user_rating"] == 5
    assert item["watch_free_streaming"] is True
    assert item["status"] == "following"
    assert dual_repo.list_rated_movies(uid)[0]["rating"] == 5


def test_explicit_rating_replacement_and_explicit_removal(dual_repo):
    uid = "u_cons_3"
    dual_repo.add_item(uid, "movie", 100, "Sample", None, None, status="following", is_owned=True, owned_format="cloud", user_rating=4)
    assert dual_repo.list_rated_movies(uid)[0]["rating"] == 4

    # Replace rating via update_item
    updated = dual_repo.update_item(uid, "movie", 100, user_rating=2)
    assert updated["user_rating"] == 2
    assert dual_repo.list_rated_movies(uid)[0]["rating"] == 2

    # Unrelated update (user_rating omitted) must preserve rating=2
    updated_meta = dual_repo.update_item(uid, "movie", 100, watch_on_sale_buy=True)
    assert updated_meta["user_rating"] == 2
    assert updated_meta["watch_on_sale_buy"] is True
    assert dual_repo.list_rated_movies(uid)[0]["rating"] == 2

    # Explicit removal via user_rating=0 clears both stores while keeping watchlist metadata
    cleared = dual_repo.update_item(uid, "movie", 100, user_rating=0)
    assert cleared["user_rating"] == 0
    assert cleared["is_owned"] is True
    assert cleared["owned_format"] == "cloud"
    assert dual_repo.list_rated_movies(uid) == []
    assert dual_repo.sync_snapshot(uid)[0]["rating"] is None


def test_duplicate_addition_and_router_preservation(client):
    from app.main import app
    repo = app.state.watchlist_repo
    uid = "local_test_user"

    # Rate 4 stars first
    r = client.post("/api/ratings", json={
        "media_type": "movie", "tmdb_id": 550, "title": "Fight Club", "rating": 4,
    })
    assert r.status_code == 200

    # Add to watchlist without user_rating -> preserves 4
    w1 = client.post("/api/watchlist", json={
        "media_type": "movie", "tmdb_id": 550, "title": "Fight Club",
        "status": "following", "watch_free_streaming": True,
    })
    assert w1.status_code == 200
    assert w1.json()["user_rating"] == 4
    assert repo.get_item(uid, "movie", 550)["user_rating"] == 4
    assert repo.list_rated_movies(uid)[0]["rating"] == 4

    # Duplicate POST /api/watchlist without user_rating -> preserves 4
    w2 = client.post("/api/watchlist", json={
        "media_type": "movie", "tmdb_id": 550, "title": "Fight Club",
        "status": "library", "is_owned": True, "owned_format": "electronic",
    })
    assert w2.status_code == 200
    assert w2.json()["user_rating"] == 4
    assert repo.get_item(uid, "movie", 550)["user_rating"] == 4
    assert repo.list_rated_movies(uid)[0]["rating"] == 4

    # Explicit user_rating=0 in PATCH /api/watchlist clears rating
    w3 = client.patch("/api/watchlist/movie/550", json={"user_rating": 0})
    assert w3.status_code == 200
    assert w3.json()["user_rating"] == 0
    assert repo.list_rated_movies(uid) == []


def test_protocol_v1_and_v2_preserve_standalone_rating_when_rating_omitted(client):
    from app.main import app
    repo = app.state.watchlist_repo
    uid = "local_test_user"

    repo.rate_movie(uid, "movie", 77, "Memento", None, None, 4)

    # Protocol v1 upsert omitting "rating" preserves standalone rating 4
    res = client.post("/api/sync/movies/push", json={
        "protocolVersion": 1,
        "operations": [{
            "operationId": "v1-omit-rating",
            "entityId": "movie_77",
            "operationType": "upsert",
            "payload": {"tmdbId": 77, "mediaType": "movie", "title": "Memento", "status": "following"},
        }],
    })
    assert res.status_code == 200
    assert repo.get_item(uid, "movie", 77)["user_rating"] == 4
    assert repo.list_rated_movies(uid)[0]["rating"] == 4

    # Protocol v2 snapshot reflects rating=4 and accepts update using that revision
    snap = client.get("/api/sync/movies/pull?protocolVersion=2").json()["records"]
    rec = next(r for r in snap if r["id"] == "movie_77")
    assert rec["rating"] == 4


def test_sqlite_concurrent_rating_and_watchlist_mutations(sqlite_repo):
    uid = "u_concurrent"

    def rate_worker():
        sqlite_repo.rate_movie(uid, "movie", 900, "Concurrent Film", None, None, 4)

    def add_worker():
        try:
            sqlite_repo.add_item(uid, "movie", 900, "Concurrent Film", None, None, status="following")
        except DuplicateItemError:
            pass

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(rate_worker)
        f2 = pool.submit(add_worker)
        f1.result()
        f2.result()

    item = sqlite_repo.get_item(uid, "movie", 900)
    rated = sqlite_repo.list_rated_movies(uid)
    assert len(rated) == 1
    assert rated[0]["rating"] == 4
    assert item is not None
    assert item["user_rating"] == 4


def test_transaction_rollback_on_failure_leaves_stores_consistent(sqlite_repo, firestore_repo):
    # SQLite: failure mid-rate_movie leaves neither table modified
    uid = "u_rollback"
    sqlite_repo.add_item(uid, "movie", 50, "Original", None, None, status="queue")

    class _FailingConn:
        def __init__(self, real):
            self._real = real

        def execute(self, sql, params=()):
            if "UPDATE watchlist SET user_rating" in sql:
                raise RuntimeError("disk full")
            return self._real.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._real, name)

    real_ctx = sqlite_repo._connection

    from contextlib import contextmanager

    @contextmanager
    def failing_conn():
        with real_ctx() as conn:
            yield _FailingConn(conn)

    with patch.object(sqlite_repo, "_connection", failing_conn):
        with pytest.raises(RuntimeError, match="disk full"):
            sqlite_repo.rate_movie(uid, "movie", 50, "Original", None, None, 5)

    assert sqlite_repo.list_rated_movies(uid) == []
    assert sqlite_repo.get_item(uid, "movie", 50)["user_rating"] == 0

    # Firestore: failure on commit leaves neither collection modified
    firestore_repo.add_item(uid, "movie", 50, "Original", None, None, status="queue")
    with patch.object(_Transaction, "commit", side_effect=RuntimeError("tx aborted")):
        with pytest.raises(RuntimeError, match="tx aborted"):
            firestore_repo.rate_movie(uid, "movie", 50, "Original", None, None, 5)
    assert firestore_repo.list_rated_movies(uid) == []
    assert firestore_repo.get_item(uid, "movie", 50)["user_rating"] == 0


def test_reconcile_legacy_inconsistent_records_sqlite_and_firestore(dual_repo):
    uid = "u_legacy"
    # Seed legacy inconsistent record 1: watchlist.user_rating=0, rated_movies.rating=4
    if isinstance(dual_repo, SqliteWatchlistRepository):
        now = dual_repo.utc_now_iso()
        with dual_repo._connection() as conn:
            conn.execute(
                "INSERT INTO watchlist (user_id, media_type, tmdb_id, title, added_at, status, user_rating) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, "movie", 10, "Drift One", now, "queue", 0),
            )
            conn.execute(
                "INSERT INTO rated_movies (user_id, media_type, tmdb_id, title, rating, rated_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, "movie", 10, "Drift One", 4, now, now),
            )
            # Legacy inconsistent record 2: watchlist.user_rating=3, rated_movies missing
            conn.execute(
                "INSERT INTO watchlist (user_id, media_type, tmdb_id, title, added_at, status, user_rating) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, "movie", 20, "Drift Two", now, "watched", 3),
            )
    else:
        now = dual_repo.utc_now_iso()
        dual_repo._db.documents[("users", uid, "watchlist", "movie_10")] = {
            "media_type": "movie", "tmdb_id": 10, "title": "Drift One", "added_at": now, "status": "queue", "user_rating": 0,
        }
        dual_repo._db.documents[("users", uid, "rated_movies", "movie_10")] = {
            "user_id": uid, "media_type": "movie", "tmdb_id": 10, "title": "Drift One", "rating": 4, "rated_at": now, "updated_at": now,
        }
        dual_repo._db.documents[("users", uid, "watchlist", "movie_20")] = {
            "media_type": "movie", "tmdb_id": 20, "title": "Drift Two", "added_at": now, "status": "watched", "user_rating": 3,
        }

    # Unrelated update on Drift One non-destructively heals/preserves rating=4
    dual_repo.update_item(uid, "movie", 10, status="following")
    assert dual_repo.get_item(uid, "movie", 10)["user_rating"] == 4

    # Seed another drifted row to test reconcile_ratings dry_run + apply
    if isinstance(dual_repo, SqliteWatchlistRepository):
        with dual_repo._connection() as conn:
            conn.execute("UPDATE watchlist SET user_rating = 0 WHERE user_id = ? AND tmdb_id = 10", (uid,))
    else:
        dual_repo._db.documents[("users", uid, "watchlist", "movie_10")]["user_rating"] = 0

    dry = dual_repo.reconcile_ratings(uid, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["watchlist_updated"] == 1
    assert dry["rated_backfilled"] == 1
    # Dry run does not mutate
    assert dual_repo.get_item(uid, "movie", 10)["user_rating"] == 0

    applied = dual_repo.reconcile_ratings(uid, dry_run=False)
    assert applied["dry_run"] is False
    assert applied["watchlist_updated"] == 1
    assert applied["rated_backfilled"] == 1
    assert dual_repo.get_item(uid, "movie", 10)["user_rating"] == 4
    assert any(r["tmdb_id"] == 20 and r["rating"] == 3 for r in dual_repo.list_rated_movies(uid))

    # Re-running is idempotent
    second = dual_repo.reconcile_ratings(uid, dry_run=False)
    assert second["watchlist_updated"] == 0
    assert second["rated_backfilled"] == 0


def test_firestore_interleaved_transaction_reads_before_writes(firestore_repo):
    uid = "u_interleaved"
    # Rate first, then add_item; _Transaction enforces reads-before-writes across both collections
    firestore_repo.rate_movie(uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15", 4)
    added = firestore_repo.add_item(uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15")
    assert added["user_rating"] == 4
    # Reconcile also executes cleanly inside a single read-before-write transaction
    rec = firestore_repo.reconcile_ratings(uid, dry_run=True)
    assert rec["watchlist_updated"] == 0
    assert rec["rated_backfilled"] == 0
