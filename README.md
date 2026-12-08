# Cinequeue

Personal movie, TV, and live sports tracker with release countdowns, where-to-watch info, direct streaming launch buttons, AI briefings, reviews, and news.

## Stack

- **Frontend:** React + TypeScript (Vite), Dexie (IndexedDB) + PWA (`vite-plugin-pwa`/Workbox), Google Firebase Authentication (Client SDK)
- **Backend:** Python FastAPI, Google Firebase Admin SDK (Session Cookie Verification)
- **Data:** TMDB API + ESPN Schedule API + Google News RSS + Weather (`wttr.in` / Open-Meteo) + Google Gemini API + Google Cloud Firestore / local SQLite
- **Deploy:** Google Cloud Run (Docker) via GitHub CI/CD (`cloudbuild.yaml` / `cloudbuild-ci.yaml`)

## Authentication & Authorization

### On-device-first collection

The collection opens from IndexedDB without waiting for Firebase or a backend
session. Queue, monitoring, library and rating edits are saved on the device first.
Google sign-in enables background sync; discovery, fresh availability and AI
features still require an online cloud session.

- Each account has separate movie records, pending operations and sync cursors.
  Switching accounts cancels in-flight sync. The server rejects sync requests
  whose expected owner differs from the authenticated session.
- An unavailable or expired cloud session does not remove the saved workspace.
  **Sign in to sync** reconnects it; **Use device-only workspace** or explicit
  sign-out switches to a separate guest collection without deleting account data.
- Guest changes remain on the device and are not automatically uploaded or merged
  into an account. Signing in opens that account's separate workspace.
- Saved titles have basic offline details; full details are cached after a successful
  online view. Images, trailers and other external content may be unavailable offline.
- Local workspace selection is not authentication and does not grant cloud or admin
  access. Anyone with access to the same browser profile can access its saved local
  data; use separate OS/browser profiles on shared devices.
- Existing local records migrate without clearing storage. Legacy queued operations
  with no provable owner are retained as failed and excluded from automatic sync.
  Data overwritten by older versions cannot be reconstructed by the migration.

### Safe synchronization and recovery

- Cloud sync uses atomic compare-and-write revisions. Concurrent edits are not
  silently overwritten: open the account menu and choose **Keep device version**
  or **Keep cloud version**. Both displaced versions are retained in recovery data
  included in workspace backups.
- Durable operation receipts make retries idempotent, including a lost response
  after the server commits. Full authoritative snapshots propagate removals and
  cleared ratings without overwriting pending local edits.
- One worker runs per account across tabs (Web Locks, with an IndexedDB lease
  fallback). It drains edits made during sync, persists attempts, and retries
  transient failures with bounded exponential backoff. Rejected operations remain
  visible with their reasons; **Retry rejected changes** retries them explicitly.
- The status bar distinguishes pending work, conflicts, authentication failures
  and sync errors. It says **Synced** only after a valid pull and an empty outbox
  with no unresolved conflicts.
- In the account menu, **Protect device storage** requests persistent browser
  storage and shows usage/quota. A denied or unsupported request is shown honestly.
  Persistence is not a backup and does not protect against clearing site data.
- **Export workspace backup** downloads a private, versioned JSON file containing
  only the selected workspace, its immutable pending operations and recovery
  versions. Export and restore share a 25 MB limit; oversized exports report an
  error rather than generating a file that cannot be restored.
  **Restore workspace backup** validates ownership, structure and size
  and restores atomically into an empty workspace. It never
  overwrites another account or an existing collection. User data is restored;
  online detail caches are refreshed separately. Restored cloud data is checked
  against current revisions before upload.
- Clearing a workspace requires an explicit data-loss acknowledgement and is
  serialized against sync. Export first, especially for guest or unsynced data.

Browser storage is not a backup: browser eviction or clearing site data can remove
local collections and recovery versions. Keep exported backups outside the browser.
Legacy clients remain API-compatible but do not have v2 conflict protection;
update all devices before relying on cross-device conflict resolution.

Cinequeue features production-grade per-user authentication and authorization using Firebase Authentication.

