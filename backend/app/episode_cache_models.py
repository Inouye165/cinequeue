"""Schema models, canonical key normalization, and TTL helpers for the two-layer episode cache."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, Field

EXTERNAL_METADATA_TTL_DAYS = 180

SHOW_SLUG_ALIASES: dict[str, str] = {
    "tbbt": "the-big-bang-theory",
    "big-bang-theory": "the-big-bang-theory",
    "himym": "how-i-met-your-mother",
    "got": "game-of-thrones",
    "bcs": "better-call-saul",
    "iasip": "its-always-sunny-in-philadelphia",
    "b99": "brooklyn-nine-nine",
    "parks-and-rec": "parks-and-recreation",
    "snl": "saturday-night-live",
    "office": "the-office",
}

_CANONICAL_KEY_RE = re.compile(
    r"^tv:(?P<slug>[a-z0-9][a-z0-9-]*):s(?P<season>\d{1,3})e(?P<episode>\d{1,4})$",
    re.IGNORECASE,
)
_SEASON_EP_PATTERNS = (
    # "The Big Bang Theory S5E3", "tbbt s05e03", "Show - S01 E02"
    re.compile(
        r"^(?P<show>.+?)\s*[-:,|]*\s*\bs(?P<season>\d{1,3})\s*e(?P<episode>\d{1,4})\b\s*$",
        re.IGNORECASE,
    ),
    # "big bang theory season 5 episode 3", "Show Season 1, Ep. 2"
    re.compile(
        r"^(?P<show>.+?)\s*[-:,|]*\s*\bseason\s+(?P<season>\d{1,3})\s*(?:[,:\-–—]|\s)*\bep(?:isode)?\.?\s+(?P<episode>\d{1,4})\b\s*$",
        re.IGNORECASE,
    ),
    # "The Big Bang Theory 5x03"
    re.compile(
        r"^(?P<show>.+?)\s*[-:,|]*\s*\b(?P<season>\d{1,3})x(?P<episode>\d{1,4})\b\s*$",
        re.IGNORECASE,
    ),
)
_EMPTY_EXTERNAL_FIELDS = (
    "synopsis",
    "poster_url",
    "still_url",
    "streaming_providers",
    "citations_html",
    "search_suggestions_html",
)


@dataclass(frozen=True)
class ParsedEpisodeKey:
    canonical_key: str
    show_slug: str
    season_number: int
    episode_number: int


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def to_iso_utc(dt: datetime) -> str:
    """Serialize a datetime to an ISO-8601 UTC string."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 string or datetime object into timezone-aware UTC."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def compute_external_metadata_expiry(
    fetched_at: datetime,
    ttl_days: int = EXTERNAL_METADATA_TTL_DAYS,
) -> datetime:
    """Compute the external metadata expiry timestamp (default 180 days from fetch)."""
    base = fetched_at if fetched_at.tzinfo is not None else fetched_at.replace(tzinfo=timezone.utc)
    return base.astimezone(timezone.utc) + timedelta(days=ttl_days)


def is_external_metadata_fresh(
    external_metadata: dict[str, Any] | None,
    now: datetime | None = None,
) -> bool:
    """Return True strictly when external_metadata exists and now < expires_at."""
    if not isinstance(external_metadata, dict):
        return False
    expires_at = parse_iso_utc(external_metadata.get("expires_at"))
    if expires_at is None:
        return False
    current = now if now is not None else utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    return current < expires_at


def is_valid_external_metadata(external_metadata: dict[str, Any] | None) -> bool:
    """Reject empty, error, or rate-limited external metadata payloads before persisting."""
    if not isinstance(external_metadata, dict) or not external_metadata:
        return False
    if external_metadata.get("error") or external_metadata.get("rate_limited"):
        return False
    if str(external_metadata.get("status") or "").strip().lower() in {"error", "failed", "rate_limited"}:
        return False

    for field in _EMPTY_EXTERNAL_FIELDS:
        val = external_metadata.get(field)
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(val, (list, dict)) and len(val) > 0:
            return True
    return False


def is_valid_permanent_episode(record: dict[str, Any] | None) -> bool:
    """Validate that a Permanent Layer episode record is complete and non-error."""
    if not isinstance(record, dict) or not record:
        return False
    if record.get("error") or record.get("rate_limited"):
        return False
    if str(record.get("status") or "").strip().lower() in {"error", "failed", "rate_limited"}:
        return False

    canonical_key = str(record.get("canonical_key") or "").strip()
    show_title = str(record.get("show_title") or "").strip()
    episode_title = str(record.get("episode_title") or "").strip()
    extended_summary_own = str(record.get("extended_summary_own") or "").strip()
    season_number = record.get("season_number")
    episode_number = record.get("episode_number")

    if not (canonical_key and show_title and episode_title and extended_summary_own):
        return False
    if not isinstance(season_number, int) or isinstance(season_number, bool) or season_number < 0:
        return False
    if not isinstance(episode_number, int) or isinstance(episode_number, bool) or episode_number <= 0:
        return False
    return True


