# Cinequeue Configuration Guide

This document outlines all configuration options for Cinequeue and future home information services.

## Environment Variables

All sensitive configuration is stored in `.env` file (gitignored). Copy `.env.example` to `.env` and fill in values.

### Current Configuration

```bash
# TMDB API Configuration
TMDB_API_KEY=your_tmdb_api_key_here

# Data Storage (defaults to backend/data/watchlist.db if unset)
DATA_DIR=./data

# Backend Configuration (8081 for local dev, 8080 default in Docker/Cloud Run)
PORT=8081

# Storage Backend ("sqlite" for local dev, "firestore" for Cloud Run)
WATCHLIST_BACKEND=sqlite
# Episode Cache Backend ("firestore" or "memory"; defaults to "firestore" when WATCHLIST_BACKEND=firestore)
EPISODE_CACHE_BACKEND=
GOOGLE_CLOUD_PROJECT=cinequeue-inouye-2026
FIRESTORE_DATABASE=(default)

# Auth & Firebase (set AUTH_ENABLED=false for local mock auth)
ENVIRONMENT=development
AUTH_ENABLED=false
AUTH_MODE=allowlist
AUTH_ALLOWED_EMAILS=you@example.com
AUTH_ALLOWED_ORIGINS=http://localhost:5180,http://127.0.0.1:5180
FIREBASE_PROJECT_ID=cinequeue-inouye-2026
FIREBASE_API_KEY=your_firebase_api_key_here
```

*(Note: Frontend `VITE_*` variables belong in `frontend/.env`, not the root `.env`. The Vite dev server runs on port **5180** — never 5173 — and proxies `/api` to `http://localhost:8081`.)*

### Optional AI, Admin & Email Variables

```bash
# AI Assistant & Briefings (Gemini disabled unless ENABLE_AI_CALLS=true)
ENABLE_AI_CALLS=false
GEMINI_API_KEY=
GEMINI_PRIMARY_MODEL=
GEMINI_FALLBACK_MODEL=

# Admin Fallback Login & Sessions
ENABLE_FALLBACK_ADMIN_AUTH=false
ADMIN_USERNAME=admin
ADMIN_PASSWORD=
SESSION_COOKIE_DAYS=14

# Invite Email (SMTP)
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=
SMTP_USE_TLS=true
```

## Security Guidelines

1. **Never commit `.env`** - It's in `.gitignore`
2. **Use `.env.example`** - Template with placeholder values only
3. **Rotate keys** - If a key is accidentally exposed, regenerate it
4. **Use `.env.local`** - For local overrides not shared with team
5. **Document new keys** - Add to `.env.example` when adding new services

## Adding New Services

When adding a new service to the home information repo:

1. Add the API key to `.env.example` as a placeholder
2. Add the key to your local `.env`
3. Update `backend/app/config.py` to load the new variable
4. Add logging for the new service initialization
5. Add tests for the new service configuration

## Current Secrets & Storage

- **TMDB_API_KEY**: Used for movie/TV data from The Movie Database (stored in Secret Manager in production)
- **FIREBASE_API_KEY** / **GEMINI_API_KEY**: Firebase web client key and optional Gemini AI key
- **SQLite Database**: Stored in `backend/data/watchlist.db` when `DATA_DIR` is unset, or `<DATA_DIR>/watchlist.db` when `DATA_DIR` is set (gitignored)
- **Cloud Firestore**: Production persistent storage when `WATCHLIST_BACKEND=firestore`

## File Structure

```
cinequeue/
├── .env                    # Actual secrets (gitignored)
├── .env.example            # Template (version controlled)
├── .gitignore              # Excludes sensitive files
├── backend/
│   ├── app/
│   │   └── config.py       # Loads environment variables
│   ├── data/               # Database files (gitignored)
│   └── logs/               # Application logs (gitignored)
└── frontend/
    └── vite.config.ts      # API proxy configuration
```

## Deployment

For Google Cloud Run deployment, runtime configuration is loaded from `cloudrun-env.yaml` and secrets from Secret Manager (see `cloudbuild.yaml`):

```bash
gcloud run deploy cinequeue \
  --set-secrets TMDB_API_KEY=tmdb-api-key:latest \
  --env-vars-file cloudrun-env.yaml
```

### Cloud Firestore Setup & Verification (`cinequeue-inouye-2026`)

The shared two-layer episode cache uses Cloud Firestore `(default)` database in `us-west1` via Application Default Credentials (ADC). If provisioning a fresh environment or verifying IAM/database status:

```bash
# 1. Verify (or create) the Firestore (default) Native database in us-west1
gcloud firestore databases list --project=cinequeue-inouye-2026
# If not yet created:
gcloud firestore databases create \
  --project=cinequeue-inouye-2026 \
  --database="(default)" \
  --location=us-west1 \
  --type=firestore-native

# 2. Ensure the Cloud Run runtime service account has Firestore read/write access
gcloud projects add-iam-policy-binding cinequeue-inouye-2026 \
  --member="serviceAccount:cinequeue-runner@cinequeue-inouye-2026.iam.gserviceaccount.com" \
  --role="roles/datastore.user"

# 3. For local development against Cloud Firestore with ADC:
gcloud auth application-default login
```

## Troubleshooting

If API keys aren't loading:
1. Check `.env` exists in project root
2. Verify `backend/app/config.py` path resolution
3. Check backend logs for loading errors
4. Run health check: `curl http://localhost:8081/api/health`
