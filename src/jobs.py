"""
Job manager — runs report extraction in background threads with
real-time progress streaming via callbacks.

Jobs are persisted to SQLite (via Database) so they survive restarts.
Each job is tied to a user_id for multi-user isolation.
"""

import shutil
import threading
import traceback
import uuid
import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

from .auth import AuthManager
from .config_loader import load_config
from .database import Database, get_database
from .extractor import ReportExtractor
from .organizer import ReportOrganizer
from .qap_client import QAPClient, parse_report_input

logger = logging.getLogger(__name__)


class JobStatus(str, Enum):
    PENDING = "pending"
    AUTHENTICATING = "authenticating"
    AUTH_REQUIRED = "auth_required"
    EXTRACTING = "extracting"
    SAVING = "saving"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class JobProgress:
    timestamp: str
    level: str
    message: str
    step: str = ""
    progress: float = 0


@dataclass
class Job:
    id: str
    user_id: str
    report_url: str
    report_name: str = ""
    base_url: str = ""
    case_filters: dict = field(default_factory=dict)
    status: JobStatus = JobStatus.PENDING
    created_at: str = ""
    completed_at: str = ""
    output_dir: str = ""
    total_cases: int = 0
    extracted_cases: int = 0
    error_message: str = ""
    logs: list[JobProgress] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "report_url": self.report_url,
            "report_name": self.report_name,
            "status": self.status.value,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "output_dir": self.output_dir,
            "total_cases": self.total_cases,
            "extracted_cases": self.extracted_cases,
            "error_message": self.error_message,
            "log_count": len(self.logs),
        }


