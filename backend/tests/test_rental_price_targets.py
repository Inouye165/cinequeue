"""Regression tests for end-to-end rental price target extraction, validation, storage, and sync."""

from copy import deepcopy
from functools import wraps
from unittest.mock import AsyncMock, patch

import pytest

from app.auth import CurrentUser, get_current_user
from app.firestore_repo import FirestoreWatchlistRepository
from app.repository import UNSET
from app.services.agent_service import AiAgentService
from app.sqlite_repo import SqliteWatchlistRepository
from app.sync_protocol import normalize_rental_price, normalize_rental_price_cents, sync_record


def test_monetary_validation_and_cent_normalization():
    assert normalize_rental_price_cents(None) is None
    assert normalize_rental_price_cents(3) == 300
    assert normalize_rental_price_cents(3.0) == 300
    assert normalize_rental_price_cents("3.50") == 350
    assert normalize_rental_price(3) == 3.0
    assert normalize_rental_price(2.99) == 2.99

    for bad in (0, -1, -0.01, 1000, 3.999, True, False, float("nan"), float("inf"), "abc", ""):
        with pytest.raises(ValueError):
            normalize_rental_price_cents(bad)


def test_sync_record_revision_normalizes_float_and_detects_price_changes():
    r_int = sync_record("movie", 438631, {"status": "following", "target_rental_price": 3}, None)
    r_float = sync_record("movie", 438631, {"status": "following", "target_rental_price": 3.00}, None)
    assert r_int["targetRentalPrice"] == 3.0
    assert r_int["revision"] == r_float["revision"]

    r_changed = sync_record("movie", 438631, {"status": "following", "target_rental_price": 2.5}, None)
    r_cleared = sync_record("movie", 438631, {"status": "following", "target_rental_price": None}, None)
    assert r_changed["targetRentalPrice"] == 2.5
    assert r_cleared["targetRentalPrice"] is None
    assert r_changed["revision"] != r_int["revision"]
    assert r_cleared["revision"] != r_int["revision"]


@pytest.mark.asyncio
async def test_nl_parsing_monitor_dune_under_3_dollars_and_clear_price(tmp_path, monkeypatch):
    monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "nl_price.db")
    monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.services.agent_service.ENABLE_AI_CALLS", False)
    repo = SqliteWatchlistRepository()

    class DummyTmdb:
        async def search(self, query):
            if "dune" in query.lower():
                return [{
                    "id": 438631,
                    "title": "Dune",
                    "media_type": "movie",
                    "release_date": "2021-10-22",
                    "poster_path": "/dune.jpg",
                }]
            return []

    res = await AiAgentService.process_chat(
        user_id="u_dune",
        user_message="Monitor Dune and let me know when the rental price drops below $3.",
        repo=repo,
        tmdb=DummyTmdb(),
        propose_actions=True,
    )
    assert res["actions_taken"] == []
    assert len(res["proposed_actions"]) == 1
    prop = res["proposed_actions"][0]
    assert prop["action"] == "add_monitoring"
    assert prop["title"] == "Dune"
    assert prop["tmdb_id"] == 438631
    assert prop["target_rental_price"] == 3.0
    assert prop["status"] == "following"
    assert repo.list_items("u_dune") == []

    # Seed item and verify clearing price target does NOT trigger remove_item
    repo.add_item("u_dune", "movie", 438631, "Dune", "/dune.jpg", "2021-10-22", status="following", target_rental_price=3.0)
    res_clear = await AiAgentService.process_chat(
        user_id="u_dune",
        user_message="Remove price alert for Dune",
        repo=repo,
        tmdb=DummyTmdb(),
        propose_actions=True,
    )
    assert res_clear["actions_taken"] == []
    assert len(res_clear["proposed_actions"]) == 1
    clear_prop = res_clear["proposed_actions"][0]
    assert clear_prop["action"] == "update_monitoring"
    assert clear_prop["clear_target_rental_price"] is True
    assert clear_prop["target_rental_price"] is None
    assert repo.get_item("u_dune", "movie", 438631)["target_rental_price"] == 3.0


