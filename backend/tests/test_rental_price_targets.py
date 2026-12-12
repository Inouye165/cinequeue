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


# ---------------------------------------------------------------------------
# Intent Recognition & track_price_drops Enforcement Regression Suite
# ---------------------------------------------------------------------------


def _load_frontend_agent_suggestions() -> list[str]:
    from pathlib import Path
    import re

    tsx_path = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "AgentModal.tsx"
    src = tsx_path.read_text(encoding="utf-8")
    const_match = re.search(r'export\s+const\s+RENTAL_PRICE_SUGGESTION\s*=\s*"([^"]+)"', src)
    rental_const = const_match.group(1) if const_match else None
    arr_match = re.search(r"(?:export\s+)?const\s+(?:AGENT_)?SUGGESTIONS(?:\s*:\s*[^=]+)?\s*=\s*\[([\s\S]*?)\];", src)
    assert arr_match is not None, "Could not locate SUGGESTIONS array in frontend/src/components/AgentModal.tsx"
    items: list[str] = []
    for raw_line in arr_match.group(1).splitlines():
        line = raw_line.strip().rstrip(",")
        if not line or line.startswith("//"):
            continue
        if line == "RENTAL_PRICE_SUGGESTION" and rental_const:
            items.append(rental_const)
            continue
        str_match = re.match(r'^"([^"]+)"$', line)
        if str_match:
            items.append(str_match.group(1))
    assert len(items) == 5, f"Expected 5 UI suggestions in AgentModal.tsx, got {items}"
    return items


@pytest.mark.parametrize(
    ("prompt", "expected_title", "expected_price"),
    [
        ("Save a $4 rental price target for Oppenheimer", "Oppenheimer", 4.0),
        ("Set a rental price target for Oppenheimer to $4", "Oppenheimer", 4.0),
        ("Monitor Dune for under $3", "Dune", 3.0),
        ("Save a $2.50 rental target for Dune: Part Two", "Dune: Part Two", 2.5),
        ("Save a $3 rental price target for 1917", "1917", 3.0),
        ("Save a $4 rental price target for Blade Runner 2049", "Blade Runner 2049", 4.0),
        ("save a $3.50 rental price target for Ocean's Eleven!", "Ocean's Eleven", 3.5),
        ("Update Dr. Strangelove's rental price target to $3.00", "Dr. Strangelove", 3.0),
        ("Save a $3.99 rental price target for E.T.", "E.T.", 3.99),
        ("Set a rental target for 2001: A Space Odyssey at $4.50", "2001: A Space Odyssey", 4.5),
        ("Save a rental price target of $4 for Oppenheimer.", "Oppenheimer", 4.0),
        ("Monitor The Godfather: Part II when rental price drops below 3.25", "The Godfather: Part II", 3.25),
    ],
)
@pytest.mark.asyncio
async def test_rental_price_intent_variations_and_title_numbers_propose_without_mutating(client, prompt, expected_title, expected_price):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.save_agent_settings(uid, {"track_price_drops": True})

    ext_title, ext_price = AiAgentService._extract_title_and_price(prompt)
    assert ext_title is not None and ext_title.lower() == expected_title.lower()
    assert ext_price == pytest.approx(expected_price)

    searched: list[str] = []

    async def fake_search(query: str):
        searched.append(query)
        return [{
            "id": 872585 if "oppenheimer" in query.lower() else 500001,
            "title": expected_title,
            "media_type": "movie",
            "release_date": "2023-07-19",
            "poster_path": "/poster.jpg",
        }]

    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(side_effect=fake_search)
    app.state.tmdb = mock_tmdb

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post("/api/agent/chat", json={"message": prompt, "propose_actions": True})
    assert res.status_code == 200
    body = res.json()
    assert len(searched) == 1
    assert expected_title.lower() in searched[0].lower()
    assert body["actions_taken"] == []
    assert len(body["proposed_actions"]) == 1
    prop = body["proposed_actions"][0]
    assert prop["action"] == "add_monitoring"
    assert prop["title"] == expected_title
    assert prop["status"] == "following"
    assert prop["target_rental_price"] == pytest.approx(expected_price)
    # Cancellation / unconfirmed state leaves DB completely unchanged
    assert repo.list_items(uid) == []


