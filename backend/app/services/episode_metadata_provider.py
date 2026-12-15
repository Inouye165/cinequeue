"""SearchAndMetadataProvider abstraction and CineQueue adapter (TMDB + Wikipedia + Gemini)."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass, field
import logging
from typing import Any

import app.config as config
from app.episode_cache_models import (
    EXTERNAL_METADATA_TTL_DAYS,
    compute_external_metadata_expiry,
    is_valid_external_metadata,
    to_iso_utc,
    utc_now,
)
from app.services.agent_service import AiAgentService
from app.services.tmdb import TmdbClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EpisodeQueryParams:
    canonical_key: str
    show_slug: str
    season_number: int
    episode_number: int
    show_id: int | str | None = None
    show_title: str | None = None
    episode_title: str | None = None


@dataclass
class ProviderEpisodePayload:
    canonical_key: str
    show_id: int | str | None
    show_title: str
    season_number: int
    episode_number: int
    episode_title: str
    air_date: str | None
    extended_summary_own: str
    external_metadata: dict[str, Any] | None = None
    extra_episode_fields: dict[str, Any] = field(default_factory=dict)


class SearchAndMetadataProvider(ABC):
    """Adapter interface for episode metadata and original summary generation."""

    def resolve_api_key(self, api_key: str | None = None) -> str:
        """Resolve BYOK user key or fall back to configured SERVER_API_KEY."""
        custom = (api_key or "").strip()
        if custom:
            return custom
        return (getattr(config, "SERVER_API_KEY", "") or getattr(config, "GEMINI_API_KEY", "") or "").strip()

    @abstractmethod
    async def fetch_episode(
        self,
        query_params: EpisodeQueryParams,
        api_key: str | None = None,
    ) -> ProviderEpisodePayload | None:
        """Fetch/generate both Permanent Layer and Expiring External Metadata Layer."""

    @abstractmethod
    async def fetch_external_metadata(
        self,
        query_params: EpisodeQueryParams,
        api_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Refresh only the expiring external_metadata layer."""


def _humanize_slug(slug: str) -> str:
    return " ".join(part.capitalize() for part in slug.split("-") if part)


