"""Settings, paths and secrets of the Fatwa Farm platform.

Settings live in `~/.config/tadqeeq-platform/settings.json` (mode 600). Every key has a default (`DEFAULTS`), so a
missing file just means "all defaults". The HF token is the only secret kept there; when it is empty, the
`huggingface_hub` cache login (`hf auth login`) is used instead. Kaggle credentials stay in `~/.kaggle/`.

Never print or log `hf_token()`: use `public_settings()` to show settings in the UI.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType

CONFIG_DIR = Path(os.environ.get("TADQEEQ_PLATFORM_CONFIG", Path.home() / ".config" / "tadqeeq-platform"))
CACHE_DIR = Path(os.environ.get("TADQEEQ_PLATFORM_CACHE", Path.home() / ".cache" / "tadqeeq-platform"))
SETTINGS_FILE = CONFIG_DIR / "settings.json"
RUNS_FILE = CONFIG_DIR / "runs.json"            # the platform's own run history (kaggle_run.py)

PLATFORM_DIR = Path(__file__).resolve().parents[1]          # youtube_fatwas/platform
YOUTUBE_FATWAS_DIR = PLATFORM_DIR.parent                    # youtube_fatwas
REPO_DIR = YOUTUBE_FATWAS_DIR.parent                        # the Tadqeeq repo
KAGGLE_DIR = YOUTUBE_FATWAS_DIR / "kaggle"                  # fatwa_farm.py, dataset_hub.py, slice_lectures.py ...

SECRET_KEYS = ("hf_token",)

DEFAULTS: dict = {
    "hf_token": "",                                  # write token; "" = use the HF cache login (read only here)
    "hf_user": "ZenoAbderrahim",                     # owner of the Daleel datasets
    "hf_tag": "daleel-fatwas",                       # tag Daleel looks for
    "default_dataset": "ZenoAbderrahim/fawzan-youtube-fatwas",
    "default_mode": "auto",                          # fatwa | lecture | auto
    "threshold_min": 20,                             # longer videos are lectures (sliced) or skipped (fatwa mode)
    "slice_min": 3,
    "overlap_s": 20,
    "daleel_repo": "/home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag",
    "daleel_url": "http://127.0.0.1:7860",
    "daleel_python": "",                             # "" = <daleel_repo>/.venv/bin/python
    "daleel_memory_max": "4G",                       # systemd cap of Daleel's sync and search worker
    "embedder_device": "cpu",                        # search worker: cpu (default) or cuda
    "kaggle_user": "abderrahimzineddine",
    "kaggle_kernel": "abderrahimzineddine/tadqeeq-fatwa-farm",
    "kaggle_dataset_sources": "",                    # private Kaggle datasets attached on Launch (e.g. personal-hf-token)
    "kaggle_accelerator": "NvidiaTeslaT4",           # T4 x2
    "weekly_gpu_h": 30.0,                            # Kaggle's free GPU quota per week
    "quota_reset_weekday": 5,                        # 0=Monday ... 5=Saturday (Kaggle resets the quota weekly)
    "tadqeeq_branch": "youtube-fatwas",
}


def load() -> dict:
    """All settings: the file's values over `DEFAULTS` (unknown keys in the file are kept)."""
    out = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            out.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    return out


def get(key: str):
    return load().get(key, DEFAULTS.get(key))


def save(updates: dict) -> dict:
    """Merge `updates` into the settings file (created with mode 600) and return the public view.
    A secret given as "" or None is left unchanged unless `{"hf_token": None}` is meant to clear it: pass
    `clear_hf_token=True` in `updates` for that."""
    cur = {}
    if SETTINGS_FILE.exists():
        try:
            cur = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cur = {}
    updates = dict(updates)
    clear = updates.pop("clear_hf_token", False)
    for k in SECRET_KEYS:
        if k in updates and not updates[k]:
            updates.pop(k)
    cur.update(updates)
    if clear:
        cur.pop("hf_token", None)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    tmp.replace(SETTINGS_FILE)
    return public_settings()


def public_settings() -> dict:
    """Settings safe to show: secrets replaced by "set" / "not set"."""
    s = load()
    for k in SECRET_KEYS:
        s[k] = "set" if s.get(k) else "not set (HF cache login is used)"
    return s


def hf_token() -> str | None:
    """The HF token from the settings file, else None (huggingface_hub then uses its cache login). Never log it."""
    return load().get("hf_token") or None


def daleel_python() -> Path:
    s = load()
    return Path(s["daleel_python"]) if s.get("daleel_python") else Path(s["daleel_repo"]) / ".venv" / "bin" / "python"


def cache_dir(*parts: str) -> Path:
    p = CACHE_DIR.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def lecture_defaults() -> dict:
    s = load()
    return {"threshold_min": s["threshold_min"], "slice_min": s["slice_min"], "overlap_s": s["overlap_s"]}


_MODULES: dict[str, ModuleType | None] = {}


def kaggle_module(name: str, required: bool = True) -> ModuleType | None:
    """Import `youtube_fatwas/kaggle/<name>.py` by file path (that folder is not a package). Returns None when the
    file does not exist and `required` is False. Cached per process."""
    if name in _MODULES and _MODULES[name] is not None:
        return _MODULES[name]
    path = KAGGLE_DIR / f"{name}.py"
    if not path.exists():
        if required:
            raise FileNotFoundError(f"{path} does not exist")
        return None
    spec = importlib.util.spec_from_file_location(f"kaggle_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    _MODULES[name] = mod
    return mod
