"""A Daleel dataset of YouTube fatwas, kept on the Hugging Face Hub: one dataset repo per dataset, one folder per run.

    <user>/<dataset>/
      dataset.json                 name, scholar (Daleel's `source` for every row), format, mode, lecture, the runs
      README.md                    tagged `daleel-fatwas`: Daleel finds and loads every dataset with that tag
      exclusions.json              links hidden from Daleel (written by the platform)
      live/<run_id>.json           the farm's progress snapshot while a run is going (fatwa_farm.py --live-repo)
      runs/<run_id>/done_ids.txt   the videos this run finished (the next run skips them, whatever the playlist)
      runs/<run_id>/done_keys.txt  their title keys (sources.title_key): the same fatwa from another source is
                                   skipped too (a YouTube video already done from archive.org, and back)
      runs/<run_id>/tadqeeq/       fatwas.jsonl (whole videos: Whisper words, transcript, findings + Laya, answer),
                                   passages.jsonl (lecture/auto runs: the slices Daleel got), summary, logs
      runs/<run_id>/daleel/        clean.csv + embeddings.pt + metadata.json + build.json (the Daleel part of this run)

Runs only ever add a folder, so two playlists of one scholar go into the same dataset and nothing is redone.

Format 2 adds `mode` ("fatwa" | "lecture" | "auto": the default for new runs) and `lecture` ({threshold_min,
slice_min, overlap_s}) to dataset.json and to each run. A format-1 dataset reads as mode "fatwa" with the default
lecture settings, and stays format 1 (runs added to it carry their own mode).

    python dataset_hub.py prepare --dataset fawzan-youtube-fatwas --scholar "Saleh Al-Fawzan (YouTube)" --skip-out skip.txt \
        --skip-keys-out skip_keys.txt
    python dataset_hub.py publish --dataset fawzan-youtube-fatwas --run-id R --farm W/farm --daleel W/daleel/extra/R ...
    python dataset_hub.py fetch --dataset fawzan-youtube-fatwas --run-id R --out W/farm     # for a reslice
Needs HF_TOKEN (write) in the environment.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi, hf_hub_download

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sources  # noqa: E402  (title_key; stdlib + requests)

TAG = "daleel-fatwas"
FORMAT = 2
MODES = ("fatwa", "lecture", "auto")
DEFAULT_LECTURE = {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}
# what a run uploads from the farm's work folder (the rest is scratch: audio, words, server DBs, corpora)
FARM_FILES = ["fatwas.jsonl", "passages.jsonl", "summary.json", "progress.log", "timings.jsonl", "playlist.json",
              "download_failed.tsv"]
DALEEL_FILES = ["clean.csv", "embeddings.pt", "metadata.json"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def repo_of(api: HfApi, name: str) -> str:
    return name if "/" in name else f"{api.whoami()['name']}/{name}"


def read_meta(api: HfApi, repo: str) -> dict | None:
    if not api.repo_exists(repo, repo_type="dataset"):
        return None
    try:
        return json.loads(Path(hf_hub_download(repo, "dataset.json", repo_type="dataset", token=api.token)).read_text())
    except Exception:  # an older layout without dataset.json
        return {}


def mode_of(meta: dict) -> str:
    """The dataset's default mode (format 1 has none: one video = one fatwa)."""
    return meta.get("mode") or "fatwa"


def lecture_of(meta: dict) -> dict:
    return {**DEFAULT_LECTURE, **(meta.get("lecture") or {})}


def lecture_args(a: argparse.Namespace, base: dict) -> dict:
    """The lecture settings given on the command line over `base` (unset = keep)."""
    out = dict(base)
    for k in DEFAULT_LECTURE:
        v = getattr(a, k, None)
        if v is not None:
            out[k] = v
    return out


