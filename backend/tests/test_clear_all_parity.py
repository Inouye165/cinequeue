"""Parity tests verifying standardized clear_all contract across SQLite and Firestore."""

from copy import deepcopy
from functools import wraps
from unittest.mock import patch

import pytest

from app.firestore_repo import _CLEAR_BATCH_LIMIT, FirestoreWatchlistRepository
from app.sqlite_repo import SqliteWatchlistRepository


class _Snapshot:
    def __init__(self, value, ref=None, doc_id=""):
        self._value = value
        self.exists = value is not None
        self.reference = ref
        self.id = doc_id

    def to_dict(self):
        return deepcopy(self._value)


class _Reference:
    def __init__(self, db, path=(), order_field=None, descending=False):
        self.db = db
        self.path = path
        self.order_field = order_field
        self.descending = descending

    @property
    def id(self):
        return self.path[-1] if self.path else ""

    def collection(self, name):
        return _Reference(self.db, self.path + (name,))

    def document(self, key):
        return _Reference(self.db, self.path + (key,))

    def order_by(self, field, direction="ASCENDING"):
        return _Reference(self.db, self.path, order_field=field, descending=(direction == "DESCENDING"))

    def limit(self, _count):
        return self

    def get(self, transaction=None):
        key = "/".join(self.path)
        if transaction is not None:
            transaction._read_occurred = True
        return _Snapshot(self.db.docs.get(key), ref=self, doc_id=self.path[-1])

    def set(self, value, merge=False):
        key = "/".join(self.path)
        if merge and key in self.db.docs:
            self.db.docs[key] = {**self.db.docs[key], **deepcopy(value)}
        else:
            self.db.docs[key] = deepcopy(value)

    def delete(self):
        self.db.docs.pop("/".join(self.path), None)

    def add(self, value):
        doc_id = f"auto_{len(self.db.docs) + 1}"
        ref = self.document(doc_id)
        ref.set(value)
        return None, ref

    def stream(self, transaction=None):
        prefix = "/".join(self.path) + "/"
        depth = len(self.path) + 1
        items = [
            _Snapshot(val, ref=_Reference(self.db, tuple(k.split("/"))), doc_id=k.split("/")[-1])
            for k, val in self.db.docs.items()
            if k.startswith(prefix) and len(k.split("/")) == depth
        ]
        if self.order_field:
            items.sort(key=lambda s: s.to_dict().get(self.order_field) or "", reverse=self.descending)
        return items


class _Transaction:
    def __init__(self, db):
        self.db = db
        self.writes = []
        self._read_occurred = False
        self._write_occurred = False

    def set(self, ref, value, merge=False):
        self._write_occurred = True
        self.writes.append(("set", ref, deepcopy(value), merge))

    def update(self, ref, value):
        self._write_occurred = True
        self.writes.append(("update", ref, deepcopy(value)))

    def delete(self, ref):
        self._write_occurred = True
        self.writes.append(("delete", ref))

    def commit(self):
        for item in self.writes:
            if item[0] == "set":
                _, ref, value, merge = item
                ref.set(value, merge=merge)
            elif item[0] == "update":
                _, ref, value = item
                key = "/".join(ref.path)
                ref.db.docs[key] = {**ref.db.docs[key], **value}
            elif item[0] == "delete":
                _, ref = item
                ref.delete()


class _Batch:
    def __init__(self, db):
        self.db = db
        self.ops = []

    def delete(self, ref):
        self.ops.append(ref)

    def commit(self):
        if len(self.ops) > 500:
            raise ValueError(f"Firestore batch limit exceeded: {len(self.ops)}")
        self.db.batch_commit_sizes.append(len(self.ops))
        if self.db.fail_on_commit_number and len(self.db.batch_commit_sizes) == self.db.fail_on_commit_number:
            raise RuntimeError("Simulated Firestore batch commit failure")
        for ref in self.ops:
            ref.delete()


