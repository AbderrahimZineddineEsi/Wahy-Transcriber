"""How long a run will take on Kaggle, how many sessions and GPU hours it needs, and how big it gets.

The model is a pipeline whose stages run in parallel (fatwa_farm.py), so the farm's wall time is the slowest stage:

    download   YouTube: videos x (s/video + s/audio-minute) / DOWNLOAD_WORKERS
               archive.org: bytes / aggregate MB/s (the farm's own 6 workers) + a small cost per file
    Whisper    audio minutes x real-time factor per worker / (GPUs x effective workers per GPU)
    Tadqeeq    audio minutes x s/audio-minute (import + detect + Laya) / (GPUs x consumers, saturating)

then embeddings for Daleel (rows x texts/row x ms/text, longer texts cost more) and a fixed setup per session.
A Kaggle machine gets blocked by YouTube after about 1,500 downloads, a session is capped at 12 h (BUDGET_H inside
it), so a big playlist needs several sessions; each blocked session also loses the farm's 10-minute pause.
archive.org has no bot check: an archive.org run needs more sessions only for the 12 h cap / BUDGET_H.

`calibrate()` reads every run's summary.json / build.json on the Hub and replaces the defaults (measured on Kaggle
run 1, docs/KAGGLE-RUN-1.md) with what was measured; values that no run measured keep their default. A run whose summary
says `source: archive` calibrates the archive.org download speed (bytes of its done files from its playlist.json /
the summed per-file download seconds over its download workers), never the YouTube one.
Weekly quota: Kaggle gives 30 GPU hours a week; the hours used this week come from the platform's run history.
"""
from __future__ import annotations

import json
import math
import statistics
import time
from datetime import datetime, timedelta, timezone

from . import config, hub

# Kaggle run 1 (T4 x2, 1 Whisper worker per GPU, 1,543 fatwas, 1,003 audio minutes)
DEFAULTS = {
    "download_s_per_video": 5.0,         # median, short fatwas (8 threads ran ahead of Whisper)
    "download_s_per_audio_min": 0.25,    # GUESS for long videos (no lecture measured yet)
    "asr_rtf_per_worker": 0.085,         # Whisper turbo fp16 s/audio s, one worker on a T4
    "second_worker_gain": 0.65,          # each extra worker on a GPU adds this fraction (KAGGLE-RUN-1: 1.5-1.8x for 2)
    "tadqeeq_s_per_audio_min": 1.19,     # import + detect + Laya, (0.9 + 13.5 + 5.5 min) / 1,003 audio min
    "embed_ms_per_text": 48.0,           # Qwen3-Embedding fp32 bs 8 on a T4
    "embed_texts_per_row": 3.0,          # 4,626 texts for 1,543 rows
    "embed_tokens_per_text": 144,        # median tokens of a fatwa row (ms/text scales with tokens above this)
    "setup_min_per_session": 3.0,        # clone + venvs + model loads (1.4 measured) + publish
    "blocked_pause_min": 10.0,           # the farm pauses once on YouTube's bot check before giving up
    "jsonl_kb_per_audio_min": 8.0,       # fatwas.jsonl (words, transcript, findings): 8.0 MB / 1,003 min
    "csv_kb_per_audio_min": 2.6,         # clean.csv: 2.6 MB / 1,003 min
    "embed_kb_per_row": 4.1,             # 1024 fp32
    "logs_kb_per_video": 1.3,            # timings + server logs
    "block_after_downloads": 1500,       # YouTube's bot check on one Kaggle machine (1,526 in run 1)
    "session_cap_h": 12.0,
    "archive_mb_s": 5.0,                 # GUESS: archive.org downloads, all workers together (no archive run measured yet)
    "archive_s_per_file": 1.0,           # GUESS: per file and worker (ZIP local-header read, connection, CRC check)
    "archive_workers": 6,                # fatwa_farm --archive-workers (DOWNLOAD_WORKERS is YouTube only)
}
DEFAULT_SETTINGS = {"GPUS": 2, "ASR_PER_GPU": 2, "DOWNLOAD_WORKERS": 8, "CONSUMERS_PER_SERVER": 2, "BUDGET_H": 10.0,
                    "COOKIES": False}
_CAL_TTL_S = 6 * 3600


def _median(xs: list[float]) -> float | None:
    vals = [x for x in xs if x is not None]
    return statistics.median(vals) if vals else None


def _archive_mb_s(repo: str, rid: str, summary: dict) -> float | None:
    """An archive.org run's aggregate download speed (MB/s): bytes of the files it finished (its playlist.json
    listing x done_ids.txt) / (summed per-file download seconds / its download workers). None when unknown."""
    dl = (summary.get("stages") or {}).get("download_s") or {}
    total_s = 60 * float(dl.get("total_min") or 0)
    workers = int((summary.get("settings") or {}).get("archive_workers") or DEFAULTS["archive_workers"])
    if total_s <= 0:
        return None
    pl = hub._read_json(repo, f"runs/{rid}/tadqeeq/playlist.json", refresh=False) or {}
    p = hub.run_file(repo, rid, "done_ids.txt")
    done = set(p.read_text(encoding="utf-8").split()) if p else set()
    b = sum(int(e.get("bytes") or 0) for e in pl.get("entries") or [] if e.get("id") in done)
    return round(b / 1e6 / (total_s / max(1, workers)), 3) if b else None


