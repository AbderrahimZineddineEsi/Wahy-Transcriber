"""Shared fixtures. Settings and the run history go to a temporary folder in every test; the download cache
(~/.cache/tadqeeq-platform) is the real one, so the HF files and the playlist are fetched only once.

Markers: `network` (reads Hugging Face; read only), `heavy` (starts Daleel's search worker, ~3 GB RAM; runs only
with RUN_HEAVY=1)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fatwa_platform import config, playlist

FAWZAN_REPO = "ZenoAbderrahim/fawzan-youtube-fatwas"
FAWZAN_URL = "https://www.youtube.com/playlist?list=PLLDw9qEkVzfY"
LOCAL_PLAYLIST = config.YOUTUBE_FATWAS_DIR / "data" / "playlist.json"


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Settings + runs.json in tmp; the real settings file's HF token (if any) is still used for reads."""
    real = config.load()
    d = tmp_path / "config"
    monkeypatch.setattr(config, "CONFIG_DIR", d)
    monkeypatch.setattr(config, "SETTINGS_FILE", d / "settings.json")
    monkeypatch.setattr(config, "RUNS_FILE", d / "runs.json")
    if real.get("hf_token"):
        monkeypatch.setattr(config, "hf_token", lambda: real["hf_token"])
    yield d


@pytest.fixture(scope="session")
def fawzan_playlist() -> dict:
    """The Fawzan playlist: the platform's cached copy, else built from youtube_fatwas/data/playlist.json (no network)."""
    try:
        return playlist.fetch(FAWZAN_URL)            # cached copy when present
    except Exception:
        pl = json.loads(LOCAL_PLAYLIST.read_text(encoding="utf-8"))
        playlist.put_cache(pl)
        return pl


def pytest_runtest_setup(item):
    if "heavy" in item.keywords and os.environ.get("RUN_HEAVY") != "1":
        pytest.skip("heavy: set RUN_HEAVY=1 to start Daleel's search worker (~3 GB RAM)")
