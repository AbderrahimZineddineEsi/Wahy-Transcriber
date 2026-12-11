"""The Daleel datasets on the Hugging Face Hub (one dataset repo per dataset, one folder per run; SPEC section 1).

Read functions work with the HF cache login. Write functions (`create_dataset`, `set_private`, `delete_run`,
`set_excluded`) use the write token from the settings file (`config.hf_token()`); the caller (the UI) asks the user to
confirm destructive ones first. Files of a run are downloaded once into `~/.cache/tadqeeq-platform/hf/<owner>__<name>/`
and reused (pass `refresh=True` to fetch them again); small, mutable files (`dataset.json`, `exclusions.json`) are
always fetched fresh.

Format 1 datasets (the first Fawzan one) have no `mode`/`lecture`: `dataset_meta` fills them in (`fatwa`, defaults).
"""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi, hf_hub_download
from huggingface_hub.utils import EntryNotFoundError

from . import config

FORMAT = 2
LECTURE_DEFAULTS = {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}
MODES = ("fatwa", "lecture", "auto")
VERDICTS = ("CORRECT", "FALSE", "NOT_SURE")


def api() -> HfApi:
    return HfApi(token=config.hf_token())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def repo_id(name: str) -> str:
    """'fawzan-youtube-fatwas' -> 'ZenoAbderrahim/fawzan-youtube-fatwas' (the configured HF user)."""
    return name if "/" in name else f"{config.get('hf_user')}/{name}"


def local_dir(repo: str) -> Path:
    return config.cache_dir("hf", repo.replace("/", "__"))


def fetch_file(repo: str, path: str, refresh: bool = False) -> Path | None:
    """Local copy of one file of the dataset repo (None if the repo has no such file). Reuses the copy on disk
    unless `refresh`; offline, falls back to the copy on disk."""
    dest = local_dir(repo) / path
    if dest.exists() and not refresh:
        return dest
    try:
        return Path(hf_hub_download(repo, path, repo_type="dataset", local_dir=local_dir(repo),
                                    token=config.hf_token(), force_download=refresh))
    except EntryNotFoundError:
        return None
    except Exception as e:  # 404 on a file comes in several flavours depending on the hub version
        if "404" in str(e) or "Entry Not Found" in str(e) or "does not exist" in str(e):
            return None
        if dest.exists():
            return dest
        raise


def _read_json(repo: str, path: str, refresh: bool = True):
    p = fetch_file(repo, path, refresh=refresh)
    return json.loads(p.read_text(encoding="utf-8")) if p else None


def list_files(repo: str) -> list[str]:
    return api().list_repo_files(repo, repo_type="dataset")


def run_ids(repo: str, files: list[str] | None = None) -> list[str]:
    """Run folders present in the repo (runs/<run_id>/...), sorted."""
    files = files if files is not None else list_files(repo)
    return sorted({f.split("/")[1] for f in files if f.startswith("runs/") and f.count("/") >= 2})


# ---- dataset.json ---------------------------------------------------------------------------------------------
def normalize_meta(meta: dict | None, repo: str = "") -> dict:
    """Fill format-1 gaps: missing mode = 'fatwa', missing lecture = defaults, on the dataset and on each run."""
    meta = dict(meta or {})
    meta.setdefault("name", repo.split("/")[-1] if repo else "")
    meta.setdefault("scholar", "")
    meta.setdefault("format", 1)
    meta.setdefault("mode", "fatwa")
    meta["lecture"] = {**LECTURE_DEFAULTS, **(meta.get("lecture") or {})}
    runs = []
    for r in meta.get("runs", []):
        r = dict(r)
        r.setdefault("mode", "fatwa" if meta["format"] < 2 else meta["mode"])
        r["lecture"] = {**meta["lecture"], **(r.get("lecture") or {})}
        runs.append(r)
    meta["runs"] = runs
    return meta


def dataset_meta(repo: str) -> dict:
    """dataset.json of `repo`, normalized (see `normalize_meta`). {} -> defaults if the file is missing."""
    return normalize_meta(_read_json(repo, "dataset.json") or {}, repo)


