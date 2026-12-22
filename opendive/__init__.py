"""OpenDive: voice-first, Skydive-speed open-source Windows computer use."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def user_data_dir() -> Path:
    """Per-user writable directory for fallback config, logs, and credentials."""
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".opendive")) / "OpenDive"


def env_file_path() -> Path:
    """Where settings are saved: next to the app, or per user once that place turned out to be read-only."""
    fallback = user_data_dir() / ".env"
    return fallback if fallback.exists() else ROOT / ".env"


def load_env_files() -> None:
    """Real environment variables win, then the file that settings are saved to, then the other one."""
    load_dotenv(user_data_dir() / ".env")
    load_dotenv(ROOT / ".env")


load_env_files()

DEFAULT_MODEL = "gpt-6.1-terra"
DEFAULT_EFFORT = "low"

_env_lock = threading.Lock()


def env(name: str, default: str = "", *legacy: str) -> str:
    for key in (name, *legacy):
        value = os.environ.get(key)
        if value not in (None, ""):
            return value.strip()
    return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = env(name, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}


def env_int(name: str, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        val = int(env(name, str(default)))
    except ValueError:
        val = default
    if minimum is not None:
        val = max(minimum, val)
    if maximum is not None:
        val = min(maximum, val)
    return val


def env_float(name: str, default: float, *, minimum: float | None = None, maximum: float | None = None) -> float:
    try:
        val = float(env(name, str(default)))
    except ValueError:
        val = default
    if minimum is not None:
        val = max(minimum, val)
    if maximum is not None:
        val = min(maximum, val)
    return val


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=target.parent, encoding="utf-8", delete=False, prefix=".env.", suffix=".tmp") as tmp:
        tmp.write(text)
        tmp_path = Path(tmp.name)
    try:
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def save_env(updates: dict[str, str], path: Path | None = None) -> None:
    """Atomically persist key=value updates to .env and mirror them into os.environ."""
    cleaned: dict[str, str] = {}
    for k, v in updates.items():
        ks = str(k).strip()
        if not ks or any(ch in ks for ch in ("=", "\r", "\n", " ", "\t")):
            raise ValueError(f"Invalid environment variable name: {k!r}")
        cleaned[ks] = str(v).replace("\r", "").replace("\n", "")

    def _fmt(val: str) -> str:
        if any(ch in val for ch in (" ", "\t", "#", "'", '"', "\\")):
            return '"' + val.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return val

    def _write_to(target: Path) -> None:
        existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
        remaining = dict(cleaned)
        written: set[str] = set()
        out: list[str] = []
        for raw in existing:
            stripped = raw.strip()
            key, sep, _ = raw.partition("=")
            k = key.strip()
            if stripped and not stripped.startswith("#") and sep and k in cleaned:
                if k in remaining:
                    out.append(f"{k}={_fmt(remaining.pop(k))}")
                    written.add(k)
                # Drop any duplicate occurrences of updated keys so load_dotenv won't read stale values.
                continue
            out.append(raw)
        for k, v in remaining.items():
            out.append(f"{k}={_fmt(v)}")
        _atomic_write_text(target, "\n".join(out) + "\n")

    with _env_lock:
        env_path = path or env_file_path()
        try:
            _write_to(env_path)
        except PermissionError:
            if path is not None:
                raise
            _write_to(user_data_dir() / ".env")
        for k, v in cleaned.items():
            os.environ[k] = v
