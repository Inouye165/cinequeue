import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.auth import get_current_user
from app.routers.movies import require_tmdb_client
from app.services import episode_service
from app.services.tmdb import TmdbClient, TmdbUpstreamError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/tv",
    tags=["episodes"],
    dependencies=[Depends(get_current_user), Depends(require_tmdb_client)],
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
    user_id = getattr(current_user, "uid", str(current_user)) if current_user else None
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
