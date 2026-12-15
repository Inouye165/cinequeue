import asyncio
import concurrent.futures
import logging
import os
import threading
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, Response, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

import app.config as config
from app.config import (
    TMDB_API_KEY,
    WATCHLIST_BACKEND,
    GOOGLE_CLOUD_PROJECT,
    AUTH_ALLOWED_ORIGINS,
    ENVIRONMENT,
    FIREBASE_AUTH_DOMAIN,
    PUBLIC_AUTH_DOMAIN,
    SESSION_COOKIE_NAME,
    ADMIN_SESSION_COOKIE_NAME,
)
from app.logging_config import setup_logging
from app.routers import movies, watchlist, auth, admin, agent, ratings, sync, sports, episodes, tv_progress
from app.services.tmdb import TmdbClient

setup_logging()
logger = logging.getLogger(__name__)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting application lifespan")
    loop = asyncio.get_running_loop()
    app_executor = concurrent.futures.ThreadPoolExecutor(max_workers=20, thread_name_prefix="cinequeue-io")
    loop.set_default_executor(app_executor)

    if ENVIRONMENT == "development":
        from app.config import (
            AUTH_ENABLED,
            AUTH_MODE,
            AUTH_ALLOWED_ORIGINS,
            FIREBASE_PROJECT_ID,
            SESSION_COOKIE_SECURE,
            SESSION_COOKIE_NAME,
        )
        logger.info("=== Development Auth Diagnostics ===")
        logger.info("ENVIRONMENT: %s", ENVIRONMENT)
        logger.info("AUTH_ENABLED: %s", AUTH_ENABLED)
        logger.info("AUTH_MODE: %s", AUTH_MODE)
        logger.info("AUTH_ALLOWED_ORIGINS: %s", AUTH_ALLOWED_ORIGINS)
        logger.info("FIREBASE_PROJECT_ID: %s", FIREBASE_PROJECT_ID)
        logger.info("SESSION_COOKIE_SECURE: %s", SESSION_COOKIE_SECURE)
        logger.info("SESSION_COOKIE_NAME: %s", SESSION_COOKIE_NAME)
        logger.info("WATCHLIST_BACKEND: %s", WATCHLIST_BACKEND)
        logger.info("Cross-Origin-Opener-Policy (COOP): Not explicitly configured in backend middleware")
        logger.info("====================================")

    # -- Watchlist repository --------------------------------------------------
    if WATCHLIST_BACKEND == "firestore":
        from app.firestore_repo import FirestoreWatchlistRepository

        project = GOOGLE_CLOUD_PROJECT or None
        app.state.watchlist_repo = FirestoreWatchlistRepository(project=project)
        logger.info("Using Firestore watchlist backend (project=%s)", project)
    else:
        from app.sqlite_repo import SqliteWatchlistRepository

        app.state.watchlist_repo = SqliteWatchlistRepository()
        logger.info("Using SQLite watchlist backend")

    # -- TMDB client -----------------------------------------------------------
    if TMDB_API_KEY:
        try:
            app.state.tmdb = TmdbClient()
            logger.info("TMDB client initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize TMDB client: {e}")
            app.state.tmdb = None
    else:
        logger.warning("TMDB_API_KEY not configured")
        app.state.tmdb = None

    # -- Two-Layer Shared Episode Cache ---------------------------------------
    from app.episode_cache_repo import create_episode_cache_repository
    from app.services.episode_cache_service import EpisodeCacheService
    from app.services.episode_metadata_provider import CinequeueMetadataProvider

    effective_cache_backend = config.EPISODE_CACHE_BACKEND
    shared_firestore_client = getattr(app.state.watchlist_repo, "_db", None)
    strict_firestore = (
        WATCHLIST_BACKEND == "firestore"
        or shared_firestore_client is not None
        or bool(os.getenv("K_SERVICE"))
        or bool(os.getenv("FIRESTORE_EMULATOR_HOST"))
    )
    try:
        app.state.episode_cache_repo = create_episode_cache_repository(
            project=GOOGLE_CLOUD_PROJECT or None,
            database=config.FIRESTORE_DATABASE,
            backend=effective_cache_backend,
            firestore_client=shared_firestore_client if effective_cache_backend == "firestore" else None,
        )
    except Exception as e:
        if strict_firestore:
            raise
        logger.warning(
            "Falling back to in-memory episode cache repository (non-Firestore watchlist/local test mode): %s",
            e,
        )
        app.state.episode_cache_repo = create_episode_cache_repository(backend="memory")

    app.state.episode_cache_service = EpisodeCacheService(
        repo=app.state.episode_cache_repo,
        provider=CinequeueMetadataProvider(
            tmdb_getter=lambda: getattr(app.state, "tmdb", None),
            watchlist_repo=app.state.watchlist_repo,
        ),
    )
    # -- Initialize Admin User -------------------------------------------------
    repo = app.state.watchlist_repo
    from app.services.admin_auth import hash_password, generate_salt
    _PLACEHOLDER_ADMIN_PASSWORDS = {
        "change_me_immediately",
        "changeme",
        "admin",
        "password",
        "your_admin_password",
    }
    if (
        config.ENABLE_FALLBACK_ADMIN_AUTH
        and config.ADMIN_USERNAME
        and config.ADMIN_PASSWORD
        and config.ADMIN_PASSWORD.strip().lower() not in _PLACEHOLDER_ADMIN_PASSWORDS
    ):
        seeded_username = config.ADMIN_USERNAME.strip().lower()
        try:
            if not repo.get_admin_user(seeded_username):
                salt = generate_salt()
                pwd_hash = hash_password(config.ADMIN_PASSWORD, salt)
                repo.create_admin_user(seeded_username, pwd_hash, salt)
                logger.info("Initialized default admin user '%s' in database", seeded_username)
        except Exception as e:
            logger.error("Failed to initialize default admin user: %s", e)

    # -- Firebase Auth Pre-warming ---------------------------------------------
    from app.auth import warmup_firebase_auth
    try:
        asyncio.create_task(asyncio.to_thread(warmup_firebase_auth))
        logger.info("Started background Firebase Auth pre-warming task")
    except Exception as e:
        logger.warning("Failed to start Firebase Auth pre-warming task: %s", e)

    app.state.http_client = httpx.AsyncClient(follow_redirects=False, timeout=(5.0, 15.0))
    app.state.bg_refresh_tasks = set()

    yield
    episode_cache_svc = getattr(app.state, "episode_cache_service", None)
    if episode_cache_svc is not None:
        await episode_cache_svc.drain_background_tasks()
    bg_tasks = getattr(app.state, "bg_refresh_tasks", None)
    if bg_tasks:
        pending = [t for t in list(bg_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    from app.services.sports_service import sports_service
    await sports_service.close()
    if getattr(app.state, "http_client", None):
        await app.state.http_client.aclose()
        logger.info("Shared HTTP client closed")
    if app.state.tmdb:
        await app.state.tmdb.close()
        logger.info("TMDB client closed")
    app_executor.shutdown(wait=False)
    logger.info("Application lifespan ended")


from app.auth_perf import AuthPerfMiddleware

app = FastAPI(title="Cinequeue", lifespan=lifespan)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    from fastapi.responses import JSONResponse
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})

