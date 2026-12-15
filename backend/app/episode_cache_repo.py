"""Two-layer shared episode cache repository (Cloud Firestore + in-memory fallback)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from copy import deepcopy
import logging
import random
import threading
import time
from typing import Any

from google.api_core.exceptions import Aborted  # type: ignore[import-untyped]
from google.cloud import firestore  # type: ignore[import-untyped]

from app.episode_cache_models import to_iso_utc, utc_now

logger = logging.getLogger(__name__)

EPISODES_COLLECTION = "episodes"
SHOWS_COLLECTION = "shows"
USERS_COLLECTION = "users"
PRIVATE_EPISODE_CACHE_COLLECTION = "private_episode_cache"

_PERMANENT_FIELDS = (
    "canonical_key",
    "show_id",
    "show_title",
    "season_number",
    "episode_number",
    "episode_title",
    "air_date",
    "extended_summary_own",
    "created_at",
    "updated_at",
)


def _safe_doc_id(raw_id: str, label: str = "document_id") -> str:
    """Validate that a Firestore document ID is safe and cannot traverse collection paths."""
    if (
        not isinstance(raw_id, str)
        or not raw_id
        or len(raw_id) > 512
        or raw_id in {".", ".."}
        or "/" in raw_id
        or "\\" in raw_id
        or ".." in raw_id
        or "\x00" in raw_id
    ):
        raise ValueError(f"Invalid Firestore {label}")
    return raw_id


def _normalize_episode_payload(canonical_key: str, data: dict[str, Any], now_iso: str) -> dict[str, Any]:
    """Build a normalized two-layer episode document with permanent + expiring external metadata."""
    created_at = str(data.get("created_at") or now_iso)
    updated_at = str(data.get("updated_at") or now_iso)
    payload: dict[str, Any] = {
        "canonical_key": canonical_key,
        "show_id": data.get("show_id"),
        "show_title": str(data.get("show_title") or ""),
        "season_number": int(data.get("season_number") or 0),
        "episode_number": int(data.get("episode_number") or 0),
        "episode_title": str(data.get("episode_title") or ""),
        "air_date": data.get("air_date"),
        "extended_summary_own": str(data.get("extended_summary_own") or ""),
        "created_at": created_at,
        "updated_at": updated_at,
        "external_metadata": deepcopy(data.get("external_metadata"))
        if isinstance(data.get("external_metadata"), dict)
        else None,
    }
    return payload


def _normalize_show_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "canonical_key": str(entry["canonical_key"]),
        "season_number": int(entry["season_number"]),
        "episode_number": int(entry["episode_number"]),
        "episode_title": str(entry.get("episode_title") or ""),
        "air_date": entry.get("air_date"),
    }


def _merge_show_entries(
    existing_episodes: list[dict[str, Any]],
    new_entry: dict[str, Any],
) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for item in existing_episodes:
        if not isinstance(item, dict) or not item.get("canonical_key"):
            continue
        norm = _normalize_show_entry(item)
        by_key[norm["canonical_key"]] = norm
    norm_new = _normalize_show_entry(new_entry)
    by_key[norm_new["canonical_key"]] = norm_new
    merged = list(by_key.values())
    merged.sort(key=lambda ep: (int(ep["season_number"]), int(ep["episode_number"])))
    return merged


class EpisodeCacheRepository(ABC):
    """Abstract repository interface for the two-layer shared episode cache."""

    @abstractmethod
    def get_episode(
        self,
        canonical_key: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> dict[str, Any] | None:
        """Fetch an episode record from shared episodes/ or private BYOK cache."""

    @abstractmethod
    def upsert_episode(
        self,
        canonical_key: str,
        data: dict[str, Any],
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> dict[str, Any]:
        """Create or update an episode record."""

    @abstractmethod
    def update_external_metadata(
        self,
        canonical_key: str,
        external_metadata: dict[str, Any],
        updated_at: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> bool:
        """Update only external_metadata and updated_at on an existing episode record."""

    @abstractmethod
    def get_show_index(self, show_slug: str) -> dict[str, Any] | None:
        """Fetch the single-document show episode index for show_slug."""

    @abstractmethod
    def upsert_show_episode_index(
        self,
        show_slug: str,
        *,
        show_id: int | str | None,
        show_title: str,
        episode_entry: dict[str, Any],
    ) -> dict[str, Any]:
        """Atomically insert or update an episode entry in shows/{show_slug}."""

    @abstractmethod
    def save_show_index(
        self,
        show_slug: str,
        *,
        show_id: int | str | None,
        show_title: str,
        episodes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Persist a complete show index document at shows/{show_slug}."""


