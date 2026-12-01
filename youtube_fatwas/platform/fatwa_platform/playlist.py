"""Inspect a YouTube playlist before a run: what is new, what is long, how many Daleel rows it makes.

    pl = fetch("https://www.youtube.com/playlist?list=PLLDw9qEkVzfY")          # yt-dlp --flat-playlist -J, cached
    a = analyze(pl, 1, 0, "ZenoAbderrahim/fawzan-youtube-fatwas", "auto", 20, 3, 20, "")

`fetch` keeps the same shape as the farm's playlist.json ({id, title, uploader, fetched, entries: [{id, title,
duration}]}); a deleted or private video has title None. Positions (`start`, `end`) are 1-based and inclusive, as
in fatwa_farm.py; 0 means "from the first" / "to the last".
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

from . import config, hub

HIST_BINS = [(0, 1, "< 1 min"), (1, 3, "1–3 min"), (3, 10, "3–10 min"), (10, 20, "10–20 min"),
             (20, 60, "20–60 min"), (60, 120, "1–2 h"), (120, 10 ** 9, "> 2 h")]


def playlist_id(url: str) -> str:
    """The `list=` id of a playlist URL; for any other URL (a channel, a video) a filesystem-safe slug of it."""
    q = parse_qs(urlparse(url).query)
    if q.get("list"):
        return q["list"][0]
    return re.sub(r"[^A-Za-z0-9_-]+", "_", urlparse(url).path.strip("/") or url)[-60:] or "playlist"


def _cache_path(pid: str) -> Path:
    return config.cache_dir("playlists") / f"{pid}.json"


def fetch(url: str, refresh: bool = False, timeout: int = 900) -> dict:
    """The playlist's entries via `yt-dlp --flat-playlist -J`, cached in ~/.cache/tadqeeq-platform/playlists/<id>.json
    (pass `refresh=True` to fetch again). Raises RuntimeError with yt-dlp's last error line on failure."""
    pid = playlist_id(url)
    cache = _cache_path(pid)
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    p = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "-J", "--no-warnings", url],
                       capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0 or not p.stdout.strip():
        err = [x for x in (p.stderr or "").splitlines() if x.strip()]
        raise RuntimeError(f"yt-dlp could not read {url}: {err[-1] if err else 'no output'}")
    d = json.loads(p.stdout)
    entries = d.get("entries") or []
    if entries and entries[0].get("_type") == "playlist":            # a channel: tabs (videos, shorts...) as playlists
        entries = [e for tab in entries for e in (tab.get("entries") or [])]
    pl = {"id": d.get("id") or pid, "title": d.get("title"), "uploader": d.get("uploader") or d.get("channel"),
          "url": url, "fetched": date.today().isoformat(),
          "entries": [{"id": e["id"], "title": e.get("title") if e.get("title") not in ("[Deleted video]", "[Private video]") else None,
                       "duration": e.get("duration")} for e in entries if e.get("id")]}
    _cache_path(pl["id"]).write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
    if pl["id"] != pid:
        cache.write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
    return pl


def put_cache(pl: dict) -> Path:
    """Store a playlist dict (e.g. the farm's playlist.json) as the cached copy for its id."""
    p = _cache_path(pl["id"])
    p.write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
    return p


def slices_for(duration_s: float, slice_min: float, overlap_s: float) -> int:
    """Passages a video is cut into: slice_lectures.plan when that module exists, else the same arithmetic."""
    sl = config.kaggle_module("slice_lectures", required=False)
    if sl is not None:
        return sl.plan(duration_s, slice_min, overlap_s)
    length = 60.0 * slice_min
    if duration_s <= length or length <= overlap_s:
        return 1
    return max(1, math.ceil((duration_s - overlap_s) / (length - overlap_s) - 1e-9))


def fits(slice_min: float) -> dict | None:
    """slice_lectures.fits(slice_min) (does a passage fit the embedder / reranker / Laya), None if unavailable."""
    sl = config.kaggle_module("slice_lectures", required=False)
    return sl.fits(slice_min) if sl is not None else None


