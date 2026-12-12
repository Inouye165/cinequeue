"""Tests for watchlist repository implementations and backend configuration."""

import os
import tempfile
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# SQLite repository tests
# ---------------------------------------------------------------------------

class TestSqliteRepository:
    """Test the SQLite watchlist repository with a real temp database."""

    @pytest.fixture(autouse=True)
    def sqlite_repo(self):
        """Create a fresh SQLite repo in a temp directory."""
        tmpdir = tempfile.mkdtemp(prefix="cinequeue_repo_test_")
        with patch.dict(os.environ, {"DATA_DIR": tmpdir}):
            # Reload config so DATA_DIR / DB_PATH pick up the temp dir
            import importlib
            import app.config
            importlib.reload(app.config)
            from app.sqlite_repo import SqliteWatchlistRepository
            self.repo = SqliteWatchlistRepository()
            yield
            importlib.reload(app.config)

    def test_list_empty(self):
        assert self.repo.list_items("local_test_user") == []

    def test_add_item(self):
        result = self.repo.add_item("local_test_user", "movie", 12345, "Test Movie", "/poster.jpg", "2024-06-01")
        assert result["media_type"] == "movie"
        assert result["tmdb_id"] == 12345
        assert result["title"] == "Test Movie"
        assert result["poster_path"] == "/poster.jpg"
        assert result["release_date"] == "2024-06-01"
        assert "added_at" in result

        items = self.repo.list_items("local_test_user")
        assert len(items) == 1
        assert items[0]["tmdb_id"] == 12345

    def test_add_duplicate(self):
        self.repo.add_item("local_test_user", "movie", 100, "Movie A", None, None)
        from app.repository import DuplicateItemError
        with pytest.raises(DuplicateItemError):
            self.repo.add_item("local_test_user", "movie", 100, "Movie A", None, None)

    def test_add_same_id_different_type(self):
        """movie/100 and tv/100 are distinct items."""
        self.repo.add_item("local_test_user", "movie", 100, "Movie A", None, None)
        self.repo.add_item("local_test_user", "tv", 100, "Show A", None, None)
        assert len(self.repo.list_items("local_test_user")) == 2

    def test_remove_item(self):
        self.repo.add_item("local_test_user", "movie", 200, "Movie B", None, None)
        assert self.repo.remove_item("local_test_user", "movie", 200) is True
        assert self.repo.list_items("local_test_user") == []

    def test_remove_nonexistent(self):
        assert self.repo.remove_item("local_test_user", "movie", 9999) is False

    def test_clear_all(self):
        self.repo.add_item("local_test_user", "movie", 1, "A", None, None)
        self.repo.add_item("local_test_user", "tv", 2, "B", None, None)
        self.repo.clear_all("local_test_user")
        assert self.repo.list_items("local_test_user") == []

    def test_ordering(self):
        """Items should be returned in reverse chronological order."""
        import time
        self.repo.add_item("local_test_user", "movie", 1, "First", None, None)
        time.sleep(0.05)  # ensure distinct timestamps
        self.repo.add_item("local_test_user", "movie", 2, "Second", None, None)
        items = self.repo.list_items("local_test_user")
        assert items[0]["title"] == "Second"
        assert items[1]["title"] == "First"

    def test_add_item_owned(self):
        result = self.repo.add_item("local_test_user", "movie", 987, "Owned Movie", None, None, is_owned=True, owned_format="hard_copy")
        assert result["is_owned"] is True
        assert result["owned_format"] == "hard_copy"

        items = self.repo.list_items("local_test_user")
        assert len(items) == 1
        assert items[0]["is_owned"] is True
        assert items[0]["owned_format"] == "hard_copy"

    def test_update_item(self):
        self.repo.add_item("local_test_user", "movie", 555, "Unowned Movie", None, None, is_owned=False)
        items = self.repo.list_items("local_test_user")
        assert items[0]["is_owned"] is False

        updated = self.repo.update_item("local_test_user", "movie", 555, is_owned=True, owned_format="electronic")
        assert updated is not None
        assert updated["is_owned"] is True
        assert updated["owned_format"] == "electronic"

        items = self.repo.list_items("local_test_user")
        assert items[0]["is_owned"] is True
        assert items[0]["owned_format"] == "electronic"

        # Update non-existent
        assert self.repo.update_item("local_test_user", "movie", 999, is_owned=True, owned_format="cloud") is None

    def test_status_support(self):
        # Default status is 'queue'
        self.repo.add_item("local_test_user", "movie", 601, "Movie 601", None, None)
        items = self.repo.list_items("local_test_user")
        assert items[0]["status"] == "queue"

        # Explicit status on add
        self.repo.add_item("local_test_user", "movie", 602, "Movie 602", None, None, status="following")
        items = self.repo.list_items("local_test_user")
        item_602 = next(i for i in items if i["tmdb_id"] == 602)
        assert item_602["status"] == "following"

        # Update status
        self.repo.update_item("local_test_user", "movie", 601, status="following")
        items = self.repo.list_items("local_test_user")
        item_601 = next(i for i in items if i["tmdb_id"] == 601)
        assert item_601["status"] == "following"

    def test_watch_options_support(self):
        # Default watch options are False
        self.repo.add_item("local_test_user", "movie", 701, "Movie 701", None, None)
        items = self.repo.list_items("local_test_user")
        assert items[0]["watch_free_streaming"] is False
        assert items[0]["watch_on_sale_buy"] is False

        # Explicit watch options on add
        self.repo.add_item("local_test_user", "movie", 702, "Movie 702", None, None, watch_free_streaming=True, watch_on_sale_buy=True)
        items = self.repo.list_items("local_test_user")
        item_702 = next(i for i in items if i["tmdb_id"] == 702)
        assert item_702["watch_free_streaming"] is True
        assert item_702["watch_on_sale_buy"] is True

        # Update watch options
        self.repo.update_item("local_test_user", "movie", 701, watch_free_streaming=True)
        items = self.repo.list_items("local_test_user")
        item_701 = next(i for i in items if i["tmdb_id"] == 701)
        assert item_701["watch_free_streaming"] is True
        assert item_701["watch_on_sale_buy"] is False

        self.repo.update_item("local_test_user", "movie", 701, watch_on_sale_buy=True)
        items = self.repo.list_items("local_test_user")
        item_701 = next(i for i in items if i["tmdb_id"] == 701)
        assert item_701["watch_free_streaming"] is True
        assert item_701["watch_on_sale_buy"] is True