@pytest.mark.parametrize(
    "prompt",
    [
        "Save a $4 rental price target",
        "Save a $4 rental price target for",
        "Save a $4 rental price target for the movie",
        "Save a $4 rental price target for ???",
        "Set a rental price target for a to $4",
        "Save a $4 rental price target for monitored shows",
    ],
)
@pytest.mark.asyncio
async def test_rental_price_missing_or_invalid_titles_do_not_search_or_propose(client, prompt):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.save_agent_settings(uid, {"track_price_drops": True})

    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(return_value=[])
    app.state.tmdb = mock_tmdb

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post("/api/agent/chat", json={"message": prompt, "propose_actions": True})
    assert res.status_code == 200
    body = res.json()
    mock_tmdb.search.assert_not_called()
    assert body["proposed_actions"] == []
    assert body["actions_taken"] == []
    assert repo.list_items(uid) == []


@pytest.mark.parametrize(
    "prompt",
    [
        "Save a $0 rental price target for Oppenheimer",
        "Save a -$5 rental price target for Oppenheimer",
        "Save a $-5 rental price target for Oppenheimer",
        "Save a $1500 rental price target for Oppenheimer",
        "Save a $3.999 rental price target for Oppenheimer",
        "Monitor Dune for under $1000",
    ],
)
@pytest.mark.asyncio
async def test_invalid_monetary_values_reject_without_unpriced_fallback_or_db_write(client, prompt):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.save_agent_settings(uid, {"track_price_drops": True})

    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(return_value=[{
        "id": 872585,
        "title": "Oppenheimer",
        "media_type": "movie",
        "release_date": "2023-07-19",
        "poster_path": "/opp.jpg",
    }])
    app.state.tmdb = mock_tmdb

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post("/api/agent/chat", json={"message": prompt, "propose_actions": True})
    assert res.status_code == 200
    body = res.json()
    assert body["proposed_actions"] == []
    assert body["actions_taken"] == []
    mock_tmdb.search.assert_not_called()
    assert repo.list_items(uid) == []
    assert "$0.01" in body["message"]["content"]
    assert "$999.99" in body["message"]["content"]


@pytest.mark.parametrize(
    "prompt",
    [
        "Oppenheimer made $950 million at the box office",
        "I paid $15 for popcorn at the theater",
        "Tickets were $18 last night",
        "Is Oppenheimer worth $4 to rent?",
        "I watched Dune and spent $15 on snacks",
    ],
)
@pytest.mark.asyncio
async def test_conversational_dollar_mentions_do_not_trigger_rental_price_proposals(client, prompt):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.save_agent_settings(uid, {"track_price_drops": True})

    ext_title, ext_price = AiAgentService._extract_title_and_price(prompt)
    assert ext_price is None

    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(return_value=[{
        "id": 872585,
        "title": "Oppenheimer",
        "media_type": "movie",
        "release_date": "2023-07-19",
        "poster_path": "/opp.jpg",
    }])
    app.state.tmdb = mock_tmdb

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post("/api/agent/chat", json={"message": prompt, "propose_actions": True})
    assert res.status_code == 200
    body = res.json()
    assert body["proposed_actions"] == []
    assert body["actions_taken"] == []
    assert repo.list_items(uid) == []


