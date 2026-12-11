"""Fatwa Farm platform: the web UI (Gradio Blocks). Run with `youtube_fatwas/platform/run.sh` (127.0.0.1:7870).

Every tab only calls the core (config, hub, playlist, estimate, kaggle_run, daleel, review); this module turns their
results into tables, Markdown and HTML, and their errors into readable messages (`friendly`). Handlers are plain
module-level functions so tests can call them directly (tests/test_app.py).

Secrets: the HF token is only ever passed to `config.save` (settings file, mode 600); nothing here prints it.
"""
from __future__ import annotations

import functools
import html
import inspect
import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime, timezone

import gradio as gr
import pandas as pd

from . import config, daleel, hub, kaggle_run, playlist, review
from . import estimate as estimate_mod

NEW_DATASET = "__new__"
ALL_DATASETS = "__all__"
ANY = "Any"
SLICE_CHOICES = ["2", "3", "4", "5"]
PREVIEW_CHOICES = ["15", "50", "100", "250", "All"]
PREVIEW_FILTERS = ["All", "Changed only", "Unchanged only"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
FORM_KEYS = ["url", "dataset", "new_name", "new_scholar", "start", "end", "mode", "threshold_min", "slice_min",
             "overlap_s", "title_strip", "limit", "budget_h", "download_workers", "asr_per_gpu", "consumers", "live",
             "groups", "include_video", "min_min", "max_min", "title_phrases", "preview_n", "preview_filter"]
_FORM_DEFAULTS = {"min_min": 0, "max_min": 0, "title_phrases": "", "preview_n": "15", "preview_filter": "All"}
YOUTUBE_RE = re.compile(r"https?://(www\.|m\.)?(youtube\.com|youtu\.be)/")
ARCHIVE_LABEL = "Listen on archive.org"


# ---- errors -------------------------------------------------------------------------------------------------------
def _redact(text: str) -> str:
    return kaggle_run._redact(str(text))


def explain(e: Exception) -> str:
    """A readable one-paragraph message for an exception (never a traceback, never a token)."""
    msg = _redact(str(e)).strip() or type(e).__name__
    low = msg.lower()
    hint = ""
    if any(x in low for x in ("401", "403", "unauthorized", "forbidden", "invalid user token", "write access")):
        hint = ("Hugging Face refused the request. Writing (create, delete, exclude, visibility) needs a WRITE "
                "token: paste one in the Settings tab.")
    elif any(x in low for x in ("connection", "name resolution", "timed out", "max retries", "offline")):
        hint = "No connection to the server. Check the internet and try again."
    elif isinstance(e, FileNotFoundError):
        hint = "A file the platform needs is missing."
    elif isinstance(e, re.error):
        hint = "The title regex is not valid."
    if len(msg) > 600:
        msg = msg[:600] + "…"
    return f"{msg}\n\n{hint}".strip() if hint else msg


def _log(what: str, e: Exception) -> None:
    print(f"[fatwa-platform] {what}: {type(e).__name__}: {_redact(str(e))[:300]}", file=sys.stderr, flush=True)


def friendly(what: str):
    """Turn any exception of a handler into a gr.Error with a readable message (works for generators too)."""
    def deco(fn):
        if inspect.isgeneratorfunction(fn):
            @functools.wraps(fn)
            def gen(*a, **k):
                try:
                    yield from fn(*a, **k)
                except gr.Error:
                    raise
                except Exception as e:  # noqa: BLE001
                    _log(what, e)
                    raise gr.Error(f"{what} failed: {explain(e)}", duration=None) from None
            return gen

        @functools.wraps(fn)
        def wrap(*a, **k):
            try:
                return fn(*a, **k)
            except gr.Error:
                raise
            except Exception as e:  # noqa: BLE001
                _log(what, e)
                raise gr.Error(f"{what} failed: {explain(e)}", duration=None) from None
        return wrap
    return deco


# ---- small cache for network reads ----------------------------------------------------------------------------------
_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()


def cached(key, ttl: float, fn, refresh: bool = False):
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit and not refresh and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), val)
    return val


def forget(*prefixes) -> None:
    with _CACHE_LOCK:
        for k in list(_CACHE):
            kk = k if isinstance(k, tuple) else (k,)
            if not prefixes or kk[0] in prefixes:
                _CACHE.pop(k, None)


def repos(refresh: bool = False) -> pd.DataFrame:
    return cached("repos", 300, hub.list_datasets, refresh)


def repo_list(refresh: bool = False) -> list[str]:
    return list(repos(refresh)["repo"])


def info(repo: str, refresh: bool = False) -> dict:
    return cached(("info", repo), 300, lambda: hub.dataset_info(repo), refresh)


def done_map(refresh: bool = False) -> dict:
    return cached("done", 600, lambda: hub.all_done_ids(refresh=refresh), refresh)


def done_keys(repo: str | None, refresh: bool = False):
    """The dataset's title keys as a sources.KeySet (empty without a dataset or for a new one)."""
    ks = playlist.sources().KeySet
    if not repo or repo not in repo_list():
        return ks()
    return cached(("keys", repo), 600, lambda: ks(hub.done_keys(repo, refresh=refresh)), refresh)


def kaggle_quota(refresh: bool = False):
    return cached("kquota", 300, kaggle_run.kaggle_quota, refresh)


def quota_info() -> dict:
    """The platform's quota (from its run history) with Kaggle's real numbers when the CLI gives them."""
    q = dict(estimate_mod.quota())
    k = None
    try:
        k = kaggle_quota()
    except Exception:  # noqa: BLE001
        k = None
    if k:
        q.update({"used_h": k["used_h"], "left_h": k["left_h"], "weekly_gpu_h": k["total_h"],
                  "refresh_at": k["refresh_at"], "source": "Kaggle"})
    else:
        q["source"] = "platform run history (Kaggle CLI did not answer)"
    return q


# ---- formatting helpers ----------------------------------------------------------------------------------------------
def esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def short_name(repo: str) -> str:
    owner, _, name = repo.partition("/")
    return name if owner == config.get("hf_user") else repo


def dataset_choices(refresh: bool = False, with_new: bool = False, with_all: bool = False) -> list:
    out = [(short_name(r), r) for r in repo_list(refresh)]
    if with_new:
        out.append(("➕ new dataset…", NEW_DATASET))
    if with_all:
        out.insert(0, ("All datasets", ALL_DATASETS))
    return out


def mmss(s) -> str:
    s = int(float(s or 0))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def is_archive(url) -> bool:
    return "archive.org/" in str(url or "")


def link_label(url, youtube: str = "▶ watch") -> str:
    """What a link to a recording says: "Listen on archive.org" for archive.org, else `youtube`."""
    return ARCHIVE_LABEL if is_archive(url) else youtube


def watch_url(video_id: str, start_s=0) -> str:
    t = int(float(start_s or 0))
    return f"https://www.youtube.com/watch?v={video_id}" + (f"&t={t}s" if t else "")


def audio_html(audio_url: str, start_s=0, end_s=None) -> str:
    """An HTML5 player for an archive.org recording, starting at start_s (media fragment `#t=`)."""
    if not re.match(r"https://([\w-]+\.)*archive\.org/", str(audio_url or "")):
        return "<div class='ff-empty'>No playable archive.org address for this recording.</div>"
    t = int(float(start_s or 0))
    frag = f"#t={t}" + (f",{int(float(end_s))}" if end_s and 0 < float(end_s) < 1e9 and float(end_s) > t else "")
    base = audio_url.split("#", 1)[0]
    return (f"<div class='ff-audio'><audio controls preload='metadata' src='{esc(base + frag)}'></audio>"
            f"<p class='ff-dim'>archive.org audio from {mmss(t)} · "
            f"<a href='{esc(base)}#t={t}' target='_blank' rel='noopener'>{ARCHIVE_LABEL} ↗</a></p></div>")


def player_html(video_id: str | None, start_s=0, end_s=None, audio_url: str | None = None) -> str:
    """The YouTube player (youtube-nocookie iframe), or for an archive.org recording (`audio_url`) an <audio>."""
    if audio_url:
        return audio_html(audio_url, start_s, end_s)
    if not video_id or not re.fullmatch(r"[\w-]{6,20}", str(video_id)):
        return "<div class='ff-empty'>Pick a fatwa to watch it here.</div>"
    q = f"start={int(float(start_s or 0))}"
    if end_s and float(end_s) < 1e9:
        q += f"&end={int(float(end_s))}"
    return (f"<div class='ff-player'><iframe src='https://www.youtube-nocookie.com/embed/{video_id}?{q}&rel=0' "
            "title='YouTube player' allow='autoplay; encrypted-media; picture-in-picture' allowfullscreen "
            "referrerpolicy='strict-origin-when-cross-origin'></iframe></div>")


def note(text: str, kind: str = "info") -> str:
    """A coloured note box (kind: info | ok | warn | bad)."""
    return f"<div class='ff-note ff-{kind}'>{text}</div>"


def _num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float(default)


def _int(x, default=0) -> int:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return int(default)


# ======================================================================================================================
# 1. Datasets
# ======================================================================================================================
@friendly("Loading the datasets")
def datasets_overview(refresh: bool = False) -> pd.DataFrame:
    """One row per tagged dataset (name, scholar, mode, rows, runs, playlists, last update, visibility, size)."""
    df = repos(refresh)
    rows = []
    for r in df.itertuples(index=False):
        i = info(r.repo, refresh)
        m = i["meta"]
        pls = {x.get("playlist_id") or x.get("playlist") for x in m["runs"]} - {None, ""}
        rows.append({"dataset": r.repo, "scholar": m.get("scholar", ""), "mode": m.get("mode"),
                     "videos done": i["counts"]["fatwas"], "runs": i["counts"]["runs"], "playlists": len(pls),
                     "last update": r.last_modified.replace("T", " ")[:16],
                     "visibility": "private" if i["private"] else "public", "size MB": i["size_mb"]})
    return pd.DataFrame(rows, columns=["dataset", "scholar", "mode", "videos done", "runs", "playlists", "last update",
                                       "visibility", "size MB"])


@friendly("Opening the dataset")
def dataset_detail(repo: str | None, refresh: bool = False):
    """-> (summary markdown, runs table, run dropdown update, visibility value)."""
    if not repo:
        return "Pick a dataset.", pd.DataFrame(), gr.update(choices=[], value=None), None
    i = info(repo, refresh)
    m = i["meta"]
    lec = m["lecture"]
    md = (f"### [{esc(repo)}]({i['url']})\n"
          f"**Scholar (Daleel source):** {esc(m.get('scholar'))} · **Default mode:** {m.get('mode')} · "
          f"**Lecture defaults:** longer than {lec['threshold_min']} min, slices of {lec['slice_min']} min, "
          f"{lec['overlap_s']} s overlap · **Format:** {m.get('format')} · "
          f"**{'Private' if i['private'] else 'Public'}** · {i['size_mb']} MB, {i['counts']['files']} files")
    if i["counts"]["live"]:
        md += f"\n\nRuns with live progress: {', '.join(i['counts']['live'])}"
    if i["counts"]["orphan_run_folders"]:
        md += (f"\n\n⚠ Run folders without an entry in dataset.json: {', '.join(i['counts']['orphan_run_folders'])} "
               "(an interrupted publish? Daleel still loads them).")
    runs = i["runs"]
    ids = list(runs["run_id"]) if len(runs) else []
    ids += [x for x in i["counts"]["orphan_run_folders"] if x not in ids]
    return md, runs, gr.update(choices=ids, value=ids[-1] if ids else None), "private" if i["private"] else "public"


def _samples_html(repo: str, run_id: str, n: int = 8) -> str:
    p = review.fatwas(repo, run_id, 1, {"has_findings": True}, page_size=n)
    if not len(p["table"]):
        p = review.fatwas(repo, run_id, 1, {}, page_size=n)
    items = []
    for r in p["table"].itertuples(index=False):
        badges = (f"<span class='ff-badge v-CORRECT'>{r.correct} correct</span>" if r.correct else "") + \
                 (f"<span class='ff-badge v-FALSE'>{r.false} false</span>" if r.false else "")
        items.append(f"<li><span class='ff-rtl' dir='rtl'>{esc(r.title)}</span> "
                     f"<span class='ff-dim'>{r.minutes} min · {r.findings} quotes</span> {badges} "
                     f"<a href='{esc(r.link)}' target='_blank' rel='noopener'>{link_label(r.link)}</a></li>")
    return f"<p><b>Sample {p['unit']}s</b> (with quotes first; open the Review tab for all {p['total']})</p><ul class='ff-list'>{''.join(items)}</ul>"


@friendly("Reading the run's quality numbers")
def run_quality(repo: str | None, run_id: str | None, refresh: bool = False):
    """Generator -> (status/summary markdown, findings-by-type table, samples HTML)."""
    if not repo or not run_id:
        yield "Pick a dataset and one of its runs.", pd.DataFrame(), ""
        return
    yield ("⏳ Downloading the run's files (first time only, 10–60 MB; cached afterwards)…",
           gr.update(), "")
    s = hub.run_stats(repo, run_id, refresh)
    wps = s["words_per_s"]
    mism = s["mismatch_flags"]
    md = (f"**{s['fatwas']} videos**, {s['audio_min']} audio minutes · "
          f"**{s['with_finding']} with a Quran/hadith quote** ({s['with_finding_pct']} %) · "
          f"Daleel rows: {s['daleel_rows'] if s['daleel_rows'] is not None else '—'}"
          + (f" (passages: {s['passages']})" if s["passages"] else "") +
          f" · Title/answer mismatch flags: **{mism if mism is not None else '—'}** · "
          f"Words per second p5 / median: {wps['p5']} / {wps['median']} · very sparse (< 1 word/s): {s['sparse_lt_1wps']}")
    if s.get("wall_min"):
        md += f" · Wall time {s['wall_min']} min"
    if s.get("youtube_blocked"):
        md += f"\n\n⚠ YouTube blocked this run's machine; {s.get('left_for_next_run') or '?'} videos left for the next run."
    yield md, s["findings_table"], _samples_html(repo, run_id)


