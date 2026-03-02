"""
Authentication module — manages cookie-based auth for QAP APIs.

Supports two operating modes:
  - **Per-user (web)**: cookies stored in SQLite via Database, keyed by user_id.
  - **File-based (CLI)**: cookies stored in .session/cookies.json (legacy).

Also provides parsing helpers for raw cookie strings.
"""

import json
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

ESSENTIAL_COOKIES = {"JSESSIONID", "aalam_auth_key"}
USEFUL_COOKIES = {
    "JSESSIONID",
    "aalam_auth_key",
    "aalam_user_id",
    "aalam_data",
    "_cseziamadt",
    "_cseziambdt",
    "wms-tkp-token",
    "_zwaf_ua",
    "EmailID",
    "isSuperAdmin",
    "deptname",
    "teamname",
}


class AuthManager:
    """Manages QAP authentication cookies.

    When *user_id* and *db* are provided the manager operates in per-user
    mode (web), otherwise it falls back to the legacy file-based store
    used by the CLI.
    """

    def __init__(self, config: dict, *, user_id: Optional[str] = None, db=None):
        self.config = config
        self._user_id = user_id
        self._db = db

        if not self._is_per_user:
            session_dir = Path(config.get("auth", {}).get("session_dir", ".session"))
            session_dir.mkdir(parents=True, exist_ok=True)
            self._cookie_path = session_dir / "cookies.json"

    @property
    def _is_per_user(self) -> bool:
        return self._user_id is not None and self._db is not None

    # ── Public API ─────────────────────────────────────────────────────

    def has_saved_session(self) -> bool:
        if self._is_per_user:
            return bool(self._db.get_user_cookies(self._user_id))
        return self._cookie_path.exists()

    def get_cookies(self) -> dict[str, str]:
        """Load saved cookies. Returns empty dict if none."""
        if self._is_per_user:
            return self._db.get_user_cookies(self._user_id)

        if not self._cookie_path.exists():
            return {}
        try:
            with open(self._cookie_path) as f:
                cookies = json.load(f)
            return cookies if isinstance(cookies, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}

    def save_cookies(self, cookies: dict[str, str]) -> None:
        if self._is_per_user:
            self._db.save_user_cookies(self._user_id, cookies)
            logger.info("Saved %d cookies for user %s", len(cookies), self._user_id)
            return

        with open(self._cookie_path, "w") as f:
            json.dump(cookies, f, indent=2)
        logger.info("Saved %d cookies to %s", len(cookies), self._cookie_path)

    def clear_session(self) -> None:
        if self._is_per_user:
            self._db.clear_user_cookies(self._user_id)
            logger.info("Cleared cookies for user %s", self._user_id)
            return

        if self._cookie_path.exists():
            self._cookie_path.unlink()
            logger.info("Session cleared")

    def import_from_browser(self, domain: str, browser_name: str = "chrome") -> dict[str, str]:
        """Extract cookies for a domain from the user's browser (local only)."""
        try:
            from .cookie_bridge import extract_cookies_for_url
        except ImportError:
            logger.warning("cookie_bridge not available")
            return {}

        try:
            storage = extract_cookies_for_url(f"https://{domain}", browser_name)
            raw_cookies = storage.get("cookies", [])
            cookies = {c["name"]: c["value"] for c in raw_cookies if c.get("name")}
            if cookies:
                self.save_cookies(cookies)
            return cookies
        except Exception as e:
            logger.warning("Browser cookie extraction failed: %s", e)
            return {}

    def get_available_browsers(self) -> list[str]:
        try:
            from .cookie_bridge import detect_available_browsers
            return detect_available_browsers()
        except ImportError:
            return []

    # ── Cookie parsing helpers ─────────────────────────────────────────

    @staticmethod
    def parse_cookie_string(cookie_str: str) -> dict[str, str]:
        cookies = {}
        for part in cookie_str.strip().replace("\n", ";").split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            key, _, value = part.partition("=")
            key = key.strip()
            value = value.strip().strip('"')
            if key:
                cookies[key] = value
        return cookies

    @staticmethod
    def validate_cookies(cookies: dict[str, str]) -> tuple[bool, str]:
        missing = ESSENTIAL_COOKIES - set(cookies.keys())
        if missing:
            return False, f"Missing required cookies: {', '.join(sorted(missing))}"
        return True, "OK"
