import logging
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from app.auth import get_current_user
from app.routers.movies import require_tmdb_client
from app.services import episode_service
from app.services.episode_cache_service import (
    EpisodeAuthError,
    EpisodeCacheService,
    EpisodeFetchError,
    EpisodeKeyError,
)
from app.services.tmdb import TmdbClient, TmdbUpstreamError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/tv",
    tags=["episodes"],
    dependencies=[Depends(get_current_user), Depends(require_tmdb_client)],
)

cache_router = APIRouter(
    prefix="/api/episodes",
    tags=["episodes-cache"],
    dependencies=[Depends(get_current_user)],
)


def _require_cache_service(request: Request) -> EpisodeCacheService:
    svc = getattr(request.app.state, "episode_cache_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="Episode cache service unavailable")
    return svc


def _extract_user_id(current_user: Any) -> str | None:
    if not current_user:
        return None
    if isinstance(current_user, str):
        return current_user.strip() or None
    uid = getattr(current_user, "uid", None)
    if isinstance(uid, str):
        return uid.strip() or None
    return None


def _require_authenticated_uid_for_byok(user_id: str | None, user_api_key: str | None) -> None:
    if user_api_key and user_api_key.strip() and not (user_id and user_id.strip()):
        raise HTTPException(
            status_code=401,
            detail="Authenticated user is required when supplying X-User-Api-Key",
        )


def _validate_tmdb_id(tmdb_id: int) -> None:
    if tmdb_id <= 0 or tmdb_id > 2_147_483_647:
        raise HTTPException(status_code=400, detail="Invalid tmdb_id")


@router.get("/{tmdb_id}/seasons")
async def list_tv_seasons(
    tmdb_id: int,
    request: Request,
    force_refresh: bool = Query(False),
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    tmdb: TmdbClient = request.app.state.tmdb
    repo = getattr(request.app.state, "watchlist_repo", None)
    user_id = getattr(current_user, "uid", str(current_user)) if current_user else None
    try:
        return await episode_service.get_seasons(
            tmdb, repo, tmdb_id, force_refresh=force_refresh, user_id=user_id
        )
    except HTTPException:
        raise
    except TmdbUpstreamError as exc:
        logger.error("TV seasons upstream failed for %s (%s): %s", tmdb_id, exc.status_code, exc.detail)
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="TV show not found")
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as exc:
        logger.error("TV seasons failed for %s: %s", tmdb_id, exc)
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/{tmdb_id}/seasons/{season_number}")
async def get_tv_season_episodes(
    tmdb_id: int,
    season_number: int,
    request: Request,
    force_refresh: bool = Query(False),
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    if season_number < 0 or season_number > 500:
        raise HTTPException(status_code=400, detail="Invalid season_number")
    tmdb: TmdbClient = request.app.state.tmdb
    repo = getattr(request.app.state, "watchlist_repo", None)
    user_id = getattr(current_user, "uid", str(current_user)) if current_user else None
    try:
        return await episode_service.get_season_episodes(
            tmdb, repo, tmdb_id, season_number, force_refresh=force_refresh, user_id=user_id
        )
    except HTTPException:
        raise
    except TmdbUpstreamError as exc:
        logger.error(
            "TV season upstream failed for %s S%s (%s): %s",
            tmdb_id,
            season_number,
            exc.status_code,
            exc.detail,
        )
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="TV season not found")
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as exc:
        logger.error("TV season failed for %s S%s: %s", tmdb_id, season_number, exc)
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/{tmdb_id}/seasons/{season_number}/episodes/{episode_number}")
async def get_tv_episode_detail(
    tmdb_id: int,
    season_number: int,
    episode_number: int,
    request: Request,
    force_refresh: bool = Query(False),
    reveal: bool = Query(False),
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    _validate_tmdb_id(tmdb_id)
    if season_number < 0 or season_number > 500:
        raise HTTPException(status_code=400, detail="Invalid season_number")
    if episode_number <= 0 or episode_number > 5000:
        raise HTTPException(status_code=400, detail="Invalid episode_number")
    tmdb: TmdbClient = request.app.state.tmdb
    repo = getattr(request.app.state, "watchlist_repo", None)
    cache_service = getattr(request.app.state, "episode_cache_service", None)
    user_id = _extract_user_id(current_user)
    try:
        return await episode_service.get_episode_detail(
            tmdb,
            repo,
            tmdb_id,
            season_number,
            episode_number,
            force_refresh=force_refresh,
            user_id=user_id,
            allow_reveal=reveal,
            cache_service=cache_service,
        )
    except HTTPException:
        raise
    except TmdbUpstreamError as exc:
        logger.error(
            "TV episode upstream failed for %s S%sE%s (%s): %s",
            tmdb_id,
            season_number,
            episode_number,
            exc.status_code,
            exc.detail,
        )
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="TV episode not found")
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as exc:
        logger.error("TV episode failed for %s S%sE%s: %s", tmdb_id, season_number, episode_number, exc)
        raise HTTPException(status_code=502, detail="Upstream media service error")


@cache_router.get("/shows/{show_slug}")
async def get_cached_show_index(
    show_slug: str,
    request: Request,
) -> dict[str, Any]:
    svc = _require_cache_service(request)
    try:
        doc = await svc.get_show_index(show_slug)
    except EpisodeKeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if doc is None:
        raise HTTPException(status_code=404, detail="Show index not found")
    return doc


@cache_router.get("/{canonical_key}/metadata-status")
async def get_cached_episode_metadata_status(
    canonical_key: str,
    request: Request,
    x_user_api_key: str | None = Header(default=None, alias="X-User-Api-Key"),
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    svc = _require_cache_service(request)
    user_id = _extract_user_id(current_user)
    _require_authenticated_uid_for_byok(user_id, x_user_api_key)
    try:
        return await svc.get_metadata_status(
            canonical_key,
            user_id=user_id,
            user_api_key=x_user_api_key,
        )
    except EpisodeAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except EpisodeKeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@cache_router.get("/{canonical_key}")
async def get_cached_episode(
    canonical_key: str,
    request: Request,
    show_id: int | None = Query(default=None),
    show_title: str | None = Query(default=None),
    x_user_api_key: str | None = Header(default=None, alias="X-User-Api-Key"),
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    svc = _require_cache_service(request)
    user_id = _extract_user_id(current_user)
    _require_authenticated_uid_for_byok(user_id, x_user_api_key)
    try:
        return await svc.get_episode(
            canonical_key,
            show_id=show_id,
            show_title=show_title,
            user_id=user_id,
            user_api_key=x_user_api_key,
        )
    except EpisodeAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except EpisodeKeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except EpisodeFetchError as exc:
        logger.warning("Episode cache miss fetch failed for %s: %s", canonical_key, exc)
        raise HTTPException(status_code=502, detail="Failed to fetch episode metadata")