def analyze(pl: dict, start: int = 0, end: int = 0, dataset_repo: str | None = None, mode: str = "auto",
            threshold_min: float = 20, slice_min: float = 3, overlap_s: float = 20, title_strip: str = "",
            done_by_dataset: dict[str, list[str]] | None = None, preview: int = 15) -> dict:
    """What a run over positions start..end would do. Returns a dict:

    counts      in_range, unavailable (deleted/private), already_here (in `dataset_repo`), in_other_datasets,
                new (to download), short, long, long_skipped (fatwa mode), sliced, rows_to_daleel
    durations   total_h / new_h / short_h / long_h, median_min, unknown (no duration)
    histogram   DataFrame: bin, videos (new ones)
    long        DataFrame of the new long videos: position, id, title, minutes, slices
    titles      DataFrame of `preview` new videos: raw title -> cleaned title (fatwa_farm.clean_title)
    new_ids     the ids a run would download, in playlist order (with `durations_s` for estimate.py)
    `done_by_dataset` (video id -> datasets, from hub.all_done_ids()) is fetched when not given.
    """
    entries = pl["entries"]
    n_all = len(entries)
    s = max(1, int(start or 1))
    e = min(n_all, int(end or n_all))
    rng = [(s + i, x) for i, x in enumerate(entries[s - 1:e])]
    if done_by_dataset is None:
        done_by_dataset = hub.all_done_ids()
    clean = config.kaggle_module("fatwa_farm").clean_title
    thr = 60.0 * threshold_min
    c = {"playlist_videos": n_all, "in_range": len(rng), "unavailable": 0, "already_here": 0, "in_other_datasets": 0,
         "new": 0, "short": 0, "long": 0, "long_skipped": 0, "sliced": 0, "passages": 0, "rows_to_daleel": 0}
    new, long_rows, other_names = [], [], set()
    for pos, x in rng:
        if not x.get("title"):
            c["unavailable"] += 1
            continue
        where = done_by_dataset.get(x["id"], [])
        if dataset_repo and dataset_repo in where:
            c["already_here"] += 1
            continue
        if where:
            c["in_other_datasets"] += 1
            other_names |= set(where)
            continue
        new.append((pos, x))
    durs = []
    for pos, x in new:
        d = float(x.get("duration") or 0)
        durs.append(d)
        is_long = d > thr
        if is_long:
            c["long"] += 1
        else:
            c["short"] += 1
        if mode == "fatwa" and is_long:
            c["long_skipped"] += 1
            continue
        if mode == "lecture" or (mode == "auto" and is_long):
            k = slices_for(d, slice_min, overlap_s)
            c["sliced"] += 1
            c["passages"] += k
            c["rows_to_daleel"] += k
            if is_long:
                long_rows.append({"position": pos, "id": x["id"], "title": x["title"], "minutes": round(d / 60, 1),
                                  "slices": k})
        else:
            c["rows_to_daleel"] += 1
    # in fatwa mode the long videos are not downloaded at all
    run_list = [(pos, x) for pos, x in new
                if not (mode == "fatwa" and float(x.get("duration") or 0) > thr)]
    c["new"] = len(run_list)
    if mode == "fatwa":
        long_rows = [{"position": pos, "id": x["id"], "title": x["title"],
                      "minutes": round(float(x.get("duration") or 0) / 60, 1), "slices": 0}
                     for pos, x in new if float(x.get("duration") or 0) > thr]
    all_d = [float(x.get("duration") or 0) for _, x in rng if x.get("title")]
    run_d = [float(x.get("duration") or 0) for _, x in run_list]
    hist = [{"bin": label, "videos": sum(1 for d in run_d if lo * 60 <= d < hi * 60)} for lo, hi, label in HIST_BINS]
    srt = sorted(run_d)
    titles = [{"position": pos, "raw": x["title"], "cleaned": clean(x["title"], title_strip)}
              for pos, x in run_list[:preview]]
    return {
        "playlist": {"id": pl.get("id"), "title": pl.get("title"), "uploader": pl.get("uploader"),
                     "fetched": pl.get("fetched"), "start": s, "end": e},
        "settings": {"dataset": dataset_repo, "mode": mode, "threshold_min": threshold_min, "slice_min": slice_min,
                     "overlap_s": overlap_s, "title_strip": title_strip},
        "counts": c,
        "other_datasets": sorted(other_names),
        "durations": {"in_range_h": round(sum(all_d) / 3600, 2), "new_h": round(sum(run_d) / 3600, 2),
                      "short_h": round(sum(d for d in run_d if d <= thr) / 3600, 2),
                      "long_h": round(sum(d for d in run_d if d > thr) / 3600, 2),
                      "median_min": round(srt[len(srt) // 2] / 60, 1) if srt else 0,
                      "unknown": sum(1 for d in run_d if d <= 0)},
        "histogram": pd.DataFrame(hist),
        "long": pd.DataFrame(long_rows, columns=["position", "id", "title", "minutes", "slices"]),
        "titles": pd.DataFrame(titles, columns=["position", "raw", "cleaned"]),
        "fits": fits(slice_min) if mode != "fatwa" else None,
        "new_ids": [x["id"] for _, x in run_list],
        "durations_s": run_d,
    }
