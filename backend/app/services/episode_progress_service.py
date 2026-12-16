"""TV episode availability, durable progress calculation, and atomic mutations."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
import logging
from typing import Any

from fastapi import HTTPException

from app.repository import WatchlistRepository
from app.services import episode_service
from app.services.tmdb import TmdbClient

logger = logging.getLogger(__name__)

ENDED_SHOW_STATUSES = {"ended", "canceled", "cancelled"}
VALID_EPISODE_STATUSES = {"watched", "unwatched", "skipped"}
VALID_SPOILER_OVERRIDES = {"default", "on", "off"}

# Serialize concurrent progress mutations per (user_id, tmdb_id) within the process
_PROGRESS_LOCKS: dict[tuple[str, int], asyncio.Lock] = {}


def _get_progress_lock(user_id: str, tmdb_id: int) -> asyncio.Lock:
    key = (str(user_id), int(tmdb_id))
    lock = _PROGRESS_LOCKS.get(key)
    if lock is None:
        if len(_PROGRESS_LOCKS) > 2048:
            _PROGRESS_LOCKS.clear()
        lock = asyncio.Lock()
        _PROGRESS_LOCKS[key] = lock
    return lock


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_episode_released(air_date: str | None, today: date | None = None) -> bool:
    """Return True strictly when air_date is a valid YYYY-MM-DD on or before today."""
    if not air_date or not isinstance(air_date, str):
        return False
    cleaned = air_date.strip()[:10]
    if len(cleaned) != 10:
        return False
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError:
        return False
    ref_today = today or datetime.now(timezone.utc).date()
    return parsed <= ref_today


def _episode_sort_key(season_number: int, episode_number: int) -> tuple[int, int]:
    return (int(season_number), int(episode_number))


def _is_watched_in_run(ep_rec: dict[str, Any] | None, current_run: int) -> bool:
    if not ep_rec:
        return False
    return (
        ep_rec.get("status") == "watched"
        and int(ep_rec.get("rewatch_watched_run", -1)) >= current_run
    )


def _is_skipped_in_run(ep_rec: dict[str, Any] | None, current_run: int) -> bool:
    if not ep_rec:
        return False
    return (
        ep_rec.get("status") == "skipped"
        and int(ep_rec.get("rewatch_watched_run", -1)) >= current_run
    )


def _was_ever_watched(ep_rec: dict[str, Any] | None) -> bool:
    if not ep_rec:
        return False
    return int(ep_rec.get("watch_count") or 0) > 0 or bool(ep_rec.get("first_watched_at"))


def compute_series_progress(
    *,
    tmdb_id: int,
    series_state: dict[str, Any] | None,
    episode_map: dict[tuple[int, int], dict[str, Any]],
    seasons_episodes: list[dict[str, Any]],
    show_status: str | None = None,
    series_title: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Compute canonical TV series, season, and next-episode progress from durable episode rows."""
    state = series_state or {}
    current_run = int(state.get("current_rewatch_number") or 0)
    tracking_initialized = bool(state.get("tracking_initialized", False))
    on_hold = bool(state.get("on_hold", False))
    spoiler_override = str(state.get("spoiler_override") or "default")
    if spoiler_override not in VALID_SPOILER_OVERRIDES:
        spoiler_override = "default"
    rewatch_count = int(state.get("rewatch_count") or 0)
    last_caught_up_at = state.get("last_caught_up_at")
    last_known_released_count = int(state.get("last_known_released_count") or 0)
    revision = int(state.get("revision") or 0)

    regular_seasons = sorted(
        [s for s in seasons_episodes if int(s.get("season_number") or 0) > 0],
        key=lambda s: int(s.get("season_number") or 0),
    )
    specials_seasons = [s for s in seasons_episodes if int(s.get("season_number") or 0) == 0]

    watched_keys: set[tuple[int, int]] = set()
    skipped_keys: set[tuple[int, int]] = set()
    ever_watched_keys: set[tuple[int, int]] = set()

    for key, rec in episode_map.items():
        if _was_ever_watched(rec):
            ever_watched_keys.add(key)
        if _is_watched_in_run(rec, current_run):
            watched_keys.add(key)
        elif _is_skipped_in_run(rec, current_run):
            skipped_keys.add(key)

    total_regular_episodes = 0
    released_regular_episodes = 0
    watched_released_count = 0
    skipped_released_count = 0
    unreleased_regular_count = 0

    last_completed_episode: dict[str, Any] | None = None
    next_episode: dict[str, Any] | None = None
    season_progress: list[dict[str, Any]] = []

    for season in regular_seasons:
        s_num = int(season.get("season_number") or 0)
        episodes = sorted(
            season.get("episodes") or [],
            key=lambda e: int(e.get("episode_number") or 0),
        )
        s_total = len(episodes)
        s_released = 0
        s_watched = 0
        s_skipped = 0

        for ep in episodes:
            e_num = int(ep.get("episode_number") or 0)
            if e_num <= 0:
                continue
            total_regular_episodes += 1
            released = is_episode_released(ep.get("air_date"), today=today)
            key = (s_num, e_num)
            is_watched = key in watched_keys
            is_skipped = key in skipped_keys

            if released:
                released_regular_episodes += 1
                s_released += 1
                if is_watched:
                    watched_released_count += 1
                    s_watched += 1
                    last_completed_episode = {
                        "season_number": s_num,
                        "episode_number": e_num,
                        "air_date": ep.get("air_date"),
                    }
                elif is_skipped:
                    skipped_released_count += 1
                    s_skipped += 1
                elif next_episode is None:
                    next_episode = {
                        "season_number": s_num,
                        "episode_number": e_num,
                        "air_date": ep.get("air_date"),
                        "runtime": ep.get("runtime"),
                    }
            else:
                unreleased_regular_count += 1

        season_progress.append(
            {
                "season_number": s_num,
                "name": season.get("name") or f"Season {s_num}",
                "total_episodes": s_total,
                "released_episodes": s_released,
                "watched_episodes": s_watched,
                "skipped_episodes": s_skipped,
                "completed": s_total > 0 and s_released >= s_total and (s_watched + s_skipped) >= s_total and s_watched > 0,
            }
        )

    specials_total = 0
    specials_released = 0
    specials_watched = 0
    for season in specials_seasons:
        for ep in season.get("episodes") or []:
            e_num = int(ep.get("episode_number") or 0)
            if e_num <= 0:
                continue
            specials_total += 1
            if is_episode_released(ep.get("air_date"), today=today):
                specials_released += 1
                if (0, e_num) in watched_keys:
                    specials_watched += 1

    normalized_show_status = (show_status or "").strip().lower()
    is_ended = normalized_show_status in ENDED_SHOW_STATUSES

    has_any_activity = tracking_initialized or watched_released_count > 0 or skipped_released_count > 0
    if on_hold:
        status = "on_hold"
    elif not has_any_activity or (watched_released_count == 0 and skipped_released_count == 0 and not tracking_initialized):
        status = "not_started"
    elif next_episode is not None:
        if (
            last_caught_up_at
            and last_known_released_count > 0
            and released_regular_episodes > last_known_released_count
        ):
            status = "new_episode_available"
        else:
            status = "watching"
    else:
        if released_regular_episodes == 0:
            status = "not_started" if not tracking_initialized else "caught_up"
        elif is_ended and unreleased_regular_count == 0:
            status = "completed"
        else:
            status = "caught_up"

    current_season_summary = None
    if next_episode is not None:
        current_season_summary = next(
            (s for s in season_progress if s["season_number"] == next_episode["season_number"]),
            None,
        )
    elif last_completed_episode is not None:
        current_season_summary = next(
            (s for s in season_progress if s["season_number"] == last_completed_episode["season_number"]),
            None,
        )
    elif season_progress:
        current_season_summary = season_progress[0]

    is_series_completed = status == "completed" and released_regular_episodes > 0 and next_episode is None

    return {
        "tmdb_id": int(tmdb_id),
        "series_title": series_title or state.get("series_title"),
        "show_status": show_status,
        "tracking_initialized": tracking_initialized,
        "status": status,
        "on_hold": on_hold,
        "spoiler_override": spoiler_override,
        "rewatch_count": rewatch_count,
        "current_rewatch_number": current_run,
        "revision": revision,
        "last_completed_episode": last_completed_episode,
        "next_episode": next_episode,
        "current_season_progress": current_season_summary,
        "season_progress": season_progress,
        "overall_progress": {
            "total_episodes": total_regular_episodes,
            "released_episodes": released_regular_episodes,
            "watched_episodes": watched_released_count,
            "skipped_episodes": skipped_released_count,
            "unreleased_episodes": unreleased_regular_count,
            "percent_released": (
                round((watched_released_count / released_regular_episodes) * 100)
                if released_regular_episodes > 0
                else 0
            ),
        },
        "specials_progress": {
            "total_episodes": specials_total,
            "released_episodes": specials_released,
            "watched_episodes": specials_watched,
        },
        "watched_episodes": [
            {"season_number": s, "episode_number": e}
            for (s, e) in sorted(watched_keys)
        ],
        "skipped_episodes": [
            {"season_number": s, "episode_number": e}
            for (s, e) in sorted(skipped_keys)
        ],
        "ever_watched_episodes": [
            {"season_number": s, "episode_number": e}
            for (s, e) in sorted(ever_watched_keys)
        ],
        "is_series_completed": is_series_completed,
        "updated_at": state.get("updated_at"),
    }


