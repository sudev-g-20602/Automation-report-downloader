"""
Cookie bridge — extracts cookies from the user's browser (Chrome/Chromium/Edge/Brave)
directly from the cookie database on disk, decrypts them, and converts to
Playwright's storage_state format.

This allows the app to reuse the user's existing browser session — the user
logs in via SSO in their own browser (in a new tab), and we grab those cookies
for Playwright to use headlessly.

macOS: reads the Chrome Safe Storage key from the Keychain, uses AES-CBC decryption.
Linux: uses the default 'peanuts' password with AES-CBC.
"""

import json
import os
import platform
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from rich.console import Console

console = Console()

# Chrome-family browser cookie DB locations (macOS)
BROWSER_COOKIE_PATHS_MACOS = {
    "chrome": Path.home() / "Library/Application Support/Google/Chrome/Default/Cookies",
    "chrome_beta": Path.home() / "Library/Application Support/Google/Chrome Beta/Default/Cookies",
    "chromium": Path.home() / "Library/Application Support/Chromium/Default/Cookies",
    "edge": Path.home() / "Library/Application Support/Microsoft Edge/Default/Cookies",
    "brave": Path.home() / "Library/Application Support/BraveSoftware/Brave-Browser/Default/Cookies",
}

# Chrome-family browser cookie DB locations (Linux)
BROWSER_COOKIE_PATHS_LINUX = {
    "chrome": Path.home() / ".config/google-chrome/Default/Cookies",
    "chromium": Path.home() / ".config/chromium/Default/Cookies",
    "edge": Path.home() / ".config/microsoft-edge/Default/Cookies",
    "brave": Path.home() / ".config/BraveSoftware/Brave-Browser/Default/Cookies",
}

# Keychain service names for decryption key (macOS)
KEYCHAIN_SERVICES = {
    "chrome": "Chrome Safe Storage",
    "chrome_beta": "Chrome Safe Storage",
    "chromium": "Chromium Safe Storage",
    "edge": "Microsoft Edge Safe Storage",
    "brave": "Brave Safe Storage",
}


def extract_cookies_for_url(url: str, browser: str = "chrome") -> dict:
    """
    Extract all cookies relevant to a URL from the specified browser.

    Args:
        url: The target URL to extract cookies for.
        browser: Browser name (chrome, edge, brave, chromium).

    Returns:
        A Playwright-compatible storage_state dict with cookies.

    Raises:
        FileNotFoundError: If the cookie database doesn't exist.
        RuntimeError: If decryption fails.
    """
    parsed = urlparse(url)
    domain = parsed.netloc

    # Find the cookie database
    system = platform.system()
    if system == "Darwin":
        cookie_paths = BROWSER_COOKIE_PATHS_MACOS
    elif system == "Linux":
        cookie_paths = BROWSER_COOKIE_PATHS_LINUX
    else:
        raise RuntimeError(f"Unsupported platform: {system}. Windows support not yet implemented.")

    cookie_db = cookie_paths.get(browser)
    if not cookie_db or not cookie_db.exists():
        raise FileNotFoundError(
            f"Cookie database not found for '{browser}' at {cookie_db}. "
            f"Make sure {browser.title()} is installed and has been used at least once."
        )

    # Copy the DB to a temp file (browser may have it locked)
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(tmp_fd)
    try:
        shutil.copy2(cookie_db, tmp_path)

        # Also copy the WAL and SHM files if they exist (for recent writes)
        for suffix in ["-wal", "-shm"]:
            wal_file = Path(str(cookie_db) + suffix)
            if wal_file.exists():
                shutil.copy2(wal_file, tmp_path + suffix)

        # Get decryption key
        key = _get_decryption_key(browser, system)

        # Read and decrypt cookies
        cookies = _read_cookies(tmp_path, domain, key)

        console.print(
            f"[green]Extracted {len(cookies)} cookie(s) from {browser.title()} "
            f"for domain '{domain}'[/green]"
        )

        return {
            "cookies": cookies,
            "origins": [],
        }

    finally:
        os.unlink(tmp_path)
        for suffix in ["-wal", "-shm"]:
            tmp_extra = tmp_path + suffix
            if os.path.exists(tmp_extra):
                os.unlink(tmp_extra)


