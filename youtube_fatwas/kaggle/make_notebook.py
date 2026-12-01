"""Writes fatwa_farm_kaggle.ipynb (the one-click Kaggle notebook). Edit here, then: python make_notebook.py"""
import json
from pathlib import Path

cells = []


def md(s: str) -> None:
    cells.append({"cell_type": "markdown", "metadata": {}, "source": s.strip("\n")})


def code(s: str) -> None:
    cells.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": s.strip("\n")})


md(r"""
# YouTube playlist → Tadqeeq → a Daleel dataset, on Kaggle

Paste a playlist, pick a dataset name, **Save Version → Save & Run All**. Every video becomes one fatwa: the title is
the question, the transcript (verses and hadiths Laya confirmed put back in their exact wording) is the answer, and
the link opens the video. Daleel loads the dataset by itself on its next start.

```
download threads ──► audio ──► Whisper large-v3-turbo (2 workers per GPU, fp16) ──► words
words ──► Tadqeeq servers (one per GPU): import → engine v5 + Open Hadith Data → Laya r6 v3_mixed on every finding
      ──► fatwas.jsonl ──► Daleel embeddings (Qwen3-Embedding-0.6B) ──► Hugging Face dataset, runs/<this run>/
```

**Before the first run**
1. **Settings → Accelerator: GPU T4 ×2**, **Internet: on**.
2. **Add-ons → Secrets → `HF_TOKEN`**: a Hugging Face **write** token. The dataset lives on the Hub; it is how runs
   add up and how Daleel finds it.

**Datasets.** `DATASET` is a Hugging Face dataset under your account. A name that exists gets this run **added** to
it (videos it already has are skipped, from any playlist), and its scholar name is kept. A new name creates a private
dataset whose fatwas show in Daleel as `SCHOLAR`.

**YouTube limits.** YouTube blocks a Kaggle machine after roughly 1,500 downloads ("confirm you're not a bot"). The
run then pauses 10 min once, stops downloading, finishes and saves what it has. Run the notebook again (a new session
gets a new machine) and it continues with the videos left. A `cookies.txt` (your YouTube cookies, Netscape format)
uploaded as a private Kaggle dataset and attached is used automatically and helps, at some risk to that account.
""")

code(r"""
# ---- what to run ---------------------------------------------------------------------------------------------------
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLLDw9qEkVzfY"   # any playlist (or channel /videos) URL
START = 0          # first position in the playlist (1 = the first video); 0 = from the start
END = 0            # last position, inclusive; 0 = to the end
DATASET = "fawzan-youtube-fatwas"       # an existing name adds to it; a new name creates it
SCHOLAR = "Saleh Al-Fawzan (YouTube)"   # used only for a NEW dataset: the scholar's name in Daleel
TITLE_STRIP = ""   # optional regex removed from every title, e.g. r"\s*-\s*سلسلة الهدى والنور.*$"
MAX_MINUTES = 20   # longer videos are skipped (one video = one fatwa; a long lecture is not one)

# ---- how ------------------------------------------------------------------------------------------------------------
LIMIT = 0                  # 0 = every video in the range; e.g. 40 for a quick trial
BUDGET_H = 10.0            # no new downloads after this many hours (then: drain, embed, save; < 12 h in total)
DOWNLOAD_WORKERS = 8
ASR_PER_GPU = 2            # Whisper workers per GPU (one left a T4 ~43% busy)
CONSUMERS_PER_SERVER = 2   # lectures in flight per Tadqeeq server (CPU detection overlaps Laya on the GPU)
TADQEEQ_BRANCH = "youtube-fatwas"
DALEEL_BRANCH = "youtube-fatwas"

import os, subprocess, json, glob, shutil, time, sys, re
from datetime import datetime, timezone
from pathlib import Path
T0 = time.time()
WORK = Path("/kaggle/working/farm"); WORK.mkdir(parents=True, exist_ok=True)
SRC = Path("/tmp/src"); SRC.mkdir(exist_ok=True)       # code + venvs outside /kaggle/working (not saved as output)
TADQEEQ, DALEEL = SRC / "tadqeeq", SRC / "daleel"

def sh(cmd, **kw):
    print("$", cmd, flush=True)
    subprocess.run(cmd, shell=True, check=True, **kw)

try:
    from kaggle_secrets import UserSecretsClient
    os.environ["HF_TOKEN"] = UserSecretsClient().get_secret("HF_TOKEN")
except Exception:
    raise SystemExit("Add a Hugging Face WRITE token as the secret HF_TOKEN (Add-ons → Secrets), then run again.")
assert re.fullmatch(r"[\w.-]+(/[\w.-]+)?", DATASET), "DATASET: letters, digits, - _ . only"

gpus = subprocess.run("nvidia-smi --query-gpu=index,name --format=csv,noheader", shell=True,
                      capture_output=True, text=True).stdout.strip().splitlines()
print("GPUs:", gpus)
assert gpus, "No GPU: set Settings → Accelerator → GPU T4 x2"
GPU_IDS = ",".join(g.split(",")[0].strip() for g in gpus)
# CTranslate2 runs float16 fast on T4 (sm75); older cards (P100) are safer in float32
ASR_COMPUTE = "float16" if all("T4" in g or "A100" in g or "L4" in g for g in gpus) else "float32"
COOKIES = next(iter(glob.glob("/kaggle/input/**/cookies*.txt", recursive=True)), "")
m = re.search(r"list=([\w-]+)", PLAYLIST_URL) or re.search(r"youtube\.com/(@[\w.-]+|channel/[\w-]+)", PLAYLIST_URL)
RUN_ID = (datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M") + "_" + re.sub(r"\W", "", m.group(1) if m else "videos")
          + (f"_{START or 1}-{END or 'end'}" if START or END else ""))
print("run:", RUN_ID, "| ASR compute:", ASR_COMPUTE, "| cookies:", COOKIES or "none")
""")