async def load_show_metadata_and_seasons(
    tmdb: TmdbClient | None,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    *,
    include_specials: bool = False,
    required_season: int | None = None,
    refresh_incomplete_summary: bool = False,
    preloaded_summary: list[dict[str, Any]] | None = None,
    preloaded_seasons: dict[tuple[int, int], dict[str, Any]] | None = None,
    allow_tmdb_details: bool = True,
) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    """Fetch show title, status, and all season episode lists using DB cache first."""
    show_title: str | None = None
    show_status: str | None = None
    seasons_summary: list[dict[str, Any]] = list(preloaded_summary) if preloaded_summary is not None else []

    if preloaded_summary is None and repo:
        try:
            seasons_summary = await asyncio.to_thread(repo.list_tv_seasons, tmdb_id)
        except Exception as exc:
            logger.warning("Could not read cached TV seasons for %s: %s", tmdb_id, exc)

    existing_nums = {
        int(s["season_number"])
        for s in seasons_summary
        if s.get("season_number") is not None
    }
    should_query_tmdb = (
        tmdb is not None
        and (
            allow_tmdb_details
            or not seasons_summary
            or refresh_incomplete_summary
            or (required_season is not None and required_season not in existing_nums)
        )
    )
    if should_query_tmdb and tmdb is not None:
        try:
            details = await tmdb.get_details("tv", tmdb_id)
            show_title = details.get("title") or details.get("name")
            show_status = details.get("status")
            fresh_seasons = episode_service._normalize_seasons(details.get("seasons") or [])
            if fresh_seasons:
                fresh_nums = {int(s["season_number"]) for s in fresh_seasons}
                needs_refresh = (
                    not seasons_summary
                    or (refresh_incomplete_summary and not fresh_nums.issubset(existing_nums))
                    or (
                        required_season is not None
                        and required_season not in existing_nums
                        and required_season in fresh_nums
                    )
                )
                if needs_refresh:
                    seasons_summary = fresh_seasons
                    if repo:
                        try:
                            await asyncio.to_thread(repo.save_tv_seasons_summary, tmdb_id, seasons_summary)
                        except Exception as cache_exc:
                            logger.warning("Could not cache TV seasons summary for %s: %s", tmdb_id, cache_exc)
        except Exception as exc:
            logger.debug("Could not fetch TMDB TV details for %s: %s", tmdb_id, exc)

    if not seasons_summary:
        return show_title, show_status, []

    target_seasons = [
        s for s in seasons_summary
        if include_specials or int(s.get("season_number") or 0) > 0
    ]

    cached_by_key: dict[tuple[int, int], dict[str, Any]] = dict(preloaded_seasons or {})
    if repo and preloaded_seasons is None:
        keys_needed = [(tmdb_id, int(s["season_number"])) for s in target_seasons]
        if keys_needed:
            try:
                if hasattr(repo, "get_tv_seasons_batch"):
                    cached_by_key = await asyncio.to_thread(repo.get_tv_seasons_batch, keys_needed)
                else:
                    res = await asyncio.gather(
                        *(asyncio.to_thread(repo.get_tv_season, tid, s_num) for tid, s_num in keys_needed),
                        return_exceptions=True,
                    )
                    for key, item in zip(keys_needed, res):
                        if isinstance(item, dict):
                            cached_by_key[key] = item
            except Exception as cache_exc:
                logger.warning("Failed batch reading cached seasons for %s: %s", tmdb_id, cache_exc)

    season_sem = asyncio.Semaphore(6)

    async def _load_one(s_info: dict[str, Any]) -> dict[str, Any] | None:
        s_num = int(s_info["season_number"])
        cached = cached_by_key.get((tmdb_id, s_num))
        if cached:
            return cached
        if tmdb is None:
            return None
        try:
            async with season_sem:
                fetched = await tmdb.get_tv_season(tmdb_id, s_num)
        except Exception as exc:
            logger.debug("Failed loading season %s S%s: %s", tmdb_id, s_num, exc)
            return None
        if repo and fetched:
            try:
                await asyncio.to_thread(repo.save_tv_season_episodes, tmdb_id, s_num, fetched)
            except Exception as cache_exc:
                logger.warning("Failed caching season %s S%s: %s", tmdb_id, s_num, cache_exc)
        return fetched

    loaded = await asyncio.gather(*(_load_one(s) for s in target_seasons))
    seasons_episodes = [item for item in loaded if isinstance(item, dict)]
    return show_title, show_status, seasons_episodes


