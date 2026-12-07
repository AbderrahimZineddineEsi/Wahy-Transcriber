"""Inspect a source before a run (a YouTube playlist or an archive.org item / collection / search): what is new,
what is long, how many Daleel rows it makes.

    pl = fetch("https://www.youtube.com/playlist?list=PLLDw9qEkVzfY")          # yt-dlp --flat-playlist -J, cached
    pl = fetch("https://archive.org/details/fawzan-durus-cut")                 # sources.list_archive, cached
    a = analyze(pl, 1, 0, "ZenoAbderrahim/fawzan-youtube-fatwas", "auto", 20, 3, 20, "")

`fetch` keeps the same shape as the farm's playlist.json ({source, id, title, uploader, fetched, entries: [{id,
title, duration}]}); a deleted or private video has title None. An archive.org listing is sources.list_archive's
result (entries also carry item, path, group, bytes, duration_est; plus groups, formats, skipped, errors) with
`source: "archive"`. Positions (`start`, `end`) are 1-based and inclusive, as in fatwa_farm.py, and count in the
listing after the GROUPS filter (as the farm does); 0 means "from the first" / "to the last".

What a dataset already has is matched by video id AND by title key (sources.title_key, the farm's rule): a title
already done from another source (archive.org after YouTube, and back) is skipped too, but only when that title is
unique in the listing ("[1] شرح كتاب التوحيد", "[2] ..." say nothing about which one is done).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

from . import config, hub

HIST_BINS = [(0, 1, "< 1 min"), (1, 3, "1–3 min"), (3, 10, "3–10 min"), (10, 20, "10–20 min"),
             (20, 60, "20–60 min"), (60, 120, "1–2 h"), (120, 10 ** 9, "> 2 h")]


def sources():
    """youtube_fatwas/kaggle/sources.py (kind, list_archive, title_key, KeySet, keep_groups, download_url)."""
    return config.kaggle_module("sources")


def source_kind(url: str) -> str:
    """"archive" for an archive.org URL, else "youtube"."""
    return sources().kind(url)


def playlist_id(url: str) -> str:
    """The `list=` id of a playlist URL; for archive.org the item / collection id (or "archive_search"), as in the run
    ids notebook_main makes; for any other URL (a channel, a video) a filesystem-safe slug of it."""
    if source_kind(url) == "archive":
        return config.kaggle_module("notebook_main").source_label(url)
    q = parse_qs(urlparse(url).query)
    if q.get("list"):
        return q["list"][0]
    return re.sub(r"[^A-Za-z0-9_-]+", "_", urlparse(url).path.strip("/") or url)[-60:] or "playlist"


def _cache_path(pid: str) -> Path:
    return config.cache_dir("playlists") / f"{pid}.json"


def archive_cache_path(url: str, include_video: bool = False) -> Path:
    """~/.cache/tadqeeq-platform/archive/<item>_<hash of the URL and include_video>.json"""
    h = hashlib.sha1(f"{url.strip()}|{bool(include_video)}".encode()).hexdigest()[:10]
    return config.cache_dir("archive") / f"{playlist_id(url)[:60]}_{h}.json"


def fetch(url: str, refresh: bool = False, timeout: int = 900, include_video: bool = False, progress=None,
          session=None) -> dict:
    """The source's entries. YouTube: `yt-dlp --flat-playlist -J`, cached in ~/.cache/tadqeeq-platform/playlists/<id>.json.
    archive.org: sources.list_archive (slow for big items: ~2.5 min for 172 ZIPs; `progress(msg)` gets its steps),
    cached per URL and include_video in ~/.cache/tadqeeq-platform/archive/. `refresh=True` fetches again.
    Raises RuntimeError with yt-dlp's last error line on failure."""
    if source_kind(url) == "archive":
        return fetch_archive(url, refresh, include_video, progress, session)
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
    pl = {"source": "youtube", "id": d.get("id") or pid, "title": d.get("title"),
          "uploader": d.get("uploader") or d.get("channel"),
          "url": url, "fetched": date.today().isoformat(),
          "entries": [{"id": e["id"], "title": e.get("title") if e.get("title") not in ("[Deleted video]", "[Private video]") else None,
                       "duration": e.get("duration")} for e in entries if e.get("id")]}
    _cache_path(pl["id"]).write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
    if pl["id"] != pid:
        cache.write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
    return pl


