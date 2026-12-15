import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
# Try to load .env file for local development, but don't fail if it doesn't exist
load_dotenv(ROOT_DIR / ".env")

TMDB_API_KEY = os.getenv("TMDB_API_KEY", "").strip()
if TMDB_API_KEY in {"", "your_tmdb_api_key_here"}:
    TMDB_API_KEY = ""
TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SERVER_API_KEY = os.getenv("SERVER_API_KEY", "").strip() or GEMINI_API_KEY
GEMINI_PRIMARY_MODEL = os.getenv("GEMINI_PRIMARY_MODEL", "gemini-3.6-flash").strip()
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash").strip()
ENABLE_AI_CALLS = os.getenv("ENABLE_AI_CALLS", "false").strip().lower() == "true"
AGENT_DEBUG = os.getenv("AGENT_DEBUG", "false").strip().lower() == "true"


_raw_data_dir = os.getenv("DATA_DIR", "").strip()
if _raw_data_dir:
    _candidate_data_dir = Path(_raw_data_dir)
    DATA_DIR = _candidate_data_dir if _candidate_data_dir.is_absolute() else (ROOT_DIR / _candidate_data_dir).resolve()
else:
    DATA_DIR = ROOT_DIR / "backend" / "data"

DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "watchlist.db"
# NOTE: SQLite data is temporary on Cloud Run (containers are ephemeral)
# For persistent storage, set WATCHLIST_BACKEND=firestore

# Watchlist storage backend: "sqlite" (default for local dev) or "firestore"
WATCHLIST_BACKEND = os.getenv("WATCHLIST_BACKEND", "sqlite")

# Google Cloud project ID & Firestore database — used by the Firestore client when set
GOOGLE_CLOUD_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "")
FIRESTORE_DATABASE = os.getenv("FIRESTORE_DATABASE", "(default)").strip() or "(default)"

PORT = int(os.getenv("PORT", "8080"))

# --- Authentication Configuration ---
ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()

# Episode cache storage backend: "firestore" (required/default in production or when WATCHLIST_BACKEND=firestore) or "memory"
_raw_episode_cache_backend = os.getenv("EPISODE_CACHE_BACKEND", "").strip().lower()
if _raw_episode_cache_backend:
    EPISODE_CACHE_BACKEND = _raw_episode_cache_backend
elif ENVIRONMENT == "production" or WATCHLIST_BACKEND == "firestore":
    EPISODE_CACHE_BACKEND = "firestore"
else:
    EPISODE_CACHE_BACKEND = "memory"

if EPISODE_CACHE_BACKEND not in {"firestore", "memory"}:
    raise ValueError("EPISODE_CACHE_BACKEND must be 'firestore' or 'memory'")
if ENVIRONMENT == "production" and EPISODE_CACHE_BACKEND != "firestore":
    raise ValueError("EPISODE_CACHE_BACKEND must be 'firestore' when ENVIRONMENT is 'production'")
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "false").strip().lower() == "true"
AUTH_MODE = os.getenv("AUTH_MODE", "allowlist").strip().lower()
if AUTH_MODE not in {"allowlist", "approval"}:
    raise ValueError("AUTH_MODE must be 'allowlist' or 'approval'")

_raw_emails = os.getenv("AUTH_ALLOWED_EMAILS", "")
AUTH_ALLOWED_EMAILS = [e.strip().lower() for e in _raw_emails.split(",") if e.strip()]

_raw_origins = os.getenv("AUTH_ALLOWED_ORIGINS", "")
_parsed_origins = [o.strip().rstrip("/") for o in _raw_origins.split(",") if o.strip()]
if _parsed_origins:
    AUTH_ALLOWED_ORIGINS = _parsed_origins
elif ENVIRONMENT != "production":
    AUTH_ALLOWED_ORIGINS = [
        "http://localhost:5180",
        "http://127.0.0.1:5180",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost:8081",
        "http://127.0.0.1:8081",
        "https://cinequeue-568212960791.us-west1.run.app",
    ]
else:
    AUTH_ALLOWED_ORIGINS = []

FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", GOOGLE_CLOUD_PROJECT or "cinequeue-inouye-2026").strip()

FIREBASE_API_KEY = os.getenv("FIREBASE_API_KEY", "").strip()
FIREBASE_AUTH_DOMAIN = os.getenv("FIREBASE_AUTH_DOMAIN", f"{FIREBASE_PROJECT_ID}.firebaseapp.com" if FIREBASE_PROJECT_ID else "cinequeue-inouye-2026.firebaseapp.com").strip()
PUBLIC_AUTH_DOMAIN = os.getenv("PUBLIC_AUTH_DOMAIN", "").strip()
FIREBASE_APP_ID = os.getenv("FIREBASE_APP_ID", "1:568212960791:web:000e9657bed24ce73e8e52").strip()
FIREBASE_MESSAGING_SENDER_ID = os.getenv("FIREBASE_MESSAGING_SENDER_ID", "568212960791").strip()

SESSION_COOKIE_DAYS = int(os.getenv("SESSION_COOKIE_DAYS", "14"))
if not (1 <= SESSION_COOKIE_DAYS <= 14):
    raise ValueError("SESSION_COOKIE_DAYS must be between 1 and 14")

# Cookie security settings
# Use Secure cookies in production by default
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "true" if ENVIRONMENT == "production" else "false").strip().lower() == "true"

# Name of the session cookie
if SESSION_COOKIE_SECURE:
    SESSION_COOKIE_NAME = "__Host-cinequeue_session"
else:
    SESSION_COOKIE_NAME = "cinequeue_session"

# Admin configurations
ENABLE_FALLBACK_ADMIN_AUTH = os.getenv("ENABLE_FALLBACK_ADMIN_AUTH", "false").strip().lower() == "true"
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()

ADMIN_SESSION_COOKIE_NAME = "__Host-cinequeue_admin_session" if SESSION_COOKIE_SECURE else "cinequeue_admin_session"

# SMTP & Email Configurations
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER).strip()
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").strip().lower() == "true"

APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:5180").strip()

# Fail-closed validation for fallback admin authentication
if ENABLE_FALLBACK_ADMIN_AUTH:
    if not ADMIN_USERNAME:
        raise ValueError("ADMIN_USERNAME must be configured non-empty when ENABLE_FALLBACK_ADMIN_AUTH is True")
    if not ADMIN_PASSWORD:
        raise ValueError("ADMIN_PASSWORD must be configured non-empty when ENABLE_FALLBACK_ADMIN_AUTH is True")
# Fail-closed validation for production
_DISALLOWED_ADMIN_PASSWORDS = {
    "change_me_immediately",
    "changeme",
    "admin",
    "password",
    "your_admin_password",
}
if ENABLE_FALLBACK_ADMIN_AUTH and ENVIRONMENT == "production":
    if len(ADMIN_PASSWORD) < 12 or ADMIN_PASSWORD.strip().lower() in _DISALLOWED_ADMIN_PASSWORDS:
        raise ValueError("ADMIN_PASSWORD must be at least 12 characters and non-placeholder in production when ENABLE_FALLBACK_ADMIN_AUTH is True")

if ENVIRONMENT == "production" and not AUTH_ENABLED:
    raise ValueError("AUTH_ENABLED must be True when ENVIRONMENT is 'production'")
if AUTH_ENABLED:
    if not FIREBASE_PROJECT_ID:
        raise ValueError("FIREBASE_PROJECT_ID must be set when AUTH_ENABLED is True")
    if not FIREBASE_API_KEY:
        raise ValueError("FIREBASE_API_KEY must be set when AUTH_ENABLED is True")
    if AUTH_MODE == "allowlist" and not AUTH_ALLOWED_EMAILS:
        raise ValueError("AUTH_ALLOWED_EMAILS must be set when AUTH_MODE is 'allowlist' and AUTH_ENABLED is True")
    if ENVIRONMENT == "production" and not AUTH_ALLOWED_ORIGINS:
        raise ValueError("AUTH_ALLOWED_ORIGINS must be set in production when AUTH_ENABLED is True")