def _snapshot_for_undo(
    series_state: dict[str, Any] | None,
    episode_map: dict[tuple[int, int], dict[str, Any]],
) -> dict[str, Any]:
    return {
        "series_state": dict(series_state) if series_state else None,
        "episodes": [dict(v) for v in episode_map.values()],
    }


def _build_episode_update(
    existing: dict[str, Any] | None,
    *,
    season_number: int,
    episode_number: int,
    status: str,
    current_run: int,
    now: str,
) -> dict[str, Any]:
    prev = existing or {}
    prev_watched_in_run = _is_watched_in_run(prev, current_run)
    prev_count = int(prev.get("watch_count") or 0)
    first_watched_at = prev.get("first_watched_at")
    last_watched_at = prev.get("last_watched_at")

    if status == "watched":
        if not first_watched_at:
            first_watched_at = now
        last_watched_at = now
        watch_count = prev_count if prev_watched_in_run else prev_count + 1
        rewatch_run = current_run
    elif status == "skipped":
        watch_count = prev_count
        rewatch_run = current_run
    else:  # unwatched
        watch_count = prev_count
        rewatch_run = -1

    return {
        "season_number": int(season_number),
        "episode_number": int(episode_number),
        "status": status,
        "first_watched_at": first_watched_at,
        "last_watched_at": last_watched_at,
        "watch_count": watch_count,
        "rewatch_watched_run": rewatch_run,
        "updated_at": now,
    }