def test_sqlite_and_router_rental_price_validation_preserve_and_clear(client):
    from app.main import app
    repo = app.state.watchlist_repo
    uid = "local_test_user"

    # Reject invalid monetary values on POST /api/watchlist
    for bad_price in (0, -2, 1000, 3.999, True, "abc"):
        bad_res = client.post("/api/watchlist", json={
            "media_type": "movie", "tmdb_id": 438631, "title": "Dune",
            "status": "following", "target_rental_price": bad_price,
        })
        assert bad_res.status_code == 400

    # Create with $3.00 target
    ok_res = client.post("/api/watchlist", json={
        "media_type": "movie", "tmdb_id": 438631, "title": "Dune",
        "status": "following", "target_rental_price": 3,
    })
    assert ok_res.status_code == 200
    assert ok_res.json()["target_rental_price"] == 3.0
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # Unrelated PATCH omitting target_rental_price preserves $3.00
    patch_unrelated = client.patch("/api/watchlist/movie/438631", json={"watch_free_streaming": True})
    assert patch_unrelated.status_code == 200
    assert patch_unrelated.json()["target_rental_price"] == 3.0
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # Explicit PATCH with target_rental_price=None clears it
    patch_clear = client.patch("/api/watchlist/movie/438631", json={"target_rental_price": None})
    assert patch_clear.status_code == 200
    assert patch_clear.json()["target_rental_price"] is None
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] is None

    # Explicit update via UNSET preserves vs None clears
    repo.update_item(uid, "movie", 438631, target_rental_price=4.5)
    assert repo.update_item(uid, "movie", 438631, status="queue", target_rental_price=UNSET)["target_rental_price"] == 4.5
    assert repo.update_item(uid, "movie", 438631, target_rental_price=None)["target_rental_price"] is None


def test_protocol_v2_rental_price_sync_conflict_preserve_and_clear(client):
    from app.main import app
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(uid="price-v2", email="p@example.com")
    try:
        # Invalid monetary value rejected with 422 before writes
        bad = client.post("/api/sync/movies/push", json={
            "protocolVersion": 2,
            "operations": [{
                "operationId": "bad-price",
                "entityId": "movie_438631",
                "operationType": "upsert",
                "baseRevision": "absent",
                "payload": {"tmdbId": 438631, "mediaType": "movie", "title": "Dune", "targetRentalPrice": 3.999},
            }],
        })
        assert bad.status_code == 422

        # Push $3 target
        r1 = client.post("/api/sync/movies/push", json={
            "protocolVersion": 2,
            "operations": [{
                "operationId": "op-1",
                "entityId": "movie_438631",
                "operationType": "upsert",
                "baseRevision": "absent",
                "payload": {
                    "tmdbId": 438631, "mediaType": "movie", "title": "Dune",
                    "status": "following", "targetRentalPrice": 3,
                },
            }],
        })
        assert r1.status_code == 200
        rev1 = r1.json()["applied_operations"][0]["revision"]
        snap1 = client.get("/api/sync/movies/pull?protocolVersion=2").json()["records"][0]
        assert snap1["targetRentalPrice"] == 3.0

        # Stale baseRevision conflict when another device changes targetRentalPrice
        r2 = client.post("/api/sync/movies/push", json={
            "protocolVersion": 2,
            "operations": [{
                "operationId": "op-2",
                "entityId": "movie_438631",
                "operationType": "upsert",
                "baseRevision": rev1,
                "payload": {
                    "tmdbId": 438631, "mediaType": "movie", "title": "Dune",
                    "status": "following", "targetRentalPrice": 2.5,
                },
            }],
        })
        rev2 = r2.json()["applied_operations"][0]["revision"]
        assert rev2 != rev1

        stale = client.post("/api/sync/movies/push", json={
            "protocolVersion": 2,
            "operations": [{
                "operationId": "op-stale",
                "entityId": "movie_438631",
                "operationType": "upsert",
                "baseRevision": rev1,
                "payload": {
                    "tmdbId": 438631, "mediaType": "movie", "title": "Dune",
                    "status": "following", "targetRentalPrice": 4.0,
                },
            }],
        }).json()
        assert len(stale["conflicts"]) == 1
        assert stale["conflicts"][0]["remote"]["targetRentalPrice"] == 2.5

        # Omitting targetRentalPrice preserves 2.5
        r3 = client.post("/api/sync/movies/push", json={
            "protocolVersion": 2,
            "operations": [{
                "operationId": "op-omit",
                "entityId": "movie_438631",
                "operationType": "upsert",
                "baseRevision": rev2,
                "payload": {
                    "tmdbId": 438631, "mediaType": "movie", "title": "Dune",
                    "status": "following", "watchFreeStreaming": True,
                },
            }],
        }).json()
        rev3 = r3["applied_operations"][0]["revision"]
        assert client.get("/api/sync/movies/pull?protocolVersion=2").json()["records"][0]["targetRentalPrice"] == 2.5

        # Explicit targetRentalPrice=None clears it
        r4 = client.post("/api/sync/movies/push", json={
            "protocolVersion": 2,
            "operations": [{
                "operationId": "op-clear",
                "entityId": "movie_438631",
                "operationType": "upsert",
                "baseRevision": rev3,
                "payload": {
                    "tmdbId": 438631, "mediaType": "movie", "title": "Dune",
                    "status": "following", "targetRentalPrice": None,
                },
            }],
        }).json()
        assert r4["processed_operations"] == ["op-clear"]
        assert client.get("/api/sync/movies/pull?protocolVersion=2").json()["records"][0]["targetRentalPrice"] is None
    finally:
        app.dependency_overrides.pop(get_current_user, None)
