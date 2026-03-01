"""
Configuration loader — reads and validates the YAML config file.
"""

import sys
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config.yaml")


def load_config(config_path: str | Path | None = None) -> dict:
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
    return config


def _set_defaults(config: dict) -> None:
    config.setdefault("auth", {})
    config["auth"].setdefault("session_dir", ".session")

    config.setdefault("output", {})
    config["output"].setdefault("base_dir", "reports")
    config["output"].setdefault("save_raw_json", True)

    config.setdefault("api", {})
    config["api"].setdefault("default_max_row", 100)
    config["api"].setdefault("default_search_type", "breakage")
    config["api"].setdefault("verify_ssl", False)