def readme(repo: str, meta: dict) -> str:
    runs = meta.get("runs", [])
    rows = "\n".join(f"| `{r['run_id']}` | {r.get('playlist_title') or r.get('playlist') or ''} | "
                     f"{r.get('start') or 1}–{r.get('end') or 'end'} | {r.get('mode') or 'fatwa'} | {r.get('done', 0):,} | "
                     f"{r.get('rows', r.get('done', 0)):,} | {r.get('note', '')} |"
                     for r in runs)
    total = sum(r.get("done", 0) for r in runs)
    total_rows = sum(r.get("rows", r.get("done", 0)) for r in runs)
    lec = lecture_of(meta)
    return f"""---
language:
- ar
tags:
- {TAG}
pretty_name: {meta.get('name', repo)} (YouTube fatwas, Tadqeeq → Daleel)
---

# {meta.get('name', repo)}

Videos transcribed from YouTube by Tadqeeq (Whisper large-v3-turbo, engine v5 + Open Hadith Data, Laya on every
quote) for Daleel, as the scholar **{meta.get('scholar', '?')}**. A short video is one fatwa: its title is the
question, its transcript (verses and hadiths Laya confirmed restored to their canonical text) the answer, and its
link opens the video. A long video (a lecture) is cut into passages of about {lec['slice_min']:g} minutes, each
with its own row and a link that opens the video at the passage (mode `lecture`, or `auto` above
{lec['threshold_min']:g} minutes). Default mode of this dataset: `{mode_of(meta)}`.

**{total:,} videos, {total_rows:,} Daleel rows** in {len(runs)} run(s):

| run | playlist | positions | mode | videos | rows | note |
|---|---|---|---|---|---|---|
{rows}

Layout: `dataset.json`, `exclusions.json` (rows hidden from Daleel), then per run `runs/<run>/done_ids.txt`,
`runs/<run>/tadqeeq/` (raw Whisper words, transcript, findings with Laya verdicts, timings; `passages.jsonl` for
sliced runs) and `runs/<run>/daleel/` (`clean.csv` + Qwen3-Embedding-0.6B `embeddings.pt`). Daleel loads every
dataset tagged `{TAG}` on start.
"""


def push_live(repo: str, run_id: str, snap: dict) -> None:
    """Upload a progress snapshot to live/<run_id>.json (fatwa_farm.py and notebook_main.py call this; they catch
    every error, so a missing network never stops a run)."""
    api = HfApi(token=os.environ.get("HF_TOKEN") or None)
    api.upload_file(path_or_fileobj=json.dumps(snap, ensure_ascii=False, indent=1).encode(),
                    path_in_repo=f"live/{run_id}.json", repo_id=repo, repo_type="dataset",
                    commit_message=f"live {run_id}: {snap.get('stage')} {snap.get('done')}/{snap.get('total')}")


def done_keys(api: HfApi, repo: str, files: list[str]) -> set[str]:
    """The title keys of every run: runs/<run>/done_keys.txt, or, for a run from before it existed, the keys of the
    titles in its tadqeeq/fatwas.jsonl (computed here; nothing is written back)."""
    keys: set[str] = set()
    runs = sorted({f.split("/")[1] for f in files if f.startswith("runs/") and f.count("/") >= 2})
    for r in runs:
        kf, ff = f"runs/{r}/done_keys.txt", f"runs/{r}/tadqeeq/fatwas.jsonl"
        if kf in files:
            keys |= set(Path(hf_hub_download(repo, kf, repo_type="dataset", token=api.token)).read_text(encoding="utf-8").split())
        elif ff in files:
            with open(hf_hub_download(repo, ff, repo_type="dataset", token=api.token), encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        k = sources.title_key(json.loads(line).get("title"))
                        if k:
                            keys.add(k)
    return keys


def prepare(a: argparse.Namespace) -> None:
    api = HfApi()
    repo = repo_of(api, a.dataset)
    meta = read_meta(api, repo)
    new = meta is None
    if new:
        if not a.scholar:
            sys.exit(f"{repo} is a new dataset: give it a scholar name (Daleel's source), e.g. 'Al-Albani (YouTube)'")
        meta = {"name": repo.split("/")[1], "scholar": a.scholar, "format": FORMAT, "created": now_iso(),
                "mode": a.mode or "fatwa", "lecture": lecture_args(a, DEFAULT_LECTURE), "runs": []}
        api.create_repo(repo, repo_type="dataset", private=not a.public)
        api.create_commit(repo, repo_type="dataset", commit_message="New Daleel dataset", operations=[
            CommitOperationAdd("dataset.json", json.dumps(meta, ensure_ascii=False, indent=1).encode()),
            CommitOperationAdd("README.md", readme(repo, meta).encode())])
    elif a.scholar and meta.get("scholar") and a.scholar != meta["scholar"]:
        print(f"note: {repo} already holds '{meta['scholar']}'; its fatwas keep that name (not '{a.scholar}')")
    done: set[str] = set()
    files = api.list_repo_files(repo, repo_type="dataset")
    for f in files:
        if f.startswith("runs/") and f.endswith("/done_ids.txt"):
            done |= set(Path(hf_hub_download(repo, f, repo_type="dataset", token=api.token)).read_text().split())
    Path(a.skip_out).write_text("\n".join(sorted(done)) + "\n")
    keys = done_keys(api, repo, files) if getattr(a, "skip_keys_out", "") else set()
    if keys:
        Path(a.skip_keys_out).write_text("\n".join(sorted(keys)) + "\n", encoding="utf-8")
    elif getattr(a, "skip_keys_out", ""):
        Path(a.skip_keys_out).write_text("", encoding="utf-8")
    out = {"repo": repo, "new": new, "scholar": meta.get("scholar") or a.scholar, "runs": len(meta.get("runs", [])),
           "done": len(done), "done_keys": len(keys), "format": meta.get("format", 1), "mode": mode_of(meta), "lecture": lecture_of(meta),
           "run_ids": [r["run_id"] for r in meta.get("runs", [])]}
    print(json.dumps(out, ensure_ascii=False))
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(out, ensure_ascii=False))


