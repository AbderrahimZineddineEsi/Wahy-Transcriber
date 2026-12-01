"""One-off (2026-12-01): move ZenoAbderrahim/fawzan-youtube-fatwas from its first layout (first_500/, farm/, daleel/)
to the dataset_hub.py layout (dataset.json + runs/<run>/), so the notebook skips its 2,043 fatwas and Daleel loads it.
Nothing is lost: files are moved, and the Hub keeps the old layout in the repo history. The 2,954 farm/download_failed
notes (all "confirm you're not a bot") and farm/meta/ (copies of what fatwas.jsonl holds) are not carried over.

    HF_TOKEN=<write token> python migrate_layout_v1.py [--dry-run]
"""
import argparse, json, os, shutil, sys, tempfile
from pathlib import Path
from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi, snapshot_download
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dataset_hub as H

REPO = "ZenoAbderrahim/fawzan-youtube-fatwas"
R1, R2 = "runs/2026-11-30_PLLDw9qEkVzfY_first-500_local", "runs/2026-12-01_0009_PLLDw9qEkVzfY"
PL = {"playlist": "https://www.youtube.com/playlist?list=PLLDw9qEkVzfY", "playlist_id": "PLLDw9qEkVzfY",
      "playlist_title": "فتاوى الدروس للشيخ صالح الفوزان"}

ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); a = ap.parse_args()
api = HfApi(token=os.environ.get("HF_TOKEN"))
tmp = Path(tempfile.mkdtemp()); O, N = tmp / "old", tmp / "new"
snapshot_download(REPO, repo_type="dataset", local_dir=O, token=api.token,
                  ignore_patterns=["farm/download_failed/*", "farm/meta/*", "daleel/extra/*/embed_cache.pt"])
if not (O / "first_500").exists():
    sys.exit("already migrated (no first_500/)")


def cp(src: str, dst: str) -> None:
    (N / dst).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(O / src, N / dst)


for p in sorted((O / "first_500/tadqeeq").rglob("*")):
    if p.is_file():
        cp(str(p.relative_to(O)), f"{R1}/tadqeeq/{p.relative_to(O / 'first_500/tadqeeq')}")
for f in ("RESULTS-500.md", "RUBRIC.md"):
    cp(f"first_500/{f}", f"{R1}/tadqeeq/{f}")
for f in ("clean.csv", "embeddings.pt", "metadata.json"):
    cp(f"first_500/daleel/{f}", f"{R1}/daleel/{f}")
    cp(f"daleel/extra/fawzan_youtube_rest/{f}", f"{R2}/daleel/{f}")
cp("daleel/build.json", f"{R2}/daleel/build.json")
for f in ("fatwas.jsonl", "playlist.json", "progress.log", "timings.jsonl"):
    cp(f"farm/{f}", f"{R2}/tadqeeq/{f}")
for p in sorted((O / "farm/logs").glob("*.log")):
    cp(f"farm/logs/{p.name}", f"{R2}/tadqeeq/logs/{p.name}")
ids = {}
for r, src in ((R1, "first_500/tadqeeq/fatwas.jsonl"), (R2, "farm/fatwas.jsonl")):
    ids[r] = [json.loads(x)["video_id"] for x in (O / src).read_text(encoding="utf-8").splitlines() if x.strip()]
    (N / r / "done_ids.txt").write_text("\n".join(ids[r]) + "\n")
s = json.loads((O / "farm/summary.json").read_text())
s["counts_as_run"] = dict(s["counts"])
s["counts"] = {"download_ok": 1543, "done": 1543, "bot_check": 2954, "download_failed": 0}
s.update(left_for_next_run=2954, youtube_blocked=True, note=(
    'YouTube answered "confirm you are not a bot" from minute 40 (after 1,526 downloads) to the end: the 2,954 '
    '"download_failed" were all that, so they are left for the next run (KAGGLE-RUN-1.md).'))
(N / R2 / "tadqeeq/summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1))
meta = {"name": "fawzan-youtube-fatwas", "scholar": "Saleh Al-Fawzan (YouTube)", "format": H.FORMAT,
        "created": "2026-11-30T00:00:00+00:00", "runs": [
    {"run_id": R1.split("/")[1], **PL, "start": 1, "end": 500, "done": len(ids[R1]),
     "note": "laptop GTX 1050, Whisper turbo int8; reviewed by Sonnet agents (RESULTS-500.md)", "finished": "2026-11-30T23:00:00+00:00"},
    {"run_id": R2.split("/")[1], **PL, "start": None, "end": None, "done": len(ids[R2]),
     "counts": s["counts"], "left_for_next_run": 2954, "wall_min": s["wall_min"],
     "note": "Kaggle T4 x2; stopped early: YouTube bot check", "finished": "2026-12-01T02:26:00+00:00"}]}
(N / "dataset.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
(N / "README.md").write_text(H.readme(REPO, meta))
assert not set(ids[R1]) & set(ids[R2]), "a video in both runs"
files = sorted(p for p in N.rglob("*") if p.is_file())
print(f"{len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.1f} MB; done ids {len(ids[R1])} + {len(ids[R2])}")
if a.dry_run:
    print("dry run: nothing uploaded; built in", N)
    sys.exit()
api.create_commit(REPO, repo_type="dataset", commit_message="Layout v1: dataset.json + runs/<run>/ (dataset_hub.py)",
                  operations=[CommitOperationAdd(str(p.relative_to(N)), str(p)) for p in files]
                  + [CommitOperationDelete(d, is_folder=True) for d in ("first_500/", "farm/", "daleel/")])
print("done; Daleel finds:", [d.id for d in api.list_datasets(author=REPO.split("/")[0], filter=H.TAG)])
shutil.rmtree(tmp, ignore_errors=True)
