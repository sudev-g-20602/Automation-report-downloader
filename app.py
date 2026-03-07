#!/usr/bin/env python3
"""
FastAPI web application for the Automation Report Downloader.

Multi-user with Zoho OAuth SSO:
  - /auth/login, /auth/callback, /auth/logout  — Zoho SSO
  - /api/*  — protected per-user endpoints
  - /ws/*   — WebSocket progress streaming

Falls back gracefully to manual cookie mode when Zoho OAuth
is not configured (no client_id in config).
"""

import asyncio
import fcntl
import json
import logging
import os
import secrets
import shutil
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from src.config_loader import load_config
from src.database import get_database
from src.jobs import JobManager, get_job_manager
from src.zoho_oauth import ZohoOAuth, OAuthError

logger = logging.getLogger(__name__)

config = load_config()
db = get_database()
manager = get_job_manager(config, db)
zoho = ZohoOAuth(config)

app = FastAPI(title="Aalam Report Downloader")

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=["*"])

def _stable_secret_key() -> str:
    """Return a secret key that is consistent across all gunicorn workers.

    Uses an exclusive file lock so concurrent worker startups never race.
    """
    for var in ("APP_SECRET_KEY", "SESSION_SECRET"):
        val = os.environ.get(var)
        if val:
            return val

    key_file = Path("data/.secret_key")
    key_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file = key_file.with_suffix(".lock")

    with open(lock_file, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            if not key_file.exists():
                key_file.write_text(secrets.token_urlsafe(32))
            return key_file.read_text().strip()
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _is_https() -> bool:
    """Detect if running behind HTTPS (Catalyst, HTTPS_ONLY env, etc.)."""
    return bool(
        os.environ.get("HTTPS_ONLY")
        or os.environ.get("X_ZOHO_CATALYST_LISTEN_PORT")
    )


app.add_middleware(
    SessionMiddleware,
    secret_key=_stable_secret_key(),
    max_age=7 * 86400,
    same_site="none" if _is_https() else "lax",
    https_only=_is_https(),
)


# ── Session-ID header middleware ───────────────────────────────────────
# Starlette's SessionMiddleware stores data in a signed browser cookie.
# On Catalyst (behind their HTTPS proxy) the Set-Cookie header can get
# lost or the cookie may not round-trip.  As a robust fallback the
# frontend stores the user-id in localStorage and sends it as
# X-Session-Id on every request.  The middleware echoes it back so the
# frontend can capture a newly-created id.

_SESSION_HEADER = "X-Session-Id"


@app.middleware("http")
async def session_id_header(request: Request, call_next):
    response = await call_next(request)
    uid = request.session.get("user_id") or getattr(request.state, "_uid", None)
    if uid:
        response.headers[_SESSION_HEADER] = uid
        response.headers["Access-Control-Expose-Headers"] = _SESSION_HEADER
    return response


# ── Helpers ────────────────────────────────────────────────────────────

def _get_user_id(request: Request) -> Optional[str]:
    uid = request.session.get("user_id")
    if uid:
        return uid
    return request.headers.get(_SESSION_HEADER) or None


def _ensure_user(request: Request) -> str:
    """Return user_id, creating an anonymous session if needed.

    Checks three sources in order:
      1. Starlette session cookie (normal path)
      2. X-Session-Id header sent by the frontend (Catalyst fallback)
      3. Creates a new anonymous user as last resort
    """
    uid = request.session.get("user_id")
    if uid:
        return uid

    header_id = request.headers.get(_SESSION_HEADER)
    if header_id:
        user = db.get_user(header_id)
        if user:
            request.session["user_id"] = header_id
            request.session["display_name"] = user.get("display_name", "Guest")
            request.session["email"] = user.get("email", "")
            request.state._uid = header_id
            return header_id

    anon_id = f"anon_{secrets.token_urlsafe(12)}"
    request.session["user_id"] = anon_id
    request.session["display_name"] = "Guest"
    request.session["email"] = ""
    db.upsert_user(
        user_id=anon_id,
        email=f"{anon_id}@local",
        display_name="Guest",
    )
    request.state._uid = anon_id
    return anon_id


def _get_auth_manager(user_id: str):
    from src.auth import AuthManager
    return AuthManager(config, user_id=user_id, db=db)


async def _try_acquire_qap_cookies(
    access_token: str, user_id: str, qap_base_url: str = ""
) -> dict[str, str]:
    """Attempt to acquire QAP session cookies using the Zoho OAuth session.

    Strategy: hit the QAP server with the Zoho access token as a Bearer
    header and follow redirects. The SSO redirect chain typically sets
    ``aalam_auth_key`` and ``JSESSIONID`` cookies. If that fails, try
    injecting the token as a cookie param.

    Returns acquired cookies or empty dict on failure.
    """
    if not qap_base_url:
        return {}

    cookies_out: dict[str, str] = {}
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        async with httpx.AsyncClient(
            verify=False, timeout=30.0, follow_redirects=True, max_redirects=10
        ) as client:
            resp = await client.get(f"{qap_base_url}/Qap/", headers=headers)
            for cookie in resp.cookies.jar:
                cookies_out[cookie.name] = cookie.value

            if "JSESSIONID" not in cookies_out:
                resp2 = await client.get(
                    f"{qap_base_url}/Qap/",
                    cookies={"IAM_TOKEN": access_token},
                )
                for cookie in resp2.cookies.jar:
                    cookies_out[cookie.name] = cookie.value
    except Exception as e:
        logger.warning("QAP auto-cookie acquisition failed: %s", e)

    if cookies_out:
        auth = _get_auth_manager(user_id)
        auth.save_cookies(cookies_out)
        logger.info(
            "Auto-acquired %d QAP cookies for user %s", len(cookies_out), user_id
        )

    return cookies_out


# ── Request models ─────────────────────────────────────────────────────

class JobRequest(BaseModel):
    report_url: str
    base_url: str = ""
    report_name: str = ""


class CookieRequest(BaseModel):
    cookies: str


class AccessTokenRequest(BaseModel):
    access_token: str


class BrowserExtractRequest(BaseModel):
    domain: str
    browser: str = "chrome"


# ── Web UI ─────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, code: str = "", state: str = "", error: str = ""):
    # Handle OAuth callback at root
    if code or error:
        if error:
            logger.warning("OAuth error: %s", error)
            return RedirectResponse("/?auth_error=" + error)
        # Validate state from DB (session cookies may not survive proxy redirects)
        if not state or not db.pop_oauth_state(state):
            logger.warning("OAuth state mismatch or expired")
            return RedirectResponse("/?auth_error=state_mismatch")
        try:
            tokens = zoho.exchange_code(code)
            user_info = zoho.get_user_info(tokens.access_token)
        except OAuthError as e:
            logger.error("OAuth flow failed: %s", e)
            return RedirectResponse("/?auth_error=token_exchange")

        user_id = user_info.zuid or user_info.email
        db.upsert_user(
            user_id=user_id,
            email=user_info.email,
            display_name=user_info.display_name,
            zuid=user_info.zuid,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
        )
        request.session["user_id"] = user_id
        request.session["email"] = user_info.email
        request.session["display_name"] = user_info.display_name
        request.state._uid = user_id
        return RedirectResponse(f"/?auth_uid={user_id}")

    # If auth_uid is in the URL, store it in localStorage via the page
    return Path("templates/index.html").read_text(encoding="utf-8")


# ── Zoho OAuth routes ──────────────────────────────────────────────────

@app.get("/auth/login")
async def auth_login(request: Request):
    if not zoho.is_configured:
        return RedirectResponse("/")

    url, state = zoho.get_auth_url()
    # Store state in DB — session cookies may not survive proxy redirects
    db.save_oauth_state(state)
    db.cleanup_old_oauth_states()
    return RedirectResponse(url)


@app.get("/auth/callback")
async def auth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        logger.warning("OAuth error: %s", error)
        return RedirectResponse("/?auth_error=" + error)

    if not code:
        return RedirectResponse("/?auth_error=no_code")

    # Validate state from DB
    if not state or not db.pop_oauth_state(state):
        logger.warning("OAuth state mismatch or expired")
        return RedirectResponse("/?auth_error=state_mismatch")

    try:
        tokens = zoho.exchange_code(code)
        user_info = zoho.get_user_info(tokens.access_token)
    except OAuthError as e:
        logger.error("OAuth flow failed: %s", e)
        return RedirectResponse("/?auth_error=token_exchange")

    user_id = user_info.zuid or user_info.email
    db.upsert_user(
        user_id=user_id,
        email=user_info.email,
        display_name=user_info.display_name,
        zuid=user_info.zuid,
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
    )

    request.session["user_id"] = user_id
    request.session["email"] = user_info.email
    request.session["display_name"] = user_info.display_name

    return RedirectResponse("/")


@app.get("/auth/logout")
async def auth_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/")


@app.get("/auth/me")
async def auth_me(request: Request):
    user_id = _get_user_id(request)
    is_zoho = user_id and not user_id.startswith("anon_")
    access_token = ""
    if is_zoho:
        user = db.get_user(user_id)
        if user:
            access_token = user.get("access_token", "")
    return {
        "authenticated": bool(user_id),
        "zoho_signed_in": bool(is_zoho),
        "user_id": user_id or "",
        "email": request.session.get("email", "") if user_id else "",
        "display_name": request.session.get("display_name", "Guest") if user_id else "",
        "oauth_configured": zoho.is_configured,
        "access_token": access_token,
    }


# ── Job endpoints ──────────────────────────────────────────────────────

@app.post("/api/jobs")
async def create_job(req: JobRequest, request: Request):
    user_id = _ensure_user(request)

    auth = _get_auth_manager(user_id)
    cookies = auth.get_cookies()

    # Get Zoho access token if available
    access_token = ""
    user = db.get_user(user_id)
    if user:
        access_token = user.get("access_token", "")

    # Auth is optional — QAP API works without cookies on internal network

    job = manager.create_job(
        user_id=user_id,
        report_url=req.report_url,
        base_url=req.base_url,
        report_name=req.report_name,
        cookies=cookies,
        access_token=access_token,
    )
    return {"job_id": job.id, "status": job.status.value}


@app.get("/api/jobs")
async def list_jobs(request: Request):
    user_id = _ensure_user(request)
    return {"jobs": manager.list_jobs(user_id)}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str, request: Request):
    job = manager.get_job(job_id)
    if not job:
        return {"error": "Job not found"}
    logs = [
        {
            "timestamp": log.timestamp,
            "level": log.level,
            "message": log.message,
            "step": log.step,
            "progress": log.progress,
        }
        for log in job.logs
    ]
    return {**job.to_dict(), "logs": logs}


