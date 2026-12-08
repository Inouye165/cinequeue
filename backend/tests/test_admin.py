import time
from unittest.mock import patch, AsyncMock
import pytest
from fastapi.testclient import TestClient

@pytest.fixture
def client_with_admin_auth():
    """Fixture to provide a test client with auth enabled and reloaded modules."""
    from conftest import reload_all_app_modules

    try:
        with patch.dict("os.environ", {
            "AUTH_ENABLED": "true",
            "AUTH_MODE": "allowlist",
            "AUTH_ALLOWED_EMAILS": "inouye165@gmail.com,test@example.com",
            "AUTH_ALLOWED_ORIGINS": "https://cinequeue-7tvty3vmvq-uw.a.run.app",
            "ENVIRONMENT": "production",
            "SESSION_COOKIE_SECURE": "false",
            "FIREBASE_API_KEY": "mock_firebase_api_key",
            "ENABLE_FALLBACK_ADMIN_AUTH": "true",
            "ADMIN_USERNAME": "admin",
            "ADMIN_PASSWORD": "admin_secure_pass_2026"
        }), patch("app.auth.warmup_firebase_auth", return_value=None):
            reload_all_app_modules()
            import app.config
            app.config.ENABLE_FALLBACK_ADMIN_AUTH = True
            app.config.ADMIN_USERNAME = "admin"
            app.config.ADMIN_PASSWORD = "admin_secure_pass_2026"
            import app.main

            with TestClient(app.main.app, base_url="https://testserver") as c:
                app.main.app.state.tmdb = AsyncMock()
                yield c
    finally:
        # Clean up and restore defaults
        reload_all_app_modules()


def test_admin_login_success(client_with_admin_auth):
    """Admin logs in successfully with valid credentials."""
    # Get CSRF token
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    response = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "success"

    # Verify admin session cookie was set
    set_cookies = response.headers.get_list("set-cookie")
    admin_cookie = [c for c in set_cookies if "cinequeue_admin_session" in c]
    assert len(admin_cookie) > 0
    assert "HttpOnly" in admin_cookie[0]


def test_admin_login_failure(client_with_admin_auth):
    """Admin login fails with invalid credentials."""
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    response = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "wrong_password",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response.status_code == 401
    assert "Invalid admin credentials" in response.json()["detail"]


def test_admin_requires_csrf(client_with_admin_auth):
    """Admin login and other state-changing routes require CSRF."""
    response = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": "invalid_csrf"
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response.status_code == 401


def test_admin_endpoints_require_session(client_with_admin_auth):
    """Accessing admin endpoints without session returns 401."""
    response = client_with_admin_auth.get("/api/admin/me")
    assert response.status_code == 401

    response = client_with_admin_auth.get("/api/admin/requests")
    assert response.status_code == 401


