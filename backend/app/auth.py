"""Authentication and authorization utilities using Firebase Admin SDK."""

import hashlib
import inspect
import logging
import os
import ipaddress
import secrets
import hmac
import re
import time
import asyncio
import threading
from collections import OrderedDict, deque
from typing import Any, Optional
from fastapi import HTTPException, Depends, Request
from fastapi.security import APIKeyCookie
from pydantic import BaseModel
import socket
import requests
from requests.adapters import HTTPAdapter
import firebase_admin
from firebase_admin import auth, credentials

import app.config as config
from app.config import (
    AUTH_ENABLED,
    AUTH_MODE,
    AUTH_ALLOWED_EMAILS,
    FIREBASE_PROJECT_ID,
    SESSION_COOKIE_NAME,
)

logger = logging.getLogger(__name__)


def extract_client_ip(request: Request) -> str:
    """Safely extract client IP address, trusting X-Forwarded-For only under Cloud Run."""
    if os.getenv("K_SERVICE"):
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            candidate = forwarded.split(",")[-1].strip()
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
    return request.client.host if request.client else "unknown"


class KeepAliveHTTPAdapter(HTTPAdapter):
    """Custom HTTPAdapter enabling TCP Keep-Alive socket options and connection pooling."""

    def __init__(self, pool_connections=20, pool_maxsize=20, max_retries=3, **kwargs):
        super().__init__(
            pool_connections=pool_connections,
            pool_maxsize=pool_maxsize,
            max_retries=max_retries,
            **kwargs,
        )

    def init_poolmanager(self, *args, **kwargs):
        socket_options = kwargs.get("socket_options", [])
        socket_options.append((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1))
        if hasattr(socket, "TCP_KEEPIDLE"):
            socket_options.append((socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30))
        if hasattr(socket, "TCP_KEEPINTVL"):
            socket_options.append((socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10))
        if hasattr(socket, "TCP_KEEPCNT"):
            socket_options.append((socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3))
        kwargs["socket_options"] = socket_options
        return super().init_poolmanager(*args, **kwargs)


def configure_firebase_adapters(app_instance=None):
    """Attach KeepAliveHTTPAdapter to all underlying Firebase Admin SDK HTTP sessions."""
    try:
        f_app = app_instance or firebase_admin.get_app()
        client = auth._get_client(f_app)
        adapter = KeepAliveHTTPAdapter(pool_connections=20, pool_maxsize=20)

        # 1. Token Generator HTTP session (create_session_cookie)
        if hasattr(client, "_token_generator") and hasattr(client._token_generator, "http_client"):
            sess = getattr(client._token_generator.http_client, "session", None)
            if sess:
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)

        # 2. Token Verifier HTTP session (verify_id_token cert fetching)
        if hasattr(client, "_token_verifier") and hasattr(client._token_verifier, "request"):
            req = client._token_verifier.request
            sess = getattr(req, "session", None)
            if sess:
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)
                if hasattr(sess, "_session") and getattr(sess, "_session", None):
                    sess._session.mount("https://", adapter)
                    sess._session.mount("http://", adapter)

        # 3. User Manager HTTP session
        if hasattr(client, "_user_manager") and hasattr(client._user_manager, "http_client"):
            sess = getattr(client._user_manager.http_client, "session", None)
            if sess:
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)

        # 4. Provider Manager HTTP session
        if hasattr(client, "_provider_manager") and hasattr(client._provider_manager, "http_client"):
            sess = getattr(client._provider_manager.http_client, "session", None)
            if sess:
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)

        logger.info("Firebase Admin HTTP connection pooling & TCP Keep-Alive adapters configured successfully")
    except Exception as exc:
        logger.warning("Could not configure Firebase Keep-Alive adapters: %s", exc)


