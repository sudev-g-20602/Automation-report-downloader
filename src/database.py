"""
SQLite database for persistent per-user sessions, cookies, and jobs.

Tables:
  users        — Zoho-authenticated user profiles + OAuth tokens
  user_cookies — Per-user QAP authentication cookies
  jobs         — Download job history (survives restarts)
"""

import json
import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_DB_INIT_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT UNIQUE NOT NULL,
    display_name  TEXT DEFAULT '',
    zuid          TEXT DEFAULT '',
    access_token  TEXT DEFAULT '',
    refresh_token TEXT DEFAULT '',
    created_at    TEXT NOT NULL,
    last_login    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_cookies (
    user_id     TEXT PRIMARY KEY REFERENCES users(id),
    cookie_json TEXT NOT NULL DEFAULT '{}',
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL REFERENCES users(id),
    report_url      TEXT NOT NULL,
    report_name     TEXT DEFAULT '',
    base_url        TEXT DEFAULT '',
    status          TEXT DEFAULT 'pending',
    output_dir      TEXT DEFAULT '',
    total_cases     INTEGER DEFAULT 0,
    extracted_cases INTEGER DEFAULT 0,
    error_message   TEXT DEFAULT '',
    created_at      TEXT NOT NULL,
    completed_at    TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id);

CREATE TABLE IF NOT EXISTS oauth_states (
    state      TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
"""


class Database:
    """Thread-safe SQLite wrapper for the app's persistent state."""

    def __init__(self, db_path: str | Path = "data/app.db"):
        self._db_path = str(db_path)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return self._local.conn

    def _init_schema(self):
        conn = self._get_conn()
        conn.executescript(_DB_INIT_SQL)
        conn.commit()

    # ── Users ──────────────────────────────────────────────────────────

    def upsert_user(
        self,
        user_id: str,
        email: str,
        display_name: str = "",
        zuid: str = "",
        access_token: str = "",
        refresh_token: str = "",
    ) -> None:
        now = datetime.now().isoformat()
        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO users (id, email, display_name, zuid, access_token, refresh_token, created_at, last_login)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                email=excluded.email,
                display_name=excluded.display_name,
                zuid=excluded.zuid,
                access_token=excluded.access_token,
                refresh_token=CASE WHEN excluded.refresh_token != '' THEN excluded.refresh_token ELSE users.refresh_token END,
                last_login=excluded.last_login
            """,
            (user_id, email, display_name, zuid, access_token, refresh_token, now, now),
        )
        conn.commit()

    def get_user(self, user_id: str) -> Optional[dict]:
        row = self._get_conn().execute(
            "SELECT * FROM users WHERE id=?", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_user_by_email(self, email: str) -> Optional[dict]:
        row = self._get_conn().execute(
            "SELECT * FROM users WHERE email=?", (email,)
        ).fetchone()
        return dict(row) if row else None

    def update_tokens(
        self, user_id: str, access_token: str, refresh_token: str = ""
    ) -> None:
        conn = self._get_conn()
        if refresh_token:
            conn.execute(
                "UPDATE users SET access_token=?, refresh_token=? WHERE id=?",
                (access_token, refresh_token, user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET access_token=? WHERE id=?",
                (access_token, user_id),
            )
        conn.commit()

    # ── User Cookies ───────────────────────────────────────────────────

    def get_user_cookies(self, user_id: str) -> dict[str, str]:
        row = self._get_conn().execute(
            "SELECT cookie_json FROM user_cookies WHERE user_id=?", (user_id,)
        ).fetchone()
        if not row:
            return {}
        try:
            return json.loads(row["cookie_json"])
        except (json.JSONDecodeError, TypeError):
            return {}

    def save_user_cookies(self, user_id: str, cookies: dict[str, str]) -> None:
        now = datetime.now().isoformat()
        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO user_cookies (user_id, cookie_json, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET cookie_json=excluded.cookie_json, updated_at=excluded.updated_at
            """,
            (user_id, json.dumps(cookies), now),
        )
        conn.commit()

    def clear_user_cookies(self, user_id: str) -> None:
        conn = self._get_conn()
        conn.execute("DELETE FROM user_cookies WHERE user_id=?", (user_id,))
        conn.commit()

    # ── Jobs ───────────────────────────────────────────────────────────

    def create_job(
        self,
        job_id: str,
        user_id: str,
        report_url: str,
        report_name: str = "",
        base_url: str = "",
    ) -> None:
        now = datetime.now().isoformat()
        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO jobs (id, user_id, report_url, report_name, base_url, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            """,
            (job_id, user_id, report_url, report_name, base_url, now),
        )
        conn.commit()

    def update_job(self, job_id: str, **fields) -> None:
        if not fields:
            return
        set_clause = ", ".join(f"{k}=?" for k in fields)
        values = list(fields.values()) + [job_id]
        conn = self._get_conn()
        conn.execute(f"UPDATE jobs SET {set_clause} WHERE id=?", values)
        conn.commit()

    def get_job(self, job_id: str) -> Optional[dict]:
        row = self._get_conn().execute(
            "SELECT * FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_user_jobs(self, user_id: str, limit: int = 50) -> list[dict]:
        rows = self._get_conn().execute(
            "SELECT * FROM jobs WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


    # ── OAuth States ───────────────────────────────────────────────────

    def save_oauth_state(self, state: str) -> None:
        now = datetime.now().isoformat()
        conn = self._get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO oauth_states (state, created_at) VALUES (?, ?)",
            (state, now),
        )
        conn.commit()

    def pop_oauth_state(self, state: str) -> bool:
        """Check if state exists and delete it. Returns True if valid."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT state FROM oauth_states WHERE state=?", (state,)
        ).fetchone()
        if row:
            conn.execute("DELETE FROM oauth_states WHERE state=?", (state,))
            conn.commit()
            return True
        return False

    def cleanup_old_oauth_states(self, max_age_minutes: int = 10) -> None:
        """Remove states older than max_age_minutes."""
        conn = self._get_conn()
        conn.execute(
            "DELETE FROM oauth_states WHERE created_at < datetime('now', ? || ' minutes')",
            (f"-{max_age_minutes}",),
        )
        conn.commit()


# ── Singleton ──────────────────────────────────────────────────────────

_db: Optional[Database] = None


def get_database(db_path: str | Path = "data/app.db") -> Database:
    global _db
    if _db is None:
        _db = Database(db_path)
    return _db