@pytest.mark.asyncio
async def test_all_clickable_frontend_suggestions_work_as_intended(client):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    suggestions = _load_frontend_agent_suggestions()
    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.clear_all(uid)
    repo.save_agent_settings(uid, {"track_price_drops": True})

    # Seed 1 rated movie and 1 monitored movie for suggestions 2 and 4
    repo.rate_movie(uid, "movie", 603, "The Matrix", "/matrix.jpg", "1999-03-31", 5)
    repo.add_item(uid, "tv", 95396, "Severance", "/sev.jpg", "2022-02-18", status="following")

    mock_tmdb = AsyncMock()
    mock_tmdb.trending = AsyncMock(return_value=[
        {"id": 101 + i, "media_type": "movie", "title": f"Trending {i}", "release_date": "2024-01-01", "overview": "Great film.", "poster_path": f"/t{i}.jpg"}
        for i in range(6)
    ])
    mock_tmdb.get_watch_providers = AsyncMock(return_value={
        "link": "https://www.themoviedb.org/movie/101/watch",
        "categories": {"streaming": [], "free": [{"name": "Tubi"}], "rent": [], "buy": []},
        "is_free_streaming": True,
    })
    mock_tmdb.search = AsyncMock(return_value=[{
        "id": 872585,
        "title": "Oppenheimer",
        "media_type": "movie",
        "release_date": "2023-07-19",
        "poster_path": "/opp.jpg",
    }])
    mock_tmdb.get_recommendations = AsyncMock(return_value=[])
    app.state.tmdb = mock_tmdb

    # 1) Quiz suggestion
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_quiz = client.post("/api/agent/chat", json={"message": suggestions[0], "propose_actions": True})
    assert r_quiz.status_code == 200
    assert r_quiz.json()["proposed_actions"] == []
    assert any(a["action"] == "movie_quiz" and len(a["movies"]) == 5 for a in r_quiz.json()["actions_taken"])

    # 2) Rated movies suggestion
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_rated = client.post("/api/agent/chat", json={"message": suggestions[1], "propose_actions": True})
    assert r_rated.status_code == 200
    assert r_rated.json()["proposed_actions"] == []
    assert "The Matrix" in r_rated.json()["message"]["content"]

    # 3) Free streaming suggestion
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_stream = client.post("/api/agent/chat", json={"message": suggestions[2], "propose_actions": True})
    assert r_stream.status_code == 200
    assert r_stream.json()["proposed_actions"] == []
    assert any(a["action"] == "streaming_recommendation" for a in r_stream.json()["actions_taken"])

    # 4) Monitored shows updates suggestion
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_monitored = client.post("/api/agent/chat", json={"message": suggestions[3], "propose_actions": True})
    assert r_monitored.status_code == 200
    assert r_monitored.json()["proposed_actions"] == []
    assert r_monitored.json()["actions_taken"] == []
    assert "Severance" in r_monitored.json()["message"]["content"]

    # 5) Rental price target suggestion ("Save a $4 rental price target for Oppenheimer")
    assert suggestions[4] == "Save a $4 rental price target for Oppenheimer"
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_price = client.post("/api/agent/chat", json={"message": suggestions[4], "propose_actions": True})
    assert r_price.status_code == 200
    b_price = r_price.json()
    assert b_price["actions_taken"] == []
    assert len(b_price["proposed_actions"]) == 1
    assert b_price["proposed_actions"][0]["action"] == "add_monitoring"
    assert b_price["proposed_actions"][0]["title"] == "Oppenheimer"
    assert b_price["proposed_actions"][0]["target_rental_price"] == pytest.approx(4.0)
    assert repo.get_item(uid, "movie", 872585) is None