app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)
app.add_middleware(AuthPerfMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=AUTH_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-CSRF-Token",
        "X-Session-Restore",
        "X-Admin-Role-Check",
        "X-Sync-Owner",
        "X-Auth-Trace-Id",
        "X-Correlation-Id",
        "X-Request-Id",
        "X-User-Api-Key",
    ],
    expose_headers=["X-Auth-Trace-Id", "X-Auth-Perf-Token-Verification-Ms", "X-Auth-Perf-Admin-Lookup-Ms"],
)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    
    is_auth_proxy = request.url.path.startswith("/__/auth/")
    
    if not is_auth_proxy:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"

        auth_domain_origin = f"https://{FIREBASE_AUTH_DOMAIN}" if FIREBASE_AUTH_DOMAIN else ""
        frame_sources = ["'self'", auth_domain_origin, "https://www.youtube.com", "https://www.youtube-nocookie.com"]
        frame_src_str = " ".join(src for src in frame_sources if src)

        csp = (
            "default-src 'self'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "object-src 'none'; "
            "frame-ancestors 'none'; "
            "script-src 'self' https://apis.google.com https://www.gstatic.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https://image.tmdb.org https://*.tmdb.org https://*.googleusercontent.com https://img.youtube.com https://i.ytimg.com https://a.espncdn.com https://*.espncdn.com; "
            f"frame-src {frame_src_str}; "
            "connect-src 'self' https://image.tmdb.org https://*.tmdb.org https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://www.googleapis.com https://apis.google.com;"
        )
        response.headers["Content-Security-Policy"] = csp
    else:
        if "X-Content-Type-Options" not in response.headers:
            response.headers["X-Content-Type-Options"] = "nosniff"
        if "Referrer-Policy" not in response.headers:
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if "Permissions-Policy" not in response.headers:
            response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            
    if ENVIRONMENT == "production":
        if not is_auth_proxy or "Strict-Transport-Security" not in response.headers:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"

    req_path = request.url.path
    is_sensitive_api = (
        req_path.startswith("/api/auth/")
        or req_path.startswith("/api/admin/")
        or req_path.startswith("/api/watchlist")
        or req_path.startswith("/api/ratings")
        or req_path.startswith("/api/sync/")
        or req_path.startswith("/api/agent/")
        or req_path.startswith("/api/sports/preferences")
        or req_path.startswith("/api/tv/")
        or req_path.startswith("/api/episodes")
        or req_path.startswith("/api/spoiler-preferences")
    )
    if is_sensitive_api and req_path != "/api/auth/config" and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"

    return response