def calibrate(refresh: bool = False) -> dict:
    """Measured speeds from every run of every tagged dataset (summary.json: download, Whisper RTF, Tadqeeq;
    build.json: embedding ms/text on a GPU). Returns {"values": {...}, "measured": {key: [run ids]}, "defaults": [...]}.
    Cached 6 h in ~/.cache/tadqeeq-platform/calibration.json; works offline with the defaults."""
    cache = config.cache_dir() / "calibration.json"
    if cache.exists() and not refresh and time.time() - cache.stat().st_mtime < _CAL_TTL_S:
        return json.loads(cache.read_text())
    got: dict[str, list[tuple[float, str]]] = {}

    def add(k: str, v, rid: str) -> None:
        if v is not None:
            got.setdefault(k, []).append((float(v), rid))
    try:
        for repo in hub.list_datasets()["repo"]:
            for rid in hub.run_ids(repo):
                s = hub._read_json(repo, f"runs/{rid}/tadqeeq/summary.json", refresh=False) or {}
                st = s.get("stages") or {}
                if s.get("asr_realtime_factor_per_worker") and (s.get("settings") or {}).get("asr_per_gpu", 1) == 1:
                    add("asr_rtf_per_worker", s["asr_realtime_factor_per_worker"], rid)
                if s.get("source") == "archive":
                    add("archive_mb_s", _archive_mb_s(repo, rid, s), rid)
                elif (st.get("download_s") or {}).get("median_s"):
                    add("download_s_per_video", st["download_s"]["median_s"], rid)
                if s.get("audio_min"):
                    tq = sum((st.get(k) or {}).get("total_min") or 0 for k in ("import_s", "detect_s", "verify_s"))
                    if tq:
                        add("tadqeeq_s_per_audio_min", 60 * tq / s["audio_min"], rid)
                b = hub._read_json(repo, f"runs/{rid}/daleel/build.json", refresh=False) or {}
                if b.get("device") == "cuda" and b.get("encode_ms_per_text") and "T4" in str(b.get("gpu")):
                    add("embed_ms_per_text", b["encode_ms_per_text"], rid)
                    if b.get("n_rows") and b.get("texts_encoded"):
                        add("embed_texts_per_row", (b["texts_encoded"] + b.get("texts_reused", 0)) / b["n_rows"], rid)
    except Exception as e:  # offline or no access: defaults
        got.setdefault("_error", [(0.0, f"{type(e).__name__}")])
    values = dict(DEFAULTS)
    measured = {}
    for k, v in got.items():
        if k in values:
            values[k] = round(_median([x for x, _ in v]), 4)
            measured[k] = [rid for _, rid in v]
    out = {"values": values, "measured": measured, "defaults": [k for k in DEFAULTS if k not in measured],
           "error": got.get("_error", [(0, None)])[0][1]}
    cache.write_text(json.dumps(out, indent=1))
    return out


def week_start(now: datetime | None = None) -> datetime:
    """Start (00:00 UTC) of the current Kaggle quota week."""
    now = now or datetime.now(timezone.utc)
    wd = int(config.get("quota_reset_weekday"))
    d = (now.weekday() - wd) % 7
    return (now - timedelta(days=d)).replace(hour=0, minute=0, second=0, microsecond=0)


def quota(now: datetime | None = None, history: list[dict] | None = None) -> dict:
    """GPU hours left this week: weekly_gpu_h minus the runs launched since week_start (actual hours when known,
    else the estimate made at launch)."""
    from . import kaggle_run
    ws = week_start(now)
    used, runs = 0.0, []
    for r in history if history is not None else kaggle_run.history():
        try:
            t = datetime.fromisoformat(r["launched"])
        except (KeyError, ValueError):
            continue
        if t >= ws:
            h = r.get("gpu_h_actual") if r.get("gpu_h_actual") is not None else r.get("gpu_h_estimated") or 0
            used += float(h)
            runs.append(r.get("run_id"))
    total = float(config.get("weekly_gpu_h"))
    return {"week_start": ws.isoformat(timespec="minutes"), "weekly_gpu_h": total, "used_h": round(used, 2),
            "left_h": round(max(0.0, total - used), 2), "runs_this_week": runs}