# ---------------------------------------------------------------------------
# Firestore repository tests (mocked — no production access)
# ---------------------------------------------------------------------------

class TestFirestoreRepository:
    """Test the Firestore repository with a fully mocked Firestore client."""

    @pytest.fixture(autouse=True)
    def firestore_repo(self):
        """Set up a FirestoreWatchlistRepository with a mocked client."""
        # Mock the entire google.cloud.firestore module
        mock_client_instance = MagicMock()
        mock_users_collection = MagicMock()
        mock_user_document = MagicMock()
        mock_watchlist_collection = MagicMock()

        mock_client_instance.collection.return_value = mock_users_collection
        mock_users_collection.document.return_value = mock_user_document
        mock_user_document.collection.return_value = mock_watchlist_collection

        with patch("app.firestore_repo.firestore") as mock_firestore_module:
            mock_firestore_module.Client.return_value = mock_client_instance
            mock_firestore_module.Query.DESCENDING = "DESCENDING"
            mock_transaction = MagicMock()
            mock_client_instance.transaction.return_value = mock_transaction
            mock_firestore_module.transactional = lambda fn: fn

            from app.firestore_repo import FirestoreWatchlistRepository
            self.repo = FirestoreWatchlistRepository(project="test-project")
            self.mock_collection = mock_watchlist_collection
            self.mock_client = mock_client_instance
            self.mock_users_collection = mock_users_collection
            self.mock_user_document = mock_user_document
            self.mock_transaction = mock_transaction
            yield

    def _make_mock_doc(self, data: dict, doc_id: str = "mock_id"):
        doc = MagicMock()
        doc.to_dict.return_value = data
        doc.id = doc_id
        doc.exists = True
        doc.reference = MagicMock()
        return doc

    def test_list_empty(self):
        query = MagicMock()
        query.stream.return_value = []
        self.mock_collection.order_by.return_value = query

        assert self.repo.list_items("user123") == []
        self.mock_users_collection.collection = MagicMock() # check path
        self.mock_users_collection.document.assert_called_with("user123")
        self.mock_user_document.collection.assert_called_with("watchlist")

    def test_list_items(self):
        doc_data = {
            "media_type": "movie",
            "tmdb_id": 123,
            "title": "Test",
            "poster_path": None,
            "release_date": None,
            "added_at": "2024-01-01T00:00:00+00:00",
        }
        mock_doc = self._make_mock_doc(doc_data, "movie_123")
        query = MagicMock()
        query.stream.return_value = [mock_doc]
        self.mock_collection.order_by.return_value = query

        items = self.repo.list_items("user123")
        assert len(items) == 1
        assert items[0]["tmdb_id"] == 123
        self.mock_collection.order_by.assert_called_with("added_at", direction="DESCENDING")
        self.mock_users_collection.document.assert_called_with("user123")

    def test_add_item(self):
        mock_doc_ref = MagicMock()
        mock_snapshot = MagicMock()
        mock_snapshot.exists = False
        mock_doc_ref.get.return_value = mock_snapshot
        self.mock_collection.document.return_value = mock_doc_ref

        result = self.repo.add_item("user123", "movie", 12345, "Test Movie", "/poster.jpg", "2024-06-01")

        self.mock_collection.document.assert_called_with("movie_12345")
        self.mock_transaction.set.assert_called_once()
        assert self.mock_transaction.set.call_args.args[0] == mock_doc_ref
        assert result["media_type"] == "movie"
        assert result["tmdb_id"] == 12345
        assert result["title"] == "Test Movie"
        assert "added_at" in result
        self.mock_users_collection.document.assert_called_with("user123")

    def test_add_duplicate(self):
        mock_doc_ref = MagicMock()
        mock_snapshot = MagicMock()
        mock_snapshot.exists = True  # Document already exists
        mock_doc_ref.get.return_value = mock_snapshot
        self.mock_collection.document.return_value = mock_doc_ref

        from app.repository import DuplicateItemError
        with pytest.raises(DuplicateItemError):
            self.repo.add_item("user123", "movie", 12345, "Test Movie", None, None)

        self.mock_transaction.set.assert_not_called()
        self.mock_users_collection.document.assert_called_with("user123")

    def test_remove_item(self):
        mock_doc_ref = MagicMock()
        mock_snapshot = MagicMock()
        mock_snapshot.exists = True
        mock_doc_ref.get.return_value = mock_snapshot
        self.mock_collection.document.return_value = mock_doc_ref

        assert self.repo.remove_item("user123", "movie", 12345) is True
        self.mock_transaction.delete.assert_called_with(mock_doc_ref)
        self.mock_users_collection.document.assert_called_with("user123")

    def test_remove_nonexistent(self):
        mock_doc_ref = MagicMock()
        mock_snapshot = MagicMock()
        mock_snapshot.exists = False
        mock_doc_ref.get.return_value = mock_snapshot
        self.mock_collection.document.return_value = mock_doc_ref

        assert self.repo.remove_item("user123", "movie", 9999) is False
        self.mock_transaction.delete.assert_not_called()
        self.mock_users_collection.document.assert_called_with("user123")

    def test_clear_all(self):
        mock_doc1 = self._make_mock_doc({}, "movie_1")
        mock_doc2 = self._make_mock_doc({}, "tv_2")
        mock_batch = MagicMock()
        self.mock_client.batch.return_value = mock_batch

        watch_col = MagicMock()
        watch_col.stream.return_value = [mock_doc1]
        rated_col = MagicMock()
        rated_col.stream.return_value = [mock_doc2]
        receipts_col = MagicMock()
        receipts_col.stream.return_value = []
        subcols = {"watchlist": watch_col, "rated_movies": rated_col, "sync_receipts": receipts_col}
        self.mock_user_document.collection.side_effect = lambda name: subcols[name]

        self.repo.clear_all("user123")

        mock_batch.delete.assert_any_call(mock_doc1.reference)
        mock_batch.delete.assert_any_call(mock_doc2.reference)
        assert mock_batch.delete.call_count == 2
        mock_batch.commit.assert_called_once()
        self.mock_users_collection.document.assert_called_with("user123")

    def test_status_support(self):
        mock_doc_ref = MagicMock()
        mock_snapshot = MagicMock()
        mock_snapshot.exists = True
        mock_snapshot.to_dict.return_value = {"media_type": "movie", "tmdb_id": 12345, "title": "Test Movie"}
        mock_doc_ref.get.return_value = mock_snapshot
        self.mock_collection.document.return_value = mock_doc_ref

        # Update status
        result = self.repo.update_item("user123", "movie", 12345, status="following")
        self.mock_collection.document.assert_called_with("movie_12345")
        self.mock_transaction.update.assert_called_with(mock_doc_ref, {"status": "following"})
        assert result is not None
        assert result["status"] == "following"

    def test_watch_options_support(self):
        mock_doc_ref = MagicMock()
        mock_snapshot = MagicMock()
        mock_snapshot.exists = True
        mock_snapshot.to_dict.return_value = {"media_type": "movie", "tmdb_id": 12345, "title": "Test Movie"}
        mock_doc_ref.get.return_value = mock_snapshot
        self.mock_collection.document.return_value = mock_doc_ref

        # Update watch options
        result = self.repo.update_item("user123", "movie", 12345, watch_free_streaming=True, watch_on_sale_buy=True)
        self.mock_collection.document.assert_called_with("movie_12345")
        self.mock_transaction.update.assert_called_with(mock_doc_ref, {"watch_free_streaming": True, "watch_on_sale_buy": True})
        assert result is not None
        assert result["watch_free_streaming"] is True
        assert result["watch_on_sale_buy"] is True