def _validate_no_path_traversal(raw: str, label: str = "identifier") -> str:
    if (
        not isinstance(raw, str)
        or not raw.strip()
        or len(raw) > 512
        or "/" in raw
        or "\\" in raw
        or ".." in raw
        or "\x00" in raw
    ):
        raise ValueError(f"Invalid {label}")
    return raw.strip()


def slugify_show_title(title: str) -> str:
    """Normalize a show title or alias into a canonical lowercase hyphenated slug."""
    cleaned = _validate_no_path_traversal(title, "show_title")
    normalized = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii")
    normalized = normalized.lower()
    normalized = normalized.replace("&", " and ")
    normalized = re.sub(r"['’`]", "", normalized)
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    if not slug:
        raise ValueError("Show title produces an empty slug")
    return SHOW_SLUG_ALIASES.get(slug, slug)


def build_canonical_key(show_title: str, season_number: int, episode_number: int) -> str:
    """Build a canonical key like 'tv:the-big-bang-theory:s05e03'."""
    if isinstance(season_number, bool) or not isinstance(season_number, int) or season_number < 0 or season_number > 500:
        raise ValueError("Invalid season_number")
    if isinstance(episode_number, bool) or not isinstance(episode_number, int) or episode_number <= 0 or episode_number > 5000:
        raise ValueError("Invalid episode_number")
    slug = slugify_show_title(show_title)
    return f"tv:{slug}:s{season_number:02d}e{episode_number:02d}"


def parse_canonical_key(raw: str) -> ParsedEpisodeKey:
    """Parse and normalize either a canonical key or natural TV episode query."""
    cleaned = _validate_no_path_traversal(raw, "canonical_key")

    canonical_match = _CANONICAL_KEY_RE.match(cleaned)
    if canonical_match:
        slug = slugify_show_title(canonical_match.group("slug"))
        season_num = int(canonical_match.group("season"))
        episode_num = int(canonical_match.group("episode"))
        canonical_key = build_canonical_key(slug, season_num, episode_num)
        return ParsedEpisodeKey(
            canonical_key=canonical_key,
            show_slug=slug,
            season_number=season_num,
            episode_number=episode_num,
        )

    for pattern in _SEASON_EP_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            raw_show = match.group("show").strip()
            season_num = int(match.group("season"))
            episode_num = int(match.group("episode"))
            slug = slugify_show_title(raw_show)
            canonical_key = build_canonical_key(slug, season_num, episode_num)
            return ParsedEpisodeKey(
                canonical_key=canonical_key,
                show_slug=slug,
                season_number=season_num,
                episode_number=episode_num,
            )

    raise ValueError(f"Unrecognized episode key or query: {raw!r}")


def normalize_canonical_key(raw: str) -> str:
    """Normalize any supported episode identifier into 'tv:<show-slug>:sXXeYY'."""
    return parse_canonical_key(raw).canonical_key


class ExternalMetadata(BaseModel):
    synopsis: str = ""
    poster_url: str | None = None
    still_url: str | None = None
    streaming_providers: list[dict[str, Any]] = Field(default_factory=list)
    citations_html: str | None = None
    search_suggestions_html: str | None = None
    provider_name: str = ""
    fetched_at: str
    expires_at: str


class EpisodePermanentRecord(BaseModel):
    canonical_key: str
    show_id: int | str | None = None
    show_title: str
    season_number: int
    episode_number: int
    episode_title: str
    air_date: str | None = None
    extended_summary_own: str
    created_at: str
    updated_at: str


class EpisodeCacheResponse(EpisodePermanentRecord):
    external_metadata: ExternalMetadata | None = None
    cache_status: Literal["fresh", "refreshing", "created"]
    cache_scope: Literal["shared", "private_byok"] = "shared"


class EpisodeMetadataStatusResponse(BaseModel):
    canonical_key: str
    cache_status: Literal["fresh", "refreshing", "missing"]
    external_metadata: ExternalMetadata | None = None


class ShowEpisodeIndexEntry(BaseModel):
    canonical_key: str
    season_number: int
    episode_number: int
    episode_title: str
    air_date: str | None = None


class ShowIndexDocument(BaseModel):
    show_slug: str
    show_id: int | str | None = None
    show_title: str
    episodes: list[ShowEpisodeIndexEntry] = Field(default_factory=list)
    updated_at: str