# ---- read -------------------------------------------------------------------------------------------------------
def list_datasets(author: str | None = None) -> pd.DataFrame:
    """Every dataset of `author` (default: the configured HF user) tagged `daleel-fatwas`.
    Columns: repo, private, last_modified, url."""
    s = config.load()
    rows = []
    for d in api().list_datasets(author=author or s["hf_user"], filter=s["hf_tag"]):
        rows.append({"repo": d.id, "private": bool(d.private),
                     "last_modified": str(d.last_modified or "")[:19],
                     "url": f"https://huggingface.co/datasets/{d.id}"})
    return pd.DataFrame(rows, columns=["repo", "private", "last_modified", "url"])


def dataset_info(repo: str) -> dict:
    """Everything the Datasets tab shows about one dataset:
    {repo, url, private, tags, size_mb, meta (dataset.json, normalized), runs (DataFrame), counts}."""
    info = api().dataset_info(repo, files_metadata=True)
    meta = dataset_meta(repo)
    size = sum((s.size or 0) for s in info.siblings or [])
    files = [s.rfilename for s in info.siblings or []]
    in_meta = {r["run_id"] for r in meta["runs"]}
    kind = config.kaggle_module("sources").kind
    runs = pd.DataFrame([{
        "run_id": r["run_id"], "source": r.get("source") or kind(r.get("playlist") or ""),
        "playlist": r.get("playlist_title") or r.get("playlist") or "",
        "positions": f"{r.get('start') or 1}–{r.get('end') or 'end'}", "mode": r.get("mode"),
        "done": r.get("done", 0), "left_for_next_run": r.get("left_for_next_run") or 0,
        "wall_min": r.get("wall_min"), "note": r.get("note", ""), "finished": r.get("finished", ""),
    } for r in meta["runs"]], columns=["run_id", "source", "playlist", "positions", "mode", "done", "left_for_next_run",
                                     "wall_min", "note", "finished"])
    orphans = [r for r in run_ids(repo, files) if r not in in_meta]   # folders without a dataset.json entry
    return {
        "repo": repo, "url": f"https://huggingface.co/datasets/{repo}", "private": bool(info.private),
        "tags": [t for t in (info.tags or []) if ":" not in t], "size_mb": round(size / 1e6, 1),
        "meta": meta, "runs": runs,
        "counts": {"runs": len(meta["runs"]), "fatwas": int(sum(r.get("done", 0) for r in meta["runs"])),
                   "files": len(files), "orphan_run_folders": orphans,
                   "live": sorted(f[5:-5] for f in files if f.startswith("live/") and f.endswith(".json"))},
    }


def done_ids(repo: str, refresh: bool = False) -> set[str]:
    """Union of runs/*/done_ids.txt: the videos this dataset already has (a later run skips them)."""
    out: set[str] = set()
    for f in list_files(repo):
        if f.startswith("runs/") and f.endswith("/done_ids.txt"):
            p = fetch_file(repo, f, refresh=refresh)
            if p:
                out |= set(p.read_text(encoding="utf-8").split())
    return out


def all_done_ids(refresh: bool = False) -> dict[str, list[str]]:
    """video id -> the datasets that have it, over every tagged dataset."""
    out: dict[str, list[str]] = defaultdict(list)
    for repo in list_datasets()["repo"]:
        for vid in done_ids(repo, refresh=refresh):
            out[vid].append(repo)
    return dict(out)


