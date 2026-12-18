"""API routes for durable TV episode tracking, Continue Watching, and spoiler preferences."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Any, Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import get_current_user, require_cookie_csrf_and_origin
from app.services import episode_progress_service, spoiler_policy
from app.services.tmdb import TmdbUpstreamError

logger = logging.getLogger(__name__)

_CW_CACHE_TTL_SECONDS = 60.0
_cw_cache: dict[tuple[int, str], tuple[float, list[dict[str, Any]]]] = {}


def invalidate_continue_watching_cache(user_id: str | None = None) -> None:
    """Invalidate per-user Continue Watching and spoiler caches after progress/pref mutations."""
    spoiler_policy.invalidate_user_spoiler_cache(user_id)
    if user_id is None:
        _cw_cache.clear()
        return
    for key in [k for k in _cw_cache if k[1] == user_id]:
        _cw_cache.pop(key, None)

router = APIRouter(
    prefix="/api",
    tags=["tv-progress"],
    dependencies=[Depends(get_current_user), Depends(require_cookie_csrf_and_origin)],
)


def _uid(current_user: Any) -> str:
    return getattr(current_user, "uid", str(current_user))


def _require_repo(request: Request):
    repo = getattr(request.app.state, "watchlist_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="Database repository not configured")
    return repo


def _validate_tmdb_id(tmdb_id: int) -> None:
    if tmdb_id <= 0 or tmdb_id > 2_147_483_647:
        raise HTTPException(status_code=400, detail="Invalid tmdb_id")


async def _safe_get_spoiler_prefs(repo: Any, user_id: str) -> dict[str, Any] | None:
    try:
        return await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    except Exception as exc:
        logger.warning("Failed reading spoiler preferences for %s; failing closed: %s", user_id, exc)
        return None


async def _attach_effective_policy(
    repo: Any,
    user_id: str,
    progress: dict[str, Any],
) -> dict[str, Any]:
    global_prefs = await _safe_get_spoiler_prefs(repo, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, progress.get("spoiler_override"))
    progress["effective_spoiler_policy"] = policy.to_dict()
    return progress


async def _run_tv_route(op_name: str, fn: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    try:
        return await fn()
    except HTTPException:
        raise
    except TmdbUpstreamError as exc:
        logger.error("TV progress %s upstream failed (%s): %s", op_name, exc.status_code, exc.detail)
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="TV show or episode not found")
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as exc:
        logger.exception("TV progress %s failed unexpectedly: %s", op_name, exc)
        raise HTTPException(status_code=500, detail="Internal server error")


class SpoilerPreferencesUpdate(BaseModel):
    enabled: bool | None = None
    hide_unwatched_images: bool | None = None
    hide_unwatched_titles: bool | None = None
    hide_future_summaries: bool | None = None
    hide_future_season_artwork: bool | None = None
    hide_future_cast: bool | None = None
    protect_ai_content: bool | None = None


class InitializeProgressRequest(BaseModel):
    mode: Literal["beginning", "midway", "completed"]
    season_number: int | None = Field(default=None, ge=1, le=500)
    episode_number: int | None = Field(default=None, ge=1, le=5000)
    series_title: str | None = Field(default=None, max_length=300)


class EpisodeStatusRequest(BaseModel):
    season_number: int = Field(..., ge=0, le=500)
    episode_number: int = Field(..., ge=1, le=5000)
    status: Literal["watched", "unwatched", "skipped"]
    series_title: str | None = Field(default=None, max_length=300)
    idempotency_key: str | None = Field(default=None, max_length=128)


class MarkThroughRequest(BaseModel):
    season_number: int = Field(..., ge=1, le=500)
    episode_number: int = Field(..., ge=1, le=5000)
    series_title: str | None = Field(default=None, max_length=300)


class UndoProgressRequest(BaseModel):
    previous_state: dict[str, Any]


class SeriesSettingsRequest(BaseModel):
    on_hold: bool | None = None
    spoiler_override: Literal["default", "on", "off"] | None = None
    series_title: str | None = Field(default=None, max_length=300)


@router.get("/spoiler-preferences")
async def get_spoiler_preferences(
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    repo = _require_repo(request)
    user_id = _uid(current_user)
    return await _run_tv_route(
        "get_spoiler_preferences",
        lambda: asyncio.to_thread(repo.get_spoiler_preferences, user_id),
    )


@router.put("/spoiler-preferences")
async def update_spoiler_preferences(
    body: SpoilerPreferencesUpdate,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    repo = _require_repo(request)
    user_id = _uid(current_user)
    patch = body.model_dump(exclude_none=True)

    async def _op() -> dict[str, Any]:
        saved = await asyncio.to_thread(repo.save_spoiler_preferences, user_id, patch)
        invalidate_continue_watching_cache(user_id)
        return saved

    return await _run_tv_route("update_spoiler_preferences", _op)


@router.get("/tv/continue-watching")
async def get_continue_watching(
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        cache_key = (id(repo), user_id)
        cached = _cw_cache.get(cache_key)
        if cached and (time.monotonic() - cached[0]) < _CW_CACHE_TTL_SECONDS:
            return {"items": copy.deepcopy(cached[1])}

        global_prefs, raw_items = await asyncio.gather(
            _safe_get_spoiler_prefs(repo, user_id),
            episode_progress_service.get_continue_watching(repo, tmdb, user_id),
        )
        redacted_items: list[dict[str, Any]] = []
        for item in raw_items:
            progress = item.get("progress")
            override = (progress or {}).get("spoiler_override", "default")
            policy = spoiler_policy.resolve_effective_policy(global_prefs, override)
            redacted_card = spoiler_policy.redact_tv_media_item(item, policy, progress)
            redacted_card["spoiler_protection"] = policy.to_dict()
            redacted_items.append(redacted_card)
        _cw_cache[cache_key] = (time.monotonic(), copy.deepcopy(redacted_items))
        return {"items": redacted_items}

    return await _run_tv_route("get_continue_watching", _op)


@router.get("/tv/{tmdb_id}/progress")
async def get_tv_progress(
    tmdb_id: int,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        progress = await episode_progress_service.get_progress(repo, tmdb, user_id, tmdb_id)
        invalidate_continue_watching_cache(user_id)
        return await _attach_effective_policy(repo, user_id, progress)

    return await _run_tv_route(f"get_tv_progress({tmdb_id})", _op)


@router.post("/tv/{tmdb_id}/progress/initialize")
async def initialize_tv_progress(
    tmdb_id: int,
    body: InitializeProgressRequest,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        res = await episode_progress_service.initialize_progress(
            repo,
            tmdb,
            user_id,
            tmdb_id,
            mode=body.mode,
            season_number=body.season_number,
            episode_number=body.episode_number,
            series_title=body.series_title,
        )
        invalidate_continue_watching_cache(user_id)
        await _attach_effective_policy(repo, user_id, res["progress"])
        return res

    return await _run_tv_route(f"initialize_tv_progress({tmdb_id})", _op)


@router.put("/tv/{tmdb_id}/progress/episode")
async def update_episode_progress(
    tmdb_id: int,
    body: EpisodeStatusRequest,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        res = await episode_progress_service.set_episode_status(
            repo,
            tmdb,
            user_id,
            tmdb_id,
            season_number=body.season_number,
            episode_number=body.episode_number,
            status=body.status,
            series_title=body.series_title,
            idempotency_key=body.idempotency_key,
        )
        invalidate_continue_watching_cache(user_id)
        await _attach_effective_policy(repo, user_id, res["progress"])
        return res

    return await _run_tv_route(f"update_episode_progress({tmdb_id})", _op)


@router.post("/tv/{tmdb_id}/progress/mark-through")
async def mark_tv_watched_through(
    tmdb_id: int,
    body: MarkThroughRequest,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        res = await episode_progress_service.mark_watched_through(
            repo,
            tmdb,
            user_id,
            tmdb_id,
            season_number=body.season_number,
            episode_number=body.episode_number,
            series_title=body.series_title,
        )
        invalidate_continue_watching_cache(user_id)
        await _attach_effective_policy(repo, user_id, res["progress"])
        return res

    return await _run_tv_route(f"mark_tv_watched_through({tmdb_id})", _op)


@router.post("/tv/{tmdb_id}/progress/undo")
async def undo_tv_progress(
    tmdb_id: int,
    body: UndoProgressRequest,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        progress = await episode_progress_service.undo_progress(
            repo,
            tmdb,
            user_id,
            tmdb_id,
            body.previous_state,
        )
        invalidate_continue_watching_cache(user_id)
        await _attach_effective_policy(repo, user_id, progress)
        return {"progress": progress}

    return await _run_tv_route(f"undo_tv_progress({tmdb_id})", _op)


@router.post("/tv/{tmdb_id}/progress/rewatch")
async def start_tv_rewatch(
    tmdb_id: int,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        res = await episode_progress_service.start_rewatch(repo, tmdb, user_id, tmdb_id)
        invalidate_continue_watching_cache(user_id)
        await _attach_effective_policy(repo, user_id, res["progress"])
        return res

    return await _run_tv_route(f"start_tv_rewatch({tmdb_id})", _op)


@router.patch("/tv/{tmdb_id}/progress/settings")
async def update_tv_series_settings(
    tmdb_id: int,
    body: SeriesSettingsRequest,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)

    async def _op() -> dict[str, Any]:
        progress = await episode_progress_service.update_series_settings(
            repo,
            tmdb,
            user_id,
            tmdb_id,
            on_hold=body.on_hold,
            spoiler_override=body.spoiler_override,
            series_title=body.series_title,
        )
        invalidate_continue_watching_cache(user_id)
        return await _attach_effective_policy(repo, user_id, progress)

    return await _run_tv_route(f"update_tv_series_settings({tmdb_id})", _op)