def _caught_up_fields(
    progress: dict[str, Any],
    existing_series: dict[str, Any] | None,
    now: str,
) -> dict[str, Any]:
    overall = progress["overall_progress"]
    released_count = int(overall["released_episodes"])
    if progress["next_episode"] is None and released_count > 0:
        return {
            "last_caught_up_at": now,
            "last_known_released_count": released_count,
        }
    prev_caught_up_at = existing_series.get("last_caught_up_at") if existing_series else None
    prev_known_released = int(existing_series.get("last_known_released_count") or 0) if existing_series else 0
    # Preserve caught-up anchor ONLY when newly released episodes appeared after the user caught up
    if prev_caught_up_at and prev_known_released > 0 and released_count > prev_known_released:
        return {
            "last_caught_up_at": prev_caught_up_at,
            "last_known_released_count": prev_known_released,
        }
    return {
        "last_caught_up_at": None,
        "last_known_released_count": 0,
    }


async def get_progress(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
    *,
    include_specials: bool = True,
) -> dict[str, Any]:
    series_state = await asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id)
    episode_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
    show_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
        tmdb, repo, tmdb_id, include_specials=include_specials
    )
    return compute_series_progress(
        tmdb_id=tmdb_id,
        series_state=series_state,
        episode_map=episode_map,
        seasons_episodes=seasons_episodes,
        show_status=show_status,
        series_title=show_title,
    )


async def get_watched_episode_boundary(
    repo: WatchlistRepository,
    user_id: str,
    tmdb_id: int,
) -> dict[str, Any]:
    """Return exact watched episode coordinates (never inferred) and a cache key for AI personalization."""
    series_state = await asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id)
    episode_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
    current_run = int((series_state or {}).get("current_rewatch_number") or 0)
    watched_keys = sorted(
        key for key, rec in episode_map.items() if _is_watched_in_run(rec, current_run)
    )
    skipped_keys = sorted(
        key for key, rec in episode_map.items() if _is_skipped_in_run(rec, current_run)
    )
    coord_sig = ",".join(f"{s}x{e}" for s, e in watched_keys) or "none"
    return {
        "tmdb_id": int(tmdb_id),
        "tracking_initialized": bool((series_state or {}).get("tracking_initialized", False)),
        "watched_keys": watched_keys,
        "skipped_keys": skipped_keys,
        "highest_watched": watched_keys[-1] if watched_keys else None,
        "progress_cache_key": f"tv:{tmdb_id}:run{current_run}:w[{coord_sig}]",
    }