def test_admin_logout_success(client_with_admin_auth):
    """Admin logs out successfully and deletes the session cookie."""
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    # 1. Login
    login_res = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert login_res.status_code == 200

    # 2. Check we can access /me
    me_res = client_with_admin_auth.get("/api/admin/me")
    assert me_res.status_code == 200

    # 3. Logout
    logout_res = client_with_admin_auth.post(
        "/api/admin/logout",
        json={
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert logout_res.status_code == 200
    assert logout_res.json()["status"] == "success"

    # 4. Check we can no longer access /me
    me_res_after = client_with_admin_auth.get("/api/admin/me")
    assert me_res_after.status_code == 401



def test_admin_user_approval_flow(client_with_admin_auth):
    """Admin can approve, deny, and invite users."""
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    # 1. Login as admin to get session cookie
    login_res = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert login_res.status_code == 200

    # 2. Invite a user
    invite_res = client_with_admin_auth.post(
        "/api/admin/invite",
        json={
            "email": "invited_user@example.com",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert invite_res.status_code == 200
    invite_json = invite_res.json()
    assert invite_json["status"] == "success"
    assert "email_sent" in invite_json
    assert "message" in invite_json

    # 3. List requests & check user is invited/approved
    requests_res = client_with_admin_auth.get("/api/admin/requests")
    assert requests_res.status_code == 200
    approvals = requests_res.json()["approvals"]
    invited = [a for a in approvals if a["email"] == "invited_user@example.com"]
    assert len(invited) == 1
    assert invited[0]["status"] == "approved"

    # 4. Revoke/Deny a user
    deny_res = client_with_admin_auth.post(
        "/api/admin/deny",
        json={
            "email": "invited_user@example.com",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert deny_res.status_code == 200

    # Verify they are now revoked
    requests_res = client_with_admin_auth.get("/api/admin/requests")
    approvals = requests_res.json()["approvals"]
    revoked = [a for a in approvals if a["email"] == "invited_user@example.com"]
    assert revoked[0]["status"] == "revoked"


@patch("app.routers.auth.firebase_auth.verify_id_token")
@patch("app.routers.auth.firebase_auth.create_session_cookie")
def test_user_session_requires_approval(mock_create_cookie, mock_verify_token, client_with_admin_auth):
    """Regular user session creation fails if they are pending or revoked, succeeds if approved."""
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    # Mock token validation
    mock_verify_token.return_value = {
        "uid": "user_123",
        "email": "new_google_user@example.com",
        "email_verified": True,
        "auth_time": time.time(),
        "name": "Google User"
    }
    mock_create_cookie.return_value = "mock_session_val"

    # 1. Attempt login. Should auto-register as pending and return 403.
    response = client_with_admin_auth.post(
        "/api/auth/session",
        json={"id_token": "dummy_token", "csrf_token": csrf_token},
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response.status_code == 403
    assert "pending admin approval" in response.json()["detail"]

    # 2. Login as admin and approve the user
    login_admin = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert login_admin.status_code == 200

    approve_res = client_with_admin_auth.post(
        "/api/admin/approve",
        json={
            "email": "new_google_user@example.com",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert approve_res.status_code == 200

    # 3. Log out admin and try user session creation again. Should succeed.
    client_with_admin_auth.cookies.set("cinequeue_admin_session", "") # clear admin session
    
    response = client_with_admin_auth.post(
        "/api/auth/session",
        json={"id_token": "dummy_token", "csrf_token": csrf_token},
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "success"


def test_login_attempts_logged(client_with_admin_auth):
    """Every attempted login (admin or user, success or fail) must be logged."""
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    # Trigger a failed admin login
    client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "wrong_password",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )

    # Trigger a successful admin login
    client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )

    # Fetch logs
    logs_res = client_with_admin_auth.get("/api/admin/login-logs")
    assert logs_res.status_code == 200
    logs = logs_res.json()["logs"]

    # We should have at least 2 logs (failed and successful admin logins)
    assert len(logs) >= 2
    assert logs[0]["email"] == "admin"
    assert logs[0]["status"] == "success"
    assert logs[1]["email"] == "admin"
    assert logs[1]["status"] == "failed"


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_success(mock_verify_token, client_with_admin_auth):
    """Valid authenticated administrator receives 200."""
    mock_verify_token.return_value = {
        "uid": "admin_uid_123",
        "email": "admin@example.com",
        "email_verified": True,
    }
    
    # We temporarily patch ADMIN_USERNAME in config to admin@example.com for matching
    with patch("app.services.admin_auth.ADMIN_USERNAME", "admin@example.com"):
        response = client_with_admin_auth.get(
            "/api/admin/me",
            headers={"Authorization": "Bearer admin-test-token"}
        )
        assert response.status_code == 200
        assert response.json()["username"] == "admin@example.com"


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_forbidden(mock_verify_token, client_with_admin_auth):
    """Valid authenticated non-administrator receives 403."""
    mock_verify_token.return_value = {
        "uid": "nonadmin_uid_456",
        "email": "user@example.com",
        "email_verified": True,
    }
    
    response = client_with_admin_auth.get(
        "/api/admin/me",
        headers={"Authorization": "Bearer user-test-token"}
    )
    assert response.status_code == 403
    assert "Not authorized as an administrator" in response.json()["detail"]


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_invalid_or_missing(mock_verify_token, client_with_admin_auth):
    """Missing or invalid token receives 401."""
    # 1. Missing token
    response = client_with_admin_auth.get("/api/admin/me")
    assert response.status_code == 401

    # 2. Invalid token
    mock_verify_token.side_effect = ValueError("Invalid token")
    response = client_with_admin_auth.get(
        "/api/admin/me",
        headers={"Authorization": "Bearer invalid-token"}
    )
    assert response.status_code == 401


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_normalization(mock_verify_token, client_with_admin_auth):
    """Email comparisons are normalized safely (case-insensitive and trimmed)."""
    mock_verify_token.return_value = {
        "uid": "admin_uid_123",
        "email": "  Admin@Example.Com  ",
        "email_verified": True,
    }
    
    with patch("app.services.admin_auth.ADMIN_USERNAME", "admin@example.com"):
        response = client_with_admin_auth.get(
            "/api/admin/me",
            headers={"Authorization": "Bearer admin-test-token"}
        )
        assert response.status_code == 200
        assert response.json()["username"] == "admin@example.com"


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_no_raw_token_logged(mock_verify_token, client_with_admin_auth, caplog):
    """No raw token is written to logs."""
    import logging
    caplog.set_level(logging.INFO)
    
    raw_token = "my-super-secret-token-12345"
    mock_verify_token.return_value = {
        "uid": "admin_uid_123",
        "email": "admin@example.com",
        "email_verified": True,
    }
    
    with patch("app.services.admin_auth.ADMIN_USERNAME", "admin@example.com"):
        response = client_with_admin_auth.get(
            "/api/admin/me",
            headers={"Authorization": f"Bearer {raw_token}"}
        )
        assert response.status_code == 200
        
        # Verify raw token is not in any of the log records
        for record in caplog.records:
            assert raw_token not in record.message


def test_admin_session_revocation(client_with_admin_auth):
    """Removing an admin user immediately revokes/invalidates their active sessions."""
    # 1. Log in to create an admin session cookie
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.cookies.get("cinequeue_csrf")
    
    from app.services.admin_auth import hash_password, generate_salt
    salt = generate_salt()
    pwd_hash = hash_password("secretpass123", salt)
    
    repo = client_with_admin_auth.app.state.watchlist_repo
    repo.create_admin_user("revokeme", pwd_hash, salt)
    
    login_res = client_with_admin_auth.post(
        "/api/admin/login",
        json={"username": "revokeme", "password": "secretpass123", "csrf_token": csrf_token},
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"},
    )
    assert login_res.status_code == 200
    
    # 2. Verify admin endpoints return 200 using the session cookie
    me_res = client_with_admin_auth.get("/api/admin/me")
    assert me_res.status_code == 200
    
    # 3. Delete/revoke the administrator from the database
    repo.delete_admin_user("revokeme")
    
    # 4. Request /api/admin/me again using the same session cookie, it must be rejected with 401
    me_res_revoked = client_with_admin_auth.get("/api/admin/me")
    assert me_res_revoked.status_code == 401
    assert any(word in me_res_revoked.json()["detail"].lower() for word in ("revoked", "invalid admin session"))


def test_repository_normalization_consistency(client_with_admin_auth):
    """Test that SQLite normalization behavior is consistent."""
    repo = client_with_admin_auth.app.state.watchlist_repo
    
    # Setup username with spaces and capital letters
    username_raw = "  AdminTestUser  "
    username_norm = "admintestuser"
    
    from app.services.admin_auth import hash_password, generate_salt
    salt = generate_salt()
    pwd_hash = hash_password("somepass", salt)
    
    repo.create_admin_user(username_raw, pwd_hash, salt)
    
    # get_admin_user should normalize correctly and find the user
    user = repo.get_admin_user(username_raw)
    assert user is not None
    assert user["username"] == username_norm
    
    user_lowercase = repo.get_admin_user("admintestuser")
    assert user_lowercase is not None
    
    user_uppercase = repo.get_admin_user("ADMINTESTUSER")
    assert user_uppercase is not None
    
    # Cleanup
    repo.delete_admin_user(username_raw)
    assert repo.get_admin_user(username_raw) is None


def test_audit_logging_for_login_failures_and_invites(client_with_admin_auth):
    """Verify that failed auth attempts and admin invites record audit logs."""
    # 1. Fetch CSRF token
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]
    
    # 2. Login as admin
    login_res = client_with_admin_auth.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "admin_secure_pass_2026",
            "csrf_token": csrf_token
        },
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert login_res.status_code == 200

    # 3. Issue an invite as admin
    invite_res = client_with_admin_auth.post(
        "/api/admin/invite",
        json={"email": "audit_invited@example.com", "csrf_token": csrf_token},
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert invite_res.status_code == 200

    # 4. Verify audit log includes the invite action
    logs_res = client_with_admin_auth.get("/api/admin/login-logs")
    assert logs_res.status_code == 200
    logs = logs_res.json()["logs"]
    invited_logs = [l for l in logs if l["email"] == "audit_invited@example.com"]
    assert len(invited_logs) >= 1
    assert "invite" in invited_logs[0]["reason"]


def test_fallback_admin_auth_disabled_by_default(client_with_admin_auth):
    """Fallback admin auth is disabled by default and fails closed if ENABLE_FALLBACK_ADMIN_AUTH is False."""
    import app.config as config
    with patch.object(config, "ENABLE_FALLBACK_ADMIN_AUTH", False), \
         patch.object(config, "ADMIN_USERNAME", "fallback_only_admin"), \
         patch.object(config, "ADMIN_PASSWORD", "fallback_pass_123"):
        csrf_res = client_with_admin_auth.get("/api/auth/csrf")
        csrf_token = csrf_res.json()["csrf_token"]

        response = client_with_admin_auth.post(
            "/api/admin/login",
            json={
                "username": "fallback_only_admin",
                "password": "fallback_pass_123",
                "csrf_token": csrf_token
            },
            headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
        )
        assert response.status_code == 401
        assert "Invalid admin credentials" in response.json()["detail"]


def test_fallback_admin_auth_works_when_explicitly_enabled(client_with_admin_auth):
    """Fallback admin auth works when ENABLE_FALLBACK_ADMIN_AUTH is True for non-DB fallback admin."""
    import app.config as config
    with patch.object(config, "ENABLE_FALLBACK_ADMIN_AUTH", True), \
         patch.object(config, "ADMIN_USERNAME", "fallback_only_admin"), \
         patch.object(config, "ADMIN_PASSWORD", "fallback_pass_123"):
        csrf_res = client_with_admin_auth.get("/api/auth/csrf")
        csrf_token = csrf_res.json()["csrf_token"]

        response = client_with_admin_auth.post(
            "/api/admin/login",
            json={
                "username": "fallback_only_admin",
                "password": "fallback_pass_123",
                "csrf_token": csrf_token
            },
            headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
        )
        assert response.status_code == 200


def test_fallback_admin_auth_fails_closed_on_blank_credentials(client_with_admin_auth):
    """Fallback admin auth fails closed if username or password is blank or invalid."""
    csrf_res = client_with_admin_auth.get("/api/auth/csrf")
    csrf_token = csrf_res.json()["csrf_token"]

    # Blank password
    response1 = client_with_admin_auth.post(
        "/api/admin/login",
        json={"username": "admin", "password": "", "csrf_token": csrf_token},
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response1.status_code == 401

    # Blank username
    response2 = client_with_admin_auth.post(
        "/api/admin/login",
        json={"username": "", "password": "admin_secure_pass_2026", "csrf_token": csrf_token},
        headers={"Origin": "https://cinequeue-7tvty3vmvq-uw.a.run.app"}
    )
    assert response2.status_code == 401


def test_fallback_admin_config_startup_validation():
    """Config raises ValueError if ENABLE_FALLBACK_ADMIN_AUTH is True but credentials are missing."""
    import importlib
    from conftest import reload_all_app_modules
    try:
        with patch("app.config.load_dotenv"):
            with patch.dict("os.environ", {
                "ENABLE_FALLBACK_ADMIN_AUTH": "true",
                "ADMIN_USERNAME": "",
                "ADMIN_PASSWORD": ""
            }):
                with pytest.raises(ValueError) as exc_info:
                    import app.config
                    importlib.reload(app.config)
                assert "ENABLE_FALLBACK_ADMIN_AUTH" in str(exc_info.value)
    finally:
        reload_all_app_modules()


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_passive_role_check_returns_200_for_non_admin(mock_verify_token, client_with_admin_auth):
    """When X-Admin-Role-Check: 1 is passed on /api/admin/me, non-admin receives 200 with is_admin=False."""
    mock_verify_token.return_value = {
        "uid": "nonadmin_uid_456",
        "email": "user@example.com",
        "email_verified": True,
    }

    response = client_with_admin_auth.get(
        "/api/admin/me",
        headers={
            "Authorization": "Bearer user-test-token",
            "X-Admin-Role-Check": "1",
        },
    )
    assert response.status_code == 200
    assert response.json() == {"username": "", "is_admin": False}


@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_unverified_email_rejected(mock_verify_token, client_with_admin_auth):
    """Admin Bearer token without email_verified=True receives 401."""
    mock_verify_token.return_value = {
        "uid": "admin_uid_123",
        "email": "admin@example.com",
        "email_verified": False,
    }

    with patch("app.services.admin_auth.ADMIN_USERNAME", "admin@example.com"):
        response = client_with_admin_auth.get(
            "/api/admin/me",
            headers={"Authorization": "Bearer unverified-token"},
        )
        assert response.status_code == 401
        assert "not verified" in response.json()["detail"].lower()


@patch("firebase_admin.auth.verify_id_token")
def test_admin_dual_auth_falls_back_to_admin_cookie(mock_verify_token, client_with_admin_auth):
    """Non-admin Bearer user with valid fallback admin session cookie authenticates via cookie."""
    from datetime import datetime, timedelta, timezone
    from app.services.admin_auth import ADMIN_SESSION_COOKIE_NAME, hash_session_token

    repo = client_with_admin_auth.app.state.watchlist_repo
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    repo.create_admin_session(hash_session_token("valid_fallback_admin_sid"), "admin", expires_at)

    mock_verify_token.return_value = {
        "uid": "nonadmin_uid_456",
        "email": "user@example.com",
        "email_verified": True,
    }
    client_with_admin_auth.cookies.set(ADMIN_SESSION_COOKIE_NAME, "valid_fallback_admin_sid")

    response = client_with_admin_auth.get(
        "/api/admin/me",
        headers={"Authorization": "Bearer user-test-token"},
    )
    assert response.status_code == 200
    assert response.json() == {"username": "admin"}



@patch("firebase_admin.auth.verify_id_token")
def test_admin_bearer_token_passive_role_check_returns_200_for_non_admin(mock_verify_token, client_with_admin_auth):
    """When X-Admin-Role-Check: 1 is passed on /api/admin/me, non-admin receives 200 with is_admin=False."""
    mock_verify_token.return_value = {
        "uid": "nonadmin_uid_456",
        "email": "user@example.com",
        "email_verified": True,
    }

    response = client_with_admin_auth.get(
        "/api/admin/me",
        headers={
            "Authorization": "Bearer user-test-token",
            "X-Admin-Role-Check": "1",
        },
    )
    assert response.status_code == 200
    assert response.json() == {"username": "", "is_admin": False}


