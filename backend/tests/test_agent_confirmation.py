"""Regression tests ensuring EVERY AI mutation respects propose_actions=True without pre-confirmation DB writes."""

from unittest.mock import AsyncMock, patch

import pytest

from app.services.agent_service import AiAgentService


@pytest.fixture
def seed_fight_club(client):
    from app.main import app

    repo = app.state.watchlist_repo
    uid = "local_test_user"
    repo.add_item(
        uid, "movie", 550, "Fight Club", "/fc.jpg", "1999-10-15",
        status="queue", user_rating=5, target_rental_price=3.99,
    )
    mock_tmdb = AsyncMock()

    async def fake_search(query):
        q = query.lower()
        if "fight club" in q:
            return [{
                "id": 550, "title": "Fight Club", "media_type": "movie",
                "release_date": "1999-10-15", "poster_path": "/fc.jpg",
            }]
        if "dune" in q:
            return [{
                "id": 438631, "title": "Dune", "media_type": "movie",
                "release_date": "2021-10-22", "poster_path": "/dune.jpg",
            }]
        if "matrix" in q:
            return [
                {"id": 603, "title": "The Matrix", "media_type": "movie", "release_date": "1999-03-31", "poster_path": "/m1.jpg"},
                {"id": 604, "title": "The Matrix Reloaded", "media_type": "movie", "release_date": "2003-05-15", "poster_path": "/m2.jpg"},
            ]
        return []

    mock_tmdb.search = AsyncMock(side_effect=fake_search)
    app.state.tmdb = mock_tmdb
    return client, repo, uid


def test_reproduction_remove_from_queue_respects_propose_actions(seed_fight_club):
    client, repo, uid = seed_fight_club
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post(
            "/api/agent/chat",
            json={"message": "Remove Fight Club from my queue", "propose_actions": True},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["actions_taken"] == []
    assert len(body["proposed_actions"]) == 1
    prop = body["proposed_actions"][0]
    assert prop["action"] == "remove_item"
    assert prop["tmdb_id"] == 550
    assert prop["media_type"] == "movie"
    assert prop["destructive"] is True
    # Neither watchlist nor rated_movies was mutated before confirmation
    assert repo.get_item(uid, "movie", 550) is not None
    assert len(repo.list_rated_movies(uid)) == 1
    assert "confirm" in body["message"]["content"].lower()
    assert body["message"]["actions"] == []


@pytest.mark.parametrize("prompt,expected_action,expected_destructive", [
    ("Delete rating for Fight Club", "delete_rating", True),
    ("Remove Fight Club from my queue", "remove_item", True),
    ("Mark Fight Club as dropped", "remove_item", True),
    ("Mark Fight Club as watching", "update_status", False),
    ("Mark Fight Club as owned on Blu-ray", "update_status", False),
    ("Remove price alert for Fight Club", "update_monitoring", False),
    ("Monitor Dune and let me know when the rental price drops below $3.", "add_monitoring", False),
    ("Rate Dune 4 stars", "rate_movie", False),
])
def test_every_single_mutation_respects_propose_actions(seed_fight_club, prompt, expected_action, expected_destructive):
    client, repo, uid = seed_fight_club
    before_items = repo.list_items(uid)
    before_ratings = repo.list_rated_movies(uid)

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post("/api/agent/chat", json={"message": prompt, "propose_actions": True})

    assert res.status_code == 200
    body = res.json()
    assert body["actions_taken"] == []
    assert any(p["action"] == expected_action for p in body["proposed_actions"]), body
    matching = next(p for p in body["proposed_actions"] if p["action"] == expected_action)
    assert bool(matching.get("destructive")) is expected_destructive
    assert body["message"]["actions"] == []
    # DB remains completely unchanged
    assert repo.list_items(uid) == before_items
    assert repo.list_rated_movies(uid) == before_ratings


def test_combined_instructions_preserve_multiple_compatible_proposals(seed_fight_club):
    client, repo, uid = seed_fight_club
    before_items = repo.list_items(uid)
    before_ratings = repo.list_rated_movies(uid)

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res1 = client.post("/api/agent/chat", json={
            "message": "Mark Fight Club as owned on Blu-ray and rate it 5 stars",
            "propose_actions": True,
        })
    assert res1.status_code == 200
    b1 = res1.json()
    assert b1["actions_taken"] == []
    actions1 = {p["action"] for p in b1["proposed_actions"]}
    assert "rate_movie" in actions1
    assert "update_status" in actions1
    status_prop = next(p for p in b1["proposed_actions"] if p["action"] == "update_status")
    assert status_prop["is_owned"] is True
    assert status_prop["owned_format"] == "hard_copy"
    assert repo.list_items(uid) == before_items
    assert repo.list_rated_movies(uid) == before_ratings

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res2 = client.post("/api/agent/chat", json={
            "message": "Rate Dune 4 stars and monitor it under $3",
            "propose_actions": True,
        })
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["actions_taken"] == []
    actions2 = {p["action"] for p in b2["proposed_actions"]}
    assert "rate_movie" in actions2
    assert "add_monitoring" in actions2
    mon_prop = next(p for p in b2["proposed_actions"] if p["action"] == "add_monitoring")
    assert mon_prop["target_rental_price"] == 3.0
    assert repo.list_items(uid) == before_items
    assert repo.list_rated_movies(uid) == before_ratings


def test_pronoun_and_series_requests_respect_propose_actions(seed_fight_club):
    client, repo, uid = seed_fight_club
    repo.add_chat_message(
        uid, "assistant", "1. *The Matrix* 2. *The Matrix Reloaded*",
        actions=[{"action": "movie_search", "query": "matrix", "results": [
            {"title": "The Matrix"}, {"title": "The Matrix Reloaded"}
        ]}],
    )
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res_pronoun = client.post("/api/agent/chat", json={
            "message": "Yes add those to my queue",
            "propose_actions": True,
        })
    assert res_pronoun.status_code == 200
    assert res_pronoun.json()["actions_taken"] == []
    assert len(res_pronoun.json()["proposed_actions"]) == 2
    assert repo.get_item(uid, "movie", 603) is None

    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res_series = client.post("/api/agent/chat", json={
            "message": "Add the Matrix series to my watched list and rate them 5",
            "propose_actions": True,
        })
    assert res_series.status_code == 200
    assert res_series.json()["actions_taken"] == []
    assert len(res_series.json()["proposed_actions"]) == 2
    assert repo.get_item(uid, "movie", 603) is None
    assert len(repo.list_rated_movies(uid)) == 1


def test_legacy_default_propose_actions_false_still_executes(seed_fight_club):
    client, repo, uid = seed_fight_club
    with patch("app.services.agent_service.ENABLE_AI_CALLS", False):
        res = client.post("/api/agent/chat", json={"message": "Remove Fight Club from my queue"})
    assert res.status_code == 200
    assert len(res.json()["actions_taken"]) == 1
    assert res.json()["actions_taken"][0]["action"] == "remove_item"
    assert repo.get_item(uid, "movie", 550) is None