@friendly("Creating the dataset")
def create_dataset(name, scholar, mode, threshold_min, slice_min, overlap_s, private):
    """-> (message, overview table, dataset dropdown update)."""
    name = (name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{1,95}", name):
        raise gr.Error("Name: letters, digits, - _ . only (e.g. albani-lectures).")
    if not (scholar or "").strip():
        raise gr.Error("Give the scholar's name: Daleel shows it as the source of every row.")
    r = hub.create_dataset(name, scholar, mode or "auto",
                           {"threshold_min": _num(threshold_min, 20), "slice_min": _num(slice_min, 3),
                            "overlap_s": _num(overlap_s, 20)}, bool(private))
    forget("repos", "info", "done")
    gr.Info(f"Created {r['repo']}")
    return (note(f"✅ Created <a href='{esc(r['url'])}' target='_blank'>{esc(r['repo'])}</a> "
                 f"({'private' if private else 'public'}). Use it in the New run tab.", "ok"),
            datasets_overview(True), gr.update(choices=dataset_choices(), value=r["repo"]))


@friendly("Changing the visibility")
def set_visibility(repo, visibility, confirm_public):
    if not repo:
        raise gr.Error("Pick a dataset first.")
    private = visibility == "private"
    if not private and not confirm_public:
        raise gr.Error("Tick “Yes, make it public” first: everyone on the internet will be able to download it.")
    hub.set_private(repo, private)
    forget("repos", "info")
    return note(f"✅ {esc(repo)} is now <b>{'private' if private else 'public'}</b>.", "ok"), datasets_overview(True)


@friendly("Deleting the run")
def delete_run(repo, run_id, typed):
    """-> (message, runs table, run dropdown update, overview table). Needs the run id typed exactly."""
    if not repo or not run_id:
        raise gr.Error("Pick a dataset and a run first.")
    if (typed or "").strip() != run_id:
        raise gr.Error(f"To delete, type the run id exactly: {run_id}")
    r = hub.delete_run(repo, run_id)
    forget("repos", "info", "done")
    md, runs, dd, _ = dataset_detail(repo, True)
    return (note(f"🗑 Deleted run <b>{esc(run_id)}</b> from {esc(repo)} ({r['runs_left']} runs left). "
                 "The Hub's history still has it; Daleel drops it at its next sync.", "warn"),
            runs, dd, datasets_overview(True))


# ======================================================================================================================
# 2. New run
# ======================================================================================================================
def form(*vals) -> dict:
    d = dict(_FORM_DEFAULTS)
    d.update(dict(zip(FORM_KEYS, vals)))
    return d


def _parse_phrases(raw) -> list[str]:
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [line.strip() for line in str(raw or "").splitlines() if line.strip()]


def _parse_preview_n(val) -> int:
    s = str(val or "15").strip().lower()
    if s in ("all", "0", ""):
        return 0
    return max(1, _int(s, 15))


def _parse_preview_filter(val) -> str:
    s = str(val or "All").strip().lower()
    if "unchanged" in s:
        return "unchanged"
    if "changed" in s:
        return "changed"
    return "all"


def _repo_of(f: dict) -> str | None:
    if f["dataset"] == NEW_DATASET:
        n = (f.get("new_name") or "").strip()
        return hub.repo_id(n) if n else None
    return f["dataset"] or None


def form_settings(*vals) -> dict:
    """The notebook's settings (SPEC section 3) from the New run form."""
    f = form(*vals)
    url = (f["url"] or "").strip()
    if not url:
        raise gr.Error("Paste a playlist, channel or archive.org URL first.")
    archive = playlist.source_kind(url) == "archive"
    if f["dataset"] == NEW_DATASET:
        name = (f["new_name"] or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][\w.-]{1,95}", name):
            raise gr.Error("New dataset name: letters, digits, - _ . only (e.g. albani-lectures).")
        if not (f["new_scholar"] or "").strip():
            raise gr.Error("Give the scholar's name for the new dataset.")
        dataset, scholar = name, f["new_scholar"].strip()
    elif f["dataset"]:
        dataset = short_name(f["dataset"])
        try:
            scholar = info(f["dataset"])["meta"].get("scholar", "")
        except Exception:  # noqa: BLE001
            scholar = ""
    else:
        raise gr.Error("Choose a dataset (or “new dataset”).")
    min_min = _num(f.get("min_min"), 0)
    max_min = _num(f.get("max_min"), 0)
    if min_min < 0 or max_min < 0:
        raise gr.Error("Duration filter values must be ≥ 0.")
    if min_min > 0 and max_min > 0 and min_min > max_min:
        raise gr.Error("Min duration cannot be greater than max duration.")
    phrases = _parse_phrases(f.get("title_phrases"))
    strip = f["title_strip"] or ""
    if strip:
        try:
            re.compile(strip)
        except re.error as e:
            raise gr.Error(f"The title regex is not valid: {e}") from None
    groups = [str(g) for g in (f.get("groups") or []) if str(g).strip()] if archive else []
    return {"ACTION": "farm", "SOURCE_URL": url, "INCLUDE_VIDEO": bool(f.get("include_video")) and archive,
            "GROUPS": groups, "START": _int(f["start"]), "END": _int(f["end"]),
            "MIN_MINUTES": min_min, "MAX_MINUTES": max_min,
            "DATASET": dataset, "SCHOLAR": scholar, "MODE": f["mode"] or "auto",
            "THRESHOLD_MIN": _num(f["threshold_min"], 20), "SLICE_MIN": _num(f["slice_min"], 3),
            "OVERLAP_S": _num(f["overlap_s"], 20), "TITLE_STRIP_PHRASES": phrases, "TITLE_STRIP": strip,
            "LIMIT": _int(f["limit"]), "BUDGET_H": _num(f["budget_h"], 10),
            "DOWNLOAD_WORKERS": _int(f["download_workers"], 8), "ASR_PER_GPU": _int(f["asr_per_gpu"], 2),
            "CONSUMERS_PER_SERVER": _int(f["consumers"], 2), "LIVE": bool(f["live"])}


EMPTY_GROUPS = pd.DataFrame(columns=["group", "files", "hours", "GB"])


def _archive_outputs(pl: dict | None, groups=None) -> tuple:
    """(archive box, GROUPS dropdown, groups table) updates for a fetched source."""
    if not pl or pl.get("source") != "archive":
        return gr.update(visible=False), gr.update(choices=[], value=[]), EMPTY_GROUPS
    names = playlist.group_names(pl)
    keep = [g for g in (groups or []) if g in names]
    return (gr.update(visible=True, label=f"archive.org: {len(names)} groups (ZIPs / folders), pick some or none = all"),
            gr.update(choices=names, value=keep, interactive=len(names) > 1), playlist.archive_groups(pl))


@friendly("Fetching the list")
def fetch_playlist(url, refresh=False, include_video=False, groups=None):
    """Generator -> (header markdown, playlist state, archive box, GROUPS dropdown, groups table).
    An archive.org listing that is not cached yet runs in a thread; the header shows its progress every second."""
    url = (url or "").strip()
    if not url:
        raise gr.Error("Paste a playlist, channel or archive.org URL first.")
    archive = playlist.source_kind(url) == "archive"
    if not archive and not YOUTUBE_RE.match(url):
        raise gr.Error("That does not look like a YouTube or archive.org URL.")
    keep = (gr.update(), gr.update(), gr.update())
    if not archive:
        yield ("⏳ Fetching the video list with yt-dlp" + (" (fresh)" if refresh else " (a cached copy is reused)") +
               " — a few seconds for small playlists, up to a few minutes for big channels…", None, *keep)
        pl = playlist.fetch(url, refresh=bool(refresh))
        yield (playlist_header(pl), pl, *_archive_outputs(pl))
        return
    include_video = bool(include_video)
    if playlist.is_cached(url, include_video) and not refresh:
        pl = playlist.fetch(url, include_video=include_video)
        yield (playlist_header(pl), pl, *_archive_outputs(pl, groups))
        return
    msgs: queue.Queue = queue.Queue()
    box: dict = {}

    def work():
        try:
            box["pl"] = playlist.fetch(url, refresh=True, include_video=include_video, progress=msgs.put)
        except Exception as e:  # noqa: BLE001  re-raised below, in the handler
            box["err"] = e
    t = threading.Thread(target=work, daemon=True, name="archive-listing")
    t0 = time.time()
    t.start()
    step = "reading the item's file list"
    while t.is_alive():
        t.join(timeout=1.0)
        while not msgs.empty():
            step = str(msgs.get())
        if t.is_alive():
            yield (f"⏳ **Listing archive.org** — {time.time() - t0:.0f} s — {esc(step)}. Every ZIP's directory is "
                   "read (1–2 small requests each) and one file per group is probed for its bitrate: about 2–3 min "
                   "for a big item (172 ZIPs). The list is cached afterwards.", None, *keep)
    if "err" in box:
        raise box["err"]
    pl = box["pl"]
    yield (playlist_header(pl) + f" · listed in {time.time() - t0:.0f} s", pl, *_archive_outputs(pl, groups))


def playlist_header(pl: dict | None) -> str:
    if not pl:
        return "Paste a URL and press **Fetch**."
    e = pl["entries"]
    if pl.get("source") == "archive":
        return archive_header(pl)
    gone = sum(1 for x in e if not x.get("title"))
    hours = sum(float(x.get("duration") or 0) for x in e if x.get("title")) / 3600
    return (f"### <span dir='rtl'>{esc(pl.get('title'))}</span>\n"
            f"**Channel:** <bdi>{esc(pl.get('uploader') or '—')}</bdi> · **{len(e):,} videos** "
            f"({gone} deleted/private) · **{hours:,.1f} hours** in total · list fetched {pl.get('fetched')} "
            f"(tick *Fetch again* to refresh it)")


SKIP_WORDS = {"video_twin": "video twins (have an audio copy)", "derivative": "archive.org derivatives",
              "duplicate": "duplicates (same title)", "video_only": "video only (INCLUDE_VIDEO is off)",
              "not_media": "not audio/video"}


def archive_header(pl: dict) -> str:
    e = pl["entries"]
    hours = sum(float(x.get("duration") or 0) for x in e) / 3600
    est = sum(1 for x in e if x.get("duration_est"))
    gb = sum(int(x.get("bytes") or 0) for x in e) / 1e9
    kind = {"item": "item", "collection": "collection", "search": "search"}.get(pl.get("kind"), "listing")
    fmts = ", ".join(f"{k} {v:,}" for k, v in sorted((pl.get("formats") or {}).items(), key=lambda x: -x[1])) or "—"
    sk = ", ".join(f"{v:,} {SKIP_WORDS.get(k, k)}" for k, v in (pl.get("skipped") or {}).items() if v) or "nothing"
    out = (f"### <span dir='rtl'>{esc(pl.get('title'))}</span>\n"
           f"**archive.org {kind}** `{esc(pl.get('id'))}`"
           + (f" · {pl.get('items'):,} items" if kind != "item" else "")
           + f" · **{len(e):,} files** in {len(playlist.group_names(pl)) or 1} group(s) · **{hours:,.1f} hours**"
           + (f" (*estimated* from file sizes for {est:,} files: one bitrate probed per group)" if est else "")
           + f" · {gb:,.2f} GB · formats: {fmts}\n\n"
           f"Skipped while listing: {sk}. Listed {pl.get('fetched')}"
           + (" with video files allowed" if pl.get("include_video") else "")
           + " (tick *Fetch again* to list it again).")
    if pl.get("errors"):
        out += (f"\n\n⚠ {len(pl['errors'])} part(s) could not be read (left out): "
                + "; ".join(esc(x) for x in pl["errors"][:3]))
    return out


def _fits_html(a: dict, mode: str, slice_min: float) -> str:
    if mode == "fatwa":
        return note("Mode <b>fatwa</b>: one Daleel row per video; videos longer than the threshold are skipped "
                    f"({a['counts']['long_skipped']} in this range).", "info")
    fit = a.get("fits")
    if not fit:
        return note("Slice fit unknown (youtube_fatwas/kaggle/slice_lectures.py not found).", "warn")
    sl = config.kaggle_module("slice_lectures", required=False)
    lim = getattr(sl, "LIMITS", {"embed_tokens": 1024, "rerank_tokens": 2048, "laya_chars": 3000})
    rows, worst = [], "ok"
    order = {"ok": 0, "warn": 1, "bad": 2}
    for key, label, limit, unit, est_k in (("embed", "Embedder (search)", lim["embed_tokens"], "tokens", "est_tokens"),
                                           ("rerank", "Reranker", lim["rerank_tokens"], "tokens", "est_tokens"),
                                           ("laya", "Laya judge", lim["laya_chars"], "characters", "est_chars")):
        avg_ok = fit.get(key, True)
        p90_ok = fit.get(f"{key}_p90", avg_ok)
        est, est90 = fit.get(est_k), fit.get(f"{est_k}_p90")
        if not avg_ok:
            kind, word = "bad", "❌ too long on average"
        elif not p90_ok:
            kind, word = "warn", "⚠ fits on average; some passages (dense speakers) will be truncated"
        else:
            kind, word = "ok", "✅ fits, even for dense speakers" if est90 is not None else "✅ fits"
        worst = max(worst, kind, key=order.get)
        extra = f", dense speaker ≈ {est90:,}" if est90 is not None else ""
        est_s = f"≈ {est:,}" if est is not None else "?"
        rows.append(f"<tr class='ff-{kind}'><td>{label}</td><td>≤ {limit:,} {unit}</td>"
                    f"<td>{est_s}{extra}</td><td>{word}</td></tr>")
    head = {"ok": note(f"Slices of {slice_min:g} min fit every model.", "ok"),
            "warn": note(f"Slices of {slice_min:g} min fit on average, but passages of fast speakers will be cut "
                         "short by a model. A shorter SLICE_MIN is safer.", "warn"),
            "bad": note(f"<b>Slices of {slice_min:g} min are too long</b>: the text of a passage does not fit a model "
                        "below, so part of every passage is ignored. Choose a shorter SLICE_MIN.", "bad")}[worst]
    return (head + "<table class='ff-table'><tr><th>Model</th><th>Limit</th><th>Estimated per passage</th>"
            "<th>Result</th></tr>" + "".join(rows) + "</table>")


def _counts_html(a: dict, repo: str | None, mode: str) -> str:
    c = a["counts"]
    p = a["playlist"]
    d = a["durations"]
    st = a.get("settings") or {}
    min_min, max_min = float(st.get("min_min") or 0), float(st.get("max_min") or 0)
    archive = a.get("source") == "archive"
    unit = "files" if archive else "videos"
    other_src = "YouTube" if archive else "archive.org"
    cells = [
        ("New (to download)", f"{c['new']:,}", f"{d['new_h']:,} h of audio"
         + (" (estimated)" if c.get("estimated") else "")
         + (f", {a['archive']['new_gb']:,} GB" if archive else ""), True),
        ("Rows for Daleel", f"{c['rows_to_daleel']:,}",
         f"{c['short']:,} whole + {c['passages']:,} passages" if mode != "fatwa" else f"one per {unit[:-1]}", False),
        ("In range", f"{c['in_range']:,}", f"positions {p['start']}–{p['end']}", False),
    ]
    if min_min > 0 or max_min > 0:
        parts = []
        if min_min > 0:
            parts.append(f"< {min_min:g}m: {c.get('filtered_short', 0):,}")
        if max_min > 0:
            parts.append(f"> {max_min:g}m: {c.get('filtered_long', 0):,}")
        cells.append(("Filtered (duration)", f"{c.get('filtered_duration', 0):,}", " · ".join(parts), False))
    cells += [
        ("Already in this dataset", f"{c['already_here']:,}", "same id: skipped", False),
        (f"Same title (e.g. {other_src})", f"{c.get('already_by_title', 0):,}", "same title, e.g. from " + other_src, False),
        ("In other datasets", f"{c['in_other_datasets']:,}", "skipped", False),
    ]
    if not archive and c["unavailable"]:
        cells.append(("Deleted / private", f"{c['unavailable']:,}", "skipped", False))
    tiles = "".join(
        f"<div class='ff-tile{' ff-tile-primary' if hi else ''}'>"
        f"<div class='ff-tile-l'>{esc(l)}</div>"
        f"<div class='ff-tile-n'>{n}</div>"
        f"<div class='ff-dim'>{esc(s)}</div></div>"
        for l, n, s, hi in cells)
    out = f"<div class='ff-tiles'>{tiles}</div>"
    if min_min > 0 or max_min > 0:
        rng_txt = (f"{min_min:g}–{max_min:g} min" if (min_min > 0 and max_min > 0)
                   else (f"≥ {min_min:g} min" if min_min > 0 else f"≤ {max_min:g} min"))
        out += note(f"Duration filter active: <b>{rng_txt}</b> — kept <b>{c['new']:,}</b> {unit}, "
                    f"filtered out <b>{c.get('filtered_duration', 0):,}</b>.", "info")
    if archive:
        ar = a["archive"]
        chosen = ar.get("chosen") or []
        out += note((f"GROUPS: <b>{len(chosen)}</b> of {ar['groups']} chosen — positions count inside them."
                     if chosen else f"GROUPS: all {ar['groups'] or 1} group(s).")
                    + (f" ⚠ not in this listing: {esc(', '.join(ar['unknown_groups']))}" if ar.get("unknown_groups") else ""),
                    "warn" if ar.get("unknown_groups") else "info")
        if c.get("estimated"):
            out += note(f"Durations of {c['estimated']:,} new files are <b>estimated</b> from their size (one bitrate "
                        "probed per group); hours, slices and the estimate below are approximate.", "info")
    if c.get("shared_titles"):
        out += note(f"{c['shared_titles']:,} {unit} in this range share a title with another one (e.g. numbered "
                    "parts of one lecture): those are matched by id only, never by title.", "info")
    if c["in_other_datasets"]:
        out += note(f"⚠ {c['in_other_datasets']} {unit} of this range are already in other datasets "
                    f"({esc(', '.join(a['other_datasets']))}); they will be skipped so Daleel does not show them twice.",
                    "warn")
    if not repo:
        out += note("Choose a dataset to see what is already done.", "info")
    if c["new"] == 0 and c["in_range"]:
        out += note("Nothing new to download with the current range and filters.", "warn")
    lng = (f"Short {unit} (≤ threshold): {c['short']:,} · long: {c['long']:,}"
           + (f" (skipped in fatwa mode: {c['long_skipped']:,})" if mode == "fatwa" else f", sliced: {c['sliced']:,}")
           + f" · median length {d['median_min']} min"
           + (f" · {d['unknown']} without a known duration" if d["unknown"] else ""))
    return out + f"<p class='ff-dim ff-summary-line'>{lng}</p>"


def _estimate_html(e: dict, limit: int, new: int) -> str:
    q = e["quota"]
    st = e["stages_min"]
    reset = q.get("refresh_at") or q.get("week_start")
    sess_why = e["sessions_reason"] or "one session is enough"
    archive = e.get("source") == "archive"
    if archive:
        sess_why += " (archive.org has no bot check: only the 12 h cap / BUDGET_H limits a session)"
    elif "YouTube" not in sess_why:
        sess_why += " (YouTube blocks a Kaggle machine after ~1,500 downloads; a session is ≤ 12 h)"
    rows = [
        ("Wall time", f"<b>{e['wall_h']} h</b> ({e['wall_min']:,} min) — slowest stage: {e['bottleneck'] or '—'} "
                      f"(download {st['download']} · Whisper {st['whisper']} · Tadqeeq {st['tadqeeq']} · "
                      f"embeddings {e['embed_min']} min)"),
        ("Kaggle sessions", f"<b>{e['sessions']}</b> — {sess_why}"),
        ("GPU hours", f"<b>{e['gpu_h']} h</b> of <b>{q['left_h']} h</b> left this week "
                      f"({q['used_h']} of {q['weekly_gpu_h']} used; resets {esc(str(reset)[:16])}; source: {esc(q.get('source'))})"
                      + (" ✅" if e["fits_quota"] else " ⚠ not enough")),
        (("Files / audio", f"{e['videos']:,} files, {e['audio_h']} h of audio (estimated durations count) · "
                            f"download {e['download_gb']:,} GB at ≈ {e['archive_mb_s']:g} MB/s (archive.org, 6 workers)")
         if archive else ("Videos / audio", f"{e['videos']:,} videos, {e['audio_h']} h of audio")),
        ("Rows to Daleel", f"{e['rows_to_daleel']:,}"),
        ("Output size", f"≈ {e['mb']:,} MB on the dataset"),
    ]
    out = "<table class='ff-table ff-kv'>" + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows) + "</table>"
    if limit and limit < new:
        out += note(f"LIMIT = {limit}: the estimate counts only the first {limit} of the {new} new videos.", "info")
    for w in e["warnings"]:
        out += note("⚠ " + esc(w), "warn")
    return out


