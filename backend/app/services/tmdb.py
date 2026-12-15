from collections import OrderedDict
import copy
from datetime import date
import asyncio
import logging
import os
import re
from typing import Any


import feedparser
import httpx

from app.config import TMDB_API_KEY, TMDB_BASE_URL, TMDB_IMAGE_BASE
from app.models import days_label, days_until, enrich_media_item, poster_url

logger = logging.getLogger(__name__)



import time


class TmdbUpstreamError(Exception):
    """Sanitized TMDB upstream HTTP or network failure without API keys in URLs."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _sanitize_tmdb_error(message: str) -> str:
    return re.sub(r'([?&])api_key=[^&\s"\']+', r'\1api_key=[REDACTED]', message)

class TmdbClient:
    def __init__(self) -> None:
        api_key = os.getenv("TMDB_API_KEY") or TMDB_API_KEY
        if not api_key:
            raise RuntimeError("TMDB_API_KEY is not set")
        self._client = httpx.AsyncClient(
            base_url=TMDB_BASE_URL,
            params={"api_key": api_key},
            timeout=httpx.Timeout(connect=3.0, read=12.0, write=5.0, pool=5.0),
            limits=httpx.Limits(keepalive_expiry=60.0, max_connections=40, max_keepalive_connections=20),
        )
        self._max_cache_size = 2048
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._inflight: dict[str, asyncio.Future[Any]] = {}
        self._now_playing_ids: tuple[float, frozenset[int]] | None = None

    async def _singleflight(self, key: str, coro_factory):
        existing = self._inflight.get(key)
        if existing is not None:
            return copy.deepcopy(await asyncio.shield(existing))
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._inflight[key] = fut
        try:
            res = await coro_factory()
            if not fut.done():
                fut.set_result(res)
            return copy.deepcopy(res)
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            self._inflight.pop(key, None)

    def get_cached_watch_providers(self, media_type: str, tmdb_id: int) -> dict[str, Any] | None:
        """Return cached watch_providers synchronously without network I/O."""
        return self._get_cached(f"providers:{media_type}:{tmdb_id}", 43200.0)

    def _get_cached(self, key: str, ttl_seconds: float) -> Any | None:
        if key in self._cache:
            ts, val = self._cache[key]
            if time.time() - ts < ttl_seconds:
                self._cache.move_to_end(key)
                return copy.deepcopy(val)
            del self._cache[key]
        return None

    def _set_cached(self, key: str, val: Any) -> None:
        self._cache[key] = (time.time(), copy.deepcopy(val))
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_cache_size:
            self._cache.popitem(last=False)

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params: Any) -> Any:
        from app.decision_models import get_current_run_context
        ctx = get_current_run_context()
        if ctx:
            if "search" in path:
                ctx.record_external_attempt("tmdb_search")
            elif "watch/providers" in path or "providers" in path:
                ctx.record_external_attempt("tmdb_watch_providers")
            else:
                ctx.record_external_attempt("tmdb_details")
        try:
            response = await self._client.get(path, params=params)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            sanitized = _sanitize_tmdb_error(str(exc))
            logger.warning("TMDB HTTP %s error on %s: %s", exc.response.status_code, path, sanitized)
            raise TmdbUpstreamError(exc.response.status_code, sanitized) from None
        except httpx.RequestError as exc:
            sanitized = _sanitize_tmdb_error(str(exc))
            logger.warning("TMDB request error on %s: %s", path, sanitized)
            raise TmdbUpstreamError(502, sanitized) from None

    async def get_person_credits_by_id(self, person_id: int, label: str = "") -> list[dict[str, Any]]:
        cache_key = f"credits:actor:{person_id}"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        try:
            data = await self._get(f"/person/{person_id}/combined_credits", language="en-US")
            cast = data.get("cast", [])
            filtered: list[dict[str, Any]] = []
            for item in cast:
                char = (item.get("character") or "").lower().strip()
                media_type = item.get("media_type")
                if media_type not in {"movie", "tv"}:
                    continue
                # Exclude talk show / self appearances unless high vote count
                is_self = (
                    char.startswith("self")
                    or char.startswith("himself")
                    or char.startswith("herself")
                )
                if not is_self or item.get("vote_count", 0) > 500:
                    enriched = enrich_media_item(item, media_type)
                    filtered.append(enriched)

            filtered.sort(key=lambda x: x.get("popularity") or 0, reverse=True)
            self._set_cached(cache_key, filtered)
            return filtered
        except Exception as e:
            logger.warning(f"Error fetching credits for person '{label or person_id}': {e}")
            return []

    async def get_person_credits(self, name: str) -> list[dict[str, Any]]:
        person = await self.search_person(name)
        if not person or not person.get("id"):
            return []
        return await self.get_person_credits_by_id(int(person["id"]), label=name)

    async def get_director_credits_by_id(self, person_id: int, label: str = "") -> list[dict[str, Any]]:
        cache_key = f"credits:director:{person_id}"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        try:
            data = await self._get(f"/person/{person_id}/combined_credits", language="en-US")
            crew = data.get("crew", [])
            filtered: list[dict[str, Any]] = []
            for item in crew:
                job = item.get("job")
                dept = item.get("department")
                media_type = item.get("media_type")
                if media_type not in {"movie", "tv"}:
                    continue
                if job == "Director" or dept == "Directing":
                    enriched = enrich_media_item(item, media_type)
                    filtered.append(enriched)

            filtered.sort(key=lambda x: x.get("popularity") or 0, reverse=True)
            self._set_cached(cache_key, filtered)
            return filtered
        except Exception as e:
            logger.warning(f"Error fetching director credits for '{label or person_id}': {e}")
            return []

    async def get_director_credits(self, name: str) -> list[dict[str, Any]]:
        person = await self.search_person(name)
        if not person or not person.get("id"):
            return []
        return await self.get_director_credits_by_id(int(person["id"]), label=name)

    async def search(self, query: str) -> list[dict[str, Any]]:
        from app.decision_models import get_current_run_context
        ctx = get_current_run_context()
        cache_key = f"search:{query.lower().strip()}"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            if ctx:
                ctx.record_external_cache_hit("tmdb_search")
            return cached

        # 1. Search movies, tv, and matching person concurrently
        movie_data, tv_data, person = await asyncio.gather(
            self._get("/search/movie", query=query, region="US", language="en-US"),
            self._get("/search/tv", query=query, region="US", language="en-US"),
            self.search_person(query),
        )
        results: list[dict[str, Any]] = []
        for item in movie_data.get("results", [])[:8]:
            results.append(enrich_media_item(item, "movie"))
        for item in tv_data.get("results", [])[:8]:
            results.append(enrich_media_item(item, "tv"))

        # 2. If the query also matches an actor/director (e.g. "Chris Pratt"), include their filmography
        try:
            if person and person.get("id") and (person.get("popularity", 0) > 2.0 or len(person.get("known_for", [])) > 0):
                dept = person.get("known_for_department")
                pid = int(person["id"])
                pname = person.get("name") or query
                if dept == "Directing":
                    person_credits = await self.get_director_credits_by_id(pid, label=pname)
                else:
                    person_credits = await self.get_person_credits_by_id(pid, label=pname)

                seen_keys = {f"{item['media_type']}:{item['id']}" for item in results}
                for item in person_credits[:12]:
                    k = f"{item['media_type']}:{item['id']}"
                    if k not in seen_keys:
                        results.append(item)
                        seen_keys.add(k)
        except Exception as e:
            logger.debug(f"Person search fallback check for '{query}': {e}")

        results.sort(key=lambda x: x.get("popularity") or 0, reverse=True)
        res = results[:24]
        self._set_cached(cache_key, res)
        return res

    async def search_person(self, name: str) -> dict[str, Any] | None:
        name_clean = name.strip()
        if not name_clean:
            return None
        cache_key = f"person:{name_clean.lower()}"
        cached = self._get_cached(cache_key, 86400.0)
        if cached is not None:
            return cached

        try:
            data = await self._get("/search/person", query=name_clean, language="en-US")
            results = data.get("results", [])
            if not results:
                return None
            results.sort(key=lambda x: x.get("popularity") or 0, reverse=True)
            top = results[0]
            self._set_cached(cache_key, top)
            return top
        except Exception as e:
            logger.warning(f"Error searching person '{name}': {e}")
            return None

    async def discover(
        self,
        *,
        query: str | None = None,
        actors: list[str] | None = None,
        director: str | None = None,
        year: int | None = None,
        year_before: int | None = None,
        year_after: int | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        media_type: str = "all",
    ) -> list[dict[str, Any]]:
        from app.decision_models import get_current_run_context
        ctx = get_current_run_context()

        # Clean actor list
        actor_names: list[str] = []
        if actors:
            for a in actors:
                if isinstance(a, str):
                    for part in a.split(","):
                        cleaned = part.strip()
                        if cleaned and cleaned not in actor_names:
                            actor_names.append(cleaned)

        director_clean = director.strip() if director and director.strip() else None

        cache_key = f"discover:{query}:{','.join(sorted(actor_names))}:{director_clean}:{year}:{year_before}:{year_after}:{year_from}:{year_to}:{media_type}".lower()
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            if ctx:
                ctx.record_external_cache_hit("tmdb_search")
            return cached

        results: list[dict[str, Any]] = []

        # If actors or director are provided, use accurate person combined credits
        if actor_names or director_clean:
            credit_tasks = [self.get_person_credits(a_name) for a_name in actor_names[:10]]
            if director_clean:
                credit_tasks.append(self.get_director_credits(director_clean))

            candidate_lists = list(await asyncio.gather(*credit_tasks))
            if any(not lst for lst in candidate_lists):
                return []

            # Intersect all candidate lists in O(K * N) using key sets
            if candidate_lists:
                other_key_sets = [
                    {f"{o['media_type']}:{o['id']}" for o in other_list}
                    for other_list in candidate_lists[1:]
                ]
                results = [
                    item
                    for item in candidate_lists[0]
                    if all(f"{item['media_type']}:{item['id']}" in ks for ks in other_key_sets)
                ]

        else:
            # When no person is specified, query TMDB discover endpoints
            eff_year_from = year_after or year_from
            eff_year_to = year_before or year_to

            movie_params: dict[str, Any] = {
                "sort_by": "popularity.desc",
                "language": "en-US",
                "include_adult": False,
                "region": "US",
            }
            tv_params: dict[str, Any] = {
                "sort_by": "popularity.desc",
                "language": "en-US",
                "include_adult": False,
            }

            if year:
                movie_params["primary_release_year"] = year
                tv_params["first_air_date_year"] = year

            if eff_year_from:
                movie_params["primary_release_date.gte"] = f"{eff_year_from}-01-01"
                tv_params["first_air_date.gte"] = f"{eff_year_from}-01-01"

            if eff_year_to:
                movie_params["primary_release_date.lte"] = f"{eff_year_to}-12-31"
                tv_params["first_air_date.lte"] = f"{eff_year_to}-12-31"

            async def _fetch_discover_movies() -> list[dict[str, Any]]:
                try:
                    m_data = await self._get("/discover/movie", **movie_params)
                    return [enrich_media_item(item, "movie") for item in m_data.get("results", [])[:20]]
                except Exception as e:
                    logger.warning(f"Failed discover movie query: {e}")
                    return []

            async def _fetch_discover_tv() -> list[dict[str, Any]]:
                try:
                    tv_data = await self._get("/discover/tv", **tv_params)
                    return [enrich_media_item(item, "tv") for item in tv_data.get("results", [])[:20]]
                except Exception as e:
                    logger.warning(f"Failed discover tv query: {e}")
                    return []

            discover_tasks = []
            if media_type in {"all", "movie"}:
                discover_tasks.append(_fetch_discover_movies())
            if media_type in {"all", "tv"}:
                discover_tasks.append(_fetch_discover_tv())
            if discover_tasks:
                for chunk in await asyncio.gather(*discover_tasks):
                    results.extend(chunk)

        # Filter by media_type
        if media_type and media_type != "all":
            results = [r for r in results if r.get("media_type") == media_type]

        # Filter by year constraints
        eff_year_from = year_after or year_from
        eff_year_to = year_before or year_to

        if year:
            results = [
                r for r in results
                if r.get("release_date") and r["release_date"][:4] == str(year)
            ]

        if eff_year_from:
            results = [
                r for r in results
                if r.get("release_date") and r["release_date"][:4] >= str(eff_year_from)
            ]

        if eff_year_to:
            results = [
                r for r in results
                if r.get("release_date") and r["release_date"][:4] <= str(eff_year_to)
            ]

        # Filter by query text if provided
        if query and query.strip():
            q_lower = query.strip().lower()
            filtered = []
            for item in results:
                title = (item.get("title") or "").lower()
                overview = (item.get("overview") or "").lower()
                if q_lower in title or q_lower in overview:
                    filtered.append(item)
            results = filtered

        results.sort(key=lambda x: x.get("popularity") or 0, reverse=True)
        res = results[:24]
        self._set_cached(cache_key, res)
        return res



    async def upcoming_movies(self) -> list[dict[str, Any]]:
        cache_key = "upcoming_movies"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        data = await self._get("/movie/upcoming", region="US", language="en-US")
        res = [enrich_media_item(item, "movie") for item in data.get("results", [])]
        self._set_cached(cache_key, res)
        return res

    async def now_playing(self) -> list[dict[str, Any]]:
        cache_key = "now_playing"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        async def _load():
            data = await self._get("/movie/now_playing", region="US", language="en-US")
            res = [enrich_media_item(item, "movie") for item in data.get("results", [])]
            self._set_cached(cache_key, res)
            self._now_playing_ids = (time.time(), frozenset(item["id"] for item in res if "id" in item))
            return res

        return await self._singleflight(cache_key, _load)

    async def trending(self) -> list[dict[str, Any]]:
        cache_key = "trending"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        data = await self._get("/trending/all/week", language="en-US")
        results = []
        for item in data.get("results", []):
            media_type = item.get("media_type")
            if media_type in {"movie", "tv"}:
                results.append(enrich_media_item(item, media_type))
        self._set_cached(cache_key, results)
        return results

    async def on_air_tv(self) -> list[dict[str, Any]]:
        cache_key = "on_air_tv"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        data = await self._get("/tv/on_the_air", language="en-US")
        res = [enrich_media_item(item, "tv") for item in data.get("results", [])]
        self._set_cached(cache_key, res)
        return res

    async def get_details(self, media_type: str, tmdb_id: int) -> dict[str, Any]:
        from app.decision_models import get_current_run_context
        ctx = get_current_run_context()
        cache_key = f"details:{media_type}:{tmdb_id}"
        cached = self._get_cached(cache_key, 86400.0)
        if cached is not None:
            if ctx:
                ctx.record_external_cache_hit("tmdb_details")
            return cached

        async def _load():
            data = await self._get(f"/{media_type}/{tmdb_id}", language="en-US")
            release = data.get("release_date") or data.get("first_air_date")
            days = days_until(release)
            genres = [g["name"] for g in data.get("genres", [])]
            runtime = data.get("runtime")
            if not runtime and data.get("episode_run_time"):
                runtime = data["episode_run_time"][0] if data["episode_run_time"] else None

            res = {
                "id": data["id"],
                "media_type": media_type,
                "title": data.get("title") or data.get("name"),
                "overview": data.get("overview", ""),
                "tagline": data.get("tagline", ""),
                "poster_url": poster_url(data.get("poster_path")),
                "backdrop_url": poster_url(data.get("backdrop_path"), "w1280"),
                "release_date": release,
                "days_away": days,
                "days_label": days_label(days),
                "vote_average": data.get("vote_average"),
                "vote_count": data.get("vote_count"),
                "genres": genres,
                "runtime_minutes": runtime,
                "status": data.get("status"),
                "homepage": data.get("homepage"),
                "seasons": data.get("seasons") if media_type == "tv" else None,
                "number_of_episodes": data.get("number_of_episodes") if media_type == "tv" else None,
                "number_of_seasons": data.get("number_of_seasons") if media_type == "tv" else None,
                "next_episode_to_air": data.get("next_episode_to_air") if media_type == "tv" else None,
                "last_episode_to_air": data.get("last_episode_to_air") if media_type == "tv" else None,
            }
            self._set_cached(cache_key, res)
            return res

        return await self._singleflight(cache_key, _load)

    async def get_recommendations(self, media_type: str, tmdb_id: int) -> list[dict[str, Any]]:
        """Fetch recommended/similar titles for a given movie or show."""
        cache_key = f"recs:{media_type}:{tmdb_id}"
        cached = self._get_cached(cache_key, 86400.0)
        if cached is not None:
            return cached

        try:
            data = await self._get(f"/{media_type}/{tmdb_id}/recommendations")
            results = data.get("results", [])
            if not results:
                data = await self._get(f"/{media_type}/{tmdb_id}/similar")
                results = data.get("results", [])
            res = [enrich_media_item(item, media_type) for item in results[:5]]
            self._set_cached(cache_key, res)
            return res
        except Exception as e:
            logger.warning(f"Error fetching recommendations for {media_type}/{tmdb_id}: {e}")
            return []

    def get_next_season(self, seasons: list[dict[str, Any]]) -> dict[str, Any] | None:

        if not seasons:
            return None
        valid_seasons = [
            s for s in seasons
            if s.get("season_number", 0) > 0 and s.get("air_date")
        ]
        if not valid_seasons:
            return None

        # Sort by air_date to find chronological order
        valid_seasons.sort(key=lambda s: s["air_date"])

        today_str = date.today().isoformat()
        upcoming = [s for s in valid_seasons if s["air_date"] >= today_str]
        if upcoming:
            target_season = upcoming[0]
        else:
            # If no upcoming season, use the latest season by season number
            valid_seasons.sort(key=lambda s: s["season_number"])
            target_season = valid_seasons[-1] if len(valid_seasons) > 1 else None

        if not target_season:
            return None

        s_air_date = target_season.get("air_date")
        days = days_until(s_air_date)
        return {
            "name": target_season.get("name"),
            "season_number": target_season.get("season_number"),
            "air_date": s_air_date,
            "days_away": days,
            "days_label": days_label(days),
        }

    async def get_season_cast_changes(
        self, series_id: int, next_season_number: int
    ) -> dict[str, Any] | None:
        if next_season_number <= 1:
            return None

        prev_season_number = next_season_number - 1

        try:
            prev_credits, next_credits = await asyncio.gather(
                self._get(f"/tv/{series_id}/season/{prev_season_number}/credits"),
                self._get(f"/tv/{series_id}/season/{next_season_number}/credits")
            )
        except Exception as e:
            logger.warning(f"Failed to fetch credits for comparison: {e}")
            return None

        prev_cast = prev_credits.get("cast", [])
        next_cast = next_credits.get("cast", [])

        def normalize_char(name: str) -> str:
            if not name:
                return ""
            name = re.sub(r'\(.*?\)', '', name)
            name = re.sub(r'[^a-zA-Z0-9\s]', '', name)
            return name.lower().strip()

        main_prev_cast = [c for c in prev_cast if c.get("order", 99) < 15]

        returning_with_new_actors = []
        written_out = []

        next_cast_map = {}
        for c in next_cast:
            char_norm = normalize_char(c.get("character", ""))
            if char_norm:
                if char_norm not in next_cast_map or c.get("order", 99) < next_cast_map[char_norm].get("order", 99):
                    next_cast_map[char_norm] = c

        for member in main_prev_cast:
            char_name = member.get("character", "")
            actor_name = member.get("name", "")
            actor_id = member.get("id")

            char_norm = normalize_char(char_name)
            if not char_norm:
                continue

            if char_norm in next_cast_map:
                next_member = next_cast_map[char_norm]
                next_actor_id = next_member.get("id")
                next_actor_name = next_member.get("name", "")
                if next_actor_id != actor_id:
                    returning_with_new_actors.append({
                        "character": char_name,
                        "old_actor": actor_name,
                        "new_actor": next_actor_name
                    })
            else:
                written_out.append({
                    "character": char_name,
                    "actor": actor_name
                })

        return {
            "prev_season": prev_season_number,
            "next_season": next_season_number,
            "returning_with_new_actors": returning_with_new_actors,
            "written_out": written_out
        }

    @staticmethod
    def _format_episode_person(person: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": person.get("id"),
            "name": person.get("name") or "",
            "character": person.get("character") or "",
            "profile_url": poster_url(person.get("profile_path"), "w185"),
            "order": person.get("order"),
        }

    @staticmethod
    def _extract_crew_names(crew_list: list[dict[str, Any]], jobs: set[str]) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        for member in crew_list:
            job = (member.get("job") or "").strip()
            name = (member.get("name") or "").strip()
            if job in jobs and name and name.lower() not in seen:
                seen.add(name.lower())
                names.append(name)
        return names

    async def get_tv_season(self, tmdb_id: int, season_number: int) -> dict[str, Any]:
        """Fetch full episode list and metadata for a TV season from TMDB."""
        cache_key = f"tv_season:{tmdb_id}:{season_number}"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        async def _load() -> dict[str, Any]:
            data = await self._get(
                f"/tv/{tmdb_id}/season/{season_number}",
                language="en-US",
            )
            raw_episodes = data.get("episodes") or []
            episodes: list[dict[str, Any]] = []
            for ep in raw_episodes:
                ep_num = ep.get("episode_number")
                if ep_num is None:
                    continue
                guest_stars = [
                    self._format_episode_person(gs)
                    for gs in (ep.get("guest_stars") or [])
                    if gs.get("name")
                ]
                episodes.append({
                    "episode_number": ep_num,
                    "season_number": ep.get("season_number", season_number),
                    "name": ep.get("name") or f"Episode {ep_num}",
                    "overview": ep.get("overview") or "",
                    "air_date": ep.get("air_date"),
                    "runtime": ep.get("runtime"),
                    "vote_average": ep.get("vote_average"),
                    "still_url": poster_url(ep.get("still_path"), "w500"),
                    "guest_stars": guest_stars,
                })

            air_date = data.get("air_date")
            year = air_date[:4] if isinstance(air_date, str) and len(air_date) >= 4 else None
            if not year:
                for ep in episodes:
                    ep_air = ep.get("air_date")
                    if isinstance(ep_air, str) and len(ep_air) >= 4:
                        year = ep_air[:4]
                        break

            res = {
                "tmdb_id": tmdb_id,
                "season_number": data.get("season_number", season_number),
                "name": data.get("name") or f"Season {season_number}",
                "air_date": air_date,
                "year": year,
                "episode_count": len(episodes),
                "poster_url": poster_url(data.get("poster_path")),
                "episodes": episodes,
            }
            self._set_cached(cache_key, res)
            return res

        return await self._singleflight(cache_key, _load)

    async def get_tv_episode_details(
        self,
        tmdb_id: int,
        season_number: int,
        episode_number: int,
    ) -> dict[str, Any]:
        """Fetch full TMDB details and complete credits (including all guest stars) for an episode."""
        cache_key = f"tv_episode:{tmdb_id}:{season_number}:{episode_number}"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached

        async def _load() -> dict[str, Any]:
            data = await self._get(
                f"/tv/{tmdb_id}/season/{season_number}/episode/{episode_number}",
                language="en-US",
                append_to_response="credits",
            )
            credits = data.get("credits") or {}
            cast = [
                self._format_episode_person(member)
                for member in (credits.get("cast") or [])
                if member.get("name")
            ]

            merged_guests: list[dict[str, Any]] = []
            seen_guests: set[tuple[Any, str, str]] = set()
            for source_list in (credits.get("guest_stars") or [], data.get("guest_stars") or []):
                for gs in source_list:
                    name = (gs.get("name") or "").strip()
                    if not name:
                        continue
                    char = (gs.get("character") or "").strip()
                    dedup_key = (gs.get("id"), name.lower(), char.lower())
                    if dedup_key in seen_guests:
                        continue
                    seen_guests.add(dedup_key)
                    merged_guests.append(self._format_episode_person(gs))

            res = {
                "tmdb_id": tmdb_id,
                "season_number": data.get("season_number", season_number),
                "episode_number": data.get("episode_number", episode_number),
                "name": data.get("name") or f"Episode {episode_number}",
                "overview": data.get("overview") or "",
                "air_date": data.get("air_date"),
                "runtime": data.get("runtime"),
                "vote_average": data.get("vote_average"),
                "still_url": poster_url(data.get("still_path"), "w780"),
                "cast": cast,
                "guest_stars": merged_guests,
                "directors": self._extract_crew_names(credits.get("crew") or data.get("crew") or [], {"Director"}),
                "writers": self._extract_crew_names(
                    credits.get("crew") or data.get("crew") or [],
                    {"Writer", "Teleplay", "Story", "Screenplay"},
                ),
            }
            self._set_cached(cache_key, res)
            return res

        return await self._singleflight(cache_key, _load)

    async def get_watch_providers(self, media_type: str, tmdb_id: int) -> dict[str, Any]:
        from app.decision_models import get_current_run_context
        ctx = get_current_run_context()
        cache_key = f"providers:{media_type}:{tmdb_id}"
        cached = self._get_cached(cache_key, 43200.0)
        if cached is not None:
            if ctx:
                ctx.record_external_cache_hit("tmdb_watch_providers")
            return cached

        data = await self._get(f"/{media_type}/{tmdb_id}/watch/providers")
        us = data.get("results", {}).get("US", {})
        free_list = us.get("free", []) + us.get("ads", [])
        
        categories = {
            "streaming": _format_providers(us.get("flatrate", [])),
            "free": _format_providers(free_list),
            "rent": _format_providers(us.get("rent", [])),
            "buy": _format_providers(us.get("buy", [])),
        }
        
        # Calculate flags
        is_free_streaming = len(categories["streaming"]) > 0 or len(categories["free"]) > 0
        
        # Simulated buy pricing
        has_buy_options = len(categories["buy"]) > 0
        is_sale = False
        original_price = 0.0
        current_price = 0.0
        
        if has_buy_options:
            # Deterministic pricing based on tmdb_id
            state = (tmdb_id * 31) % 100
            is_sale = state < 35  # 35% chance of being on sale
            original_price = 14.99 if state % 2 == 0 else 19.99
            if is_sale:
                current_price = 4.99 if state % 3 == 0 else 7.99 if state % 3 == 1 else 9.99
            else:
                current_price = original_price
            
            # Enrich buy providers with prices
            enriched_buy = []
            for provider in categories["buy"]:
                enriched_buy.append({
                    **provider,
                    "current_price": f"${current_price:.2f}",
                    "original_price": f"${original_price:.2f}",
                    "is_on_sale": is_sale,
                })
            categories["buy"] = enriched_buy
            
        link = us.get("link")
        in_theatres = media_type == "movie" and await self._is_in_theatres(tmdb_id)
        if in_theatres:
            categories["theatres"] = [{"name": "In theatres now", "logo_url": None}]
            
        res = {
            "link": link,
            "categories": categories,
            "is_free_streaming": is_free_streaming,
            "is_on_sale": has_buy_options and is_sale,
            "buy_original_price": f"${original_price:.2f}" if has_buy_options else None,
            "buy_current_price": f"${current_price:.2f}" if has_buy_options else None,
        }
        self._set_cached(cache_key, res)
        return res

    async def get_videos(self, media_type: str, tmdb_id: int) -> list[dict[str, Any]]:
        cache_key = f"videos:{media_type}:{tmdb_id}"
        cached = self._get_cached(cache_key, 21600.0)
        if cached is not None:
            return cached
        try:
            data = await self._get(f"/{media_type}/{tmdb_id}/videos")
            results = data.get("results", [])
            official_trailers = []
            for v in results:
                if (
                    v.get("site") == "YouTube"
                    and v.get("type") == "Trailer"
                    and v.get("official") is True
                ):
                    official_trailers.append(
                        {
                            "key": v.get("key"),
                            "name": v.get("name"),
                        }
                    )
            self._set_cached(cache_key, official_trailers)
            return official_trailers
        except Exception:
            return []

    async def _is_in_theatres(self, tmdb_id: int) -> bool:
        np_ids = getattr(self, "_now_playing_ids", None)
        if np_ids is not None and (time.time() - np_ids[0]) < 21600.0:
            return tmdb_id in np_ids[1]
        now_playing = await self.now_playing()
        ids_set = frozenset(item["id"] for item in now_playing if "id" in item)
        self._now_playing_ids = (time.time(), ids_set)
        return tmdb_id in ids_set

    async def get_reviews(self, media_type: str, tmdb_id: int) -> list[dict[str, Any]]:
        cache_key = f"reviews:{media_type}:{tmdb_id}"
        cached = self._get_cached(cache_key, 7200.0)
        if cached is not None:
            return cached
        data = await self._get(f"/{media_type}/{tmdb_id}/reviews")
        reviews = []
        for review in data.get("results", [])[:8]:
            reviews.append(
                {
                    "author": review.get("author", "Anonymous"),
                    "rating": review.get("author_details", {}).get("rating"),
                    "content": review.get("content", ""),
                    "url": review.get("url"),
                    "created_at": review.get("created_at"),
                }
            )
        self._set_cached(cache_key, reviews)
        return reviews

    async def get_release_info(self, media_type: str, tmdb_id: int) -> dict[str, Any]:
        if media_type == "movie":
            cache_key = f"release_info:movie:{tmdb_id}"
            cached = self._get_cached(cache_key, 21600.0)
            if cached is not None:
                return cached
            data = await self._get(f"/movie/{tmdb_id}/release_dates")
            theatrical = None
            digital = None
            for entry in data.get("results", []):
                if entry.get("iso_3166_1") != "US":
                    continue
                for release in entry.get("release_dates", []):
                    release_type = release.get("type")
                    date_value = release.get("release_date", "")[:10]
                    if release_type == 3 and not theatrical:
                        theatrical = date_value
                    if release_type in {4, 5} and not digital:
                        digital = date_value
            res = {
                "theatrical": theatrical,
                "digital": digital,
                "theatrical_days_away": days_until(theatrical),
                "digital_days_away": days_until(digital),
            }
            self._set_cached(cache_key, res)
            return res
        data = await self.get_details("tv", tmdb_id)
        next_episode = data.get("next_episode_to_air")
        last_episode = data.get("last_episode_to_air")
        next_ep_info = None
        if next_episode:
            air_date = next_episode.get("air_date")
            next_ep_info = {
                "name": next_episode.get("name"),
                "season": next_episode.get("season_number"),
                "episode": next_episode.get("episode_number"),
                "air_date": air_date,
                "days_away": days_until(air_date),
                "days_label": days_label(days_until(air_date)),
            }
        last_ep_info = None
        if last_episode:
            last_air_date = last_episode.get("air_date")
            last_ep_info = {
                "name": last_episode.get("name"),
                "season": last_episode.get("season_number"),
                "episode": last_episode.get("episode_number"),
                "air_date": last_air_date,
            }
        return {
            "next_episode": next_ep_info,
            "last_episode": last_ep_info,
            "number_of_episodes": data.get("number_of_episodes"),
            "number_of_seasons": data.get("number_of_seasons"),
            "status": data.get("status"),
        }


def _format_providers(providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    formatted = []
    seen = set()
    for provider in providers:
        name = provider.get("provider_name")
        if not name or name in seen:
            continue
        seen.add(name)
        logo_path = provider.get("logo_path")
        formatted.append(
            {
                "name": name,
                "logo_url": f"{TMDB_IMAGE_BASE}/w45{logo_path}" if logo_path else None,
            }
        )
    return formatted


_NEWS_CACHE: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
_NEWS_CACHE_MAX_SIZE = 128
_NEWS_CACHE_TTL_SECONDS = 900.0
_NEWS_INFLIGHT: dict[str, asyncio.Future[list[dict[str, Any]]]] = {}
_NEWS_HTTP_CLIENT: httpx.AsyncClient | None = None


def _get_news_http_client() -> httpx.AsyncClient:
    global _NEWS_HTTP_CLIENT
    if _NEWS_HTTP_CLIENT is None or _NEWS_HTTP_CLIENT.is_closed:
        _NEWS_HTTP_CLIENT = httpx.AsyncClient(timeout=2.5, follow_redirects=False)
    return _NEWS_HTTP_CLIENT


async def fetch_news(title: str, limit: int = 6) -> list[dict[str, Any]]:
    from urllib.parse import quote_plus
    from app.decision_models import get_current_run_context
    ctx = get_current_run_context()
    cache_key = f"{title.strip().lower()}:{limit}"
    now_ts = time.time()
    if cache_key in _NEWS_CACHE:
        cached_ts, cached_articles = _NEWS_CACHE[cache_key]
        if now_ts - cached_ts < _NEWS_CACHE_TTL_SECONDS:
            _NEWS_CACHE.move_to_end(cache_key)
            return copy.deepcopy(cached_articles)
        del _NEWS_CACHE[cache_key]

    existing_fut = _NEWS_INFLIGHT.get(cache_key)
    if existing_fut is not None:
        return copy.deepcopy(await asyncio.shield(existing_fut))

    if ctx:
        ctx.record_external_attempt("news")

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[list[dict[str, Any]]] = loop.create_future()
    _NEWS_INFLIGHT[cache_key] = fut

    query = quote_plus(f"{title} movie OR show")
    url = f"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"
    try:
        client = _get_news_http_client()
        feed = await client.get(url)
        feed.raise_for_status()
        parsed = await asyncio.to_thread(feedparser.parse, feed.text)
        articles = []
        for entry in parsed.entries[:limit]:
            articles.append(
                {
                    "title": entry.get("title", ""),
                    "url": entry.get("link", "") if str(entry.get("link", "")).strip().lower().startswith(("http://", "https://")) else "",
                    "source": entry.get("source", {}).get("title", ""),
                    "published_at": entry.get("published", ""),
                }
            )
        write_ts = time.time()
        _NEWS_CACHE[cache_key] = (write_ts, copy.deepcopy(articles))
        _NEWS_CACHE.move_to_end(cache_key)
        while len(_NEWS_CACHE) > _NEWS_CACHE_MAX_SIZE:
            _NEWS_CACHE.popitem(last=False)
        if not fut.done():
            fut.set_result(articles)
        return articles
    except Exception as e:
        logger.warning(f"Error fetching news for '{title}': {e}")
        if not fut.done():
            fut.set_result([])
        return []
    finally:
        _NEWS_INFLIGHT.pop(cache_key, None)
