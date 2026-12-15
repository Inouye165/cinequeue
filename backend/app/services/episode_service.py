"""Database-cached TV seasons and episode details service."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx

import app.config as config
from app.models import poster_url
from app.repository import WatchlistRepository
from app.services.agent_service import AiAgentService
from app.services.tmdb import TmdbClient

logger = logging.getLogger(__name__)

EPISODE_ENRICHMENT_VERSION = 2
_WIKIPEDIA_USER_AGENT = "CineQueue/1.0 (https://github.com/Inouye165/cinequeue)"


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


def _clean_string_list(raw: Any, limit: int = 8) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        s = str(item or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
            if len(out) >= limit:
                break
    return out


def _trim_paragraphs(text: str, max_chars: int = 2600) -> str:
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if len(cleaned) <= max_chars:
        return cleaned
    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    acc: list[str] = []
    total = 0
    for p in paragraphs:
        addition = len(p) + (2 if acc else 0)
        if total + addition > max_chars:
            break
        acc.append(p)
        total += addition
    if acc:
        return "\n\n".join(acc)
    return cleaned[:max_chars].rsplit(" ", 1)[0].rstrip() + "..."


def _extract_sentences(body: str, limit: int = 5) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    raw_chunks = [c.strip("•-* \t") for c in re.split(r"\n+", body) if c.strip()]
    for chunk in raw_chunks:
        for sent in re.split(r"(?<=[.!?])\s+", chunk):
            s = sent.strip()
            if 25 <= len(s) <= 300 and s.lower() not in seen:
                seen.add(s.lower())
                items.append(s)
                if len(items) >= limit:
                    return items
    return items


def _parse_wikipedia_extract(extract: str) -> dict[str, Any]:
    """Extract Plot, trivia/easter eggs, continuity notes, and production notes from Wikipedia extract."""
    empty = {
        "intro": "",
        "plot": None,
        "easter_eggs": [],
        "contradictions": [],
        "production_notes": "",
    }
    if not extract or not extract.strip():
        return empty

    sections: list[tuple[str, str]] = []
    current_heading = "_intro"
    current_lines: list[str] = []
    for line in extract.splitlines():
        heading_match = re.match(r"^={2,4}\s*(.+?)\s*={2,4}$", line.strip())
        if heading_match:
            sections.append((current_heading, "\n".join(current_lines).strip()))
            current_heading = heading_match.group(1).strip().lower()
            current_lines = []
        else:
            current_lines.append(line)
    sections.append((current_heading, "\n".join(current_lines).strip()))

    intro = ""
    plot_text: str | None = None
    easter_eggs: list[str] = []
    contradictions: list[str] = []
    prod_parts: list[str] = []

    for heading_name, body in sections:
        if not body:
            continue
        if heading_name == "_intro":
            intro = body
            continue
        # Never treat Wikipedia's citation/external link sections as trivia
        if heading_name in {"references", "external links", "see also", "notes", "bibliography", "further reading"}:
            continue

        if heading_name in {"plot", "synopsis", "premise"} and not plot_text:
            plot_text = _trim_paragraphs(body, max_chars=2600)
        elif any(kw in heading_name for kw in ("continuity", "goof", "inconsisten")):
            for item in _extract_sentences(body, limit=5):
                if item not in contradictions:
                    contradictions.append(item)
        elif any(
            kw in heading_name
            for kw in ("cultural reference", "pop culture", "trivia", "easter egg", "allusion", "unaired pilot")
        ):
            for item in _extract_sentences(body, limit=5):
                if len(easter_eggs) < 6 and item not in easter_eggs:
                    easter_eggs.append(item)
            if "unaired pilot" in heading_name and len(prod_parts) < 2:
                prod_parts.append(_trim_paragraphs(body, max_chars=700))
        elif any(kw in heading_name for kw in ("production", "casting", "writing", "filming", "development")):
            if len(prod_parts) < 2:
                prod_parts.append(_trim_paragraphs(body, max_chars=700))
            for item in _extract_sentences(body, limit=3):
                if len(easter_eggs) < 6 and item not in easter_eggs:
                    easter_eggs.append(item)

    return {
        "intro": intro,
        "plot": plot_text,
        "easter_eggs": easter_eggs[:6],
        "contradictions": contradictions[:5],
        "production_notes": "\n\n".join(prod_parts).strip(),
    }


async def _fetch_wikipedia_episode_info(show_title: str, episode_name: str) -> dict[str, Any]:
    """Fetch episode Plot and trivia from Wikipedia's free public API."""
    empty = {
        "plot": None,
        "easter_eggs": [],
        "contradictions": [],
        "production_notes": "",
    }
    clean_ep = (episode_name or "").strip()
    clean_show = (show_title or "").strip()
    if not clean_ep or not clean_show:
        return empty

    api_url = "https://en.wikipedia.org/w/api.php"
    headers = {"User-Agent": _WIKIPEDIA_USER_AGENT}
    try:
        async with httpx.AsyncClient(timeout=6.0, headers=headers) as client:
            search_resp = await client.get(
                api_url,
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": f'"{clean_ep}" "{clean_show}"',
                    "srlimit": 5,
                    "format": "json",
                },
            )
            search_resp.raise_for_status()
            hits = search_resp.json().get("query", {}).get("search", [])
            if not hits:
                return empty

            ep_lower = clean_ep.lower()
            show_lower = clean_show.lower()
            chosen_title = None
            for hit in hits:
                title = (hit.get("title") or "").strip()
                t_lower = title.lower()
                if title and ep_lower in t_lower and show_lower in t_lower:
                    chosen_title = title
                    break
            if not chosen_title:
                for hit in hits:
                    title = (hit.get("title") or "").strip()
                    snippet = (hit.get("snippet") or "").lower()
                    if title and ep_lower in title.lower() and show_lower in snippet:
                        chosen_title = title
                        break
            if not chosen_title:
                first_title = (hits[0].get("title") or "").strip()
                first_snippet = (hits[0].get("snippet") or "").lower()
                if first_title and ep_lower in first_title.lower() and (show_lower in first_snippet or "episode" in first_snippet):
                    chosen_title = first_title

            if not chosen_title:
                return empty

            extract_resp = await client.get(
                api_url,
                params={
                    "action": "query",
                    "prop": "extracts",
                    "explaintext": 1,
                    "titles": chosen_title,
                    "format": "json",
                },
            )
            extract_resp.raise_for_status()
            pages = extract_resp.json().get("query", {}).get("pages", {})
            for page in pages.values():
                extract = page.get("extract") or ""
                if not extract:
                    continue
                parsed = _parse_wikipedia_extract(extract)
                intro_lower = (parsed.get("intro") or "").lower()
                if show_lower not in chosen_title.lower() and show_lower not in intro_lower:
                    return empty
                return {
                    "plot": parsed["plot"],
                    "easter_eggs": parsed["easter_eggs"],
                    "contradictions": parsed["contradictions"],
                    "production_notes": parsed["production_notes"],
                }
    except Exception as exc:
        logger.debug("Wikipedia episode lookup failed for %s - %s: %s", clean_show, clean_ep, exc)
    return empty


