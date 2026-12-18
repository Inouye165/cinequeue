"""Centralized spoiler protection policy and redaction helpers."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

_SPOILER_USER_CACHE_TTL_SECONDS = 45.0
_spoiler_user_cache: dict[tuple[int, str], tuple[float, dict[str, Any] | None, list[dict[str, Any]]]] = {}


def invalidate_user_spoiler_cache(user_id: str | None = None) -> None:
    """Invalidate cached spoiler preferences and progress snapshots for a user (or all users)."""
    if user_id is None:
        _spoiler_user_cache.clear()
        return
    for key in [k for k in _spoiler_user_cache if k[1] == user_id]:
        _spoiler_user_cache.pop(key, None)


@dataclass(frozen=True)
class EffectiveSpoilerPolicy:
    active: bool
    hide_unwatched_images: bool
    hide_unwatched_titles: bool
    hide_future_summaries: bool
    hide_future_season_artwork: bool
    hide_future_cast: bool
    protect_ai_content: bool
    series_override: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "hide_unwatched_images": self.hide_unwatched_images,
            "hide_unwatched_titles": self.hide_unwatched_titles,
            "hide_future_summaries": self.hide_future_summaries,
            "hide_future_season_artwork": self.hide_future_season_artwork,
            "hide_future_cast": self.hide_future_cast,
            "protect_ai_content": self.protect_ai_content,
            "series_override": self.series_override,
        }


def resolve_effective_policy(
    global_prefs: dict[str, Any] | None,
    series_override: str | None = "default",
) -> EffectiveSpoilerPolicy:
    """Resolve effective spoiler protection flags. Fails safe (protected) when unknown."""
    prefs = global_prefs if isinstance(global_prefs, dict) else {}
    override = series_override if series_override in {"default", "on", "off"} else "default"

    if override == "off":
        return EffectiveSpoilerPolicy(
            active=False,
            hide_unwatched_images=False,
            hide_unwatched_titles=False,
            hide_future_summaries=False,
            hide_future_season_artwork=False,
            hide_future_cast=False,
            protect_ai_content=False,
            series_override="off",
        )

    global_enabled = bool(prefs.get("enabled", True))
    active = True if override == "on" else global_enabled
    if not active:
        return EffectiveSpoilerPolicy(
            active=False,
            hide_unwatched_images=False,
            hide_unwatched_titles=False,
            hide_future_summaries=False,
            hide_future_season_artwork=False,
            hide_future_cast=False,
            protect_ai_content=False,
            series_override=override,
        )

    return EffectiveSpoilerPolicy(
        active=True,
        hide_unwatched_images=bool(prefs.get("hide_unwatched_images", True)),
        hide_unwatched_titles=bool(prefs.get("hide_unwatched_titles", True)),
        hide_future_summaries=bool(prefs.get("hide_future_summaries", True)),
        hide_future_season_artwork=bool(prefs.get("hide_future_season_artwork", True)),
        hide_future_cast=bool(prefs.get("hide_future_cast", True)),
        protect_ai_content=bool(prefs.get("protect_ai_content", True)),
        series_override=override,
    )


def _watched_set(progress: dict[str, Any] | None) -> set[tuple[int, int]]:
    if not progress:
        return set()
    return {
        (int(ep["season_number"]), int(ep["episode_number"]))
        for ep in (progress.get("watched_episodes") or [])
        if ep.get("season_number") is not None and ep.get("episode_number") is not None
    }


def _skipped_set(progress: dict[str, Any] | None) -> set[tuple[int, int]]:
    if not progress:
        return set()
    return {
        (int(ep["season_number"]), int(ep["episode_number"]))
        for ep in (progress.get("skipped_episodes") or [])
        if ep.get("season_number") is not None and ep.get("episode_number") is not None
    }


def is_episode_watched(
    progress: dict[str, Any] | None,
    season_number: int,
    episode_number: int,
) -> bool:
    """Return True strictly if (season_number, episode_number) was explicitly marked watched."""
    return (int(season_number), int(episode_number)) in _watched_set(progress)


def is_series_completed(progress: dict[str, Any] | None) -> bool:
    return bool(progress and progress.get("is_series_completed"))


def _redact_episode_teaser(
    ep_obj: dict[str, Any] | None,
    policy: EffectiveSpoilerPolicy,
    progress: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(ep_obj, dict):
        return ep_obj
    s_num = ep_obj.get("season_number") if ep_obj.get("season_number") is not None else ep_obj.get("season")
    e_num = ep_obj.get("episode_number") if ep_obj.get("episode_number") is not None else ep_obj.get("episode")
    if s_num is None or e_num is None:
        return ep_obj
    if is_episode_watched(progress, int(s_num), int(e_num)):
        return ep_obj
    redacted = dict(ep_obj)
    if policy.hide_unwatched_titles:
        redacted["name"] = f"Episode {int(e_num)}"
    return redacted


def _resolve_safe_cover_poster(item: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return a non-spoiler cover poster (Season 1 poster if available, else the series main poster)."""
    from app.models import poster_url as build_poster_url

    s1_url = item.get("season1_poster_url")
    s1_path = item.get("season1_poster_path")
    if s1_url or s1_path:
        return s1_url or build_poster_url(s1_path), s1_path

    seasons = item.get("seasons")
    if isinstance(seasons, list):
        for s in seasons:
            if not isinstance(s, dict):
                continue
            try:
                s_num = int(s.get("season_number"))
            except (TypeError, ValueError):
                continue
            if s_num == 1:
                p_path = s.get("poster_path")
                p_url = s.get("poster_url") or (build_poster_url(p_path) if p_path else None)
                if p_url or p_path:
                    return p_url, p_path
                break

    fallback_path = item.get("poster_path")
    fallback_url = item.get("poster_url") or (build_poster_url(fallback_path) if fallback_path else None)
    return fallback_url, fallback_path


