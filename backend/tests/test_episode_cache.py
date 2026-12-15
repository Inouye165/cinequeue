"""Tests for the two-layer shared episode cache, single-flight concurrency, TTL compliance, and BYOK isolation."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from app.episode_cache_models import (
    EXTERNAL_METADATA_TTL_DAYS,
    build_canonical_key,
    is_external_metadata_fresh,
    normalize_canonical_key,
    parse_iso_utc,
    to_iso_utc,
)
from app.episode_cache_repo import (
    FirestoreEpisodeCacheRepository,
    InMemoryEpisodeCacheRepository,
)
from app.services.episode_cache_service import EpisodeCacheService, EpisodeFetchError, EpisodeKeyError
from app.services.episode_metadata_provider import (
    CinequeueMetadataProvider,
    EpisodeQueryParams,
    ProviderEpisodePayload,
    SearchAndMetadataProvider,
)


class FakeProvider(SearchAndMetadataProvider):
    """Deterministic async provider spy for unit & concurrency tests."""

    def __init__(self) -> None:
        self.fetch_episode_calls: list[tuple[EpisodeQueryParams, str | None]] = []
        self.fetch_external_calls: list[tuple[EpisodeQueryParams, str | None]] = []
        self.fetch_delay_seconds: float = 0.0
        self.refresh_delay_seconds: float = 0.0
        self.next_episode_payload: ProviderEpisodePayload | None = None
        self.next_external_metadata: dict[str, Any] | None = None
        self.raise_on_fetch: Exception | None = None
        self.raise_on_refresh: Exception | None = None

    async def fetch_episode(
        self,
        query_params: EpisodeQueryParams,
        api_key: str | None = None,
    ) -> ProviderEpisodePayload | None:
        self.fetch_episode_calls.append((query_params, api_key))
        if self.fetch_delay_seconds > 0:
            await asyncio.sleep(self.fetch_delay_seconds)
        if self.raise_on_fetch is not None:
            raise self.raise_on_fetch
        if self.next_episode_payload is not None:
            return deepcopy(self.next_episode_payload)
        return ProviderEpisodePayload(
            canonical_key=query_params.canonical_key,
            show_id=1418,
            show_title="The Big Bang Theory",
            season_number=query_params.season_number,
            episode_number=query_params.episode_number,
            episode_title="The Fuzzy Boots Corollary",
            air_date="2007-10-08",
            extended_summary_own="Original CineQueue guide for Leonard asking Penny out and Sheldon analyzing social risk.",
            external_metadata={
                "synopsis": "Leonard asks Penny on a date after seeing her with another man.",
                "poster_url": "https://image.tmdb.org/t/p/w342/tbbt.jpg",
                "still_url": "https://image.tmdb.org/t/p/w780/s01e03.jpg",
                "streaming_providers": [{"name": "Max", "type": "streaming", "logo_url": None}],
                "citations_html": '<ul><li><a href="https://example.com/wiki">Source</a></li></ul>',
                "search_suggestions_html": '<div class="chips">Big Bang Theory S05E03</div>',
                "provider_name": "tmdb+gemini",
            },
        )

    async def fetch_external_metadata(
        self,
        query_params: EpisodeQueryParams,
        api_key: str | None = None,
    ) -> dict[str, Any] | None:
        self.fetch_external_calls.append((query_params, api_key))
        if self.refresh_delay_seconds > 0:
            await asyncio.sleep(self.refresh_delay_seconds)
        if self.raise_on_refresh is not None:
            raise self.raise_on_refresh
        if self.next_external_metadata is not None:
            return deepcopy(self.next_external_metadata)
        return {
            "synopsis": "Refreshed external synopsis.",
            "poster_url": "https://image.tmdb.org/t/p/w342/tbbt_new.jpg",
            "still_url": "https://image.tmdb.org/t/p/w780/s05e03_new.jpg",
            "streaming_providers": [{"name": "Max", "type": "streaming", "logo_url": None}],
            "citations_html": '<ul><li><a href="https://example.com/fresh">Fresh Citation</a></li></ul>',
            "search_suggestions_html": '<div class="chips">Updated suggestions</div>',
            "provider_name": "tmdb+gemini",
        }


def _make_fake_firestore_db():
    """Minimal in-memory Firestore fake implementing transactional get/set and path tracking."""

    class _Snap:
        def __init__(self, doc_id: str, value: Any) -> None:
            self.id = doc_id
            self._value = deepcopy(value)
            self.exists = value is not None

        def to_dict(self):
            return deepcopy(self._value)

    class _Tx:
        def __init__(self, db) -> None:
            self.db = db
            self.writes: list[tuple[tuple[str, ...], Any, bool]] = []
            self.snapshot: dict[tuple[str, ...], Any] | None = None
            self._id = 0
            self._read_only = False

        def _begin(self, retry_id=None):
            pass

        def _clean_up(self):
            pass

        def _rollback(self):
            pass

        @property
        def _max_attempts(self):
            return 3

        def _read_snapshot(self):
            assert not self.writes, "Firestore forbids reads after writes in a transaction"
            if self.snapshot is None:
                self.snapshot = deepcopy(self.db.documents)

        def set(self, ref, data, merge=False):
            self.writes.append((ref.path, deepcopy(data), merge))

        def _commit(self):
            self.commit()

        def commit(self):
            updated = deepcopy(self.db.documents)
            for path, data, merge in self.writes:
                if merge and path in updated and isinstance(updated[path], dict):
                    updated[path] = {**updated[path], **data}
                else:
                    updated[path] = data
            self.db.documents = updated

    class _Ref:
        def __init__(self, db, path: tuple[str, ...] = ()) -> None:
            self.db = db
            self.path = path

        def collection(self, name: str):
            return _Ref(self.db, (*self.path, name))

        def document(self, name: str):
            return _Ref(self.db, (*self.path, name))

        def get(self, *, transaction=None):
            doc_id = self.path[-1] if self.path else ""
            if transaction is not None:
                transaction._read_snapshot()
                self.db.reads.append(self.path)
                return _Snap(doc_id, transaction.snapshot.get(self.path))
            self.db.reads.append(self.path)
            return _Snap(doc_id, self.db.documents.get(self.path))

        def set(self, data, merge=False):
            if merge and self.path in self.db.documents and isinstance(self.db.documents[self.path], dict):
                self.db.documents[self.path] = {**self.db.documents[self.path], **deepcopy(data)}
            else:
                self.db.documents[self.path] = deepcopy(data)

    class _Db:
        def __init__(self) -> None:
            self.documents: dict[tuple[str, ...], Any] = {}
            self.reads: list[tuple[str, ...]] = []

        def collection(self, name: str):
            return _Ref(self, (name,))

        def transaction(self):
            return _Tx(self)

    return _Db()


def test_canonical_key_normalization():
    expected = "tv:the-big-bang-theory:s05e03"
    assert normalize_canonical_key("The Big Bang Theory S5E3") == expected
    assert normalize_canonical_key("tbbt s05e03") == expected
    assert normalize_canonical_key("big bang theory season 5 episode 3") == expected
    assert normalize_canonical_key("tv:the-big-bang-theory:s05e03") == expected
    assert normalize_canonical_key("tv:TBBT:s5e3") == expected
    assert normalize_canonical_key("The Big Bang Theory 5x03") == expected
    assert build_canonical_key("The Big Bang Theory", 5, 3) == expected

    with pytest.raises(ValueError):
        normalize_canonical_key("../etc/passwd")
    with pytest.raises(ValueError):
        normalize_canonical_key("show/with/slash s01e01")
    with pytest.raises(ValueError):
        normalize_canonical_key("not an episode")


async def test_fresh_cache_hit_zero_api_calls():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    repo = InMemoryEpisodeCacheRepository()
    provider = FakeProvider()
    service = EpisodeCacheService(repo, provider, clock=lambda: now)

    repo.upsert_episode(
        "tv:the-big-bang-theory:s05e03",
        {
            "canonical_key": "tv:the-big-bang-theory:s05e03",
            "show_id": 1418,
            "show_title": "The Big Bang Theory",
            "season_number": 5,
            "episode_number": 3,
            "episode_title": "The Pulled Groin Extrapolation",
            "air_date": "2011-09-29",
            "extended_summary_own": "CineQueue original guide for S05E03.",
            "created_at": to_iso_utc(now - timedelta(days=10)),
            "updated_at": to_iso_utc(now - timedelta(days=10)),
            "external_metadata": {
                "synopsis": "Fresh external synopsis.",
                "poster_url": "https://image.tmdb.org/t/p/w342/tbbt.jpg",
                "still_url": "https://image.tmdb.org/t/p/w780/s05e03.jpg",
                "streaming_providers": [{"name": "Max", "type": "streaming"}],
                "citations_html": '<ul><li><a href="https://example.com/1">Cite</a></li></ul>',
                "search_suggestions_html": "<div>Suggestions</div>",
                "provider_name": "tmdb+gemini",
                "fetched_at": to_iso_utc(now - timedelta(days=10)),
                "expires_at": to_iso_utc(now + timedelta(days=170)),
            },
        },
    )

    resp = await service.get_episode("The Big Bang Theory S5E3")
    assert resp["canonical_key"] == "tv:the-big-bang-theory:s05e03"
    assert resp["cache_status"] == "fresh"
    assert resp["extended_summary_own"] == "CineQueue original guide for S05E03."
    assert resp["external_metadata"]["synopsis"] == "Fresh external synopsis."
    assert len(provider.fetch_episode_calls) == 0
    assert len(provider.fetch_external_calls) == 0


async def test_expired_metadata_returns_permanent_strips_external_and_survives_client_disconnect():
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    current_time = t0
    repo = InMemoryEpisodeCacheRepository()
    provider = FakeProvider()
    provider.refresh_delay_seconds = 0.05
    service = EpisodeCacheService(repo, provider, clock=lambda: current_time)

    # Boundary condition: now == expires_at MUST be treated as expired!
    repo.upsert_episode(
        "tv:the-big-bang-theory:s05e03",
        {
            "canonical_key": "tv:the-big-bang-theory:s05e03",
            "show_id": 1418,
            "show_title": "The Big Bang Theory",
            "season_number": 5,
            "episode_number": 3,
            "episode_title": "The Pulled Groin Extrapolation",
            "air_date": "2011-09-29",
            "extended_summary_own": "Permanent own guide must stay intact.",
            "created_at": to_iso_utc(t0 - timedelta(days=180)),
            "updated_at": to_iso_utc(t0 - timedelta(days=180)),
            "external_metadata": {
                "synopsis": "EXPIRED_SYNOPSIS_MUST_NOT_LEAK",
                "poster_url": "https://image.tmdb.org/t/p/w342/old.jpg",
                "still_url": None,
                "streaming_providers": [],
                "citations_html": None,
                "search_suggestions_html": None,
                "provider_name": "tmdb",
                "fetched_at": to_iso_utc(t0 - timedelta(days=180)),
                "expires_at": to_iso_utc(t0),
            },
        },
    )

    assert is_external_metadata_fresh(repo.get_episode("tv:the-big-bang-theory:s05e03")["external_metadata"], now=t0) is False

    # Simulate client calling and then disconnecting right after response / mid-flight
    request_task = asyncio.create_task(service.get_episode("tbbt s05e03"))
    resp = await request_task
    assert resp["cache_status"] == "refreshing"
    assert resp["external_metadata"] is None
    assert resp["episode_title"] == "The Pulled Groin Extrapolation"
    assert resp["extended_summary_own"] == "Permanent own guide must stay intact."

    # Immediately checking metadata-status before background completes also strips expired metadata
    status_mid = await service.get_metadata_status("tv:the-big-bang-theory:s05e03")
    assert status_mid["cache_status"] == "refreshing"
    assert status_mid["external_metadata"] is None

    # Simulate another client cancelling its own await while background refresh runs
    cancellable_caller = asyncio.create_task(service.get_episode("tbbt s05e03"))
    await cancellable_caller
    cancellable_caller.cancel()

    # Wait for detached background refresh to finish
    await service.drain_background_tasks()

    assert len(provider.fetch_external_calls) == 1
    assert len(provider.fetch_episode_calls) == 0

    stored = repo.get_episode("tv:the-big-bang-theory:s05e03")
    assert stored is not None
    assert stored["extended_summary_own"] == "Permanent own guide must stay intact."
    assert stored["external_metadata"]["synopsis"] == "Refreshed external synopsis."
    expires_dt = parse_iso_utc(stored["external_metadata"]["expires_at"])
    fetched_dt = parse_iso_utc(stored["external_metadata"]["fetched_at"])
    assert expires_dt - fetched_dt == timedelta(days=EXTERNAL_METADATA_TTL_DAYS)

    status_after = await service.get_metadata_status("tv:the-big-bang-theory:s05e03")
    assert status_after["cache_status"] == "fresh"
    assert status_after["external_metadata"]["synopsis"] == "Refreshed external synopsis."


async def test_concurrent_stampede_single_flight_expired_and_miss():
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    repo = InMemoryEpisodeCacheRepository()
    provider = FakeProvider()
    provider.refresh_delay_seconds = 0.05
    provider.fetch_delay_seconds = 0.05
    service = EpisodeCacheService(repo, provider, clock=lambda: t0)

    # 1. Expired stampede: 5 concurrent requests trigger only 1 background refresh
    repo.upsert_episode(
        "tv:the-big-bang-theory:s05e03",
        {
            "canonical_key": "tv:the-big-bang-theory:s05e03",
            "show_id": 1418,
            "show_title": "The Big Bang Theory",
            "season_number": 5,
            "episode_number": 3,
            "episode_title": "The Pulled Groin Extrapolation",
            "air_date": "2011-09-29",
            "extended_summary_own": "Permanent guide.",
            "created_at": to_iso_utc(t0 - timedelta(days=200)),
            "updated_at": to_iso_utc(t0 - timedelta(days=200)),
            "external_metadata": {
                "synopsis": "Old",
                "fetched_at": to_iso_utc(t0 - timedelta(days=200)),
                "expires_at": to_iso_utc(t0 - timedelta(days=20)),
            },
        },
    )

    expired_results = await asyncio.gather(
        *(service.get_episode("tv:the-big-bang-theory:s05e03") for _ in range(5))
    )
    assert all(r["cache_status"] == "refreshing" and r["external_metadata"] is None for r in expired_results)
    await service.drain_background_tasks()
    assert len(provider.fetch_external_calls) == 1

    # 2. Cache miss stampede: 5 concurrent requests trigger only 1 fetch_episode call
    miss_results = await asyncio.gather(
        *(service.get_episode("The Big Bang Theory S1E3") for _ in range(5))
    )
    assert all(r["canonical_key"] == "tv:the-big-bang-theory:s01e03" for r in miss_results)
    assert all(r["cache_status"] == "created" for r in miss_results)
    assert len(provider.fetch_episode_calls) == 1


async def test_failed_or_empty_responses_never_cached_or_overwrite_permanent():
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    repo = InMemoryEpisodeCacheRepository()
    provider = FakeProvider()
    service = EpisodeCacheService(repo, provider, clock=lambda: t0)

    # Case 1: Cache miss returns None / empty -> raises EpisodeFetchError, writes nothing
    provider.next_episode_payload = ProviderEpisodePayload(
        canonical_key="tv:the-big-bang-theory:s02e01",
        show_id=1418,
        show_title="The Big Bang Theory",
        season_number=2,
        episode_number=1,
        episode_title="",
        air_date=None,
        extended_summary_own="",
        external_metadata=None,
    )
    with pytest.raises(EpisodeFetchError):
        await service.get_episode("tv:the-big-bang-theory:s02e01")
    assert repo.get_episode("tv:the-big-bang-theory:s02e01") is None
    assert repo.get_show_index("the-big-bang-theory") is None

    # Case 2: Expired refresh returns rate-limited / empty external metadata -> Permanent Layer untouched
    provider.next_episode_payload = None
    repo.upsert_episode(
        "tv:the-big-bang-theory:s05e03",
        {
            "canonical_key": "tv:the-big-bang-theory:s05e03",
            "show_id": 1418,
            "show_title": "The Big Bang Theory",
            "season_number": 5,
            "episode_number": 3,
            "episode_title": "The Pulled Groin Extrapolation",
            "air_date": "2011-09-29",
            "extended_summary_own": "Valid permanent guide that must survive failed refresh.",
            "created_at": to_iso_utc(t0 - timedelta(days=200)),
            "updated_at": to_iso_utc(t0 - timedelta(days=200)),
            "external_metadata": {
                "synopsis": "Expired synopsis",
                "fetched_at": to_iso_utc(t0 - timedelta(days=200)),
                "expires_at": to_iso_utc(t0 - timedelta(days=1)),
            },
        },
    )
    provider.next_external_metadata = {"rate_limited": True, "synopsis": ""}
    resp = await service.get_episode("tv:the-big-bang-theory:s05e03")
    assert resp["cache_status"] == "refreshing"
    await service.drain_background_tasks()

    stored = repo.get_episode("tv:the-big-bang-theory:s05e03")
    assert stored is not None
    assert stored["extended_summary_own"] == "Valid permanent guide that must survive failed refresh."
    # Failed/rate-limited payload must NOT replace external_metadata
    assert stored["external_metadata"]["synopsis"] == "Expired synopsis"

    # Case 3: Exception during refresh also leaves Permanent Layer intact
    provider.next_external_metadata = None
    provider.raise_on_refresh = RuntimeError("429 Too Many Requests")
    await service.get_episode("tv:the-big-bang-theory:s05e03")
    await service.drain_background_tasks()
    stored_after_exc = repo.get_episode("tv:the-big-bang-theory:s05e03")
    assert stored_after_exc["extended_summary_own"] == "Valid permanent guide that must survive failed refresh."


async def test_byok_isolation_writes_only_to_private_user_cache():
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    fake_db = _make_fake_firestore_db()
    repo = FirestoreEpisodeCacheRepository(client=fake_db)
    provider = FakeProvider()
    service = EpisodeCacheService(repo, provider, clock=lambda: t0)

    resp = await service.get_episode(
        "The Big Bang Theory S5E3",
        user_id="user-alice",
        user_api_key="alice-secret-byok-key",
    )
    assert resp["cache_status"] == "created"
    assert resp["cache_scope"] == "private_byok"
    assert provider.fetch_episode_calls[0][1] == "alice-secret-byok-key"

    # Verify Firestore document paths: ONLY private user cache written, NEVER shared episodes/ or shows/
    assert ("users", "user-alice", "private_episode_cache", "tv:the-big-bang-theory:s05e03") in fake_db.documents
    assert ("episodes", "tv:the-big-bang-theory:s05e03") not in fake_db.documents
    assert ("shows", "the-big-bang-theory") not in fake_db.documents

    # Another user with BYOK cannot read Alice's private cache
    assert repo.get_episode("tv:the-big-bang-theory:s05e03", user_id="user-bob", private=True) is None

    # Shared lookup without BYOK still misses shared cache and writes to episodes/ and shows/
    shared_resp = await service.get_episode("The Big Bang Theory S5E3", user_id="user-bob")
    assert shared_resp["cache_scope"] == "shared"
    assert ("episodes", "tv:the-big-bang-theory:s05e03") in fake_db.documents
    assert ("shows", "the-big-bang-theory") in fake_db.documents


async def test_firestore_show_index_costs_single_read():
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    fake_db = _make_fake_firestore_db()
    repo = FirestoreEpisodeCacheRepository(client=fake_db)
    provider = FakeProvider()
    service = EpisodeCacheService(repo, provider, clock=lambda: t0)

    # Populate 3 episodes for the same show
    for ep_num in (1, 2, 3):
        await service.get_episode(f"The Big Bang Theory S1E{ep_num}")

    fake_db.reads.clear()
    show_doc = await service.get_show_index("The Big Bang Theory")
    assert show_doc is not None
    assert len(show_doc["episodes"]) == 3
    assert [e["episode_number"] for e in show_doc["episodes"]] == [1, 2, 3]
    # Listing episodes for the show must cost strictly 1 Firestore read
    assert fake_db.reads == [("shows", "the-big-bang-theory")]


def test_http_episodes_endpoints_end_to_end():
    from app.main import app

    with TestClient(app) as client:
        mock_tmdb = AsyncMock()
        mock_tmdb.search.return_value = [
            {"id": 1418, "media_type": "tv", "title": "The Big Bang Theory"}
        ]
        mock_tmdb.get_details.return_value = {
            "id": 1418,
            "media_type": "tv",
            "title": "The Big Bang Theory",
            "poster_url": "https://image.tmdb.org/t/p/w342/tbbt.jpg",
        }
        mock_tmdb.get_tv_episode_details.return_value = {
            "tmdb_id": 1418,
            "season_number": 5,
            "episode_number": 3,
            "name": "The Pulled Groin Extrapolation",
            "overview": "Leonard accompanies Amy to a wedding.",
            "air_date": "2011-09-29",
            "runtime": 20,
            "still_url": "https://image.tmdb.org/t/p/w780/s05e03.jpg",
            "cast": [{"name": "Johnny Galecki"}],
            "guest_stars": [],
            "directors": ["Mark Cendrowski"],
            "writers": ["Chuck Lorre"],
        }
        mock_tmdb.get_watch_providers.return_value = {
            "categories": {"streaming": [{"name": "Max", "logo_url": None}]}
        }
        app.state.tmdb = mock_tmdb

        # Replace service provider with deterministic CinequeueMetadataProvider using mock_tmdb
        app.state.episode_cache_service = EpisodeCacheService(
            repo=app.state.episode_cache_repo,
            provider=CinequeueMetadataProvider(tmdb=mock_tmdb),
        )

        # Invalid canonical key -> 400
        bad_resp = client.get("/api/episodes/invalid-not-an-episode")
        assert bad_resp.status_code == 400

        # Miss -> created
        r1 = client.get("/api/episodes/tbbt%20s05e03")
        assert r1.status_code == 200
        assert r1.headers.get("cache-control") == "no-store"
        d1 = r1.json()
        assert d1["canonical_key"] == "tv:the-big-bang-theory:s05e03"
        assert d1["cache_status"] == "created"
        assert d1["external_metadata"]["streaming_providers"][0]["name"] == "Max"

        # Hit -> fresh with 0 new TMDB calls
        r2 = client.get("/api/episodes/big%20bang%20theory%20season%205%20episode%203")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cache_status"] == "fresh"
        assert mock_tmdb.get_tv_episode_details.await_count == 1

        # Metadata status endpoint -> 200 fresh
        r_status = client.get("/api/episodes/tv:the-big-bang-theory:s05e03/metadata-status")
        assert r_status.status_code == 200
        assert r_status.json()["cache_status"] == "fresh"

        # Show index endpoint -> 1 read returning episode list
        r_show = client.get("/api/episodes/shows/the-big-bang-theory")
        assert r_show.status_code == 200
        assert len(r_show.json()["episodes"]) == 1


def test_production_config_defaults_episode_cache_to_firestore_and_fails_closed():
    import importlib
    from pathlib import Path
    from unittest.mock import patch

    import app.config as config

    base_prod_env = {
        "ENVIRONMENT": "production",
        "AUTH_ENABLED": "true",
        "AUTH_MODE": "allowlist",
        "AUTH_ALLOWED_EMAILS": "user@example.com",
        "AUTH_ALLOWED_ORIGINS": "https://cinequeue.example.com",
        "FIREBASE_PROJECT_ID": "cinequeue-inouye-2026",
        "FIREBASE_API_KEY": "mock_key",
        "EPISODE_CACHE_BACKEND": "",
        "WATCHLIST_BACKEND": "sqlite",
    }
    try:
        with patch.dict("os.environ", base_prod_env):
            importlib.reload(config)
            assert config.EPISODE_CACHE_BACKEND == "firestore"

        with patch.dict("os.environ", {**base_prod_env, "EPISODE_CACHE_BACKEND": "memory"}):
            with pytest.raises(ValueError, match="EPISODE_CACHE_BACKEND"):
                importlib.reload(config)
    finally:
        importlib.reload(config)

    cloudrun_env = (Path(__file__).resolve().parents[2] / "cloudrun-env.yaml").read_text(encoding="utf-8")
    assert 'EPISODE_CACHE_BACKEND: "firestore"' in cloudrun_env
    assert 'FIRESTORE_DATABASE: "(default)"' in cloudrun_env


def test_byok_requires_authenticated_user_when_auth_enabled(client_with_auth):
    r_ep = client_with_auth.get(
        "/api/episodes/tbbt%20s05e03",
        headers={"X-User-Api-Key": "custom-byok-key"},
    )
    assert r_ep.status_code == 401

    r_status = client_with_auth.get(
        "/api/episodes/tv:the-big-bang-theory:s05e03/metadata-status",
        headers={"X-User-Api-Key": "custom-byok-key"},
    )
    assert r_status.status_code == 401


@pytest.mark.parametrize("bad_user", [None, type("U", (), {"uid": ""})(), type("U", (), {"uid": "   "})()])
def test_byok_returns_401_if_user_uid_missing_or_blank(bad_user):
    from app.auth import get_current_user
    from app.main import app

    repo = InMemoryEpisodeCacheRepository()
    provider = FakeProvider()

    with TestClient(app) as client:
        app.state.episode_cache_repo = repo
        app.state.episode_cache_service = EpisodeCacheService(repo=repo, provider=provider)
        app.dependency_overrides[get_current_user] = lambda: bad_user
        try:
            r_ep = client.get(
                "/api/episodes/tbbt%20s05e03",
                headers={"X-User-Api-Key": "custom-byok-key"},
            )
            assert r_ep.status_code == 401

            r_status = client.get(
                "/api/episodes/tv:the-big-bang-theory:s05e03/metadata-status",
                headers={"X-User-Api-Key": "custom-byok-key"},
            )
            assert r_status.status_code == 401
            assert len(provider.fetch_episode_calls) == 0
        finally:
            app.dependency_overrides.pop(get_current_user, None)
