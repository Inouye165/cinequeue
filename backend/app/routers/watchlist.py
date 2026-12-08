import asyncio
from datetime import datetime, timezone, timedelta
import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Depends, BackgroundTasks

from app.auth import get_current_user, require_cookie_csrf_and_origin, CurrentUser
from app.models import days_label, days_until, poster_url
from app.repository import DuplicateItemError
from app.services.tmdb import TmdbClient, fetch_news

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/watchlist",
    tags=["watchlist"],
    dependencies=[Depends(get_current_user), Depends(require_cookie_csrf_and_origin)],
)


_BG_REFRESH_SEMAPHORE = asyncio.Semaphore(5)
_INFLIGHT_BG_REFRESHES: set[tuple[str, str, int]] = set()


async def refresh_cache_in_background(repo, user_id: str, media_type: str, tmdb_id: int, tmdb: TmdbClient):
    key = (user_id, media_type, tmdb_id)
    if key in _INFLIGHT_BG_REFRESHES:
        return
    _INFLIGHT_BG_REFRESHES.add(key)
    try:
        async with _BG_REFRESH_SEMAPHORE:
            details, providers, rel_info = await asyncio.gather(
                tmdb.get_details(media_type, tmdb_id),
                tmdb.get_watch_providers(media_type, tmdb_id),
                tmdb.get_release_info(media_type, tmdb_id),
                return_exceptions=True,
            )
            if isinstance(details, Exception):
                raise details
            if isinstance(providers, dict):
                details["watch_providers"] = providers
            elif isinstance(providers, Exception):
                logger.warning(f"Failed to fetch watch providers for {media_type}/{tmdb_id} in background: {providers}")
            if isinstance(rel_info, dict):
                details["release_info"] = rel_info
            elif isinstance(rel_info, Exception):
                logger.warning(f"Failed to fetch release info for {media_type}/{tmdb_id} in background: {rel_info}")
            await asyncio.to_thread(repo.update_item_cache, user_id, media_type, tmdb_id, details)
            logger.info(f"Background cache refresh succeeded for {media_type}/{tmdb_id}")
    except Exception as exc:
        logger.warning(f"Background cache refresh failed for {media_type}/{tmdb_id}: {exc}")
    finally:
        _INFLIGHT_BG_REFRESHES.discard(key)


