"""A Daleel dataset of YouTube fatwas, kept on the Hugging Face Hub: one dataset repo per dataset, one folder per run.

    <user>/<dataset>/
      dataset.json                 name, scholar (Daleel's `source` for every row), the list of runs
      README.md                    tagged `daleel-fatwas`: Daleel finds and loads every dataset with that tag
      runs/<run_id>/done_ids.txt   the videos this run finished (the next run skips them, whatever the playlist)
      runs/<run_id>/tadqeeq/       fatwas.jsonl (Whisper words, transcript, findings + Laya, answer), summary, logs
      runs/<run_id>/daleel/        clean.csv + embeddings.pt + metadata.json (the Daleel part of this run)

Runs only ever add a folder, so two playlists of one scholar go into the same dataset and nothing is redone.

    python dataset_hub.py prepare --dataset fawzan-youtube-fatwas --scholar "Saleh Al-Fawzan (YouTube)" --skip-out skip.txt
    python dataset_hub.py publish --dataset fawzan-youtube-fatwas --run-id R --farm W/farm --daleel W/daleel/extra/R ...
Needs HF_TOKEN (write) in the environment.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from huggingface_hub import CommitOperationAdd, HfApi, hf_hub_download

TAG = "daleel-fatwas"
FORMAT = 1
# what a run uploads from the farm's work folder (the rest is scratch: audio, words, server DBs, corpora)
FARM_FILES = ["fatwas.jsonl", "summary.json", "progress.log", "timings.jsonl", "playlist.json", "download_failed.tsv"]


def repo_of(api: HfApi, name: str) -> str:
    return name if "/" in name else f"{api.whoami()['name']}/{name}"


def read_meta(api: HfApi, repo: str) -> dict | None:
    if not api.repo_exists(repo, repo_type="dataset"):
        return None
    try:
        return json.loads(Path(hf_hub_download(repo, "dataset.json", repo_type="dataset", token=api.token)).read_text())
    except Exception:  # an older layout without dataset.json
        return {}


def readme(repo: str, meta: dict) -> str:
    runs = meta.get("runs", [])
    rows = "\n".join(f"| `{r['run_id']}` | {r.get('playlist_title') or r.get('playlist') or ''} | "
                     f"{r.get('start') or 1}–{r.get('end') or 'end'} | {r.get('done', 0):,} | {r.get('note', '')} |"
                     for r in runs)
    total = sum(r.get("done", 0) for r in runs)
    return f"""---
language:
- ar
tags:
- {TAG}
pretty_name: {meta.get('name', repo)} (YouTube fatwas, Tadqeeq → Daleel)
---

# {meta.get('name', repo)}

Fatwas transcribed from YouTube by Tadqeeq (Whisper large-v3-turbo, engine v5 + Open Hadith Data, Laya on every
quote) for Daleel, as the scholar **{meta.get('scholar', '?')}**. Each video is one fatwa: its title is the
question, its transcript (verses and hadiths Laya confirmed restored to their canonical text) the answer, and its
link opens the video.

**{total:,} fatwas** in {len(runs)} run(s):

| run | playlist | positions | fatwas | note |
|---|---|---|---|---|
{rows}

