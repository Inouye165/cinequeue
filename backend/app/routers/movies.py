import asyncio
import copy
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, Depends

from app.auth import get_current_user
from app.services import episode_progress_service, spoiler_policy
from app.services.tmdb import TmdbClient, TmdbUpstreamError, fetch_news

logger = logging.getLogger(__name__)

# Shape-compatible placeholder used when TMDB watch providers are temporarily unavailable.
_EMPTY_WATCH_PROVIDERS: dict[str, Any] = {
    "link": None,
    "categories": {"streaming": [], "free": [], "rent": [], "buy": []},
    "is_free_streaming": False,
    "is_on_sale": False,
    "buy_original_price": None,
    "buy_current_price": None,
}


async def _enrich_with_watch_providers(
    tmdb: TmdbClient,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach cached watch_providers synchronously and concurrently fetch misses."""
    if not items or not hasattr(tmdb, "get_watch_providers"):
        return items

    missing: list[dict[str, Any]] = []
    has_sync_cache = isinstance(getattr(tmdb, "_cache", None), dict) and callable(
        getattr(tmdb, "get_cached_watch_providers", None)
    )
    for item in items:
        if item.get("watch_providers"):
            continue
        media_type = item.get("media_type")
        tmdb_id = item.get("id")
        if media_type not in ("movie", "tv") or not isinstance(tmdb_id, int):
            continue
        if has_sync_cache:
            cached = tmdb.get_cached_watch_providers(media_type, tmdb_id)
            if isinstance(cached, dict):
                item["watch_providers"] = cached
                continue
        missing.append(item)

    if not missing:
        return items

    sem = asyncio.Semaphore(10)

    async def _attach(item: dict[str, Any]) -> None:
        async with sem:
            try:
                providers = await tmdb.get_watch_providers(item["media_type"], item["id"])
                if isinstance(providers, dict):
                    item["watch_providers"] = providers
            except Exception:
                pass

    try:
        await asyncio.wait_for(
            asyncio.gather(*(_attach(item) for item in missing[:8]), return_exceptions=True),
            timeout=1.2,
        )
    except asyncio.TimeoutError:
        logger.debug("Timed out enriching some list items with watch_providers")
    return items

def require_tmdb_client(request: Request) -> TmdbClient:
    tmdb = getattr(request.app.state, "tmdb", None)
    if not tmdb:
        raise HTTPException(status_code=503, detail="Media service is not configured")
    return tmdb


router = APIRouter(
    prefix="/api",
    tags=["movies"],
    dependencies=[Depends(get_current_user), Depends(require_tmdb_client)],
)


async def _redact_tv_items_for_user(
    request: Request,
    current_user: Any,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    repo = getattr(request.app.state, "watchlist_repo", None)
    user_id = getattr(current_user, "uid", str(current_user)) if current_user else None
    return await spoiler_policy.redact_tv_items_for_user(repo, user_id, items)


@router.get("/search")
async def search(
    request: Request,
    q: str | None = Query(None, min_length=1, max_length=200),
    actor: list[str] | None = Query(None),
    actors: list[str] | None = Query(None),
    director: str | None = Query(None, max_length=120),
    year: int | None = Query(None),
    year_before: int | None = Query(None),
    year_after: int | None = Query(None),
    year_from: int | None = Query(None),
    year_to: int | None = Query(None),
    media_type: str = Query("all"),
    current_user: Any = Depends(get_current_user),
) -> list[dict[str, Any]]:
    tmdb: TmdbClient = request.app.state.tmdb
    all_actors: list[str] = []
    if actor:
        all_actors.extend(actor)


    if actors:
        all_actors.extend(actors)
    if len(all_actors) > 10 or any(len(a) > 120 for a in all_actors):
        raise HTTPException(status_code=400, detail="At most 10 actor filters (<= 120 chars each) are supported")

    has_filters = bool(
        all_actors
        or (director and director.strip())
        or year is not None
        or year_before is not None
        or year_after is not None
        or year_from is not None
        or year_to is not None
        or (media_type and media_type != "all")
    )

    clean_q = q.strip() if q else None

    if not clean_q and not has_filters:
        return []

    logger.info(
        f"Search request - query: '{clean_q}', actors: {all_actors}, director: '{director}', "
        f"year: {year}, year_before: {year_before}, year_after: {year_after}, "
        f"year_from: {year_from}, year_to: {year_to}, media_type: '{media_type}'"
    )

    try:
        if has_filters:
            result = await tmdb.discover(
                query=clean_q,
                actors=all_actors,
                director=director,
                year=year,
                year_before=year_before,
                year_after=year_after,
                year_from=year_from,
                year_to=year_to,
                media_type=media_type,
            )
        else:
            result = await tmdb.search(clean_q or "")
        logger.info(f"Search returned {len(result)} results")
        enriched = await _enrich_with_watch_providers(tmdb, result)
        return await _redact_tv_items_for_user(request, current_user, enriched)
    except TmdbUpstreamError as e:
        logger.error("Search upstream failed (%s): %s", e.status_code, e.detail)
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as e:
        logger.error(f"Search failed: {e}")
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/upcoming")
async def upcoming(request: Request, response: Response) -> list[dict[str, Any]]:
    logger.info("Upcoming movies request")
    response.headers["Cache-Control"] = "private, max-age=300, stale-while-revalidate=600"
    tmdb: TmdbClient = request.app.state.tmdb
    try:
        result = await tmdb.upcoming_movies()
        logger.info(f"Upcoming returned {len(result)} results")
        return await _enrich_with_watch_providers(tmdb, result)
    except TmdbUpstreamError as e:
        logger.error("Upcoming movies upstream failed (%s): %s", e.status_code, e.detail)
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as e:
        logger.error(f"Upcoming movies failed: {e}")
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/now-playing")
async def now_playing(request: Request, response: Response) -> list[dict[str, Any]]:
    logger.info("Now playing request")
    response.headers["Cache-Control"] = "private, max-age=300, stale-while-revalidate=600"
    tmdb: TmdbClient = request.app.state.tmdb
    try:
        result = await tmdb.now_playing()
        logger.info(f"Now playing returned {len(result)} results")
        return await _enrich_with_watch_providers(tmdb, result)
    except TmdbUpstreamError as e:
        logger.error("Now playing upstream failed (%s): %s", e.status_code, e.detail)
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as e:
        logger.error(f"Now playing failed: {e}")
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/trending")
async def trending(
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> list[dict[str, Any]]:
    logger.info("Trending request")
    tmdb: TmdbClient = request.app.state.tmdb
    try:
        result = await tmdb.trending()
        logger.info(f"Trending returned {len(result)} results")
        enriched = await _enrich_with_watch_providers(tmdb, result)
        return await _redact_tv_items_for_user(request, current_user, enriched)
    except TmdbUpstreamError as e:
        logger.error("Trending upstream failed (%s): %s", e.status_code, e.detail)
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as e:
        logger.error(f"Trending failed: {e}")
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/on-air")
async def on_air(
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> list[dict[str, Any]]:
    logger.info("On air TV request")
    tmdb: TmdbClient = request.app.state.tmdb
    try:
        result = await tmdb.on_air_tv()
        logger.info(f"On air TV returned {len(result)} results")
        enriched = await _enrich_with_watch_providers(tmdb, result)
        return await _redact_tv_items_for_user(request, current_user, enriched)
    except TmdbUpstreamError as e:
        logger.error("On air TV upstream failed (%s): %s", e.status_code, e.detail)
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as e:
        logger.error(f"On air TV failed: {e}")
        raise HTTPException(status_code=502, detail="Upstream media service error")


@router.get("/{media_type}/{tmdb_id}")
async def media_details(
    media_type: str,
    tmdb_id: int,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> dict[str, Any]:
    logger.info(f"Media details request: {media_type}/{tmdb_id}")
    if media_type not in {"movie", "tv"} or tmdb_id <= 0 or tmdb_id > 2_147_483_647:
        logger.warning(f"Invalid media_type: {media_type}")
        raise HTTPException(status_code=400, detail="media_type must be movie or tv")
    tmdb: TmdbClient = request.app.state.tmdb
    try:
        repo = getattr(request.app.state, "watchlist_repo", None)

        async def _lookup_user_rating() -> int | None:
            if not (repo and current_user):
                return None
            try:
                user_id = getattr(current_user, "uid", str(current_user))
                match_r = await asyncio.to_thread(repo.get_rated_movie, user_id, media_type, tmdb_id)
                if match_r and isinstance(match_r, dict):
                    return match_r.get("rating")
                w_item = await asyncio.to_thread(repo.get_item, user_id, media_type, tmdb_id)
                if w_item and w_item.get("user_rating"):
                    return w_item.get("user_rating")
            except Exception as e:
                logger.warning(f"Could not retrieve user rating for {media_type}/{tmdb_id}: {e}")
            return None

        # Run core details alongside independent secondary sections concurrently.
        # Only release_info for TV reuses details; movie release_info, watch_providers,
        # reviews, trailers, and user_rating have zero dependency on details.
        async def _fetch_release_info() -> dict[str, Any]:
            if media_type == "movie":
                return await tmdb.get_release_info(media_type, tmdb_id)
            return {}

        primary_parts = (
            ("details", tmdb.get_details(media_type, tmdb_id)),
            ("watch_providers", tmdb.get_watch_providers(media_type, tmdb_id)),
            ("reviews", tmdb.get_reviews(media_type, tmdb_id)),
            ("release_info", _fetch_release_info()),
            ("trailers", tmdb.get_videos(media_type, tmdb_id)),
            ("user_rating", _lookup_user_rating()),
        )
        primary_results = await asyncio.gather(*(p[1] for p in primary_parts), return_exceptions=True)
        primary_map = {name: res for (name, _), res in zip(primary_parts, primary_results)}

        details_res = primary_map["details"]
        if isinstance(details_res, BaseException):
            raise details_res
        details = details_res

        next_season = None
        if media_type == "tv" and details.get("seasons"):
            next_season = tmdb.get_next_season(details["seasons"])

        async def _fetch_cast_changes():
            if media_type == "tv" and next_season:
                return await tmdb.get_season_cast_changes(tmdb_id, next_season["season_number"])
            return None

        async def _fetch_tv_release_info() -> dict[str, Any]:
            return await tmdb.get_release_info("tv", tmdb_id)

        async def _fetch_news_bounded() -> list[dict[str, Any]]:
            return await asyncio.wait_for(fetch_news(details["title"]), timeout=2.0)

        followup_parts = [
            ("news", _fetch_news_bounded(), []),
            ("cast_changes", _fetch_cast_changes(), None),
        ]
        if media_type == "tv":
            followup_parts.append(("release_info", _fetch_tv_release_info(), {}))

        followup_results = await asyncio.gather(*(p[1] for p in followup_parts), return_exceptions=True)

        secondary: dict[str, Any] = {}
        for name, default in (
            ("watch_providers", _EMPTY_WATCH_PROVIDERS),
            ("reviews", []),
            ("release_info", {}),
            ("trailers", []),
            ("user_rating", None),
        ):
            res = primary_map[name]
            if isinstance(res, asyncio.CancelledError):
                raise res
            if isinstance(res, BaseException):
                logger.warning(
                    "Media details section %s unavailable for %s/%s: %s",
                    name, media_type, tmdb_id, type(res).__name__,
                )
                secondary[name] = copy.deepcopy(default)
            else:
                secondary[name] = res

        for (name, _, default), res in zip(followup_parts, followup_results):
            if isinstance(res, asyncio.CancelledError):
                raise res
            if isinstance(res, BaseException):
                logger.warning(
                    "Media details section %s unavailable for %s/%s: %s",
                    name, media_type, tmdb_id, type(res).__name__,
                )
                secondary[name] = copy.deepcopy(default)
            else:
                secondary[name] = res

        logger.info(f"Media details retrieved successfully for {media_type}/{tmdb_id}")
        payload = {
            **details,
            "watch_providers": secondary["watch_providers"],
            "reviews": secondary["reviews"],
            "release_info": secondary["release_info"],
            "news": secondary["news"],
            "trailers": secondary["trailers"],
            "next_season": next_season,
            "cast_changes": secondary["cast_changes"],
            "user_rating": secondary["user_rating"],
        }
        if media_type == "tv":
            user_id = getattr(current_user, "uid", str(current_user)) if current_user else None
            policy = spoiler_policy.resolve_effective_policy(None, "default")
            progress = None
            if repo and user_id:
                try:
                    global_prefs, series_state = await asyncio.gather(
                        asyncio.to_thread(repo.get_spoiler_preferences, user_id),
                        asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id),
                    )
                    policy = spoiler_policy.resolve_effective_policy(
                        global_prefs,
                        (series_state or {}).get("spoiler_override", "default"),
                    )
                    if series_state and series_state.get("tracking_initialized"):
                        regular_seasons_meta = [
                            s
                            for s in (details.get("seasons") or [])
                            if s.get("season_number") is not None and int(s["season_number"]) > 0
                        ]
                        expected_regular_seasons = [
                            s for s in regular_seasons_meta if int(s.get("episode_count") or 0) > 0
                        ]
                        ep_map, *season_results = await asyncio.gather(
                            asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id),
                            *(
                                asyncio.to_thread(repo.get_tv_season, tmdb_id, int(s["season_number"]))
                                for s in regular_seasons_meta
                            ),
                        )
                        seasons_eps = [cs for cs in season_results if cs]
                        if seasons_eps:
                            loaded_nums = {int(cs.get("season_number") or 0) for cs in seasons_eps}
                            expected_nums = {int(s["season_number"]) for s in expected_regular_seasons}
                            all_seasons_cached = bool(expected_nums) and expected_nums.issubset(loaded_nums)
                            progress = episode_progress_service.compute_series_progress(
                                tmdb_id=tmdb_id,
                                series_state=series_state,
                                episode_map=ep_map,
                                seasons_episodes=seasons_eps,
                                show_status=details.get("status") if all_seasons_cached else None,
                                series_title=details.get("title"),
                            )
                            if not all_seasons_cached:
                                progress["is_series_completed"] = False
                        else:
                            current_run = int(series_state.get("current_rewatch_number") or 0)
                            progress = {
                                "tmdb_id": tmdb_id,
                                "spoiler_override": series_state.get("spoiler_override", "default"),
                                "watched_episodes": [
                                    {"season_number": s, "episode_number": e}
                                    for (s, e), rec in ep_map.items()
                                    if rec.get("status") == "watched"
                                    and int(rec.get("rewatch_watched_run", -1)) >= current_run
                                ],
                                "is_series_completed": False,
                            }
                except Exception as sp_exc:
                    logger.warning(
                        "Failed resolving TV spoiler context for %s/%s; failing closed: %s",
                        user_id,
                        tmdb_id,
                        sp_exc,
                    )
                    policy = spoiler_policy.resolve_effective_policy(None, "default")
                    progress = None
            payload = spoiler_policy.redact_tv_details(payload, policy, progress)
        return payload
    except HTTPException:
        raise
    except TmdbUpstreamError as e:
        logger.error("Media details upstream failed for %s/%s (%s): %s", media_type, tmdb_id, e.status_code, e.detail)
        if e.status_code == 404:
            raise HTTPException(status_code=404, detail="Media not found")
        raise HTTPException(status_code=502, detail="Upstream media service error")
    except Exception as e:
        logger.error(f"Media details failed for {media_type}/{tmdb_id}: {e}")
        raise HTTPException(status_code=502, detail="Upstream media service error")