code(r"""
# ---- setup (about 5-8 minutes): Node 22, ffmpeg, uv, the two repos, Tadqeeq's venv, the corpus, the models ----------
t = time.time()
if not shutil.which("ffmpeg"):
    sh("apt-get -qq update && apt-get -qq install -y ffmpeg > /dev/null")
node_dir = SRC / "node"
if not (node_dir / "bin/node").exists():
    name = subprocess.run("curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt | grep -o 'node-v22[^ ]*-linux-x64.tar.xz'",
                          shell=True, capture_output=True, text=True).stdout.split()[0]
    sh(f"curl -fsSL https://nodejs.org/dist/latest-v22.x/{name} | tar -xJ -C {SRC} && mv {SRC}/{name[:-7]} {node_dir}")
NODE = str(node_dir / "bin/node")
os.environ["PATH"] = f"{node_dir}/bin:" + os.environ["PATH"]
sh(f"{NODE} --version")
sh("pip install -q uv")
if not TADQEEQ.exists():
    sh(f"git clone -q --depth 1 -b {TADQEEQ_BRANCH} https://github.com/AbderrahimZineddineEsi/Wahy-Transcriber.git {TADQEEQ}")
if not DALEEL.exists():
    sh(f"git clone -q --depth 1 -b {DALEEL_BRANCH} https://github.com/AbderrahimZineddineEsi/daleel.git {DALEEL}")
sh(f"cd {TADQEEQ} && bash scripts/fetch_corpus.sh data/corpus.json")
sh(f"cd {TADQEEQ}/server && uv sync --quiet --extra local-asr --extra laya")
VPY = f"{TADQEEQ}/server/.venv/bin/python"
sh(f"uv pip install --quiet --python {VPY} -U yt-dlp")   # YouTube changes often: always the newest yt-dlp
# download the models once, before the parallel workers start (they would race for the same files)
sh(f"{VPY} -c \"from faster_whisper import download_model; download_model('large-v3-turbo')\"")
sh(f"{VPY} -c \"from huggingface_hub import snapshot_download; snapshot_download('ZenoAbderrahim/laya-wahy-r6-v3_mixed')\"")
SETUP_MIN = round((time.time() - t) / 60, 1)
print(f"setup done in {SETUP_MIN} min")
""")

