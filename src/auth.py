"""
Authentication module — manages cookie-based auth for QAP APIs.

Supports three strategies:
1. Saved session — load cookies from a previous run.
2. Browser extraction — pull cookies from the user's Chrome/Edge/Brave.
3. Manual input — user pastes cookies directly (used on Catalyst / remote).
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
    """Manages QAP authentication cookies."""

    def __init__(self, config: dict):
        self.config = config
        session_dir = Path(config.get("auth", {}).get("session_dir", ".session"))
        session_dir.mkdir(parents=True, exist_ok=True)
        self.cookie_path = session_dir / "cookies.json"

    # ── Public API ─────────────────────────────────────────────────────

    def has_saved_session(self) -> bool:
        return self.cookie_path.exists()

    def get_cookies(self) -> dict[str, str]:
        """Load the saved cookie jar. Returns empty dict if none found."""
        if not self.cookie_path.exists():
            return {}
        try:
            with open(self.cookie_path) as f:
                cookies = json.load(f)
            if not isinstance(cookies, dict):
                return {}
            return cookies
        except (json.JSONDecodeError, OSError):
            return {}

    def save_cookies(self, cookies: dict[str, str]) -> None:
        """Persist cookies to disk."""
        with open(self.cookie_path, "w") as f:
            json.dump(cookies, f, indent=2)
        logger.info("Saved %d cookies to %s", len(cookies), self.cookie_path)

    def clear_session(self) -> None:
        if self.cookie_path.exists():
            self.cookie_path.unlink()
            logger.info("Session cleared")

    def import_from_browser(self, domain: str, browser_name: str = "chrome") -> dict[str, str]:
        """
        Extract cookies for a domain from the user's browser.
        Only works locally (not on Catalyst).
        """
        try:
            from .cookie_bridge import extract_cookies_for_url, detect_available_browsers
        except ImportError:
            logger.warning("cookie_bridge not available (missing cryptography lib?)")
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
        """
        Parse a raw Cookie header string or semicolon-separated cookies.

        Accepts formats:
          - "key1=value1; key2=value2; ..."
          - Multiline "key=value" pairs
          - curl -b style strings
        """
        cookies = {}
        cookie_str = cookie_str.strip()

        for part in cookie_str.replace("\n", ";").split(";"):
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
        """Check that essential auth cookies are present."""
        missing = ESSENTIAL_COOKIES - set(cookies.keys())
        if missing:
            return False, f"Missing required cookies: {', '.join(sorted(missing))}"
        return True, "OK"
