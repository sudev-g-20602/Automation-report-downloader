"""
Configuration loader — reads YAML config and applies environment variable overrides.
"""

import os
import sys
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config.yaml")

_ENV_OVERRIDES = {
    "ZOHO_CLIENT_ID":     ("zoho_oauth", "client_id"),
    "ZOHO_CLIENT_SECRET": ("zoho_oauth", "client_secret"),
    "ZOHO_REDIRECT_URI":  ("zoho_oauth", "redirect_uri"),
    "ZOHO_ACCOUNTS_URL":  ("zoho_oauth", "accounts_url"),
}


def load_config(config_path: str | Path | None = None) -> dict:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH

    if not path.exists():
        print(f"Config file not found: {path}")
        sys.exit(1)

    try:
        with open(path) as f:
            config = yaml.safe_load(f) or {}
    except yaml.YAMLError as e:
        print(f"Invalid YAML in config file: {e}")
        sys.exit(1)

    _set_defaults(config)
    _apply_env_overrides(config)
    return config


def _set_defaults(config: dict) -> None:
    config.setdefault("auth", {})
    config["auth"].setdefault("session_dir", ".session")

    config.setdefault("zoho_oauth", {})
    config["zoho_oauth"].setdefault("client_id", "")
    config["zoho_oauth"].setdefault("client_secret", "")
    config["zoho_oauth"].setdefault("redirect_uri", "")
    config["zoho_oauth"].setdefault("accounts_url", "https://accounts.zoho.com")
    config["zoho_oauth"].setdefault("scopes", "aaaserver.profile.READ")

    config.setdefault("output", {})
    config["output"].setdefault("base_dir", "reports")
    config["output"].setdefault("save_raw_json", True)

    config.setdefault("api", {})
    config["api"].setdefault("default_max_row", 100)
    config["api"].setdefault("default_search_type", "breakage")
    config["api"].setdefault("verify_ssl", False)


def _apply_env_overrides(config: dict) -> None:
    for env_var, path in _ENV_OVERRIDES.items():
        value = os.environ.get(env_var)
        if value:
            section, key = path
            config.setdefault(section, {})[key] = value
