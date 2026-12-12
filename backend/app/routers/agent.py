import logging
import threading
import time
from collections import OrderedDict, deque
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.auth import CurrentUser, get_current_user, require_cookie_csrf_and_origin
from app.services.agent_service import AiAgentService

logger = logging.getLogger(__name__)

_AGENT_RATE_LOCK = threading.Lock()
_AGENT_CHAT_TIMESTAMPS: OrderedDict[str, deque[float]] = OrderedDict()
_AGENT_REFRESH_TIMESTAMPS: OrderedDict[str, deque[float]] = OrderedDict()
_MAX_AGENT_RATE_USERS = 2048
_AGENT_CHAT_MAX_PER_MIN = 30
_AGENT_REFRESH_MAX_PER_MIN = 10


def reset_agent_rate_limits() -> None:
    """Clear in-memory per-user AI rate-limit buckets (used across isolated tests)."""
    with _AGENT_RATE_LOCK:
        _AGENT_CHAT_TIMESTAMPS.clear()
        _AGENT_REFRESH_TIMESTAMPS.clear()


def _check_agent_rate_limit(
    bucket: OrderedDict[str, deque[float]],
    user_id: str,
    limit: int,
    window_seconds: float = 60.0,
) -> None:
    now = time.monotonic()
    cutoff = now - window_seconds
    with _AGENT_RATE_LOCK:
        dq = bucket.get(user_id)
        if dq is None:
            dq = deque()
            bucket[user_id] = dq
        else:
            bucket.move_to_end(user_id)
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= limit:
            raise HTTPException(
                status_code=429,
                detail="Too many AI requests. Please wait a moment and try again.",
            )
        dq.append(now)
        while len(bucket) > _MAX_AGENT_RATE_USERS:
            bucket.popitem(last=False)

router = APIRouter(
    prefix="/api/agent",
    tags=["agent"],
    dependencies=[Depends(get_current_user), Depends(require_cookie_csrf_and_origin)],
)


class AgentSettingsPayload(BaseModel):
    personality_preset: str = Field(default="cinephile", max_length=64)
    custom_prompt: str = Field(default="", max_length=4000)
    location: str = Field(default="", max_length=200)
    timezone: str | None = Field(default=None, max_length=64)
    user_timezone: str | None = Field(default=None, max_length=64)
    notify_on_login: bool = True
    auto_add_mentioned: bool = True
    track_price_drops: bool = True
    auto_speak_briefing: bool = False


class ChatMessagePayload(BaseModel):
    """Chat turn payload. `propose_actions` defaults to False for legacy API callers; the UI sets True."""

    message: str = Field(..., min_length=1, max_length=4000)
    propose_actions: bool = False


from app.services.briefing_service import BriefingService


@router.get("/briefing")
async def get_agent_briefing(
    request: Request,
    session_id: str | None = Query(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
    force_refresh: bool = False,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    if force_refresh:
        _check_agent_rate_limit(_AGENT_REFRESH_TIMESTAMPS, current_user.uid, _AGENT_REFRESH_MAX_PER_MIN)
    import uuid
    request_id = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"
    briefing_run_id = f"run_{uuid.uuid4().hex[:12]}"
    logger.info("Fetching agent briefing for user: %s (session_id=%s, force_refresh=%s, run_id=%s)", current_user.uid, session_id, force_refresh, briefing_run_id)
    repo = request.app.state.watchlist_repo
    tmdb = getattr(request.app.state, "tmdb", None)
    return await BriefingService.evaluate_startup_briefing(
        current_user.uid, repo, tmdb, session_id=session_id, force_refresh=force_refresh, briefing_run_id=briefing_run_id, request_id=request_id
    )


@router.get("/settings")
def get_agent_settings(
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    from app.config import ENABLE_AI_CALLS, GEMINI_API_KEY
    repo = request.app.state.watchlist_repo
    settings = repo.get_agent_settings(current_user.uid)
    settings["gemini_api_key_configured"] = bool(GEMINI_API_KEY)
    settings["gemini_provider_enabled"] = bool(GEMINI_API_KEY and ENABLE_AI_CALLS)
    settings["ai_calls_enabled"] = bool(ENABLE_AI_CALLS)
    return settings



@router.post("/settings")
def save_agent_settings(
    payload: AgentSettingsPayload,
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    return repo.save_agent_settings(current_user.uid, payload.model_dump())


@router.get("/chat")
def list_chat_messages(
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
) -> list[dict[str, Any]]:
    repo = request.app.state.watchlist_repo
    return repo.list_chat_messages(current_user.uid)


@router.post("/chat")
async def send_chat_message(
    payload: ChatMessagePayload,
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    if not payload.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    _check_agent_rate_limit(_AGENT_CHAT_TIMESTAMPS, current_user.uid, _AGENT_CHAT_MAX_PER_MIN)
    repo = request.app.state.watchlist_repo
    tmdb = getattr(request.app.state, "tmdb", None)
    return await AiAgentService.process_chat(
        current_user.uid,
        payload.message.strip(),
        repo,
        tmdb,
        propose_actions=payload.propose_actions,
    )


@router.delete("/chat")
def clear_chat_history(
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, str]:
    repo = request.app.state.watchlist_repo
    repo.clear_chat_messages(current_user.uid)
    return {"status": "cleared"}


@router.get("/logs")
def get_agent_logs(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    repo = request.app.state.watchlist_repo
    logs_data = repo.list_decision_logs(user_id=current_user.uid, limit=limit)
    logs = logs_data.get("logs", [])
    total_calls = len(logs)
    total_duration_ms = sum(l.get("request_duration_ms", 0.0) or 0.0 for l in logs)
    avg_duration_ms = round(total_duration_ms / total_calls, 1) if total_calls > 0 else 0.0
    fallback_count = sum(1 for l in logs if l.get("fallback_used"))

    return {
        "total": logs_data.get("total", 0),
        "limit": limit,
        "logs": logs,
        "summary": {
            "total_calls": total_calls,
            "avg_duration_ms": avg_duration_ms,
            "fallback_count": fallback_count,
            "success_rate_percent": round((1 - (fallback_count / total_calls)) * 100, 1) if total_calls > 0 else 100.0,
        },
    }
