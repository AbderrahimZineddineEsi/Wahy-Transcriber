"""The two cells of the Kaggle notebook: the settings (the only thing that changes between runs) and the runner (always
the same: it clones Tadqeeq and runs notebook_main.py with the settings). make_notebook.py writes the .ipynb from
these; the platform pastes a settings cell or pushes a whole notebook.

    from notebook_cells import settings_cell, runner_cell, notebook
    print(settings_cell({"SOURCE_URL": "https://www.youtube.com/playlist?list=...", "DATASET": "albani-fatwas"}))

PLAYLIST_URL is the older name of SOURCE_URL: settings_cell() takes it as SOURCE_URL when SOURCE_URL is not given
(and adds a `PLAYLIST_URL = ...` line with the same value, for readers that still look for it; notebook_main stops
if the two differ).
"""
from __future__ import annotations

import json

REPO_URL = "https://github.com/AbderrahimZineddineEsi/Wahy-Transcriber.git"
BRANCH = "youtube-fatwas"

# name: (default, comment). Order = the order in the settings cell. notebook_main.py reads the same table.
SETTINGS: dict[str, tuple[object, str]] = {
    "ACTION": ("farm", '"farm": a playlist → a new run; "reslice": re-cut and re-embed RESLICE_RUN (no download, no Whisper)'),
    "SOURCE_URL": ("https://www.youtube.com/playlist?list=PLLDw9qEkVzfY",
                   "a YouTube playlist / channel URL, or archive.org: /details/<item or collection>, /search?query=..."),
    "INCLUDE_VIDEO": (False, "archive.org: also use video files, for recordings that have no audio copy"),
    "GROUPS": ([], 'archive.org: only these ZIPs / folders (names as the platform lists them), e.g. ["أحكام الصيام"]; [] = all'),
    "START": (0, "first position in the playlist (1 = the first video); 0 = from the start"),
    "END": (0, "last position, inclusive; 0 = to the end"),
    "MIN_MINUTES": (0, "skip videos shorter than this many minutes (e.g. 1); 0 = no minimum"),
    "MAX_MINUTES": (0, "skip videos longer than this many minutes (e.g. 3); 0 = no cap (fatwa mode also caps at THRESHOLD_MIN)"),
    "DATASET": ("fawzan-youtube-fatwas", "an existing name adds to it; a new name creates it (private)"),
    "SCHOLAR": ("Saleh Al-Fawzan (YouTube)", "used only for a NEW dataset: the scholar's name in Daleel"),
    "MODE": ("", '"fatwa" (one video = one fatwa), "lecture" (every video cut into passages), "auto" (long ones cut); "" = the dataset\'s'),
    "THRESHOLD_MIN": (0, "a video longer than this is a lecture (fatwa: skipped; auto: cut); 0 = the dataset's (20)"),
    "SLICE_MIN": (0, "passage length in minutes; 0 = the dataset's (3)"),
    "OVERLAP_S": (-1, "seconds shared by two neighbouring passages; -1 = the dataset's (20)"),
    "TITLE_STRIP_PHRASES": ([], 'plain phrases removed from every title, e.g. ["الشيخ عزيز فرحان العنزي", "Sheikh Aziz Farhan Al-Anazi"]'),
    "TITLE_STRIP": ("", r'optional regex removed from every title, e.g. r"\s*-\s*سلسلة الهدى والنور.*$"'),
    "LIMIT": (0, "0 = every video in the range; e.g. 40 for a quick trial"),
    "BUDGET_H": (10.0, "no new downloads after this many hours (then: drain, embed, save; < 12 h in total)"),
    "DOWNLOAD_WORKERS": (8, "parallel YouTube downloads (archive.org: 6, polite)"),
    "ASR_PER_GPU": (2, "Whisper workers per GPU (one left a T4 ~43% busy)"),
    "CONSUMERS_PER_SERVER": (2, "lectures in flight per Tadqeeq server (CPU detection overlaps Laya on the GPU)"),
    "RESLICE_RUN": ("", 'ACTION="reslice": the run id to re-cut, e.g. "2026-12-01_0009_PLLDw9qEkVzfY"'),
    "LIVE": (True, "upload a progress snapshot (live/<run>.json in the dataset) every few minutes"),
    "LIVE_EVERY_S": (300, "seconds between progress snapshots"),
    "RUN_ID": ("", "empty = made from the time and the playlist (set it only to resume a run under its id)"),
    "TADQEEQ_BRANCH": (BRANCH, "the code the runner cell clones"),
    "DALEEL_BRANCH": (BRANCH, "Daleel's code (the embeddings builder)"),
}
DEFAULTS = {k: v for k, (v, _) in SETTINGS.items()}