def _build_credits_note(
    *,
    air_date: str | None,
    runtime: int | None,
    directors: list[str],
    writers: list[str],
    guest_stars: list[dict[str, Any]],
) -> str:
    parts: list[str] = []
    if directors:
        parts.append(f"Directed by {', '.join(directors)}.")
    if writers:
        parts.append(f"Written by {', '.join(writers)}.")
    if air_date or runtime:
        meta_bits = []
        if air_date:
            meta_bits.append(f"aired {air_date}")
        if runtime:
            meta_bits.append(f"runtime {runtime} min")
        parts.append("Episode " + ", ".join(meta_bits) + ".")
    featured_guests = [
        f"{g['name']} ({g['character']})" if g.get("character") else g["name"]
        for g in guest_stars[:8]
        if g.get("name")
    ]
    if featured_guests:
        parts.append(f"Notable guests: {', '.join(featured_guests)}.")
    return " ".join(parts)


async def _generate_episode_insights(
    *,
    show_title: str,
    season_number: int,
    episode_number: int,
    episode_name: str,
    air_date: str | None,
    runtime: int | None,
    overview: str,
    cast: list[dict[str, Any]],
    guest_stars: list[dict[str, Any]],
    directors: list[str],
    writers: list[str],
    repo: WatchlistRepository | None,
    user_id: str | None,
) -> dict[str, Any]:
    """Generate summary, full spoiler recap, funny lines, future callbacks, contradictions, and easter eggs."""
    base_overview = (overview or "").strip()
    fallback_summary = base_overview or f"{show_title} — Season {season_number}, Episode {episode_number}: {episode_name}."
    credits_note = _build_credits_note(
        air_date=air_date,
        runtime=runtime,
        directors=directors,
        writers=writers,
        guest_stars=guest_stars,
    )

    wiki = await _fetch_wikipedia_episode_info(show_title, episode_name)
    wiki_plot = (wiki.get("plot") or "").strip()
    wiki_eggs = wiki.get("easter_eggs") or []
    wiki_contradictions = wiki.get("contradictions") or []
    wiki_prod = (wiki.get("production_notes") or "").strip()

    combined_prod = "\n\n".join(p for p in (credits_note, wiki_prod) if p).strip()

    def _non_ai_result() -> dict[str, Any]:
        expanded = wiki_plot if wiki_plot and wiki_plot != fallback_summary else ""
        return {
            "summary": fallback_summary,
            "expanded_description": expanded,
            "easter_eggs": wiki_eggs,
            "funny_lines": [],
            "future_references": [],
            "contradictions": wiki_contradictions,
            "production_notes": combined_prod,
            "ai_enriched": False,
        }

    if not config.ENABLE_AI_CALLS or not config.GEMINI_API_KEY:
        return _non_ai_result()

    cast_names = ", ".join(m["name"] for m in cast[:10] if m.get("name")) or "N/A"
    guest_names = ", ".join(
        f"{g['name']} ({g['character']})" if g.get("character") else g["name"]
        for g in guest_stars[:15]
        if g.get("name")
    ) or "None listed"

    system_instruction = (
        "You are an encyclopedic TV episode guide writer. Respond ONLY with a valid JSON object "
        "(no markdown, no code fences, no extra prose) containing these 7 keys:\n"
        '1. "summary": a crisp 2-3 sentence spoiler-light synopsis.\n'
        '2. "spoiler_recap": a rich, full-spoiler multi-paragraph plot breakdown covering key scenes, '
        "subplots, jokes, and the episode ending (must go far beyond the short summary).\n"
        '3. "funny_lines": JSON array of 3 to 6 memorable or funny lines/quotes from this episode '
        '(format like "Character: Quote" or a concise note on the comedic beat).\n'
        '4. "future_references": JSON array of 2 to 5 ways events, running gags, or details from this episode '
        "are referenced, callbacked, or paid off in later episodes of the series.\n"
        '5. "contradictions": JSON array of 2 to 5 continuity contradictions, retcons, or goofs comparing '
        "this episode to later or earlier episodes (especially pilot/early-installment weirdness).\n"
        '6. "easter_eggs": JSON array of 3 to 6 easter eggs, pop-culture references, hidden details, cameos, '
        "or behind-the-scenes trivia.\n"
        '7. "production_notes": 1-2 sentences on notable behind-the-scenes, casting, or filming facts.'
    )
    wiki_snippet = wiki_plot[:1800] if wiki_plot else "Not available."
    user_message = (
        f"Show: {show_title}\n"
        f"Episode: S{season_number:02d}E{episode_number:02d} - {episode_name}\n"
        f"Air Date: {air_date or 'Unknown'}\n"
        f"TMDB Overview: {base_overview or 'No overview available.'}\n"
        f"Wikipedia Plot Context: {wiki_snippet}\n"
        f"Main Cast: {cast_names}\n"
        f"Guest Stars: {guest_names}\n"
        f"Directors: {', '.join(directors) or 'Unknown'} | Writers: {', '.join(writers) or 'Unknown'}\n\n"
        "Return the JSON object now."
    )

    try:
        result = await AiAgentService._call_gemini_api(
            system_instruction=system_instruction,
            user_message=user_message,
            max_output_tokens=8192,
            caller="episode_viewer",
            user_id=user_id,
            repo=repo,
        )
        if result.provider != "gemini" or not result.text:
            return _non_ai_result()

        parsed = _parse_ai_episode_json(result.text)
        if not parsed:
            logger.warning(
                "Episode viewer Gemini returned unparseable JSON for %s S%02dE%02d",
                show_title,
                season_number,
                episode_number,
            )
            return _non_ai_result()

        summary = str(parsed.get("summary") or "").strip() or fallback_summary
        spoiler_recap = str(
            parsed.get("spoiler_recap") or parsed.get("expanded_description") or ""
        ).strip()
        if not spoiler_recap or spoiler_recap == summary:
            spoiler_recap = wiki_plot if wiki_plot and wiki_plot != summary else ""

        funny_lines = _clean_string_list(parsed.get("funny_lines"), limit=6)
        future_references = _clean_string_list(parsed.get("future_references"), limit=5)
        contradictions = _clean_string_list(parsed.get("contradictions"), limit=5) or wiki_contradictions
        easter_eggs = _clean_string_list(parsed.get("easter_eggs"), limit=6) or wiki_eggs
        ai_prod = str(parsed.get("production_notes") or "").strip()
        prod_notes = "\n\n".join(p for p in (credits_note, ai_prod or wiki_prod) if p).strip()

        return {
            "summary": summary,
            "expanded_description": spoiler_recap,
            "easter_eggs": easter_eggs,
            "funny_lines": funny_lines,
            "future_references": future_references,
            "contradictions": contradictions,
            "production_notes": prod_notes,
            "ai_enriched": True,
        }
    except Exception as exc:
        logger.warning(
            "Episode viewer AI enrichment failed for %s S%02dE%02d: %s",
            show_title,
            season_number,
            episode_number,
            exc,
        )
        return _non_ai_result()


