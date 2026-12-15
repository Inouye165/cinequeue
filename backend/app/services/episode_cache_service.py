"""Read-through and stale-while-revalidate episode cache service with single-flight locking."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
import logging
from typing import Any, Callable

from app.episode_cache_models import (
    EXTERNAL_METADATA_TTL_DAYS,
    ParsedEpisodeKey,
    compute_external_metadata_expiry,
    is_external_metadata_fresh,
    is_valid_external_metadata,
    is_valid_permanent_episode,
    parse_canonical_key,
    slugify_show_title,
    to_iso_utc,
    utc_now,
)
from app.episode_cache_repo import EpisodeCacheRepository
from app.services.episode_metadata_provider import (
    EpisodeQueryParams,
    ProviderEpisodePayload,
    SearchAndMetadataProvider,
)

logger = logging.getLogger(__name__)


class EpisodeKeyError(ValueError):
    """Raised when an episode canonical key or show slug is invalid."""


class EpisodeAuthError(PermissionError):
    """Raised when a BYOK request lacks an authenticated user ID."""


class EpisodeFetchError(RuntimeError):
    """Raised when upstream episode generation/lookup fails on a cache miss."""


class EpisodeCacheService:
    """Two-layer shared episode cache with 180-day external TTL, single-flight locking, and BYOK isolation."""

    def __init__(
        self,
        repo: EpisodeCacheRepository,
        provider: SearchAndMetadataProvider,
        *,
        ttl_days: int = EXTERNAL_METADATA_TTL_DAYS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.repo = repo
        self.provider = provider
        self.ttl_days = ttl_days
        self.clock = clock
        self._inflight_fetch: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = {}
        self._inflight_refresh: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

    @staticmethod
    def _resolve_scope(user_id: str | None, user_api_key: str | None) -> tuple[bool, str | None, str]:
        cleaned_key = (user_api_key or "").strip() or None
        is_byok = cleaned_key is not None
        if is_byok and (not user_id or not str(user_id).strip()):
            raise EpisodeAuthError("Authenticated user is required when supplying a custom API key")
        uid = str(user_id).strip() if user_id and str(user_id).strip() else None
        scope_key = f"user:{uid}" if is_byok else "shared"
        return is_byok, cleaned_key, scope_key

    @staticmethod
    def _parse_key(raw_key: str) -> ParsedEpisodeKey:
        try:
            return parse_canonical_key(raw_key)
        except ValueError as exc:
            raise EpisodeKeyError(str(exc)) from exc

    def _stamp_external_metadata(self, external_metadata: dict[str, Any]) -> dict[str, Any]:
        now = self.clock()
        expires_at = compute_external_metadata_expiry(now, ttl_days=self.ttl_days)
        stamped = deepcopy(external_metadata)
        stamped["fetched_at"] = to_iso_utc(now)
        stamped["expires_at"] = to_iso_utc(expires_at)
        return stamped

    @staticmethod
    def _build_response(
        record: dict[str, Any],
        *,
        external_metadata: dict[str, Any] | None,
        cache_status: str,
        is_byok: bool,
    ) -> dict[str, Any]:
        return {
            "canonical_key": record["canonical_key"],
            "show_id": record.get("show_id"),
            "show_title": record["show_title"],
            "season_number": int(record["season_number"]),
            "episode_number": int(record["episode_number"]),
            "episode_title": record["episode_title"],
            "air_date": record.get("air_date"),
            "extended_summary_own": record["extended_summary_own"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "external_metadata": deepcopy(external_metadata) if external_metadata is not None else None,
            "cache_status": cache_status,
            "cache_scope": "private_byok" if is_byok else "shared",
        }

    def _schedule_background_refresh(
        self,
        parsed: ParsedEpisodeKey,
        record: dict[str, Any],
        *,
        user_id: str | None,
        user_api_key: str | None,
        is_byok: bool,
        scope_key: str,
    ) -> asyncio.Task[None]:
        flight_key = (scope_key, parsed.canonical_key)
        existing = self._inflight_refresh.get(flight_key)
        if existing is not None and not existing.done():
            return existing

        query_params = EpisodeQueryParams(
            canonical_key=parsed.canonical_key,
            show_slug=parsed.show_slug,
            season_number=parsed.season_number,
            episode_number=parsed.episode_number,
            show_id=record.get("show_id"),
            show_title=record.get("show_title"),
            episode_title=record.get("episode_title"),
        )

        async def _refresh_job() -> None:
            try:
                refreshed = await self.provider.fetch_external_metadata(query_params, api_key=user_api_key)
                if not is_valid_external_metadata(refreshed):
                    logger.warning(
                        "Skipping external metadata cache write for %s: empty or failed provider response",
                        parsed.canonical_key,
                    )
                    return
                stamped = self._stamp_external_metadata(refreshed)  # type: ignore[arg-type]
                updated_at = to_iso_utc(self.clock())
                await asyncio.to_thread(
                    self.repo.update_external_metadata,
                    parsed.canonical_key,
                    stamped,
                    updated_at,
                    user_id=user_id,
                    private=is_byok,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Background external metadata refresh failed for %s: %s",
                    parsed.canonical_key,
                    exc,
                )

        task = asyncio.create_task(_refresh_job())
        self._inflight_refresh[flight_key] = task
        self._background_tasks.add(task)

        def _cleanup(done_task: asyncio.Task[None]) -> None:
            self._background_tasks.discard(done_task)
            if self._inflight_refresh.get(flight_key) is done_task:
                self._inflight_refresh.pop(flight_key, None)

        task.add_done_callback(_cleanup)
        return task

    async def _fetch_and_persist_miss(
        self,
        parsed: ParsedEpisodeKey,
        *,
        show_id: int | str | None,
        show_title: str | None,
        user_id: str | None,
        user_api_key: str | None,
        is_byok: bool,
    ) -> dict[str, Any]:
        query_params = EpisodeQueryParams(
            canonical_key=parsed.canonical_key,
            show_slug=parsed.show_slug,
            season_number=parsed.season_number,
            episode_number=parsed.episode_number,
            show_id=show_id,
            show_title=show_title,
        )
        payload: ProviderEpisodePayload | None = await self.provider.fetch_episode(
            query_params,
            api_key=user_api_key,
        )
        if payload is None:
            raise EpisodeFetchError(f"Failed to retrieve episode details for {parsed.canonical_key}")

        now_iso = to_iso_utc(self.clock())
        external_metadata = None
        if is_valid_external_metadata(payload.external_metadata):
            external_metadata = self._stamp_external_metadata(payload.external_metadata)  # type: ignore[arg-type]

        record_candidate = {
            "canonical_key": parsed.canonical_key,
            "show_id": payload.show_id,
            "show_title": payload.show_title,
            "season_number": int(payload.season_number),
            "episode_number": int(payload.episode_number),
            "episode_title": payload.episode_title,
            "air_date": payload.air_date,
            "extended_summary_own": payload.extended_summary_own,
            "created_at": now_iso,
            "updated_at": now_iso,
            "external_metadata": external_metadata,
        }
        if not is_valid_permanent_episode(record_candidate):
            raise EpisodeFetchError(f"Provider returned incomplete episode record for {parsed.canonical_key}")

        persisted = await asyncio.to_thread(
            self.repo.upsert_episode,
            parsed.canonical_key,
            record_candidate,
            user_id=user_id,
            private=is_byok,
        )

        # Update shows/{show_slug} index only for shared non-BYOK writes
        if not is_byok:
            try:
                await asyncio.to_thread(
                    self.repo.upsert_show_episode_index,
                    parsed.show_slug,
                    show_id=persisted.get("show_id"),
                    show_title=persisted["show_title"],
                    episode_entry={
                        "canonical_key": persisted["canonical_key"],
                        "season_number": persisted["season_number"],
                        "episode_number": persisted["episode_number"],
                        "episode_title": persisted["episode_title"],
                        "air_date": persisted.get("air_date"),
                    },
                )
            except Exception as exc:
                logger.warning("Failed updating show index for %s: %s", parsed.show_slug, exc)

        return self._build_response(
            persisted,
            external_metadata=persisted.get("external_metadata"),
            cache_status="created",
            is_byok=is_byok,
        )

    async def get_episode(
        self,
        raw_key: str,
        *,
        show_id: int | str | None = None,
        show_title: str | None = None,
        user_id: str | None = None,
        user_api_key: str | None = None,
    ) -> dict[str, Any]:
        """Read-through + stale-while-revalidate episode lookup with single-flight concurrency lock."""
        parsed = self._parse_key(raw_key)
        is_byok, cleaned_key, scope_key = self._resolve_scope(user_id, user_api_key)

        record = await asyncio.to_thread(
            self.repo.get_episode,
            parsed.canonical_key,
            user_id=user_id,
            private=is_byok,
        )
        if record is not None and is_valid_permanent_episode(record):
            ext = record.get("external_metadata")
            if is_external_metadata_fresh(ext, now=self.clock()):
                # Case A: Fresh cache hit (0 external API calls)
                return self._build_response(
                    record,
                    external_metadata=ext,
                    cache_status="fresh",
                    is_byok=is_byok,
                )

            # Case B: Expired external metadata -> serve Permanent Layer immediately, strip external_metadata,
            # and trigger a detached background task to refresh external_metadata.
            self._schedule_background_refresh(
                parsed,
                record,
                user_id=user_id,
                user_api_key=cleaned_key,
                is_byok=is_byok,
                scope_key=scope_key,
            )
            return self._build_response(
                record,
                external_metadata=None,
                cache_status="refreshing",
                is_byok=is_byok,
            )

        # Case C: Cache miss -> single-flight fetch & write
        flight_key = (scope_key, parsed.canonical_key)
        task = self._inflight_fetch.get(flight_key)
        if task is None or task.done():
            task = asyncio.create_task(
                self._fetch_and_persist_miss(
                    parsed,
                    show_id=show_id,
                    show_title=show_title,
                    user_id=user_id,
                    user_api_key=cleaned_key,
                    is_byok=is_byok,
                )
            )
            self._inflight_fetch[flight_key] = task

            def _cleanup(done_task: asyncio.Task[dict[str, Any]]) -> None:
                if self._inflight_fetch.get(flight_key) is done_task:
                    self._inflight_fetch.pop(flight_key, None)

            task.add_done_callback(_cleanup)

        return deepcopy(await asyncio.shield(task))

    async def get_metadata_status(
        self,
        raw_key: str,
        *,
        user_id: str | None = None,
        user_api_key: str | None = None,
    ) -> dict[str, Any]:
        """Lightweight 1-read check for background metadata refresh completion."""
        parsed = self._parse_key(raw_key)
        is_byok, _, _ = self._resolve_scope(user_id, user_api_key)

        record = await asyncio.to_thread(
            self.repo.get_episode,
            parsed.canonical_key,
            user_id=user_id,
            private=is_byok,
        )
        if record is None:
            return {
                "canonical_key": parsed.canonical_key,
                "cache_status": "missing",
                "external_metadata": None,
            }

        ext = record.get("external_metadata")
        if is_external_metadata_fresh(ext, now=self.clock()):
            return {
                "canonical_key": parsed.canonical_key,
                "cache_status": "fresh",
                "external_metadata": deepcopy(ext),
            }

        # Strict compliance rule: never return expired external_metadata
        return {
            "canonical_key": parsed.canonical_key,
            "cache_status": "refreshing",
            "external_metadata": None,
        }

    async def get_show_index(self, show_slug_or_title: str) -> dict[str, Any] | None:
        """Fetch lightweight episode list for a show in 1 repository read."""
        try:
            slug = slugify_show_title(show_slug_or_title)
        except ValueError as exc:
            raise EpisodeKeyError(str(exc)) from exc
        return await asyncio.to_thread(self.repo.get_show_index, slug)

    async def drain_background_tasks(self) -> None:
        """Await any pending detached background refresh tasks (for shutdown/test cleanup)."""
        pending = [t for t in list(self._background_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
