"""Fetch and verify the default English speech models for this checkout."""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

from . import ROOT, user_data_dir

_install_lock = threading.Lock()

# Primary engine: Moonshine v2 Medium (MIT), run by the moonshine-voice package.
MOONSHINE_ENGLISH = ROOT / "data" / "moonshine" / "medium-streaming-en"
_MOONSHINE_BASE = "https://download.moonshine.ai/model/medium-streaming-en/quantized_26_11_02"
_MOONSHINE_FILES = {
    "adapter.ort": "cbc25da09b781d3c7e4519fe7e7869d47caa6659e73b7d6f3dcc00613a5947af",
    "cross_kv.ort": "5a93856515ee2ba577ab968f1238a55b84e6d4cc55b005f7d82d618d7b2db0fc",
    "decoder_kv.ort": "83916c35fe11999ab1034cbc840602268b4f054282d4d7e0376ff2e55dcd4810",
    "encoder.ort": "29ceb7c83876b44a2c47200f5f864c602e4a91d80fd8a09b17246b5b64f2341d",
    "frontend.model.ort": "70d3b8de94e3b8e3b81b0fbb019e32a67d3eb40a174292e0db2e3536bdd833ba",
    "frontend.weights.ort": "627934b415c8db6f275a14e59ff419436b27279e00bbc8ea30a274973dfc6dec",
    "streaming_config.json": "28e83b7a28e91472692a035e0dae3116422ae43aeb2bef5ed822c44ce89b88af",
    "tokenizer.bin": "6884b35fd6377d4c4d32336a0bc152f36b64d1e45b6503683cdc238250a8472d",
}

# Speech detector: Silero VAD v6, the same file faster-whisper 1.2.1 ships, run by onnxruntime.
VAD_MODEL = ROOT / "data" / "silero-vad" / "silero_vad_v6.onnx"
_VAD_BASE = "https://raw.githubusercontent.com/SYSTRAN/faster-whisper/65882eee9f5cdbeeb2d877f1131d48cf241b327d/faster_whisper/assets"
_VAD_FILES = {"silero_vad_v6.onnx": "4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2"}


def _install_set(folder: Path, base: str, files: dict[str, str]) -> bool:
    changed = False
    folder.mkdir(parents=True, exist_ok=True)
    for name, expected in files.items():
        target = folder / name
        if target.exists():
            with target.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() == expected:
                    continue
        print(f"Downloading {name}")
        with NamedTemporaryFile(dir=folder, delete=False) as tmp:
            path = Path(tmp.name)
        try:
            digest = hashlib.sha256()
            with requests.get(f"{base}/{name}", stream=True, timeout=60) as response, path.open("wb") as file:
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


def install() -> bool:
    """Return True when any missing or damaged file was replaced."""
    global MOONSHINE_ENGLISH, VAD_MODEL
    with _install_lock:
        try:
            moonshine = _install_set(MOONSHINE_ENGLISH, _MOONSHINE_BASE, _MOONSHINE_FILES)
            vad = _install_set(VAD_MODEL.parent, _VAD_BASE, _VAD_FILES)
            return moonshine or vad
        except PermissionError:
            default_data = ROOT / "data"
            if default_data not in MOONSHINE_ENGLISH.parents and default_data not in VAD_MODEL.parents:
                raise
            fallback_data = user_data_dir() / "data"
            MOONSHINE_ENGLISH = fallback_data / "moonshine" / "medium-streaming-en"
            VAD_MODEL = fallback_data / "silero-vad" / "silero_vad_v6.onnx"
            moonshine = _install_set(MOONSHINE_ENGLISH, _MOONSHINE_BASE, _MOONSHINE_FILES)
            vad = _install_set(VAD_MODEL.parent, _VAD_BASE, _VAD_FILES)
            return moonshine or vad


if __name__ == "__main__":
    install()
    print("English voice models verified.")