async def _resolve_user_spoiler_context(
    repo: WatchlistRepository | None,
    user_id: str | None,
    tmdb_id: int,
    seasons_episodes: list[dict[str, Any]] | None = None,
) -> tuple[Any, dict[str, Any] | None]:
    from app.services import episode_progress_service, spoiler_policy

    if not repo or not user_id:
        return spoiler_policy.resolve_effective_policy(None, "default"), None

    try:
        global_prefs, series_state, episode_map = await asyncio.gather(
            asyncio.to_thread(repo.get_spoiler_preferences, user_id),
            asyncio.to_thread(repo.get_tv_series_progress, user_id, tmdb_id),
            asyncio.to_thread(repo.get_tv_episode_progress_map, user_id, tmdb_id),
        )
    except Exception as exc:
        logger.warning(
            "Failed loading user spoiler context for %s/%s; failing closed: %s",
            user_id,
            tmdb_id,
            exc,
        )
        return spoiler_policy.resolve_effective_policy(None, "default"), None

    policy = spoiler_policy.resolve_effective_policy(
        global_prefs,
        (series_state or {}).get("spoiler_override", "default"),
    )
    if seasons_episodes is not None:
        progress = episode_progress_service.compute_series_progress(
            tmdb_id=tmdb_id,
            series_state=series_state,
            episode_map=episode_map,
            seasons_episodes=seasons_episodes,
        )
    else:
        current_run = int((series_state or {}).get("current_rewatch_number") or 0)
        watched_episodes = [
            {"season_number": s, "episode_number": e}
            for (s, e), rec in episode_map.items()
            if rec.get("status") == "watched" and int(rec.get("rewatch_watched_run", -1)) >= current_run
        ]
        skipped_episodes = [
            {"season_number": s, "episode_number": e}
            for (s, e), rec in episode_map.items()
            if rec.get("status") == "skipped" and int(rec.get("rewatch_watched_run", -1)) >= current_run
        ]
        progress = {
            "tmdb_id": tmdb_id,
            "spoiler_override": (series_state or {}).get("spoiler_override", "default"),
            "watched_episodes": watched_episodes,
            "skipped_episodes": skipped_episodes,
            "is_series_completed": False,
        }
    return policy, progress