def _limited(a: dict, limit: int) -> dict:
    """The analysis cut to the first `limit` new videos (for the estimate only)."""
    c = dict(a["counts"])
    if not limit or limit >= c["new"]:
        return a
    frac = limit / max(1, c["new"])
    c["new"] = limit
    for k in ("rows_to_daleel", "passages", "short", "long", "sliced"):
        c[k] = round(c[k] * frac)
    return {**a, "counts": c, "durations_s": a["durations_s"][:limit], "new_ids": a["new_ids"][:limit],
            "sizes_b": (a.get("sizes_b") or [])[:limit]}


EMPTY_HIST = pd.DataFrame({"bin": [b[2] for b in playlist.HIST_BINS], "videos": [0] * len(playlist.HIST_BINS)})


def preview_info_html(a: dict | None) -> str:
    if not a:
        return "<div class='ff-dim'>Fetch a source to preview cleaned titles.</div>"
    c = a.get("counts") or {}
    shown = c.get("titles_shown", 0)
    matched = c.get("titles_matched", c.get("titles_total", 0))
    total = c.get("titles_total", 0)
    changed = c.get("titles_changed", 0)
    unchanged = max(0, total - changed)
    return (f"<div class='ff-preview-meta'>Showing <b>{shown:,}</b> of <b>{matched:,}</b> matching "
            f"(<b>{total:,}</b> new total · <span class='ff-ok-txt'>{changed:,} changed</span> · "
            f"{unchanged:,} unchanged)</div>")


@friendly("Analysing the run")
def analyze_form(pl, *vals):
    """-> (counts HTML, histogram, long videos table, fits HTML, titles table, estimates HTML, analysis state,
    estimate state)."""
    f = form(*vals)
    if not pl:
        msg = "Fetch a playlist or an archive.org item first."
        return (msg, EMPTY_HIST, _cols("position", "id", "title", "minutes", "slices"), "",
                _cols("position", "min", "raw", "cleaned"), "", None, None)
    repo = _repo_of(f)
    mode = f["mode"] or "auto"
    slice_min = _num(f["slice_min"], 3)
    if slice_min <= 0:
        raise gr.Error("SLICE_MIN must be more than 0 minutes.")
    overlap = _num(f["overlap_s"], 20)
    if overlap >= 60 * slice_min:
        raise gr.Error("OVERLAP_S must be shorter than a slice.")
    min_min = _num(f.get("min_min"), 0)
    max_min = _num(f.get("max_min"), 0)
    if min_min < 0 or max_min < 0:
        raise gr.Error("Duration filter values must be ≥ 0.")
    if min_min > 0 and max_min > 0 and min_min > max_min:
        raise gr.Error("Min duration cannot be greater than max duration.")
    phrases = _parse_phrases(f.get("title_phrases"))
    strip = f["title_strip"] or ""
    strip_warn = ""
    if strip:
        try:
            re.compile(strip)
        except re.error as e:
            strip_warn = note(f"⚠ The title regex is not valid ({esc(e)}); the preview ignores it.", "bad")
            strip = ""
    groups = (f.get("groups") or []) if pl.get("source") == "archive" else []
    a = playlist.analyze(
        pl, _int(f["start"]), _int(f["end"]), repo, mode, _num(f["threshold_min"], 20), slice_min,
        overlap, strip, done_by_dataset=done_map(), preview=_parse_preview_n(f.get("preview_n")),
        groups=groups, done_keys=done_keys(repo), min_min=min_min, max_min=max_min,
        title_phrases=phrases, preview_filter=_parse_preview_filter(f.get("preview_filter")))
    settings = {"ASR_PER_GPU": _int(f["asr_per_gpu"], 2), "DOWNLOAD_WORKERS": _int(f["download_workers"], 8),
                "CONSUMERS_PER_SERVER": _int(f["consumers"], 2), "BUDGET_H": _num(f["budget_h"], 10)}
    limit = _int(f["limit"])
    e = estimate_mod.estimate(_limited(a, limit), settings, quota_info=quota_info())
    titles = a["titles"]
    long_df = a["long"]
    if not len(long_df):
        long_df = pd.DataFrame(columns=["position", "id", "title", "minutes", "slices"])
    small = {k: v for k, v in a.items() if not isinstance(v, pd.DataFrame)}
    return (_counts_html(a, repo, mode), a["histogram"], long_df, strip_warn + _fits_html(a, mode, slice_min), titles,
            _estimate_html(e, limit, a["counts"]["new"]), small, e)


@friendly("Making the settings cell")
def make_cell(*vals) -> str:
    return kaggle_run.settings_cell(form_settings(*vals))


@friendly("Making the notebook")
def make_notebook_file(*vals) -> str:
    s = form_settings(*vals)
    folder = config.cache_dir("notebooks")
    path = folder / f"fatwa_farm_{s['DATASET'].replace('/', '__')}_{datetime.now().strftime('%Y%m%d-%H%M%S')}.ipynb"
    path.write_bytes(kaggle_run.full_notebook(s))
    return str(path)


@friendly("Launching on Kaggle")
def launch_run(est, confirmed, *vals):
    """Generator -> launch result HTML."""
    if not confirmed:
        raise gr.Error("Tick the box first: confirm HF_TOKEN dataset is set in Settings (or secret attached on Kaggle).")
    s = form_settings(*vals)
    yield note("⏳ Pushing the notebook to Kaggle (kaggle kernels push; ~10–30 s)…", "info")
    rec = kaggle_run.launch(s, estimate=est or None)
    if rec["status"] == "push failed":
        yield note(f"❌ Kaggle refused the push:<pre>{esc(rec.get('push_output', ''))}</pre>"
                   "Check the Settings tab (Kaggle login) or use “Copy settings cell” instead.", "bad")
        return
    forget("runs")
    yield note(f"✅ Queued on Kaggle as version {rec.get('version') or '?'} of "
               f"<a href='{esc(rec['url'])}' target='_blank'>{esc(rec['kernel'])}</a>. Run id: <b>{esc(rec['run_id'])}</b>. "
               "Follow it in the Runs tab.", "ok")