async def initialize_progress(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
    *,
    mode: str,
    season_number: int | None = None,
    episode_number: int | None = None,
    series_title: str | None = None,
) -> dict[str, Any]:
    if mode not in {"beginning", "midway", "completed"}:
        raise HTTPException(status_code=400, detail="Invalid initialization mode")

    if mode == "midway":
        if season_number is None or episode_number is None or season_number <= 0 or episode_number <= 0:
            raise HTTPException(status_code=400, detail="season_number and episode_number are required for midway setup")

    async with _get_progress_lock(user_id, tmdb_id):
        existing_series = await asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id)
        existing_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
        previous_state = _snapshot_for_undo(existing_series, existing_map)

        fetched_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
            tmdb,
            repo,
            tmdb_id,
            include_specials=True,
            refresh_incomplete_summary=True,
        )
        effective_title = series_title or fetched_title
        regular_seasons = sorted(
            [s for s in seasons_episodes if int(s.get("season_number") or 0) > 0],
            key=lambda s: int(s.get("season_number") or 0),
        )

        if mode in {"midway", "completed"} and not regular_seasons:
            raise HTTPException(status_code=502, detail="Unable to load series episodes right now")

        if mode == "midway":
            target_ep: dict[str, Any] | None = None
            for s in regular_seasons:
                if int(s.get("season_number") or 0) == season_number:
                    for ep in s.get("episodes") or []:
                        if int(ep.get("episode_number") or 0) == episode_number:
                            target_ep = ep
                            break
                    break
            if target_ep is None:
                raise HTTPException(status_code=404, detail="Target episode not found")
            if not is_episode_released(target_ep.get("air_date")):
                raise HTTPException(
                    status_code=400,
                    detail="Cannot mark an unreleased episode as watched",
                )

        now = utc_now_iso()
        current_run = int((existing_series or {}).get("current_rewatch_number") or 0)
        episode_updates: list[dict[str, Any]] = []

        for season in regular_seasons:
            s_num = int(season.get("season_number") or 0)
            for ep in sorted(season.get("episodes") or [], key=lambda e: int(e.get("episode_number") or 0)):
                e_num = int(ep.get("episode_number") or 0)
                if e_num <= 0:
                    continue
                released = is_episode_released(ep.get("air_date"))
                prev_ep = existing_map.get((s_num, e_num))
                if mode == "beginning":
                    target_status = "unwatched"
                elif mode == "completed":
                    target_status = "watched" if released else "unwatched"
                else:  # midway
                    if _episode_sort_key(s_num, e_num) <= _episode_sort_key(season_number, episode_number):
                        target_status = "watched" if released else "unwatched"
                    else:
                        target_status = "unwatched"

                episode_updates.append(
                    _build_episode_update(
                        prev_ep,
                        season_number=s_num,
                        episode_number=e_num,
                        status=target_status,
                        current_run=current_run,
                        now=now,
                    )
                )

        new_map = {**existing_map}
        for upd in episode_updates:
            new_map[(upd["season_number"], upd["episode_number"])] = upd

        provisional_series = {
            **(existing_series or {}),
            "tracking_initialized": True,
            "on_hold": False,
            "current_rewatch_number": current_run,
            "series_title": effective_title,
        }
        provisional_progress = compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=provisional_series,
            episode_map=new_map,
            seasons_episodes=seasons_episodes,
            show_status=show_status,
            series_title=effective_title,
        )
        caught_up = _caught_up_fields(provisional_progress, existing_series, now)
        saved_series = await asyncio.to_thread(
            repo.save_tv_series_progress_atomic,
            user_id,
            tmdb_id,
            {
                "tracking_initialized": True,
                "on_hold": False,
                "series_title": effective_title,
                **caught_up,
            },
            episode_updates,
            False,
        )
        final_progress = compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=saved_series,
            episode_map=new_map,
            seasons_episodes=seasons_episodes,
            show_status=show_status,
            series_title=effective_title,
        )
        return {"progress": final_progress, "previous_state": previous_state}


async def set_episode_status(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
    *,
    season_number: int,
    episode_number: int,
    status: str,
    series_title: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    if status not in VALID_EPISODE_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid episode status")
    if season_number < 0 or episode_number <= 0:
        raise HTTPException(status_code=400, detail="Invalid season or episode number")

    async with _get_progress_lock(user_id, tmdb_id):
        if idempotency_key:
            try:
                receipt = await asyncio.to_thread(repo.get_tv_progress_receipt, user_id, idempotency_key)
                if isinstance(receipt, dict) and isinstance(receipt.get("progress"), dict):
                    return receipt
            except Exception as receipt_exc:
                logger.warning("Failed reading TV progress receipt for %s/%s: %s", user_id, tmdb_id, receipt_exc)

        existing_series = await asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id)
        existing_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
        previous_state = _snapshot_for_undo(existing_series, existing_map)

        fetched_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
            tmdb,
            repo,
            tmdb_id,
            include_specials=True,
            required_season=season_number,
        )
        effective_title = series_title or fetched_title

        target_ep: dict[str, Any] | None = None
        for s in seasons_episodes:
            if int(s.get("season_number") or 0) == season_number:
                for ep in s.get("episodes") or []:
                    if int(ep.get("episode_number") or 0) == episode_number:
                        target_ep = ep
                        break
                break

        if target_ep is None:
            raise HTTPException(status_code=404, detail="Episode not found")

        if status == "watched" and not is_episode_released(target_ep.get("air_date")):
            raise HTTPException(status_code=400, detail="Cannot mark an unreleased episode as watched")

        now = utc_now_iso()
        current_run = int((existing_series or {}).get("current_rewatch_number") or 0)
        prev_ep = existing_map.get((season_number, episode_number))
        update_row = _build_episode_update(
            prev_ep,
            season_number=season_number,
            episode_number=episode_number,
            status=status,
            current_run=current_run,
            now=now,
        )
        new_map = {**existing_map, (season_number, episode_number): update_row}

        provisional_series = {
            **(existing_series or {}),
            "tracking_initialized": True,
            "on_hold": False if status in {"watched", "skipped"} else bool((existing_series or {}).get("on_hold", False)),
            "current_rewatch_number": current_run,
            "series_title": effective_title,
        }
        provisional_progress = compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=provisional_series,
            episode_map=new_map,
            seasons_episodes=seasons_episodes,
            show_status=show_status,
            series_title=effective_title,
        )
        caught_up = _caught_up_fields(provisional_progress, existing_series, now)
        saved_series = await asyncio.to_thread(
            repo.save_tv_series_progress_atomic,
            user_id,
            tmdb_id,
            {
                "tracking_initialized": True,
                "on_hold": provisional_series["on_hold"],
                "series_title": effective_title,
                **caught_up,
            },
            [update_row],
            False,
        )
        final_progress = compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=saved_series,
            episode_map=new_map,
            seasons_episodes=seasons_episodes,
            show_status=show_status,
            series_title=effective_title,
        )
        result = {"progress": final_progress, "previous_state": previous_state}
        if idempotency_key:
            try:
                await asyncio.to_thread(repo.save_tv_progress_receipt, user_id, idempotency_key, result)
            except Exception as receipt_exc:
                logger.warning("Failed saving TV progress receipt for %s/%s: %s", user_id, tmdb_id, receipt_exc)
        return result