Layout: `dataset.json`, then per run `runs/<run>/done_ids.txt`, `runs/<run>/tadqeeq/` (raw Whisper words,
transcript, findings with Laya verdicts, timings) and `runs/<run>/daleel/` (`clean.csv` + Qwen3-Embedding-0.6B
`embeddings.pt`). Daleel loads every dataset tagged `{TAG}` on start.
"""


def prepare(a: argparse.Namespace) -> None:
    api = HfApi()
    repo = repo_of(api, a.dataset)
    meta = read_meta(api, repo)
    new = meta is None
    if new:
        if not a.scholar:
            sys.exit(f"{repo} is a new dataset: give it a scholar name (Daleel's source), e.g. 'Al-Albani (YouTube)'")
        meta = {"name": repo.split("/")[1], "scholar": a.scholar, "format": FORMAT, "runs": [],
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        api.create_repo(repo, repo_type="dataset", private=True)
        api.create_commit(repo, repo_type="dataset", commit_message="New Daleel dataset", operations=[
            CommitOperationAdd("dataset.json", json.dumps(meta, ensure_ascii=False, indent=1).encode()),
            CommitOperationAdd("README.md", readme(repo, meta).encode())])
    elif a.scholar and meta.get("scholar") and a.scholar != meta["scholar"]:
        print(f"note: {repo} already holds '{meta['scholar']}'; its fatwas keep that name (not '{a.scholar}')")
    done: set[str] = set()
    for f in api.list_repo_files(repo, repo_type="dataset"):
        if f.startswith("runs/") and f.endswith("/done_ids.txt"):
            done |= set(Path(hf_hub_download(repo, f, repo_type="dataset", token=api.token)).read_text().split())
    Path(a.skip_out).write_text("\n".join(sorted(done)) + "\n")
    out = {"repo": repo, "new": new, "scholar": meta.get("scholar") or a.scholar, "runs": len(meta.get("runs", [])), "done": len(done)}
    print(json.dumps(out, ensure_ascii=False))
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(out, ensure_ascii=False))


def publish(a: argparse.Namespace) -> None:
    api = HfApi()
    repo = repo_of(api, a.dataset)
    meta = read_meta(api, repo) or {}
    if a.scholar:
        meta.setdefault("scholar", a.scholar)
    farm, daleel = Path(a.farm), Path(a.daleel)
    base = f"runs/{a.run_id}"
    ops = []

    def add(local: Path, remote: str) -> None:
        if local.is_file():
            ops.append(CommitOperationAdd(remote, str(local)))

    add(farm / "done_ids.txt", f"{base}/done_ids.txt")
    for f in FARM_FILES:
        add(farm / f, f"{base}/tadqeeq/{f}")
    for f in sorted((farm / "logs").glob("*.log")):          # GPU samples, servers, Whisper workers
        add(f, f"{base}/tadqeeq/logs/{f.name}")
    for f in ("clean.csv", "embeddings.pt", "metadata.json"):
        add(daleel / f, f"{base}/daleel/{f}")
    if a.build_json:
        add(Path(a.build_json), f"{base}/daleel/build.json")
    s = json.loads((farm / "summary.json").read_text()) if (farm / "summary.json").exists() else {}
    pl = json.loads((farm / "playlist.json").read_text()) if (farm / "playlist.json").exists() else {}
    done = len((farm / "done_ids.txt").read_text().split()) if (farm / "done_ids.txt").exists() else 0
    run = {"run_id": a.run_id, "playlist": a.playlist, "playlist_id": pl.get("id"), "playlist_title": pl.get("title"),
           "start": a.start or None, "end": a.end or None, "done": done, "counts": s.get("counts"),
           "left_for_next_run": s.get("left_for_next_run"), "wall_min": s.get("wall_min"),
           "note": "stopped early: YouTube bot check" if s.get("youtube_blocked") else "",
           "finished": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    meta.setdefault("name", repo.split("/")[1])
    meta.setdefault("format", FORMAT)
    meta["runs"] = [r for r in meta.get("runs", []) if r["run_id"] != a.run_id] + [run]
    ops += [CommitOperationAdd("dataset.json", json.dumps(meta, ensure_ascii=False, indent=1).encode()),
            CommitOperationAdd("README.md", readme(repo, meta).encode())]
    api.create_commit(repo, repo_type="dataset", operations=ops,
                      commit_message=f"Run {a.run_id}: {done} fatwas ({a.playlist})")
    print(f"published {done} fatwas to https://huggingface.co/datasets/{repo}/tree/main/{base}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--dataset", required=True)
    p.add_argument("--scholar", default="")
    p.add_argument("--skip-out", required=True)
    p.add_argument("--json-out", default="")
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
    a = ap.parse_args()
    if not os.environ.get("HF_TOKEN"):
        sys.exit("HF_TOKEN is not set")
    prepare(a) if a.cmd == "prepare" else publish(a)


if __name__ == "__main__":
    main()
