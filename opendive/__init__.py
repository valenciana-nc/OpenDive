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


def save_env(updates: dict[str, str], path: Path | None = None) -> None:
    """Atomically persist key=value updates to .env and mirror them into os.environ."""
    env_path = path or (ROOT / ".env")
    existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    remaining = {k: str(v) for k, v in updates.items()}
    out: list[str] = []

    def _fmt(val: str) -> str:
        if any(ch in val for ch in (" ", "\t", "#", "'", '"', "\\")):
            return '"' + val.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return val

    for raw in existing:
        stripped = raw.strip()
        key, sep, _ = raw.partition("=")
        k = key.strip()
        if stripped and not stripped.startswith("#") and sep and k in remaining:
            out.append(f"{k}={_fmt(remaining.pop(k))}")
        else:
            out.append(raw)
    for k, v in remaining.items():
        out.append(f"{k}={_fmt(v)}")
    tmp = env_path.with_name(env_path.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, env_path)
    for k, v in updates.items():
        os.environ[k] = str(v)
