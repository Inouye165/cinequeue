"""Integration tests executed against the live Firebase Firestore Emulator."""

from concurrent.futures import ThreadPoolExecutor
import os
import pytest

from app.firestore_repo import FirestoreWatchlistRepository
from app.repository import UNSET

pytestmark = pytest.mark.skipif(
    not os.environ.get("FIRESTORE_EMULATOR_HOST"),
    reason="Set FIRESTORE_EMULATOR_HOST to run live Firestore emulator tests",
)


@pytest.fixture
def emu_repo():
    repo = FirestoreWatchlistRepository(project="demo-cinequeue-test")
    for uid in ("emu_u1", "emu_u2", "emu_big"):
        repo.clear_all(uid)
    yield repo
    for uid in ("emu_u1", "emu_u2", "emu_big"):
        repo.clear_all(uid)


def test_emulator_atomic_writes_and_rating_preservation_and_removal(emu_repo):
    uid = "emu_u1"
    # Rate before adding to watchlist -> standalone rating
    emu_repo.rate_movie(uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15", 4)
    assert emu_repo.list_rated_movies(uid)[0]["rating"] == 4

    # Add without rating preserves existing 4-star rating across watchlist, rated_movies & snapshot
    added = emu_repo.add_item(uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15", status="queue")
    assert added["user_rating"] == 4
    assert emu_repo.get_item(uid, "movie", 550)["user_rating"] == 4
    assert emu_repo.list_rated_movies(uid)[0]["rating"] == 4
    assert emu_repo.sync_snapshot(uid)[0]["rating"] == 4

    # Explicit rating replacement (4 -> 5) and explicit removal (0)
    emu_repo.update_item(uid, "movie", 550, user_rating=5)
    assert emu_repo.list_rated_movies(uid)[0]["rating"] == 5
    emu_repo.update_item(uid, "movie", 550, user_rating=0)
    assert emu_repo.get_item(uid, "movie", 550)["user_rating"] == 0
    assert emu_repo.list_rated_movies(uid) == []

    # Rate then delete_rated_movie clears rating from both stores while preserving watchlist item
    emu_repo.rate_movie(uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15", 3)
    assert emu_repo.delete_rated_movie(uid, "movie", 550) is True
    assert emu_repo.get_item(uid, "movie", 550)["user_rating"] == 0
    assert emu_repo.list_rated_movies(uid) == []


def test_emulator_concurrent_updates_and_transaction_retries(emu_repo):
    from google.api_core.exceptions import Aborted

    uid = "emu_u1"
    emu_repo.add_item(uid, "movie", 603, "The Matrix", None, None, status="queue")

    # 1) Real concurrent writers (rating update + unrelated status/ownership update) on same doc
    def rate_worker():
        emu_repo.rate_movie(uid, "movie", 603, "The Matrix", None, None, 4)

    def meta_worker():
        emu_repo.update_item(uid, "movie", 603, status="following", is_owned=True, owned_format="hard_copy")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(rate_worker)
        f2 = pool.submit(meta_worker)
        f1.result()
        f2.result()

    watch_item = emu_repo.get_item(uid, "movie", 603)
    rated_item = emu_repo.list_rated_movies(uid)[0]
    snap = emu_repo.sync_snapshot(uid)[0]
    assert watch_item["user_rating"] == rated_item["rating"] == snap["rating"] == 4
    assert watch_item["is_owned"] is True

    # 2) Explicit Firestore transaction retry when a commit aborts on attempt 1
    tx_factory = emu_repo._db.transaction
    commit_attempts = {"count": 0}

    def retrying_tx():
        tx = tx_factory()
        orig_commit = tx._commit

        def wrapped_commit():
            commit_attempts["count"] += 1
            if commit_attempts["count"] == 1:
                tx._rollback()
                raise Aborted("Simulated contention retry on attempt 1")
            return orig_commit()

        tx._commit = wrapped_commit
        return tx

    emu_repo._db.transaction = retrying_tx
    try:
        emu_repo.rate_movie(uid, "movie", 603, "The Matrix", None, None, 5)
    finally:
        emu_repo._db.transaction = tx_factory

    assert commit_attempts["count"] == 2
    assert emu_repo.get_item(uid, "movie", 603)["user_rating"] == 5
    assert emu_repo.list_rated_movies(uid)[0]["rating"] == 5


def test_emulator_rental_target_preserve_replace_clear_and_account_isolation(emu_repo):
    emu_repo.add_item("emu_u1", "movie", 438631, "Dune", None, None, status="following", target_rental_price=3.0)
    emu_repo.add_item("emu_u2", "movie", 438631, "Dune", None, None, status="queue", target_rental_price=5.0)

    # Unrelated update with UNSET preserves $3.00 for emu_u1 without touching emu_u2
    emu_repo.update_item("emu_u1", "movie", 438631, status="queue", is_owned=True, owned_format="hard_copy", target_rental_price=UNSET)
    u1_item = emu_repo.get_item("emu_u1", "movie", 438631)
    assert u1_item["target_rental_price"] == 3.0
    assert u1_item["is_owned"] is True
    assert emu_repo.get_item("emu_u2", "movie", 438631)["target_rental_price"] == 5.0

    # Replace $3 -> $2.50 then explicit clear
    emu_repo.update_item("emu_u1", "movie", 438631, target_rental_price=2.5)
    assert emu_repo.get_item("emu_u1", "movie", 438631)["target_rental_price"] == 2.5
    emu_repo.update_item("emu_u1", "movie", 438631, target_rental_price=None)
    assert emu_repo.get_item("emu_u1", "movie", 438631)["target_rental_price"] is None
    assert emu_repo.get_item("emu_u2", "movie", 438631)["target_rental_price"] == 5.0


def test_emulator_sync_receipt_idempotency_conflict_and_batched_clear_all(emu_repo):
    uid = "emu_u1"
    op1 = {
        "operationId": "emu-op-1",
        "entityId": "movie_101",
        "operationType": "upsert",
        "baseRevision": "absent",
        "payload": {
            "tmdbId": 101,
            "mediaType": "movie",
            "title": "Arrival",
            "status": "following",
            "targetRentalPrice": 3.0,
            "rating": 5,
        },
    }
    first = emu_repo.apply_sync_operation(uid, op1)
    assert "applied" in first
    # Idempotent replay returns identical result
    assert emu_repo.apply_sync_operation(uid, op1) == first

    # Reusing same operationId with altered payload raises ValueError
    altered = {**op1, "payload": {**op1["payload"], "rating": 1}}
    with pytest.raises(ValueError, match="different content"):
        emu_repo.apply_sync_operation(uid, altered)

    # Stale baseRevision produces conflict without overwriting server
    stale = {
        "operationId": "emu-op-stale",
        "entityId": "movie_101",
        "operationType": "upsert",
        "baseRevision": "absent",
        "payload": {"tmdbId": 101, "mediaType": "movie", "title": "Arrival", "status": "queue", "rating": 1},
    }
    conflict = emu_repo.apply_sync_operation(uid, stale)
    assert "conflict" in conflict
    assert conflict["conflict"]["remote"]["rating"] == 5
    assert conflict["conflict"]["remote"]["targetRentalPrice"] == 3.0

    # Unrelated preferences/chat are preserved while >500 items clear in batches cleanly
    emu_repo.save_agent_settings("emu_big", {"location": "Boston"})
    emu_repo.add_chat_message("emu_big", "user", "Keep me")
    # Seed 520 sync operations (creates 520 watchlist + 520 receipts = 1040 docs, crossing batch limit)
    for i in range(1, 521):
        emu_repo.apply_sync_operation(
            "emu_big",
            {
                "operationId": f"big-op-{i}",
                "entityId": f"movie_{i}",
                "operationType": "upsert",
                "baseRevision": "absent",
                "payload": {"tmdbId": i, "mediaType": "movie", "title": f"Big {i}", "status": "queue"},
            },
        )
    assert len(emu_repo.list_items("emu_big")) == 520
    emu_repo.clear_all("emu_big")
    assert emu_repo.list_items("emu_big") == []
    assert emu_repo.list_rated_movies("emu_big") == []
    assert emu_repo.sync_snapshot("emu_big") == []
    assert emu_repo.get_agent_settings("emu_big")["location"] == "Boston"
    assert len(emu_repo.list_chat_messages("emu_big")) == 1


@pytest.mark.asyncio
async def test_emulator_agent_settings_track_price_drops_isolation_and_enforcement(emu_repo):
    from unittest.mock import AsyncMock, patch
    from app.services.agent_service import AiAgentService

    emu_repo.save_agent_settings("emu_u1", {"track_price_drops": False})
    emu_repo.save_agent_settings("emu_u2", {"track_price_drops": True})
    emu_repo.add_item("emu_u1", "movie", 438631, "Dune", None, None, status="following", target_rental_price=3.0)

    assert emu_repo.get_agent_settings("emu_u1")["track_price_drops"] is False
    assert emu_repo.get_agent_settings("emu_u2")["track_price_drops"] is True

    mock_tmdb = AsyncMock()
    mock_tmdb.search = AsyncMock(return_value=[{
        "id": 872585,
        "title": "Oppenheimer",
        "media_type": "movie",
        "release_date": "2023-07-19",
        "poster_path": "/opp.jpg",
    }])

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        disabled_prop = await AiAgentService.process_chat(
            "emu_u1", "Save a $4 rental price target for Oppenheimer", emu_repo, mock_tmdb, propose_actions=True
        )
        disabled_legacy = await AiAgentService.process_chat(
            "emu_u1", "Set a rental price target for Oppenheimer to $4", emu_repo, mock_tmdb, propose_actions=False
        )
        enabled_prop = await AiAgentService.process_chat(
            "emu_u2", "Save a $4 rental price target for Oppenheimer", emu_repo, mock_tmdb, propose_actions=True
        )

    assert disabled_prop["proposed_actions"] == []
    assert disabled_legacy["actions_taken"] == []
    assert "disabled" in disabled_prop["message"]["content"].lower()
    assert emu_repo.get_item("emu_u1", "movie", 872585) is None
    assert emu_repo.get_item("emu_u1", "movie", 438631)["target_rental_price"] == 3.0

    assert len(enabled_prop["proposed_actions"]) == 1
    assert enabled_prop["proposed_actions"][0]["title"] == "Oppenheimer"
    assert enabled_prop["proposed_actions"][0]["target_rental_price"] == 4.0