@pytest.mark.parametrize("backend_kind", ["sqlite", "firestore"])
def test_track_price_drops_setting_persists_across_backends_and_accounts(tmp_path, monkeypatch, backend_kind):
    from unittest.mock import patch
    from app.firestore_repo import FirestoreWatchlistRepository
    from tests.test_clear_all_parity import _FakeFirestoreDb, _transactional

    if backend_kind == "sqlite":
        monkeypatch.setattr("app.sqlite_repo.DB_PATH", tmp_path / "settings_parity.db")
        monkeypatch.setattr("app.sqlite_repo.DATA_DIR", tmp_path)
        repo = SqliteWatchlistRepository()
        assert repo.get_agent_settings("user_a")["track_price_drops"] is True
        repo.save_agent_settings("user_a", {"track_price_drops": False})
        repo.save_agent_settings("user_b", {"track_price_drops": True})

        reloaded_repo = SqliteWatchlistRepository()
        assert reloaded_repo.get_agent_settings("user_a")["track_price_drops"] is False
        assert reloaded_repo.get_agent_settings("user_b")["track_price_drops"] is True

        repo.save_agent_settings("user_a", {"track_price_drops": True})
        assert SqliteWatchlistRepository().get_agent_settings("user_a")["track_price_drops"] is True
        repo.save_agent_settings("user_a", {"track_price_drops": False})
        assert SqliteWatchlistRepository().get_agent_settings("user_a")["track_price_drops"] is False
    else:
        fake_db = _FakeFirestoreDb()
        with patch("app.firestore_repo.firestore.Client", return_value=fake_db), \
             patch("app.firestore_repo.firestore.transactional", _transactional), \
             patch("app.firestore_repo.firestore.Query") as mock_q:
            mock_q.DESCENDING = "DESCENDING"
            repo = FirestoreWatchlistRepository(project="settings-parity-test")
            assert repo.get_agent_settings("user_a")["track_price_drops"] is True
            repo.save_agent_settings("user_a", {"track_price_drops": False})
            repo.save_agent_settings("user_b", {"track_price_drops": True})

            reloaded_repo = FirestoreWatchlistRepository(project="settings-parity-test")
            assert reloaded_repo.get_agent_settings("user_a")["track_price_drops"] is False
            assert reloaded_repo.get_agent_settings("user_b")["track_price_drops"] is True

            repo.save_agent_settings("user_a", {"track_price_drops": True})
            assert FirestoreWatchlistRepository(project="settings-parity-test").get_agent_settings("user_a")["track_price_drops"] is True
            repo.save_agent_settings("user_a", {"track_price_drops": False})
            assert FirestoreWatchlistRepository(project="settings-parity-test").get_agent_settings("user_a")["track_price_drops"] is False