def fetch_archive(url: str, refresh: bool = False, include_video: bool = False, progress=None, session=None) -> dict:
    """sources.list_archive(url) with `source: "archive"`, `url`, `fetched`, cached (see `fetch`)."""
    cache = archive_cache_path(url, include_video)
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    res = sources().list_archive(url.strip(), include_video=bool(include_video), progress=progress, s=session)
    pl = {**res, "source": "archive", "url": url.strip(), "include_video": bool(include_video), "uploader": None,
          "fetched": date.today().isoformat()}
    cache.write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
    return pl


def is_cached(url: str, include_video: bool = False) -> bool:
    """Whether `fetch` would answer from the cache (archive.org listings only; a YouTube fetch is quick)."""
    return source_kind(url) == "archive" and archive_cache_path(url, include_video).exists()


def archive_groups(pl: dict) -> pd.DataFrame:
    """The groups (ZIPs / folders; items of a collection) of an archive.org listing: group, files, hours, GB."""
    rows: dict[str, dict] = {}
    for e in pl.get("entries") or []:
        g = rows.setdefault(e.get("group") or "", {"group": e.get("group") or "", "files": 0, "s": 0.0, "b": 0})
        g["files"] += 1
        g["s"] += float(e.get("duration") or 0)
        g["b"] += int(e.get("bytes") or 0)
    return pd.DataFrame([{"group": g["group"] or "(top level)", "files": g["files"], "hours": round(g["s"] / 3600, 1),
                          "GB": round(g["b"] / 1e9, 2)} for g in rows.values()],
                        columns=["group", "files", "hours", "GB"])


def group_names(pl: dict | None) -> list[str]:
    """The names GROUPS takes (no empty name: loose top-level files are not a group you can pick)."""
    seen = dict.fromkeys(e.get("group") or "" for e in (pl or {}).get("entries") or [])
    return [g for g in seen if g]


_KEYS: dict = {}


def title_keys(pl: dict, entries: list[dict], title_strip: str = "") -> dict[str, str]:
    """id -> sources.title_key(fatwa_farm.clean_title(title, title_strip)), as the farm computes it (memoized per
    listing and TITLE_STRIP: 10,892 titles take a moment)."""
    memo_key = (pl.get("source"), pl.get("id"), pl.get("url"), pl.get("fetched"), len(pl.get("entries") or []),
                title_strip)
    allk = _KEYS.get(memo_key)
    if allk is None:
        clean = config.kaggle_module("fatwa_farm").clean_title
        tk = sources().title_key
        allk = {e["id"]: tk(clean(e["title"], title_strip)) for e in pl.get("entries") or [] if e.get("title")}
        if len(_KEYS) > 8:
            _KEYS.clear()
        _KEYS[memo_key] = allk
    return {e["id"]: allk.get(e["id"], "") for e in entries if e.get("title")}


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


def compile_title_strip(phrases: list[str] | str | None = None, regex: str = "") -> str:
    """Compile plain strip phrases + optional regex using fatwa_farm.compile_title_strip."""
    return config.kaggle_module("fatwa_farm").compile_title_strip(phrases, regex)