class FirestoreEpisodeCacheRepository(EpisodeCacheRepository):
    """Cloud Firestore repository targeting the `(default)` database via ADC."""

    def __init__(
        self,
        project: str | None = None,
        database: str = "(default)",
        client: Any | None = None,
    ) -> None:
        if client is not None:
            self._db = client
        else:
            self._db = firestore.Client(project=project, database=database)
        logger.info(
            "FirestoreEpisodeCacheRepository initialized (project=%s, database=%s)",
            project,
            database,
        )

    def _episode_doc_ref(
        self,
        canonical_key: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ):
        safe_key = _safe_doc_id(canonical_key, "canonical_key")
        if private:
            if not user_id or not str(user_id).strip():
                raise ValueError("user_id is required for private BYOK episode cache access")
            safe_uid = _safe_doc_id(str(user_id).strip(), "user_id")
            return (
                self._db.collection(USERS_COLLECTION)
                .document(safe_uid)
                .collection(PRIVATE_EPISODE_CACHE_COLLECTION)
                .document(safe_key)
            )
        return self._db.collection(EPISODES_COLLECTION).document(safe_key)

    def _show_doc_ref(self, show_slug: str):
        safe_slug = _safe_doc_id(show_slug, "show_slug")
        return self._db.collection(SHOWS_COLLECTION).document(safe_slug)

    def _run_tx(self, tx_fn, *args, **kwargs):
        for attempt in range(4):
            try:
                return tx_fn(self._db.transaction(), *args, **kwargs)
            except ValueError as exc:
                if not isinstance(getattr(exc, "__cause__", None), Aborted) or attempt == 3:
                    raise
                time.sleep(0.05 * (2**attempt) + random.uniform(0.01, 0.08))

    def get_episode(
        self,
        canonical_key: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> dict[str, Any] | None:
        ref = self._episode_doc_ref(canonical_key, user_id=user_id, private=private)
        snap = ref.get()
        if not snap.exists:
            return None
        raw = snap.to_dict() or {}
        if not raw:
            return None
        return _normalize_episode_payload(canonical_key, raw, to_iso_utc(utc_now()))

    def upsert_episode(
        self,
        canonical_key: str,
        data: dict[str, Any],
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> dict[str, Any]:
        ref = self._episode_doc_ref(canonical_key, user_id=user_id, private=private)
        now_iso = to_iso_utc(utc_now())
        payload = _normalize_episode_payload(canonical_key, data, now_iso)

        @firestore.transactional
        def _upsert_tx(transaction):
            snap = ref.get(transaction=transaction)
            if snap.exists:
                existing = snap.to_dict() or {}
                if existing.get("created_at"):
                    payload["created_at"] = str(existing["created_at"])
            transaction.set(ref, payload)
            return deepcopy(payload)

        return self._run_tx(_upsert_tx)

    def update_external_metadata(
        self,
        canonical_key: str,
        external_metadata: dict[str, Any],
        updated_at: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> bool:
        ref = self._episode_doc_ref(canonical_key, user_id=user_id, private=private)

        @firestore.transactional
        def _update_tx(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return False
            # Never touch Permanent Layer fields during external metadata refresh
            transaction.set(
                ref,
                {
                    "external_metadata": deepcopy(external_metadata),
                    "updated_at": updated_at,
                },
                merge=True,
            )
            return True

        return bool(self._run_tx(_update_tx))

    def get_show_index(self, show_slug: str) -> dict[str, Any] | None:
        ref = self._show_doc_ref(show_slug)
        snap = ref.get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        if not isinstance(data.get("episodes"), list):
            data["episodes"] = []
        data.setdefault("show_slug", show_slug)
        return data

    def upsert_show_episode_index(
        self,
        show_slug: str,
        *,
        show_id: int | str | None,
        show_title: str,
        episode_entry: dict[str, Any],
    ) -> dict[str, Any]:
        ref = self._show_doc_ref(show_slug)
        now_iso = to_iso_utc(utc_now())

        @firestore.transactional
        def _upsert_show_tx(transaction):
            snap = ref.get(transaction=transaction)
            existing = snap.to_dict() or {} if snap.exists else {}
            existing_eps = existing.get("episodes") if isinstance(existing.get("episodes"), list) else []
            merged_eps = _merge_show_entries(existing_eps, episode_entry)
            payload = {
                "show_slug": show_slug,
                "show_id": show_id if show_id is not None else existing.get("show_id"),
                "show_title": show_title or existing.get("show_title") or show_slug,
                "episodes": merged_eps,
                "updated_at": now_iso,
            }
            transaction.set(ref, payload)
            return deepcopy(payload)

        return self._run_tx(_upsert_show_tx)

    def save_show_index(
        self,
        show_slug: str,
        *,
        show_id: int | str | None,
        show_title: str,
        episodes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ref = self._show_doc_ref(show_slug)
        now_iso = to_iso_utc(utc_now())
        normalized_eps = sorted(
            [_normalize_show_entry(ep) for ep in episodes if isinstance(ep, dict) and ep.get("canonical_key")],
            key=lambda ep: (int(ep["season_number"]), int(ep["episode_number"])),
        )
        payload = {
            "show_slug": show_slug,
            "show_id": show_id,
            "show_title": show_title,
            "episodes": normalized_eps,
            "updated_at": now_iso,
        }
        ref.set(payload)
        return deepcopy(payload)


class InMemoryEpisodeCacheRepository(EpisodeCacheRepository):
    """Thread-safe in-memory repository for local dev fallback and unit tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._episodes: dict[str, dict[str, Any]] = {}
        self._private_episodes: dict[tuple[str, str], dict[str, Any]] = {}
        self._shows: dict[str, dict[str, Any]] = {}

    def get_episode(
        self,
        canonical_key: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> dict[str, Any] | None:
        safe_key = _safe_doc_id(canonical_key, "canonical_key")
        with self._lock:
            if private:
                if not user_id or not str(user_id).strip():
                    raise ValueError("user_id is required for private BYOK episode cache access")
                safe_uid = _safe_doc_id(str(user_id).strip(), "user_id")
                rec = self._private_episodes.get((safe_uid, safe_key))
            else:
                rec = self._episodes.get(safe_key)
            return deepcopy(rec) if rec is not None else None

    def upsert_episode(
        self,
        canonical_key: str,
        data: dict[str, Any],
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> dict[str, Any]:
        safe_key = _safe_doc_id(canonical_key, "canonical_key")
        now_iso = to_iso_utc(utc_now())
        payload = _normalize_episode_payload(safe_key, data, now_iso)
        with self._lock:
            if private:
                if not user_id or not str(user_id).strip():
                    raise ValueError("user_id is required for private BYOK episode cache access")
                safe_uid = _safe_doc_id(str(user_id).strip(), "user_id")
                existing = self._private_episodes.get((safe_uid, safe_key))
                if existing and existing.get("created_at"):
                    payload["created_at"] = str(existing["created_at"])
                self._private_episodes[(safe_uid, safe_key)] = deepcopy(payload)
            else:
                existing = self._episodes.get(safe_key)
                if existing and existing.get("created_at"):
                    payload["created_at"] = str(existing["created_at"])
                self._episodes[safe_key] = deepcopy(payload)
            return deepcopy(payload)

    def update_external_metadata(
        self,
        canonical_key: str,
        external_metadata: dict[str, Any],
        updated_at: str,
        *,
        user_id: str | None = None,
        private: bool = False,
    ) -> bool:
        safe_key = _safe_doc_id(canonical_key, "canonical_key")
        with self._lock:
            if private:
                if not user_id or not str(user_id).strip():
                    raise ValueError("user_id is required for private BYOK episode cache access")
                safe_uid = _safe_doc_id(str(user_id).strip(), "user_id")
                rec = self._private_episodes.get((safe_uid, safe_key))
            else:
                rec = self._episodes.get(safe_key)
            if rec is None:
                return False
            rec["external_metadata"] = deepcopy(external_metadata)
            rec["updated_at"] = updated_at
            return True

    def get_show_index(self, show_slug: str) -> dict[str, Any] | None:
        safe_slug = _safe_doc_id(show_slug, "show_slug")
        with self._lock:
            rec = self._shows.get(safe_slug)
            return deepcopy(rec) if rec is not None else None

    def upsert_show_episode_index(
        self,
        show_slug: str,
        *,
        show_id: int | str | None,
        show_title: str,
        episode_entry: dict[str, Any],
    ) -> dict[str, Any]:
        safe_slug = _safe_doc_id(show_slug, "show_slug")
        now_iso = to_iso_utc(utc_now())
        with self._lock:
            existing = self._shows.get(safe_slug) or {}
            existing_eps = existing.get("episodes") if isinstance(existing.get("episodes"), list) else []
            merged_eps = _merge_show_entries(existing_eps, episode_entry)
            payload = {
                "show_slug": safe_slug,
                "show_id": show_id if show_id is not None else existing.get("show_id"),
                "show_title": show_title or existing.get("show_title") or safe_slug,
                "episodes": merged_eps,
                "updated_at": now_iso,
            }
            self._shows[safe_slug] = deepcopy(payload)
            return deepcopy(payload)

    def save_show_index(
        self,
        show_slug: str,
        *,
        show_id: int | str | None,
        show_title: str,
        episodes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        safe_slug = _safe_doc_id(show_slug, "show_slug")
        now_iso = to_iso_utc(utc_now())
        normalized_eps = sorted(
            [_normalize_show_entry(ep) for ep in episodes if isinstance(ep, dict) and ep.get("canonical_key")],
            key=lambda ep: (int(ep["season_number"]), int(ep["episode_number"])),
        )
        payload = {
            "show_slug": safe_slug,
            "show_id": show_id,
            "show_title": show_title,
            "episodes": normalized_eps,
            "updated_at": now_iso,
        }
        with self._lock:
            self._shows[safe_slug] = deepcopy(payload)
            return deepcopy(payload)


def create_episode_cache_repository(
    *,
    project: str | None = None,
    database: str = "(default)",
    backend: str | None = None,
    firestore_client: Any | None = None,
) -> EpisodeCacheRepository:
    """Create the appropriate EpisodeCacheRepository for the configured environment."""
    selected = (backend or "").strip().lower()
    if selected == "firestore" or firestore_client is not None:
        return FirestoreEpisodeCacheRepository(
            project=project,
            database=database,
            client=firestore_client,
        )
    return InMemoryEpisodeCacheRepository()