async def mark_watched_through(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
    *,
    season_number: int,
    episode_number: int,
    series_title: str | None = None,
) -> dict[str, Any]:
    if season_number <= 0 or episode_number <= 0:
        raise HTTPException(status_code=400, detail="Bulk mark-through applies to regular seasons only")

    async with _get_progress_lock(user_id, tmdb_id):
        existing_series = await asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id)
        existing_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
        previous_state = _snapshot_for_undo(existing_series, existing_map)

        fetched_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
            tmdb,
            repo,
            tmdb_id,
            include_specials=True,
            refresh_incomplete_summary=True,
        )
        effective_title = series_title or fetched_title

        regular_seasons = sorted(
            [s for s in seasons_episodes if int(s.get("season_number") or 0) > 0],
            key=lambda s: int(s.get("season_number") or 0),
        )

        target_ep: dict[str, Any] | None = None
        for s in regular_seasons:
            if int(s.get("season_number") or 0) == season_number:
                for ep in s.get("episodes") or []:
                    if int(ep.get("episode_number") or 0) == episode_number:
                        target_ep = ep
                        break
                break
        if target_ep is None:
            raise HTTPException(status_code=404, detail="Target episode not found")
        if not is_episode_released(target_ep.get("air_date")):
            raise HTTPException(status_code=400, detail="Cannot mark an unreleased episode as watched")

        now = utc_now_iso()
        current_run = int((existing_series or {}).get("current_rewatch_number") or 0)
        episode_updates: list[dict[str, Any]] = []
        target_key = _episode_sort_key(season_number, episode_number)

        for season in regular_seasons:
            s_num = int(season.get("season_number") or 0)
            for ep in sorted(season.get("episodes") or [], key=lambda e: int(e.get("episode_number") or 0)):
                e_num = int(ep.get("episode_number") or 0)
                if e_num <= 0:
                    continue
                if _episode_sort_key(s_num, e_num) <= target_key and is_episode_released(ep.get("air_date")):
                    prev_ep = existing_map.get((s_num, e_num))
                    episode_updates.append(
                        _build_episode_update(
                            prev_ep,
                            season_number=s_num,
                            episode_number=e_num,
                            status="watched",
                            current_run=current_run,
                            now=now,
                        )
                    )

        new_map = {**existing_map}
        for upd in episode_updates:
            new_map[(upd["season_number"], upd["episode_number"])] = upd

        provisional_series = {
            **(existing_series or {}),
            "tracking_initialized": True,
            "on_hold": False,
            "current_rewatch_number": current_run,
            "series_title": effective_title,
        }
        provisional_progress = compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=provisional_series,
            episode_map=new_map,
            seasons_episodes=seasons_episodes,
            show_status=show_status,
            series_title=effective_title,
        )
        caught_up = _caught_up_fields(provisional_progress, existing_series, now)
        saved_series = await asyncio.to_thread(
            repo.save_tv_series_progress_atomic,
            user_id,
            tmdb_id,
            {
                "tracking_initialized": True,
                "on_hold": False,
                "series_title": effective_title,
                **caught_up,
            },
            episode_updates,
            False,
        )
        final_progress = compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=saved_series,
            episode_map=new_map,
            seasons_episodes=seasons_episodes,
            show_status=show_status,
            series_title=effective_title,
        )
        return {"progress": final_progress, "previous_state": previous_state}