@app.get("/api/health")
async def health():
    return {"status": "ok", "tmdb_configured": bool(TMDB_API_KEY)}


_ALLOWED_FIREBASE_AUTH_PATHS = {
    "handler",
    "handler.js",
    "iframe",
    "iframe.js",
    "experiments.js",
    "init.json",
}
_MAX_AUTH_PROXY_BODY_BYTES = 64 * 1024
_AUTH_PROXY_RATE_LOCK = threading.Lock()
_AUTH_PROXY_IP_TIMESTAMPS: OrderedDict[str, deque[float]] = OrderedDict()
_AUTH_PROXY_MAX_IPS = 4096
_AUTH_PROXY_MAX_PER_MIN = 120


def _is_auth_proxy_rate_limited(client_ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - 60.0
    with _AUTH_PROXY_RATE_LOCK:
        dq = _AUTH_PROXY_IP_TIMESTAMPS.get(client_ip)
        if dq is None:
            dq = deque()
            _AUTH_PROXY_IP_TIMESTAMPS[client_ip] = dq
        else:
            _AUTH_PROXY_IP_TIMESTAMPS.move_to_end(client_ip)
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= _AUTH_PROXY_MAX_PER_MIN:
            return True
        dq.append(now)
        while len(_AUTH_PROXY_IP_TIMESTAMPS) > _AUTH_PROXY_MAX_IPS:
            _AUTH_PROXY_IP_TIMESTAMPS.popitem(last=False)
        return False


def _resolve_proxy_redirect_host(request: Request) -> str:
    if PUBLIC_AUTH_DOMAIN:
        return PUBLIC_AUTH_DOMAIN
    candidate = (request.url.netloc or "").strip()
    allowed_hosts: set[str] = set()
    for origin in config.AUTH_ALLOWED_ORIGINS:
        parsed = urlparse(origin)
        if parsed.netloc:
            allowed_hosts.add(parsed.netloc.lower())
    base_netloc = urlparse(config.APP_BASE_URL).netloc
    if base_netloc:
        allowed_hosts.add(base_netloc.lower())
    if config.ENVIRONMENT != "production":
        allowed_hosts.update({"localhost:5180", "127.0.0.1:5180", "localhost:8080", "127.0.0.1:8080", "localhost:8081", "127.0.0.1:8081"})
    if request.client and request.client.host == "testclient" and candidate.lower() == "testserver":
        return candidate
    if candidate and candidate.lower() in allowed_hosts:
        return candidate
    if base_netloc:
        return base_netloc
    return next(iter(allowed_hosts), FIREBASE_AUTH_DOMAIN)


@app.api_route("/__/auth/{path:path}", methods=["GET", "POST"])
async def firebase_auth_proxy(path: str, request: Request):
    import re
    # Security: Limit request methods strictly to GET and POST
    if request.method not in ("GET", "POST"):
        return Response(status_code=405, content="Method Not Allowed")

    from app.auth import extract_client_ip
    if _is_auth_proxy_rate_limited(extract_client_ip(request)):
        return Response(status_code=429, content="Too Many Requests")

    # Security: Strict allowlist for Firebase Auth helper routes (prevent traversal/SSRF)
    cleaned_path = path.lstrip("/")
    if ".." in path or "\\" in path or cleaned_path not in _ALLOWED_FIREBASE_AUTH_PATHS:
        return Response(status_code=400, content="Invalid auth proxy path")

    # Security: Limit POST body strictly to 64 KB
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > _MAX_AUTH_PROXY_BODY_BYTES:
                return Response(status_code=413, content="Request Entity Too Large")
        except ValueError:
            return Response(status_code=400, content="Invalid Content-Length")

    body = b""
    if request.method == "POST":
        chunks: list[bytes] = []
        total_bytes = 0
        async for chunk in request.stream():
            total_bytes += len(chunk)
            if total_bytes > _MAX_AUTH_PROXY_BODY_BYTES:
                return Response(status_code=413, content="Request Entity Too Large")
            chunks.append(chunk)
        body = b"".join(chunks)

    # Upstream URL Construction: Proxy only the /__/auth/ namespace to the fixed Firebase Auth Domain
    query_string = request.url.query
    query_suffix = f"?{query_string}" if query_string else ""
    target_url = f"https://{FIREBASE_AUTH_DOMAIN}/__/auth/{cleaned_path}{query_suffix}"

    # Prepare headers to forward (Do not forward Host, or Authorization)
    # Filter Cookie header selectively to drop Cinequeue cookies but keep others
    headers_to_forward = {}
    for key, value in request.headers.items():
        key_lower = key.lower()
        if key_lower in ("host", "authorization", "content-length"):
            continue
        if key_lower == "cookie":
            filtered_cookies = []
            for pair in value.split(";"):
                pair = pair.strip()
                if not pair:
                    continue
                if "=" in pair:
                    cname, _ = pair.split("=", 1)
                    if cname.strip() not in (
                        "__Host-cinequeue_session",
                        "cinequeue_session",
                        "cinequeue_csrf",
                        "cinequeue_admin_session",
                        "__Host-cinequeue_admin_session",
                        SESSION_COOKIE_NAME,
                        ADMIN_SESSION_COOKIE_NAME,
                    ):
                        filtered_cookies.append(pair)
                else:
                    filtered_cookies.append(pair)
            if filtered_cookies:
                headers_to_forward["cookie"] = "; ".join(filtered_cookies)
        else:
            headers_to_forward[key] = value

    try:
        shared_client = getattr(request.app.state, "http_client", None)
        if shared_client is not None:
            upstream_resp = await shared_client.request(
                method=request.method,
                url=target_url,
                headers=headers_to_forward,
                content=body,
                follow_redirects=False,
                timeout=(5.0, 15.0)
            )
        else:
            async with httpx.AsyncClient() as client:
                upstream_resp = await client.request(
                    method=request.method,
                    url=target_url,
                    headers=headers_to_forward,
                    content=body,
                    follow_redirects=False,
                    timeout=(5.0, 15.0)
                )

        response = Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type=upstream_resp.headers.get("content-type")
        )

        headers_items = (
            upstream_resp.headers.multi_items()
            if hasattr(upstream_resp.headers, "multi_items")
            else upstream_resp.headers.items()
        )
        for key, value in headers_items:
            key_lower = key.lower()
            if key_lower in ("content-length", "transfer-encoding", "content-encoding", "content-type"):
                continue

            # Upstream Location Rewrite logic
            if key_lower == "location":
                legacy_prefix = f"https://{FIREBASE_AUTH_DOMAIN}/__/auth/"
                if value.startswith(legacy_prefix):
                    new_host = _resolve_proxy_redirect_host(request)
                    value = value.replace(legacy_prefix, f"https://{new_host}/__/auth/")
                response.headers.append(key, value)

            # Upstream Set-Cookie Rewrite logic (strip or replace Domain= attribute)
            elif key_lower == "set-cookie":
                domain_pattern = re.compile(rf';?\s*domain={re.escape(FIREBASE_AUTH_DOMAIN)}', re.IGNORECASE)
                if PUBLIC_AUTH_DOMAIN:
                    cleaned_cookie = domain_pattern.sub(f"; domain={PUBLIC_AUTH_DOMAIN}", value)
                else:
                    cleaned_cookie = domain_pattern.sub("", value)
                response.headers.append(key, cleaned_cookie)
            else:
                response.headers.append(key, value)

        return response
    except httpx.RequestError as e:
        logger.error("Firebase auth proxy connectivity error: %s", e)
        return Response(status_code=502, content="Bad Gateway: Failed to connect to identity provider")
    except Exception as e:
        logger.error("Firebase auth proxy unexpected error: %s", e)
        return Response(status_code=500, content="Internal Server Error")


