"""API routes for durable TV episode tracking, Continue Watching, and spoiler preferences."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import get_current_user, require_cookie_csrf_and_origin
from app.services import episode_progress_service, spoiler_policy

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
    return await asyncio.to_thread(repo.get_spoiler_preferences, _uid(current_user))


@router.put("/spoiler-preferences")
async def update_spoiler_preferences(
    body: SpoilerPreferencesUpdate,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    repo = _require_repo(request)
    patch = body.model_dump(exclude_none=True)
    return await asyncio.to_thread(repo.save_spoiler_preferences, _uid(current_user), patch)


@router.get("/tv/continue-watching")
async def get_continue_watching(
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    repo = _require_repo(request)
    tmdb = getattr(request.app.state, "tmdb", None)
    user_id = _uid(current_user)
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    raw_items = await episode_progress_service.get_continue_watching(repo, tmdb, user_id)
    redacted_items: list[dict[str, Any]] = []
    for item in raw_items:
        progress = item.get("progress")
        override = (progress or {}).get("spoiler_override", "default")
        policy = spoiler_policy.resolve_effective_policy(global_prefs, override)
        redacted_card = spoiler_policy.redact_tv_media_item(item, policy, progress)
        redacted_card["spoiler_protection"] = policy.to_dict()
        redacted_items.append(redacted_card)
    return {"items": redacted_items}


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
    progress = await episode_progress_service.get_progress(repo, tmdb, user_id, tmdb_id)
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, progress.get("spoiler_override"))
    progress["effective_spoiler_policy"] = policy.to_dict()
    return progress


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
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, res["progress"].get("spoiler_override"))
    res["progress"]["effective_spoiler_policy"] = policy.to_dict()
    return res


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
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, res["progress"].get("spoiler_override"))
    res["progress"]["effective_spoiler_policy"] = policy.to_dict()
    return res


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
    res = await episode_progress_service.mark_watched_through(
        repo,
        tmdb,
        user_id,
        tmdb_id,
        season_number=body.season_number,
        episode_number=body.episode_number,
        series_title=body.series_title,
    )
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, res["progress"].get("spoiler_override"))
    res["progress"]["effective_spoiler_policy"] = policy.to_dict()
    return res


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
    progress = await episode_progress_service.undo_progress(
        repo,
        tmdb,
        user_id,
        tmdb_id,
        body.previous_state,
    )
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, progress.get("spoiler_override"))
    progress["effective_spoiler_policy"] = policy.to_dict()
    return {"progress": progress}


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
    res = await episode_progress_service.start_rewatch(repo, tmdb, user_id, tmdb_id)
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, res["progress"].get("spoiler_override"))
    res["progress"]["effective_spoiler_policy"] = policy.to_dict()
    return res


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
    progress = await episode_progress_service.update_series_settings(
        repo,
        tmdb,
        user_id,
        tmdb_id,
        on_hold=body.on_hold,
        spoiler_override=body.spoiler_override,
        series_title=body.series_title,
    )
    global_prefs = await asyncio.to_thread(repo.get_spoiler_preferences, user_id)
    policy = spoiler_policy.resolve_effective_policy(global_prefs, progress.get("spoiler_override"))
    progress["effective_spoiler_policy"] = policy.to_dict()
    return progress