code(r"""
# ---- the dataset: create it, or read what it already has (those videos are skipped) ---------------------------------
HUB = f"{VPY} {TADQEEQ}/youtube_fatwas/kaggle/dataset_hub.py"
sh(f"{HUB} prepare --dataset {DATASET} --scholar {json.dumps(SCHOLAR)} --skip-out {WORK}/skip_ids.txt "
   f"--json-out {WORK}/dataset.json")
DS = json.load(open(WORK / "dataset.json"))
SCHOLAR = DS["scholar"]           # an existing dataset keeps its scholar name
print(f"dataset {DS['repo']}: {'new' if DS['new'] else str(DS['done']) + ' fatwas already, in ' + str(DS['runs']) + ' run(s)'}"
      f"; scholar in Daleel: {SCHOLAR}")
""")

code(r"""
# ---- the farm: downloads, Whisper, Tadqeeq servers, Laya, all in parallel (progress every minute) ---------------------
t = time.time()
args = (f"--work {WORK} --playlist {json.dumps(PLAYLIST_URL)} --start {START} --end {END} "
        f"--skip-ids {WORK}/skip_ids.txt --title-strip {json.dumps(TITLE_STRIP)} --max-minutes {MAX_MINUTES} "
        f"--gpus {GPU_IDS} --asr-per-gpu {ASR_PER_GPU} --asr-compute {ASR_COMPUTE} --download-workers {DOWNLOAD_WORKERS} "
        f"--consumers-per-server {CONSUMERS_PER_SERVER} --budget-h {BUDGET_H - (time.time() - T0) / 3600:.2f} "
        f"--node {NODE} --limit {LIMIT}" + (f" --cookies {COOKIES}" if COOKIES else ""))
sh(f"cd {TADQEEQ} && python youtube_fatwas/kaggle/fatwa_farm.py {args}")
FARM_MIN = round((time.time() - t) / 60, 1)
""")

code(r"""
# ---- Daleel: embeddings of this run's fatwas (same schema and embedder as the main corpus) ----------------------------
t = time.time()
N_DONE = len(open(WORK / "done_ids.txt").read().split()) if (WORK / "done_ids.txt").exists() else 0
DALEEL_OUT = Path("/kaggle/working/daleel")
if N_DONE:
    sh('pip install -q "sentence-transformers>=5.1" "transformers>=4.55,<5"')
    DALEEL_OUT.mkdir(exist_ok=True)
    sh(f"cd {DALEEL} && python scripts/build_extra_dataset.py --input {WORK}/fatwas.jsonl --name {RUN_ID} "
       f"--source {json.dumps(SCHOLAR)} --data-dir {DALEEL_OUT} --device cuda --batch-size 8 "
       f"> {DALEEL_OUT}/build.json")
    m = json.load(open(DALEEL_OUT / "build.json"))
    print({k: m[k] for k in ("n_rows", "n_truncated", "encode_s", "n_mismatch", "title_answer_sim")})
DALEEL_MIN = round((time.time() - t) / 60, 1)
""")

code(r"""
# ---- summary, and the upload to the dataset --------------------------------------------------------------------------
s = json.load(open(WORK / "summary.json"))
s["notebook_minutes"] = {"setup": SETUP_MIN, "farm": FARM_MIN, "daleel": DALEEL_MIN, "total": round((time.time() - T0) / 60, 1)}
s["gpus"] = gpus
s["run_id"], s["dataset"] = RUN_ID, DS["repo"]
json.dump(s, open(WORK / "summary.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps({k: v for k, v in s.items() if k != "settings"}, ensure_ascii=False, indent=1))
if N_DONE:
    sh(f"{HUB} publish --dataset {DATASET} --run-id {RUN_ID} --farm {WORK} --daleel {DALEEL_OUT}/extra/{RUN_ID} "
       f"--build-json {DALEEL_OUT}/build.json --scholar {json.dumps(SCHOLAR)} --playlist {json.dumps(PLAYLIST_URL)} --start {START} --end {END}")
else:
    print("nothing new was finished: nothing to upload")
if s.get("youtube_blocked"):
    print(f"\nYouTube stopped this machine. {s['left_for_next_run']} videos are left: run the notebook again as it is.")
""")

nb = {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
      "language_info": {"name": "python"}, "kaggle": {"accelerator": "nvidiaTeslaT4", "isInternetEnabled": True,
      "isGpuEnabled": True}}, "nbformat": 4, "nbformat_minor": 5}
out = Path(__file__).with_name("fatwa_farm_kaggle.ipynb")
out.write_text(json.dumps(nb, ensure_ascii=False, indent=1))
print("written", out, len(cells), "cells")