### Key Security Design Patterns
- **Token Exchange:** The frontend exchanges a short-lived Firebase ID token for a secure backend-managed session cookie.
- **Secure Cookies:** In production, session cookies are configured with `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, and use the `__Host-` prefix (no `Domain` attribute) to protect against XSS and session hijacking.
- **CSRF Protection:** Crucial mutation endpoints (session login, logout, watchlist writes) validate a stateful CSRF token set by the backend via a separate cookie and validated matching custom headers.
- **User Scoping:** The watchlist database (both SQLite and Firestore) scopes records under the verified user's `uid`. User A cannot read or mutate User B's watchlist.
- **Fail Closed:** The application configuration defaults to failing closed. Any missing environment configuration in production throws immediate validation errors.

## Environment Variables

| Variable | Description | Default | Required in Prod |
| :--- | :--- | :--- | :--- |
| `TMDB_API_KEY` | TMDB developer API key for movie/TV database queries | None | **Yes** |
| `ENVIRONMENT` | Runtime mode: `development` or `production` | `development` | **Yes** (`production`) |
| `WATCHLIST_BACKEND` | Database backend: `sqlite` or `firestore` | `sqlite` | **Yes** (`firestore`) |
| `GOOGLE_CLOUD_PROJECT` | GCP project ID used by Firestore & Firebase (`cinequeue-inouye-2026`) | None | **Yes** (`firestore`) |
| `AUTH_ENABLED` | Set `true` to enable Firebase Auth and per-user database scoping | `false` | **Yes** (`true`) |
| `AUTH_MODE` | Authorization mode: `allowlist` (authorized emails) or `approval` (admin approval queue) | `allowlist` | **Yes** |
| `AUTH_ALLOWED_EMAILS` | Comma-separated allowlist of Google emails (e.g. `inouye165@gmail.com`) | None | **Yes** (`allowlist`) |
| `AUTH_ALLOWED_ORIGINS` | Comma-separated allowed frontend Origins for CORS and CSRF | None | **Yes** (`AUTH_ENABLED=true`) |
| `SESSION_COOKIE_SECURE` | Mandate HTTPS and `__Host-` session cookies (`true` automatically when `ENVIRONMENT=production`) | `true` in prod, `false` in dev | Auto (`true` in prod) |
| `FIREBASE_PROJECT_ID` | GCP/Firebase project ID | `GOOGLE_CLOUD_PROJECT` or `cinequeue-inouye-2026` | **Yes** (`AUTH_ENABLED=true`) |
| `FIREBASE_API_KEY` | Firebase Web API key returned by `/api/auth/config` | None | **Yes** (`AUTH_ENABLED=true`) |
| `FIREBASE_AUTH_DOMAIN` | Firebase Auth upstream domain | `<FIREBASE_PROJECT_ID>.firebaseapp.com` | Optional |
| `PUBLIC_AUTH_DOMAIN` | Same-domain auth proxy host (set in `cloudrun-env.yaml`) | None | Recommended |
| `APP_BASE_URL` | Canonical deployed app URL (for proxy/invite links) | `http://localhost:5180` | Recommended |