def redact_tv_media_item(
    item: dict[str, Any],
    policy: EffectiveSpoilerPolicy,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Redact potentially spoiling fields from a TV MediaItem (search, trending, on-air, watchlist, continue watching)."""
    if item.get("media_type") != "tv" or not policy.active:
        return item

    completed = is_series_completed(progress)
    out = dict(item)
    if policy.hide_future_season_artwork and not completed:
        safe_url, safe_path = _resolve_safe_cover_poster(item)
        out["poster_url"] = safe_url
        out["poster_path"] = safe_path
        out["backdrop_url"] = None
        out["artwork_protected"] = True
    if policy.hide_future_summaries and not completed:
        out["overview"] = ""
        out["overview_protected"] = True

    if out.get("next_episode_to_air"):
        out["next_episode_to_air"] = _redact_episode_teaser(out["next_episode_to_air"], policy, progress)
    if out.get("last_episode_to_air"):
        out["last_episode_to_air"] = _redact_episode_teaser(out["last_episode_to_air"], policy, progress)

    release_info = out.get("release_info")
    if isinstance(release_info, dict):
        ri = dict(release_info)
        if ri.get("next_episode"):
            ri["next_episode"] = _redact_episode_teaser(ri["next_episode"], policy, progress)
        if ri.get("last_episode"):
            ri["last_episode"] = _redact_episode_teaser(ri["last_episode"], policy, progress)
        out["release_info"] = ri

    out["spoiler_protection"] = policy.to_dict()
    return out


def _highest_completed_season(progress: dict[str, Any] | None) -> int:
    if not progress:
        return 0
    highest = 0
    for sp in progress.get("season_progress") or []:
        if sp.get("completed"):
            highest = max(highest, int(sp.get("season_number") or 0))
    return highest


def redact_tv_details(
    details: dict[str, Any],
    policy: EffectiveSpoilerPolicy,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Redact spoiler-sensitive fields from full TV series details."""
    if details.get("media_type") != "tv":
        return details
    if not policy.active:
        out = dict(details)
        out["spoiler_protection"] = policy.to_dict()
        return out

    completed = is_series_completed(progress)
    out = redact_tv_media_item(details, policy, progress)

    if policy.hide_future_summaries and not completed:
        out["tagline"] = ""
        out["reviews"] = []
        out["news"] = []
        out["reviews_protected"] = True
        out["news_protected"] = True

    if policy.hide_future_season_artwork and not completed:
        out["trailers"] = []
        out["trailers_protected"] = True

    cast_changes = out.get("cast_changes")
    if cast_changes and policy.hide_future_cast and not completed:
        next_season_num = int(cast_changes.get("next_season") or 0)
        if _highest_completed_season(progress) < next_season_num:
            out["cast_changes"] = None
            out["cast_changes_protected"] = True

    out["spoiler_protection"] = policy.to_dict()
    return out


def redact_season_episodes(
    season_data: dict[str, Any],
    policy: EffectiveSpoilerPolicy,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Redact unwatched episode artwork/titles/summaries in a season episode list."""
    out = dict(season_data)
    season_num = int(out.get("season_number") or 0)
    watched = _watched_set(progress)
    skipped = _skipped_set(progress)
    next_ep = (progress or {}).get("next_episode") or {}
    next_pair = (
        (int(next_ep["season_number"]), int(next_ep["episode_number"]))
        if next_ep.get("season_number") is not None and next_ep.get("episode_number") is not None
        else None
    )

    season_completed = False
    for sp in (progress or {}).get("season_progress") or []:
        if int(sp.get("season_number") or 0) == season_num and sp.get("completed"):
            season_completed = True
            break

    if policy.active and policy.hide_future_season_artwork and not season_completed and not is_series_completed(progress):
        out["poster_url"] = None
        out["artwork_protected"] = True

    from app.services.episode_progress_service import is_episode_released

    redacted_episodes: list[dict[str, Any]] = []
    for raw_ep in out.get("episodes") or []:
        ep = dict(raw_ep)
        s_num = int(ep.get("season_number") if ep.get("season_number") is not None else season_num)
        e_num = int(ep.get("episode_number") or 0)
        key = (s_num, e_num)
        is_watched = key in watched
        is_skipped = key in skipped
        released = is_episode_released(ep.get("air_date"))
        is_up_next = next_pair == key

        ep["watched"] = is_watched
        ep["skipped"] = is_skipped
        ep["released"] = released
        ep["is_up_next"] = is_up_next

        if policy.active and not is_watched:
            ep["spoiler_protected"] = True
            if policy.hide_unwatched_images:
                ep["still_url"] = None
            if policy.hide_unwatched_titles:
                ep["name"] = f"Episode {e_num}"
            if policy.hide_future_summaries:
                ep["overview"] = ""
            if policy.hide_future_cast:
                ep["guest_stars"] = []
        else:
            ep["spoiler_protected"] = False

        redacted_episodes.append(ep)

    out["episodes"] = redacted_episodes
    out["spoiler_protection"] = policy.to_dict()
    return out


def redact_episode_detail(
    detail: dict[str, Any],
    policy: EffectiveSpoilerPolicy,
    progress: dict[str, Any] | None = None,
    *,
    allow_reveal: bool = False,
) -> dict[str, Any]:
    """Redact episode details for unwatched episodes, and strip future-looking AI notes when active."""
    s_num = int(detail.get("season_number") or 0)
    e_num = int(detail.get("episode_number") or 0)
    is_watched = is_episode_watched(progress, s_num, e_num)
    completed = is_series_completed(progress)

    out = dict(detail)
    out["watched"] = is_watched
    out["spoiler_protection"] = policy.to_dict()

    if policy.active and not is_watched and not allow_reveal:
        out["spoiler_protected"] = True
        out["can_reveal"] = True
        out["revealed"] = False
        if policy.hide_unwatched_images:
            out["still_url"] = None
        if policy.hide_unwatched_titles:
            out["name"] = f"Episode {e_num}"
        if policy.hide_future_summaries:
            out["summary"] = ""
            out["expanded_description"] = ""
            out["easter_eggs"] = []
            out["funny_lines"] = []
            out["production_notes"] = ""
        if policy.hide_future_cast:
            out["cast"] = []
            out["guest_stars"] = []
        out["future_references"] = []
        out["contradictions"] = []
        out["future_ai_suppressed"] = True
        return out

    out["spoiler_protected"] = False
    out["can_reveal"] = False
    out["revealed"] = bool(allow_reveal and not is_watched)

    if policy.active and policy.protect_ai_content and not completed:
        out["future_references"] = []
        out["contradictions"] = []
        out["future_ai_suppressed"] = True
    else:
        out["future_ai_suppressed"] = False

    return out


def _extract_tv_tmdb_id(item: dict[str, Any]) -> int | None:
    """Extract canonical positive integer TMDB ID from a media or watchlist item."""
    for field in ("tmdb_id", "id"):
        raw = item.get(field)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            val = int(raw)
        except (TypeError, ValueError):
            continue
        if val > 0:
            return val
    return None


async def redact_tv_items_for_user(
    repo: Any,
    user_id: str | None,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Redact all TV items in a list concurrently using user preferences and tracked progress."""
    from app.services import episode_progress_service

    if not items or not any(item.get("media_type") == "tv" for item in items):
        return items

    async def _safe_get_prefs() -> dict[str, Any] | None:
        if not repo or not user_id:
            return None
        try:
            return await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
        except Exception as exc:
            logger.warning("Failed loading spoiler preferences for %s; failing closed: %s", user_id, exc)
            return None

    async def _safe_list_progress() -> list[dict[str, Any]]:
        if not repo or not user_id:
            return []
        try:
            try:
                return await asyncio.to_thread(repo.list_tv_series_progress, user_id, include_episodes=True)
            except TypeError:
                return await asyncio.to_thread(repo.list_tv_series_progress, user_id)
        except Exception as exc:
            logger.warning("Failed listing TV series progress for %s; failing closed: %s", user_id, exc)
            return []

    if repo and user_id:
        cache_key = (id(repo), user_id)
        cached = _spoiler_user_cache.get(cache_key)
        if cached and (time.monotonic() - cached[0]) < _SPOILER_USER_CACHE_TTL_SECONDS:
            global_prefs = copy.deepcopy(cached[1]) if cached[1] is not None else None
            series_list = copy.deepcopy(cached[2])
        else:
            global_prefs, series_list = await asyncio.gather(
                _safe_get_prefs(),
                _safe_list_progress(),
            )
            _spoiler_user_cache[cache_key] = (
                time.monotonic(),
                copy.deepcopy(global_prefs) if global_prefs is not None else None,
                copy.deepcopy(series_list),
            )
    else:
        global_prefs, series_list = await asyncio.gather(
            _safe_get_prefs(),
            _safe_list_progress(),
        )
    series_by_id: dict[int, dict[str, Any]] = {}
    for s in series_list or []:
        raw_tid = s.get("tmdb_id")
        if raw_tid is None or isinstance(raw_tid, bool):
            continue
        try:
            tid_val = int(raw_tid)
        except (TypeError, ValueError):
            continue
        if tid_val > 0:
            series_by_id[tid_val] = s

    unique_tv_ids = {
        tid
        for item in items
        if item.get("media_type") == "tv" and (tid := _extract_tv_tmdb_id(item)) is not None
    }

    active_tracked_ids = [
        tid_int
        for tid_int in unique_tv_ids
        if (
            (series_state := series_by_id.get(tid_int)) is not None
            and series_state.get("tracking_initialized")
            and repo
            and user_id
            and resolve_effective_policy(global_prefs, (series_state or {}).get("spoiler_override", "default")).active
        )
    ]

    seasons_summary_by_id: dict[int, list[dict[str, Any]]] = {}
    seasons_eps_by_key: dict[tuple[int, int], dict[str, Any]] = {}
    missing_ep_map_ids: list[int] = []
    for tid_int in active_tracked_ids:
        if not isinstance(series_by_id.get(tid_int, {}).get("episodes"), dict):
            missing_ep_map_ids.append(tid_int)

    if active_tracked_ids and repo:
        try:
            if hasattr(repo, "list_tv_seasons_batch"):
                seasons_summary_by_id = await asyncio.to_thread(repo.list_tv_seasons_batch, active_tracked_ids)
            else:
                res_list = await asyncio.gather(*(asyncio.to_thread(repo.list_tv_seasons, tid) for tid in active_tracked_ids))
                seasons_summary_by_id = dict(zip(active_tracked_ids, res_list))
        except Exception as exc:
            logger.warning("Failed batch listing TV seasons for %s: %s", user_id, exc)

        season_keys_to_fetch: list[tuple[int, int]] = []
        for tid_int in active_tracked_ids:
            for s in seasons_summary_by_id.get(tid_int, []):
                s_num = int(s.get("season_number") or 0)
                if s_num > 0:
                    season_keys_to_fetch.append((tid_int, s_num))

        if season_keys_to_fetch:
            try:
                if hasattr(repo, "get_tv_seasons_batch"):
                    seasons_eps_by_key = await asyncio.to_thread(repo.get_tv_seasons_batch, season_keys_to_fetch)
                else:
                    res_seasons = await asyncio.gather(
                        *(asyncio.to_thread(repo.get_tv_season, tid, s_num) for tid, s_num in season_keys_to_fetch)
                    )
                    for key, val in zip(season_keys_to_fetch, res_seasons):
                        if val is not None:
                            seasons_eps_by_key[key] = val
            except Exception as exc:
                logger.warning("Failed batch fetching TV seasons for %s: %s", user_id, exc)

    ep_maps_by_id: dict[int, dict[tuple[int, int], dict[str, Any]]] = {}
    if missing_ep_map_ids and repo and user_id:
        fetched_maps = await asyncio.gather(
            *(asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tid) for tid in missing_ep_map_ids),
            return_exceptions=True,
        )
        for tid, res_map in zip(missing_ep_map_ids, fetched_maps):
            if isinstance(res_map, dict):
                ep_maps_by_id[tid] = res_map

    def _build_ctx_sync(tid_int: int) -> tuple[int, EffectiveSpoilerPolicy, dict[str, Any] | None]:
        series_state = series_by_id.get(tid_int)
        override = (series_state or {}).get("spoiler_override", "default")
        policy = resolve_effective_policy(global_prefs, override)
        if not policy.active or not repo or not user_id or not series_state or not series_state.get("tracking_initialized"):
            return tid_int, policy, None

        try:
            embedded_eps = series_state.get("episodes")
            ep_map = embedded_eps if isinstance(embedded_eps, dict) else ep_maps_by_id.get(tid_int, {})
            seasons_summary = seasons_summary_by_id.get(tid_int, [])
            regular_seasons = [s for s in seasons_summary if int(s.get("season_number") or 0) > 0]
            expected_seasons = [s for s in regular_seasons if int(s.get("episode_count") or 0) > 0]
            seasons_eps = [
                cs
                for s in regular_seasons
                if (cs := seasons_eps_by_key.get((tid_int, int(s["season_number"])))) is not None
            ]
            if seasons_eps:
                progress = episode_progress_service.compute_series_progress(
                    tmdb_id=tid_int,
                    series_state=series_state,
                    episode_map=ep_map,
                    seasons_episodes=seasons_eps,
                )
                loaded_season_nums = {int(cs.get("season_number") or 0) for cs in seasons_eps}
                expected_season_nums = {int(s["season_number"]) for s in expected_seasons}
                if not expected_season_nums or not expected_season_nums.issubset(loaded_season_nums):
                    progress["is_series_completed"] = False
            else:
                current_run = int(series_state.get("current_rewatch_number") or 0)
                progress = {
                    "tmdb_id": tid_int,
                    "watched_episodes": [
                        {"season_number": s, "episode_number": e}
                        for (s, e), rec in ep_map.items()
                        if rec.get("status") == "watched" and int(rec.get("rewatch_watched_run", -1)) >= current_run
                    ],
                    "is_series_completed": False,
                }
            return tid_int, policy, progress
        except Exception as exc:
            logger.warning("Failed building TV spoiler context for %s/%s; failing closed: %s", user_id, tid_int, exc)
            return tid_int, policy, None

    progress_cache = {tid: (pol, prog) for tid, pol, prog in (_build_ctx_sync(tid) for tid in unique_tv_ids)}

    out: list[dict[str, Any]] = []
    for item in items:
        if item.get("media_type") != "tv":
            out.append(item)
            continue
        tid = _extract_tv_tmdb_id(item)
        if tid is None or tid not in progress_cache:
            policy = resolve_effective_policy(global_prefs, "default")
            out.append(redact_tv_media_item(item, policy, None))
            continue
        policy, progress = progress_cache[tid]
        out.append(redact_tv_media_item(item, policy, progress))
    return out
