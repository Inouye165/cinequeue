import re
import secrets
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Optional
from fastapi import APIRouter, HTTPException, Query, Request, Response, Depends
from pydantic import BaseModel, Field

import app.config as config
from app.config import (
    ADMIN_SESSION_COOKIE_NAME,
    SESSION_COOKIE_SECURE,
)
from app.auth import validate_csrf, validate_origin, extract_client_ip, invalidate_user_approval_cache
from app.services.admin_auth import (
    verify_password,
    verify_password_async,
    dummy_password_work,
    hash_password,
    hash_session_token,
    generate_salt,
    generate_session_token,
    get_current_admin,
    is_admin_login_rate_limited,
    record_admin_login_failure,
    clear_admin_login_failures,
)
from app.services.email_service import send_invite_email

logger = logging.getLogger(__name__)
_EMAIL_RE = re.compile(r"^[^/\s@]+@[^/\s@]+\.[^/\s@]+$")


def _normalize_valid_email(raw_email: str) -> str:
    normalized = (raw_email or "").strip().lower()
    if not normalized or len(normalized) > 254 or "/" in normalized or ".." in normalized or not _EMAIL_RE.match(normalized):
        raise HTTPException(status_code=400, detail="Invalid email address format")
    return normalized

router = APIRouter(prefix="/api/admin", tags=["admin"])

class AdminLoginRequest(BaseModel):
    username: str = Field(..., max_length=254)
    password: str = Field(..., max_length=1024)
    csrf_token: str = Field(..., max_length=256)

class InviteRequest(BaseModel):
    email: str = Field(..., max_length=254)
    csrf_token: str = Field(..., max_length=256)

class ApprovalActionRequest(BaseModel):
    email: str = Field(..., max_length=254)
    csrf_token: str = Field(..., max_length=256)

class AdminLogoutRequest(BaseModel):
    csrf_token: str = Field(..., max_length=256)

@router.post("/login")
async def admin_login(
    body: AdminLoginRequest,
    request: Request,
    response: Response
) -> dict[str, str]:
    # 1. Origin & CSRF Validation
    validate_origin(request)
    validate_csrf(request, body.csrf_token)

    ip_address = extract_client_ip(request)
    user_agent = request.headers.get("user-agent", "unknown")
    repo = request.app.state.watchlist_repo
    timestamp = repo.utc_now_iso()
    username_normalized = (body.username or "").strip().lower()

    if is_admin_login_rate_limited(ip_address):
        repo.log_login_attempt(
            email=username_normalized or "unknown",
            status="failed",
            reason="rate_limited",
            ip_address=ip_address,
            user_agent=user_agent,
            timestamp=timestamp,
        )
        logger.warning("Admin login rate limited for IP %s", ip_address)
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Please try again later.")

    if (
        not username_normalized
        or "/" in username_normalized
        or "\\" in username_normalized
        or ".." in username_normalized
        or "\x00" in username_normalized
    ):
        await dummy_password_work(body.password)
        record_admin_login_failure(ip_address)
        repo.log_login_attempt(
            email="invalid_username",
            status="failed",
            reason="invalid_username_characters",
            ip_address=ip_address,
            user_agent=user_agent,
            timestamp=timestamp,
        )
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    # 2. Check credentials with constant-time / dummy PBKDF2 defense
    try:
        admin_user = repo.get_admin_user(username_normalized)
    except ValueError:
        admin_user = None
    success = False
    reason = "invalid_credentials"

    if admin_user:
        success = await verify_password_async(body.password, admin_user["password_hash"], admin_user["salt"])
    else:
        await dummy_password_work(body.password)
        if config.ENABLE_FALLBACK_ADMIN_AUTH and config.ADMIN_USERNAME and config.ADMIN_PASSWORD:
            user_match = secrets.compare_digest(
                username_normalized.encode("utf-8"),
                config.ADMIN_USERNAME.strip().lower().encode("utf-8"),
            )
            pass_match = secrets.compare_digest(
                body.password.encode("utf-8"),
                config.ADMIN_PASSWORD.encode("utf-8"),
            )
            if user_match and pass_match:
                success = True

    if not success:
        record_admin_login_failure(ip_address)
        repo.log_login_attempt(
            email=username_normalized or "unknown",
            status="failed",
            reason=reason,
            ip_address=ip_address,
            user_agent=user_agent,
            timestamp=timestamp,
        )
        logger.warning("Admin login failed for user: %s", username_normalized or "<empty>")
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    clear_admin_login_failures(ip_address)

    # 3. Create Admin Session (store SHA-256 hash; return raw token in HttpOnly cookie)
    session_token = generate_session_token()
    expires_at = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    repo.create_admin_session(
        session_id=hash_session_token(session_token),
        username=username_normalized,
        expires_at=expires_at,
    )

    # 4. Log attempt
    repo.log_login_attempt(
        email=username_normalized,
        status="success",
        reason="admin_login",
        ip_address=ip_address,
        user_agent=user_agent,
        timestamp=timestamp,
    )

    # 5. Set secure session cookie
    max_age = 24 * 60 * 60  # 1 day
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        secure=SESSION_COOKIE_SECURE,
        samesite="lax",
        path="/",
        max_age=max_age,
    )

    logger.info("Admin %s logged in successfully", username_normalized)
    return {"status": "success"}