def done_keys(repo: str, refresh: bool = False) -> set[str]:
    """The title keys of everything `repo` has (what dataset_hub.done_keys gives the farm, through the platform's
    file cache): runs/<run>/done_keys.txt, or, for a run from before it existed, sources.title_key of the titles in
    its tadqeeq/fatwas.jsonl (computed once and kept next to the cached file)."""
    tk = config.kaggle_module("sources").title_key
    files = list_files(repo)
    keys: set[str] = set()
    for r in run_ids(repo, files):
        kf, ff = f"runs/{r}/done_keys.txt", f"runs/{r}/tadqeeq/fatwas.jsonl"
        if kf in files:
            p = fetch_file(repo, kf, refresh=refresh)
            if p:
                keys |= set(p.read_text(encoding="utf-8").split())
        elif ff in files:
            memo = local_dir(repo) / "runs" / r / "done_keys.from_titles.txt"
            if memo.exists() and not refresh:
                keys |= set(memo.read_text(encoding="utf-8").split())
                continue
            p = fetch_file(repo, ff, refresh=refresh)
            if not p:
                continue
            got = []
            with p.open(encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        k = tk(json.loads(line).get("title"))
                        if k:
                            got.append(k)
            memo.parent.mkdir(parents=True, exist_ok=True)
            memo.write_text("\n".join(dict.fromkeys(got)) + "\n", encoding="utf-8")
            keys |= set(got)
    return keys


def exclusions(repo: str) -> dict:
    """exclusions.json: {"links": {link: {"reason", "at"}}} (empty when the dataset has none yet)."""
    d = _read_json(repo, "exclusions.json") or {}
    d.setdefault("links", {})
    return d


def run_file(repo: str, run_id: str, rel: str, refresh: bool = False) -> Path | None:
    """runs/<run_id>/<rel>, downloaded once into the platform cache."""
    return fetch_file(repo, f"runs/{run_id}/{rel}", refresh=refresh)


def read_jsonl(path: Path | None) -> list[dict]:
    if not path:
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_stats(repo: str, run_id: str, refresh: bool = False) -> dict:
    """Quality numbers of one run (docs/KAGGLE-RUN-1.md's table): fatwas, audio minutes, fatwas with a finding, findings
    and Laya verdicts by type, words per second (p5 / median), very sparse transcripts, title/answer mismatch flags,
    passages (lecture runs), the farm's counts and wall time. Downloads and caches the run's files."""
    rows = read_jsonl(run_file(repo, run_id, "tadqeeq/fatwas.jsonl", refresh))
    passages = run_file(repo, run_id, "tadqeeq/passages.jsonl", refresh)
    summary = _read_json(repo, f"runs/{run_id}/tadqeeq/summary.json", refresh=refresh) or {}
    build = (_read_json(repo, f"runs/{run_id}/daleel/build.json", refresh=refresh)
             or _read_json(repo, f"runs/{run_id}/daleel/metadata.json", refresh=refresh) or {})
    by_type: dict[str, Counter] = defaultdict(Counter)
    with_finding, wps, audio_s = 0, [], 0.0
    for r in rows:
        f = r.get("findings") or []
        with_finding += bool(f)
        for x in f:
            v = (x.get("laya") or {}).get("verdict") or "UNCHECKED"
            by_type[x.get("type", "?")][v] += 1
            by_type[x.get("type", "?")]["total"] += 1
        dur = float(r.get("audio_s") or r.get("duration_s") or 0)
        audio_s += dur
        n_words = len(r["words"]) if r.get("words") else len((r.get("transcript") or "").split())
        if dur > 0:
            wps.append(n_words / dur)
    wps.sort()
    mismatch = None
    csv = run_file(repo, run_id, "daleel/clean.csv", refresh)
    n_rows = None
    if csv:
        df = pd.read_csv(csv, usecols=lambda c: c in ("links", "title_mismatch"))
        n_rows = len(df)
        if "title_mismatch" in df:
            mismatch = int(df["title_mismatch"].astype(str).str.lower().eq("true").sum())
    return {
        "repo": repo, "run_id": run_id, "fatwas": len(rows), "audio_min": round(audio_s / 60, 1),
        "with_finding": with_finding, "with_finding_pct": round(100 * with_finding / len(rows), 1) if rows else 0,
        "findings": {t: dict(c) for t, c in sorted(by_type.items())},
        "findings_table": pd.DataFrame([{"type": t, "total": c["total"], **{v: c.get(v, 0) for v in (*VERDICTS, "UNCHECKED")}}
                                        for t, c in sorted(by_type.items())]),
        "words_per_s": {"p5": round(wps[len(wps) // 20], 2) if wps else None,
                        "median": round(statistics.median(wps), 2) if wps else None},
        "sparse_lt_1wps": sum(1 for x in wps if x < 1.0),
        "mismatch_flags": mismatch if mismatch is not None else build.get("n_mismatch"),
        "daleel_rows": n_rows if n_rows is not None else build.get("n_rows"),
        "passages": len(read_jsonl(passages)) if passages else 0,
        "counts": summary.get("counts"), "left_for_next_run": summary.get("left_for_next_run"),
        "youtube_blocked": summary.get("youtube_blocked"), "wall_min": summary.get("wall_min"),
        "notebook_minutes": summary.get("notebook_minutes"),
    }


# ---- write (need a write token) ---------------------------------------------------------------------------------
def _readme(repo: str, meta: dict) -> str:
    return config.kaggle_module("dataset_hub").readme(repo, meta)


def _commit(repo: str, ops: list, message: str) -> None:
    api().create_commit(repo, repo_type="dataset", operations=ops, commit_message=message)


def _meta_ops(repo: str, meta: dict) -> list:
    return [CommitOperationAdd("dataset.json", json.dumps(meta, ensure_ascii=False, indent=1).encode()),
            CommitOperationAdd("README.md", _readme(repo, meta).encode())]


def create_dataset(name: str, scholar: str, mode: str = "auto", lecture: dict | None = None,
                   private: bool = True) -> dict:
    """A new, empty format-2 dataset (dataset.json + README tagged daleel-fatwas). Fails if it already exists.
    `scholar` becomes Daleel's `source` for every row."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not scholar.strip():
        raise ValueError("give the scholar's name (Daleel shows it as the source)")
    repo = repo_id(name)
    a = api()
    if a.repo_exists(repo, repo_type="dataset"):
        raise FileExistsError(f"{repo} already exists")
    meta = {"name": repo.split("/")[1], "scholar": scholar.strip(), "format": FORMAT, "created": _now(),
            "mode": mode, "lecture": {**LECTURE_DEFAULTS, **(lecture or {})}, "runs": []}
    a.create_repo(repo, repo_type="dataset", private=private)
    _commit(repo, _meta_ops(repo, meta), "New Daleel dataset (Fatwa Farm platform)")
    return {"repo": repo, "url": f"https://huggingface.co/datasets/{repo}", "meta": meta}


def set_private(repo: str, private: bool) -> dict:
    api().update_repo_settings(repo, private=private, repo_type="dataset")
    return {"repo": repo, "private": private}


def delete_run(repo: str, run_id: str) -> dict:
    """Remove runs/<run_id>/ (and live/<run_id>.json) and the run's dataset.json entry; regenerate the README.
    Irreversible on the Hub's main branch (history keeps it): the caller asks the user to confirm first."""
    if not run_id or "/" in run_id or run_id in (".", ".."):
        raise ValueError(f"bad run id {run_id!r}")
    files = list_files(repo)
    meta = dataset_meta(repo)
    ops: list = []
    if any(f.startswith(f"runs/{run_id}/") for f in files):
        ops.append(CommitOperationDelete(f"runs/{run_id}/", is_folder=True))
    if f"live/{run_id}.json" in files:
        ops.append(CommitOperationDelete(f"live/{run_id}.json"))
    before = len(meta["runs"])
    meta["runs"] = [r for r in meta["runs"] if r["run_id"] != run_id]
    if not ops and len(meta["runs"]) == before:
        raise KeyError(f"{repo} has no run {run_id}")
    _commit(repo, ops + _meta_ops(repo, meta), f"Delete run {run_id}")
    return {"repo": repo, "deleted": run_id, "runs_left": len(meta["runs"])}


def set_excluded(repo: str, link: str, reason: str | None) -> dict:
    """Hide (`reason` given) or show again (`reason` None) one fatwa/passage link in Daleel. Returns exclusions."""
    ex = exclusions(repo)
    if reason is None:
        if link not in ex["links"]:
            return ex
        ex["links"].pop(link)
        msg = f"Include again {link}"
    else:
        ex["links"][link] = {"reason": reason or "excluded", "at": _now()}
        msg = f"Exclude {link}"
    _commit(repo, [CommitOperationAdd("exclusions.json", json.dumps(ex, ensure_ascii=False, indent=1).encode())], msg)
    dest = local_dir(repo) / "exclusions.json"           # keep the cached copy in step with the Hub
    dest.write_text(json.dumps(ex, ensure_ascii=False, indent=1), encoding="utf-8")
    return ex