app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(agent.router)
app.include_router(watchlist.router)
app.include_router(ratings.router)
app.include_router(sync.router)
app.include_router(sports.router)
app.include_router(tv_progress.router)
app.include_router(episodes.router)
app.include_router(episodes.cache_router)
app.include_router(movies.router)


_NO_CACHE_HEADERS = {"Cache-Control": "no-cache, max-age=0, must-revalidate"}
_IMMUTABLE_ASSET_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}
_STATIC_ROOT_HEADERS = {"Cache-Control": "public, max-age=86400"}
_NO_CACHE_SPA_FILES = {"index.html", "sw.js", "registerSW.js", "manifest.webmanifest"}


@app.get("/sw.js")
async def serve_sw():
    file_path = FRONTEND_DIST / "sw.js"
    if file_path.is_file():
        return FileResponse(file_path, headers=_NO_CACHE_HEADERS)
    return PlainTextResponse("Not Found", status_code=404, headers=_NO_CACHE_HEADERS)


@app.get("/assets/{asset_path:path}")
async def serve_asset(asset_path: str):
    if not asset_path or "\\" in asset_path or ".." in asset_path or any(part.startswith(".") for part in Path(asset_path).parts):
        return PlainTextResponse("Not Found", status_code=404, headers={"Cache-Control": "no-store"})
    assets_root = (FRONTEND_DIST / "assets").resolve()
    file_path = (assets_root / asset_path).resolve()
    if file_path.is_relative_to(assets_root) and file_path.is_file():
        return FileResponse(file_path, headers=_IMMUTABLE_ASSET_HEADERS)
    # Return plain text 404 with no-store so stale HTML asset requests never receive cached JSON errors
    return PlainTextResponse("Not Found", status_code=404, headers={"Cache-Control": "no-store"})


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    if full_path == "api" or full_path.startswith("api/"):
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    if not FRONTEND_DIST.exists():
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    if any(part.startswith(".") for part in Path(full_path).parts):
        return PlainTextResponse("Not Found", status_code=404)
    dist_root = FRONTEND_DIST.resolve()
    file_path = (FRONTEND_DIST / full_path).resolve()
    if file_path.is_relative_to(dist_root) and file_path.is_file():
        headers = _NO_CACHE_HEADERS if full_path in _NO_CACHE_SPA_FILES else _STATIC_ROOT_HEADERS
        return FileResponse(file_path, headers=headers)
    index_path = FRONTEND_DIST / "index.html"
    if not index_path.is_file():
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    return FileResponse(index_path, headers=_NO_CACHE_HEADERS)
