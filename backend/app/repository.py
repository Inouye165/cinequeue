"""Abstract watchlist repository interface.

Defines the contract that all watchlist storage backends must implement.
"""

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Optional


class DuplicateItemError(Exception):
    """Raised when attempting to add an item that already exists."""
    pass


# Sentinel distinguishing an omitted optional update parameter from an explicit None (clear).
UNSET: Any = object()


class WatchlistRepository(ABC):
    """Abstract base class for watchlist storage backends.

    Dual-store rating invariant:
    - Standalone ratings in ``rated_movies`` without a ``watchlist`` record are valid.
    - Whenever a title exists in both ``watchlist`` and ``rated_movies``,
      ``watchlist.user_rating`` must equal ``rated_movies.rating`` (1..5).
    - Whenever a title exists in ``watchlist`` with no ``rated_movies`` record,
      ``watchlist.user_rating`` must be ``0``.
    - Passing ``user_rating=None`` (omitted) preserves any existing rating across both stores;
      passing ``user_rating=0`` explicitly clears the rating from both stores.
    """

    @abstractmethod
    def sync_snapshot(self, user_id: str) -> list[dict[str, Any]]:
        """Read a consistent protocol-v2 watchlist/rating union without writes."""
        ...

    @abstractmethod
    def apply_sync_operation(self, user_id: str, operation: dict[str, Any]) -> dict[str, Any]:
        """Atomically compare revisions, mutate both stores and persist a receipt."""
        ...

    @abstractmethod
    def list_items(self, user_id: str) -> list[dict[str, Any]]:
        """Return all watchlist items ordered by added_at descending."""
        ...

    @abstractmethod
    def get_item(self, user_id: str, media_type: str, tmdb_id: int) -> dict[str, Any] | None:
        """Return a single watchlist item if present, or None."""
        ...

    @abstractmethod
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
        """Add an item to the watchlist.

        If ``user_rating`` is ``None``, any pre-existing standalone rating in
        ``rated_movies`` is preserved and synchronized onto the new watchlist item.

        Raises:
            DuplicateItemError: If the item already exists.
        """
        ...

    @abstractmethod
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
        """Update an item's owned status, format, status, watch alert preferences, or target rental price.

        Returns:
            The updated item dictionary, or None if not found.
        """
        ...

    @abstractmethod
    def update_item_cache(
        self,
        user_id: str,
        media_type: str,
        tmdb_id: int,
        details_cached: dict[str, Any],
    ) -> None:
        """Update the cached details and last_updated timestamp for a watchlist item."""
        ...


    @abstractmethod
    def remove_item(self, user_id: str, media_type: str, tmdb_id: int) -> bool:
        """Remove an item from the watchlist.

        Returns:
            True if the item was found and removed, False if it did not exist.
        """
        ...

    @abstractmethod
    def clear_all(self, user_id: str) -> None:
        """Clear watchlist, rated_movies, and sync_receipts strictly for ``user_id``.

        Contract:
        - Removes all ``watchlist``, ``rated_movies``, and ``sync_receipts`` entries owned by ``user_id``.
        - Preserves all other users' records and all unrelated preferences/metadata
          (agent settings, chat history, query memory, sports preferences, admin/auth records).
        - Propagates storage errors cleanly; safe to retry idempotently.
        - Intended for internal/test workspace resets rather than public HTTP deletion.
        """
        ...

    @staticmethod
    def utc_now_iso() -> str:
        """Return the current UTC time as an ISO 8601 string."""
        return datetime.now(timezone.utc).isoformat()

    @abstractmethod
    def get_admin_user(self, username: str) -> dict[str, Any] | None:
        """Retrieve admin user by username."""
        ...

    @abstractmethod
    def create_admin_user(self, username: str, password_hash: str, salt: str) -> None:
        """Create a new admin user."""
        ...

    @abstractmethod
    def list_admin_users(self) -> list[str]:
        """List all admin usernames."""
        ...

    @abstractmethod
    def delete_admin_user(self, username: str) -> bool:
        """Delete/revoke an admin user."""
        ...

    @abstractmethod
    def create_admin_session(self, session_id: str, username: str, expires_at: str) -> None:
        """Store an admin session."""
        ...

    @abstractmethod
    def get_admin_session(self, session_id: str) -> dict[str, Any] | None:
        """Retrieve an admin session by session ID."""
        ...

    @abstractmethod
    def delete_admin_session(self, session_id: str) -> None:
        """Delete/invalidate an admin session."""
        ...

    @abstractmethod
    def delete_admin_sessions_for_user(self, username: str) -> None:
        """Delete all active admin sessions belonging to username."""
        ...

    @abstractmethod
    def get_user_approval(self, email: str) -> dict[str, Any] | None:
        """Retrieve approval status for a user email."""
        ...

    @abstractmethod
    def create_user_approval(self, email: str, status: str, requested_at: str) -> None:
        """Create a user approval request or pre-invite."""
        ...

    @abstractmethod
    def update_user_approval(self, email: str, status: str, decided_at: str, decided_by: str) -> None:
        """Approve or deny/revoke a user access request."""
        ...

    @abstractmethod
    def list_user_approvals(self) -> list[dict[str, Any]]:
        """List all user approvals and access requests."""
        ...

    @abstractmethod
    def log_login_attempt(
        self,
        email: str,
        status: str,
        reason: str,
        ip_address: str,
        user_agent: str,
        timestamp: str,
    ) -> None:
        """Audit log login attempts."""
        ...

    @abstractmethod
    def list_login_logs(
        self,
        limit: int = 100,
        email: Optional[str] = None,
        status: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """List recent login attempts."""
        ...

    @abstractmethod
    def should_deduplicate_session_restoration(
        self,
        email: str,
        user_agent: str,
        ip_address: str,
        window_seconds: int = 1800,
    ) -> bool:
        """Check if a successful session restoration event should be suppressed for audit logging."""
        ...

    @abstractmethod
    def get_agent_settings(self, user_id: str) -> dict[str, Any]:
        """Get AI agent personality and feature settings for user."""
        ...

    @abstractmethod
    def save_agent_settings(self, user_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        """Save or update AI agent settings for user."""
        ...

    @abstractmethod
    def update_agent_last_login(self, user_id: str, timestamp: str) -> None:
        """Update last login/briefing evaluation timestamp for user."""
        ...

    @abstractmethod
    def list_chat_messages(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """List conversation history for AI agent."""
        ...

    @abstractmethod
    def add_chat_message(
        self,
        user_id: str,
        role: str,
        content: str,
        actions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Store a chat message in history."""
        ...

    @abstractmethod
    def clear_chat_messages(self, user_id: str) -> None:
        """Clear user conversation history with AI agent."""
        ...

    @abstractmethod
    def add_query_memory(
        self,
        user_id: str,
        query_text: str,
        tmdb_id: int | None = None,
        media_type: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Record or update user interest/query memory in a movie or TV show."""
        ...

    @abstractmethod
    def list_query_memories(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """List remembered user query topics for persistent monitoring."""
        ...

    @abstractmethod
    def remove_query_memory(self, user_id: str, memory_id: Any) -> bool:
        """Remove a query memory record."""
        ...

    @abstractmethod
    def record_briefing_presentations(self, user_id: str, items: list[dict[str, Any]]) -> None:
        """Record or update presented briefing items for novelty tracking."""
        ...

    @abstractmethod
    def get_presented_briefing_keys(self, user_id: str) -> dict[str, dict[str, Any]]:
        """Retrieve mapping of item_key to presentation metadata for a user."""
        ...

    @abstractmethod
    def get_agent_session(self, user_id: str, session_id: str) -> dict[str, Any] | None:
        """Get agent briefing session record."""
        ...

    @abstractmethod
    def save_agent_session(self, user_id: str, session_id: str, briefing_data: dict[str, Any]) -> dict[str, Any]:
        """Save or cache briefing output for a session ID."""
        ...

    @abstractmethod
    def get_daily_greeting(self, user_id: str, date_str: str) -> dict[str, Any] | None:
        """Get cached daily greeting/briefing for a specific date (YYYY-MM-DD)."""
        ...

    @abstractmethod
    def save_daily_greeting(
        self,
        user_id: str,
        date_str: str,
        briefing_data: dict[str, Any],
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        """Save or cache daily briefing output for a specific date (YYYY-MM-DD)."""
        ...

    @abstractmethod
    def claim_daily_greeting_generation(
        self, user_id: str, date_str: str, lease_seconds: int = 30, force_refresh: bool = False
    ) -> tuple[bool, dict[str, Any] | None]:
        """Atomically claim generation ownership for a stable daily key.
        Returns tuple of (acquired_boolean, existing_record_dict_if_any).
        """
        ...

    @abstractmethod
    def get_user_briefing_state(self, user_id: str) -> dict[str, Any]:
        """Get previous_login_at and previous_briefing_presented_at reference timestamps."""
        ...

    @abstractmethod
    def update_user_briefing_state(
        self,
        user_id: str,
        login_at: str | None = None,
        briefing_presented_at: str | None = None,
    ) -> None:
        """Update login or presented briefing reference timestamps for user."""
        ...

    @abstractmethod
    def list_rated_movies(self, user_id: str) -> list[dict[str, Any]]:
        """Return all movies rated by user ordered by update timestamp descending."""
        ...

    @abstractmethod
    def get_rated_movie(self, user_id: str, media_type: str, tmdb_id: int) -> dict[str, Any] | None:
        """Return a single rated movie record for a user if present."""
        ...

    @abstractmethod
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
        """Save or update user rating for a movie/tv item (1-5 stars) and record timestamp."""
        ...

    @abstractmethod
    def delete_rated_movie(self, user_id: str, media_type: str, tmdb_id: int) -> bool:
        """Remove user rating for a movie/tv item."""
        ...

    @abstractmethod
    def reconcile_ratings(self, user_id: str, dry_run: bool = True) -> dict[str, Any]:
        """Non-destructively inspect or repair rating drift between watchlist and rated_movies."""
        ...

    @abstractmethod
    def add_decision_log(self, log_dict: dict[str, Any]) -> dict[str, Any]:
        """Add or store an AI decision or telemetry log record."""
        ...

    @abstractmethod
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
        """List decision and telemetry log records with filtering."""
        ...

    @abstractmethod
    def get_decision_log(self, log_id: str) -> dict[str, Any] | None:
        """Get a specific decision or telemetry log record by ID."""
        ...

    @abstractmethod
    def get_active_decision_config(self) -> dict[str, Any]:
        """Return the active AI decision configuration."""
        ...

    @abstractmethod
    def save_decision_config(self, config_dict: dict[str, Any], updated_by: str, change_note: str) -> dict[str, Any]:
        """Save a new version of the AI decision configuration."""
        ...

    @abstractmethod
    def get_active_prompt_version(self) -> dict[str, Any]:
        """Return the active AI prompt version."""
        ...

    @abstractmethod
    def list_prompt_versions(self) -> list[dict[str, Any]]:
        """List all AI prompt versions."""
        ...

    @abstractmethod
    def save_prompt_version(self, prompt_dict: dict[str, Any], updated_by: str, change_note: str) -> dict[str, Any]:
        """Save a new AI prompt version."""
        ...

    @abstractmethod
    def is_trivia_presented(self, user_id: str, fact_id: str) -> bool:
        """Return True if the trivia fact was already presented to the user."""
        ...

    @abstractmethod
    def record_trivia_presentation(self, user_id: str, fact_id: str) -> None:
        """Record that a trivia fact was presented to the user."""
        ...

    @abstractmethod
    def get_news_presentation(self, user_id: str, story_cluster_id: str) -> dict[str, Any] | None:
        """Get news presentation record for a user and story cluster."""
        ...

    @abstractmethod
    def record_news_presentation(self, user_id: str, story_cluster_id: str, content_fingerprint: str) -> None:
        """Record that a news story cluster was presented to the user."""
        ...

    @abstractmethod
    def list_verified_trivia(self, title: str | None = None, tmdb_id: int | None = None) -> list[dict[str, Any]]:
        """List verified trivia facts."""
        ...

    @abstractmethod
    def add_verified_trivia(self, fact_dict: dict[str, Any]) -> dict[str, Any]:
        """Add or update a verified trivia fact."""
        ...

    @abstractmethod
    def list_major_news(self) -> list[dict[str, Any]]:
        """List major entertainment news stories."""
        ...

    @abstractmethod
    def add_major_news(self, news_dict: dict[str, Any]) -> dict[str, Any]:
        """Add or update a major entertainment news story."""
        ...

    @abstractmethod
    def get_sports_preferences(self, user_id: str) -> dict[str, Any]:
        """Get user's sports streaming services, tracked teams, and queue display preferences."""
        ...

    @abstractmethod
    def save_sports_preferences(self, user_id: str, prefs: dict[str, Any]) -> dict[str, Any]:
        """Save or update user's sports streaming services, tracked teams, and queue preferences."""
        ...

    @abstractmethod
    def list_tv_seasons(self, tmdb_id: int) -> list[dict[str, Any]]:
        """List cached TV season summaries for a show."""
        ...

    @abstractmethod
    def save_tv_seasons_summary(self, tmdb_id: int, seasons: list[dict[str, Any]]) -> None:
        """Persist TV season summaries for a show without clearing cached episode lists."""
        ...

    @abstractmethod
    def get_tv_season(self, tmdb_id: int, season_number: int) -> dict[str, Any] | None:
        """Return cached season metadata and episodes list, or None if episodes are not cached."""
        ...

    @abstractmethod
    def save_tv_season_episodes(self, tmdb_id: int, season_number: int, season_data: dict[str, Any]) -> None:
        """Persist full episode list for a TV season."""
        ...

    @abstractmethod
    def get_tv_episode_detail(self, tmdb_id: int, season_number: int, episode_number: int) -> dict[str, Any] | None:
        """Return cached full detail (summary, easter eggs, expanded description, cast, guest stars) for an episode."""
        ...

    @abstractmethod
    def save_tv_episode_detail(
        self,
        tmdb_id: int,
        season_number: int,
        episode_number: int,
        detail: dict[str, Any],
    ) -> None:
        """Persist full detail for a TV episode."""
        ...

    @abstractmethod
    def get_spoiler_preferences(self, user_id: str) -> dict[str, Any]:
        """Get user's global spoiler protection preferences (defaults to all enabled)."""
        ...

    @abstractmethod
    def save_spoiler_preferences(self, user_id: str, prefs: dict[str, Any]) -> dict[str, Any]:
        """Persist user's global spoiler protection preferences."""
        ...

    @abstractmethod
    def get_tv_series_progress(self, user_id: str, tmdb_id: int) -> dict[str, Any] | None:
        """Get user's TV series progress record, or None if never tracked."""
        ...

    @abstractmethod
    def list_tv_series_progress(self, user_id: str, include_episodes: bool = False) -> list[dict[str, Any]]:
        """List all TV series progress records for a user."""
        ...

    def list_tv_seasons_batch(self, tmdb_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
        """Batch-fetch cached TV season summaries for multiple shows."""
        return {int(tid): self.list_tv_seasons(int(tid)) for tid in tmdb_ids}

    def get_tv_seasons_batch(self, keys: list[tuple[int, int]]) -> dict[tuple[int, int], dict[str, Any]]:
        """Batch-fetch cached TV season episode payloads for (tmdb_id, season_number) pairs."""
        out: dict[tuple[int, int], dict[str, Any]] = {}
        for tid, s_num in keys:
            data = self.get_tv_season(int(tid), int(s_num))
            if data is not None:
                out[(int(tid), int(s_num))] = data
        return out

    @abstractmethod
    def get_tv_episode_progress_map(self, user_id: str, tmdb_id: int) -> dict[tuple[int, int], dict[str, Any]]:
        """Return map of (season_number, episode_number) -> episode progress record for a user and show."""
        ...

    @abstractmethod
    def save_tv_series_progress_atomic(
        self,
        user_id: str,
        tmdb_id: int,
        series_state: dict[str, Any],
        episode_updates: list[dict[str, Any]],
        replace_episodes: bool = False,
    ) -> dict[str, Any]:
        """Atomically save series progress state and episode progress rows, bumping revision."""
        ...

    @abstractmethod
    def get_tv_progress_receipt(self, user_id: str, idempotency_key: str) -> dict[str, Any] | None:
        """Return previously stored idempotent TV progress response, if any."""
        ...

    @abstractmethod
    def save_tv_progress_receipt(self, user_id: str, idempotency_key: str, response_data: dict[str, Any]) -> None:
        """Persist an idempotent TV progress response receipt."""
        ...

    def get_sports_schedule_cache(self, cache_key: str) -> dict[str, Any] | None:
        """Retrieve persisted sports schedule cache payload, or None if absent."""
        return None

    def save_sports_schedule_cache(self, cache_key: str, payload: dict[str, Any]) -> None:
        """Persist sports schedule cache payload across cold starts."""
        return None
