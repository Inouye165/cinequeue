"""Regression tests for end-to-end rental price target extraction, validation, storage, and sync."""

import pytest

from app.auth import CurrentUser, get_current_user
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


@pytest.mark.asyncio
async def test_agent_add_without_price_and_unrelated_updates_preserve_existing_target(client):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.add_item(
        uid,
        "movie",
        438631,
        "Dune",
        "/dune.jpg",
        "2021-10-22",
        status="following",
        target_rental_price=3.0,
    )
    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(return_value=[{
        "id": 438631,
        "title": "Dune",
        "media_type": "movie",
        "release_date": "2021-10-22",
        "poster_path": "/dune.jpg",
    }])
    app.state.tmdb = mock_tmdb

    # Reproduction: existing $3 target followed by "Add Dune to my queue."
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res_prop = client.post(
            "/api/agent/chat",
            json={"message": "Add Dune to my queue.", "propose_actions": True},
        )
    assert res_prop.status_code == 200
    body = res_prop.json()
    assert len(body["proposed_actions"]) == 1
    prop = body["proposed_actions"][0]
    assert prop["action"] == "add_monitoring"
    assert "target_rental_price" not in prop
    assert "clear_target_rental_price" not in prop
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # Legacy propose_actions=False also preserves $3.00 when price omitted
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res_legacy = client.post(
            "/api/agent/chat",
            json={"message": "Add Dune to my queue.", "propose_actions": False},
        )
    assert res_legacy.status_code == 200
    assert "target_rental_price" not in res_legacy.json()["actions_taken"][0]
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # Subsequent rating, ownership, and status changes preserve $3.00
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res_rate = client.post(
            "/api/agent/chat",
            json={"message": "Rate Dune 5 stars", "propose_actions": False},
        )
        res_own = client.post(
            "/api/agent/chat",
            json={"message": "Mark Dune as owned on Blu-ray", "propose_actions": False},
        )
    assert res_rate.status_code == 200
    assert res_own.status_code == 200
    dune = repo.get_item(uid, "movie", 438631)
    assert dune["user_rating"] == 5
    assert dune["is_owned"] is True
    assert dune["owned_format"] == "hard_copy"
    assert dune["target_rental_price"] == 3.0

    # Explicit replacement ($3 -> $2.50) and explicit clear
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        client.post(
            "/api/agent/chat",
            json={"message": "Monitor Dune when rental drops below $2.50", "propose_actions": False},
        )
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 2.5

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res_clear = client.post(
            "/api/agent/chat",
            json={"message": "Clear rental price target for Dune", "propose_actions": True},
        )
    assert res_clear.status_code == 200
    clear_prop = res_clear.json()["proposed_actions"][0]
    assert clear_prop["action"] == "update_monitoring"
    assert clear_prop["clear_target_rental_price"] is True
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 2.5

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        client.post(
            "/api/agent/chat",
            json={"message": "Clear rental price target for Dune", "propose_actions": False},
        )
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] is None


@pytest.mark.asyncio
async def test_honest_pricing_capabilities_no_fabricated_rental_prices_or_alerts(client):
    from unittest.mock import AsyncMock, patch
    from app.main import app
    from app.services.agent_service import AiAgentService
    from app.services.briefing_service import BriefingService

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.add_item(
        uid,
        "movie",
        438631,
        "Dune",
        "/dune.jpg",
        "2021-10-22",
        status="following",
        target_rental_price=3.0,
    )

    mock_tmdb = AsyncMock()
    mock_tmdb.trending = AsyncMock(return_value=[{
        "id": 603,
        "media_type": "movie",
        "title": "The Matrix",
        "release_date": "1999-03-31",
        "overview": "Sci-fi classic.",
    }])
    mock_tmdb.get_watch_providers = AsyncMock(return_value={
        "link": "https://www.themoviedb.org/movie/438631/watch",
        "categories": {
            "streaming": [],
            "free": [],
            "rent": [{"name": "Apple TV"}],
            "buy": [{"name": "Apple TV", "current_price": "$4.99", "original_price": "$14.99", "is_on_sale": True}],
        },
        "is_free_streaming": False,
        "is_on_sale": True,
        "buy_original_price": "$14.99",
        "buy_current_price": "$4.99",
    })
    mock_tmdb.get_movie_release_info = AsyncMock(return_value={})
    mock_tmdb.get_recommendations = AsyncMock(return_value=[])

    # Streaming recommendation must NOT invent a "$3.99" rental price or reuse simulated buy price as rental
    rec = await AiAgentService.generate_streaming_recommendation(uid, repo, mock_tmdb)
    assert rec is not None
    assert rec["price"] is None
    assert "$3.99" not in rec["details_text"]
    assert "$4.99" not in rec["details_text"]

    # Briefing evaluation must NOT emit fabricated price_drop updates
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        briefing = await BriefingService.evaluate_startup_briefing(uid, repo, mock_tmdb, session_id="pricing_audit_1", force_refresh=True)
    for upd in briefing.get("updates", []):
        assert upd.get("type") != "price_drop"