async def undo_progress(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
    previous_state: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(previous_state, dict):
        raise HTTPException(status_code=400, detail="Invalid previous_state payload")
    prev_series = previous_state.get("series_state")
    prev_episodes = previous_state.get("episodes")
    if prev_series is not None and not isinstance(prev_series, dict):
        raise HTTPException(status_code=400, detail="Invalid previous_state series_state")
    if not isinstance(prev_episodes, list):
        raise HTTPException(status_code=400, detail="Invalid previous_state episodes")

    sanitized_episodes: list[dict[str, Any]] = []
    try:
        for ep in prev_episodes:
            if not isinstance(ep, dict):
                raise ValueError("Invalid episode entry")
            s_num = int(ep["season_number"])
            e_num = int(ep["episode_number"])
            ep_status = str(ep.get("status") or "unwatched")
            if s_num < 0 or s_num > 500 or e_num <= 0 or e_num > 5000:
                raise ValueError("Episode coordinates out of range")
            if ep_status not in VALID_EPISODE_STATUSES:
                raise ValueError("Invalid episode status")
            sanitized_episodes.append(
                {
                    "season_number": s_num,
                    "episode_number": e_num,
                    "status": ep_status,
                    "first_watched_at": ep.get("first_watched_at"),
                    "last_watched_at": ep.get("last_watched_at"),
                    "watch_count": max(0, int(ep.get("watch_count") or 0)),
                    "rewatch_watched_run": int(
                        ep.get("rewatch_watched_run") if ep.get("rewatch_watched_run") is not None else -1
                    ),
                    "updated_at": ep.get("updated_at") or utc_now_iso(),
                }
            )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid previous_state payload: {exc}") from exc

    override_val = str((prev_series or {}).get("spoiler_override") or "default")
    if override_val not in VALID_SPOILER_OVERRIDES:
        override_val = "default"

    series_patch = (
        {
            "tracking_initialized": bool(prev_series.get("tracking_initialized", False)),
            "on_hold": bool(prev_series.get("on_hold", False)),
            "spoiler_override": override_val,
            "rewatch_count": max(0, int(prev_series.get("rewatch_count") or 0)),
            "current_rewatch_number": max(0, int(prev_series.get("current_rewatch_number") or 0)),
            "rewatch_started_at": prev_series.get("rewatch_started_at"),
            "last_caught_up_at": prev_series.get("last_caught_up_at"),
            "last_known_released_count": max(0, int(prev_series.get("last_known_released_count") or 0)),
            "series_title": prev_series.get("series_title"),
        }
        if isinstance(prev_series, dict)
        else {
            "tracking_initialized": False,
            "on_hold": False,
            "spoiler_override": "default",
            "rewatch_count": 0,
            "current_rewatch_number": 0,
            "rewatch_started_at": None,
            "last_caught_up_at": None,
            "last_known_released_count": 0,
        }
    )

    async with _get_progress_lock(user_id, tmdb_id):
        saved_series = await asyncio.to_thread(
            repo.save_tv_series_progress_atomic,
            user_id,
            tmdb_id,
            series_patch,
            sanitized_episodes,
            True,
        )
    new_map = {(ep["season_number"], ep["episode_number"]): ep for ep in sanitized_episodes}
    show_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
        tmdb, repo, tmdb_id, include_specials=True
    )
    return compute_series_progress(
        tmdb_id=tmdb_id,
        series_state=saved_series,
        episode_map=new_map,
        seasons_episodes=seasons_episodes,
        show_status=show_status,
        series_title=show_title,
    )


async def start_rewatch(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
) -> dict[str, Any]:
    async with _get_progress_lock(user_id, tmdb_id):
        existing_series = await asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id)
        existing_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
        previous_state = _snapshot_for_undo(existing_series, existing_map)

        now = utc_now_iso()
        next_rewatch_count = int((existing_series or {}).get("rewatch_count") or 0) + 1
        next_run = int((existing_series or {}).get("current_rewatch_number") or 0) + 1
        saved_series = await asyncio.to_thread(
            repo.save_tv_series_progress_atomic,
            user_id,
            tmdb_id,
            {
                "tracking_initialized": True,
                "on_hold": False,
                "rewatch_count": next_rewatch_count,
                "current_rewatch_number": next_run,
                "rewatch_started_at": now,
                "last_caught_up_at": None,
                "last_known_released_count": 0,
            },
            [],
            False,
        )
    show_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
        tmdb, repo, tmdb_id, include_specials=True
    )
    progress = compute_series_progress(
        tmdb_id=tmdb_id,
        series_state=saved_series,
        episode_map=existing_map,
        seasons_episodes=seasons_episodes,
        show_status=show_status,
        series_title=show_title,
    )
    return {"progress": progress, "previous_state": previous_state}


async def update_series_settings(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
    tmdb_id: int,
    *,
    on_hold: bool | None = None,
    spoiler_override: str | None = None,
    series_title: str | None = None,
) -> dict[str, Any]:
    if spoiler_override is not None and spoiler_override not in VALID_SPOILER_OVERRIDES:
        raise HTTPException(status_code=400, detail="Invalid spoiler_override")

    async with _get_progress_lock(user_id, tmdb_id):
        existing_map = await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)

        series_patch: dict[str, Any] = {}
        if on_hold is not None:
            series_patch["on_hold"] = bool(on_hold)
            if on_hold:
                series_patch["tracking_initialized"] = True
        if spoiler_override is not None:
            series_patch["spoiler_override"] = spoiler_override
        if series_title:
            series_patch["series_title"] = series_title

        saved_series = await asyncio.to_thread(
            repo.save_tv_series_progress_atomic,
            user_id,
            tmdb_id,
            series_patch,
            [],
            False,
        )
    show_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
        tmdb, repo, tmdb_id, include_specials=True
    )
    return compute_series_progress(
        tmdb_id=tmdb_id,
        series_state=saved_series,
        episode_map=existing_map,
        seasons_episodes=seasons_episodes,
        show_status=show_status,
        series_title=show_title,
    )


