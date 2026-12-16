"""The desktop launcher must work on first use and offline on later runs."""

import hashlib
from unittest.mock import patch

import pytest

from opendive import setup_voice


def test_setup_verifies_caches_and_repairs(tmp_path, monkeypatch):
    data = b"verified model"
    target = tmp_path / "model.bin"
    monkeypatch.setattr(setup_voice, "LOCAL_ENGLISH", tmp_path)
    monkeypatch.setattr(setup_voice, "_FILES", {target.name: hashlib.sha256(data).hexdigest()})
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
    monkeypatch.setattr(setup_voice, "LOCAL_ENGLISH", tmp_path)
    monkeypatch.setattr(setup_voice, "_FILES", {"model.bin": "0" * 64})
    with patch.object(setup_voice.requests, "get") as download:
        download.return_value.__enter__.return_value.iter_content.return_value = [b"wrong model"]
        with pytest.raises(ValueError, match="Checksum mismatch"):
            setup_voice.install()
    assert not list(tmp_path.iterdir())
