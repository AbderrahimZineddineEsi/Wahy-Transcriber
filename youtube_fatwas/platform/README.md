# Fatwa Farm platform

A local web app for the YouTube → Tadqeeq (on Kaggle) → Daleel pipeline. It replaces typing commands: inspect a
playlist, estimate the run, start it on Kaggle, follow it, review the results, and check what Daleel will load.

## Start it

```bash
youtube_fatwas/platform/run.sh          # → http://127.0.0.1:7870 (this machine only)
```

`run.sh` runs `uv run python -m fatwa_platform.app` in this folder (its own uv project, Python 3.12). The app itself
is light. Only two things in it are heavy: the Daleel **test search** (about 3 GB RAM while loaded) and **Sync now**.
Both run in Daleel's venv under a capped systemd scope (4 GB).

Accounts:
- **Hugging Face**: reading works with your `hf auth login`. Writing (create a dataset, change visibility, delete a
  run, exclude a fatwa) needs a **write** token. Paste it in the Settings tab. It is stored only in
  `~/.config/tadqeeq-platform/settings.json` (mode 600) and never shown again.
- **Kaggle**: the CLI login in `~/.kaggle/`. The Settings tab shows who you are and the GPU hours left this week.

## The tabs

| Tab | What it does |
|---|---|
| **Datasets** | Lists every HF dataset tagged `daleel-fatwas` (scholar, mode, videos, runs, playlists, last update, private/public, size). Pick one to see its runs. **Show quality** gives the numbers for one run: quotes found, Laya CORRECT/FALSE by type, title/answer mismatch flags, words per second, and sample fatwas with watch links. It also lets you create a dataset, make one private or public (public needs a confirm box), and delete a run (you must type the run id). |
| **New run** | Paste a playlist or channel URL and press **Fetch** (the list is cached; tick *Fetch again* to refresh). It shows the title, channel, number of videos, deleted/private ones and total hours. Choose a dataset, or *new dataset…* with a name and scholar. As you change START/END, MODE, THRESHOLD_MIN, SLICE_MIN (2/3/4/5 or type a value), OVERLAP_S and TITLE_STRIP, it updates: the counts (in range, new, already in this dataset, in other datasets with a warning), a length histogram, the long videos with their slice counts, how well a slice fits each model, a title cleaning preview, and the estimate. In the fit table, green = fits even for fast speakers; amber = fits on average but fast speakers get truncated; red = too long. The estimate covers wall time, Kaggle sessions (YouTube blocks a machine after about 1,500 downloads), GPU hours against what is left this week, rows and MB. Then pick one of the three ways to start below. |
| **Runs** | Run history: runs launched from here, plus runs found in the datasets (including ones still uploading live progress). Pick a run to see its progress: Kaggle status, videos done/total, stage, bot checks, ETA, and "YouTube blocked this machine". *Auto-refresh every 60 s* is optional. A run is **complete** only when the snapshot says `notebook_done`; `finished` only means the farm part is done. **Continue this run** copies its playlist, dataset and settings into New run and fetches again, so you see what is left. **Fetch output** downloads a launched kernel's output files. |
| **Daleel** | The folders Daleel will load, in its order, with the rows each one really adds after removing duplicate links, plus how many rows are excluded. **Sync now** runs Daleel's own HF sync. The **test search** box takes a question, a dataset filter and k, and uses Daleel's first stage (embeddings, no reranker). The first search loads the model (~30 s–2 min, ~3 GB RAM); **Stop search model** frees it. The tab also shows whether the Daleel app is up, with a link to it. |
| **Review** | Pick a dataset and run, then **Load**. You get a paged table of fatwas (or passages for lecture runs) with filters: only with quotes, quote type, Laya verdict, mismatch, sparse, excluded, and text search. Click a row to see the title and the answer right-to-left. Quran quotes are marked green and hadith blue, each with Laya's verdict badge. The YouTube player (youtube-nocookie) starts at the fatwa or passage start; click a quote in the table to jump the player to it. **Exclude from Daleel** (needs a reason) and **Include again** write the dataset's `exclusions.json`. |
| **Settings** | HF token (save or remove; it shows only the account and whether the token can write), Kaggle account and quota, Daleel folder and URL, search device, the kernel Launch uses, default mode/threshold/slice/overlap, weekly GPU hours and the quota reset day. |

## Starting a run on Kaggle

1. **Copy settings cell (recommended).** Press it, then copy the code box with its copy button. In your existing
   Kaggle notebook, paste it over the **first cell** and do *Save Version → Save & Run All*. The second cell (the
   runner) never changes: it clones this branch and runs `kaggle/notebook_main.py` with your settings. So you never
   re-import the notebook. Before the first time: GPU T4 ×2, Internet on, and the secret `HF_TOKEN` (an HF write
   token) attached under *Add-ons → Secrets*.
2. **Download full notebook**: the same two cells as an `.ipynb` file, to import on Kaggle (*File → Import notebook*).
3. **Launch on Kaggle**: pushes the notebook as a new version of the kernel set in Settings
   (`kaggle kernels push --accelerator NvidiaTeslaT4`, internet on, private) and records it in the run history
   (`~/.config/tadqeeq-platform/runs.json`). The button stays disabled until you tick that the kernel has the
   `HF_TOKEN` secret. Kaggle attaches secrets per notebook, by hand, once: open the kernel → *Edit* →
   *Add-ons → Secrets*. If the kernel does not exist yet, the first launch creates it and that run stops without the
   token; attach the secret and launch again. Pointing Settings → kernel at the notebook you already use avoids this.

YouTube blocks a Kaggle machine after about 1,500 downloads. The run then stops cleanly and saves. Use **Continue
this run** (Runs tab) and start again: the dataset skips every video already done.

## Tests

```bash
cd youtube_fatwas/platform && uv run pytest -q              # core + UI handlers (tests/test_app.py)
RUN_HEAVY=1 uv run pytest -q -k search_worker               # the real Daleel search worker (~3 GB RAM)
```

`tests/test_app.py` calls every tab's handlers directly. Reads go to the real Hub (read only). Every write is mocked:
creating, visibility, deleting, excluding, the Kaggle push, and Daleel sync/search. Nothing is written to HF or Kaggle.

## Limitations

- **Kaggle launch is not proven end to end.** Whether the `HF_TOKEN` secret stays attached to an API-pushed kernel is
  still open (SPEC section 5). Copy settings cell is the safe path.
- Kaggle status is coarse (queued / running / complete / error). Detailed progress comes from the `live/<run>.json`
  snapshots the farm uploads every ~5 minutes, so the first one appears a few minutes after the start.
- "Continue this run" for a dataset run reuses its playlist, range and lecture settings, but not its TITLE_STRIP,
  which dataset.json does not record.
- The estimate is calibrated on short fatwas (Kaggle run 1). Download time for long lectures is a guess until a
  lecture run has been measured. LIMIT is approximated by taking the first N new videos.
- In Review, a quote that cannot be found word for word in the answer text is not highlighted. It is still listed in
  the quotes table, with its time.
- Excluding or including takes effect in Daleel only at its next sync.
- The test search uses only Daleel's first stage (no reranker), so its order can differ from the Daleel app.
- Gradio 6 keeps a red "Error" badge on an output after an error until the next action. The readable message is in
  the toast at the top right.
