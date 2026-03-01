"""
Downloader module — thin wrapper kept for backward compatibility.

Video/asset downloading is now handled directly by QAPClient.download_asset().
This module provides the sanitize_filename utility used elsewhere.
"""

import re


def sanitize_filename(name: str) -> str:
    """Convert a string to a safe filename."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", "_", name)
    name = name.strip("_.")
    return name[:200] if name else "unnamed"