def analyze(pl: dict, start: int = 0, end: int = 0, dataset_repo: str | None = None, mode: str = "auto",
            threshold_min: float = 20, slice_min: float = 3, overlap_s: float = 20, title_strip: str = "",
            done_by_dataset: dict[str, list[str]] | None = None, preview: int = 15, groups: list[str] | None = None,
            done_keys=None, min_min: float = 0, max_min: float = 0,
            title_phrases: list[str] | str | None = None, preview_filter: str = "all") -> dict:
    """What a run over positions start..end would do. Returns a dict:

    source      "youtube" | "archive"
    counts      in_range, unavailable (deleted/private), already_here (in `dataset_repo`, by id), already_by_title
                (in `dataset_repo` under the same title key, e.g. from the other source), in_other_datasets, new (to
                download), short, long, long_skipped (fatwa mode), sliced, rows_to_daleel, shared_titles (titles not
                unique in the listing: matched by id only), estimated (new files whose duration is estimated)
    durations   total_h / new_h / short_h / long_h, median_min, unknown (no duration)
    histogram   DataFrame: bin, videos (new ones)
    long        DataFrame of the new long videos: position, id, title, minutes, slices
    titles      DataFrame of `preview` new videos: raw title -> cleaned title (fatwa_farm.clean_title)
    new_ids     the ids a run would download, in playlist order (with `durations_s` and `sizes_b` for estimate.py)
    archive     archive.org only: kind, items, formats, skipped, errors, groups (chosen + unknown names), GB
    `done_by_dataset` (video id -> datasets, from hub.all_done_ids()) is fetched when not given; so are `done_keys`
    (the dataset's title keys, hub.done_keys) when a dataset is given. `groups` (archive.org) keeps only those
    ZIPs / folders before START/END count positions, as the farm does.
    """
    S = sources()
    archive = pl.get("source") == "archive"
    entries = pl["entries"]
    chosen = [g for g in (groups or []) if str(g).strip()] if archive else []
    if chosen:
        entries = S.keep_groups(entries, chosen)
    n_all = len(entries)
    s = max(1, int(start or 1))
    e = min(n_all, int(end or n_all))
    rng = [(s + i, x) for i, x in enumerate(entries[s - 1:e])]
    if done_by_dataset is None:
        done_by_dataset = hub.all_done_ids()
    if done_keys is None:
        done_keys = hub.done_keys(dataset_repo) if dataset_repo else ()
    keys = done_keys if isinstance(done_keys, S.KeySet) else S.KeySet(done_keys)
    eff_strip = compile_title_strip(title_phrases, title_strip) if title_phrases else (title_strip or "")
    key_of = title_keys(pl, entries, eff_strip)
    shared = {k for k, n in Counter(key_of.values()).items() if n > 1}
    clean = config.kaggle_module("fatwa_farm").clean_title
    thr = 60.0 * threshold_min
    min_s = 60.0 * max(0.0, float(min_min or 0))
    max_s = 60.0 * max(0.0, float(max_min or 0))
    c = {"playlist_videos": n_all, "in_range": len(rng), "unavailable": 0, "already_here": 0, "already_by_title": 0,
         "in_other_datasets": 0, "filtered_short": 0, "filtered_long": 0, "filtered_duration": 0,
         "new": 0, "short": 0, "long": 0, "long_skipped": 0, "sliced": 0, "passages": 0,
         "rows_to_daleel": 0, "shared_titles": 0, "estimated": 0,
         "titles_total": 0, "titles_changed": 0, "titles_matched": 0, "titles_shown": 0}
    new, long_rows, other_names = [], [], set()
    for pos, x in rng:
        if not x.get("title"):
            c["unavailable"] += 1
            continue
        k = key_of.get(x["id"], "")
        c["shared_titles"] += k in shared
        where = done_by_dataset.get(x["id"], [])
        if dataset_repo and dataset_repo in where:
            c["already_here"] += 1
            continue
        if k not in shared and k in keys:
            c["already_by_title"] += 1
            continue
        if where:
            c["in_other_datasets"] += 1
            other_names |= set(where)
            continue
        d = float(x.get("duration") or 0)
        if min_s > 0 and d < min_s:
            c["filtered_short"] += 1
            continue
        if max_s > 0 and d > max_s:
            c["filtered_long"] += 1
            continue
        new.append((pos, x))
    c["filtered_duration"] = c["filtered_short"] + c["filtered_long"]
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
    c["estimated"] = sum(1 for _, x in run_list if x.get("duration_est"))
    if mode == "fatwa":
        long_rows = [{"position": pos, "id": x["id"], "title": x["title"],
                      "minutes": round(float(x.get("duration") or 0) / 60, 1), "slices": 0}
                     for pos, x in new if float(x.get("duration") or 0) > thr]
    all_d = [float(x.get("duration") or 0) for _, x in rng if x.get("title")]
    run_d = [float(x.get("duration") or 0) for _, x in run_list]
    run_b = [int(x.get("bytes") or 0) for _, x in run_list]
    hist = [{"bin": label, "videos": sum(1 for d in run_d if lo * 60 <= d < hi * 60)} for lo, hi, label in HIST_BINS]
    srt = sorted(run_d)
    all_titles = [{"position": pos, "min": round(float(x.get("duration") or 0) / 60, 2),
                   "raw": x["title"], "cleaned": clean(x["title"], eff_strip)}
                  for pos, x in run_list]
    c["titles_total"] = len(all_titles)
    c["titles_changed"] = sum(1 for r in all_titles if r["cleaned"] != r["raw"])
    pf = (preview_filter or "all").lower()
    if pf == "changed":
        shown_titles = [r for r in all_titles if r["cleaned"] != r["raw"]]
    elif pf == "unchanged":
        shown_titles = [r for r in all_titles if r["cleaned"] == r["raw"]]
    else:
        shown_titles = all_titles
    c["titles_matched"] = len(shown_titles)
    titles = shown_titles[:preview] if (preview and preview > 0) else shown_titles
    c["titles_shown"] = len(titles)
    arch = None
    if archive:
        names = set(group_names(pl))
        arch = {"kind": pl.get("kind"), "items": pl.get("items"), "formats": pl.get("formats") or {},
                "skipped": pl.get("skipped") or {}, "errors": pl.get("errors") or [], "groups": len(names),
                "chosen": chosen, "unknown_groups": [g for g in chosen if g not in names],
                "new_gb": round(sum(run_b) / 1e9, 2), "include_video": bool(pl.get("include_video"))}
    return {
        "source": "archive" if archive else "youtube",
        "playlist": {"id": pl.get("id"), "title": pl.get("title"), "uploader": pl.get("uploader"),
                     "fetched": pl.get("fetched"), "start": s, "end": e, "source": "archive" if archive else "youtube"},
        "settings": {"dataset": dataset_repo, "mode": mode, "threshold_min": threshold_min, "slice_min": slice_min,
                     "overlap_s": overlap_s, "title_strip": title_strip, "title_phrases": title_phrases or [],
                     "min_min": float(min_min or 0), "max_min": float(max_min or 0), "groups": chosen},
        "counts": c,
        "other_datasets": sorted(other_names),
        "durations": {"in_range_h": round(sum(all_d) / 3600, 2), "new_h": round(sum(run_d) / 3600, 2),
                      "short_h": round(sum(d for d in run_d if d <= thr) / 3600, 2),
                      "long_h": round(sum(d for d in run_d if d > thr) / 3600, 2),
                      "median_min": round(srt[len(srt) // 2] / 60, 1) if srt else 0,
                      "unknown": sum(1 for d in run_d if d <= 0)},
        "histogram": pd.DataFrame(hist),
        "long": pd.DataFrame(long_rows, columns=["position", "id", "title", "minutes", "slices"]),
        "titles": pd.DataFrame(titles, columns=["position", "min", "raw", "cleaned"]),
        "fits": fits(slice_min) if mode != "fatwa" else None,
        "new_ids": [x["id"] for _, x in run_list],
        "durations_s": run_d,
        "sizes_b": run_b,
        "archive": arch,
    }