@router.post("/logout")
async def admin_logout(
    body: AdminLogoutRequest,
    request: Request,
    response: Response,
) -> dict[str, str]:
    validate_origin(request)
    validate_csrf(request, body.csrf_token)

    session_cookie = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    if session_cookie:
        repo = request.app.state.watchlist_repo
        repo.delete_admin_session(hash_session_token(session_cookie))

    response.delete_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        path="/",
        secure=SESSION_COOKIE_SECURE,
        samesite="lax",
    )
    return {"status": "success"}

@router.get("/me")
async def admin_me(
    current_admin: str = Depends(get_current_admin)
) -> dict[str, Any]:
    if not current_admin:
        return {"username": "", "is_admin": False}
    return {"username": current_admin}

@router.get("/requests")
async def get_requests(
    request: Request,
    current_admin: str = Depends(get_current_admin)
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    approvals = repo.list_user_approvals()
    return {"approvals": approvals}

@router.post("/approve")
async def approve_request(
    body: ApprovalActionRequest,
    request: Request,
    current_admin: str = Depends(get_current_admin)
) -> dict[str, str]:
    validate_origin(request)
    validate_csrf(request, body.csrf_token)
    email_normalized = _normalize_valid_email(body.email)

    repo = request.app.state.watchlist_repo
    decided_at = repo.utc_now_iso()
    repo.update_user_approval(
        email=email_normalized,
        status="approved",
        decided_at=decided_at,
        decided_by=current_admin,
    )
    invalidate_user_approval_cache(email_normalized)
    logger.info("Admin %s approved user %s", current_admin, email_normalized)
    return {"status": "success"}

@router.post("/deny")
async def deny_request(
    body: ApprovalActionRequest,
    request: Request,
    current_admin: str = Depends(get_current_admin)
) -> dict[str, str]:
    validate_origin(request)
    validate_csrf(request, body.csrf_token)
    email_normalized = _normalize_valid_email(body.email)

    repo = request.app.state.watchlist_repo
    decided_at = repo.utc_now_iso()
    repo.update_user_approval(
        email=email_normalized,
        status="revoked",
        decided_at=decided_at,
        decided_by=current_admin,
    )
    invalidate_user_approval_cache(email_normalized)
    logger.info("Admin %s revoked/denied access for user %s", current_admin, email_normalized)
    return {"status": "success"}

@router.post("/invite")
async def invite_user(
    body: InviteRequest,
    request: Request,
    current_admin: str = Depends(get_current_admin)
) -> dict[str, Any]:
    validate_origin(request)
    validate_csrf(request, body.csrf_token)
    email_normalized = _normalize_valid_email(body.email)

    repo = request.app.state.watchlist_repo
    decided_at = repo.utc_now_iso()
    
    # Check if entry already exists
    existing = repo.get_user_approval(email_normalized)
    if existing:
        repo.update_user_approval(
            email=email_normalized,
            status="approved",
            decided_at=decided_at,
            decided_by=current_admin,
        )
    else:
        repo.create_user_approval(
            email=email_normalized,
            status="approved",
            requested_at=decided_at,
        )
        repo.update_user_approval(
            email=email_normalized,
            status="approved",
            decided_at=decided_at,
            decided_by=current_admin,
        )
    invalidate_user_approval_cache(email_normalized)
    logger.info("Admin %s invited/pre-approved user %s", current_admin, email_normalized)

    # Determine origin/app URL from request headers, validated against AUTH_ALLOWED_ORIGINS
    origin = (request.headers.get("origin") or "").rstrip("/")
    if origin and origin not in config.AUTH_ALLOWED_ORIGINS:
        origin = ""

    email_sent, email_detail = await send_invite_email(
        to_email=email_normalized,
        app_url=origin,
        sender_admin=current_admin,
    )

    ip_address = extract_client_ip(request)
    user_agent = request.headers.get("user-agent", "unknown")
    log_status = "success" if email_sent else "warning"
    log_reason = "invite_email_dispatched" if email_sent else "invite_preapproved_no_email"

    repo.log_login_attempt(
        email=email_normalized,
        status=log_status,
        reason=log_reason,
        ip_address=ip_address,
        user_agent=user_agent,
        timestamp=decided_at,
    )

    msg = email_detail if email_sent else f"User {email_normalized} pre-approved, but invitation email failed to send; check server logs."

    return {
        "status": "success",
        "email": email_normalized,
        "email_sent": email_sent,
        "message": msg,
    }

@router.get("/login-logs")
async def get_login_logs(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    email: Optional[str] = None,
    status: Optional[str] = None,
    reason: Optional[str] = None,
    current_admin: str = Depends(get_current_admin)
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    logs = repo.list_login_logs(limit=limit, email=email, status=status, reason=reason)
    return {"logs": logs}


# -- Agent Decisions Admin Endpoints -----------------------------------------

class SaveDecisionConfigRequest(BaseModel):
    config: dict[str, Any]
    change_note: str = Field(default="Updated decision configuration", max_length=500)


class SavePromptVersionRequest(BaseModel):
    system_instruction_template: str = Field(..., max_length=16000)
    wording_instruction: str = Field(..., max_length=4000)
    change_note: str = Field(default="Updated wording instruction", max_length=500)


class PreviewDecisionRequest(BaseModel):
    user_id: str = Field(default="preview_user", max_length=128)
    weather_condition: Optional[str] = Field(default="Rain", max_length=128)
    significant_alert: Optional[str] = Field(default=None, max_length=500)
    monitored_title_update: Optional[str] = Field(default="Spider-Man", max_length=300)
    is_streaming_arrival: bool = True
    trivia_fact: Optional[str] = Field(default=None, max_length=1000)
    major_news_title: Optional[str] = Field(default=None, max_length=300)
    user_interest_score: float = 0.85
    random_seed: Optional[int] = 42


def _validate_cookie_csrf(request: Request) -> None:
    """Validate Origin and X-CSRF-Token header when state-changing admin routes use cookie authentication."""
    headers = getattr(request, "headers", None) or {}
    cookies = getattr(request, "cookies", None) or {}
    used_cookie = getattr(getattr(request, "state", None), "used_admin_cookie_auth", None)
    if used_cookie is False:
        return
    auth_header = headers.get("Authorization") or headers.get("authorization") or ""
    has_non_empty_bearer = auth_header.startswith("Bearer ") and bool(auth_header[7:].strip())
    has_admin_cookie = bool(cookies.get(config.ADMIN_SESSION_COOKIE_NAME) or cookies.get(ADMIN_SESSION_COOKIE_NAME))
    if used_cookie is True or (not has_non_empty_bearer and has_admin_cookie):
        validate_origin(request)
        csrf_header = headers.get("X-CSRF-Token") or headers.get("x-csrf-token") or ""
        validate_csrf(request, csrf_header)


@router.get("/agent/decision-logs")
async def get_agent_decision_logs(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0, le=10_000),
    user_id: Optional[str] = None,
    candidate_type: Optional[str] = None,
    fallback_only: bool = False,
    model: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    return repo.list_decision_logs(
        limit=limit,
        offset=offset,
        user_id=user_id,
        candidate_type=candidate_type,
        fallback_only=fallback_only,
        model=model,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/agent/decision-logs/{log_id}")
async def get_agent_decision_log_detail(
    log_id: str,
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    if not log_id or len(log_id) > 256 or "/" in log_id or "\\" in log_id or ".." in log_id:
        raise HTTPException(status_code=400, detail="Invalid decision log ID")
    repo = request.app.state.watchlist_repo
    log = repo.get_decision_log(log_id)
    if not log:
        raise HTTPException(status_code=404, detail="Decision log not found")
    return log


@router.get("/agent/config")
async def get_agent_decision_config(
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    return repo.get_active_decision_config()


@router.put("/agent/config")
async def save_agent_decision_config(
    body: SaveDecisionConfigRequest,
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    _validate_cookie_csrf(request)
    from app.decision_models import DecisionConfig
    repo = request.app.state.watchlist_repo

    # Validate config
    try:
        cfg = DecisionConfig.from_dict(body.config)
        errs = cfg.validate()
        if errs:
            raise HTTPException(status_code=400, detail="; ".join(errs))
    except TypeError:
        raise HTTPException(status_code=400, detail="Invalid configuration parameters")

    saved = repo.save_decision_config(cfg.to_dict(), updated_by=current_admin, change_note=body.change_note)
    logger.info("Admin %s updated decision config to version %d", current_admin, saved["version"])
    return saved


@router.post("/agent/config/reset")
async def reset_agent_decision_config(
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    _validate_cookie_csrf(request)
    from app.decision_models import DEFAULT_DECISION_CONFIG
    repo = request.app.state.watchlist_repo
    saved = repo.save_decision_config(
        DEFAULT_DECISION_CONFIG.to_dict(),
        updated_by=current_admin,
        change_note="Reset decision settings to default values",
    )
    logger.info("Admin %s reset decision settings to default version %d", current_admin, saved["version"])
    return saved


@router.get("/agent/prompts")
async def list_agent_prompt_versions(
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    versions = repo.list_prompt_versions()
    return {"versions": versions, "active_version": repo.get_active_prompt_version()}


@router.post("/agent/prompts")
async def save_agent_prompt_version(
    body: SavePromptVersionRequest,
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    _validate_cookie_csrf(request)
    from app.decision_models import PromptVersion
    repo = request.app.state.watchlist_repo

    prompt_obj = PromptVersion(
        system_instruction_template=body.system_instruction_template,
        wording_instruction=body.wording_instruction,
    )
    errs = prompt_obj.validate()
    if errs:
        raise HTTPException(status_code=400, detail="; ".join(errs))

    saved = repo.save_prompt_version(prompt_obj.to_dict(), updated_by=current_admin, change_note=body.change_note)
    logger.info("Admin %s created prompt version %d", current_admin, saved["version"])
    return saved


@router.post("/agent/prompts/{version}/restore")
async def restore_agent_prompt_version(
    version: int,
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    _validate_cookie_csrf(request)
    repo = request.app.state.watchlist_repo
    versions = repo.list_prompt_versions()
    target = next((v for v in versions if v.get("version") == version), None)
    if not target:
        raise HTTPException(status_code=404, detail=f"Prompt version {version} not found")

    saved = repo.save_prompt_version(
        target,
        updated_by=current_admin,
        change_note=f"Restored prompt version {version}",
    )
    logger.info("Admin %s restored prompt version %d (new version %d)", current_admin, version, saved["version"])
    return saved


@router.post("/agent/preview")
async def preview_agent_decision(
    body: PreviewDecisionRequest,
    request: Request,
    current_admin: str = Depends(get_current_admin),
) -> dict[str, Any]:
    _validate_cookie_csrf(request)
    from app.decision_models import Candidate, CandidateType, DecisionConfig, PromptVersion
    from app.services.decision_engine import DecisionEngine
    from app.services.agent_service import AiAgentService

    repo = request.app.state.watchlist_repo
    cfg = DecisionConfig.from_dict(repo.get_active_decision_config())
    prompt_ver = PromptVersion.from_dict(repo.get_active_prompt_version())

    raw_candidates: list[Candidate] = []

    if body.significant_alert:
        raw_candidates.append(Candidate(
            candidate_id="preview_weather_alert",
            type=CandidateType.WEATHER_ALERT.value,
            title="Severe Weather Warning",
            summary=body.significant_alert,
            source="preview_input",
            required=True,
            importance_score=0.95,
            interest_score=0.90,
            confidence_score=0.99,
        ))

    if body.monitored_title_update:
        c_type = CandidateType.STREAMING_ARRIVAL.value if body.is_streaming_arrival else CandidateType.MONITORED_TITLE_RELEASE.value
        raw_candidates.append(Candidate(
            candidate_id="preview_monitored_title",
            type=c_type,
            title=body.monitored_title_update,
            summary=f"'{body.monitored_title_update}' became available to stream today." if body.is_streaming_arrival else f"'{body.monitored_title_update}' is releasing today.",
            source="preview_input",
            required=True,
            importance_score=0.90,
            interest_score=body.user_interest_score,
            confidence_score=0.98,
        ))

    if body.weather_condition and body.monitored_title_update and body.is_streaming_arrival:
        raw_candidates.append(Candidate(
            candidate_id="preview_weather_conn",
            type=CandidateType.WEATHER_VIEWING_CONNECTION.value,
            title=body.monitored_title_update,
            summary=f"It is currently {body.weather_condition.lower()} outside, and '{body.monitored_title_update}' became available to stream today.",
            source="preview_input",
            required=False,
            importance_score=0.65,
            interest_score=body.user_interest_score,
            confidence_score=0.95,
        ))

    if body.trivia_fact:
        raw_candidates.append(Candidate(
            candidate_id="preview_trivia",
            type=CandidateType.PERSONALIZED_TRIVIA.value,
            title=body.monitored_title_update or "Movie Fact",
            summary=body.trivia_fact,
            source="preview_input",
            required=False,
            importance_score=0.50,
            interest_score=body.user_interest_score,
            confidence_score=0.95,
        ))

    if body.major_news_title:
        raw_candidates.append(Candidate(
            candidate_id="preview_news",
            type=CandidateType.MAJOR_EXTERNAL_ENTERTAINMENT_NEWS.value,
            title=body.major_news_title,
            summary=f"Major announcement concerning '{body.major_news_title}'.",
            source="preview_input",
            required=False,
            importance_score=0.75,
            interest_score=body.user_interest_score,
            confidence_score=0.90,
        ))

    decision_log, selected_cands = DecisionEngine.evaluate(
        user_id=body.user_id,
        repo=repo,
        tmdb=None,
        raw_candidates=raw_candidates,
        config=cfg,
        prompt_version=prompt_ver,
        random_seed=body.random_seed,
    )

    formatting_items = [{"title": c.title, "summary": c.summary, "type": c.type} for c in selected_cands]
    sample_greeting = await AiAgentService._format_structured_llm_briefing(
        settings={},
        weather_data={"conditions": body.weather_condition, "significant_alert": body.significant_alert},
        briefing_items=formatting_items,
        recent_openings=[],
        prompt_version=prompt_ver,
    )

    log_dict = decision_log.to_dict()
    log_dict["final_response"] = sample_greeting
    log_dict["sanitized_prompt"] = f"Wording Instruction: {prompt_ver.wording_instruction}"

    return {
        "preview_mode": True,
        "random_seed": body.random_seed,
        "decision_log": log_dict,
        "generated_greeting": sample_greeting,
        "config_used": cfg.to_dict(),
        "prompt_version_used": prompt_ver.to_dict(),
    }