def dataset_defaults(choice):
    """When a dataset is picked: show/hide the new-dataset fields and fill mode + lecture options from it."""
    if choice == NEW_DATASET or not choice:
        s = config.load()
        return (gr.update(visible=True), gr.update(visible=True), s["default_mode"], s["threshold_min"],
                f"{float(s['slice_min']):g}", s["overlap_s"])
    try:
        m = info(choice)["meta"]
    except Exception as e:  # noqa: BLE001
        _log("dataset defaults", e)
        return gr.update(visible=False), gr.update(visible=False), gr.update(), gr.update(), gr.update(), gr.update()
    lec = m["lecture"]
    return (gr.update(visible=False), gr.update(visible=False), m.get("mode") or "auto", lec["threshold_min"],
            f"{lec['slice_min']:g}", lec["overlap_s"])


# ======================================================================================================================
# 3. Runs
# ======================================================================================================================
@friendly("Loading the run history")
def runs_overview(refresh: bool = False):
    """-> (table, dropdown update). Platform launches + runs found in the datasets (incl. live-only ones)."""
    rows, choices = [], []
    for r in reversed(kaggle_run.history()):
        rows.append({"where": "launched here", "dataset": r.get("dataset"), "run id": r.get("run_id") or "",
                     "started": (r.get("launched") or "")[:16].replace("T", " "), "status": r.get("status"),
                     "done": None, "left for next run": None, "note": r.get("note") or ""})
        choices.append((f"▶ {r.get('run_id') or r['key']} ({r.get('status')})", f"p:{r['key']}"))
    seen = {r.get("run_id") for r in kaggle_run.history()}
    for repo in repo_list(refresh):
        i = info(repo, refresh)
        live = set(i["counts"]["live"])
        for x in reversed(i["meta"]["runs"]):
            if x["run_id"] in seen:
                continue
            rows.append({"where": "dataset", "dataset": repo, "run id": x["run_id"],
                         "started": _started(x["run_id"]),
                         "status": "finished" if x.get("finished") else ("live" if x["run_id"] in live else "?"),
                         "done": x.get("done"), "left for next run": x.get("left_for_next_run"),
                         "note": x.get("note", "")})
            choices.append((f"{short_name(repo)} · {x['run_id']}", f"d:{repo}::{x['run_id']}"))
        known = {x["run_id"] for x in i["meta"]["runs"]} | seen
        for rid in sorted(live - known, reverse=True):
            rows.append({"where": "dataset (in progress)", "dataset": repo, "run id": rid, "started": _started(rid),
                         "status": "live", "done": None, "left for next run": None, "note": "not published yet"})
            choices.append((f"{short_name(repo)} · {rid} (live)", f"d:{repo}::{rid}"))
    df = pd.DataFrame(rows, columns=["where", "dataset", "run id", "started", "status", "done", "left for next run", "note"])
    return df, gr.update(choices=choices, value=choices[0][1] if choices else None)


def _started(run_id: str) -> str:
    """'2026-12-01_0009_PL…' -> '2026-12-01 00:09'; other run ids -> their date."""
    m = re.match(r"(\d{4}-\d\d-\d\d)(?:_(\d\d)(\d\d)_)?", run_id or "")
    if not m:
        return ""
    return m.group(1) + (f" {m.group(2)}:{m.group(3)}" if m.group(2) else "")


def _parse_sel(sel: str):
    if not sel:
        raise gr.Error("Pick a run first.")
    if sel.startswith("p:"):
        rec = kaggle_run.get_run(sel[2:])
        if rec is None:
            raise gr.Error("That run is not in the history any more.")
        return "p", rec, rec.get("dataset"), rec.get("run_id")
    repo, _, rid = sel[2:].partition("::")
    return "d", None, repo, rid


def _ago(t: str | None) -> str:
    try:
        dt = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
        m = (datetime.now(timezone.utc) - dt).total_seconds() / 60
        return f"{m:.0f} min ago" if m < 120 else f"{m / 60:.1f} h ago"
    except (TypeError, ValueError):
        return "?"


def live_html(lv: dict | None, meta_run: dict | None = None) -> str:
    if not lv:
        out = note("No live progress uploaded yet (the farm uploads one every ~5 min once it starts).", "info")
    else:
        pct = lv.get("pct")
        stage = lv.get("stage") or "?"
        if lv.get("notebook_done"):
            state = note("✅ Run complete: the notebook finished and published everything.", "ok")
        elif lv.get("finished"):
            state = note(f"The farm finished; the notebook is now at stage <b>{esc(stage)}</b> "
                         "(slicing → embedding → publishing).", "info")
        else:
            state = note(f"Running — stage <b>{esc(stage)}</b>.", "info")
        if lv.get("blocked"):
            state += note("⚠ YouTube blocked this machine (bot check). The run stops cleanly and saves; use "
                          "<b>Continue this run</b> to start a new machine for the rest.", "warn")
        bar = (f"<div class='ff-bar'><div style='width:{min(100, pct or 0)}%'></div></div>"
               f"<p><b>{lv.get('done', 0):,} / {lv.get('total', 0):,}</b> videos done"
               + (f" ({pct} %)" if pct is not None else "") + "</p>")
        kv = [("Downloaded", lv.get("downloaded")), ("Download failed", lv.get("download_failed")),
              ("Bot checks", lv.get("bot_checks")), ("Waiting for Whisper", lv.get("waiting_audio")),
              ("Waiting for Tadqeeq", lv.get("waiting_words")), ("Videos / hour", lv.get("rate_h")),
              ("Time left", f"{lv['eta_h']} h" if lv.get("eta_h") is not None else "—"),
              ("Running for", f"{lv.get('elapsed_min')} min"), ("Snapshot", _ago(lv.get("t")))]
        out = state + bar + "<table class='ff-table ff-kv'>" + "".join(
            f"<tr><th>{k}</th><td>{esc(v if v is not None else '—')}</td></tr>" for k, v in kv) + "</table>"
    if meta_run:
        out += note(f"In dataset.json: {meta_run.get('done', 0):,} videos done, "
                    f"{meta_run.get('left_for_next_run') or 0:,} left for the next run, "
                    f"{meta_run.get('wall_min') or '?'} min. {esc(meta_run.get('note', ''))}", "info")
    return out


@friendly("Reading the run's progress")
def run_progress(sel):
    """-> progress HTML for the selected run (Kaggle status for launches + the live snapshot)."""
    if not sel:
        return "Pick a run."
    kind, rec, repo, rid = _parse_sel(sel)
    head = ""
    if kind == "p":
        st = kaggle_run.status(rec)
        head = note(f"Kaggle: <b>{esc(st['status'])}</b> — <a href='{esc(rec['url'])}' target='_blank'>open the "
                    f"notebook</a> (version {rec.get('version') or '?'})", "ok" if st["status"] == "complete" else
                    ("bad" if st["status"] == "error" else "info"))
        if not rid:
            rid = kaggle_run.find_run_id(rec)
        if not rid:
            return head + note("The run has not uploaded anything to the dataset yet.", "info")
    meta_run = None
    try:
        meta_run = next((x for x in hub.dataset_meta(repo)["runs"] if x["run_id"] == rid), None)
    except Exception:  # noqa: BLE001
        pass
    lv = kaggle_run.live(repo, rid)
    stamp = datetime.now().strftime("%H:%M:%S")
    return (head + f"<p class='ff-dim'>{esc(short_name(repo))} · {esc(rid)} · checked at {stamp}</p>"
            + live_html(lv, meta_run))


@friendly("Preparing to continue the run")
def continue_run(sel):
    """-> New run form values (+ GROUPS and INCLUDE_VIDEO, last) + switch to the New run tab. The dataset skips
    the videos already done (by id, and by title)."""
    kind, rec, repo, rid = _parse_sel(sel)
    if kind == "p":
        s = rec["settings"]
        url, start, end = kaggle_run.source_url(s), s.get("START") or 0, s.get("END") or 0
        mode, thr, sl, ov = s.get("MODE") or "auto", s.get("THRESHOLD_MIN"), s.get("SLICE_MIN"), s.get("OVERLAP_S")
        strip, limit = s.get("TITLE_STRIP") or "", s.get("LIMIT") or 0
        groups, inc = list(s.get("GROUPS") or []), bool(s.get("INCLUDE_VIDEO"))
        min_min, max_min = _num(s.get("MIN_MINUTES"), 0), _num(s.get("MAX_MINUTES"), 0)
        phrases_txt = "\n".join(_parse_phrases(s.get("TITLE_STRIP_PHRASES")))
    else:
        m = hub.dataset_meta(repo)
        x = next((r for r in m["runs"] if r["run_id"] == rid), None)
        if x is None:
            raise gr.Error("This run is not in dataset.json yet (still running?): wait until it is published.")
        url, start, end = x.get("playlist"), x.get("start") or 0, x.get("end") or 0
        lec = x.get("lecture") or m["lecture"]
        mode, thr, sl, ov = x.get("mode") or m["mode"], lec["threshold_min"], lec["slice_min"], lec["overlap_s"]
        strip, limit = x.get("title_strip") or "", 0
        groups, inc = list(x.get("groups") or []), bool(x.get("include_video"))
        min_min, max_min, phrases_txt = _num(x.get("min_minutes"), 0), _num(x.get("max_minutes"), 0), ""
    if not url:
        raise gr.Error("This run has no playlist URL recorded.")
    defaults = config.load()
    thr = thr if thr else defaults["threshold_min"]
    sl = sl if sl else defaults["slice_min"]
    ov = ov if ov is not None and ov >= 0 else defaults["overlap_s"]
    gr.Info("Settings copied to New run: press Fetch to check what is left.")
    return (gr.Tabs(selected="newrun"), url, repo, start, end, mode, thr, f"{float(sl):g}", ov, strip, limit,
            gr.update(choices=groups, value=groups), inc, min_min, max_min, phrases_txt)


@friendly("Fetching the output")
def fetch_output(sel):
    """Generator -> HTML listing the downloaded output files."""
    kind, rec, repo, rid = _parse_sel(sel)
    if kind != "p":
        raise gr.Error("Only runs launched from this platform have a Kaggle output to fetch. This run's files are "
                       "in its dataset (Review tab).")
    yield note("⏳ Downloading the kernel's output from Kaggle (logs, summary; can take a few minutes)…", "info")
    out = kaggle_run.fetch_output(rec)
    files = out["files"]
    lst = "".join(f"<li><code>{esc(f)}</code></li>" for f in files[:200])
    kind_ = "ok" if out["ok"] else "bad"
    yield note(f"{'✅' if out['ok'] else '❌'} {len(files)} files in <code>{esc(out['folder'])}</code>"
               + (f"<br>{esc(out['message'])}" if out["message"] and not out["ok"] else ""), kind_) + \
        f"<ul class='ff-list'>{lst}</ul>"


# ======================================================================================================================
# 4. Daleel
# ======================================================================================================================
def daleel_status_html() -> str:
    a = daleel.app_status()
    w = daleel.worker_status()
    up = (f"<b>running</b> at <a href='{esc(a['url'])}' target='_blank'>{esc(a['url'])}</a> — open it"
          if a["up"] else f"not running at {esc(a['url'])} (start it from {esc(config.get('daleel_repo'))})")
    wk = (f"search model <b>loaded</b> ({w['info'].get('rows', '?'):,} rows, {esc(w['device'])})" if w["running"]
          else "search model not loaded")
    return note(f"Daleel app: {up}<br>Test search: {wk}", "ok" if a["up"] else "info")


@friendly("Reading Daleel's datasets")
def daleel_overview():
    df = daleel.datasets()
    return df, daleel_status_html()


@friendly("Syncing Daleel")
def daleel_sync():
    """Generator -> (log markdown, datasets table, status HTML)."""
    yield (note("⏳ Running Daleel's sync in its own venv (capped at "
                f"{esc(config.get('daleel_memory_max'))} RAM): downloads new or changed runs of every tagged dataset. "
                "This can take several minutes…", "info"), gr.update(), gr.update())
    r = daleel.sync()
    msg = note(("✅ Sync done." if r["ok"] else "❌ Sync failed.") + f"<pre>{esc(r['output'])}</pre>",
               "ok" if r["ok"] else "bad")
    if r["ok"]:
        msg += note("Restart the Daleel app (or its own sync button) to load the new rows.", "info")
    df, st = daleel_overview()
    yield msg, df, st


def _results_html(df: pd.DataFrame) -> str:
    if not len(df):
        return note("No results (is the dataset synced? see the table above).", "warn")
    items = []
    for r in df.itertuples(index=False):
        items.append(f"<div class='ff-card'><div class='ff-dim'>#{r.rank} · score {r.score} · {esc(r.source)}</div>"
                     f"<div class='ff-rtl ff-title' dir='rtl'>{esc(r.title)}</div>"
                     f"<div class='ff-rtl' dir='rtl'>{esc(r.answer)}</div>"
                     + (f"<a href='{esc(r.link)}' target='_blank' rel='noopener'>"
                        f"{'▶ watch' if 'youtu' in r.link else link_label(r.link, 'open the source')}</a>" if r.link else "")
                     + "</div>")
    return "".join(items)