class JobManager:
    """Manages background download jobs with progress streaming.

    In-memory ``jobs`` dict holds running/recent jobs for log streaming.
    Job metadata is also persisted to SQLite for history across restarts.
    """

    def __init__(self, config: dict, db: Optional[Database] = None):
        self.config = config
        self.db = db or get_database()
        self.jobs: dict[str, Job] = {}
        self._listeners: dict[str, list[Callable]] = {}
        self._lock = threading.Lock()

    def create_job(
        self,
        user_id: str,
        report_url: str,
        base_url: str = "",
        report_name: str = "",
        cookies: Optional[dict[str, str]] = None,
        access_token: str = "",
    ) -> Job:
        """Create and start a new report extraction job."""
        job_id = str(uuid.uuid4())[:8]

        parsed = parse_report_input(report_url)
        if not base_url:
            base_url = parsed["base_url"]
        if not report_name:
            report_name = parsed["report_name"]
        case_filters = parsed.get("case_filters", {})

        job = Job(
            id=job_id,
            user_id=user_id,
            report_url=report_url,
            report_name=report_name,
            base_url=base_url,
            case_filters=case_filters,
            created_at=datetime.now().isoformat(),
        )

        with self._lock:
            self.jobs[job_id] = job

        self.db.create_job(
            job_id=job_id,
            user_id=user_id,
            report_url=report_url,
            report_name=report_name,
            base_url=base_url,
        )

        thread = threading.Thread(
            target=self._run_job,
            args=(job, cookies, access_token),
            daemon=True,
        )
        thread.start()
        return job

    def get_job(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def list_jobs(self, user_id: str) -> list[dict]:
        """Return jobs for a specific user.

        Merges in-memory running jobs with persisted history.
        """
        persisted = self.db.list_user_jobs(user_id)
        in_mem_ids = set()

        result = []
        with self._lock:
            for job in reversed(list(self.jobs.values())):
                if job.user_id == user_id:
                    result.append(job.to_dict())
                    in_mem_ids.add(job.id)

        for row in persisted:
            if row["id"] not in in_mem_ids:
                result.append(row)

        result.sort(key=lambda j: j.get("created_at", ""), reverse=True)
        return result[:50]

    def add_listener(self, job_id: str, callback: Callable) -> None:
        with self._lock:
            self._listeners.setdefault(job_id, []).append(callback)

    def remove_listener(self, job_id: str, callback: Callable) -> None:
        with self._lock:
            if job_id in self._listeners:
                self._listeners[job_id] = [
                    cb for cb in self._listeners[job_id] if cb is not callback
                ]

    # ── Internal ───────────────────────────────────────────────────────

    def _emit(self, job: Job, level: str, message: str, step: str = "", progress: float = 0):
        update = JobProgress(
            timestamp=datetime.now().strftime("%H:%M:%S"),
            level=level,
            message=message,
            step=step,
            progress=progress,
        )
        job.logs.append(update)

        with self._lock:
            listeners = list(self._listeners.get(job.id, []))

        payload = {
            "type": "progress",
            "job_id": job.id,
            "status": job.status.value,
            "timestamp": update.timestamp,
            "level": level,
            "message": message,
            "step": step,
            "progress": progress,
            "total_cases": job.total_cases,
            "extracted_cases": job.extracted_cases,
        }

        for cb in listeners:
            try:
                cb(payload)
            except Exception:
                pass

    def _persist_status(self, job: Job):
        self.db.update_job(
            job.id,
            status=job.status.value,
            output_dir=job.output_dir,
            total_cases=job.total_cases,
            extracted_cases=job.extracted_cases,
            error_message=job.error_message,
            completed_at=job.completed_at,
        )

    def _run_job(self, job: Job, cookies: Optional[dict] = None, access_token: str = ""):
        try:
            job.status = JobStatus.AUTHENTICATING
            self._emit(job, "info", "Checking authentication...", "auth", 5)

            if not cookies:
                auth = AuthManager(
                    self.config, user_id=job.user_id, db=self.db
                )
                if auth.has_saved_session():
                    cookies = auth.get_cookies()
                    self._emit(job, "info", "Using saved session.", "auth", 10)
                else:
                    self._emit(job, "info", "No auth credentials — proceeding without authentication.", "auth", 10)
                    cookies = {}
            else:
                self._emit(job, "info", "Using provided cookies.", "auth", 10)

            if access_token:
                self._emit(job, "info", "Using Zoho access token (Bearer auth).", "auth", 11)

            if cookies:
                valid, msg = AuthManager.validate_cookies(cookies)
                if not valid:
                    if access_token:
                        self._emit(job, "info", f"Cookies incomplete ({msg}), falling back to Bearer token.", "auth", 12)
                    else:
                        self._emit(job, "warning", msg, "auth", 12)

            self._emit(job, "success", "Authentication ready.", "auth", 15)

            if not job.base_url:
                self._emit(job, "error", "No QAP server URL provided.", "auth", 15)
                job.status = JobStatus.FAILED
                job.error_message = "Missing base URL"
                self._persist_status(job)
                return

            if not job.report_name:
                self._emit(job, "error", "Could not determine report name.", "auth", 15)
                job.status = JobStatus.FAILED
                job.error_message = "Missing report name"
                self._persist_status(job)
                return

            client = QAPClient(job.base_url, cookies, verify_ssl=False, access_token=access_token)
            self._emit(
                job, "info",
                f"Target: {job.base_url} | Report: {job.report_name[:60]}...",
                "auth", 20,
            )

            job.status = JobStatus.EXTRACTING
            self._persist_status(job)
            extractor = ReportExtractor(self.config)

            if job.case_filters:
                filter_desc = ", ".join(f"{k}={v}" for k, v in job.case_filters.items()
                                        if k in ("caseId", "methodId"))
                if filter_desc:
                    self._emit(job, "info", f"Single-case mode: {filter_desc}", "extract", 22)

            def on_progress(step, msg, pct):
                self._emit(job, "info", msg, step, pct)

            report = extractor.extract(
                client, job.report_name, on_progress,
                case_filters=job.case_filters or None,
            )
            job.total_cases = len(report.test_cases)
            job.extracted_cases = len(report.test_cases)

            self._emit(
                job, "success",
                f"Extracted {len(report.test_cases)} test case(s).",
                "extract", 75,
            )

            job.status = JobStatus.SAVING
            self._persist_status(job)
            self._emit(job, "info", "Saving report...", "save", 78)

            organizer = ReportOrganizer(self.config)
            output_dir = organizer.save_report(report, client, on_progress)
            job.output_dir = str(output_dir.resolve())

            shutil.make_archive(str(output_dir), "zip", str(output_dir.parent), output_dir.name)
            self._emit(job, "info", "ZIP archive created.", "save", 98)

            job.status = JobStatus.COMPLETED
            job.completed_at = datetime.now().isoformat()
            self._persist_status(job)
            self._emit(
                job, "success",
                f"Done! {len(report.test_cases)} test cases saved.",
                "done", 100,
            )

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.completed_at = datetime.now().isoformat()
            self._persist_status(job)
            self._emit(job, "error", f"Job failed: {e}", "error", 0)
            logger.error("Job %s failed: %s", job.id, traceback.format_exc())


# ── Singleton ──────────────────────────────────────────────────────────

_manager: Optional[JobManager] = None


def get_job_manager(config: dict = None, db: Database = None) -> JobManager:
    global _manager
    if _manager is None:
        if config is None:
            config = load_config()
        _manager = JobManager(config, db)
    return _manager