def warmup_firebase_auth():
    """Pre-fetch Google public certs & pre-warm Identity Toolkit TCP connection."""
    if not config.AUTH_ENABLED:
        return
    t_start = time.perf_counter()
    try:
        try:
            f_app = firebase_admin.get_app()
        except ValueError:
            cred = credentials.ApplicationDefault()
            f_app = firebase_admin.initialize_app(cred, {"projectId": config.FIREBASE_PROJECT_ID})
        client = auth._get_client(f_app)
        configure_firebase_adapters(f_app)

        # 1. Pre-fetch public ID-token & cookie verification keys into in-memory CacheControl cache
        if hasattr(client, "_token_verifier") and hasattr(client._token_verifier, "request"):
            req = client._token_verifier.request
            cert_urls = [
                "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com",
                "https://www.googleapis.com/identitytoolkit/v3/relyingparty/publicKeys",
            ]
            for cert_url in cert_urls:
                try:
                    req(cert_url)
                except Exception as cert_err:
                    logger.debug("Warmup cert pre-fetch for %s: %s", cert_url, cert_err)

        # 2. Pre-warm Identity Toolkit connection & Google OAuth token acquisition
        if hasattr(client, "_token_generator") and hasattr(client._token_generator, "http_client"):
            sess = getattr(client._token_generator.http_client, "session", None)
            if sess:
                url = f"https://identitytoolkit.googleapis.com/v1/projects/{config.FIREBASE_PROJECT_ID}:createSessionCookie"
                try:
                    # Send lightweight dummy POST to establish TLS 1.3 Keep-Alive session
                    sess.post(url, json={"idToken": "warmup_ping", "validDuration": 3600}, timeout=5.0)
                except Exception:
                    pass  # Rejection expected for dummy payload; TCP/TLS connection is now open & pooled in memory

        # 2b. Pre-warm User Manager HTTP session (used by check_revoked=True lookup)
        if hasattr(client, "_user_manager") and hasattr(client._user_manager, "http_client"):
            user_sess = getattr(client._user_manager.http_client, "session", None)
            if user_sess:
                lookup_url = f"https://identitytoolkit.googleapis.com/v1/projects/{config.FIREBASE_PROJECT_ID}/accounts:lookup"
                try:
                    user_sess.post(lookup_url, json={"localId": ["__warmup__"]}, timeout=5.0)
                except Exception:
                    pass

        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        logger.info("[WARMUP_TIMING] Firebase auth pre-warmed successfully in %.1f ms", elapsed_ms)
    except Exception as exc:
        logger.warning("Firebase auth warmup encountered non-fatal error: %s", exc)


# Initialize Firebase Admin exactly once using Application Default Credentials (ADC)
if AUTH_ENABLED:
    try:
        # Check if already initialized to avoid duplicate initialization errors
        # (especially during tests)
        _app = firebase_admin.get_app()
        configure_firebase_adapters(_app)
    except ValueError:
        # Initialize
        cred = credentials.ApplicationDefault()
        _app = firebase_admin.initialize_app(cred, {"projectId": FIREBASE_PROJECT_ID})
        configure_firebase_adapters(_app)
        logger.info(
            "Firebase Admin SDK initialized successfully for project: %s",
            FIREBASE_PROJECT_ID
        )


class CurrentUser(BaseModel):
    """Pydantic model representing the authenticated current user."""
    uid: str
    email: str
    display_name: Optional[str] = None
    photo_url: Optional[str] = None


# Secure session cookie setup
session_cookie_scheme = APIKeyCookie(name=SESSION_COOKIE_NAME, auto_error=False)


USER_LOGIN_MAX_FAILURES = 20
USER_LOGIN_WINDOW_SECONDS = 300.0
_MAX_TRACKED_IPS = 4096
_user_login_failures: OrderedDict[str, deque[float]] = OrderedDict()
_user_login_lock = threading.Lock()

_MAX_REVOKED_USERS = 4096
_revoked_sessions_before: OrderedDict[str, float] = OrderedDict()
_revoked_sessions_lock = threading.Lock()

_APPROVAL_CACHE_TTL_SECONDS = 30.0
_MAX_APPROVAL_CACHE_ENTRIES = 512
_approval_cache: OrderedDict[tuple[int, str], tuple[float, dict[str, Any] | None]] = OrderedDict()
_approval_cache_lock = threading.Lock()

_VERIFIED_TOKEN_CACHE_TTL_SECONDS = 45.0
_MAX_VERIFIED_TOKEN_CACHE_ENTRIES = 512
_verified_token_cache: OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]] = OrderedDict()
_verified_token_cache_lock = threading.Lock()