def fetch(a: argparse.Namespace) -> None:
    """Download a run's whole-video output (tadqeeq/fatwas.jsonl, summary.json, playlist.json, done_ids.txt) into
    --out, for a reslice. Prints the run's dataset.json entry."""
    api = HfApi()
    repo = repo_of(api, a.dataset)
    meta = read_meta(api, repo) or {}
    run = next((r for r in meta.get("runs", []) if r["run_id"] == a.run_id), None)
    if run is None:
        sys.exit(f"{repo} has no run {a.run_id}; its runs: {[r['run_id'] for r in meta.get('runs', [])]}")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    files = set(api.list_repo_files(repo, repo_type="dataset"))
    base = f"runs/{a.run_id}"
    for remote, local in [(f"{base}/tadqeeq/fatwas.jsonl", "fatwas.jsonl"), (f"{base}/tadqeeq/summary.json", "summary.json"),
                          (f"{base}/tadqeeq/playlist.json", "playlist.json"), (f"{base}/done_ids.txt", "done_ids.txt")]:
        if remote in files:
            p = Path(hf_hub_download(repo, remote, repo_type="dataset", token=api.token))
            (out / local).write_bytes(p.read_bytes())
    if not (out / "fatwas.jsonl").exists():
        sys.exit(f"{repo}: {base}/tadqeeq/fatwas.jsonl is missing")
    info = {"repo": repo, "scholar": meta.get("scholar"), "run": run, "mode": mode_of(meta), "lecture": lecture_of(meta)}
    print(json.dumps(info, ensure_ascii=False))
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(info, ensure_ascii=False))


def groups_of(v) -> list[str]:
    """fatwa_farm's --groups value (a JSON list, or names separated by "|") as a list, for the run's record."""
    if isinstance(v, (list, tuple)):
        return [str(g) for g in v if str(g).strip()]
    v = str(v or "").strip()
    if v.startswith("["):
        try:
            return [str(g) for g in json.loads(v) if str(g).strip()]
        except ValueError:
            pass
    return [g for g in v.split("|") if g.strip()]


def count_lines(p: Path) -> int:
    return sum(1 for x in p.read_text(encoding="utf-8").splitlines() if x.strip()) if p.is_file() else 0


