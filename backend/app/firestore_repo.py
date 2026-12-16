"""Firestore-backed watchlist repository."""

import logging
import hashlib
import random
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Optional
import uuid

from google.api_core.exceptions import Aborted  # type: ignore[import-untyped]
from google.cloud import firestore  # type: ignore[import-untyped]

from app.repo_helpers import (
    default_agent_settings,
    default_spoiler_preferences,
    default_sports_preferences,
    format_rated_ago,
    normalize_agent_settings,
    normalize_spoiler_preferences,
)
from app.repository import UNSET, DuplicateItemError, WatchlistRepository
from app.sync_protocol import (
    check_receipt, normalize_rental_price, operation_fingerprint, operation_result, sync_record, sync_records,
    validate_operation, write_values,
)

logger = logging.getLogger(__name__)

COLLECTION = "watchlist"
_CLEAR_BATCH_LIMIT = 450


def _safe_firestore_id(raw_id: str, label: str = "document_id") -> str:
    """Validate that a Firestore document ID cannot traverse collection paths."""
    if (
        not isinstance(raw_id, str)
        or not raw_id
        or len(raw_id) > 512
        or raw_id in {".", ".."}
        or "/" in raw_id
        or "\\" in raw_id
        or "\x00" in raw_id
    ):
        raise ValueError(f"Invalid Firestore {label}")
    return raw_id


def _doc_id(media_type: str, tmdb_id: int) -> str:
    """Build a deterministic document ID like 'movie_12345'."""
    if media_type not in {"movie", "tv"}:
        raise ValueError(f"Invalid media_type: {media_type}")
    if not isinstance(tmdb_id, int) or isinstance(tmdb_id, bool) or tmdb_id <= 0:
        raise ValueError(f"Invalid tmdb_id: {tmdb_id}")
    return f"{media_type}_{tmdb_id}"