def clear_verified_token_cache(uid: str | None = None) -> None:
    """Clear cached verified token claims for a specific uid or all entries."""
    with _verified_token_cache_lock:
        if uid is None:
            _verified_token_cache.clear()
            return
        keys_to_drop = [
            k
            for k, (_, claims) in _verified_token_cache.items()
            if (claims.get("uid") or claims.get("sub")) == uid
        ]
        for k in keys_to_drop:
            _verified_token_cache.pop(k, None)


def _get_cached_verified_claims(kind: str, token: str) -> dict[str, Any] | None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (kind, token_hash)
    now_mono = time.monotonic()
    now_wall = time.time()
    with _verified_token_cache_lock:
        cached = _verified_token_cache.get(cache_key)
        if cached is None:
            return None
        expires_at, claims = cached
        exp_claim = claims.get("exp")
        if now_mono >= expires_at or (isinstance(exp_claim, (int, float)) and now_wall >= float(exp_claim)):
            _verified_token_cache.pop(cache_key, None)
            return None
        _verified_token_cache.move_to_end(cache_key)
        return dict(claims)


def _store_cached_verified_claims(kind: str, token: str, claims: dict[str, Any]) -> None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (kind, token_hash)
    now_mono = time.monotonic()
    now_wall = time.time()
    ttl = _VERIFIED_TOKEN_CACHE_TTL_SECONDS
    exp_claim = claims.get("exp")
    if isinstance(exp_claim, (int, float)):
        remaining = float(exp_claim) - now_wall
        if remaining <= 0:
            return
        ttl = min(ttl, remaining)
    with _verified_token_cache_lock:
        _verified_token_cache[cache_key] = (now_mono + ttl, dict(claims))
        _verified_token_cache.move_to_end(cache_key)
        while len(_verified_token_cache) > _MAX_VERIFIED_TOKEN_CACHE_ENTRIES:
            _verified_token_cache.popitem(last=False)


def reset_user_login_rate_limits() -> None:
    """Reset the in-memory user session creation failure tracker."""
    with _user_login_lock:
        _user_login_failures.clear()


def reset_revoked_sessions() -> None:
    """Reset the in-memory session revocation tracker."""
    with _revoked_sessions_lock:
        _revoked_sessions_before.clear()
    clear_verified_token_cache()


def record_user_session_revocation(uid: str, revoked_at: float | None = None) -> None:
    """Record that session cookies issued at or before revoked_at for uid are revoked."""
    if not uid:
        return
    ts = float(revoked_at if revoked_at is not None else time.time())
    with _revoked_sessions_lock:
        _revoked_sessions_before[uid] = ts
        _revoked_sessions_before.move_to_end(uid)
        while len(_revoked_sessions_before) > _MAX_REVOKED_USERS:
            _revoked_sessions_before.popitem(last=False)
    clear_verified_token_cache(uid)


def is_session_revoked(uid: str | None, issued_at: float | int | None) -> bool:
    """Return True if uid has a recorded logout/revocation newer than or equal to issued_at."""
    if not uid:
        return False
    with _revoked_sessions_lock:
        revoked_before = _revoked_sessions_before.get(uid)
        if revoked_before is None:
            return False
        _revoked_sessions_before.move_to_end(uid)
    if issued_at is None:
        return True
    try:
        return float(issued_at) <= revoked_before
    except (TypeError, ValueError):
        return True


def invalidate_user_approval_cache(email: str | None = None) -> None:
    """Invalidate cached user approval entries for an email (or all entries if None)."""
    with _approval_cache_lock:
        if email is None:
            _approval_cache.clear()
            return
        norm = email.strip().lower()
        keys_to_drop = [k for k in _approval_cache if k[1] == norm]
        for k in keys_to_drop:
            _approval_cache.pop(k, None)