def save_as_storage_state(storage_state: dict, path: Path) -> None:
    """Save a storage state dict to a JSON file for Playwright."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(storage_state, f, indent=2)


def detect_available_browsers() -> list[str]:
    """Return a list of browsers that have cookie databases available."""
    system = platform.system()
    if system == "Darwin":
        paths = BROWSER_COOKIE_PATHS_MACOS
    elif system == "Linux":
        paths = BROWSER_COOKIE_PATHS_LINUX
    else:
        return []

    return [name for name, path in paths.items() if path.exists()]


def _get_decryption_key(browser: str, system: str) -> bytes:
    """
    Get the AES decryption key for Chrome-family cookie encryption.

    macOS: Reads from the Keychain.
    Linux: Uses the hardcoded 'peanuts' password.
    """
    if system == "Darwin":
        service_name = KEYCHAIN_SERVICES.get(browser, "Chrome Safe Storage")
        try:
            password = subprocess.check_output(
                [
                    "security", "find-generic-password",
                    "-s", service_name,
                    "-w",
                ],
                stderr=subprocess.DEVNULL,
            ).strip()
        except subprocess.CalledProcessError:
            raise RuntimeError(
                f"Could not read '{service_name}' from Keychain. "
                f"Make sure {browser.title()} has been opened at least once."
            )
    elif system == "Linux":
        password = b"peanuts"
    else:
        raise RuntimeError(f"Unsupported platform: {system}")

    # Derive AES key using PBKDF2
    import hashlib
    key = hashlib.pbkdf2_hmac(
        "sha1",
        password if isinstance(password, bytes) else password.encode("utf-8"),
        b"saltysalt",
        1003,
        dklen=16,
    )
    return key


def _decrypt_cookie_value(encrypted_value: bytes, key: bytes) -> str:
    """Decrypt a single Chrome cookie value using AES-128-CBC."""
    if not encrypted_value:
        return ""

    # v10 prefix indicates Chrome's encryption format
    if encrypted_value[:3] == b"v10":
        encrypted_value = encrypted_value[3:]

        # AES-128-CBC with 16 spaces as IV
        iv = b" " * 16

        # Use cryptography library for decryption
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
        decryptor = cipher.decryptor()

        decrypted = decryptor.update(encrypted_value) + decryptor.finalize()

        # Remove PKCS7 padding
        if decrypted:
            padding_len = decrypted[-1]
            if 0 < padding_len <= 16:
                decrypted = decrypted[:-padding_len]

        return decrypted.decode("utf-8", errors="replace")

    # Unencrypted value
    try:
        return encrypted_value.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _read_cookies(db_path: str, domain: str, key: bytes) -> list[dict]:
    """Read cookies from the SQLite database and decrypt them."""
    conn = sqlite3.connect(db_path)
    conn.text_factory = bytes

    # Strip port from domain for matching
    bare_domain = domain.split(":")[0]

    # Query cookies matching the domain (including subdomains)
    query = """
        SELECT host_key, name, encrypted_value, value, path,
               expires_utc, is_secure, is_httponly, samesite
        FROM cookies
        WHERE host_key LIKE ? OR host_key LIKE ?
    """

    try:
        cursor = conn.execute(query, (f"%{bare_domain}%", f"%.{bare_domain}%"))
    except sqlite3.OperationalError:
        # Older Chrome versions may have different column names
        query = """
            SELECT host_key, name, encrypted_value, value, path,
                   expires_utc, secure, httponly, 1
            FROM cookies
            WHERE host_key LIKE ? OR host_key LIKE ?
        """
        cursor = conn.execute(query, (f"%{bare_domain}%", f"%.{bare_domain}%"))

    cookies = []
    for row in cursor:
        host_key = row[0].decode("utf-8", errors="replace") if isinstance(row[0], bytes) else row[0]
        name = row[1].decode("utf-8", errors="replace") if isinstance(row[1], bytes) else row[1]
        encrypted_value = row[2]
        plain_value = row[3]
        path = row[4].decode("utf-8", errors="replace") if isinstance(row[4], bytes) else row[4]
        expires_utc = row[5]
        is_secure = row[6]
        is_httponly = row[7]
        samesite_val = row[8]

        # Decrypt the value
        if encrypted_value and len(encrypted_value) > 0:
            value = _decrypt_cookie_value(encrypted_value, key)
        elif plain_value:
            value = plain_value.decode("utf-8", errors="replace") if isinstance(plain_value, bytes) else plain_value
        else:
            value = ""

        if not name or not value:
            continue

        # Convert Chrome's expires_utc (microseconds since 1601-01-01) to Unix timestamp
        if expires_utc and expires_utc > 0:
            expires_unix = (expires_utc / 1_000_000) - 11644473600
        else:
            expires_unix = -1

        # Map samesite values
        samesite_map = {0: "None", 1: "Lax", 2: "Strict"}
        samesite = samesite_map.get(samesite_val, "Lax") if isinstance(samesite_val, int) else "Lax"

        cookies.append({
            "name": name,
            "value": value,
            "domain": host_key,
            "path": path or "/",
            "expires": expires_unix,
            "httpOnly": bool(is_httponly),
            "secure": bool(is_secure),
            "sameSite": samesite,
        })

    conn.close()
    return cookies