@router.get("")
async def list_watchlist(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: CurrentUser = Depends(get_current_user),
) -> list[dict[str, Any]]:
    logger.info("List watchlist request for user: %s", current_user.uid)
    try:
        repo = request.app.state.watchlist_repo
        rows = await asyncio.to_thread(repo.list_items, current_user.uid)

        tmdb: TmdbClient | None = getattr(request.app.state, "tmdb", None)
        enrich_semaphore = asyncio.Semaphore(8)

        async def enrich_item(item: dict[str, Any]) -> dict[str, Any]:
            enriched = dict(item)
            details_cached = enriched.get("details_cached")
            last_updated = enriched.get("last_updated")

            cache_valid = False
            if details_cached and last_updated:
                try:
                    last_updated_dt = datetime.fromisoformat(last_updated)
                    age = datetime.now(timezone.utc) - last_updated_dt
                    if age < timedelta(hours=24):
                        cache_valid = True
                except Exception:
                    pass

            details = None
            if cache_valid:
                try:
                    if isinstance(details_cached, str):
                        details = json.loads(details_cached)
                    else:
                        details = details_cached
                except Exception:
                    pass

            if not details:
                # If cache is stale but present, use it immediately and queue background update
                if details_cached:
                    try:
                        if isinstance(details_cached, str):
                            details = json.loads(details_cached)
                        else:
                            details = details_cached
                    except Exception:
                        pass

                if details:
                    # Stale cache is available, schedule deduplicated background task
                    bg_key = (current_user.uid, enriched["media_type"], enriched["tmdb_id"])
                    if tmdb and bg_key not in _INFLIGHT_BG_REFRESHES:
                        background_tasks.add_task(
                            refresh_cache_in_background,
                            repo,
                            current_user.uid,
                            enriched["media_type"],
                            enriched["tmdb_id"],
                            tmdb,
                        )
                elif tmdb:
                    # No cache available, fetch synchronously if tmdb is available (bounded concurrency)
                    try:
                        async with enrich_semaphore:
                            details_res, providers_res, rel_res = await asyncio.gather(
                                tmdb.get_details(enriched["media_type"], enriched["tmdb_id"]),
                                tmdb.get_watch_providers(enriched["media_type"], enriched["tmdb_id"]),
                                tmdb.get_release_info(enriched["media_type"], enriched["tmdb_id"]),
                                return_exceptions=True,
                            )
                        if isinstance(details_res, Exception):
                            raise details_res
                        details = details_res
                        if isinstance(providers_res, dict):
                            details["watch_providers"] = providers_res
                        if isinstance(rel_res, dict):
                            details["release_info"] = rel_res
                        await asyncio.to_thread(
                            repo.update_item_cache,
                            current_user.uid,
                            enriched["media_type"],
                            enriched["tmdb_id"],
                            details,
                        )
                    except Exception as exc:
                        logger.warning(f"Failed to fetch details for {enriched['media_type']}/{enriched['tmdb_id']}: {exc}")
                        details = {}
                else:
                    details = {}

            if not details:
                details = {}

            rel_date = details.get("release_date") or enriched.get("release_date")
            days = days_until(rel_date)
            
            # Check alerts
            providers = details.get("watch_providers", {})
            release_info = details.get("release_info", {})
            is_free_streaming_alert = False
            is_on_sale_alert = False

            if enriched.get("watch_free_streaming") and providers.get("is_free_streaming"):
                is_free_streaming_alert = True
            if enriched.get("watch_on_sale_buy") and providers.get("is_on_sale"):
                is_on_sale_alert = True

            next_season = None
            if enriched["media_type"] == "tv":
                if details.get("seasons") and tmdb:
                    next_season = tmdb.get_next_season(details["seasons"])
                elif details.get("next_season"):
                    next_season = details["next_season"]
                elif tmdb:
                    try:
                        async with enrich_semaphore:
                            full_details = await tmdb.get_details(enriched["media_type"], enriched["tmdb_id"])
                        if full_details.get("seasons"):
                            next_season = tmdb.get_next_season(full_details["seasons"])
                            details["seasons"] = full_details["seasons"]
                            await asyncio.to_thread(
                                repo.update_item_cache,
                                current_user.uid,
                                enriched["media_type"],
                                enriched["tmdb_id"],
                                details,
                            )
                    except Exception as exc:
                        logger.warning(f"Could not retrieve next season for {enriched['tmdb_id']}: {exc}")

            theatrical_date = release_info.get("theatrical") if isinstance(release_info, dict) else None
            digital_date = release_info.get("digital") if isinstance(release_info, dict) else None
            show_status = details.get("status") or (release_info.get("status") if isinstance(release_info, dict) else None)

            enriched.update(
                {
                    "release_date": rel_date,
                    "poster_url": details.get("poster_url") or poster_url(enriched.get("poster_path")),
                    "days_away": days,
                    "days_label": days_label(days),
                    "watch_free_streaming": bool(enriched.get("watch_free_streaming")),
                    "watch_on_sale_buy": bool(enriched.get("watch_on_sale_buy")),
                    "is_free_streaming_alert": is_free_streaming_alert,
                    "is_on_sale_alert": is_on_sale_alert,
                    "buy_original_price": providers.get("buy_original_price"),
                    "buy_current_price": providers.get("buy_current_price"),
                    "next_season": next_season,
                    "release_info": release_info,
                    "watch_providers": providers,
                    "theatrical_release_date": theatrical_date,
                    "digital_release_date": digital_date,
                    "number_of_episodes": details.get("number_of_episodes") or (release_info.get("number_of_episodes") if isinstance(release_info, dict) else None),
                    "number_of_seasons": details.get("number_of_seasons") or (release_info.get("number_of_seasons") if isinstance(release_info, dict) else None),
                    "status": enriched.get("status") or "queue",
                    "next_episode_to_air": details.get("next_episode_to_air") or (release_info.get("next_episode") if isinstance(release_info, dict) else None),
                    "last_episode_to_air": details.get("last_episode_to_air") or (release_info.get("last_episode") if isinstance(release_info, dict) else None),
                    "seasons": details.get("seasons"),
                }
            )
            if "overview" in details:
                enriched["overview"] = details["overview"]
            if "vote_average" in details:
                enriched["vote_average"] = details["vote_average"]
            if show_status:
                enriched["show_status"] = show_status
                enriched["media_status"] = show_status
            return enriched

        tasks = [enrich_item(item) for item in rows]
        items = await asyncio.gather(*tasks)
        logger.info(f"Watchlist returned {len(items)} items")
        return items
    except Exception as e:
        logger.error(f"List watchlist failed: {e}")
        raise


