"""The desktop launcher must work on first use and offline on later runs."""

import hashlib
from unittest.mock import patch

import pytest

from opendive import setup_voice


def test_setup_verifies_caches_and_repairs(tmp_path, monkeypatch):
    data = b"verified model"
    target = tmp_path / "model.bin"
    monkeypatch.setattr(setup_voice, "VAD_MODEL", tmp_path / "silero_vad_v6.onnx")
    monkeypatch.setattr(setup_voice, "_VAD_FILES", {target.name: hashlib.sha256(data).hexdigest()})
    monkeypatch.setattr(setup_voice, "_MOONSHINE_FILES", {})
    with patch.object(setup_voice.requests, "get") as download:
        response = download.return_value.__enter__.return_value
        response.iter_content.return_value = [data[:3], data[3:]]
        assert setup_voice.install() is True
        assert target.read_bytes() == data
        assert setup_voice.install() is False
        assert download.call_count == 1
        target.write_bytes(b"corrupt")
        assert setup_voice.install() is True
        assert target.read_bytes() == data
        assert download.call_count == 2


def test_setup_discards_bad_download(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_voice, "VAD_MODEL", tmp_path / "silero_vad_v6.onnx")
    monkeypatch.setattr(setup_voice, "_VAD_FILES", {"model.bin": "0" * 64})
    monkeypatch.setattr(setup_voice, "_MOONSHINE_FILES", {})
    with patch.object(setup_voice.requests, "get") as download:
        download.return_value.__enter__.return_value.iter_content.return_value = [b"wrong model"]
        with pytest.raises(ValueError, match="Checksum mismatch"):
            setup_voice.install()
    assert not list(tmp_path.iterdir())


def test_setup_installs_moonshine_and_speech_detector(tmp_path, monkeypatch):
    moonshine, vad = tmp_path / "moonshine", tmp_path / "vad" / "silero_vad_v6.onnx"
    monkeypatch.setattr(setup_voice, "MOONSHINE_ENGLISH", moonshine)
    monkeypatch.setattr(setup_voice, "VAD_MODEL", vad)
    monkeypatch.setattr(setup_voice, "_MOONSHINE_FILES", {"encoder.ort": hashlib.sha256(b"m").hexdigest()})
    monkeypatch.setattr(setup_voice, "_VAD_FILES", {vad.name: hashlib.sha256(b"v").hexdigest()})
    with patch.object(setup_voice.requests, "get") as download:
        response = download.return_value.__enter__.return_value
        response.iter_content.side_effect = [[b"m"], [b"v"]]
        assert setup_voice.install() is True
    assert (moonshine / "encoder.ort").read_bytes() == b"m"
    assert vad.read_bytes() == b"v"
    urls = [call.args[0] for call in download.call_args_list]
    assert urls[0].startswith(setup_voice._MOONSHINE_BASE) and urls[1].startswith(setup_voice._VAD_BASE)