async def get_continue_watching(
    repo: WatchlistRepository,
    tmdb: TmdbClient | None,
    user_id: str,
) -> list[dict[str, Any]]:
    """Build spoiler-safe Continue Watching items for all tracked TV series of a user."""
    async def _list_progress_with_eps() -> list[dict[str, Any]]:
        try:
            return await asyncio.to_thread(repo.list_tv_series_progress, user_id, include_episodes=True)
        except TypeError:
            return await asyncio.to_thread(repo.list_tv_series_progress, user_id)

    all_progress, watchlist_items = await asyncio.gather(
        _list_progress_with_eps(),
        asyncio.to_thread(repo.list_items, user_id),
    )
    if not all_progress:
        return []

    watchlist_tv = {
        int(item["tmdb_id"]): item
        for item in watchlist_items
        if item.get("media_type") == "tv" and item.get("tmdb_id")
    }

    target_progress = all_progress[:30]
    active_ids = [
        int(s["tmdb_id"])
        for s in target_progress
        if s.get("tmdb_id") and (s.get("tracking_initialized") or int(s["tmdb_id"]) in watchlist_tv)
    ]

    preloaded_summaries: dict[int, list[dict[str, Any]]] = {}
    preloaded_seasons: dict[tuple[int, int], dict[str, Any]] = {}
    if active_ids:
        try:
            if hasattr(repo, "list_tv_seasons_batch"):
                preloaded_summaries = await asyncio.to_thread(repo.list_tv_seasons_batch, active_ids)
            season_keys = [
                (tid, int(s["season_number"]))
                for tid in active_ids
                for s in preloaded_summaries.get(tid, [])
                if int(s.get("season_number") or 0) > 0
            ]
            if season_keys and hasattr(repo, "get_tv_seasons_batch"):
                preloaded_seasons = await asyncio.to_thread(repo.get_tv_seasons_batch, season_keys)
        except Exception as exc:
            logger.warning("Failed pre-batching Continue Watching seasons for %s: %s", user_id, exc)

    cw_sem = asyncio.Semaphore(5)

    async def _build_one(series_state: dict[str, Any]) -> dict[str, Any] | None:
        async with cw_sem:
            try:
                tmdb_id = int(series_state["tmdb_id"])
                wl_item = watchlist_tv.get(tmdb_id)
                if not series_state.get("tracking_initialized") and not wl_item:
                    return None
                embedded_eps = series_state.get("episodes")
                episode_map = (
                    embedded_eps
                    if isinstance(embedded_eps, dict)
                    else await asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id)
                )
                pre_summary = preloaded_summaries.get(tmdb_id)
                show_title, show_status, seasons_episodes = await load_show_metadata_and_seasons(
                    tmdb,
                    repo,
                    tmdb_id,
                    include_specials=False,
                    preloaded_summary=pre_summary if pre_summary else None,
                    preloaded_seasons=preloaded_seasons if pre_summary else None,
                    allow_tmdb_details=not bool(pre_summary),
                )
                if not show_status and wl_item:
                    cached_det = wl_item.get("details_cached") or {}
                    show_status = wl_item.get("show_status") or cached_det.get("status")
                title = series_state.get("series_title") or show_title or (wl_item or {}).get("title") or f"Show #{tmdb_id}"
                progress = compute_series_progress(
                    tmdb_id=tmdb_id,
                    series_state=series_state,
                    episode_map=episode_map,
                    seasons_episodes=seasons_episodes,
                    show_status=show_status,
                    series_title=title,
                )
                if progress["status"] == "not_started":
                    return None
                season1_poster_url = next(
                    (
                        s.get("poster_url")
                        for s in seasons_episodes
                        if isinstance(s, dict) and s.get("season_number") == 1 and s.get("poster_url")
                    ),
                    None,
                )
                return {
                    "tmdb_id": tmdb_id,
                    "media_type": "tv",
                    "title": title,
                    "poster_url": season1_poster_url or (wl_item or {}).get("poster_url"),
                    "poster_path": (wl_item or {}).get("poster_path"),
                    "season1_poster_url": season1_poster_url,
                    "progress": progress,
                }
            except Exception as exc:
                logger.warning(
                    "Skipping broken Continue Watching entry for user=%s series=%s: %s",
                    user_id,
                    series_state.get("tmdb_id"),
                    exc,
                )
                return None

    built = await asyncio.gather(*(_build_one(s) for s in target_progress))
    items = [b for b in built if b is not None]
    status_priority = {
        "new_episode_available": 0,
        "watching": 1,
        "on_hold": 2,
        "caught_up": 3,
        "completed": 4,
    }
    # Sort by status priority first, then most recently updated descending
    items.sort(key=lambda item: item["progress"].get("updated_at") or "", reverse=True)
    items.sort(key=lambda item: status_priority.get(item["progress"]["status"], 5))
    return items