@app.get("/api/download/{job_id}")
async def download_report(job_id: str):
    job = manager.get_job(job_id)
    if not job:
        db_job = db.get_job(job_id)
        if not db_job or not db_job.get("output_dir"):
            return {"error": "Job not found"}
        output_dir = Path(db_job["output_dir"])
    else:
        if not job.output_dir:
            return {"error": "Report not ready yet"}
        output_dir = Path(job.output_dir)

    zip_path = Path(f"{output_dir}.zip")

    if not zip_path.exists():
        if output_dir.exists():
            shutil.make_archive(str(output_dir), "zip", str(output_dir.parent), output_dir.name)
        else:
            return {"error": "Report files not found"}

    return FileResponse(
        path=str(zip_path),
        filename=f"report_{job_id}.zip",
        media_type="application/zip",
    )


# ── Auth / Cookie endpoints ───────────────────────────────────────────

@app.get("/api/session-status")
async def session_status(request: Request):
    user_id = _get_user_id(request)
    if not user_id:
        return {
            "has_session": False,
            "cookie_count": 0,
            "has_jsessionid": False,
        }
    auth = _get_auth_manager(user_id)
    cookies = auth.get_cookies()
    return {
        "has_session": auth.has_saved_session(),
        "cookie_count": len(cookies),
        "has_jsessionid": "JSESSIONID" in cookies,
    }


