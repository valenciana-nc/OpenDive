"""OpenDive: voice-first, Skydive-speed open-source Windows computer use."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DEFAULT_MODEL = "gpt-6.1-terra"
DEFAULT_EFFORT = "low"


def env(name: str, default: str = "", *legacy: str) -> str:
    for key in (name, *legacy):
        value = os.environ.get(key)
        if value not in (None, ""):
            return value.strip()
    return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = env(name, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}