# ---------------------------------------------------------------------------
# Configuration / backend selection tests
# ---------------------------------------------------------------------------

class TestBackendConfiguration:
    """Test that WATCHLIST_BACKEND selects the correct repository."""

    def test_default_backend_is_sqlite(self):
        """When WATCHLIST_BACKEND is unset, config defaults to 'sqlite'."""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WATCHLIST_BACKEND", None)
            import importlib
            import app.config
            importlib.reload(app.config)
            assert app.config.WATCHLIST_BACKEND == "sqlite"
            # Restore
            os.environ["WATCHLIST_BACKEND"] = "sqlite"
            importlib.reload(app.config)

    def test_firestore_backend_selection(self):
        """When WATCHLIST_BACKEND=firestore, config reflects it."""
        with patch.dict(os.environ, {"WATCHLIST_BACKEND": "firestore"}):
            import importlib
            import app.config
            importlib.reload(app.config)
            assert app.config.WATCHLIST_BACKEND == "firestore"
            # Restore
            os.environ["WATCHLIST_BACKEND"] = "sqlite"
            importlib.reload(app.config)

    def test_config_without_env_file(self):
        """Config should work when no .env file exists."""
        with patch.dict(os.environ, {"WATCHLIST_BACKEND": "sqlite"}, clear=False):
            import importlib
            import app.config
            importlib.reload(app.config)
            # Should not raise; WATCHLIST_BACKEND should still work
            assert app.config.WATCHLIST_BACKEND == "sqlite"

    def test_cloudrun_env_yaml_validation(self):
        """Confirm that cloudrun-env.yaml contains required variables and the production origin."""
        from pathlib import Path
        
        # Resolve path to cloudrun-env.yaml (located at the workspace root)
        test_dir = Path(__file__).resolve().parent
        workspace_root = test_dir.parents[1]
        env_yaml_path = workspace_root / "cloudrun-env.yaml"
        
        assert env_yaml_path.exists(), f"cloudrun-env.yaml not found at {env_yaml_path}"
        
        # Simple parser for the flat YAML file
        env_vars = {}
        with open(env_yaml_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if ":" in line:
                    key, val = line.split(":", 1)
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    env_vars[key] = val
                    
        # Check required variables
        required_keys = [
            "AUTH_ENABLED",
            "AUTH_ALLOWED_EMAILS",
            "WATCHLIST_BACKEND",
            "GOOGLE_CLOUD_PROJECT",
            "FIREBASE_API_KEY",
            "FIREBASE_AUTH_DOMAIN",
            "FIREBASE_PROJECT_ID",
            "FIREBASE_MESSAGING_SENDER_ID",
            "FIREBASE_APP_ID",
            "PUBLIC_AUTH_DOMAIN",
            "AUTH_ALLOWED_ORIGINS"
        ]
        
        for key in required_keys:
            assert key in env_vars, f"Required environment variable '{key}' is missing from cloudrun-env.yaml"
            assert env_vars[key], f"Environment variable '{key}' is empty in cloudrun-env.yaml"
            
        # Verify the production origin is present in AUTH_ALLOWED_ORIGINS
        allowed_origins = [o.strip() for o in env_vars["AUTH_ALLOWED_ORIGINS"].split(",") if o.strip()]
        production_origin = "https://cinequeue-568212960791.us-west1.run.app"
        assert production_origin in allowed_origins, f"Production origin '{production_origin}' is missing from AUTH_ALLOWED_ORIGINS: {allowed_origins}"

