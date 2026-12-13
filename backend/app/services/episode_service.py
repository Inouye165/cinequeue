"""Database-cached TV seasons and episode details service."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import app.config as config
from app.models import poster_url
from app.repository import WatchlistRepository
from app.services.agent_service import AiAgentService
from app.services.tmdb import TmdbClient

logger = logging.getLogger(__name__)


def _extract_year(air_date: str | None) -> str | None:
    if isinstance(air_date, str) and len(air_date) >= 4 and air_date[:4].isdigit():
        return air_date[:4]
    return None


def _normalize_seasons(raw_seasons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    regular: list[dict[str, Any]] = []
    specials: list[dict[str, Any]] = []
    for s in raw_seasons:
        s_num = s.get("season_number")
        if s_num is None:
            continue
        ep_count = int(s.get("episode_count") or 0)
        if s_num == 0 and ep_count <= 0:
            continue
        air_date = s.get("air_date")
        entry = {
            "season_number": int(s_num),
            "name": s.get("name") or ("Specials" if s_num == 0 else f"Season {s_num}"),
            "air_date": air_date,
            "year": _extract_year(air_date),
            "episode_count": ep_count,
            "poster_url": s.get("poster_url") or poster_url(s.get("poster_path")),
        }
        if s_num == 0:
            specials.append(entry)
        elif s_num > 0:
            regular.append(entry)
    regular.sort(key=lambda item: item["season_number"])
    return regular + specials


def _parse_ai_episode_json(raw_text: str) -> dict[str, Any] | None:
    if not raw_text or not raw_text.strip():
        return None
    cleaned = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except Exception:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except Exception:
            return None
    return parsed if isinstance(parsed, dict) else None


async def _generate_episode_insights(
    *,
    show_title: str,
    season_number: int,
    episode_number: int,
    episode_name: str,
    air_date: str | None,
    overview: str,
    cast: list[dict[str, Any]],
    guest_stars: list[dict[str, Any]],
    repo: WatchlistRepository | None,
    user_id: str | None,
) -> tuple[str, list[str], str, bool]:
    """Generate summary, easter eggs, and expanded description via Gemini, with safe fallbacks."""
    base_overview = (overview or "").strip()
    fallback_summary = base_overview or f"{show_title} — Season {season_number}, Episode {episode_number}: {episode_name}."
    fallback_expanded = base_overview or fallback_summary

    if not config.ENABLE_AI_CALLS or not config.GEMINI_API_KEY:
        return fallback_summary, [], fallback_expanded, False

    cast_names = ", ".join(m["name"] for m in cast[:8] if m.get("name")) or "N/A"
    guest_names = ", ".join(
        f"{g['name']} ({g['character']})" if g.get("character") else g["name"]
        for g in guest_stars[:12]
        if g.get("name")
    ) or "None listed"

    system_instruction = (
        "You are a television episode guide writer. Respond ONLY with a valid JSON object "
        "(no markdown, no code fences, no extra prose) containing exactly three keys:\n"
        '1. "summary": a crisp 2-3 sentence spoiler-light synopsis of the episode.\n'
        '2. "easter_eggs": a JSON array of 3 to 6 concise strings highlighting notable easter eggs, '
        "callbacks, pop-culture references, hidden details, or notable guest cameos in this episode "
        "(if none are verified, provide interesting production/character continuity notes).\n"
        '3. "expanded_description": a rich 2-3 paragraph detailed episode breakdown covering the A/B plotlines, '
        "character dynamics, and standout moments."
    )
    user_message = (
        f"Show: {show_title}\n"
        f"Episode: S{season_number:02d}E{episode_number:02d} - {episode_name}\n"
        f"Air Date: {air_date or 'Unknown'}\n"
        f"Overview: {base_overview or 'No overview available.'}\n"
        f"Main Cast: {cast_names}\n"
        f"Guest Stars: {guest_names}\n\n"
        "Return the JSON object now."
    )

    try:
        result = await AiAgentService._call_gemini_api(
            system_instruction=system_instruction,
            user_message=user_message,
            max_output_tokens=1400,
            caller="episode_viewer",
            user_id=user_id,
            repo=repo,
        )
        if result.provider != "gemini" or not result.text:
            return fallback_summary, [], fallback_expanded, False

        parsed = _parse_ai_episode_json(result.text)
        if not parsed:
            logger.warning(
                "Episode viewer Gemini returned unparseable JSON for %s S%02dE%02d",
                show_title,
                season_number,
                episode_number,
            )
            return fallback_summary, [], fallback_expanded, False

        summary = str(parsed.get("summary") or "").strip() or fallback_summary
        expanded = str(parsed.get("expanded_description") or "").strip() or fallback_expanded
        raw_eggs = parsed.get("easter_eggs")
        easter_eggs = (
            [str(item).strip() for item in raw_eggs if str(item).strip()]
            if isinstance(raw_eggs, list)
            else []
        )
        return summary, easter_eggs, expanded, True
    except Exception as exc:
        logger.warning(
            "Episode viewer AI enrichment failed for %s S%02dE%02d: %s",
            show_title,
            season_number,
            episode_number,
            exc,
        )
        return fallback_summary, [], fallback_expanded, False


async def get_seasons(
    tmdb: TmdbClient,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    force_refresh: bool = False,
) -> dict[str, Any]:
    if repo and not force_refresh:
        cached_seasons = await asyncio.to_thread(repo.list_tv_seasons, tmdb_id)
        if cached_seasons:
            return {"tmdb_id": tmdb_id, "seasons": cached_seasons, "cached": True}

    details = await tmdb.get_details("tv", tmdb_id)
    seasons = _normalize_seasons(details.get("seasons") or [])
    if repo and seasons:
        await asyncio.to_thread(repo.save_tv_seasons_summary, tmdb_id, seasons)
    return {"tmdb_id": tmdb_id, "seasons": seasons, "cached": False}


async def get_season_episodes(
    tmdb: TmdbClient,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    season_number: int,
    force_refresh: bool = False,
) -> dict[str, Any]:
    if repo and not force_refresh:
        cached = await asyncio.to_thread(repo.get_tv_season, tmdb_id, season_number)
        if cached:
            return {**cached, "cached": True}

    season_data = await tmdb.get_tv_season(tmdb_id, season_number)
    if repo:
        await asyncio.to_thread(repo.save_tv_season_episodes, tmdb_id, season_number, season_data)
    return {**season_data, "cached": False}


async def get_episode_detail(
    tmdb: TmdbClient,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    season_number: int,
    episode_number: int,
    force_refresh: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    ai_available = bool(config.ENABLE_AI_CALLS and config.GEMINI_API_KEY)
    if repo and not force_refresh:
        cached = await asyncio.to_thread(repo.get_tv_episode_detail, tmdb_id, season_number, episode_number)
        if cached and (cached.get("ai_enriched") or not ai_available):
            return {**cached, "cached": True}

    ep_data, show_details = await asyncio.gather(
        tmdb.get_tv_episode_details(tmdb_id, season_number, episode_number),
        tmdb.get_details("tv", tmdb_id),
    )
    show_title = (show_details.get("title") or "").strip() or f"Show #{tmdb_id}"

    summary, easter_eggs, expanded_description, ai_enriched = await _generate_episode_insights(
        show_title=show_title,
        season_number=season_number,
        episode_number=episode_number,
        episode_name=ep_data.get("name") or f"Episode {episode_number}",
        air_date=ep_data.get("air_date"),
        overview=ep_data.get("overview") or "",
        cast=ep_data.get("cast") or [],
        guest_stars=ep_data.get("guest_stars") or [],
        repo=repo,
        user_id=user_id,
    )

    detail: dict[str, Any] = {
        "tmdb_id": tmdb_id,
        "season_number": ep_data.get("season_number", season_number),
        "episode_number": ep_data.get("episode_number", episode_number),
        "name": ep_data.get("name") or f"Episode {episode_number}",
        "air_date": ep_data.get("air_date"),
        "runtime": ep_data.get("runtime"),
        "vote_average": ep_data.get("vote_average"),
        "still_url": ep_data.get("still_url"),
        "summary": summary,
        "expanded_description": expanded_description,
        "easter_eggs": easter_eggs,
        "cast": ep_data.get("cast") or [],
        "guest_stars": ep_data.get("guest_stars") or [],
        "ai_enriched": ai_enriched,
    }

    if repo:
        await asyncio.to_thread(
            repo.save_tv_episode_detail,
            tmdb_id,
            season_number,
            episode_number,
            detail,
        )

    return {**detail, "cached": False}