class _FakeFirestoreDb:
    def __init__(self):
        self.docs = {}
        self.batch_commit_sizes = []
        self.fail_on_commit_number = None

    def collection(self, name):
        return _Reference(self, (name,))

    def transaction(self):
        return _Transaction(self)

    def batch(self):
        return _Batch(self)


def _transactional(fn):
    @wraps(fn)
    def wrapper(tx, *args, **kwargs):
        result = fn(tx, *args, **kwargs)
        tx.commit()
        return result

    return wrapper


@pytest.fixture(params=["sqlite", "firestore"])
def parity_repo(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
        monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "parity.db")
        yield "sqlite", SqliteWatchlistRepository(), None
    else:
        fake_db = _FakeFirestoreDb()
        with patch("app.firestore_repo.firestore.Client", return_value=fake_db), \
             patch("app.firestore_repo.firestore.transactional", _transactional), \
             patch("app.firestore_repo.firestore.Query") as mock_q:
            mock_q.DESCENDING = "DESCENDING"
            repo = FirestoreWatchlistRepository(project="parity-test")
            yield "firestore", repo, fake_db


def _sync_upsert_op(op_id: str, tmdb_id: int, title: str, base_revision: str = "absent", rating: int = 4):
    return {
        "operationId": op_id,
        "entityId": f"movie_{tmdb_id}",
        "operationType": "upsert",
        "baseRevision": base_revision,
        "payload": {
            "tmdbId": tmdb_id,
            "mediaType": "movie",
            "title": title,
            "status": "watched" if rating else "queue",
            "rating": rating,
        },
    }


def test_clear_all_empty_db(parity_repo):
    kind, repo, fake_db = parity_repo
    repo.clear_all("user_empty")
    assert repo.list_items("user_empty") == []
    assert repo.list_rated_movies("user_empty") == []
    assert repo.sync_snapshot("user_empty") == []
    if kind == "firestore":
        assert fake_db.batch_commit_sizes == []


def test_clear_all_watchlist_only_and_rating_only_and_combined_plus_isolation(parity_repo):
    _, repo, _ = parity_repo

    # User A: watchlist-only
    repo.add_item("user_a", "movie", 101, "Watch Only", None, None, status="queue")
    # User B: rating-only
    repo.rate_movie("user_b", "movie", 202, "Rate Only", None, None, 5)
    # User C: combined watchlist + ratings + unrelated settings/chat/sports
    repo.add_item("user_c", "movie", 303, "Combined", None, None, status="following", target_rental_price=3.0, user_rating=4)
    repo.save_agent_settings("user_c", {"location": "Seattle", "track_price_drops": True})
    repo.add_chat_message("user_c", "user", "Hello CineQueue")
    repo.save_sports_preferences("user_c", {"tracked_teams": ["nba:lal"], "streaming_services": ["espn"]})

    repo.clear_all("user_a")
    assert repo.list_items("user_a") == []
    assert repo.list_rated_movies("user_a") == []
    assert len(repo.list_rated_movies("user_b")) == 1
    assert len(repo.list_items("user_c")) == 1

    repo.clear_all("user_b")
    assert repo.list_rated_movies("user_b") == []
    assert len(repo.list_items("user_c")) == 1

    repo.clear_all("user_c")
    assert repo.list_items("user_c") == []
    assert repo.list_rated_movies("user_c") == []
    assert repo.sync_snapshot("user_c") == []
    # Unrelated preferences & chat history preserved
    assert repo.get_agent_settings("user_c")["location"] == "Seattle"
    assert len(repo.list_chat_messages("user_c")) == 1
    assert repo.get_sports_preferences("user_c")["tracked_teams"] == ["nba:lal"]

    # Repeated clear is idempotent
    repo.clear_all("user_c")
    assert repo.list_items("user_c") == []
    assert repo.get_agent_settings("user_c")["location"] == "Seattle"