@friendly("Searching")
def daleel_search(question, ds, k):
    """Generator -> (results HTML, status HTML)."""
    q = (question or "").strip()
    if not q:
        raise gr.Error("Type a question first.")
    if not daleel.worker_status()["running"]:
        yield (note("⏳ Loading the search model (first search only: ~30 s–2 min, ~3 GB RAM). "
                    "Press “Stop search model” when you are done to free the memory.", "info"), gr.update())
    t = time.time()
    df = daleel.search(q, None if ds in (None, "", ALL_DATASETS) else ds, int(k or 10))
    yield (f"<p class='ff-dim'>{len(df)} results in {time.time() - t:.1f} s (Daleel's first stage: embedding "
           "similarity, no reranker)</p>" + _results_html(df), daleel_status_html())


@friendly("Stopping the search model")
def daleel_stop():
    daleel.stop_search()
    return daleel_status_html()


# ======================================================================================================================
# 5. Review
# ======================================================================================================================
@friendly("Listing the runs")
def review_runs(repo):
    if not repo:
        return gr.update(choices=[], value=None)
    m = hub.dataset_meta(repo)
    ids = [r["run_id"] for r in m["runs"]]
    ids += [x for x in hub.run_ids(repo) if x not in ids]
    return gr.update(choices=ids, value=ids[-1] if ids else None)


def review_filters(has_findings, qtype, verdict, mismatch, excluded, sparse, text) -> dict:
    f = {}
    if has_findings:
        f["has_findings"] = True
    if qtype and qtype != ANY:
        f["type"] = qtype
    if verdict and verdict != ANY:
        f["verdict"] = verdict
    if mismatch:
        f["mismatch"] = True
    if sparse:
        f["sparse"] = True
    if excluded == "Only excluded":
        f["excluded"] = "only"
    elif excluded == "Hide excluded":
        f["excluded"] = "hide"
    if (text or "").strip():
        f["text"] = text.strip()
    return f


REVIEW_COLS = ["title", "minutes", "findings", "correct", "false", "sim", "mismatch", "excluded"]


@friendly("Loading the fatwas")
def review_page(repo, run_id, page, has_findings, qtype, verdict, mismatch, excluded, sparse, text):
    """Generator -> (table, keys state, page number, page info)."""
    if not repo or not run_id:
        yield pd.DataFrame(columns=REVIEW_COLS), [], 1, "Pick a dataset and a run."
        return
    if (repo, run_id) not in review._CACHE:
        yield (gr.update(), gr.update(), gr.update(),
               "⏳ Downloading the run's transcripts (first time only, 10–60 MB)…")
    p = review.fatwas(repo, run_id, _int(page, 1),
                      review_filters(has_findings, qtype, verdict, mismatch, excluded, sparse, text))
    t = p["table"]
    shown = t[REVIEW_COLS].copy() if len(t) else pd.DataFrame(columns=REVIEW_COLS)
    if len(shown):
        shown["sim"] = shown["sim"].map(lambda x: "" if x is None or pd.isna(x) else f"{float(x):.2f}")
        shown["mismatch"] = shown["mismatch"].map(lambda x: "⚠" if x else "")
        shown["excluded"] = shown["excluded"].map(lambda x: "hidden" if x else "")
    info_ = (f"Page {p['page']} of {p['pages']} · {p['total']:,} {p['unit']}s match"
             + (" · click a row to open it" if p["total"] else ""))
    yield shown, list(t["key"]) if len(t) else [], p["page"], info_


def review_first_page(repo, run_id, *filters):
    """A filter changed: back to page 1."""
    yield from review_page(repo, run_id, 1, *filters)


def review_prev_page(repo, run_id, page, *filters):
    yield from review_page(repo, run_id, max(1, _int(page, 1) - 1), *filters)


def review_next_page(repo, run_id, page, *filters):
    yield from review_page(repo, run_id, _int(page, 1) + 1, *filters)


def highlight(text: str, findings: list[dict]) -> tuple[str, list[int]]:
    """The answer as HTML with every finding's text marked (canonical for CORRECT ones, else what was said),
    each followed by a verdict badge. Returns (html, indexes of findings that could not be placed)."""
    text = text or ""
    spans, pos = [], 0
    for i, f in enumerate(findings):
        needles = [f.get("canonical")] if f.get("verdict") == "CORRECT" else []
        needles += [f.get("spoken"), f.get("canonical")]
        hit = None
        for n in filter(None, needles):
            j = text.find(n, pos)
            if j < 0:
                j = text.find(n)
            if j >= 0 and all(j >= b or j + len(n) <= a for a, b, _ in spans):
                hit = (j, j + len(n), i)
                break
        if hit:
            spans.append(hit)
            pos = hit[1]
    spans.sort()
    out, cur = [], 0
    for a, b, i in spans:
        f = findings[i]
        typ = "q" if f.get("type") == "QURAN" else "h"
        v = f.get("verdict") or "UNCHECKED"
        out.append(esc(text[cur:a]))
        out.append(f"<mark class='ff-{typ}' title='{esc(f.get('type'))} · {esc(f.get('ref'))}'>{esc(text[a:b])}</mark>"
                   f"<span class='ff-badge v-{esc(v)}' dir='ltr'>{esc(v)} · {esc(f.get('ref'))}</span>")
        cur = b
    out.append(esc(text[cur:]))
    placed = {i for _, _, i in spans}
    return "".join(out), [i for i in range(len(findings)) if i not in placed]


def _findings_df(one: dict) -> pd.DataFrame:
    rows = [{"type": f["type"], "ref": f["ref"], "verdict": f["verdict"], "boundary": f.get("boundary") or "",
             "at": mmss(f["at_s"]) if f.get("at_s") is not None else "", "spoken": f.get("spoken") or ""}
            for f in one["findings"]]
    return pd.DataFrame(rows, columns=["type", "ref", "verdict", "boundary", "at", "spoken"])


def fatwa_view(one: dict) -> tuple[str, str, str, pd.DataFrame]:
    """-> (header HTML, player HTML, answer HTML, findings table)."""
    part = f" · part {one['part']}/{one['parts']}" if one.get("part") else ""
    flags = []
    if one["excluded"]:
        flags.append(f"<span class='ff-badge v-FALSE'>hidden from Daleel: {esc(one.get('excluded_reason'))}</span>")
    if one["mismatch"]:
        flags.append("<span class='ff-badge v-NOT_SURE'>title/answer mismatch</span>")
    sim = f"title/answer similarity {one['sim']:.2f}" if one.get("sim") is not None and not pd.isna(one["sim"]) else ""
    head = (f"<div class='ff-rtl ff-title' dir='rtl'>{esc(one['title'])}</div>"
            + (f"<div class='ff-rtl ff-dim' dir='rtl'>raw: {esc(one['raw_title'])}</div>" if one.get("raw_title") else "")
            + f"<p class='ff-dim'>{esc(one['video_id'])}{part} · starts at {mmss(one['start_s'])}"
            + (f" · {one['words_per_s']} words/s" if one.get("words_per_s") else "")
            + (f" · {sim}" if sim else "")
            + f" · <a href='{esc(one['link'])}' target='_blank' rel='noopener'>{link_label(one['link'], 'open on YouTube')}</a></p>"
            + " ".join(flags))
    body, missing = highlight(one.get("answer") or "", one["findings"])
    ans = (f"<div class='ff-legend'><mark class='ff-q'>Quran</mark> <mark class='ff-h'>Hadith</mark> "
           "<span class='ff-badge v-CORRECT'>CORRECT</span><span class='ff-badge v-FALSE'>FALSE</span>"
           "<span class='ff-badge v-NOT_SURE'>NOT_SURE</span> (Laya's verdicts)</div>"
           f"<div class='ff-rtl ff-answer' dir='rtl'>{body or '<i>empty</i>'}</div>")
    if missing:
        ans += note(f"{len(missing)} quote(s) could not be placed in the text; see the table below.", "info")
    return head, player_html(one["video_id"], one["start_s"], one.get("end_s"), one.get("audio_url")), ans, _findings_df(one)


@friendly("Opening the fatwa")
def review_open(repo, run_id, keys, evt: gr.SelectData):
    """Row click -> (fatwa state, header, player, answer, findings table, transcript, reason)."""
    row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
    if not keys or row is None or row >= len(keys):
        raise gr.Error("Load a page first.")
    return review_open_key(repo, run_id, keys[row])


def review_open_key(repo, run_id, key):
    one = review.fatwa(repo, run_id, key)
    head, player, ans, fdf = fatwa_view(one)
    keep = {k: one.get(k) for k in ("key", "video_id", "link", "start_s", "end_s", "findings", "excluded", "audio_url")}
    return keep, head, player, ans, fdf, one.get("transcript") or "", one.get("excluded_reason") or ""


def review_jump(cur, evt: gr.SelectData):
    """Findings-table click -> the player starts at that quote."""
    if not cur:
        return gr.update()
    row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
    f = cur["findings"][row] if row is not None and row < len(cur["findings"]) else None
    at = f.get("at_s") if f else None
    return player_html(cur["video_id"], max(0, (at or cur["start_s"] or 0) - 3), audio_url=cur.get("audio_url"))


@friendly("Changing the exclusion")
def review_set_excluded(repo, run_id, cur, exclude: bool, reason):
    """-> (message, header) after hiding / showing the current fatwa in Daleel."""
    if not cur:
        raise gr.Error("Open a fatwa first.")
    if exclude and not (reason or "").strip():
        raise gr.Error("Give a short reason (e.g. “wrong title”, “music”, “not a fatwa”).")
    review.set_excluded(repo, cur["link"], exclude, (reason or "").strip())
    one = review.fatwa(repo, run_id, cur["key"])
    head = fatwa_view(one)[0]
    msg = (note("🚫 Hidden from Daleel (exclusions.json updated). Daleel applies it at its next sync.", "warn")
           if exclude else note("✅ Shown in Daleel again (removed from exclusions.json).", "ok"))
    return msg, head


# ======================================================================================================================
# 6. Settings
# ======================================================================================================================
def hf_status_html() -> str:
    where = ("Token: saved in the settings file." if config.hf_token()
             else "Token: none saved here, so the HF cache login (<code>hf auth login</code>) is used.")
    try:
        w = hub.api().whoami()
        role = ((w.get("auth") or {}).get("accessToken") or {}).get("role") or "?"
        can_write = role in ("write", "fineGrained")
        who = (f"logged in as <b>{esc(w.get('name'))}</b>, token role <b>{esc(role)}</b>"
               + (" (can write)" if can_write else
                  " — <b>read only</b>: creating, deleting, excluding and visibility changes will fail until you save "
                  "a write token below"))
        kind = "ok" if can_write else "warn"
    except Exception as e:  # noqa: BLE001
        who, kind = f"not logged in ({esc(type(e).__name__)})", "warn"
    return note(f"Hugging Face: {who}. {where}", kind)


def kaggle_status_html() -> str:
    a = kaggle_run.account()
    if not a["ok"]:
        return note(f"Kaggle CLI: not logged in. {esc(a['message'])}<br>Put an API token in ~/.kaggle/ "
                    "(kaggle.com → Settings → API → Create New Token).", "bad")
    q = kaggle_quota(refresh=True)
    qs = (f"GPU quota: <b>{q['left_h']} h left</b> of {q['total_h']} h this week ({q['used_h']} used), "
          f"resets {esc(q['refresh_at'][:16].replace('T', ' '))} UTC" if q else "GPU quota: unknown")
    ds_refs = kaggle_run.parse_dataset_sources()
    ds_txt = ", ".join(f"<code>{esc(x)}</code>" for x in ds_refs) if ds_refs else "none"
    return note(f"Kaggle: logged in as <b>{esc(a['username'])}</b> ({esc(a['auth_method'])}). {qs}. "
                f"Kernel used by Launch: <code>{esc(config.get('kaggle_kernel'))}</code> · "
                f"Attached datasets: {ds_txt}.", "ok")


@friendly("Checking the accounts")
def settings_status():
    return hf_status_html(), kaggle_status_html()


@friendly("Saving the token")
def save_token(token):
    tok = (token or "").strip()
    if not tok:
        raise gr.Error("Paste a token first (it starts with hf_).")
    if not tok.startswith("hf_") or len(tok) < 20 or any(c.isspace() for c in tok):
        raise gr.Error("That does not look like a Hugging Face token (hf_…).")
    config.save({"hf_token": tok})
    forget()
    gr.Info("Token saved (settings file, readable only by you).")
    return "", hf_status_html()


@friendly("Removing the token")
def clear_token():
    config.save({"clear_hf_token": True})
    forget()
    return "", hf_status_html()


def settings_values() -> list:
    s = config.load()
    return [s["daleel_repo"], s["daleel_url"], s["embedder_device"], s["kaggle_kernel"], s["default_dataset"],
            s["default_mode"], s["threshold_min"], s["slice_min"], s["overlap_s"], s["weekly_gpu_h"],
            WEEKDAYS[int(s["quota_reset_weekday"]) % 7], s.get("kaggle_dataset_sources", "")]