def _is_strict_positive_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and 0 < val <= 2_147_483_647


def _validate_optional_str(val: Any, field_name: str, max_len: int) -> str | None:
    if val is None:
        return None
    if not isinstance(val, str) or len(val) > max_len or "\x00" in val:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}")
    return val


@router.post("")
async def add_to_watchlist(request: Request, body: dict[str, Any], current_user: CurrentUser = Depends(get_current_user)) -> dict[str, Any]:
    media_type = body.get("media_type")
    tmdb_id = body.get("tmdb_id")
    title = body.get("title")
    logger.info("Add to watchlist request for user %s: %s/%s", current_user.uid, media_type, tmdb_id)
    if (
        media_type not in {"movie", "tv"}
        or not _is_strict_positive_int(tmdb_id)
        or not isinstance(title, str)
        or not title.strip()
        or len(title) > 500
        or "\x00" in title
    ):
        logger.warning("Invalid add to watchlist request for user %s", current_user.uid)
        raise HTTPException(status_code=400, detail="Valid media_type, positive integer tmdb_id, and title are required")

    title = title.strip()
    poster_path = _validate_optional_str(body.get("poster_path"), "poster_path", 500)
    release_date = _validate_optional_str(body.get("release_date"), "release_date", 32)
    is_owned = body.get("is_owned", False)
    owned_format = body.get("owned_format", None)
    status = body.get("status", "queue")
    watch_free_streaming = body.get("watch_free_streaming", False)
    watch_on_sale_buy = body.get("watch_on_sale_buy", False)
    user_rating = body.get("user_rating", None)

    for b_name, b_val in (
        ("is_owned", is_owned),
        ("watch_free_streaming", watch_free_streaming),
        ("watch_on_sale_buy", watch_on_sale_buy),
    ):
        if not isinstance(b_val, bool):
            raise HTTPException(status_code=400, detail=f"{b_name} must be a boolean")

    if user_rating is not None:
        if isinstance(user_rating, bool):
            raise HTTPException(status_code=400, detail="user_rating must be an integer between 1 and 5")
        try:
            user_rating = int(user_rating)
            if not (1 <= user_rating <= 5):
                raise ValueError()
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="user_rating must be an integer between 1 and 5")

    if is_owned and owned_format not in {"electronic", "cloud", "hard_copy"}:
        raise HTTPException(status_code=400, detail="Invalid owned_format. Must be 'electronic', 'cloud', or 'hard_copy'")

    if status not in {"queue", "to_watch", "following", "library", "watched"}:
        raise HTTPException(status_code=400, detail="Invalid status. Must be 'queue', 'to_watch', 'following', or 'library'")

    try:
        repo = request.app.state.watchlist_repo
        try:
            added = repo.add_item(
                current_user.uid,
                media_type,
                tmdb_id,
                title,
                poster_path,
                release_date,
                is_owned=is_owned,
                owned_format=owned_format,
                status=status,
                watch_free_streaming=watch_free_streaming,
                watch_on_sale_buy=watch_on_sale_buy,
                user_rating=user_rating,
            )
            if user_rating and user_rating > 0:
                repo.rate_movie(
                    user_id=current_user.uid,
                    media_type=media_type,
                    tmdb_id=tmdb_id,
                    title=title,
                    poster_path=poster_path,
                    release_date=release_date,
                    rating=user_rating,
                )

            days = days_until(release_date)
            logger.info(f"Successfully added to watchlist: {media_type}/{tmdb_id}")
            return {
                "media_type": media_type,
                "tmdb_id": tmdb_id,
                "title": title,
                "release_date": release_date,
                "days_away": days,
                "days_label": days_label(days),
                "poster_url": poster_url(poster_path),
                "is_owned": added.get("is_owned", False),
                "owned_format": added.get("owned_format"),
                "status": added.get("status", "queue"),
                "watch_free_streaming": added.get("watch_free_streaming", False),
                "watch_on_sale_buy": added.get("watch_on_sale_buy", False),
                "user_rating": added.get("user_rating"),
            }
        except DuplicateItemError:
            logger.info(f"Item already on watchlist, updating status to {status}: {media_type}/{tmdb_id}")
            updated = repo.update_item(
                current_user.uid,
                media_type,
                tmdb_id,
                status=status,
                is_owned=is_owned,
                owned_format=owned_format,
                watch_free_streaming=watch_free_streaming,
                watch_on_sale_buy=watch_on_sale_buy,
                user_rating=user_rating,
            )
            if updated:
                if user_rating and user_rating > 0:
                    repo.rate_movie(
                        user_id=current_user.uid,
                        media_type=media_type,
                        tmdb_id=tmdb_id,
                        title=updated.get("title") or title,
                        poster_path=updated.get("poster_path") or poster_path,
                        release_date=updated.get("release_date") or release_date,
                        rating=user_rating,
                    )
                days = days_until(release_date)
                return {
                    "media_type": media_type,
                    "tmdb_id": tmdb_id,
                    "title": title,
                    "release_date": release_date,
                    "days_away": days,
                    "days_label": days_label(days),
                    "poster_url": poster_url(poster_path),
                    "is_owned": updated.get("is_owned", False),
                    "owned_format": updated.get("owned_format"),
                    "status": updated.get("status", "queue"),
                    "watch_free_streaming": updated.get("watch_free_streaming", False),
                    "watch_on_sale_buy": updated.get("watch_on_sale_buy", False),
                    "user_rating": updated.get("user_rating"),
                }
            raise HTTPException(status_code=409, detail="Already on watchlist")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Add to watchlist failed: {e}")
        raise