def test_clear_all_clears_sync_receipts_and_prevents_stale_client_resurrection(parity_repo):
    _, repo, _ = parity_repo
    first = repo.apply_sync_operation("user_sync", _sync_upsert_op("op-1", 550, "Fight Club", base_revision="absent", rating=5))
    rev1 = first["applied"]["revision"]

    repo.clear_all("user_sync")
    assert repo.sync_snapshot("user_sync") == []

    # Stale offline client attempting update against old revision hits canonical absent conflict, never silent resurrection
    stale = repo.apply_sync_operation("user_sync", _sync_upsert_op("op-stale", 550, "Fight Club", base_revision=rev1, rating=2))
    assert "conflict" in stale
    assert stale["conflict"]["remote"]["revision"] == "absent"
    assert repo.sync_snapshot("user_sync") == []

    # Freshly cleared workspace accepts a new absent-base write cleanly (even reusing old operationId)
    replayed = repo.apply_sync_operation("user_sync", _sync_upsert_op("op-1", 550, "Fight Club", base_revision="absent", rating=4))
    assert "applied" in replayed
    assert len(repo.sync_snapshot("user_sync")) == 1


def test_clear_all_propagates_failure_and_retries_cleanly(parity_repo):
    kind, repo, fake_db = parity_repo
    repo.add_item("user_err", "movie", 1, "Film One", None, None, user_rating=5)
    repo.add_item("user_err", "movie", 2, "Film Two", None, None)

    if kind == "sqlite":
        def broken_conn():
            raise RuntimeError("sqlite disk failure")

        with patch.object(repo, "_connection", side_effect=broken_conn):
            with pytest.raises(RuntimeError, match="sqlite disk failure"):
                repo.clear_all("user_err")
        # Both rows remain intact, retry clears completely
        assert len(repo.list_items("user_err")) == 2
        assert len(repo.list_rated_movies("user_err")) == 1
        repo.clear_all("user_err")
        assert repo.list_items("user_err") == []
        assert repo.list_rated_movies("user_err") == []
    else:
        fake_db.fail_on_commit_number = 1
        with pytest.raises(RuntimeError, match="Simulated Firestore batch commit failure"):
            repo.clear_all("user_err")
        assert len(repo.list_items("user_err")) == 2
        fake_db.fail_on_commit_number = None
        repo.clear_all("user_err")
        assert repo.list_items("user_err") == []
        assert repo.list_rated_movies("user_err") == []


def test_clear_all_large_collection_respects_firestore_batch_limit(parity_repo):
    kind, repo, fake_db = parity_repo
    if kind == "sqlite":
        # Seed 520 watchlist items + 100 ratings + 50 receipts directly for SQLite scale check
        for i in range(1, 521):
            repo.apply_sync_operation("user_big", _sync_upsert_op(f"op-{i}", i, f"Film {i}", rating=5 if i <= 100 else 0))
        assert len(repo.list_items("user_big")) == 520
        repo.clear_all("user_big")
        assert repo.list_items("user_big") == []
        assert repo.list_rated_movies("user_big") == []
    else:
        # Seed 600 docs across watchlist (250), rated_movies (200), sync_receipts (150)
        for i in range(1, 251):
            fake_db.docs[f"users/user_big/watchlist/movie_{i}"] = {"media_type": "movie", "tmdb_id": i, "title": f"M {i}", "added_at": "2026-01-01"}
        for i in range(1, 201):
            fake_db.docs[f"users/user_big/rated_movies/movie_{i}"] = {"media_type": "movie", "tmdb_id": i, "title": f"M {i}", "rating": 5}
        for i in range(1, 151):
            fake_db.docs[f"users/user_big/sync_receipts/r_{i}"] = {"fingerprint": "x", "result": {}}
        fake_db.docs["users/user_big/agent/settings"] = {"location": "Portland"}

        repo.clear_all("user_big")

        assert len(fake_db.batch_commit_sizes) == 2
        assert fake_db.batch_commit_sizes == [_CLEAR_BATCH_LIMIT, 600 - _CLEAR_BATCH_LIMIT]
        assert repo.sync_snapshot("user_big") == []
        assert "users/user_big/agent/settings" in fake_db.docs