async def get_seasons(
    tmdb: TmdbClient,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    force_refresh: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    cached = False
    seasons: list[dict[str, Any]] = []
    if repo and not force_refresh:
        try:
            cached_seasons = await asyncio.to_thread(repo.list_tv_seasons, tmdb_id)
            if cached_seasons:
                seasons = cached_seasons
                cached = True
        except Exception as exc:
            logger.warning("Failed reading cached TV seasons for %s: %s", tmdb_id, exc)

    if not seasons:
        details = await tmdb.get_details("tv", tmdb_id)
        seasons = _normalize_seasons(details.get("seasons") or [])
        if repo and seasons:
            try:
                await asyncio.to_thread(repo.save_tv_seasons_summary, tmdb_id, seasons)
            except Exception as exc:
                logger.warning("Failed caching TV seasons summary for %s: %s", tmdb_id, exc)

    regular_seasons = [s for s in seasons if int(s.get("season_number") or 0) > 0]
    expected_regular = [s for s in regular_seasons if int(s.get("episode_count") or 0) > 0]

    async def _safe_get_season(s_num: int) -> dict[str, Any] | None:
        if not repo:
            return None
        try:
            return await asyncio.to_thread(repo.get_tv_season, tmdb_id, s_num)
        except Exception as exc:
            logger.warning("Failed reading cached TV season %s S%s: %s", tmdb_id, s_num, exc)
            return None

    seasons_episodes: list[dict[str, Any]] = []
    if repo and regular_seasons:
        season_results = await asyncio.gather(
            *(_safe_get_season(int(s["season_number"])) for s in regular_seasons)
        )
        seasons_episodes = [cs for cs in season_results if cs]

    policy, progress = await _resolve_user_spoiler_context(
        repo, user_id, tmdb_id, seasons_episodes=seasons_episodes if seasons_episodes else None
    )
    if progress is not None:
        loaded_nums = {int(cs.get("season_number") or 0) for cs in seasons_episodes}
        expected_nums = {int(s["season_number"]) for s in expected_regular}
        if not expected_nums or not expected_nums.issubset(loaded_nums):
            progress["is_series_completed"] = False

    completed_seasons = {
        int(sp["season_number"])
        for sp in (progress or {}).get("season_progress", [])
        if sp.get("completed")
    }
    is_completed = bool((progress or {}).get("is_series_completed"))

    redacted_seasons: list[dict[str, Any]] = []
    for s in seasons:
        s_copy = dict(s)
        s_num = int(s_copy.get("season_number") or 0)
        if policy.active and policy.hide_future_season_artwork and not is_completed and s_num not in completed_seasons:
            s_copy["poster_url"] = None
            s_copy["artwork_protected"] = True
        redacted_seasons.append(s_copy)

    return {
        "tmdb_id": tmdb_id,
        "seasons": redacted_seasons,
        "cached": cached,
        "spoiler_protection": policy.to_dict(),
    }


async def get_season_episodes(
    tmdb: TmdbClient,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    season_number: int,
    force_refresh: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    from app.services import spoiler_policy

    cached = False
    season_data: dict[str, Any] | None = None
    if repo and not force_refresh:
        try:
            cached_season = await asyncio.to_thread(repo.get_tv_season, tmdb_id, season_number)
            if cached_season:
                season_data = cached_season
                cached = True
        except Exception as exc:
            logger.warning("Failed reading cached TV season %s S%s: %s", tmdb_id, season_number, exc)

    if season_data is None:
        season_data = await tmdb.get_tv_season(tmdb_id, season_number)
        if repo:
            try:
                await asyncio.to_thread(repo.save_tv_season_episodes, tmdb_id, season_number, season_data)
            except Exception as exc:
                logger.warning("Failed caching TV season %s S%s: %s", tmdb_id, season_number, exc)

    all_seasons_episodes: list[dict[str, Any]] = [season_data]
    if repo:
        try:
            known_seasons = await asyncio.to_thread(repo.list_tv_seasons, tmdb_id)
            other_regular_nums = [
                int(s["season_number"])
                for s in known_seasons
                if int(s.get("season_number") or 0) > 0 and int(s.get("season_number") or 0) != season_number
            ]
            if other_regular_nums:
                others = await asyncio.gather(
                    *(asyncio.to_thread(repo.get_tv_season, tmdb_id, sn) for sn in other_regular_nums),
                    return_exceptions=True,
                )
                for other in others:
                    if isinstance(other, dict):
                        all_seasons_episodes.append(other)
        except Exception as exc:
            logger.warning("Failed loading sibling cached seasons for %s: %s", tmdb_id, exc)

    policy, progress = await _resolve_user_spoiler_context(
        repo, user_id, tmdb_id, seasons_episodes=all_seasons_episodes
    )
    redacted = spoiler_policy.redact_season_episodes(season_data, policy, progress)
    redacted["cached"] = cached
    return redacted


async def _attach_two_layer_cache_metadata(
    redacted: dict[str, Any],
    *,
    cache_service: Any,
    tmdb_id: int,
    show_title: str | None,
    season_number: int,
    episode_number: int,
    detail_source: dict[str, Any],
    newly_generated: bool,
) -> dict[str, Any]:
    """Attach canonical_key, extended_summary_own, cache_status, and compliant external_metadata."""
    if redacted.get("spoiler_protected"):
        return redacted

    clean_show_title = (show_title or detail_source.get("show_title") or "").strip()
    if not clean_show_title or cache_service is None:
        return redacted

    try:
        from app.episode_cache_models import (
            build_canonical_key,
            is_external_metadata_fresh,
            is_valid_external_metadata,
            is_valid_permanent_episode,
            parse_canonical_key,
            to_iso_utc,
        )
        from app.services.episode_metadata_provider import build_external_metadata_dict

        canonical_key = build_canonical_key(clean_show_title, season_number, episode_number)
        parsed = parse_canonical_key(canonical_key)
    except Exception:
        return redacted

    redacted["canonical_key"] = canonical_key
    own_summary = (
        str(detail_source.get("expanded_description") or "").strip()
        or str(detail_source.get("summary") or "").strip()
        or f"{clean_show_title} — S{season_number:02d}E{episode_number:02d}: {detail_source.get('name') or f'Episode {episode_number}'}"
    )
    redacted["extended_summary_own"] = own_summary

    try:
        existing = await asyncio.to_thread(cache_service.repo.get_episode, canonical_key)
    except Exception as exc:
        logger.warning("Episode two-layer cache read failed for %s: %s", canonical_key, exc)
        return redacted

    if existing is not None and is_valid_permanent_episode(existing):
        redacted["extended_summary_own"] = existing["extended_summary_own"]
        ext = existing.get("external_metadata")
        if is_external_metadata_fresh(ext, now=cache_service.clock()):
            redacted["cache_status"] = "fresh"
            redacted["external_metadata"] = ext
        else:
            redacted["cache_status"] = "refreshing"
            redacted["external_metadata"] = None
            cache_service._schedule_background_refresh(
                parsed,
                existing,
                user_id=None,
                user_api_key=None,
                is_byok=False,
                scope_key="shared",
            )
        return redacted

    # Seed the two-layer cache from the already-fetched episode detail (zero extra API calls)
    now_iso = to_iso_utc(cache_service.clock())
    candidate_ext = build_external_metadata_dict(
        synopsis=str(detail_source.get("summary") or "").strip(),
        still_url=detail_source.get("still_url"),
        provider_name="tmdb+gemini" if detail_source.get("ai_enriched") else "tmdb",
        ttl_days=cache_service.ttl_days,
    )
    ext_to_store = candidate_ext if is_valid_external_metadata(candidate_ext) else None
    record_to_store = {
        "canonical_key": canonical_key,
        "show_id": tmdb_id,
        "show_title": clean_show_title,
        "season_number": season_number,
        "episode_number": episode_number,
        "episode_title": detail_source.get("name") or f"Episode {episode_number}",
        "air_date": detail_source.get("air_date"),
        "extended_summary_own": own_summary,
        "created_at": now_iso,
        "updated_at": now_iso,
        "external_metadata": ext_to_store,
    }
    if is_valid_permanent_episode(record_to_store):
        try:
            persisted = await asyncio.to_thread(cache_service.repo.upsert_episode, canonical_key, record_to_store)
            await asyncio.to_thread(
                cache_service.repo.upsert_show_episode_index,
                parsed.show_slug,
                show_id=tmdb_id,
                show_title=clean_show_title,
                episode_entry={
                    "canonical_key": canonical_key,
                    "season_number": season_number,
                    "episode_number": episode_number,
                    "episode_title": persisted["episode_title"],
                    "air_date": persisted.get("air_date"),
                },
            )
            redacted["cache_status"] = "created" if newly_generated else "fresh"
            redacted["external_metadata"] = persisted.get("external_metadata")
        except Exception as exc:
            logger.warning("Episode two-layer cache write failed for %s: %s", canonical_key, exc)

    return redacted


async def get_episode_detail(
    tmdb: TmdbClient,
    repo: WatchlistRepository | None,
    tmdb_id: int,
    season_number: int,
    episode_number: int,
    force_refresh: bool = False,
    user_id: str | None = None,
    allow_reveal: bool = False,
    cache_service: Any = None,
) -> dict[str, Any]:
    from app.services import spoiler_policy

    seasons_episodes: list[dict[str, Any]] = []
    if repo:
        try:
            cached_season = await asyncio.to_thread(repo.get_tv_season, tmdb_id, season_number)
            if cached_season:
                seasons_episodes = [cached_season]
        except Exception as exc:
            logger.warning("Failed reading cached TV season %s S%s: %s", tmdb_id, season_number, exc)

    policy, progress = await _resolve_user_spoiler_context(
        repo, user_id, tmdb_id, seasons_episodes=seasons_episodes if seasons_episodes else None
    )
    is_watched = spoiler_policy.is_episode_watched(progress, season_number, episode_number)

    if policy.active and not is_watched and not allow_reveal:
        # Return a spoiler-safe shell immediately without triggering Gemini AI or Wikipedia!
        cached_ep = None
        if repo:
            try:
                cached_ep = await asyncio.to_thread(repo.get_tv_episode_detail, tmdb_id, season_number, episode_number)
            except Exception as exc:
                logger.warning("Failed reading cached episode detail %s S%sE%s: %s", tmdb_id, season_number, episode_number, exc)
        base_ep = cached_ep
        if base_ep is None and seasons_episodes:
            base_ep = next(
                (
                    ep
                    for ep in seasons_episodes[0].get("episodes") or []
                    if int(ep.get("episode_number") or 0) == episode_number
                ),
                None,
            )
        if base_ep is None:
            ep_raw = await tmdb.get_tv_episode_details(tmdb_id, season_number, episode_number)
            base_ep = {
                "tmdb_id": tmdb_id,
                "season_number": season_number,
                "episode_number": episode_number,
                "name": ep_raw.get("name") or f"Episode {episode_number}",
                "air_date": ep_raw.get("air_date"),
                "runtime": ep_raw.get("runtime"),
                "vote_average": ep_raw.get("vote_average"),
                "still_url": ep_raw.get("still_url"),
                "summary": "",
                "expanded_description": "",
                "easter_eggs": [],
                "funny_lines": [],
                "future_references": [],
                "contradictions": [],
                "production_notes": "",
                "cast": ep_raw.get("cast") or [],
                "guest_stars": ep_raw.get("guest_stars") or [],
                "ai_enriched": False,
            }
        else:
            base_ep = {
                "tmdb_id": tmdb_id,
                "season_number": season_number,
                "episode_number": episode_number,
                "name": base_ep.get("name") or f"Episode {episode_number}",
                "air_date": base_ep.get("air_date"),
                "runtime": base_ep.get("runtime"),
                "vote_average": base_ep.get("vote_average"),
                "still_url": base_ep.get("still_url"),
                "summary": base_ep.get("summary") or base_ep.get("overview") or "",
                "expanded_description": base_ep.get("expanded_description") or "",
                "easter_eggs": base_ep.get("easter_eggs") or [],
                "funny_lines": base_ep.get("funny_lines") or [],
                "future_references": base_ep.get("future_references") or [],
                "contradictions": base_ep.get("contradictions") or [],
                "production_notes": base_ep.get("production_notes") or "",
                "cast": base_ep.get("cast") or [],
                "guest_stars": base_ep.get("guest_stars") or [],
                "ai_enriched": bool(base_ep.get("ai_enriched")),
            }
        redacted = spoiler_policy.redact_episode_detail(
            base_ep, policy, progress, allow_reveal=False
        )
        redacted["cached"] = cached_ep is not None
        return redacted

    ai_available = bool(config.ENABLE_AI_CALLS and config.GEMINI_API_KEY)
    if repo and not force_refresh:
        try:
            cached = await asyncio.to_thread(repo.get_tv_episode_detail, tmdb_id, season_number, episode_number)
        except Exception as exc:
            logger.warning("Failed reading cached episode detail %s S%sE%s: %s", tmdb_id, season_number, episode_number, exc)
            cached = None
        if cached:
            version_ok = int(cached.get("enrichment_version") or 1) >= EPISODE_ENRICHMENT_VERSION
            if version_ok and (cached.get("ai_enriched") or not ai_available):
                redacted = spoiler_policy.redact_episode_detail(
                    cached, policy, progress, allow_reveal=allow_reveal
                )
                redacted["cached"] = True
                return await _attach_two_layer_cache_metadata(
                    redacted,
                    cache_service=cache_service,
                    tmdb_id=tmdb_id,
                    show_title=cached.get("show_title"),
                    season_number=season_number,
                    episode_number=episode_number,
                    detail_source=cached,
                    newly_generated=False,
                )

    ep_data, show_details = await asyncio.gather(
        tmdb.get_tv_episode_details(tmdb_id, season_number, episode_number),
        tmdb.get_details("tv", tmdb_id),
    )
    show_title = (show_details.get("title") or "").strip() or f"Show #{tmdb_id}"

    insights = await _generate_episode_insights(
        show_title=show_title,
        season_number=season_number,
        episode_number=episode_number,
        episode_name=ep_data.get("name") or f"Episode {episode_number}",
        air_date=ep_data.get("air_date"),
        runtime=ep_data.get("runtime"),
        overview=ep_data.get("overview") or "",
        cast=ep_data.get("cast") or [],
        guest_stars=ep_data.get("guest_stars") or [],
        directors=ep_data.get("directors") or [],
        writers=ep_data.get("writers") or [],
        repo=repo,
        user_id=user_id,
    )

    detail: dict[str, Any] = {
        "tmdb_id": tmdb_id,
        "show_title": show_title,
        "season_number": ep_data.get("season_number", season_number),
        "episode_number": ep_data.get("episode_number", episode_number),
        "name": ep_data.get("name") or f"Episode {episode_number}",
        "air_date": ep_data.get("air_date"),
        "runtime": ep_data.get("runtime"),
        "vote_average": ep_data.get("vote_average"),
        "still_url": ep_data.get("still_url"),
        "summary": insights["summary"],
        "expanded_description": insights["expanded_description"],
        "easter_eggs": insights["easter_eggs"],
        "funny_lines": insights["funny_lines"],
        "future_references": insights["future_references"],
        "contradictions": insights["contradictions"],
        "production_notes": insights["production_notes"],
        "enrichment_version": EPISODE_ENRICHMENT_VERSION,
        "cast": ep_data.get("cast") or [],
        "guest_stars": ep_data.get("guest_stars") or [],
        "ai_enriched": insights["ai_enriched"],
    }

    if repo:
        try:
            await asyncio.to_thread(
                repo.save_tv_episode_detail,
                tmdb_id,
                season_number,
                episode_number,
                detail,
            )
        except Exception as exc:
            logger.warning("Failed caching episode detail %s S%sE%s: %s", tmdb_id, season_number, episode_number, exc)

    redacted = spoiler_policy.redact_episode_detail(
        detail, policy, progress, allow_reveal=allow_reveal
    )
    redacted["cached"] = False
    return await _attach_two_layer_cache_metadata(
        redacted,
        cache_service=cache_service,
        tmdb_id=tmdb_id,
        show_title=show_title,
        season_number=season_number,
        episode_number=episode_number,
        detail_source=detail,
        newly_generated=True,
    )
