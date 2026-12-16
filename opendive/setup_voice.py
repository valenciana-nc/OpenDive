"""Fetch and verify the default English speech model for this checkout."""
from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

from . import ROOT

LOCAL_ENGLISH = ROOT / "data" / "whisper" / "tiny.en"

_BASE = "https://huggingface.co/Systran/faster-whisper-tiny.en/resolve/0d3d19a32d3338f10357c0889762bd8d64bbdeba"
_FILES = {
    "config.json": "14b1b421a90349bc551b881461426b561a874049cb9e4c4864f2ca384f6a7cc5",
    "tokenizer.json": "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
    "vocabulary.txt": "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
    "model.bin": "1a5afae06a4db91c975c9a9d78be5cc110ee4ea022ad57d55492e4550e936b2a",
}


def install() -> bool:
    """Return True when any missing or damaged file was replaced."""
    changed = False
    LOCAL_ENGLISH.mkdir(parents=True, exist_ok=True)
    for name, expected in _FILES.items():
        target = LOCAL_ENGLISH / name
        if target.exists():
            with target.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() == expected:
                    continue
        print(f"Downloading {name}")
        with NamedTemporaryFile(dir=LOCAL_ENGLISH, delete=False) as tmp:
            path = Path(tmp.name)
        try:
            digest = hashlib.sha256()
            with requests.get(f"{_BASE}/{name}", stream=True, timeout=60) as response, path.open("wb") as file:
                response.raise_for_status()
                for chunk in response.iter_content(1024 * 1024):
                    digest.update(chunk)
                    file.write(chunk)
            if digest.hexdigest() != expected:
                raise ValueError(f"Checksum mismatch for {name}")
            path.replace(target)
            changed = True
        finally:
            path.unlink(missing_ok=True)
    return changed


if __name__ == "__main__":
    install()
    print("English voice model verified.")