**Optional AI, Admin & Invite Email Variables:**
- `ENABLE_AI_CALLS` (`false` by default) + `GEMINI_API_KEY` + `GEMINI_PRIMARY_MODEL` / `GEMINI_FALLBACK_MODEL`
- `ENABLE_FALLBACK_ADMIN_AUTH` (`false` by default) + `ADMIN_USERNAME` + `ADMIN_PASSWORD` + `SESSION_COOKIE_DAYS` (`14` default, `1..14`)
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS` (optional admin invite emails)

## Local Development

### 1. Get a TMDB API key

Create a free key at [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api).

### 2. Configure environment

Create a `.env` file in the root workspace (or copy `.env.example`). Set:
- `TMDB_API_KEY=your_tmdb_key_here`
- `AUTH_ENABLED=false` (this enables local SQLite mock mode automatically bypasses Google sign-in and authenticates as `Local Developer` with local database storage).

### 3. One-Command Startup (Recommended)

You can start both backend and frontend servers with a single command:

#### Option A: Unified Terminal (using `concurrently`)
First, install root dependencies (if not already done):
```bash
npm install
```
Then start both servers in the same terminal:
```bash
npm run dev
```

#### Option B: Separate Windows (using helper scripts)
If you prefer logs in separate terminal windows, run the batch script (on Windows):
```cmd
dev.bat
```
Or run the PowerShell script:
```powershell
.\dev.ps1
```

### 4. Manual Backend development


```bash
cd backend
python -m venv .venv
.venv\Scripts\activate   # Windows
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8081
```

### 5. Frontend development (separate terminal)

```bash
cd frontend
npm install
npm run dev
```

Open [http://localhost:5180](http://localhost:5180). The Vite dev server proxies `/api` to port 8081.

### 6. Local testing

**Backend tests:**
```bash
cd backend
pytest tests/ -v
```

**Frontend tests:**
```bash
cd frontend
npm run test
```

**Browser regressions (production PWA, offline reload, account isolation, backup/restore,
conflict recovery and live updates across tabs):**
```powershell
cd frontend
npx playwright install chromium
npm run test:e2e
```

Both Cloud Build pipelines run unit/component tests and browser regressions before
deployment. Browser tests use isolated profiles and an unavailable cloud API; they
do not need Firebase credentials or touch live account data.

### 7. Local Docker build and run

```bash
docker build -t cinequeue .
docker run -p 8080:8080 -e TMDB_API_KEY=your_key_here cinequeue
```

Open [http://localhost:8080](http://localhost:8080).

## Google Cloud Deployment

### Required Google Cloud Services

- **Cloud Run:** Serverless container runtime
- **Cloud Firestore:** Persistent user watchlist, ratings, sports preferences, approvals, and AI telemetry
- **Firebase Authentication:** Google Sign-In identity provider & session cookies
- **Cloud Build:** CI/CD pipeline
- **Artifact Registry:** Docker image storage
- **Secret Manager:** TMDB API key & runtime secrets storage

### Configuration Details

- **Project ID:** `cinequeue-inouye-2026`
- **Region:** `us-west1`
- **Cloud Run service:** `cinequeue`
- **Artifact Registry path:** `us-west1-docker.pkg.dev/cinequeue-inouye-2026/cinequeue/cinequeue:$SHORT_SHA`
- **Secret Manager secret:** `tmdb-api-key`
- **Runtime service account:** `cinequeue-runner@cinequeue-inouye-2026.iam.gserviceaccount.com`

### Storage Backends (Firestore in Prod vs. SQLite Locally)

Production Cloud Run deployments use `WATCHLIST_BACKEND=firestore` (configured in `cloudrun-env.yaml` and passed via `--env-vars-file=cloudrun-env.yaml` in `cloudbuild.yaml`) for persistent storage. SQLite (`backend/data/watchlist.db`) is used as the default for local development (`WATCHLIST_BACKEND=sqlite`); if SQLite is ever used inside an ephemeral container, data resets on container restart.

### GitHub CI/CD Setup

#### Pull-Request CI Trigger (cloudbuild-ci.yaml)

Used for all pull requests. Runs tests and builds, never deploys:

- Installs backend dependencies (`requirements-dev.txt`) and runs backend `pytest`
- Installs frontend dependencies (`npm ci`), runs frontend `npm test`, and builds production bundle
- Runs Playwright Chromium E2E regressions (`npm run test:e2e`)
- Validates Docker build (no push, no deploy)
- Fails immediately on any test or build failure

#### Main-Branch Deployment Trigger (cloudbuild.yaml)

Used only for main branch pushes. Performs full deployment:

1. Installs and runs backend tests (`requirements-dev.txt`)
2. Installs, tests, and builds production frontend
3. Runs Playwright Chromium E2E regressions (`npm run test:e2e`)
4. Builds Docker image and tags with `$SHORT_SHA`
5. Pushes image to Artifact Registry
6. Deploys exact image to Cloud Run (`--env-vars-file=cloudrun-env.yaml` and Secret Manager secrets)

**Cloud Run deployment settings:**
- Service: `cinequeue`
- Region: `us-west1`
- Runtime service account: `cinequeue-runner@cinequeue-inouye-2026.iam.gserviceaccount.com`
- Environment config: `--env-vars-file=cloudrun-env.yaml`
- Minimum instances: 0
- Maximum instances: 1
- Allow unauthenticated access
- TMDB_API_KEY from Secret Manager secret `tmdb-api-key`
- Port: 8080

### Cloud Build Substitutions

Default substitutions in `cloudbuild.yaml`:
```yaml
_REGION: us-west1
_REPOSITORY: cinequeue
_SERVICE: cinequeue
_RUNTIME_SERVICE_ACCOUNT: cinequeue-runner@cinequeue-inouye-2026.iam.gserviceaccount.com
_TMDB_SECRET: tmdb-api-key
```

### Verifying Deployment

After deployment, verify the health endpoint:

```bash
curl https://cinequeue-<hash>-<region>.a.run.app/api/health
```

Expected response: `{"status": "ok", "tmdb_configured": true}`

## Features

- **Offline-first collection & cloud sync:** IndexedDB/Dexie local workspace with conflict-safe v2 background sync to Cloud Firestore (or local SQLite in dev) and installable PWA support
- **Queue, To Watch, Monitoring, My Library & My Ratings:** Organize shows/movies across tabs with drag-and-drop, owned format tracking, star ratings, and batch rating
- **Sports Tab & Live Scoreboard:** Track NFL & NBA teams, filter by your streaming services, view live box scores and latest plays, and surface watchable games in My Queue
- **Direct Play Launcher:** Launch shows, movies, and live sports directly on matching streaming services (new browser tab on desktop, native app intent/Universal Link on mobile when available; greyed out when unavailable)
- **Discovery & Availability:** Upcoming movies, in-theatres, trending, TV on-air, advanced actor/director/year filters, days until release/next episode, US streaming/rent/buy pricing, TMDB reviews, and Google News RSS headlines
- **AI Assistant & Daily Briefings:** Gemini-powered personalized chat, movie quizzes, weather-aware daily startup briefings with voice readout, and admin telemetry/prompt management (`/admin`)

## CI/CD Pipeline

- Pull requests into main run cloudbuild-ci.yaml.
- Merges into main run cloudbuild.yaml.
- Successful main builds deploy Cinequeue to Google Cloud Run.