def _flatten_streaming_providers(raw_providers: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(raw_providers, dict):
        return []
    categories = raw_providers.get("categories")
    if not isinstance(categories, dict):
        return []
    seen: set[str] = set()
    providers: list[dict[str, Any]] = []
    for bucket in ("streaming", "free", "rent", "buy"):
        for entry in categories.get(bucket) or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            key = f"{bucket}:{name.lower()}"
            if key in seen:
                continue
            seen.add(key)
            providers.append(
                {
                    "name": name,
                    "type": bucket,
                    "logo_url": entry.get("logo_url"),
                }
            )
    return providers


def build_external_metadata_dict(
    *,
    synopsis: str = "",
    poster_url: str | None = None,
    still_url: str | None = None,
    streaming_providers: list[dict[str, Any]] | None = None,
    citations_html: str | None = None,
    search_suggestions_html: str | None = None,
    provider_name: str = "tmdb+gemini",
    ttl_days: int = EXTERNAL_METADATA_TTL_DAYS,
) -> dict[str, Any]:
    now = utc_now()
    expires = compute_external_metadata_expiry(now, ttl_days=ttl_days)
    return {
        "synopsis": (synopsis or "").strip(),
        "poster_url": poster_url,
        "still_url": still_url,
        "streaming_providers": list(streaming_providers or []),
        "citations_html": citations_html,
        "search_suggestions_html": search_suggestions_html,
        "provider_name": provider_name,
        "fetched_at": to_iso_utc(now),
        "expires_at": to_iso_utc(expires),
    }


class CinequeueMetadataProvider(SearchAndMetadataProvider):
    """Episode metadata adapter backed by TMDB, Wikipedia open data, and Gemini API."""

    def __init__(
        self,
        *,
        tmdb: TmdbClient | None = None,
        tmdb_getter: Any = None,
        watchlist_repo: Any = None,
        ttl_days: int = EXTERNAL_METADATA_TTL_DAYS,
    ) -> None:
        self._tmdb = tmdb
        self._tmdb_getter = tmdb_getter
        self.watchlist_repo = watchlist_repo
        self.ttl_days = ttl_days

    @property
    def tmdb(self) -> TmdbClient | None:
        if self._tmdb is not None:
            return self._tmdb
        if callable(self._tmdb_getter):
            return self._tmdb_getter()
        return None

    async def _resolve_show(self, query_params: EpisodeQueryParams) -> tuple[int | None, str, dict[str, Any] | None]:
        show_title_hint = (query_params.show_title or "").strip() or _humanize_slug(query_params.show_slug)
        raw_show_id = query_params.show_id
        resolved_id: int | None = None
        if raw_show_id is not None and not isinstance(raw_show_id, bool):
            try:
                parsed_id = int(raw_show_id)
                if parsed_id > 0:
                    resolved_id = parsed_id
            except (TypeError, ValueError):
                resolved_id = None

        if self.tmdb is None:
            return resolved_id, show_title_hint, None

        if resolved_id is None:
            try:
                search_results = await self.tmdb.search(show_title_hint)
            except Exception as exc:
                logger.warning("TMDB show search failed for %s: %s", show_title_hint, exc)
                return None, show_title_hint, None

            tv_matches = [item for item in (search_results or []) if item.get("media_type") == "tv"]
            if tv_matches:
                # Prefer exact title match when available
                exact = next(
                    (
                        item
                        for item in tv_matches
                        if str(item.get("title") or "").strip().lower() == show_title_hint.lower()
                    ),
                    tv_matches[0],
                )
                try:
                    resolved_id = int(exact["id"])
                except (KeyError, TypeError, ValueError):
                    resolved_id = None
                if exact.get("title"):
                    show_title_hint = str(exact["title"]).strip()

        if resolved_id is None:
            return None, show_title_hint, None

        try:
            details = await self.tmdb.get_details("tv", resolved_id)
            title = (details.get("title") or "").strip() or show_title_hint
            return resolved_id, title, details
        except Exception as exc:
            logger.warning("TMDB show details failed for id=%s: %s", resolved_id, exc)
            return resolved_id, show_title_hint, None

    async def _synthesize_own_guide(
        self,
        *,
        show_title: str,
        season_number: int,
        episode_number: int,
        episode_title: str,
        air_date: str | None,
        runtime: int | None,
        directors: list[str],
        writers: list[str],
        cast: list[dict[str, Any]],
        guest_stars: list[dict[str, Any]],
        wiki_plot: str,
        api_key: str,
    ) -> tuple[str, str | None, str | None]:
        """Generate an independent episode guide from general parametric knowledge and factual credits."""
        cast_names = ", ".join(m["name"] for m in cast[:8] if m.get("name")) or "N/A"
        guest_names = ", ".join(
            f"{g['name']} ({g['character']})" if g.get("character") else g["name"]
            for g in guest_stars[:10]
            if g.get("name")
        ) or "None listed"

        credits_bits: list[str] = []
        if air_date:
            credits_bits.append(f"Originally aired {air_date}.")
        if runtime:
            credits_bits.append(f"Runtime: {runtime} minutes.")
        if directors:
            credits_bits.append(f"Directed by {', '.join(directors)}.")
        if writers:
            credits_bits.append(f"Written by {', '.join(writers)}.")
        if guest_stars:
            featured = [g["name"] for g in guest_stars[:5] if g.get("name")]
            if featured:
                credits_bits.append(f"Featured guest cast: {', '.join(featured)}.")
        credits_summary = " ".join(credits_bits).strip()

        if config.ENABLE_AI_CALLS and api_key:
            system_instruction = (
                "You are an independent television encyclopedia writer creating CineQueue's own original episode guide. "
                "Write a clear, engaging, multi-paragraph extended episode guide purely in your own original words "
                "using general parametric knowledge and factual production credits. "
                "STRICT COMPLIANCE RULE: Never copy, quote, or closely paraphrase third-party commercial API synopses. "
                "Include the episode's premise, key character arcs/subplots, and thematic significance. "
                "Respond in plain prose paragraphs without markdown headings or JSON."
            )
            user_message = (
                f"Series: {show_title}\n"
                f"Episode Code: S{season_number:02d}E{episode_number:02d}\n"
                f"Episode Title: {episode_title}\n"
                f"Air Date: {air_date or 'Unknown'}\n"
                f"Main Cast: {cast_names}\n"
                f"Guest Stars: {guest_names}\n"
                f"Directors: {', '.join(directors) or 'Unknown'} | Writers: {', '.join(writers) or 'Unknown'}\n"
                "Write CineQueue's original extended episode guide now."
            )
            try:
                result = await AiAgentService._call_gemini_api(
                    system_instruction=system_instruction,
                    user_message=user_message,
                    max_output_tokens=2048,
                    caller="episode_cache_guide",
                    repo=self.watchlist_repo,
                    api_key=api_key,
                )
                if result.provider == "gemini" and result.text and result.text.strip():
                    return result.text.strip(), result.citations_html, result.search_suggestions_html
            except Exception as exc:
                logger.warning(
                    "Gemini original guide generation failed for %s S%02dE%02d: %s",
                    show_title,
                    season_number,
                    episode_number,
                    exc,
                )

        if wiki_plot:
            combined = f"{wiki_plot}\n\n{credits_summary}".strip() if credits_summary else wiki_plot
            return combined, None, None

        if credits_summary:
            fallback = (
                f"{show_title} (S{season_number:02d}E{episode_number:02d}: {episode_title}). "
                f"{credits_summary}"
            ).strip()
            return fallback, None, None

        return "", None, None

    async def fetch_episode(
        self,
        query_params: EpisodeQueryParams,
        api_key: str | None = None,
    ) -> ProviderEpisodePayload | None:
        from app.services.episode_service import _fetch_wikipedia_episode_info

        resolved_key = self.resolve_api_key(api_key)
        show_id, show_title, show_details = await self._resolve_show(query_params)
        if not show_title:
            return None

        ep_data: dict[str, Any] = {}
        raw_providers: dict[str, Any] = {}
        if self.tmdb is not None and show_id is not None:
            try:
                ep_res, prov_res = await asyncio.gather(
                    self.tmdb.get_tv_episode_details(
                        show_id,
                        query_params.season_number,
                        query_params.episode_number,
                    ),
                    self.tmdb.get_watch_providers("tv", show_id),
                    return_exceptions=True,
                )
                if isinstance(ep_res, Exception):
                    logger.warning(
                        "TMDB episode fetch failed for %s S%02dE%02d: %s",
                        show_id,
                        query_params.season_number,
                        query_params.episode_number,
                        ep_res,
                    )
                    return None
                ep_data = ep_res or {}
                if isinstance(prov_res, dict):
                    raw_providers = prov_res
            except Exception as exc:
                logger.warning("TMDB episode fetch error for %s: %s", query_params.canonical_key, exc)
                return None

        episode_title = (
            str(ep_data.get("name") or "").strip()
            or (query_params.episode_title or "").strip()
            or f"Episode {query_params.episode_number}"
        )
        air_date = ep_data.get("air_date")
        runtime = ep_data.get("runtime")
        directors = ep_data.get("directors") or []
        writers = ep_data.get("writers") or []
        cast = ep_data.get("cast") or []
        guest_stars = ep_data.get("guest_stars") or []

        wiki = await _fetch_wikipedia_episode_info(show_title, episode_title)
        wiki_plot = str(wiki.get("plot") or "").strip()

        extended_summary_own, citations_html, search_suggestions_html = await self._synthesize_own_guide(
            show_title=show_title,
            season_number=query_params.season_number,
            episode_number=query_params.episode_number,
            episode_title=episode_title,
            air_date=air_date,
            runtime=runtime,
            directors=directors,
            writers=writers,
            cast=cast,
            guest_stars=guest_stars,
            wiki_plot=wiki_plot,
            api_key=resolved_key,
        )
        if not extended_summary_own:
            return None

        poster_url = (show_details or {}).get("poster_url")
        still_url = ep_data.get("still_url")
        synopsis = str(ep_data.get("overview") or "").strip()
        streaming_providers = _flatten_streaming_providers(raw_providers)

        candidate_external = build_external_metadata_dict(
            synopsis=synopsis,
            poster_url=poster_url,
            still_url=still_url,
            streaming_providers=streaming_providers,
            citations_html=citations_html,
            search_suggestions_html=search_suggestions_html,
            provider_name="tmdb+gemini" if (citations_html or search_suggestions_html) else "tmdb",
            ttl_days=self.ttl_days,
        )
        external_metadata = candidate_external if is_valid_external_metadata(candidate_external) else None

        return ProviderEpisodePayload(
            canonical_key=query_params.canonical_key,
            show_id=show_id,
            show_title=show_title,
            season_number=query_params.season_number,
            episode_number=query_params.episode_number,
            episode_title=episode_title,
            air_date=air_date,
            extended_summary_own=extended_summary_own,
            external_metadata=external_metadata,
            extra_episode_fields={
                "runtime": runtime,
                "vote_average": ep_data.get("vote_average"),
                "cast": cast,
                "guest_stars": guest_stars,
                "directors": directors,
                "writers": writers,
            },
        )

    async def fetch_external_metadata(
        self,
        query_params: EpisodeQueryParams,
        api_key: str | None = None,
    ) -> dict[str, Any] | None:
        resolved_key = self.resolve_api_key(api_key)
        show_id, show_title, show_details = await self._resolve_show(query_params)
        if self.tmdb is None or show_id is None:
            return None

        try:
            ep_res, prov_res = await asyncio.gather(
                self.tmdb.get_tv_episode_details(
                    show_id,
                    query_params.season_number,
                    query_params.episode_number,
                ),
                self.tmdb.get_watch_providers("tv", show_id),
                return_exceptions=True,
            )
            if isinstance(ep_res, Exception) or not isinstance(ep_res, dict):
                return None
        except Exception as exc:
            logger.warning("External metadata refresh failed for %s: %s", query_params.canonical_key, exc)
            return None

        poster_url = (show_details or {}).get("poster_url")
        still_url = ep_res.get("still_url")
        synopsis = str(ep_res.get("overview") or "").strip()
        streaming_providers = _flatten_streaming_providers(prov_res if isinstance(prov_res, dict) else None)

        citations_html: str | None = None
        search_suggestions_html: str | None = None
        if config.ENABLE_AI_CALLS and resolved_key and query_params.episode_title:
            # Optional attribution grounding metadata only; failure never blocks TMDB external metadata refresh.
            try:
                res = await AiAgentService._call_gemini_api(
                    system_instruction="Provide one concise factual air-date/network attribution note for this TV episode.",
                    user_message=f"{show_title} S{query_params.season_number:02d}E{query_params.episode_number:02d}: {query_params.episode_title}",
                    max_output_tokens=256,
                    caller="episode_metadata_refresh",
                    repo=self.watchlist_repo,
                    api_key=resolved_key,
                )
                if res.provider == "gemini":
                    citations_html = res.citations_html
                    search_suggestions_html = res.search_suggestions_html
            except Exception:
                pass

        candidate = build_external_metadata_dict(
            synopsis=synopsis,
            poster_url=poster_url,
            still_url=still_url,
            streaming_providers=streaming_providers,
            citations_html=citations_html,
            search_suggestions_html=search_suggestions_html,
            provider_name="tmdb+gemini" if (citations_html or search_suggestions_html) else "tmdb",
            ttl_days=self.ttl_days,
        )
        return candidate if is_valid_external_metadata(candidate) else None