@app.post("/api/save-cookies")
async def save_cookies(req: CookieRequest, request: Request):
    user_id = _ensure_user(request)

    auth = _get_auth_manager(user_id)
    raw = req.cookies.strip()

    try:
        cookies = json.loads(raw)
        if isinstance(cookies, dict):
            auth.save_cookies(cookies)
            valid, msg = auth.validate_cookies(cookies)
            return {"success": True, "cookie_count": len(cookies), "valid": valid, "message": msg}
    except json.JSONDecodeError:
        pass

    cookies = auth.parse_cookie_string(raw)
    if not cookies:
        return {"success": False, "message": "Could not parse cookies."}

    auth.save_cookies(cookies)
    valid, msg = auth.validate_cookies(cookies)
    return {"success": True, "cookie_count": len(cookies), "valid": valid, "message": msg}


@app.post("/api/clear-session")
async def clear_session(request: Request):
    user_id = _ensure_user(request)
    auth = _get_auth_manager(user_id)
    auth.clear_session()
    return {"message": "QAP cookies cleared."}


@app.post("/api/save-access-token")
async def save_access_token(req: AccessTokenRequest, request: Request):
    """Save a manually pasted access token for the current user."""
    token = req.access_token.strip()
    if not token:
        return {"success": False, "message": "Access token is empty."}

    user_id = _ensure_user(request)

    # Try to get user info from the token to validate it
    try:
        user_info = zoho.get_user_info(token)
        # Update or create user with the token
        real_user_id = user_info.zuid or user_info.email
        db.upsert_user(
            user_id=real_user_id,
            email=user_info.email,
            display_name=user_info.display_name,
            zuid=user_info.zuid,
            access_token=token,
        )
        request.session["user_id"] = real_user_id
        request.session["email"] = user_info.email
        request.session["display_name"] = user_info.display_name
        return {
            "success": True,
            "message": f"Authenticated as {user_info.display_name or user_info.email}",
            "display_name": user_info.display_name,
            "email": user_info.email,
        }
    except Exception as e:
        # Token might not support profile read, but still save it
        logger.warning("Could not validate token via user info: %s", e)
        db.upsert_user(
            user_id=user_id,
            email=request.session.get("email", f"{user_id}@local"),
            display_name=request.session.get("display_name", "User"),
            access_token=token,
        )
        return {
            "success": True,
            "message": "Access token saved (could not verify profile).",
        }