@pytest.mark.parametrize("propose_flag", [True, False])
@pytest.mark.asyncio
async def test_track_price_drops_disabled_enforces_rules_across_propose_and_legacy_modes(client, propose_flag):
    from unittest.mock import AsyncMock, patch
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    other_uid = "other_enabled_user"
    repo.clear_all(uid)
    repo.clear_all(other_uid)

    # Pre-save $3.00 rental price target on Dune and disable setting for uid
    repo.add_item(uid, "movie", 438631, "Dune", "/dune.jpg", "2021-10-22", status="following", target_rental_price=3.0)
    res_set = client.post("/api/agent/settings", json={"track_price_drops": False})
    assert res_set.status_code == 200
    assert res_set.json()["track_price_drops"] is False
    assert client.get("/api/agent/settings").json()["track_price_drops"] is False

    # Other user keeps setting enabled (account isolation)
    repo.save_agent_settings(other_uid, {"track_price_drops": True})

    searched_titles: list[str] = []

    async def fake_search(q: str):
        searched_titles.append(q)
        if "oppenheimer" in q.lower():
            return [{"id": 872585, "title": "Oppenheimer", "media_type": "movie", "release_date": "2023-07-19", "poster_path": "/opp.jpg"}]
        return [{"id": 438631, "title": "Dune", "media_type": "movie", "release_date": "2021-10-22", "poster_path": "/dune.jpg"}]

    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(side_effect=fake_search)
    app.state.tmdb = mock_tmdb

    # Seed chat history mentioning Oppenheimer to verify pronoun Section 0 doesn't silently queue-add
    repo.add_chat_message(uid, "assistant", "You might like *Oppenheimer*!")

    # 1) Pure rental price target requests while disabled: no search, no proposals, no mutations, no substitute add, plain explanation
    for prompt in [
        "Save a $4 rental price target for Oppenheimer",
        "Set a rental price target for Oppenheimer to $4",
        "Monitor Dune for under $3",
        "Save a $4 rental price target for it",
    ]:
        searched_titles.clear()
        with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
            res = client.post("/api/agent/chat", json={"message": prompt, "propose_actions": propose_flag})
        assert res.status_code == 200
        body = res.json()
        assert body["proposed_actions"] == []
        assert body["actions_taken"] == []
        assert searched_titles == []
        reply_lower = body["message"]["content"].lower()
        assert "disabled" in reply_lower
        assert "save rental price targets" in reply_lower or "settings" in reply_lower
        assert "live" not in reply_lower or "not" in reply_lower
    assert repo.get_item(uid, "movie", 872585) is None
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # Account isolation check via AiAgentService on other_uid (enabled)
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        enabled_res = await AiAgentService.process_chat(
            other_uid, "Save a $4 rental price target for Oppenheimer", repo, mock_tmdb, propose_actions=True
        )
    assert len(enabled_res["proposed_actions"]) == 1
    assert enabled_res["proposed_actions"][0]["target_rental_price"] == 4.0

    # 2) Unrelated rating, ownership, and unpriced monitoring continue working and preserve existing $3 target
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_rate = client.post("/api/agent/chat", json={"message": "Rate Dune 5 stars", "propose_actions": propose_flag})
    assert r_rate.status_code == 200
    rate_list = r_rate.json()["proposed_actions"] if propose_flag else r_rate.json()["actions_taken"]
    assert len(rate_list) == 1 and rate_list[0]["action"] == "rate_movie"
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # 3) Combined instruction: Rate + disabled price target -> rate succeeds/proposes, price omitted + explained
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_combo_rate = client.post(
            "/api/agent/chat",
            json={"message": "Rate Dune 4 stars and save a $2.50 rental price target for it", "propose_actions": propose_flag},
        )
    assert r_combo_rate.status_code == 200
    combo_list = r_combo_rate.json()["proposed_actions"] if propose_flag else r_combo_rate.json()["actions_taken"]
    assert [a["action"] for a in combo_list] == ["rate_movie"]
    assert "disabled" in r_combo_rate.json()["message"]["content"].lower()
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # 4) Combined instruction: Ownership + disabled price target
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_combo_own = client.post(
            "/api/agent/chat",
            json={"message": "Mark Dune as owned on Blu-ray and save a $2.50 rental price target for it", "propose_actions": propose_flag},
        )
    assert r_combo_own.status_code == 200
    own_list = r_combo_own.json()["proposed_actions"] if propose_flag else r_combo_own.json()["actions_taken"]
    assert [a["action"] for a in own_list] == ["update_status"]
    assert "disabled" in r_combo_own.json()["message"]["content"].lower()
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # 5) Combined instruction: Explicit queue add + disabled price target -> queue allowed without price, preserves $3.00
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_combo_q = client.post(
            "/api/agent/chat",
            json={"message": "Add Dune to my queue and save a $2.50 rental price target", "propose_actions": propose_flag},
        )
    assert r_combo_q.status_code == 200
    q_list = r_combo_q.json()["proposed_actions"] if propose_flag else r_combo_q.json()["actions_taken"]
    assert [a["action"] for a in q_list] == ["add_monitoring"]
    assert "target_rental_price" not in q_list[0]
    assert "disabled" in r_combo_q.json()["message"]["content"].lower()
    assert repo.get_item(uid, "movie", 438631)["target_rental_price"] == 3.0

    # 6) Explicit target removal remains permitted even when Save Rental Price Targets is disabled
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_clear = client.post(
            "/api/agent/chat",
            json={"message": "Clear rental price target for Dune", "propose_actions": propose_flag},
        )
    assert r_clear.status_code == 200
    clear_list = r_clear.json()["proposed_actions"] if propose_flag else r_clear.json()["actions_taken"]
    assert len(clear_list) == 1 and clear_list[0]["clear_target_rental_price"] is True
    if not propose_flag:
        assert repo.get_item(uid, "movie", 438631)["target_rental_price"] is None

    # 7) Re-enable setting and verify Oppenheimer suggestion works immediately
    assert client.post("/api/agent/settings", json={"track_price_drops": True}).status_code == 200
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        r_reenabled = client.post(
            "/api/agent/chat",
            json={"message": "Save a $4 rental price target for Oppenheimer", "propose_actions": True},
        )
    assert r_reenabled.status_code == 200
    assert len(r_reenabled.json()["proposed_actions"]) == 1
    assert r_reenabled.json()["proposed_actions"][0]["target_rental_price"] == 4.0