@router.patch("/{media_type}/{tmdb_id}")
async def update_watchlist_item(
    media_type: str,
    tmdb_id: int,
    request: Request,
    body: dict[str, Any],
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    logger.info(f"Update watchlist item request for user {current_user.uid}: {media_type}/{tmdb_id}")
    if media_type not in {"movie", "tv"} or tmdb_id <= 0 or tmdb_id > 2_147_483_647:
        logger.warning(f"Invalid media_type or tmdb_id for update: {media_type}/{tmdb_id}")
        raise HTTPException(status_code=400, detail="Invalid media_type or tmdb_id")

    is_owned = body.get("is_owned")
    owned_format = body.get("owned_format")
    status = body.get("status")
    watch_free_streaming = body.get("watch_free_streaming")
    watch_on_sale_buy = body.get("watch_on_sale_buy")
    user_rating = body.get("user_rating")

    for b_name, b_val in (
        ("is_owned", is_owned),
        ("watch_free_streaming", watch_free_streaming),
        ("watch_on_sale_buy", watch_on_sale_buy),
    ):
        if b_val is not None and not isinstance(b_val, bool):
            raise HTTPException(status_code=400, detail=f"{b_name} must be a boolean")

    if is_owned is None and status is None and watch_free_streaming is None and watch_on_sale_buy is None and user_rating is None:
        raise HTTPException(status_code=400, detail="At least one field to update is required")

    if user_rating is not None:
        if isinstance(user_rating, bool):
            raise HTTPException(status_code=400, detail="user_rating must be an integer between 0 and 5")
        try:
            user_rating = int(user_rating)
            if not (0 <= user_rating <= 5):
                raise ValueError()
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="user_rating must be an integer between 0 and 5")

    if is_owned is not None and is_owned and owned_format not in {"electronic", "cloud", "hard_copy"}:
        raise HTTPException(status_code=400, detail="Invalid owned_format. Must be 'electronic', 'cloud', or 'hard_copy'")

    if status is not None and status not in {"queue", "to_watch", "following", "library", "watched"}:
        raise HTTPException(status_code=400, detail="Invalid status. Must be 'queue', 'to_watch', 'following', or 'library'")

    try:
        repo = request.app.state.watchlist_repo
        updated = repo.update_item(
            current_user.uid,
            media_type,
            tmdb_id,
            is_owned=is_owned,
            owned_format=owned_format,
            status=status,
            watch_free_streaming=watch_free_streaming,
            watch_on_sale_buy=watch_on_sale_buy,
            user_rating=user_rating,
        )
        if not updated:
            logger.warning(f"Item not found for update: {media_type}/{tmdb_id}")
            raise HTTPException(status_code=404, detail="Not found")

        if user_rating is not None:
            if user_rating > 0:
                repo.rate_movie(
                    user_id=current_user.uid,
                    media_type=media_type,
                    tmdb_id=tmdb_id,
                    title=updated.get("title") or "Untitled",
                    poster_path=updated.get("poster_path"),
                    release_date=updated.get("release_date"),
                    rating=user_rating,
                )
            else:
                repo.delete_rated_movie(
                    current_user.uid,
                    media_type,
                    tmdb_id,
                    remove_unowned_watched=False,
                )

        logger.info(f"Successfully updated watchlist item: {media_type}/{tmdb_id}")
        return {
            "status": "updated",
            "is_owned": updated.get("is_owned", False),
            "owned_format": updated.get("owned_format"),
            "status_value": updated.get("status", "queue"),
            "watch_free_streaming": updated.get("watch_free_streaming", False),
            "watch_on_sale_buy": updated.get("watch_on_sale_buy", False),
            "user_rating": updated.get("user_rating"),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Update watchlist item failed: {e}")
        raise


@router.delete("/{media_type}/{tmdb_id}")
async def remove_from_watchlist(media_type: str, tmdb_id: int, request: Request, current_user: CurrentUser = Depends(get_current_user)) -> dict[str, str]:
    logger.info(f"Remove from watchlist request for user {current_user.uid}: {media_type}/{tmdb_id}")
    if media_type not in {"movie", "tv"} or tmdb_id <= 0 or tmdb_id > 2_147_483_647:
        logger.warning(f"Invalid media_type or tmdb_id for removal: {media_type}/{tmdb_id}")
        raise HTTPException(status_code=400, detail="Invalid media_type or tmdb_id")
    try:
        repo = request.app.state.watchlist_repo
        removed = repo.remove_item(current_user.uid, media_type, tmdb_id)
        if not removed:
            logger.warning(f"Item not found for removal: {media_type}/{tmdb_id}")
            raise HTTPException(status_code=404, detail="Not found")
        logger.info(f"Successfully removed from watchlist: {media_type}/{tmdb_id}")
        return {"status": "removed"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Remove from watchlist failed: {e}")
        raise
