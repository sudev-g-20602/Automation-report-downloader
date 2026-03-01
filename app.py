#!/usr/bin/env python3
"""
FastAPI web application for the Automation Report Downloader.

Endpoints:
  GET  /                     — Web UI
  POST /api/jobs             — Start a new download job
  GET  /api/jobs             — List all jobs
  GET  /api/jobs/{id}        — Get job status + logs
  WS   /ws/{job_id}          — WebSocket for real-time progress
  GET  /api/download/{id}    — Download report as ZIP
  GET  /api/session-status   — Check if saved cookies exist
  POST /api/save-cookies     — Save authentication cookies
  POST /api/clear-session    — Clear saved session
  GET  /api/browsers         — List browsers for cookie extraction
  POST /api/extract-cookies  — Extract cookies from local browser
"""

import asyncio
import shutil
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from src.config_loader import load_config
from src.jobs import JobManager, get_job_manager

config = load_config()
manager = get_job_manager(config)

app = FastAPI(title="Automation Report Downloader")


# ── Request models ─────────────────────────────────────────────────────

class JobRequest(BaseModel):
    report_url: str
    base_url: str = ""
    report_name: str = ""


class CookieRequest(BaseModel):
    cookies: str  # raw cookie string or JSON


class BrowserExtractRequest(BaseModel):
    domain: str
    browser: str = "chrome"


# ── Web UI ─────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    return Path("templates/index.html").read_text(encoding="utf-8")


# ── Job endpoints ──────────────────────────────────────────────────────

@app.post("/api/jobs")
async def create_job(req: JobRequest):
    from src.auth import AuthManager
    auth = AuthManager(config)
    cookies = auth.get_cookies()

    if not cookies:
        return {"error": "No authentication cookies. Please save cookies first."}

    job = manager.create_job(
        report_url=req.report_url,
        base_url=req.base_url,
        report_name=req.report_name,
        cookies=cookies,
    )
    return {"job_id": job.id, "status": job.status.value}


@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": manager.list_jobs()}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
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
        return {"error": "Job not found"}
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


# ── Auth endpoints ─────────────────────────────────────────────────────

@app.get("/api/session-status")
async def session_status():
    from src.auth import AuthManager
    auth = AuthManager(config)
    cookies = auth.get_cookies()
    return {
        "has_session": auth.has_saved_session(),
        "cookie_count": len(cookies),
        "has_jsessionid": "JSESSIONID" in cookies,
    }


@app.post("/api/save-cookies")
async def save_cookies(req: CookieRequest):
    from src.auth import AuthManager
    auth = AuthManager(config)

    raw = req.cookies.strip()

    # Try JSON first
    import json
    try:
        cookies = json.loads(raw)
        if isinstance(cookies, dict):
            auth.save_cookies(cookies)
            valid, msg = auth.validate_cookies(cookies)
            return {"success": True, "cookie_count": len(cookies), "valid": valid, "message": msg}
    except json.JSONDecodeError:
        pass

    # Fall back to cookie-string parsing
    cookies = auth.parse_cookie_string(raw)
    if not cookies:
        return {"success": False, "message": "Could not parse cookies. Paste the Cookie header value."}

    auth.save_cookies(cookies)
    valid, msg = auth.validate_cookies(cookies)
    return {"success": True, "cookie_count": len(cookies), "valid": valid, "message": msg}


@app.post("/api/clear-session")
async def clear_session():
    from src.auth import AuthManager
    auth = AuthManager(config)
    auth.clear_session()
    return {"message": "Session cleared."}


@app.get("/api/browsers")
async def available_browsers():
    from src.auth import AuthManager
    auth = AuthManager(config)
    return {"browsers": auth.get_available_browsers()}


@app.post("/api/extract-cookies")
async def extract_cookies(req: BrowserExtractRequest):
    from src.auth import AuthManager
    auth = AuthManager(config)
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