@friendly("Saving the settings")
def save_settings(daleel_repo, daleel_url, device, kernel, default_dataset, default_mode, thr, sl, ov, weekly,
                  reset_day, dataset_sources=""):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", (kernel or "").strip()):
        raise gr.Error("Kernel slug: <kaggle user>/<kernel-name>, e.g. abderrahimzineddine/tadqeeq-fatwa-farm")
    if not os.path.isdir(daleel_repo or ""):
        raise gr.Error(f"Daleel repo folder not found: {daleel_repo}")
    try:
        ds_sources = kaggle_run.parse_dataset_sources(dataset_sources or "")
    except ValueError as e:
        raise gr.Error(str(e)) from e
    config.save({"daleel_repo": daleel_repo.strip(), "daleel_url": (daleel_url or "").strip() or "http://127.0.0.1:7860",
                 "embedder_device": device, "kaggle_kernel": kernel.strip(),
                 "kaggle_dataset_sources": ", ".join(ds_sources),
                 "default_dataset": (default_dataset or "").strip(), "default_mode": default_mode,
                 "threshold_min": _num(thr, 20), "slice_min": _num(sl, 3), "overlap_s": _num(ov, 20),
                 "weekly_gpu_h": _num(weekly, 30), "quota_reset_weekday": WEEKDAYS.index(reset_day)})
    gr.Info("Settings saved.")
    return note("✅ Saved.", "ok")