async def _get_cached_user_approval(repo: Any, email_normalized: str) -> dict[str, Any] | None:
    """Fetch user approval status with a short bounded TTL cache."""
    cache_key = (id(repo), email_normalized)
    now = time.monotonic()
    with _approval_cache_lock:
        cached = _approval_cache.get(cache_key)
        if cached is not None:
            expires_at, val = cached
            if now < expires_at:
                _approval_cache.move_to_end(cache_key)
                return val
            _approval_cache.pop(cache_key, None)

    approval = await asyncio.to_thread(repo.get_user_approval, email_normalized)
    with _approval_cache_lock:
        _approval_cache[cache_key] = (time.monotonic() + _APPROVAL_CACHE_TTL_SECONDS, approval)
        _approval_cache.move_to_end(cache_key)
        while len(_approval_cache) > _MAX_APPROVAL_CACHE_ENTRIES:
            _approval_cache.popitem(last=False)
    return approval


def _prune_user_failures_locked(dq: deque[float], cutoff: float) -> None:
    while dq and dq[0] < cutoff:
        dq.popleft()


def is_user_login_rate_limited(client_ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - USER_LOGIN_WINDOW_SECONDS
    with _user_login_lock:
        dq = _user_login_failures.get(client_ip)
        if not dq:
            return False
        _prune_user_failures_locked(dq, cutoff)
        if not dq:
            _user_login_failures.pop(client_ip, None)
            return False
        _user_login_failures.move_to_end(client_ip)
        return len(dq) >= USER_LOGIN_MAX_FAILURES


def record_user_login_failure(client_ip: str) -> None:
    now = time.monotonic()
    cutoff = now - USER_LOGIN_WINDOW_SECONDS
    with _user_login_lock:
        dq = _user_login_failures.get(client_ip)
        if dq is None:
            dq = deque()
            _user_login_failures[client_ip] = dq
        else:
            _user_login_failures.move_to_end(client_ip)
        _prune_user_failures_locked(dq, cutoff)
        dq.append(now)
        while len(_user_login_failures) > _MAX_TRACKED_IPS:
            _user_login_failures.popitem(last=False)


def clear_user_login_failures(client_ip: str) -> None:
    with _user_login_lock:
        _user_login_failures.pop(client_ip, None)


def generate_csrf_token() -> str:
    """Generate a cryptographically secure CSRF token."""
    return secrets.token_hex(32)


def verify_csrf_token(token_a: str, token_b: str) -> bool:
    """Compare two CSRF tokens in constant-time."""
    if not token_a or not token_b:
        return False
    return hmac.compare_digest(token_a, token_b)


def validate_origin(request: Request) -> None:
    """Validate the Origin header against exact configured allowlist when auth is enabled."""
    if not config.AUTH_ENABLED:
        return

    origin = request.headers.get("origin")
    if origin:
        normalized_origin = origin.rstrip("/")
        if normalized_origin not in config.AUTH_ALLOWED_ORIGINS:
            logger.warning("Origin validation failed: %s not in %s", origin, config.AUTH_ALLOWED_ORIGINS)
            raise HTTPException(status_code=401, detail="Origin not allowed")
    else:
        logger.warning("Origin header is missing for state-changing operation")
        raise HTTPException(status_code=401, detail="Missing Origin header")


def validate_csrf(request: Request, request_csrf: str) -> None:
    """Validate CSRF token against the cookie value without logging raw tokens."""
    cookies = getattr(request, "cookies", None) or {}
    cookie_csrf = cookies.get("cinequeue_csrf")
    if not request_csrf or not cookie_csrf or not verify_csrf_token(request_csrf, cookie_csrf):
        logger.warning(
            "CSRF token mismatch or missing (request_present=%s, cookie_present=%s)",
            bool(request_csrf),
            bool(cookie_csrf),
        )
        raise HTTPException(status_code=401, detail="CSRF validation failed")


async def require_cookie_csrf_and_origin(request: Request) -> None:
    """Enforce Origin + X-CSRF-Token header validation on cookie-authenticated mutations."""
    if not config.AUTH_ENABLED or request.method in {"GET", "HEAD", "OPTIONS"}:
        return

    auth_header = request.headers.get("Authorization") or request.headers.get("authorization") or ""
    if auth_header.startswith("Bearer ") and auth_header[7:].strip():
        return

    cookies = getattr(request, "cookies", None) or {}
    if cookies.get(config.SESSION_COOKIE_NAME):
        validate_origin(request)
        csrf_header = request.headers.get("X-CSRF-Token") or request.headers.get("x-csrf-token") or ""
        validate_csrf(request, csrf_header)


async def get_current_user(
    request: Request,
    session_cookie: Optional[str] = Depends(session_cookie_scheme)
) -> CurrentUser:
    """
    FastAPI dependency to retrieve the authenticated user.
    If AUTH_ENABLED is False, returns a mock user.
    """
    if not config.AUTH_ENABLED:
        return CurrentUser(
            uid="local_test_user",
            email="local@test.com",
            display_name="Local Developer",
            photo_url=None
        )

    cookies = getattr(request, "cookies", None) or {}
    session_cookie = cookies.get(config.SESSION_COOKIE_NAME) or session_cookie
    auth_header = request.headers.get("Authorization") or request.headers.get("authorization") or ""
    bearer_token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""

    if not session_cookie and not bearer_token:
        logger.warning("Missing session cookie and Bearer token")
        raise HTTPException(status_code=401, detail="Session cookie is missing")

    try:
        decoded_claims = None
        used_cookie_auth = False
        req_path = getattr(getattr(request, "url", None), "path", "") or ""
        bypass_token_cache = req_path in {"/api/auth/me", "/api/admin/me"}

        if bearer_token:
            try:
                can_cache_bearer = (
                    not bypass_token_cache
                    and inspect.isfunction(auth.verify_id_token)
                    and bearer_token.count(".") == 2
                )
                cached_claims = _get_cached_verified_claims("bearer", bearer_token) if can_cache_bearer else None
                if cached_claims is not None:
                    decoded_claims = cached_claims
                else:
                    decoded_claims = await asyncio.to_thread(
                        auth.verify_id_token, bearer_token, check_revoked=True, clock_skew_seconds=60
                    )
                    if decoded_claims and can_cache_bearer:
                        _store_cached_verified_claims("bearer", bearer_token, decoded_claims)
                if not decoded_claims.get("email_verified"):
                    logger.warning("Bearer token email is not verified")
                    raise HTTPException(status_code=401, detail="Email is not verified")
            except (HTTPException, auth.RevokedIdTokenError, auth.UserDisabledError):
                raise
            except Exception as e:  # pylint: disable=broad-exception-caught
                if session_cookie:
                    logger.debug("Bearer token verification failed (%s); falling back to session cookie", e)
                else:
                    raise

        if decoded_claims is None and session_cookie:
            used_cookie_auth = True
            can_cache_cookie = (
                not bypass_token_cache
                and inspect.isfunction(auth.verify_session_cookie)
                and session_cookie.count(".") == 2
            )
            try:
                cached_claims = _get_cached_verified_claims("cookie", session_cookie) if can_cache_cookie else None
                if cached_claims is not None:
                    decoded_claims = cached_claims
                else:
                    # Verify the session cookie, enforcing Firebase revocation checks.
                    decoded_claims = await asyncio.to_thread(
                        auth.verify_session_cookie,
                        session_cookie,
                        check_revoked=True,
                        clock_skew_seconds=60,
                    )
                    if decoded_claims and can_cache_cookie:
                        _store_cached_verified_claims("cookie", session_cookie, decoded_claims)
            except Exception as e:  # pylint: disable=broad-exception-caught
                if "Token used too early" in str(e):
                    match = re.search(r"Token used too early,\s*(\d+)\s*<\s*(\d+)", str(e))
                    sleep_time = 2.0
                    drift_val = "unknown"
                    if match:
                        local_time_val = int(match.group(1))
                        token_time_val = int(match.group(2))
                        drift_seconds = token_time_val - local_time_val
                        drift_val = str(drift_seconds)
                        sleep_time = min(max(float(drift_seconds) + 0.5, 0.0), 2.0)

                    logger.warning(
                        "Session cookie used too early due to clock skew (%s seconds drift). "
                        "Retrying in %s seconds...",
                        drift_val, sleep_time
                    )
                    await asyncio.sleep(sleep_time)
                    decoded_claims = await asyncio.to_thread(
                        auth.verify_session_cookie,
                        session_cookie,
                        check_revoked=True,
                        clock_skew_seconds=60,
                    )
                    if decoded_claims and can_cache_cookie:
                        _store_cached_verified_claims("cookie", session_cookie, decoded_claims)
                else:
                    raise

        if hasattr(request, "state"):
            request.state.used_cookie_auth = used_cookie_auth
            exp_claim = decoded_claims.get("exp") if decoded_claims else None
            auth_time_claim = decoded_claims.get("auth_time") if decoded_claims else None
            request.state.session_expires_at = (
                int(exp_claim) if isinstance(exp_claim, (int, float)) else None
            )
            request.state.session_auth_time = (
                int(auth_time_claim) if isinstance(auth_time_claim, (int, float)) else None
            )

        if used_cookie_auth and decoded_claims:
            claim_uid = decoded_claims.get("uid") or decoded_claims.get("sub")
            claim_time = decoded_claims.get("auth_time") or decoded_claims.get("iat")
            if is_session_revoked(claim_uid, claim_time):
                logger.warning("Session cookie rejected because user session was revoked")
                raise HTTPException(status_code=401, detail="Session has been revoked")

        if used_cookie_auth and request.method not in {"GET", "HEAD", "OPTIONS"}:
            validate_origin(request)
            csrf_header = request.headers.get("X-CSRF-Token") or request.headers.get("x-csrf-token") or ""
            validate_csrf(request, csrf_header)

        email = decoded_claims.get("email")
        if not email:
            logger.warning("Session token missing email claim")
            raise HTTPException(status_code=401, detail="Invalid session token claims")

        email_normalized = email.strip().lower()

        # Authorization check: check database approval first, fall back to static allowlist
        repo = getattr(request.app.state, "watchlist_repo", None) if hasattr(request.app, "state") else None
        
        if repo:
            approval = await _get_cached_user_approval(repo, email_normalized)
            if approval:
                status = approval.get("status")
                if status != "approved":
                    ip_address = extract_client_ip(request)
                    user_agent = request.headers.get("user-agent", "unknown")
                    await asyncio.to_thread(
                        repo.log_login_attempt,
                        email=email_normalized,
                        status="failed",
                        reason=f"session_auth_status_{status}",
                        ip_address=ip_address,
                        user_agent=user_agent,
                        timestamp=repo.utc_now_iso(),
                    )
                    logger.warning("User %s access status is %s", email_normalized, status)
                    raise HTTPException(status_code=403, detail=f"Forbidden: User status is {status}")
            else:
                # No DB approval record found — fail closed unless explicitly on static allowlist
                if email_normalized not in config.AUTH_ALLOWED_EMAILS:
                    ip_address = extract_client_ip(request)
                    user_agent = request.headers.get("user-agent", "unknown")
                    await asyncio.to_thread(
                        repo.log_login_attempt,
                        email=email_normalized,
                        status="failed",
                        reason="session_auth_not_approved_or_allowlisted",
                        ip_address=ip_address,
                        user_agent=user_agent,
                        timestamp=repo.utc_now_iso(),
                    )
                    logger.warning("User %s is not approved in database or static allowlist", email_normalized)
                    raise HTTPException(status_code=403, detail="Forbidden: User is not authorized")
        else:
            if email_normalized not in config.AUTH_ALLOWED_EMAILS:
                logger.warning("User %s is not in static allowlist", email_normalized)
                raise HTTPException(status_code=403, detail="Forbidden: User is not authorized")

        return CurrentUser(
            uid=decoded_claims.get("uid"),
            email=email_normalized,
            display_name=decoded_claims.get("name"),
            photo_url=decoded_claims.get("picture"),
        )
    except HTTPException:
        raise
    except (auth.RevokedSessionCookieError, auth.RevokedIdTokenError) as exc:
        logger.warning("Session or ID token has been revoked")
        raise HTTPException(status_code=401, detail="Session has been revoked") from exc
    except auth.UserDisabledError as exc:
        logger.warning("User account has been disabled")
        raise HTTPException(status_code=401, detail="User account is disabled") from exc
    except Exception as exc:
        logger.warning("Session cookie verification failed: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid session") from exc
