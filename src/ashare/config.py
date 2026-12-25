"""Repository paths and JSON configuration loader."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BEIJING_TZ = timezone(timedelta(hours=8))
REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
DATA_DIR = REPO_ROOT / "data"


def now_beijing() -> datetime:
    """Return current timezone-aware datetime in Asia/Shanghai (UTC+8)."""
    return datetime.now(BEIJING_TZ)


def load_json_config(filename: str) -> dict[str, Any]:
    """Load a JSON config file from the repository config/ directory."""
    path = CONFIG_DIR / filename
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_settings() -> dict[str, Any]:
    return load_json_config("settings.json")


def load_account_config() -> dict[str, Any]:
    return load_json_config("account.json")


def load_etf_watchlist() -> dict[str, Any]:
    return load_json_config("etf_watchlist.json")