class FirestoreWatchlistRepository(WatchlistRepository):
    """Watchlist repository backed by Google Cloud Firestore.

    Uses Application Default Credentials via ``firestore.Client()``.
    Targets the default ``(default)`` database.
    """

    def __init__(self, project: str | None = None) -> None:
        self._db = firestore.Client(project=project)
        self._restoration_lock = threading.Lock()
        self._restoration_cache: OrderedDict[str, float] = OrderedDict()
        self._season_cache_lock = threading.Lock()
        self._season_index_cache: OrderedDict[int, tuple[float, list[dict[str, Any]]]] = OrderedDict()
        self._season_episodes_cache: OrderedDict[tuple[int, int], tuple[float, dict[str, Any] | None]] = OrderedDict()
        logger.info("Firestore watchlist repository initialised (project=%s)", project)

    def _user_doc(self, user_id: str):
        safe_uid = _safe_firestore_id(user_id, "user_id")
        return self._db.collection("users").document(safe_uid)

    def _user_watchlist_col(self, user_id: str):
        return self._user_doc(user_id).collection(COLLECTION)

    def _delete_docs_in_batches(self, docs) -> None:
        batch = self._db.batch()
        count = 0
        for doc in docs:
            batch.delete(doc.reference)
            count += 1
            if count >= _CLEAR_BATCH_LIMIT:
                batch.commit()
                batch = self._db.batch()
                count = 0
        if count > 0:
            batch.commit()

    def _run_tx(self, tx_fn, *args, **kwargs):
        """Run a transactional callable with jittered backoff when contention aborts exhaust SDK retries."""
        for attempt in range(4):
            try:
                return tx_fn(self._db.transaction(), *args, **kwargs)
            except ValueError as exc:
                if not isinstance(getattr(exc, "__cause__", None), Aborted) or attempt == 3:
                    raise
                time.sleep(0.05 * (2**attempt) + random.uniform(0.01, 0.08))

    # -- Repository interface --------------------------------------------------

    def sync_snapshot(self, user_id: str) -> list[dict[str, Any]]:
        user = self._user_doc(user_id)

        @firestore.transactional
        def read(transaction):
            # Passing the same transaction pins both queries to a single snapshot.
            watch = [doc.to_dict() for doc in user.collection("watchlist").stream(transaction=transaction)]
            rated = [doc.to_dict() for doc in user.collection("rated_movies").stream(transaction=transaction)]
            return sync_records(watch, rated)

        return read(self._db.transaction())

    def apply_sync_operation(self, user_id: str, operation: dict[str, Any]) -> dict[str, Any]:
        validate_operation(operation, user_id)
        fingerprint = operation_fingerprint(operation)
        p = operation["payload"]
        media, tmdb = p.get("mediaType", "movie"), p["tmdbId"]
        user = self._user_doc(user_id)
        watch_ref = user.collection("watchlist").document(_doc_id(media, tmdb))
        rated_ref = user.collection("rated_movies").document(_doc_id(media, tmdb))
        receipt_ref = user.collection("sync_receipts").document(
            hashlib.sha256(operation["operationId"].encode()).hexdigest()
        )

        @firestore.transactional
        def apply(transaction):
            receipt = receipt_ref.get(transaction=transaction)
            if receipt.exists:
                return check_receipt(receipt.to_dict(), fingerprint)
            # Firestore requires all reads before any writes.
            watch = watch_ref.get(transaction=transaction).to_dict()
            rated = rated_ref.get(transaction=transaction).to_dict()
            now = self.utc_now_iso()
            result = operation_result(operation, sync_record(media, tmdb, watch, rated, now))
            if not result:
                if operation["operationType"] == "delete":
                    transaction.delete(watch_ref)
                    transaction.delete(rated_ref)
                    revision = "absent"
                else:
                    values = write_values(p, watch, now)
                    transaction.set(watch_ref, values, merge=True)
                    new_rated = None
                    if values["user_rating"]:
                        new_rated = {
                            "user_id": user_id, "media_type": media, "tmdb_id": tmdb,
                            "title": values["title"], "poster_path": values["poster_path"],
                            "release_date": values["release_date"], "rating": values["user_rating"],
                            "rated_at": (rated or {}).get("rated_at") or now, "updated_at": now,
                        }
                        transaction.set(rated_ref, new_rated)
                    else:
                        transaction.delete(rated_ref)
                    revision = sync_record(media, tmdb, values, new_rated)["revision"]
                result = {"applied": {"operationId": operation["operationId"], "revision": revision}}
            transaction.set(receipt_ref, {
                "fingerprint": fingerprint, "result": result, "created_at": now,
            })
            return result

        return self._run_tx(apply)

    def list_items(self, user_id: str) -> list[dict[str, Any]]:
        col = self._user_watchlist_col(user_id)
        docs = (
            col
            .order_by("added_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        res = []
        for doc in docs:
            d = doc.to_dict()
            d.setdefault("is_owned", False)
            d.setdefault("owned_format", None)
            d.setdefault("status", "queue")
            d.setdefault("watch_free_streaming", False)
            d.setdefault("watch_on_sale_buy", False)
            d.setdefault("target_rental_price", None)
            d.setdefault("user_rating", 0)
            res.append(d)
        return res

    def get_item(self, user_id: str, media_type: str, tmdb_id: int) -> dict[str, Any] | None:
        doc_id = _doc_id(media_type, tmdb_id)
        doc_ref = self._user_watchlist_col(user_id).document(doc_id)
        snapshot = doc_ref.get()
        if not snapshot.exists:
            return None
        d = snapshot.to_dict() or {}
        d.setdefault("is_owned", False)
        d.setdefault("owned_format", None)
        d.setdefault("status", "queue")
        d.setdefault("watch_free_streaming", False)
        d.setdefault("watch_on_sale_buy", False)
        d.setdefault("target_rental_price", None)
        d.setdefault("user_rating", 0)
        return d

    def add_item(
        self,
        user_id: str,
        media_type: str,
        tmdb_id: int,
        title: str,
        poster_path: str | None,
        release_date: str | None,
        is_owned: bool = False,
        owned_format: str | None = None,
        status: str = "queue",
        watch_free_streaming: bool = False,
        watch_on_sale_buy: bool = False,
        target_rental_price: float | None = None,
        user_rating: int | None = None,
    ) -> dict[str, Any]:
        doc_id = _doc_id(media_type, tmdb_id)
        user_ref = self._user_doc(user_id)
        watch_ref = user_ref.collection(COLLECTION).document(doc_id)
        rated_ref = user_ref.collection("rated_movies").document(doc_id)

        added_at = self.utc_now_iso()
        explicit_rating = max(0, min(5, int(user_rating))) if user_rating is not None else None
        normalized_target_price = normalize_rental_price(target_rental_price)
        base_data: dict[str, Any] = {
            "media_type": media_type,
            "tmdb_id": tmdb_id,
            "title": title,
            "poster_path": poster_path,
            "release_date": release_date,
            "added_at": added_at,
            "is_owned": is_owned,
            "owned_format": owned_format,
            "status": status,
            "watch_free_streaming": watch_free_streaming,
            "watch_on_sale_buy": watch_on_sale_buy,
            "target_rental_price": normalized_target_price,
        }

        @firestore.transactional
        def _create_in_tx(transaction):
            watch_snap = watch_ref.get(transaction=transaction)
            rated_snap = rated_ref.get(transaction=transaction)
            if watch_snap.exists:
                raise DuplicateItemError(f"Item {media_type}/{tmdb_id} already exists")

            if explicit_rating is None:
                rated_val = (rated_snap.to_dict() or {}).get("rating") if rated_snap.exists else None
                effective_rating = (
                    int(rated_val)
                    if isinstance(rated_val, int) and not isinstance(rated_val, bool) and 1 <= rated_val <= 5
                    else 0
                )
            else:
                effective_rating = explicit_rating

            tx_data = {**base_data, "user_rating": effective_rating}
            transaction.set(watch_ref, tx_data)
            if explicit_rating is not None:
                if explicit_rating > 0:
                    rated_data: dict[str, Any] = {
                        "user_id": user_id,
                        "media_type": media_type,
                        "tmdb_id": tmdb_id,
                        "title": title,
                        "poster_path": poster_path,
                        "release_date": release_date,
                        "rating": explicit_rating,
                        "updated_at": added_at,
                    }
                    if not rated_snap.exists:
                        rated_data["rated_at"] = added_at
                    transaction.set(rated_ref, rated_data, merge=True)
                elif rated_snap.exists:
                    transaction.delete(rated_ref)
            return tx_data

        return self._run_tx(_create_in_tx)

    def update_item(
        self,
        user_id: str,
        media_type: str,
        tmdb_id: int,
        is_owned: bool | None = None,
        owned_format: str | None = None,
        status: str | None = None,
        watch_free_streaming: bool | None = None,
        watch_on_sale_buy: bool | None = None,
        target_rental_price: Any = UNSET,
        user_rating: int | None = None,
    ) -> dict[str, Any] | None:
        doc_id = _doc_id(media_type, tmdb_id)
        user_ref = self._user_doc(user_id)
        watch_ref = user_ref.collection(COLLECTION).document(doc_id)
        rated_ref = user_ref.collection("rated_movies").document(doc_id)

        normalized_rating = max(0, min(5, int(user_rating))) if user_rating is not None else None
        normalized_target_price = (
            UNSET if target_rental_price is UNSET else normalize_rental_price(target_rental_price)
        )
        data: dict[str, Any] = {}
        if is_owned is not None:
            data["is_owned"] = is_owned
            if not is_owned:
                data["owned_format"] = None
            elif owned_format is not None:
                data["owned_format"] = owned_format
        if status is not None:
            data["status"] = status
        if watch_free_streaming is not None:
            data["watch_free_streaming"] = watch_free_streaming
        if watch_on_sale_buy is not None:
            data["watch_on_sale_buy"] = watch_on_sale_buy
        if normalized_target_price is not UNSET:
            data["target_rental_price"] = normalized_target_price
        if normalized_rating is not None:
            data["user_rating"] = normalized_rating

        @firestore.transactional
        def _update_in_tx(transaction):
            snapshot = watch_ref.get(transaction=transaction)
            rated_snap = rated_ref.get(transaction=transaction)
            if not snapshot.exists:
                return None
            existing = dict(snapshot.to_dict() or {})
            tx_data = dict(data)
            if normalized_rating is None and rated_snap.exists:
                rated_val = (rated_snap.to_dict() or {}).get("rating")
                if isinstance(rated_val, int) and not isinstance(rated_val, bool) and 1 <= rated_val <= 5:
                    if int(existing.get("user_rating") or 0) != rated_val:
                        tx_data["user_rating"] = rated_val

            if tx_data:
                transaction.update(watch_ref, tx_data)
            updated = {**existing, **tx_data}
            if normalized_rating is not None:
                if normalized_rating > 0:
                    now = self.utc_now_iso()
                    rated_data: dict[str, Any] = {
                        "user_id": user_id,
                        "media_type": media_type,
                        "tmdb_id": tmdb_id,
                        "title": updated.get("title") or "Untitled",
                        "poster_path": updated.get("poster_path"),
                        "release_date": updated.get("release_date"),
                        "rating": normalized_rating,
                        "updated_at": now,
                    }
                    if not rated_snap.exists:
                        rated_data["rated_at"] = now
                    transaction.set(rated_ref, rated_data, merge=True)
                elif rated_snap.exists:
                    transaction.delete(rated_ref)
            return updated

        updated = self._run_tx(_update_in_tx)
        if updated is None:
            return None
        if "is_owned" in updated:
            updated["is_owned"] = bool(updated["is_owned"])
        updated.setdefault("status", "queue")
        updated.setdefault("watch_free_streaming", False)
        updated.setdefault("watch_on_sale_buy", False)
        updated.setdefault("target_rental_price", None)
        updated.setdefault("user_rating", 0)
        return updated


    def update_item_cache(
        self,
        user_id: str,
        media_type: str,
        tmdb_id: int,
        details_cached: dict[str, Any],
    ) -> None:
        doc_id = _doc_id(media_type, tmdb_id)
        col = self._user_watchlist_col(user_id)
        doc_ref = col.document(doc_id)
        last_updated = self.utc_now_iso()

        @firestore.transactional
        def _update_in_tx(transaction, ref):
            snap = ref.get(transaction=transaction)
            if snap.exists:
                transaction.update(ref, {
                    "details_cached": details_cached,
                    "last_updated": last_updated,
                })

        _update_in_tx(self._db.transaction(), doc_ref)


    def remove_item(self, user_id: str, media_type: str, tmdb_id: int) -> bool:
        doc_id = _doc_id(media_type, tmdb_id)
        user_ref = self._user_doc(user_id)
        watch_ref = user_ref.collection(COLLECTION).document(doc_id)
        rated_ref = user_ref.collection("rated_movies").document(doc_id)

        @firestore.transactional
        def _remove_in_tx(transaction):
            watch_snap = watch_ref.get(transaction=transaction)
            rated_snap = rated_ref.get(transaction=transaction)
            if not watch_snap.exists and not rated_snap.exists:
                return False
            if watch_snap.exists:
                transaction.delete(watch_ref)
            if rated_snap.exists:
                transaction.delete(rated_ref)
            return True

        return self._run_tx(_remove_in_tx)

    def clear_all(self, user_id: str) -> None:
        user_ref = self._user_doc(user_id)
        batch = self._db.batch()
        ops_in_batch = 0
        for subcol in (COLLECTION, "rated_movies", "sync_receipts"):
            for doc in user_ref.collection(subcol).stream():
                batch.delete(doc.reference)
                ops_in_batch += 1
                if ops_in_batch >= _CLEAR_BATCH_LIMIT:
                    batch.commit()
                    batch = self._db.batch()
                    ops_in_batch = 0
        if ops_in_batch > 0:
            batch.commit()

    # -- Admin & Auth Methods -------------------------------------------------

    def get_admin_user(self, username: str) -> dict[str, Any] | None:
        username_normalized = (username or "").strip().lower()
        if not username_normalized:
            return None
        safe_username = _safe_firestore_id(username_normalized, "username")
        doc_ref = self._db.collection("admin_users").document(safe_username)
        snapshot = doc_ref.get()
        if snapshot.exists:
            res = snapshot.to_dict()
            if res is not None:
                res["username"] = safe_username
                return res
        return None

    def create_admin_user(self, username: str, password_hash: str, salt: str) -> None:
        username_normalized = (username or "").strip().lower()
        if not username_normalized or not password_hash:
            raise ValueError("Admin username and password_hash must not be empty")
        safe_username = _safe_firestore_id(username_normalized, "username")
        doc_ref = self._db.collection("admin_users").document(safe_username)
        doc_ref.set({
            "password_hash": password_hash,
            "salt": salt
        })

    def list_admin_users(self) -> list[str]:
        docs = self._db.collection("admin_users").stream()
        return [doc.id for doc in docs]

    def delete_admin_user(self, username: str) -> bool:
        username_normalized = _safe_firestore_id((username or "").strip().lower(), "username")
        doc_ref = self._db.collection("admin_users").document(username_normalized)
        if not doc_ref.get().exists:
            return False
        doc_ref.delete()
        # Clean up any active sessions for this admin user
        sessions = self._db.collection("admin_sessions").where("username", "==", username_normalized).stream()
        self._delete_docs_in_batches(sessions)
        return True

    def create_admin_session(self, session_id: str, username: str, expires_at: str) -> None:
        username_normalized = (username or "").strip().lower()
        safe_session_id = _safe_firestore_id(session_id, "admin_session_id")
        created_at = self.utc_now_iso()
        doc_ref = self._db.collection("admin_sessions").document(safe_session_id)
        doc_ref.set({
            "username": username_normalized,
            "created_at": created_at,
            "expires_at": expires_at
        })

    def get_admin_session(self, session_id: str) -> dict[str, Any] | None:
        safe_session_id = _safe_firestore_id(session_id, "admin_session_id")
        doc_ref = self._db.collection("admin_sessions").document(safe_session_id)
        snapshot = doc_ref.get()
        if snapshot.exists:
            res = snapshot.to_dict()
            if res is not None:
                res["session_id"] = safe_session_id
                return res
        return None

    def delete_admin_session(self, session_id: str) -> None:
        safe_session_id = _safe_firestore_id(session_id, "admin_session_id")
        doc_ref = self._db.collection("admin_sessions").document(safe_session_id)
        doc_ref.delete()

    def delete_admin_sessions_for_user(self, username: str) -> None:
        username_normalized = (username or "").strip().lower()
        if not username_normalized:
            return
        sessions = self._db.collection("admin_sessions").where("username", "==", username_normalized).stream()
        self._delete_docs_in_batches(sessions)

    def get_user_approval(self, email: str) -> dict[str, Any] | None:
        safe_email = _safe_firestore_id(email, "email")
        doc_ref = self._db.collection("user_approvals").document(safe_email)
        snapshot = doc_ref.get()
        if snapshot.exists:
            res = snapshot.to_dict()
            if res is not None:
                res["email"] = safe_email
                return res
        return None

    def create_user_approval(self, email: str, status: str, requested_at: str) -> None:
        safe_email = _safe_firestore_id(email, "email")
        doc_ref = self._db.collection("user_approvals").document(safe_email)

        @firestore.transactional
        def _create_if_absent(transaction, ref):
            if not ref.get(transaction=transaction).exists:
                transaction.set(ref, {
                    "status": status,
                    "requested_at": requested_at,
                    "decided_at": None,
                    "decided_by": None,
                })

        _create_if_absent(self._db.transaction(), doc_ref)

    def update_user_approval(self, email: str, status: str, decided_at: str, decided_by: str) -> None:
        safe_email = _safe_firestore_id(email, "email")
        doc_ref = self._db.collection("user_approvals").document(safe_email)
        doc_ref.update({
            "status": status,
            "decided_at": decided_at,
            "decided_by": decided_by
        })

    def list_user_approvals(self) -> list[dict[str, Any]]:
        docs = (
            self._db.collection("user_approvals")
            .order_by("requested_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        res = []
        for doc in docs:
            d = doc.to_dict()
            if d is not None:
                d["email"] = doc.id
                res.append(d)
        return res

    def log_login_attempt(
        self,
        email: str,
        status: str,
        reason: str,
        ip_address: str,
        user_agent: str,
        timestamp: str,
    ) -> None:
        col = self._db.collection("login_logs")
        col.add({
            "email": email,
            "timestamp": timestamp,
            "status": status,
            "reason": reason,
            "ip_address": ip_address,
            "user_agent": user_agent
        })

    def list_login_logs(
        self,
        limit: int = 100,
        email: Optional[str] = None,
        status: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        ref: Any = self._db.collection("login_logs")
        if email:
            ref = ref.where("email", "==", email.strip().lower())
        if status:
            ref = ref.where("status", "==", status.strip().lower())
        if reason:
            ref = ref.where("reason", "==", reason.strip().lower())
        docs = (
            ref.order_by("timestamp", direction=firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        res = []
        for doc in docs:
            d = doc.to_dict()
            if d is not None:
                d["id"] = doc.id
                res.append(d)
        return res

    def should_deduplicate_session_restoration(
        self,
        email: str,
        user_agent: str,
        ip_address: str,
        window_seconds: int = 1800,
    ) -> bool:
        try:
            key_raw = f"{email.strip().lower()}:{user_agent.strip()}:{ip_address.strip()}"
            cache_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()
            now = time.time()

            if not hasattr(self, "_restoration_lock"):
                self._restoration_lock = threading.Lock()
            with self._restoration_lock:
                if not hasattr(self, "_restoration_cache") or not isinstance(self._restoration_cache, OrderedDict):
                    self._restoration_cache = OrderedDict()

                last_time = self._restoration_cache.get(cache_key)
                if last_time is not None and (now - last_time) < window_seconds:
                    self._restoration_cache.move_to_end(cache_key)
                    return True

                self._restoration_cache[cache_key] = now
                self._restoration_cache.move_to_end(cache_key)
                while len(self._restoration_cache) > 1024:
                    self._restoration_cache.popitem(last=False)
                return False
        except Exception as e:
            logger.error("Error evaluating session restoration deduplication: %s", e)
            return False

    def get_agent_settings(self, user_id: str) -> dict[str, Any]:
        doc_ref = self._user_doc(user_id).collection("agent").document("settings")
        doc = doc_ref.get()
        if not doc.exists:
            return default_agent_settings(user_id, self.utc_now_iso())
        d = doc.to_dict() or {}
        return normalize_agent_settings(
            user_id,
            d,
            d.get("updated_at") or self.utc_now_iso(),
        )

    def save_agent_settings(self, user_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        doc_ref = self._user_doc(user_id).collection("agent").document("settings")
        data = normalize_agent_settings(user_id, settings, self.utc_now_iso())
        doc_ref.set(data, merge=True)
        return data

    def update_agent_last_login(self, user_id: str, timestamp: str) -> None:
        doc_ref = self._user_doc(user_id).collection("agent").document("settings")
        doc_ref.set({"updated_at": timestamp}, merge=True)

    def list_chat_messages(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        col = self._user_doc(user_id).collection("agent_conversations")
        docs = (
            col
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        res = []
        for doc in docs:
            d = doc.to_dict()
            if d is not None:
                d["id"] = doc.id
                d.setdefault("actions", [])
                res.append(d)
        res.reverse()
        return res

    def add_chat_message(
        self,
        user_id: str,
        role: str,
        content: str,
        actions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        col = self._user_doc(user_id).collection("agent_conversations")
        now = self.utc_now_iso()
        data = {
            "user_id": user_id,
            "role": role,
            "content": content,
            "actions": actions or [],
            "created_at": now,
        }
        _, doc_ref = col.add(data)
        data["id"] = doc_ref.id
        return data

    def clear_chat_messages(self, user_id: str) -> None:
        col = self._user_doc(user_id).collection("agent_conversations")
        self._delete_docs_in_batches(col.stream())

    def add_query_memory(
        self,
        user_id: str,
        query_text: str,
        tmdb_id: int | None = None,
        media_type: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        item_title = title or query_text
        doc_id = hashlib.sha256(item_title.strip().lower().encode("utf-8")).hexdigest()[:32]
        col = self._user_doc(user_id).collection("agent_query_memories")
        now = self.utc_now_iso()
        data = {
            "user_id": user_id,
            "query_text": query_text,
            "title": item_title,
            "media_type": media_type,
            "tmdb_id": tmdb_id,
            "asked_at": now,
        }
        col.document(doc_id).set(data, merge=True)
        data["id"] = doc_id
        return data

    def list_query_memories(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        col = self._user_doc(user_id).collection("agent_query_memories")
        docs = col.order_by("asked_at", direction=firestore.Query.DESCENDING).limit(limit).stream()
        res = []
        for doc in docs:
            d = doc.to_dict()
            if d:
                d["id"] = doc.id
                res.append(d)
        return res

    def remove_query_memory(self, user_id: str, memory_id: Any) -> bool:
        safe_memory_id = _safe_firestore_id(str(memory_id), "memory_id")
        col = self._user_doc(user_id).collection("agent_query_memories")
        doc_ref = col.document(safe_memory_id)
        doc = doc_ref.get()
        if doc.exists:
            doc_ref.delete()
            return True
        return False

    def record_briefing_presentations(self, user_id: str, items: list[dict[str, Any]]) -> None:
        col = self._user_doc(user_id).collection("briefing_presentations")
        now = self.utc_now_iso()
        for item in items:
            item_key = item.get("item_key") or item.get("story_cluster_id") or f"item_{item.get('title_id', 'gen')}"
            safe_doc_id = hashlib.sha256(str(item_key).encode("utf-8")).hexdigest()[:32]
            doc_ref = col.document(safe_doc_id)
            base_data = {
                "user_id": user_id,
                "item_key": item_key,
                "story_cluster_id": str(item.get("story_cluster_id") or item_key),
                "news_item_id": str(item.get("news_item_id") or item_key),
                "related_title_id": str(item.get("title_id") or ""),
                "news_category": str(item.get("category") or item.get("type", "unknown")),
                "item_type": item.get("type") or item.get("category", "unknown"),
                "title_id": str(item.get("title_id") or ""),
                "source_id": str(item.get("source") or item.get("source_id") or ""),
                "content_fingerprint": str(item.get("content_fingerprint") or ""),
                "last_updated_at": now,
                "last_material_change_at": str(item.get("last_material_change_at") or now),
                "last_presented_at": now,
                "importance": int(item.get("importance_score") or item.get("urgency", 3)),
                "importance_score": int(item.get("importance_score") or item.get("urgency", 3)),
                "acknowledged": False,
                "dismissed": False,
            }

            @firestore.transactional
            def _record_in_tx(transaction, ref, base=base_data):
                existing = ref.get(transaction=transaction)
                payload = dict(base)
                if existing.exists:
                    prev = existing.to_dict() or {}
                    payload["first_discovered_at"] = prev.get("first_discovered_at", now)
                    payload["first_presented_at"] = prev.get("first_presented_at", now)
                    payload["presentation_count"] = int(prev.get("presentation_count", 1)) + 1
                else:
                    payload["first_discovered_at"] = now
                    payload["first_presented_at"] = now
                    payload["presentation_count"] = 1
                transaction.set(ref, payload, merge=True)

            _record_in_tx(self._db.transaction(), doc_ref)

    def get_presented_briefing_keys(self, user_id: str) -> dict[str, dict[str, Any]]:
        col = self._user_doc(user_id).collection("briefing_presentations")
        docs = col.stream()
        res = {}
        for d in docs:
            dict_val = d.to_dict()
            if dict_val:
                res[dict_val.get("item_key") or d.id] = dict_val
        return res

    def get_user_briefing_state(self, user_id: str) -> dict[str, Any]:
        doc_ref = self._user_doc(user_id).collection("agent").document("settings")
        doc = doc_ref.get()
        if not doc.exists:
            return {"previous_login_at": None, "previous_briefing_presented_at": None}
        d = doc.to_dict() or {}
        return {
            "previous_login_at": d.get("previous_login_at"),
            "previous_briefing_presented_at": d.get("previous_briefing_presented_at"),
        }

    def update_user_briefing_state(
        self,
        user_id: str,
        login_at: str | None = None,
        briefing_presented_at: str | None = None,
    ) -> None:
        doc_ref = self._user_doc(user_id).collection("agent").document("settings")
        now = self.utc_now_iso()
        data: dict[str, Any] = {"updated_at": now}
        if login_at is not None:
            data["previous_login_at"] = login_at
        if briefing_presented_at is not None:
            data["previous_briefing_presented_at"] = briefing_presented_at
        doc_ref.set(data, merge=True)

    def get_agent_session(self, user_id: str, session_id: str) -> dict[str, Any] | None:
        safe_session_id = _safe_firestore_id(session_id, "session_id")
        doc = self._user_doc(user_id).collection("agent_sessions").document(safe_session_id).get()
        if doc.exists:
            d = doc.to_dict()
            if d and "briefing_data" in d:
                return d["briefing_data"]
        return None

    def save_agent_session(self, user_id: str, session_id: str, briefing_data: dict[str, Any]) -> dict[str, Any]:
        safe_session_id = _safe_firestore_id(session_id, "session_id")
        now = self.utc_now_iso()
        doc_ref = self._user_doc(user_id).collection("agent_sessions").document(safe_session_id)
        doc_ref.set({
            "user_id": user_id,
            "session_id": safe_session_id,
            "briefing_data": briefing_data,
            "created_at": now,
        }, merge=True)
        return briefing_data

    def get_daily_greeting(self, user_id: str, date_str: str) -> dict[str, Any] | None:
        safe_date = _safe_firestore_id(date_str, "date_str")
        doc = self._user_doc(user_id).collection("daily_greetings").document(safe_date).get()
        if doc.exists:
            d = doc.to_dict()
            if d:
                if "briefing_data" in d:
                    b_data = d["briefing_data"]
                    if isinstance(b_data, dict):
                        return b_data
                return d
        return None

    def claim_daily_greeting_generation(
        self, user_id: str, date_str: str, lease_seconds: int = 30, force_refresh: bool = False
    ) -> tuple[bool, dict[str, Any] | None]:
        from datetime import datetime, timezone, timedelta
        safe_date = _safe_firestore_id(date_str, "date_str")
        doc_ref = self._user_doc(user_id).collection("daily_greetings").document(safe_date)

        try:
            @firestore.transactional
            def _in_transaction(transaction, ref):
                snapshot = ref.get(transaction=transaction)
                now_dt = datetime.now(timezone.utc)
                now_iso = now_dt.isoformat()
                lease_exp = (now_dt + timedelta(seconds=lease_seconds)).isoformat()

                if snapshot.exists and not force_refresh:
                    d = snapshot.to_dict() or {}
                    b_data = d.get("briefing_data", d)
                    status = b_data.get("status", d.get("status", "completed"))
                    exp_str = b_data.get("lease_expires_at", d.get("lease_expires_at"))

                    if status == "completed":
                        return False, b_data

                    if status == "generating" and exp_str:
                        try:
                            exp_dt = datetime.fromisoformat(exp_str)
                            if exp_dt.tzinfo is None:
                                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                            if exp_dt > now_dt:
                                return False, b_data
                        except Exception:
                            pass

                lease_token = uuid.uuid4().hex
                claiming_record = {
                    "user_id": user_id,
                    "date_str": safe_date,
                    "status": "generating",
                    "lease_token": lease_token,
                    "lease_expires_at": lease_exp,
                    "created_at": now_iso,
                }
                transaction.set(ref, {"user_id": user_id, "date_str": safe_date, "briefing_data": claiming_record, "created_at": now_iso}, merge=True)
                return True, None

            transaction = self._db.transaction()
            return _in_transaction(transaction, doc_ref)
        except Exception as e:
            logger.warning(f"Firestore claim_daily_greeting_generation error: {e}")
            return False, None

    def save_daily_greeting(
        self,
        user_id: str,
        date_str: str,
        briefing_data: dict[str, Any],
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        now = self.utc_now_iso()
        briefing_data.setdefault("status", "completed")
        safe_date = _safe_firestore_id(date_str, "date_str")
        doc_ref = self._user_doc(user_id).collection("daily_greetings").document(safe_date)
        @firestore.transactional
        def _save_in_tx(transaction, ref):
            if lease_token is not None:
                snap = ref.get(transaction=transaction)
                if snap.exists:
                    d = snap.to_dict() or {}
                    b_data = d.get("briefing_data", d)
                    existing_token = b_data.get("lease_token") if isinstance(b_data, dict) else None
                    if existing_token and existing_token != lease_token:
                        logger.warning("Skipping stale Firestore daily_greeting save due to lease token mismatch")
                        return b_data
            transaction.set(ref, {
                "user_id": user_id,
                "date_str": safe_date,
                "briefing_data": briefing_data,
                "created_at": now,
            }, merge=True)
            return briefing_data

        return _save_in_tx(self._db.transaction(), doc_ref)

    def list_rated_movies(self, user_id: str) -> list[dict[str, Any]]:
        user_ref = self._user_doc(user_id)
        try:
            col = user_ref.collection("rated_movies")
            try:
                docs = list(col.order_by("updated_at", direction=firestore.Query.DESCENDING).stream())
            except Exception as order_err:
                logger.warning("Firestore order_by updated_at query failed (%s), falling back to unordered stream", order_err)
                docs = list(col.stream())
                docs.sort(
                    key=lambda d: (d.to_dict() or {}).get("updated_at", "") or (d.to_dict() or {}).get("rated_at", ""),
                    reverse=True,
                )

            res = []
            now = datetime.now(timezone.utc)
            from app.models import poster_url
            for doc in docs:
                d = doc.to_dict()
                if d:
                    d["id"] = doc.id
                    p_path = d.get("poster_path")
                    d["poster_url"] = poster_url(p_path) if p_path else None
                    d["rated_ago"] = format_rated_ago(d.get("updated_at") or d.get("rated_at"), now=now)
                    res.append(d)
            return res
        except Exception as e:
            logger.error("Error listing rated movies in Firestore: %s", e, exc_info=True)
            raise

    def get_rated_movie(self, user_id: str, media_type: str, tmdb_id: int) -> dict[str, Any] | None:
        doc_id = _doc_id(media_type, tmdb_id)
        doc = self._user_doc(user_id).collection("rated_movies").document(doc_id).get()
        if not doc.exists:
            return None
        d = doc.to_dict()
        if not d:
            return None
        d["id"] = doc.id
        p_path = d.get("poster_path")
        if p_path:
            from app.models import poster_url
            d["poster_url"] = poster_url(p_path)
        else:
            d["poster_url"] = None
        d["rated_ago"] = format_rated_ago(d.get("updated_at") or d.get("rated_at"), now=datetime.now(timezone.utc))
        return d

    def rate_movie(
        self,
        user_id: str,
        media_type: str,
        tmdb_id: int,
        title: str,
        poster_path: str | None,
        release_date: str | None,
        rating: int,
    ) -> dict[str, Any]:
        doc_id = _doc_id(media_type, tmdb_id)
        user_ref = self._user_doc(user_id)
        doc_ref = user_ref.collection("rated_movies").document(doc_id)
        watch_ref = user_ref.collection("watchlist").document(doc_id)
        now = self.utc_now_iso()
        rating = max(1, min(5, int(rating)))

        @firestore.transactional
        def _rate_in_tx(transaction):
            # Acquire locks in canonical order (watchlist -> rated_movies) to prevent AB-BA deadlocks
            watch_snap = watch_ref.get(transaction=transaction)
            existing = doc_ref.get(transaction=transaction)
            prev = existing.to_dict() if existing.exists else {}
            data = {
                "user_id": user_id,
                "media_type": media_type,
                "tmdb_id": tmdb_id,
                "title": title,
                "poster_path": poster_path if poster_path is not None else (prev or {}).get("poster_path"),
                "release_date": release_date if release_date is not None else (prev or {}).get("release_date"),
                "rating": rating,
                "updated_at": now,
            }
            if not existing.exists:
                data["rated_at"] = now
            transaction.set(doc_ref, data, merge=True)
            if watch_snap.exists:
                transaction.update(watch_ref, {"user_rating": rating})
            return data

        data = self._run_tx(_rate_in_tx)

        from app.models import poster_url
        data["id"] = doc_id
        data["rated_ago"] = "just now"
        if data.get("poster_path"):
            data["poster_url"] = poster_url(data["poster_path"])
        return data

    def delete_rated_movie(
        self,
        user_id: str,
        media_type: str,
        tmdb_id: int,
        *,
        remove_unowned_watched: bool = True,
    ) -> bool:
        doc_id = _doc_id(media_type, tmdb_id)
        user_ref = self._user_doc(user_id)
        doc_ref = user_ref.collection("rated_movies").document(doc_id)
        watch_ref = user_ref.collection("watchlist").document(doc_id)

        @firestore.transactional
        def _delete_in_tx(transaction):
            # Acquire locks in canonical order (watchlist -> rated_movies) to prevent AB-BA deadlocks
            watch_snap = watch_ref.get(transaction=transaction)
            doc = doc_ref.get(transaction=transaction)
            deleted_rated = False
            if doc.exists:
                transaction.delete(doc_ref)
                deleted_rated = True

            modified_watch = False
            if watch_snap.exists:
                w_data = watch_snap.to_dict() or {}
                if remove_unowned_watched and not bool(w_data.get("is_owned")) and (w_data.get("status") == "watched" or not w_data.get("status")):
                    transaction.delete(watch_ref)
                else:
                    transaction.update(watch_ref, {"user_rating": 0})
                modified_watch = True

            return deleted_rated or modified_watch

        return self._run_tx(_delete_in_tx)

    def reconcile_ratings(self, user_id: str, dry_run: bool = True) -> dict[str, Any]:
        """Non-destructively inspect or repair rating drift between watchlist and rated_movies."""
        user_ref = self._user_doc(user_id)
        watch_col = user_ref.collection(COLLECTION)
        rated_col = user_ref.collection("rated_movies")
        now = self.utc_now_iso()

        @firestore.transactional
        def _reconcile_tx(transaction):
            watch_docs = [doc.to_dict() or {} for doc in watch_col.stream(transaction=transaction)]
            rated_docs = [doc.to_dict() or {} for doc in rated_col.stream(transaction=transaction)]

            watch_map = {
                (d.get("media_type"), d.get("tmdb_id")): d
                for d in watch_docs
                if d.get("media_type") in {"movie", "tv"} and isinstance(d.get("tmdb_id"), int)
            }
            rated_map = {
                (d.get("media_type"), d.get("tmdb_id")): d
                for d in rated_docs
                if d.get("media_type") in {"movie", "tv"} and isinstance(d.get("tmdb_id"), int)
            }

            watchlist_updated = 0
            rated_backfilled = 0
            details: list[dict[str, Any]] = []

            for key, r_data in rated_map.items():
                media_type, tmdb_id = key
                r_val = int(r_data.get("rating") or 0)
                w_data = watch_map.get(key)
                if w_data is not None and 1 <= r_val <= 5:
                    w_val = int(w_data.get("user_rating") or 0)
                    if w_val != r_val:
                        watchlist_updated += 1
                        details.append({
                            "action": "update_watchlist_user_rating",
                            "media_type": media_type,
                            "tmdb_id": tmdb_id,
                            "from": w_val,
                            "to": r_val,
                        })
                        if not dry_run:
                            transaction.update(
                                watch_col.document(_doc_id(media_type, tmdb_id)),
                                {"user_rating": r_val},
                            )

            for key, w_data in watch_map.items():
                media_type, tmdb_id = key
                w_val = int(w_data.get("user_rating") or 0)
                if key not in rated_map and 1 <= w_val <= 5:
                    rated_backfilled += 1
                    details.append({
                        "action": "backfill_rated_movies",
                        "media_type": media_type,
                        "tmdb_id": tmdb_id,
                        "rating": w_val,
                    })
                    if not dry_run:
                        ts = w_data.get("added_at") or now
                        transaction.set(
                            rated_col.document(_doc_id(media_type, tmdb_id)),
                            {
                                "user_id": user_id,
                                "media_type": media_type,
                                "tmdb_id": tmdb_id,
                                "title": w_data.get("title") or "Untitled",
                                "poster_path": w_data.get("poster_path"),
                                "release_date": w_data.get("release_date"),
                                "rating": w_val,
                                "rated_at": ts,
                                "updated_at": now,
                            },
                            merge=True,
                        )

            return {
                "user_id": user_id,
                "dry_run": dry_run,
                "watchlist_updated": watchlist_updated,
                "rated_backfilled": rated_backfilled,
                "details": details,
            }

        return _reconcile_tx(self._db.transaction())

    def add_decision_log(self, log_dict: dict[str, Any]) -> dict[str, Any]:
        from app.decision_models import scrub_secrets
        clean_dict = scrub_secrets(log_dict)
        log_id = _safe_firestore_id(str(clean_dict.get("log_id") or f"log_{int(time.time()*1000)}"), "log_id")
        try:
            doc_ref = self._db.collection("agent_decision_logs").document(log_id)
            data = dict(clean_dict)
            data["log_id"] = log_id
            if "event_type" not in data:
                data["event_type"] = "startup_briefing_candidate_decision"
            if "gemini_called" not in data:
                data["gemini_called"] = False
            doc_ref.set(data, merge=True)
        except Exception as e:
            logger.warning(f"Failed to save Firestore decision log '{log_dict.get('log_id')}': {e}")
        return clean_dict

    def _format_decision_log_doc(self, data: dict[str, Any]) -> dict[str, Any]:
        t_ver = data.get("telemetry_version")
        if t_ver != 2 or data.get("event_type") == "startup_briefing_decision":
            data["is_legacy"] = True
            summary = data.get("selection_summary", "")
            if "Legacy Candidate Decision — Gemini Call Unverified" not in summary:
                data["selection_summary"] = f"Legacy Candidate Decision — Gemini Call Unverified: {summary}".strip(": ")
        else:
            data["is_legacy"] = False
        return data

    def list_decision_logs(
        self,
        limit: int = 50,
        offset: int = 0,
        user_id: str | None = None,
        candidate_type: str | None = None,
        required_only: bool | None = None,
        fallback_only: bool | None = None,
        model: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        col = self._db.collection("agent_decision_logs")
        try:
            query: Any = col.order_by("timestamp", direction=firestore.Query.DESCENDING)
            if user_id:
                query = query.where("user_id", "==", user_id)
            if fallback_only:
                query = query.where("fallback_used", "==", True)
            has_client_filters = any([candidate_type, required_only is not None, model, start_date, end_date])
            if has_client_filters:
                query_limit = min(max(limit + offset, 500), 2000)
            else:
                query_limit = min(max(limit + offset, 1), 2000)
            docs = list(query.limit(query_limit).stream())
        except Exception as query_err:
            logger.warning("Firestore composite query on agent_decision_logs failed (%s), falling back to client-side filter", query_err)
            docs = list(col.order_by("timestamp", direction=firestore.Query.DESCENDING).limit(500).stream())

        filtered = []
        for d in docs:
            raw = d.to_dict() or {}
            if user_id and raw.get("user_id") != user_id:
                continue
            if fallback_only and not raw.get("fallback_used"):
                continue
            data = self._format_decision_log_doc(raw)
            if start_date and data.get("timestamp", "") < start_date:
                continue
            if end_date and data.get("timestamp", "") > end_date:
                continue
            if model and data.get("model_requested") != model and data.get("model_used") != model:
                continue
            if candidate_type:
                cands = (
                    (data.get("selected_candidates") or [])
                    + (data.get("optional_candidates") or [])
                    + (data.get("required_candidates") or [])
                )
                if not any(candidate_type in str(c) for c in cands):
                    continue
            filtered.append(data)

        total = len(filtered)
        paginated = filtered[offset : offset + limit]
        return {"total": total, "logs": paginated, "limit": limit, "offset": offset}

    def get_decision_log(self, log_id: str) -> dict[str, Any] | None:
        try:
            safe_log_id = _safe_firestore_id(log_id, "log_id")
        except ValueError:
            return None
        doc = self._db.collection("agent_decision_logs").document(safe_log_id).get()
        if doc.exists:
            return self._format_decision_log_doc(doc.to_dict())
        return None

    def get_active_decision_config(self) -> dict[str, Any]:
        try:
            docs = list(
                self._db.collection("agent_decision_configs")
                .order_by("version", direction=firestore.Query.DESCENDING)
                .limit(1)
                .stream()
            )
            if docs:
                d = docs[0].to_dict()
                if d:
                    return d
        except Exception as e:
            logger.warning("Failed to fetch active decision config from Firestore: %s", e)
        from app.decision_models import DEFAULT_DECISION_CONFIG
        return DEFAULT_DECISION_CONFIG.to_dict()

    def save_decision_config(self, config_dict: dict[str, Any], updated_by: str, change_note: str) -> dict[str, Any]:
        col = self._db.collection("agent_decision_configs")

        @firestore.transactional
        def _save_tx(transaction):
            try:
                docs = list(col.order_by("version", direction=firestore.Query.DESCENDING).limit(1).stream(transaction=transaction))
                max_ver = (docs[0].to_dict() or {}).get("version", 0) if docs else 0
            except Exception:
                max_ver = 0
            new_ver = int(max_ver or 0) + 1
            saved = dict(config_dict)
            saved["version"] = new_ver
            saved["updated_at"] = self.utc_now_iso()
            saved["updated_by"] = updated_by
            saved["change_note"] = change_note
            transaction.set(col.document(f"v_{new_ver}"), saved)
            return saved

        return _save_tx(self._db.transaction())

    def get_active_prompt_version(self) -> dict[str, Any]:
        try:
            docs = list(
                self._db.collection("agent_prompt_versions")
                .order_by("version", direction=firestore.Query.DESCENDING)
                .limit(1)
                .stream()
            )
            if docs:
                d = docs[0].to_dict()
                if d:
                    return d
        except Exception as e:
            logger.warning("Failed to fetch active prompt version from Firestore: %s", e)
        from app.decision_models import DEFAULT_PROMPT_VERSION
        return DEFAULT_PROMPT_VERSION.to_dict()

    def list_prompt_versions(self) -> list[dict[str, Any]]:
        results = []
        try:
            docs = (
                self._db.collection("agent_prompt_versions")
                .order_by("version", direction=firestore.Query.DESCENDING)
                .stream()
            )
            for doc in docs:
                d = doc.to_dict()
                if d:
                    results.append(d)
        except Exception as e:
            logger.warning("Failed to list prompt versions from Firestore: %s", e)
        if not results:
            from app.decision_models import DEFAULT_PROMPT_VERSION
            results = [DEFAULT_PROMPT_VERSION.to_dict()]
        return results

    def save_prompt_version(self, prompt_dict: dict[str, Any], updated_by: str, change_note: str) -> dict[str, Any]:
        col = self._db.collection("agent_prompt_versions")

        @firestore.transactional
        def _save_tx(transaction):
            try:
                docs = list(col.order_by("version", direction=firestore.Query.DESCENDING).limit(1).stream(transaction=transaction))
                max_ver = (docs[0].to_dict() or {}).get("version", 0) if docs else 0
            except Exception:
                max_ver = 0
            new_ver = int(max_ver or 0) + 1
            saved = dict(prompt_dict)
            saved["version"] = new_ver
            saved["updated_at"] = self.utc_now_iso()
            saved["updated_by"] = updated_by
            saved["change_note"] = change_note
            transaction.set(col.document(f"v_{new_ver}"), saved)
            return saved

        return _save_tx(self._db.transaction())

    def is_trivia_presented(self, user_id: str, fact_id: str) -> bool:
        safe_id = hashlib.sha256(fact_id.encode("utf-8")).hexdigest()
        doc = (
            self._user_doc(user_id)
            .collection("trivia_presentation_history")
            .document(safe_id)
            .get()
        )
        return doc.exists

    def record_trivia_presentation(self, user_id: str, fact_id: str) -> None:
        safe_id = hashlib.sha256(fact_id.encode("utf-8")).hexdigest()
        now = self.utc_now_iso()
        (
            self._user_doc(user_id)
            .collection("trivia_presentation_history")
            .document(safe_id)
            .set({"user_id": user_id, "fact_id": fact_id, "presented_at": now}, merge=True)
        )

    def get_news_presentation(self, user_id: str, story_cluster_id: str) -> dict[str, Any] | None:
        safe_id = hashlib.sha256(story_cluster_id.encode("utf-8")).hexdigest()
        doc = (
            self._user_doc(user_id)
            .collection("news_presentation_history")
            .document(safe_id)
            .get()
        )
        if doc.exists:
            return doc.to_dict()
        return None

    def record_news_presentation(self, user_id: str, story_cluster_id: str, content_fingerprint: str) -> None:
        safe_id = hashlib.sha256(story_cluster_id.encode("utf-8")).hexdigest()
        now = self.utc_now_iso()
        (
            self._user_doc(user_id)
            .collection("news_presentation_history")
            .document(safe_id)
            .set(
                {
                    "user_id": user_id,
                    "story_cluster_id": story_cluster_id,
                    "content_fingerprint": content_fingerprint,
                    "presented_at": now,
                },
                merge=True,
            )
        )

    def list_verified_trivia(self, title: str | None = None, tmdb_id: int | None = None) -> list[dict[str, Any]]:
        col = self._db.collection("trivia_facts")
        try:
            if tmdb_id:
                docs = col.where("tmdb_id", "==", tmdb_id).stream()
                return [d.to_dict() for d in docs if d.to_dict()]
            docs = col.limit(50).stream()
            items = [d.to_dict() for d in docs if d.to_dict()]
            if title:
                t_low = title.lower()
                items = [i for i in items if t_low in str(i.get("title", "")).lower()]
            return items
        except Exception as e:
            logger.warning("Failed to list verified trivia from Firestore: %s", e)
            return []

    def add_verified_trivia(self, fact_dict: dict[str, Any]) -> dict[str, Any]:
        now = self.utc_now_iso()
        fact_text_digest = hashlib.sha256(str(fact_dict.get("fact_text") or "").encode("utf-8")).hexdigest()[:16]
        fact_id = fact_dict.get("fact_id") or f"trivia:{fact_dict.get('tmdb_id', 'gen')}:{fact_text_digest}"
        safe_id = hashlib.sha256(fact_id.encode("utf-8")).hexdigest()
        data = {
            "fact_id": fact_id,
            "title": fact_dict["title"],
            "tmdb_id": fact_dict.get("tmdb_id"),
            "media_type": fact_dict.get("media_type", "movie"),
            "fact_text": fact_dict["fact_text"],
            "source": fact_dict.get("source", "verified_archive"),
            "created_at": now,
        }
        self._db.collection("trivia_facts").document(safe_id).set(data, merge=True)
        res = dict(fact_dict)
        res["fact_id"] = fact_id
        return res

    def list_major_news(self) -> list[dict[str, Any]]:
        col = self._db.collection("entertainment_news")
        try:
            docs = col.where("is_major", "==", True).limit(20).stream()
            items = [d.to_dict() for d in docs if d.to_dict()]
            items.sort(key=lambda x: str(x.get("published_at", "")), reverse=True)
            return items[:20]
        except Exception as e:
            logger.warning("Failed to list major news from Firestore: %s", e)
            return []

    def add_major_news(self, news_dict: dict[str, Any]) -> dict[str, Any]:
        now = self.utc_now_iso()
        title_digest = hashlib.sha256(str(news_dict.get("title") or "").encode("utf-8")).hexdigest()[:16]
        story_id = news_dict.get("story_id") or f"news:{news_dict.get('story_cluster_id', 'c')}:{title_digest}"
        safe_id = hashlib.sha256(story_id.encode("utf-8")).hexdigest()
        data = {
            "story_id": story_id,
            "story_cluster_id": news_dict["story_cluster_id"],
            "title": news_dict["title"],
            "summary": news_dict["summary"],
            "source": news_dict.get("source", "verified_media"),
            "news_category": news_dict.get("news_category", "official_announcement"),
            "is_major": bool(news_dict.get("is_major", True)),
            "is_rumor": bool(news_dict.get("is_rumor", False)),
            "published_at": news_dict.get("published_at", now),
            "content_fingerprint": news_dict.get("content_fingerprint", news_dict["title"]),
        }
        self._db.collection("entertainment_news").document(safe_id).set(data, merge=True)
        res = dict(news_dict)
        res["story_id"] = story_id
        return res

    def get_sports_preferences(self, user_id: str) -> dict[str, Any]:
        doc = (
            self._user_doc(user_id)
            .collection("settings")
            .document("sports")
            .get()
        )
        if not doc.exists:
            return default_sports_preferences(user_id)
        data = doc.to_dict() or {}
        return {
            "user_id": user_id,
            "streaming_services": data.get("streaming_services") or [],
            "tracked_teams": data.get("tracked_teams") or [],
            "show_in_queue": bool(data.get("show_in_queue", True)),
            "setup_completed": bool(data.get("setup_completed", False)),
            "updated_at": data.get("updated_at"),
        }

    def save_sports_preferences(self, user_id: str, prefs: dict[str, Any]) -> dict[str, Any]:
        doc_ref = (
            self._user_doc(user_id)
            .collection("settings")
            .document("sports")
        )

        @firestore.transactional
        def _save_tx(transaction, ref):
            snap = ref.get(transaction=transaction)
            existing = snap.to_dict() or {} if snap.exists else {}
            now = self.utc_now_iso()
            updated = {
                "user_id": user_id,
                "streaming_services": prefs.get("streaming_services", existing.get("streaming_services") or []),
                "tracked_teams": prefs.get("tracked_teams", existing.get("tracked_teams") or []),
                "show_in_queue": bool(prefs.get("show_in_queue", existing.get("show_in_queue", True))),
                "setup_completed": bool(prefs.get("setup_completed", True)),
                "updated_at": now,
            }
            transaction.set(ref, updated, merge=True)
            return updated

        return _save_tx(self._db.transaction(), doc_ref)

    _SEASON_CACHE_TTL_SECONDS = 300.0
    _MAX_SEASON_CACHE_ENTRIES = 512

    def _get_cached_season_index(self, tmdb_id: int) -> list[dict[str, Any]] | None:
        now = time.monotonic()
        with self._season_cache_lock:
            entry = self._season_index_cache.get(tmdb_id)
            if entry is None:
                return None
            exp, val = entry
            if now >= exp:
                self._season_index_cache.pop(tmdb_id, None)
                return None
            self._season_index_cache.move_to_end(tmdb_id)
            return list(val)

    def _set_cached_season_index(self, tmdb_id: int, seasons: list[dict[str, Any]]) -> None:
        with self._season_cache_lock:
            self._season_index_cache[tmdb_id] = (time.monotonic() + self._SEASON_CACHE_TTL_SECONDS, list(seasons))
            self._season_index_cache.move_to_end(tmdb_id)
            while len(self._season_index_cache) > self._MAX_SEASON_CACHE_ENTRIES:
                self._season_index_cache.popitem(last=False)

    def _get_cached_season_episodes(self, key: tuple[int, int]) -> tuple[bool, dict[str, Any] | None]:
        now = time.monotonic()
        with self._season_cache_lock:
            entry = self._season_episodes_cache.get(key)
            if entry is None:
                return False, None
            exp, val = entry
            if now >= exp:
                self._season_episodes_cache.pop(key, None)
                return False, None
            self._season_episodes_cache.move_to_end(key)
            return True, val

    def _set_cached_season_episodes(self, key: tuple[int, int], val: dict[str, Any] | None) -> None:
        with self._season_cache_lock:
            self._season_episodes_cache[key] = (time.monotonic() + self._SEASON_CACHE_TTL_SECONDS, val)
            self._season_episodes_cache.move_to_end(key)
            while len(self._season_episodes_cache) > self._MAX_SEASON_CACHE_ENTRIES:
                self._season_episodes_cache.popitem(last=False)

    def list_tv_seasons(self, tmdb_id: int) -> list[dict[str, Any]]:
        cached = self._get_cached_season_index(int(tmdb_id))
        if cached is not None:
            return cached
        doc = self._db.collection("tv_seasons_index").document(str(tmdb_id)).get()
        if not doc.exists:
            return []
        data = doc.to_dict() or {}
        seasons = data.get("seasons")
        res = list(seasons) if isinstance(seasons, list) else []
        if res:
            self._set_cached_season_index(int(tmdb_id), res)
        return res

    def list_tv_seasons_batch(self, tmdb_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
        unique_ids = sorted({int(tid) for tid in tmdb_ids if tid})
        out: dict[int, list[dict[str, Any]]] = {}
        missing: list[int] = []
        for tid in unique_ids:
            cached = self._get_cached_season_index(tid)
            if cached is not None:
                out[tid] = cached
            else:
                missing.append(tid)
        if missing:
            col = self._db.collection("tv_seasons_index")
            refs = [col.document(str(tid)) for tid in missing]
            docs = self._db.get_all(refs) if hasattr(self._db, "get_all") else (ref.get() for ref in refs)
            for doc in docs:
                try:
                    tid = int(doc.id)
                except (TypeError, ValueError):
                    continue
                if doc.exists:
                    data = doc.to_dict() or {}
                    seasons = data.get("seasons")
                    res = list(seasons) if isinstance(seasons, list) else []
                    if res:
                        self._set_cached_season_index(tid, res)
                    out[tid] = res
                else:
                    out[tid] = []
            for tid in missing:
                out.setdefault(tid, [])
        return out

    def save_tv_seasons_summary(self, tmdb_id: int, seasons: list[dict[str, Any]]) -> None:
        now = self.utc_now_iso()
        self._db.collection("tv_seasons_index").document(str(tmdb_id)).set(
            {
                "tmdb_id": tmdb_id,
                "seasons": seasons,
                "updated_at": now,
            },
            merge=True,
        )
        self._set_cached_season_index(int(tmdb_id), list(seasons))

    def get_tv_season(self, tmdb_id: int, season_number: int) -> dict[str, Any] | None:
        key = (int(tmdb_id), int(season_number))
        hit, cached = self._get_cached_season_episodes(key)
        if hit:
            return cached
        doc = (
            self._db.collection("tv_seasons_cache")
            .document(f"{tmdb_id}_s{season_number}")
            .get()
        )
        if not doc.exists:
            return None
        data = doc.to_dict() or {}
        if not isinstance(data.get("episodes"), list):
            return None
        self._set_cached_season_episodes(key, data)
        return data

    def get_tv_seasons_batch(self, keys: list[tuple[int, int]]) -> dict[tuple[int, int], dict[str, Any]]:
        unique_keys = sorted({(int(tid), int(s_num)) for tid, s_num in keys})
        out: dict[tuple[int, int], dict[str, Any]] = {}
        missing: list[tuple[int, int]] = []
        for key in unique_keys:
            hit, cached = self._get_cached_season_episodes(key)
            if hit:
                if cached is not None:
                    out[key] = cached
            else:
                missing.append(key)
        if missing:
            col = self._db.collection("tv_seasons_cache")
            refs = [col.document(f"{tid}_s{s_num}") for tid, s_num in missing]
            docs = self._db.get_all(refs) if hasattr(self._db, "get_all") else (ref.get() for ref in refs)
            seen_missing: set[tuple[int, int]] = set()
            for doc, pair in zip(docs, missing):
                seen_missing.add(pair)
                if not doc.exists:
                    continue
                data = doc.to_dict() or {}
                if not isinstance(data.get("episodes"), list):
                    continue
                try:
                    d_pair = (int(data.get("tmdb_id") or pair[0]), int(data.get("season_number") if data.get("season_number") is not None else pair[1]))
                except (TypeError, ValueError):
                    d_pair = pair
                self._set_cached_season_episodes(d_pair, data)
                out[d_pair] = data
        return out

    def save_tv_season_episodes(self, tmdb_id: int, season_number: int, season_data: dict[str, Any]) -> None:
        now = self.utc_now_iso()
        payload = {
            **season_data,
            "tmdb_id": tmdb_id,
            "season_number": season_number,
            "updated_at": now,
        }
        self._db.collection("tv_seasons_cache").document(f"{tmdb_id}_s{season_number}").set(payload)
        self._set_cached_season_episodes((int(tmdb_id), int(season_number)), payload)

    def get_tv_episode_detail(self, tmdb_id: int, season_number: int, episode_number: int) -> dict[str, Any] | None:
        doc = (
            self._db.collection("tv_episodes_cache")
            .document(f"{tmdb_id}_s{season_number}_e{episode_number}")
            .get()
        )
        if not doc.exists:
            return None
        data = doc.to_dict() or None
        if not data:
            return None
        data.setdefault("easter_eggs", [])
        data.setdefault("funny_lines", [])
        data.setdefault("future_references", [])
        data.setdefault("contradictions", [])
        data.setdefault("production_notes", "")
        data.setdefault("enrichment_version", 1)
        data.setdefault("cast", [])
        data.setdefault("guest_stars", [])
        return data

    def save_tv_episode_detail(
        self,
        tmdb_id: int,
        season_number: int,
        episode_number: int,
        detail: dict[str, Any],
    ) -> None:
        now = self.utc_now_iso()
        payload = {
            **detail,
            "tmdb_id": tmdb_id,
            "season_number": season_number,
            "episode_number": episode_number,
            "updated_at": now,
        }
        self._db.collection("tv_episodes_cache").document(
            f"{tmdb_id}_s{season_number}_e{episode_number}"
        ).set(payload)

    def get_spoiler_preferences(self, user_id: str) -> dict[str, Any]:
        doc = (
            self._user_doc(user_id)
            .collection("settings")
            .document("spoiler_protection")
            .get()
        )
        if not doc.exists:
            return default_spoiler_preferences(user_id)
        data = doc.to_dict() or {}
        return normalize_spoiler_preferences(user_id, data, updated_at=data.get("updated_at"))

    def save_spoiler_preferences(self, user_id: str, prefs: dict[str, Any]) -> dict[str, Any]:
        doc_ref = (
            self._user_doc(user_id)
            .collection("settings")
            .document("spoiler_protection")
        )

        @firestore.transactional
        def _save_tx(transaction, ref):
            snap = ref.get(transaction=transaction)
            existing = snap.to_dict() or {} if snap.exists else {}
            merged = normalize_spoiler_preferences(user_id, existing, updated_at=existing.get("updated_at"))
            for key in (
                "enabled",
                "hide_unwatched_images",
                "hide_unwatched_titles",
                "hide_future_summaries",
                "hide_future_season_artwork",
                "hide_future_cast",
                "protect_ai_content",
            ):
                if key in prefs and prefs[key] is not None:
                    merged[key] = bool(prefs[key])
            now = self.utc_now_iso()
            normalized = normalize_spoiler_preferences(user_id, merged, updated_at=now)
            transaction.set(ref, normalized, merge=True)
            return normalized

        return self._run_tx(_save_tx, doc_ref)

    @staticmethod
    def _episode_doc_key(season_number: int, episode_number: int) -> str:
        return f"s{int(season_number)}e{int(episode_number)}"

    @staticmethod
    def _normalize_series_doc(user_id: str, tmdb_id: int, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "tmdb_id": int(data.get("tmdb_id") or tmdb_id),
            "tracking_initialized": bool(data.get("tracking_initialized", False)),
            "on_hold": bool(data.get("on_hold", False)),
            "spoiler_override": str(data.get("spoiler_override") or "default"),
            "rewatch_count": int(data.get("rewatch_count") or 0),
            "current_rewatch_number": int(data.get("current_rewatch_number") or 0),
            "rewatch_started_at": data.get("rewatch_started_at"),
            "last_caught_up_at": data.get("last_caught_up_at"),
            "last_known_released_count": int(data.get("last_known_released_count") or 0),
            "series_title": data.get("series_title"),
            "revision": int(data.get("revision") or 1),
            "updated_at": data.get("updated_at"),
        }

    def get_tv_series_progress(self, user_id: str, tmdb_id: int) -> dict[str, Any] | None:
        doc = (
            self._user_doc(user_id)
            .collection("tv_series_progress")
            .document(str(int(tmdb_id)))
            .get()
        )
        if not doc.exists:
            return None
        data = doc.to_dict() or {}
        return self._normalize_series_doc(user_id, tmdb_id, data)

    @staticmethod
    def _parse_episodes_map(user_id: str, tmdb_id: int, raw_episodes: Any) -> dict[tuple[int, int], dict[str, Any]]:
        if not isinstance(raw_episodes, dict):
            return {}
        out: dict[tuple[int, int], dict[str, Any]] = {}
        for ep in raw_episodes.values():
            if not isinstance(ep, dict):
                continue
            try:
                s_num = int(ep.get("season_number") or 0)
                e_num = int(ep.get("episode_number") or 0)
            except (TypeError, ValueError):
                continue
            if s_num < 0 or e_num <= 0:
                continue
            out[(s_num, e_num)] = {
                "user_id": user_id,
                "tmdb_id": int(tmdb_id),
                "season_number": s_num,
                "episode_number": e_num,
                "status": str(ep.get("status") or "unwatched"),
                "first_watched_at": ep.get("first_watched_at"),
                "last_watched_at": ep.get("last_watched_at"),
                "watch_count": int(ep.get("watch_count") or 0),
                "rewatch_watched_run": int(
                    ep.get("rewatch_watched_run") if ep.get("rewatch_watched_run") is not None else -1
                ),
                "updated_at": ep.get("updated_at"),
            }
        return out

    def list_tv_series_progress(self, user_id: str, include_episodes: bool = False) -> list[dict[str, Any]]:
        docs = (
            self._user_doc(user_id)
            .collection("tv_series_progress")
            .stream()
        )
        results = []
        for doc in docs:
            data = doc.to_dict() or {}
            try:
                tid = int(data.get("tmdb_id") or doc.id)
            except (TypeError, ValueError):
                continue
            normalized = self._normalize_series_doc(user_id, tid, data)
            if include_episodes:
                normalized["episodes"] = self._parse_episodes_map(user_id, tid, data.get("episodes"))
            results.append(normalized)
        results.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
        return results

    def get_tv_episode_progress_map(self, user_id: str, tmdb_id: int) -> dict[tuple[int, int], dict[str, Any]]:
        doc = (
            self._user_doc(user_id)
            .collection("tv_series_progress")
            .document(str(int(tmdb_id)))
            .get()
        )
        if not doc.exists:
            return {}
        data = doc.to_dict() or {}
        return self._parse_episodes_map(user_id, tmdb_id, data.get("episodes"))

    def save_tv_series_progress_atomic(
        self,
        user_id: str,
        tmdb_id: int,
        series_state: dict[str, Any],
        episode_updates: list[dict[str, Any]],
        replace_episodes: bool = False,
    ) -> dict[str, Any]:
        doc_ref = (
            self._user_doc(user_id)
            .collection("tv_series_progress")
            .document(str(int(tmdb_id)))
        )

        @firestore.transactional
        def _save_tx(transaction, ref):
            snap = ref.get(transaction=transaction)
            existing = snap.to_dict() or {} if snap.exists else {}
            now = self.utc_now_iso()
            next_revision = int(existing.get("revision") or 0) + 1
            raw_episodes = existing.get("episodes")
            episodes = {} if replace_episodes or not isinstance(raw_episodes, dict) else dict(raw_episodes)
            for ep in episode_updates:
                s_num = int(ep["season_number"])
                e_num = int(ep["episode_number"])
                key = self._episode_doc_key(s_num, e_num)
                prev_ep = episodes.get(key)
                if not isinstance(prev_ep, dict):
                    prev_ep = {}
                episodes[key] = {
                    "season_number": s_num,
                    "episode_number": e_num,
                    "status": str(ep.get("status") or "unwatched"),
                    "first_watched_at": prev_ep.get("first_watched_at") or ep.get("first_watched_at"),
                    "last_watched_at": ep.get("last_watched_at"),
                    "watch_count": int(ep.get("watch_count") or 0),
                    "rewatch_watched_run": int(
                        ep.get("rewatch_watched_run") if ep.get("rewatch_watched_run") is not None else -1
                    ),
                    "updated_at": ep.get("updated_at") or now,
                }
            payload = {
                "user_id": user_id,
                "tmdb_id": int(tmdb_id),
                "tracking_initialized": bool(
                    series_state.get("tracking_initialized", existing.get("tracking_initialized", False))
                ),
                "on_hold": bool(series_state.get("on_hold", existing.get("on_hold", False))),
                "spoiler_override": str(
                    series_state.get("spoiler_override", existing.get("spoiler_override", "default")) or "default"
                ),
                "rewatch_count": int(series_state.get("rewatch_count", existing.get("rewatch_count", 0)) or 0),
                "current_rewatch_number": int(
                    series_state.get("current_rewatch_number", existing.get("current_rewatch_number", 0)) or 0
                ),
                "rewatch_started_at": series_state.get("rewatch_started_at", existing.get("rewatch_started_at")),
                "last_caught_up_at": series_state.get("last_caught_up_at", existing.get("last_caught_up_at")),
                "last_known_released_count": int(
                    series_state.get(
                        "last_known_released_count", existing.get("last_known_released_count", 0)
                    )
                    or 0
                ),
                "series_title": series_state.get("series_title") or existing.get("series_title"),
                "revision": next_revision,
                "updated_at": now,
                "episodes": episodes,
            }
            transaction.set(ref, payload)
            return self._normalize_series_doc(user_id, tmdb_id, payload)

        return self._run_tx(_save_tx, doc_ref)

    def get_tv_progress_receipt(self, user_id: str, idempotency_key: str) -> dict[str, Any] | None:
        key_hash = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        doc = (
            self._user_doc(user_id)
            .collection("tv_progress_receipts")
            .document(key_hash)
            .get()
        )
        if not doc.exists:
            return None
        data = doc.to_dict() or {}
        resp = data.get("response_data")
        return resp if isinstance(resp, dict) else None

    def save_tv_progress_receipt(self, user_id: str, idempotency_key: str, response_data: dict[str, Any]) -> None:
        key_hash = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        self._user_doc(user_id).collection("tv_progress_receipts").document(key_hash).set(
            {
                "idempotency_key": idempotency_key,
                "response_data": response_data,
                "created_at": self.utc_now_iso(),
            }
        )

    def get_sports_schedule_cache(self, cache_key: str) -> dict[str, Any] | None:
        safe_key = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:32]
        doc = self._db.collection("system_cache").document(f"sports_schedule_{safe_key}").get()
        if not doc.exists:
            return None
        data = doc.to_dict() or {}
        if not isinstance(data.get("games"), list):
            return None
        return data

    def save_sports_schedule_cache(self, cache_key: str, payload: dict[str, Any]) -> None:
        safe_key = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:32]
        self._db.collection("system_cache").document(f"sports_schedule_{safe_key}").set(
            {
                **payload,
                "cache_key": cache_key,
                "updated_at": self.utc_now_iso(),
            }
        )
