"""Minimal environment configuration, lazy DB/R2 access and safe defaults."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[2]


def load_settings() -> dict:
    load_dotenv(dotenv_path=_ROOT / ".env", override=False)
    # Secrets are NEVER returned by an HTTP endpoint or printed in logs.
    return {
        "MAX_CONTENT_LENGTH": 2 * 1024 * 1024,
        "JSON_SORT_KEYS": False,
        "APP_ENV": os.getenv("APP_ENV", "production"),
        "TESTING": False,
    }


def required(name: str) -> str:
    """Fail before connecting if a required provider value is still a placeholder."""
    value = os.getenv(name, "").strip()
    if (not value or value.lower().startswith("replace_") or
            value.startswith("YOUR_") or "YOUR_ACCOUNT_ID" in value):
        raise RuntimeError(f"Missing configuration value: {name}")
    if value == "replace-with-a-strong-random-secret":
        raise RuntimeError(f"Missing configuration value: {name}")
    if name == "APP_SECRET_KEY" and len(value) < 32:
        raise RuntimeError("APP_SECRET_KEY must contain at least 32 characters")
    return value