@app.post("/api/acquire-qap-cookies")
async def acquire_qap_cookies(request: Request):
    """Try to auto-acquire QAP cookies using the Zoho OAuth token."""
    user_id = _ensure_user(request)

    user = db.get_user(user_id)
    if not user or not user.get("access_token"):
        return {"success": False, "message": "No Zoho token available. Please sign in again."}

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    qap_url = body.get("qap_base_url", "")

    if not qap_url:
        return {"success": False, "message": "Provide a QAP base URL to acquire cookies for."}

    cookies = await _try_acquire_qap_cookies(user["access_token"], user_id, qap_url)
    if cookies:
        from src.auth import AuthManager
        valid, msg = AuthManager.validate_cookies(cookies)
        return {
            "success": True,
            "cookie_count": len(cookies),
            "valid": valid,
            "message": msg,
        }
    return {"success": False, "message": "Could not acquire QAP cookies automatically. Please paste them manually."}


@app.get("/api/browsers")
async def available_browsers(request: Request):
    user_id = _ensure_user(request)
    auth = _get_auth_manager(user_id)
    return {"browsers": auth.get_available_browsers()}


@app.post("/api/extract-cookies")
async def extract_cookies(req: BrowserExtractRequest, request: Request):
    user_id = _ensure_user(request)

    auth = _get_auth_manager(user_id)
    cookies = auth.import_from_browser(req.domain, req.browser)
    if cookies:
        valid, msg = auth.validate_cookies(cookies)
        return {"success": True, "cookie_count": len(cookies), "valid": valid, "message": msg}
    return {"success": False, "message": f"No cookies found in {req.browser} for {req.domain}"}


# ── WebSocket ──────────────────────────────────────────────────────────

@app.websocket("/ws/{job_id}")
async def websocket_progress(websocket: WebSocket, job_id: str):
    await websocket.accept()

    job = manager.get_job(job_id)
    if not job:
        await websocket.send_json({"type": "error", "message": "Job not found"})
        await websocket.close()
        return

    for log in job.logs:
        await websocket.send_json({
            "type": "progress",
            "job_id": job_id,
            "status": job.status.value,
            "timestamp": log.timestamp,
            "level": log.level,
            "message": log.message,
            "step": log.step,
            "progress": log.progress,
            "total_cases": job.total_cases,
            "extracted_cases": job.extracted_cases,
        })

    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_event_loop()

    def on_progress(payload: dict):
        loop.call_soon_threadsafe(queue.put_nowait, payload)

    manager.add_listener(job_id, on_progress)

    try:
        while True:
            try:
                payload = await asyncio.wait_for(queue.get(), timeout=1.0)
                await websocket.send_json(payload)

                if payload.get("progress", 0) >= 100 or payload.get("level") == "error":
                    await asyncio.sleep(0.5)
                    await websocket.send_json({
                        "type": "complete",
                        "job_id": job_id,
                        "status": job.status.value,
                        "output_dir": job.output_dir,
                        "total_cases": job.total_cases,
                    })
                    break
            except asyncio.TimeoutError:
                if job.status.value in ("completed", "failed"):
                    await websocket.send_json({
                        "type": "complete",
                        "job_id": job_id,
                        "status": job.status.value,
                        "output_dir": job.output_dir,
                        "total_cases": job.total_cases,
                        "error_message": job.error_message,
                    })
                    break
                await websocket.send_json({"type": "heartbeat"})
    except WebSocketDisconnect:
        pass
    finally:
        manager.remove_listener(job_id, on_progress)
