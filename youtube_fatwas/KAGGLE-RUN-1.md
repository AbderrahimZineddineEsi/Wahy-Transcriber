# Kaggle run 1: the Fawzan playlist after the first 500 (2026-12-01)

Notebook `kaggle/fatwa_farm_kaggle.ipynb` on Kaggle (T4 ×2). Planned: the 4,497 videos not done before.
Data: HF dataset `ZenoAbderrahim/fawzan-youtube-fatwas`, run `2026-12-01_0009_PLLDw9qEkVzfY`.

## What happened

| | |
|---|---|
| Notebook total | **138 min** (setup 1.4, farm 131.4, Daleel embeddings 5.1) |
| Fatwas finished | **1,543** (1,003 min of audio), 0 Tadqeeq failures |
| Not downloaded | **2,954**: all of them YouTube's "Sign in to confirm you're not a bot" |
| Throughput before the block | **~2,075 fatwas/h** (35 per minute) |

YouTube blocked the Kaggle machine at **minute 40, after 1,526 downloads**. For the next 90 minutes every download
failed, and only 17 more fatwas got through. The old fail-safe ("abort below 20 % success") never triggered because
the run-wide success rate was still high. **About 90 of the 138 minutes were wasted.** Fixed for the next runs: after
8 bot checks in a row the farm pauses 10 min once, then stops downloading, finishes and uploads. The blocked videos
are not marked done, so the next run (a new session, a new machine) picks them up.

## Where the time goes

| Stage | Per fatwa (median) | Total | Notes |
|---|---|---|---|
| Download | 5.0 s | 134 min over 8 threads | ran ahead of Whisper (audio queue at its cap of 150) |
| Whisper turbo fp16 | 2.7 s | 86 min over 2 workers | **the bottleneck**, real-time factor 0.085 per worker |
| Import + detection | 0.45 s | 14 min | never queued |
| Laya (342 fatwas with findings) | 0.25 s | 5.5 min | never queued |
| Daleel embeddings (Qwen3 fp32, bs 8) | 48 ms per text | 3.7 min + load | 4.5 GB VRAM |

While Whisper was the bottleneck, each T4 was only **~43 % busy** (1 worker, 4 GB of 15 GB). The notebook now runs
**2 Whisper workers per GPU**. Expect roughly 1.5–1.8× the throughput, until YouTube blocks the machine.

## Quality (no review this time: counts only, compared with the reviewed first 500)

| | Kaggle 1,543 | Laptop 500 (reviewed) |
|---|---|---|
| Fatwas with a finding | 342 (22 %) | 132 (26 %) |
| Quran findings: Laya CORRECT / FALSE | 281 / 63 | 97 / 33 |
| Hadith findings: Laya CORRECT / FALSE | 114 / 25 | 61 / 3 |
| Words per second (p5 / median) | 1.30 / 1.69 | 1.29 / 1.65 |
| Title/answer mismatch flags (< 0.30) | 3 | 1 |

The transcripts are as dense as the laptop's (fp16 vs int8 made no visible difference). Eight are very sparse
(< 1 word/s). Most are slow, short answers. Two show Whisper drifting into another language for a few words
(`7F_jIolFjDE` "Salve böyle", `9569GuWvnUA` "not drinkIT"). The hadith FALSE rate is higher than in the first 500
(18 % vs 5 %). With no review, it is unknown whether that comes from more engine false positives or more Laya misses.

## Next

- Run the notebook again as it is: about 2,950 Fawzan videos are left. The dataset skips the 2,043 already done.
  Each session should get about 1,500 before YouTube blocks it, unless a `cookies.txt` is attached.
- Once, before the next run: `HF_TOKEN=<write token> python youtube_fatwas/kaggle/migrate_layout_v1.py` moves the HF
  dataset from its first layout (`first_500/`, `farm/`, `daleel/`) to `runs/<run>/`. The notebook's skip list and
  Daleel's auto-loading both read that layout.