# ======================================================================================================================
# Layout
# ======================================================================================================================
THEME = gr.themes.Soft(
    primary_hue="emerald",
    secondary_hue="teal",
    neutral_hue="slate",
    font=["Inter", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
    font_mono=["JetBrains Mono", "ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
).set(
    body_background_fill="*neutral_50",
    body_background_fill_dark="*neutral_950",
    block_background_fill="white",
    block_background_fill_dark="*neutral_900",
    block_border_width="1px",
    block_radius="12px",
    block_shadow="0 1px 2px rgba(15, 23, 42, 0.04)",
    button_primary_background_fill="*primary_600",
    button_primary_background_fill_hover="*primary_700",
    button_large_radius="9px",
    button_small_radius="8px",
    input_radius="9px",
)

CSS = """
.gradio-container {max-width: 1360px !important; margin: auto; padding-bottom: 2.5rem}
.gradio-container .tabs, .gradio-container .tabitem {width: 100%}

/* Header */
.ff-hero {display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .75rem;
  padding: .9rem 1.25rem; margin-bottom: .6rem; border-radius: 14px;
  border: 1px solid var(--border-color-primary);
  background: linear-gradient(135deg, rgba(16, 185, 129, .09), rgba(13, 148, 136, .03));}
.ff-hero-title {font-size: 1.45rem; font-weight: 700; letter-spacing: -.02em; margin: 0; line-height: 1.2}
.ff-hero-sub {font-size: .9rem; opacity: .75; margin: .15rem 0 0}
.ff-hero-pill {font-size: .8rem; font-weight: 500; padding: .3rem .75rem; border-radius: 999px;
  border: 1px solid rgba(16, 185, 129, .35); background: rgba(16, 185, 129, .10); white-space: nowrap}

/* Section cards & micro-headers */
.ff-card-box {border: 1px solid var(--border-color-primary) !important; border-radius: 12px !important;
  padding: .85rem 1rem !important; background: var(--block-background-fill) !important;
  box-shadow: 0 1px 2px rgba(15, 23, 42, .04);}
.ff-sec-label {font-size: .74rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
  opacity: .62; margin: 0 0 .35rem; padding-bottom: .3rem; border-bottom: 1px solid var(--border-color-primary)}
.ff-align-end {align-items: flex-end !important}
.ff-align-center {align-items: center !important}

/* RTL & typography */
.ff-rtl {direction: rtl; text-align: right; unicode-bidi: plaintext;
  font-family: 'Noto Naskh Arabic', 'Amiri', 'Noto Sans Arabic', 'Segoe UI', sans-serif}
.ff-bidi textarea, .ff-bidi input {unicode-bidi: plaintext;
  font-family: 'Noto Naskh Arabic', 'Noto Sans Arabic', var(--font), sans-serif !important}
.ff-title {font-size: 1.25em; font-weight: 600; margin: .2em 0}
.ff-answer {font-size: 1.15em; line-height: 2.15; padding: 1em 1.2em; border-radius: 10px;
  background: var(--block-background-fill); border: 1px solid var(--border-color-primary)}
.ff-dim {opacity: .7; font-size: .86em}
.ff-summary-line {margin-top: .5rem}
.ff-ok-txt {color: #059669; font-weight: 600}
.ff-preview-meta {font-size: .9rem; padding: .45rem .75rem; border-radius: 8px;
  background: rgba(100, 116, 139, .08); border: 1px solid var(--border-color-primary)}

/* Notes & status banners */
.ff-note {padding: .65em .9em; border-radius: 10px; margin: .4em 0; border-left: 3.5px solid; line-height: 1.5;
  font-size: .92em}
.ff-note pre {white-space: pre-wrap; max-height: 300px; overflow: auto; font-size: .84em}
.ff-info {border-color: #0ea5e9; background: rgba(14, 165, 233, .08)}
.ff-ok {border-color: #10b981; background: rgba(16, 185, 129, .10)}
.ff-warn {border-color: #f59e0b; background: rgba(245, 158, 11, .11)}
.ff-bad {border-color: #ef4444; background: rgba(239, 68, 68, .10)}
tr.ff-ok td {background: rgba(16, 185, 129, .09)}
tr.ff-warn td {background: rgba(245, 158, 11, .11)}
tr.ff-bad td {background: rgba(239, 68, 68, .10)}

/* Tables */
.ff-table {border-collapse: separate; border-spacing: 0; width: 100%; margin: .45em 0; font-size: .92em;
  border: 1px solid var(--border-color-primary); border-radius: 10px; overflow: hidden}
.ff-table th, .ff-table td {border-bottom: 1px solid var(--border-color-primary); padding: .5em .75em;
  text-align: left; vertical-align: top}
.ff-table tr:last-child th, .ff-table tr:last-child td {border-bottom: none}
.ff-table th {background: rgba(100, 116, 139, .07); font-weight: 600}
.ff-kv th {width: 175px; white-space: nowrap}

/* KPI stat tiles */
.ff-tiles {display: grid; grid-template-columns: repeat(auto-fill, minmax(158px, 1fr)); gap: .6rem; margin: .2rem 0 .5rem}
.ff-tile {border: 1px solid var(--border-color-primary); border-radius: 11px; padding: .65rem .85rem;
  background: var(--block-background-fill); transition: border-color .15s ease}
.ff-tile-primary {border-color: rgba(16, 185, 129, .55); background: rgba(16, 185, 129, .08)}
.ff-tile-n {font-size: 1.55em; font-weight: 700; line-height: 1.25; font-variant-numeric: tabular-nums; margin: .1rem 0}
.ff-tile-primary .ff-tile-n {color: #059669}
.ff-tile-l {font-size: .8rem; font-weight: 600; opacity: .82}

/* Quotes, badges, players */
mark.ff-q {background: rgba(16, 185, 129, .22); color: inherit; border-radius: 4px; padding: 0 3px}
mark.ff-h {background: rgba(59, 130, 246, .22); color: inherit; border-radius: 4px; padding: 0 3px}
.ff-badge {display: inline-block; font-size: .72em; font-family: system-ui, sans-serif; padding: .05em .5em; margin: 0 .25em;
  border-radius: 999px; vertical-align: middle; line-height: 1.6; white-space: nowrap; border: 1px solid; font-weight: 600}
.v-CORRECT {background: rgba(16, 185, 129, .14); border-color: #10b981}
.v-FALSE {background: rgba(239, 68, 68, .14); border-color: #ef4444}
.v-NOT_SURE {background: rgba(245, 158, 11, .14); border-color: #f59e0b}
.v-UNCHECKED {background: rgba(120, 120, 120, .14); border-color: #888}
.ff-legend {margin-bottom: .5em; font-size: .88em}
.ff-player {position: relative; width: 100%; aspect-ratio: 16/9; border-radius: 10px; overflow: hidden; background: #000}
.ff-player iframe {position: absolute; inset: 0; width: 100%; height: 100%; border: 0}
.ff-audio audio {width: 100%; margin-top: .3em}
.ff-empty {aspect-ratio: 16/9; display: flex; align-items: center; justify-content: center; border-radius: 10px;
  border: 1px dashed var(--border-color-primary); opacity: .65}
.ff-bar {height: 14px; border-radius: 999px; background: rgba(100, 116, 139, .18); overflow: hidden; margin: .5em 0}
.ff-bar div {height: 100%; background: linear-gradient(90deg, #10b981, #0d9488); border-radius: 999px}
.ff-card {border: 1px solid var(--border-color-primary); border-radius: 10px; padding: .7em .95em; margin: .45em 0;
  background: var(--block-background-fill)}
.ff-list li {margin: .3em 0}
.ff-list .ff-rtl {display: inline}
table td, table th {unicode-bidi: plaintext}
.gradio-container table td, .gradio-container table th, .gradio-container .cell-wrap,
.gradio-container .cell-wrap span, .gradio-container .body-cell, .gradio-container .header-cell {
  font-family: var(--font), 'Noto Naskh Arabic', sans-serif !important}
"""

HELP_LAUNCH = """**Before “Launch on Kaggle”.** Launch pushes the notebook as a new version of `{kernel}` on GPU T4 ×2 with
internet, private (`kaggle kernels push`). Note: Kaggle's API push **does not retain** UI-attached *Add-ons → Secrets*,
so for one-click CLI launches create one **private** Kaggle dataset holding `hf_token.txt` (your fine-grained HF
write token) and enter its slug in **Settings → Kaggle dataset sources** (e.g. `personal-hf-token`). The runner reads
`/kaggle/input/**/hf_token.txt` automatically without printing it. If you prefer *Add-ons → Secrets → `HF_TOKEN`*
without a private dataset, use **Option 1 (Copy settings cell)** or **Option 2 (Download `.ipynb`)** and click
*Save & Run All* on [the kernel on Kaggle](https://www.kaggle.com/code/{kernel}). **A GPU run can sit in `QUEUED`
before starting**; that is normal."""


def _cols(*names) -> pd.DataFrame:
    return pd.DataFrame(columns=list(names))


def _sec(title: str):
    return gr.HTML(f"<div class='ff-sec-label'>{esc(title)}</div>")


def build() -> gr.Blocks:
    s = config.load()
    with gr.Blocks(title="Fatwa Farm") as demo:
        gr.HTML(
            "<div class='ff-hero'>"
            "<div><div class='ff-hero-title'>Fatwa Farm</div>"
            "<div class='ff-hero-sub'>Inspect sources, filter & clean titles, launch Kaggle runs, and review datasets for Daleel</div></div>"
            "<div class='ff-hero-pill'>YouTube / archive.org → Tadqeeq (Kaggle) → Daleel</div>"
            "</div>"
        )
        with gr.Tabs() as tabs:
            # ---------------------------------------------------------------- 1. Datasets
            with gr.Tab("Datasets", id="datasets"):
                with gr.Row(elem_classes=["ff-align-center"]):
                    gr.Markdown("Hugging Face datasets tagged `daleel-fatwas` — Daleel loads all of them.")
                    ds_refresh = gr.Button("↻ Refresh", size="sm", scale=0)
                ds_table = gr.Dataframe(
                    _cols("dataset", "scholar", "mode", "videos done", "runs", "playlists", "last update",
                          "visibility", "size MB"),
                    label="Datasets (click a row to inspect)", interactive=False, wrap=True, max_height=280)
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Selected dataset")
                    ds_pick = gr.Dropdown(label="Dataset", choices=[], allow_custom_value=True,
                                          info="Or click a row above.")
                    ds_md = gr.Markdown()
                    ds_runs = gr.Dataframe(
                        _cols("run_id", "source", "playlist", "positions", "mode", "done", "left_for_next_run",
                              "wall_min", "note", "finished"),
                        label="Runs",
                        column_widths=["17%", "7%", "14%", "7%", "6%", "6%", "8%", "6%", "16%", "13%"],
                        interactive=False, wrap=True, max_height=260)
                    with gr.Row(elem_classes=["ff-align-end"]):
                        ds_run = gr.Dropdown(label="Inspect run quality", choices=[], allow_custom_value=True, scale=4)
                        ds_quality_btn = gr.Button("Show quality", variant="primary", scale=1)
                    ds_quality_md = gr.Markdown()
                    ds_quality = gr.Dataframe(
                        _cols("type", "total", "CORRECT", "FALSE", "NOT_SURE", "UNCHECKED"),
                        label="Quotes found by type (Laya verdicts)", interactive=False)
                    ds_samples = gr.HTML()
                with gr.Accordion("Create a new dataset", open=False):
                    gr.Markdown("Optional: picking *➕ new dataset…* in **New run** creates one automatically too.")
                    with gr.Row():
                        cr_name = gr.Textbox(label="Name", placeholder="aziz-anazi-youtube-fatwas",
                                             info="letters, digits, - _ .")
                        cr_scholar = gr.Textbox(label="Scholar", placeholder="Aziz Farhan Al-Anazi (YouTube)",
                                                info="Daleel shows this as the source")
                    with gr.Row():
                        cr_mode = gr.Radio(["fatwa", "lecture", "auto"], value="auto", label="Mode")
                        cr_thr = gr.Number(value=s["threshold_min"], label="Threshold (min)")
                        cr_slice = gr.Number(value=s["slice_min"], label="Slice (min)")
                        cr_overlap = gr.Number(value=s["overlap_s"], label="Overlap (s)")
                        cr_private = gr.Checkbox(value=True, label="Private")
                    cr_btn = gr.Button("Create dataset", variant="primary")
                    cr_msg = gr.HTML()
                with gr.Accordion("Visibility & danger zone", open=False):
                    with gr.Row(elem_classes=["ff-align-end"]):
                        ds_vis = gr.Radio(["private", "public"], label="Visibility", scale=2)
                        ds_vis_ok = gr.Checkbox(label="Yes, make it public (anyone can download)", scale=2)
                        ds_vis_btn = gr.Button("Apply visibility", scale=1)
                    ds_vis_msg = gr.HTML()
                    gr.Markdown("---\n**Delete a run** — removes the run folder and its `dataset.json` entry. "
                                "Type the run id below to confirm.")
                    with gr.Row(elem_classes=["ff-align-end"]):
                        ds_del_typed = gr.Textbox(label="Type the exact run id selected above", scale=3)
                        ds_del_btn = gr.Button("Delete run", variant="stop", scale=1)
                    ds_del_msg = gr.HTML()

            # ---------------------------------------------------------------- 2. New run
            with gr.Tab("New run", id="newrun"):
                pl_state = gr.State(None)
                an_state = gr.State(None)
                est_state = gr.State(None)

                # Step 1: Source bar
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("1 · Source")
                    with gr.Row(elem_classes=["ff-align-end"]):
                        nr_url = gr.Textbox(
                            label="YouTube playlist / channel or archive.org URL", scale=6,
                            placeholder="https://www.youtube.com/playlist?list=…  ·  https://archive.org/details/<item>")
                        nr_refresh = gr.Checkbox(label="Fetch again", value=False, scale=1)
                        nr_fetch = gr.Button("Fetch", variant="primary", scale=1)
                    nr_head = gr.Markdown("Paste a URL and press **Fetch**.")
                with gr.Accordion("archive.org: groups (ZIPs / folders)", open=True, visible=False) as nr_arch:
                    with gr.Row(elem_classes=["ff-align-end"]):
                        nr_groups = gr.Dropdown([], value=[], multiselect=True, allow_custom_value=True, scale=4,
                                                label="GROUPS (empty = all)",
                                                info="positions START/END count inside chosen groups")
                        nr_incvid = gr.Checkbox(value=False, scale=1, label="INCLUDE_VIDEO",
                                                info="include video-only files (re-lists)")
                    nr_groups_df = gr.Dataframe(EMPTY_GROUPS, label="Groups (durations estimated from file sizes)",
                                                column_widths=["58%", "14%", "14%", "14%"], interactive=False,
                                                wrap=True, max_height=240)

                # Step 2: Configure (left) & Live Preview (right)
                with gr.Row():
                    with gr.Column(scale=5):
                        with gr.Group(elem_classes=["ff-card-box"]):
                            _sec("2 · Destination")
                            nr_dataset = gr.Dropdown(label="Dataset", choices=[("➕ new dataset…", NEW_DATASET)],
                                                     allow_custom_value=True,
                                                     info="Pick an existing dataset or “➕ new dataset…”")
                            with gr.Row():
                                nr_new_name = gr.Textbox(label="New dataset name", visible=False,
                                                         placeholder="aziz-anazi-youtube-fatwas")
                                nr_new_scholar = gr.Textbox(label="Scholar (Daleel source)", visible=False,
                                                            placeholder="Aziz Farhan Al-Anazi (YouTube)")

                        with gr.Group(elem_classes=["ff-card-box"]):
                            _sec("3 · Filter videos")
                            with gr.Row():
                                nr_min_min = gr.Number(value=0, label="Min duration (min)",
                                                       info="e.g. 1 (0 = no min)")
                                nr_max_min = gr.Number(value=0, label="Max duration (min)",
                                                       info="e.g. 3 (0 = no max)")
                            with gr.Row():
                                nr_start = gr.Number(value=0, precision=0, label="Start position",
                                                     info="1-based (0 = first)")
                                nr_end = gr.Number(value=0, precision=0, label="End position",
                                                   info="inclusive (0 = last)")

                        with gr.Group(elem_classes=["ff-card-box"]):
                            _sec("4 · Mode & slicing")
                            nr_mode = gr.Radio(["fatwa", "lecture", "auto"], value=s["default_mode"], label="MODE",
                                               info="fatwa: skip long · lecture: slice all · auto: slice long only")
                            with gr.Row():
                                nr_thr = gr.Number(value=s["threshold_min"], label="Threshold (min)",
                                                   info="longer = lecture")
                                nr_slice = gr.Dropdown(SLICE_CHOICES, value=f"{s['slice_min']:g}", label="Slice (min)",
                                                       allow_custom_value=True, info="passage length")
                                nr_overlap = gr.Number(value=s["overlap_s"], label="Overlap (s)",
                                                       info="shared edge")

                        with gr.Group(elem_classes=["ff-card-box"]):
                            _sec("5 · Title cleaning")
                            nr_phrases = gr.Textbox(
                                label="Phrases to strip (one per line)", lines=3, elem_classes=["ff-bidi"],
                                placeholder="الشيخ عزيز فرحان العنزي\nSheikh Aziz Farhan Al-Anazi",
                                info="Plain text, one phrase per line — adjacent -, _, | are cleaned automatically")
                            with gr.Row(elem_classes=["ff-align-end"]):
                                nr_strip = gr.Textbox(
                                    label="Extra regex (optional)", scale=4, elem_classes=["ff-bidi"],
                                    placeholder=r"\s*-\s*سلسلة الهدى والنور.*$")
                                nr_apply_btn = gr.Button("Update preview", size="sm", scale=1)

                        with gr.Accordion("Kaggle & performance settings", open=False):
                            with gr.Row():
                                nr_limit = gr.Number(value=0, precision=0, label="LIMIT",
                                                     info="0 = all; e.g. 40 for a trial")
                                nr_budget = gr.Number(value=10.0, label="BUDGET_H",
                                                      info="stop starting downloads after")
                            with gr.Row():
                                nr_dl = gr.Number(value=8, precision=0, label="DOWNLOAD_WORKERS",
                                                  info="YouTube only (archive: 6)")
                                nr_asr = gr.Number(value=2, precision=0, label="ASR_PER_GPU")
                                nr_cons = gr.Number(value=2, precision=0, label="CONSUMERS_PER_SERVER")
                            nr_live = gr.Checkbox(value=True, label="LIVE (upload progress snapshots for Runs tab)")

                    with gr.Column(scale=7):
                        nr_counts = gr.HTML("<div class='ff-note ff-info'>Fetch a playlist or archive.org URL to see counts, duration distribution, title preview, and Kaggle estimate.</div>")
                        with gr.Tabs():
                            with gr.Tab("Overview & Estimate"):
                                nr_est = gr.HTML()
                                nr_hist = gr.BarPlot(EMPTY_HIST, x="bin", y="videos",
                                                     label="Duration distribution (matching new videos)",
                                                     sort=[b[2] for b in playlist.HIST_BINS], height=230)
                                nr_fits = gr.HTML()
                            with gr.Tab("Title Cleaning Preview"):
                                with gr.Row(elem_classes=["ff-align-end"]):
                                    nr_preview_n = gr.Dropdown(PREVIEW_CHOICES, value="15", label="Rows to show", scale=1)
                                    nr_preview_filter = gr.Dropdown(PREVIEW_FILTERS, value="All", label="Show", scale=1)
                                    nr_preview_info = gr.HTML(
                                        "<div class='ff-preview-meta'>Fetch a source to preview titles.</div>")
                                nr_titles = gr.Dataframe(
                                    _cols("position", "min", "raw", "cleaned"),
                                    column_widths=["8%", "8%", "42%", "42%"],
                                    label="Raw → Cleaned titles", interactive=False, wrap=True, max_height=540)
                            with gr.Tab("Long Videos"):
                                nr_long = gr.Dataframe(
                                    _cols("position", "id", "title", "minutes", "slices"),
                                    label="Videos longer than THRESHOLD_MIN", interactive=False, wrap=True,
                                    max_height=460)

                # Step 3: Start the run
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("6 · Start the run on Kaggle")
                    with gr.Row():
                        with gr.Column():
                            gr.Markdown("**Option 1 · Copy settings cell** *(recommended)*\nPaste into cell 1 of your Kaggle notebook, then *Save & Run All*.")
                            nr_cell_btn = gr.Button("Generate settings cell", variant="primary")
                        with gr.Column():
                            gr.Markdown("**Option 2 · Download `.ipynb`**\nImport the full 2-cell notebook directly on Kaggle.")
                            nr_nb_btn = gr.Button("Download full notebook")
                            nr_nb_file = gr.File(label="Notebook", interactive=False, visible=False)
                        with gr.Column():
                            gr.Markdown("**Option 3 · Launch via Kaggle CLI**")
                            nr_launch_ok = gr.Checkbox(label="HF_TOKEN dataset is set in Settings (or running via UI)")
                            nr_launch = gr.Button("Launch on Kaggle", variant="stop", interactive=False)
                    nr_cell = gr.Code(language="python", label="Settings cell (use copy icon at top right)",
                                      interactive=False, lines=14, visible=False)
                    nr_launch_msg = gr.HTML()
                    with gr.Accordion("Help: Kaggle launch & HF_TOKEN setup", open=False):
                        gr.Markdown(HELP_LAUNCH.format(kernel=s["kaggle_kernel"]))

            # ---------------------------------------------------------------- 3. Runs
            with gr.Tab("Runs", id="runs") as runs_tab:
                with gr.Row(elem_classes=["ff-align-center"]):
                    gr.Markdown("Runs launched from here and runs published in your datasets.")
                    rn_refresh = gr.Button("↻ Refresh list", size="sm", scale=0)
                rn_table = gr.Dataframe(
                    _cols("where", "dataset", "run id", "started", "status", "done", "left for next run", "note"),
                    column_widths=["10%", "16%", "20%", "11%", "8%", "6%", "8%", "21%"],
                    label="Run history", interactive=False, wrap=True, max_height=300)
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Inspect or continue a run")
                    with gr.Row(elem_classes=["ff-align-end"]):
                        rn_pick = gr.Dropdown(label="Run", choices=[], allow_custom_value=True, scale=4)
                        rn_check = gr.Button("Check progress", variant="primary", scale=1)
                        rn_auto = gr.Checkbox(label="Auto-refresh (60 s)", scale=1)
                    rn_live = gr.HTML()
                    with gr.Row():
                        rn_continue = gr.Button("Continue this run (prefill New run)")
                        rn_output = gr.Button("Fetch output (Kaggle logs + files)")
                    rn_out = gr.HTML()
                timer = gr.Timer(60, active=False)

            # ---------------------------------------------------------------- 4. Daleel
            with gr.Tab("Daleel", id="daleel") as daleel_tab:
                dl_status = gr.HTML()
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Loaded datasets")
                    with gr.Row(elem_classes=["ff-align-center"]):
                        gr.Markdown("Order Daleel loads datasets (`new_rows` excludes duplicate links; `excluded` = hidden in Review).")
                        dl_refresh = gr.Button("↻ Refresh", size="sm", scale=0)
                        dl_sync = gr.Button("Sync now", variant="primary", size="sm", scale=0)
                    dl_table = gr.Dataframe(
                        _cols("folder", "origin", "repo", "run", "rows", "new_rows", "source", "embeddings", "excluded"),
                        interactive=False,
                        column_widths=["27%", "6%", "17%", "15%", "6%", "7%", "10%", "6%", "6%"],
                        wrap=True, max_height=300)
                    dl_sync_msg = gr.HTML()
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Test search (first stage: embeddings, ~3 GB RAM on CPU)")
                    with gr.Row(elem_classes=["ff-align-end"]):
                        dl_q = gr.Textbox(label="Question", rtl=True, scale=4, placeholder="ما حكم العقيقة؟")
                        dl_ds = gr.Dropdown(label="Dataset", choices=[("All datasets", ALL_DATASETS)],
                                            allow_custom_value=True, scale=2)
                        dl_k = gr.Slider(1, 30, value=8, step=1, label="Results", scale=1)
                    with gr.Row():
                        dl_go = gr.Button("Search", variant="primary")
                        dl_stop = gr.Button("Stop search model")
                    dl_results = gr.HTML()

            # ---------------------------------------------------------------- 5. Review
            with gr.Tab("Review", id="review"):
                rv_keys = gr.State([])
                rv_cur = gr.State(None)
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Dataset & filters")
                    with gr.Row(elem_classes=["ff-align-end"]):
                        rv_ds = gr.Dropdown(label="Dataset", choices=[], allow_custom_value=True, scale=2)
                        rv_run = gr.Dropdown(label="Run", choices=[], allow_custom_value=True, scale=3)
                        rv_load = gr.Button("Load", variant="primary", scale=1)
                    with gr.Row():
                        rv_text = gr.Textbox(label="Search text / video id", rtl=True, scale=3,
                                             placeholder="كلمة أو رقم فيديو")
                        rv_type = gr.Dropdown([ANY, "QURAN", "HADITH"], value=ANY, label="Quote type", scale=1)
                        rv_verdict = gr.Dropdown([ANY, "CORRECT", "FALSE", "NOT_SURE", "UNCHECKED"], value=ANY,
                                                 label="Laya verdict", scale=1)
                        rv_excl = gr.Dropdown(["Show all", "Only excluded", "Hide excluded"], value="Show all",
                                              label="Excluded", scale=1)
                    with gr.Row():
                        rv_has = gr.Checkbox(label="Only with quotes")
                        rv_mism = gr.Checkbox(label="Only title/answer mismatch")
                        rv_sparse = gr.Checkbox(label="Only sparse (< 1 word/s)")
                with gr.Row(elem_classes=["ff-align-center"]):
                    rv_prev = gr.Button("◀ Previous", size="sm", scale=0)
                    rv_page = gr.Number(value=1, precision=0, label="Page", scale=0, min_width=90)
                    rv_next = gr.Button("Next ▶", size="sm", scale=0)
                    rv_info = gr.Markdown()
                rv_table = gr.Dataframe(
                    _cols(*REVIEW_COLS), interactive=False,
                    column_widths=["44%", "8%", "8%", "8%", "7%", "7%", "9%", "9%"], wrap=True, max_height=380,
                    label="Fatwas / passages (click a row to inspect)")
                with gr.Row():
                    with gr.Column(scale=3):
                        rv_head = gr.HTML()
                        rv_answer = gr.HTML()
                    with gr.Column(scale=2):
                        rv_player = gr.HTML(player_html(None))
                        with gr.Group(elem_classes=["ff-card-box"]):
                            rv_reason = gr.Textbox(label="Exclusion reason", placeholder="wrong title / music / …")
                            with gr.Row():
                                rv_exclude = gr.Button("Exclude from Daleel", variant="stop")
                                rv_include = gr.Button("Include again")
                            rv_msg = gr.HTML()
                rv_findings = gr.Dataframe(
                    _cols("type", "ref", "verdict", "boundary", "at", "spoken"),
                    label="Detected quotes (click a row to jump in player)", interactive=False, wrap=True)
                with gr.Accordion("Raw Whisper transcript", open=False):
                    rv_transcript = gr.Textbox(show_label=False, lines=8, rtl=True, interactive=False)

            # ---------------------------------------------------------------- 6. Settings
            with gr.Tab("Settings", id="settings") as settings_tab:
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Accounts & tokens")
                    st_hf = gr.HTML()
                    with gr.Row(elem_classes=["ff-align-end"]):
                        st_token = gr.Textbox(
                            label="Hugging Face write token", type="password", scale=4,
                            placeholder="hf_… (saved in ~/.config/tadqeeq-platform/settings.json, mode 600)")
                        st_token_btn = gr.Button("Save token", variant="primary", scale=1)
                        st_token_clear = gr.Button("Remove", scale=1)
                    st_kaggle = gr.HTML()
                    st_check = gr.Button("↻ Check accounts", size="sm")
                with gr.Group(elem_classes=["ff-card-box"]):
                    _sec("Paths & defaults")
                    vals = settings_values()
                    with gr.Row():
                        st_daleel = gr.Textbox(vals[0], label="Daleel repo folder")
                        st_daleel_url = gr.Textbox(vals[1], label="Daleel URL")
                        st_device = gr.Radio(["cpu", "cuda"], value=vals[2], label="Search model device",
                                             info="cuda needs ~1.2 GB VRAM")
                    with gr.Row():
                        st_kernel = gr.Textbox(vals[3], label="Kaggle kernel (user/slug)")
                        st_ds_sources = gr.Textbox(vals[11], label="Kaggle dataset sources (optional)",
                                                   placeholder="personal-hf-token, cookies-dataset",
                                                   info="Private Kaggle datasets attached on Launch (e.g. hf_token.txt / cookies.txt)")
                        st_default_ds = gr.Textbox(vals[4], label="Default dataset")
                    with gr.Row():
                        st_mode = gr.Radio(["fatwa", "lecture", "auto"], value=vals[5], label="Default mode")
                        st_thr = gr.Number(vals[6], label="Default THRESHOLD_MIN")
                        st_slice = gr.Number(vals[7], label="Default SLICE_MIN")
                        st_overlap = gr.Number(vals[8], label="Default OVERLAP_S")
                    with gr.Row():
                        st_weekly = gr.Number(vals[9], label="Weekly GPU hours", info="Kaggle free quota")
                        st_reset = gr.Dropdown(WEEKDAYS, value=vals[10], label="Quota resets on")
                    st_save = gr.Button("Save settings", variant="primary")
                    st_msg = gr.HTML()

        # ============================================================ events
        # Datasets
        def _init():
            ch = dataset_choices()
            default = config.get("default_dataset")
            dflt = default if default in [c[1] for c in ch] else (ch[0][1] if ch else None)
            return (datasets_overview(), gr.update(choices=ch, value=dflt),
                    gr.update(choices=dataset_choices(with_new=True), value=dflt),
                    gr.update(choices=ch, value=dflt), gr.update(choices=dataset_choices(with_all=True),
                                                                 value=ALL_DATASETS))
        demo.load(_init, outputs=[ds_table, ds_pick, nr_dataset, rv_ds, dl_ds])

        def _ds_refresh():
            forget()
            return _init()
        ds_refresh.click(_ds_refresh, outputs=[ds_table, ds_pick, nr_dataset, rv_ds, dl_ds])

        def _ds_row(df, evt: gr.SelectData):
            row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
            return df.iloc[row]["dataset"] if df is not None and row is not None and row < len(df) else gr.update()
        ds_table.select(_ds_row, inputs=ds_table, outputs=ds_pick)
        ds_pick.change(dataset_detail, inputs=ds_pick, outputs=[ds_md, ds_runs, ds_run, ds_vis])
        ds_quality_btn.click(run_quality, inputs=[ds_pick, ds_run], outputs=[ds_quality_md, ds_quality, ds_samples])
        ds_vis_btn.click(set_visibility, inputs=[ds_pick, ds_vis, ds_vis_ok], outputs=[ds_vis_msg, ds_table])
        ds_del_btn.click(delete_run, inputs=[ds_pick, ds_run, ds_del_typed],
                         outputs=[ds_del_msg, ds_runs, ds_run, ds_table])
        cr_btn.click(create_dataset, inputs=[cr_name, cr_scholar, cr_mode, cr_thr, cr_slice, cr_overlap, cr_private],
                     outputs=[cr_msg, ds_table, ds_pick])

        # New run
        form_inputs = [nr_url, nr_dataset, nr_new_name, nr_new_scholar, nr_start, nr_end, nr_mode, nr_thr, nr_slice,
                       nr_overlap, nr_strip, nr_limit, nr_budget, nr_dl, nr_asr, nr_cons, nr_live, nr_groups, nr_incvid,
                       nr_min_min, nr_max_min, nr_phrases, nr_preview_n, nr_preview_filter]
        an_outputs = [nr_counts, nr_hist, nr_long, nr_fits, nr_titles, nr_est, an_state, est_state]
        an_kw = dict(fn=analyze_form, inputs=[pl_state, *form_inputs], outputs=an_outputs,
                     trigger_mode="always_last", concurrency_limit=1, concurrency_id="analyze",
                     show_progress="minimal")
        pv_kw = dict(fn=preview_info_html, inputs=an_state, outputs=nr_preview_info, show_progress="hidden")
        fetch_kw = dict(fn=fetch_playlist, inputs=[nr_url, nr_refresh, nr_incvid, nr_groups],
                        outputs=[nr_head, pl_state, nr_arch, nr_groups, nr_groups_df], concurrency_limit=1,
                        concurrency_id="fetch")
        nr_fetch.click(**fetch_kw).then(**an_kw).then(**pv_kw)
        nr_url.submit(**fetch_kw).then(**an_kw).then(**pv_kw)
        nr_incvid.input(**fetch_kw).then(**an_kw).then(**pv_kw)     # video files change the listing: list again
        nr_groups.input(**an_kw).then(**pv_kw)
        nr_apply_btn.click(**an_kw).then(**pv_kw)
        nr_dataset.input(dataset_defaults, inputs=nr_dataset,
                         outputs=[nr_new_name, nr_new_scholar, nr_mode, nr_thr, nr_slice, nr_overlap])
        nr_dataset.change(lambda c: (gr.update(visible=c == NEW_DATASET), gr.update(visible=c == NEW_DATASET)),
                          inputs=nr_dataset, outputs=[nr_new_name, nr_new_scholar])
        for comp in (nr_dataset, nr_mode, nr_slice, nr_live, nr_preview_n, nr_preview_filter):
            comp.change(**an_kw).then(**pv_kw)
        for comp in (nr_start, nr_end, nr_min_min, nr_max_min, nr_thr, nr_overlap, nr_strip, nr_new_name, nr_limit,
                     nr_budget, nr_dl, nr_asr, nr_cons):
            comp.blur(**an_kw).then(**pv_kw)
            comp.submit(**an_kw).then(**pv_kw)
        nr_phrases.blur(**an_kw).then(**pv_kw)
        nr_cell_btn.click(lambda *v: gr.Code(make_cell(*v), visible=True), inputs=form_inputs, outputs=nr_cell)
        nr_nb_btn.click(lambda *v: gr.File(make_notebook_file(*v), visible=True), inputs=form_inputs,
                        outputs=nr_nb_file)
        nr_launch_ok.change(lambda ok: gr.update(interactive=bool(ok)), inputs=nr_launch_ok, outputs=nr_launch)
        nr_launch.click(launch_run, inputs=[est_state, nr_launch_ok, *form_inputs], outputs=nr_launch_msg)

        # Runs
        runs_tab.select(runs_overview, outputs=[rn_table, rn_pick])
        rn_refresh.click(lambda: runs_overview(True), outputs=[rn_table, rn_pick])
        rn_check.click(run_progress, inputs=rn_pick, outputs=rn_live)
        rn_pick.change(run_progress, inputs=rn_pick, outputs=rn_live)
        rn_auto.change(lambda on: gr.Timer(active=bool(on)), inputs=rn_auto, outputs=timer)
        timer.tick(run_progress, inputs=rn_pick, outputs=rn_live, show_progress="hidden")
        rn_continue.click(continue_run, inputs=rn_pick,
                          outputs=[tabs, nr_url, nr_dataset, nr_start, nr_end, nr_mode, nr_thr, nr_slice, nr_overlap,
                                   nr_strip, nr_limit, nr_groups, nr_incvid, nr_min_min, nr_max_min, nr_phrases]
                          ).then(**fetch_kw).then(**an_kw).then(**pv_kw)
        rn_output.click(fetch_output, inputs=rn_pick, outputs=rn_out)

        # Daleel
        daleel_tab.select(daleel_overview, outputs=[dl_table, dl_status])
        dl_refresh.click(daleel_overview, outputs=[dl_table, dl_status])
        dl_sync.click(daleel_sync, outputs=[dl_sync_msg, dl_table, dl_status], concurrency_limit=1,
                      concurrency_id="heavy")
        dl_go.click(daleel_search, inputs=[dl_q, dl_ds, dl_k], outputs=[dl_results, dl_status], concurrency_limit=1,
                    concurrency_id="heavy")
        dl_q.submit(daleel_search, inputs=[dl_q, dl_ds, dl_k], outputs=[dl_results, dl_status], concurrency_limit=1,
                    concurrency_id="heavy")
        dl_stop.click(daleel_stop, outputs=dl_status)

        # Review
        filt = [rv_has, rv_type, rv_verdict, rv_mism, rv_excl, rv_sparse, rv_text]
        pg_out = [rv_table, rv_keys, rv_page, rv_info]
        rv_ds.change(review_runs, inputs=rv_ds, outputs=rv_run)
        rv_load.click(review_page, inputs=[rv_ds, rv_run, rv_page, *filt], outputs=pg_out)
        rv_page.submit(review_page, inputs=[rv_ds, rv_run, rv_page, *filt], outputs=pg_out)
        for comp in filt:
            (comp.submit if isinstance(comp, gr.Textbox) else comp.input)(
                review_first_page, inputs=[rv_ds, rv_run, *filt], outputs=pg_out)
        rv_prev.click(review_prev_page, inputs=[rv_ds, rv_run, rv_page, *filt], outputs=pg_out)
        rv_next.click(review_next_page, inputs=[rv_ds, rv_run, rv_page, *filt], outputs=pg_out)
        rv_table.select(review_open, inputs=[rv_ds, rv_run, rv_keys],
                        outputs=[rv_cur, rv_head, rv_player, rv_answer, rv_findings, rv_transcript, rv_reason])
        rv_findings.select(review_jump, inputs=rv_cur, outputs=rv_player)
        rv_exclude.click(lambda d, r, c, why: review_set_excluded(d, r, c, True, why),
                         inputs=[rv_ds, rv_run, rv_cur, rv_reason], outputs=[rv_msg, rv_head])
        rv_include.click(lambda d, r, c, why: review_set_excluded(d, r, c, False, why),
                         inputs=[rv_ds, rv_run, rv_cur, rv_reason], outputs=[rv_msg, rv_head])

        # Settings
        settings_tab.select(settings_status, outputs=[st_hf, st_kaggle])
        st_check.click(settings_status, outputs=[st_hf, st_kaggle])
        st_token_btn.click(save_token, inputs=st_token, outputs=[st_token, st_hf])
        st_token.submit(save_token, inputs=st_token, outputs=[st_token, st_hf])
        st_token_clear.click(clear_token, outputs=[st_token, st_hf])
        st_save.click(save_settings, inputs=[st_daleel, st_daleel_url, st_device, st_kernel, st_default_ds, st_mode,
                                             st_thr, st_slice, st_overlap, st_weekly, st_reset, st_ds_sources],
                      outputs=st_msg)
    return demo


def main() -> None:
    demo = build()
    demo.queue(default_concurrency_limit=4)
    demo.launch(server_name=os.environ.get("GRADIO_SERVER_NAME", "127.0.0.1"),
                server_port=int(os.environ.get("GRADIO_SERVER_PORT", "7870")),
                theme=THEME, css=CSS, show_error=True, inbrowser=False,
                allowed_paths=[str(config.cache_dir("notebooks"))])


if __name__ == "__main__":
    main()