def estimate(analysis: dict, settings: dict | None = None, cal: dict | None = None,
             quota_info: dict | None = None) -> dict:
    """Wall time, Kaggle sessions, GPU hours, Daleel rows and MB of a run described by `analysis`
    (playlist.analyze()). `settings` uses the notebook's names (GPUS, ASR_PER_GPU, DOWNLOAD_WORKERS,
    CONSUMERS_PER_SERVER, BUDGET_H, COOKIES); `cal` defaults to calibrate()["values"]. An archive.org analysis
    (`source: "archive"`, with `sizes_b`) uses the archive download model and no YouTube block."""
    st = {**DEFAULT_SETTINGS, **{k: v for k, v in (settings or {}).items() if v is not None}}
    v = {**DEFAULTS, **(cal if cal is not None else calibrate()["values"])}
    c = analysis["counts"]
    durs = analysis.get("durations_s") or []
    n = c["new"]
    audio_min = sum(durs) / 60
    gpus = max(1, int(st["GPUS"]))
    asr_workers = gpus * (1 + max(0, int(st["ASR_PER_GPU"]) - 1) * v["second_worker_gain"])
    archive = analysis.get("source") == "archive"
    if archive:   # bytes-based; a file of unknown size counts as 64 kbps audio
        sizes = list(analysis.get("sizes_b") or [])[:n]
        sizes += [0] * (n - len(sizes))
        total_b = sum(b or (d * 64000 / 8) for b, d in zip(sizes, list(durs) + [0] * n))
        dl_min = (total_b / (v["archive_mb_s"] * 1e6)
                  + n * v["archive_s_per_file"] / max(1, int(v["archive_workers"]))) / 60
    else:
        total_b = 0
        dl_min = (n * v["download_s_per_video"] + audio_min * v["download_s_per_audio_min"]) / max(1, int(st["DOWNLOAD_WORKERS"])) / 60
    asr_min = audio_min * v["asr_rtf_per_worker"] / asr_workers
    tq_min = audio_min * v["tadqeeq_s_per_audio_min"] / 60 / (gpus * min(2.0, 1 + 0.5 * (int(st["CONSUMERS_PER_SERVER"]) - 1)))
    stages = {"download": dl_min, "whisper": asr_min, "tadqeeq": tq_min}
    farm_min = max(stages.values()) + (1.0 if n else 0.0)     # + the last video draining through
    rows = c["rows_to_daleel"]
    tokens = v["embed_tokens_per_text"]
    fit = analysis.get("fits") or {}
    if c.get("passages") and fit.get("est_tokens"):
        # passages and short videos together: weight the longer passages' tokens
        tokens = (c["passages"] * fit["est_tokens"] + (rows - c["passages"]) * v["embed_tokens_per_text"]) / max(1, rows)
    embed_min = rows * v["embed_texts_per_row"] * v["embed_ms_per_text"] * max(1.0, tokens / v["embed_tokens_per_text"]) / 1000 / 60

    budget_h = min(float(st["BUDGET_H"]), v["session_cap_h"])
    no_block = archive or st.get("COOKIES")          # archive.org has no bot check
    per_session_videos = n if no_block else v["block_after_downloads"]
    sessions_dl = math.ceil(n / per_session_videos) if n else 0
    sessions_time = math.ceil((farm_min + embed_min) / 60 / max(0.1, budget_h - v["setup_min_per_session"] / 60)) if n else 0
    sessions = max(sessions_dl, sessions_time)
    blocked_sessions = max(0, sessions_dl - 1) if not no_block else 0
    wall_min = farm_min + embed_min + sessions * v["setup_min_per_session"] + blocked_sessions * v["blocked_pause_min"]
    gpu_h = wall_min / 60
    mb = (audio_min * (v["jsonl_kb_per_audio_min"] + v["csv_kb_per_audio_min"] * (2 if c.get("passages") else 1))
          + rows * v["embed_kb_per_row"] + n * v["logs_kb_per_video"]) / 1000
    q = quota_info if quota_info is not None else quota()
    bottleneck = max(stages, key=stages.get) if n else None
    warnings = []
    if n and sessions > 1:
        warnings.append(f"needs {sessions} Kaggle sessions: run the notebook again after each one "
                        f"(the dataset skips what is done)")
    if gpu_h > q["left_h"]:
        warnings.append(f"needs {gpu_h:.1f} GPU h but only {q['left_h']:.1f} h are left this week")
    if fit and not all(fit.get(k, True) for k in ("embed", "rerank", "laya")):
        warnings.append("passages are too long for " + ", ".join(k for k in ("embed", "rerank", "laya") if not fit.get(k)))
    return {
        "source": "archive" if archive else "youtube", "download_gb": round(total_b / 1e9, 2),
        "archive_mb_s": v["archive_mb_s"] if archive else None,
        "videos": n, "audio_h": round(audio_min / 60, 2), "rows_to_daleel": rows,
        "stages_min": {k: round(x, 1) for k, x in stages.items()}, "bottleneck": bottleneck,
        "farm_min": round(farm_min, 1), "embed_min": round(embed_min, 1), "wall_min": round(wall_min, 1),
        "wall_h": round(wall_min / 60, 2), "sessions": sessions,
        "sessions_reason": "YouTube blocks a machine after ~1,500 downloads" if sessions_dl >= sessions_time and sessions > 1
        and not no_block else ("session time budget (12 h cap / BUDGET_H)" if sessions > 1 else ""),
        "gpu_h": round(gpu_h, 2), "mb": round(mb, 1), "quota": q,
        "fits_quota": gpu_h <= q["left_h"], "warnings": warnings, "settings": st,
    }