HEADER = """\
# YouTube playlist or archive.org → Tadqeeq → a Daleel dataset, on Kaggle. Edit these, then Save Version → Save & Run All.
# Before the first run: Settings → Accelerator GPU T4 ×2, Internet on; Add-ons → Secrets → HF_TOKEN (a Hugging Face
# WRITE token). Without the secret, a private Kaggle dataset holding a file hf_token.txt, attached, works too.
# YouTube blocks a machine after ~1,500 downloads: the run then stops cleanly and saves; run again to continue.
# A cookies.txt (Netscape format) in an attached private Kaggle dataset is used automatically."""


def _value(v: object) -> str:
    """A Python literal; a regex with backslashes as a raw string (easier to read and edit) when that is exact."""
    if (isinstance(v, str) and "\\" in v and '"' not in v and "\n" not in v and "\r" not in v
            and (len(v) - len(v.rstrip("\\"))) % 2 == 0):
        return 'r"' + v + '"'
    return repr(v)


def settings_cell(settings: dict | None = None) -> str:
    """The settings cell: every known setting (the given value, else the default) with its comment. Unknown keys
    are added at the end, so a newer notebook_main.py can read them."""
    settings = dict(settings or {})
    alias = settings.pop("PLAYLIST_URL", None)
    if alias is not None:              # a caller still on the old name (its defaults may hold SOURCE_URL's default)
        if settings.get("SOURCE_URL", DEFAULTS["SOURCE_URL"]) in (DEFAULTS["SOURCE_URL"], alias, "", None):
            settings["SOURCE_URL"] = alias
        else:
            raise ValueError("SOURCE_URL and PLAYLIST_URL (its older name) differ: give only SOURCE_URL")
    source_url = settings.get("SOURCE_URL", DEFAULTS["SOURCE_URL"])
    lines = [HEADER, ""]
    for k, (default, comment) in SETTINGS.items():
        lines.append(f"{k} = {_value(settings.pop(k, default))}   # {comment}")
    for k, v in settings.items():
        if not k.isidentifier() or not k.isupper():
            raise ValueError(f"not a setting name: {k!r}")
        lines.append(f"{k} = {_value(v)}")
    if alias is not None:
        lines.append(f"PLAYLIST_URL = {_value(source_url)}   # older name of SOURCE_URL: keep both equal, or delete this line")
    return "\n".join(lines) + "\n"


def runner_cell() -> str:
    """The second cell: clone (or update) Tadqeeq's branch into /tmp/src/tadqeeq and run notebook_main.py in this
    notebook's namespace, so it sees the settings above."""
    return f'''\
# ---- the runner: never changes. It fetches the code and runs youtube_fatwas/kaggle/notebook_main.py -------------
import os, subprocess
TADQEEQ_SRC = "/tmp/src/tadqeeq"
_branch = globals().get("TADQEEQ_BRANCH") or "{BRANCH}"
if os.path.isdir(TADQEEQ_SRC + "/.git"):
    subprocess.run(f"git -C {{TADQEEQ_SRC}} fetch -q --depth 1 origin {{_branch}} && git -C {{TADQEEQ_SRC}} reset -q --hard FETCH_HEAD",
                   shell=True, check=True)
else:
    os.makedirs("/tmp/src", exist_ok=True)
    subprocess.run(f"git clone -q --depth 1 -b {{_branch}} {REPO_URL} {{TADQEEQ_SRC}}", shell=True, check=True)
print("code:", subprocess.run(f"git -C {{TADQEEQ_SRC}} log -1 --format='%h %cd %s' --date=short", shell=True,
                              capture_output=True, text=True).stdout.strip())
RUNNER = True
_main = TADQEEQ_SRC + "/youtube_fatwas/kaggle/notebook_main.py"
exec(compile(open(_main, encoding="utf-8").read(), _main, "exec"), globals())
'''


def notebook(settings: dict | None = None) -> dict:
    """The whole .ipynb (as a dict): the settings cell and the runner, for a T4 ×2 with internet."""
    def code(cid: str, src: str) -> dict:
        return {"id": cid, "cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": src}
    return {"cells": [code("settings", settings_cell(settings)), code("runner", runner_cell())],
            "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                         "language_info": {"name": "python"},
                         "kaggle": {"accelerator": "nvidiaTeslaT4", "isInternetEnabled": True, "isGpuEnabled": True}},
            "nbformat": 4, "nbformat_minor": 5}


def notebook_json(settings: dict | None = None) -> str:
    return json.dumps(notebook(settings), ensure_ascii=False, indent=1)
