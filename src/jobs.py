"""
Job manager — runs report extraction in background threads with
real-time progress streaming via callbacks.

No browser dependencies — uses pure HTTP API calls.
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
    level: str  # info, success, warning, error, auth_required
    message: str
    step: str = ""
    progress: float = 0


@dataclass
class Job:
    id: str
    report_url: str
    report_name: str = ""
    base_url: str = ""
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
    """Manages background download jobs with progress streaming."""

    def __init__(self, config: dict):
        self.config = config
        self.jobs: dict[str, Job] = {}
        self._listeners: dict[str, list[Callable]] = {}
        self._lock = threading.Lock()

    def create_job(
        self,
        report_url: str,
        base_url: str = "",
        report_name: str = "",
        cookies: Optional[dict[str, str]] = None,
    ) -> Job:
        """Create and start a new report extraction job."""
        job_id = str(uuid.uuid4())[:8]

        parsed_base, parsed_name = parse_report_input(report_url)
        if not base_url:
            base_url = parsed_base
        if not report_name:
            report_name = parsed_name

        job = Job(
            id=job_id,
            report_url=report_url,
            report_name=report_name,
            base_url=base_url,
            created_at=datetime.now().isoformat(),
        )

        with self._lock:
            self.jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_job,
            args=(job, cookies),
            daemon=True,
        )
        thread.start()
        return job

    def get_job(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def list_jobs(self) -> list[dict]:
        return [job.to_dict() for job in reversed(self.jobs.values())]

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

    def _run_job(self, job: Job, cookies: Optional[dict] = None):
        try:
            # Step 1: Authentication
            job.status = JobStatus.AUTHENTICATING
            self._emit(job, "info", "Checking authentication...", "auth", 5)

            auth = AuthManager(self.config)

            if cookies:
                auth.save_cookies(cookies)
                self._emit(job, "info", "Using provided cookies.", "auth", 10)
            elif auth.has_saved_session():
                cookies = auth.get_cookies()
                self._emit(job, "info", "Using saved session.", "auth", 10)
            else:
                self._emit(
                    job, "auth_required",
                    "No cookies found. Please provide authentication cookies.",
                    "auth", 10,
                )
                job.status = JobStatus.AUTH_REQUIRED
                return

            valid, msg = auth.validate_cookies(cookies)
            if not valid:
                self._emit(job, "warning", msg, "auth", 12)

            self._emit(job, "success", "Authentication ready.", "auth", 15)

            # Step 2: Build client
            if not job.base_url:
                self._emit(job, "error", "No QAP server URL provided.", "auth", 15)
                job.status = JobStatus.FAILED
                job.error_message = "Missing base URL"
                return

            if not job.report_name:
                self._emit(job, "error", "Could not determine report name.", "auth", 15)
                job.status = JobStatus.FAILED
                job.error_message = "Missing report name"
                return

            client = QAPClient(job.base_url, cookies, verify_ssl=False)
            self._emit(
                job, "info",
                f"Target: {job.base_url} | Report: {job.report_name[:60]}...",
                "auth", 20,
            )

            # Step 3: Extract
            job.status = JobStatus.EXTRACTING
            extractor = ReportExtractor(self.config)

            def on_progress(step, msg, pct):
                self._emit(job, "info", msg, step, pct)

            report = extractor.extract(client, job.report_name, on_progress)
            job.total_cases = len(report.test_cases)
            job.extracted_cases = len(report.test_cases)

            self._emit(
                job, "success",
                f"Extracted {len(report.test_cases)} test case(s).",
                "extract", 75,
            )

            # Step 4: Save
            job.status = JobStatus.SAVING
            self._emit(job, "info", "Saving report...", "save", 78)

            organizer = ReportOrganizer(self.config)
            output_dir = organizer.save_report(report, client, on_progress)
            job.output_dir = str(output_dir.resolve())

            # Create ZIP
            shutil.make_archive(str(output_dir), "zip", str(output_dir.parent), output_dir.name)
            self._emit(job, "info", "ZIP archive created.", "save", 98)

            job.status = JobStatus.COMPLETED
            job.completed_at = datetime.now().isoformat()
            self._emit(
                job, "success",
                f"Done! {len(report.test_cases)} test cases saved.",
                "done", 100,
            )

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.completed_at = datetime.now().isoformat()
            self._emit(job, "error", f"Job failed: {e}", "error", 0)
            logger.error("Job %s failed: %s", job.id, traceback.format_exc())


# ── Singleton ──────────────────────────────────────────────────────────

_manager: Optional[JobManager] = None


def get_job_manager(config: dict = None) -> JobManager:
    global _manager
    if _manager is None:
        if config is None:
            config = load_config()
        _manager = JobManager(config)
    return _manager