def publish(a: argparse.Namespace) -> None:
    """Upload a run (or, with --reslice, only its new passages and Daleel part) and record it in dataset.json."""
    api = HfApi()
    repo = repo_of(api, a.dataset)
    meta = read_meta(api, repo) or {}
    if a.scholar:
        meta.setdefault("scholar", a.scholar)
    farm, daleel = Path(a.farm), Path(a.daleel)
    base = f"runs/{a.run_id}"
    ops: list = []
    files = set(api.list_repo_files(repo, repo_type="dataset"))

    def add(local: Path, remote: str) -> None:
        if local.is_file():
            ops.append(CommitOperationAdd(remote, str(local)))

    mode = a.mode or mode_of(meta)
    lecture = lecture_args(a, lecture_of(meta))
    passages = farm / "passages.jsonl"
    if a.reslice:
        add(passages, f"{base}/tadqeeq/passages.jsonl")
        if not passages.is_file() and f"{base}/tadqeeq/passages.jsonl" in files:   # resliced as whole fatwas
            ops.append(CommitOperationDelete(f"{base}/tadqeeq/passages.jsonl"))
    else:
        add(farm / "done_ids.txt", f"{base}/done_ids.txt")
        add(farm / "done_keys.txt", f"{base}/done_keys.txt")
        for f in FARM_FILES:
            add(farm / f, f"{base}/tadqeeq/{f}")
        for f in sorted((farm / "logs").glob("*.log")):          # GPU samples, servers, Whisper workers
            add(f, f"{base}/tadqeeq/logs/{f.name}")
    for f in DALEEL_FILES:
        add(daleel / f, f"{base}/daleel/{f}")
    if a.build_json:
        add(Path(a.build_json), f"{base}/daleel/build.json")
    rows = 0
    if (daleel / "metadata.json").is_file():
        rows = json.loads((daleel / "metadata.json").read_text()).get("n_rows", 0)

    old = next((r for r in meta.get("runs", []) if r["run_id"] == a.run_id), None)
    if a.reslice:
        if old is None:
            sys.exit(f"{repo} has no run {a.run_id} to reslice")
        run = {**old, "mode": mode, "lecture": lecture, "rows": rows, "passages": count_lines(passages),
               "resliced": now_iso()}
        msg = f"Reslice {a.run_id}: {rows} Daleel rows ({mode})"
    else:
        s = json.loads((farm / "summary.json").read_text()) if (farm / "summary.json").exists() else {}
        pl = json.loads((farm / "playlist.json").read_text()) if (farm / "playlist.json").exists() else {}
        done = len((farm / "done_ids.txt").read_text().split()) if (farm / "done_ids.txt").exists() else 0
        run = {"run_id": a.run_id, "playlist": a.playlist, "source": pl.get("source") or sources.kind(a.playlist),
               "playlist_id": pl.get("id"), "playlist_title": pl.get("title"),
               "start": a.start or None, "end": a.end or None, "done": done, "mode": mode, "lecture": lecture,
               "title_strip": (s.get("settings") or {}).get("title_strip") or "",
               "groups": groups_of((s.get("settings") or {}).get("groups")),
               "include_video": bool((s.get("settings") or {}).get("include_video")),
               "rows": rows or done, "passages": count_lines(passages), "counts": s.get("counts"),
               "left_for_next_run": s.get("left_for_next_run"), "wall_min": s.get("wall_min"),
               "note": "stopped early: YouTube bot check" if s.get("youtube_blocked") else "", "finished": now_iso()}
        msg = f"Run {a.run_id}: {done} videos, {run['rows']} Daleel rows ({a.playlist})"
    meta.setdefault("name", repo.split("/")[1])
    meta.setdefault("format", FORMAT)
    meta["runs"] = [r for r in meta.get("runs", []) if r["run_id"] != a.run_id] + [run]
    ops += [CommitOperationAdd("dataset.json", json.dumps(meta, ensure_ascii=False, indent=1).encode()),
            CommitOperationAdd("README.md", readme(repo, meta).encode())]
    api.create_commit(repo, repo_type="dataset", operations=ops, commit_message=msg)
    print(f"{msg}: https://huggingface.co/datasets/{repo}/tree/main/{base}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    def lecture_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--mode", default="", choices=("",) + MODES, help="empty: the dataset's own")
        p.add_argument("--threshold-min", dest="threshold_min", type=float, default=None)
        p.add_argument("--slice-min", dest="slice_min", type=float, default=None)
        p.add_argument("--overlap-s", dest="overlap_s", type=float, default=None)

    p = sub.add_parser("prepare")
    p.add_argument("--dataset", required=True)
    p.add_argument("--scholar", default="")
    p.add_argument("--skip-out", required=True)
    p.add_argument("--skip-keys-out", default="", help="write the title keys of every run here (sources.title_key)")
    p.add_argument("--json-out", default="")
    p.add_argument("--public", action="store_true", help="a new dataset is public (default: private)")
    lecture_opts(p)
    f = sub.add_parser("fetch")
    f.add_argument("--dataset", required=True)
    f.add_argument("--run-id", required=True)
    f.add_argument("--out", required=True)
    f.add_argument("--json-out", default="")
    q = sub.add_parser("publish")
    q.add_argument("--dataset", required=True)
    q.add_argument("--run-id", required=True)
    q.add_argument("--farm", required=True)
    q.add_argument("--daleel", required=True)
    q.add_argument("--build-json", default="")
    q.add_argument("--scholar", default="", help="recorded in dataset.json if it has none yet")
    q.add_argument("--playlist", default="")
    q.add_argument("--start", type=int, default=0)
    q.add_argument("--end", type=int, default=0)
    q.add_argument("--reslice", action="store_true", help="replace only passages.jsonl and daleel/ of an existing run")
    lecture_opts(q)
    a = ap.parse_args()
    if not os.environ.get("HF_TOKEN"):
        sys.exit("HF_TOKEN is not set")
    {"prepare": prepare, "fetch": fetch, "publish": publish}[a.cmd](a)


if __name__ == "__main__":
    main()
