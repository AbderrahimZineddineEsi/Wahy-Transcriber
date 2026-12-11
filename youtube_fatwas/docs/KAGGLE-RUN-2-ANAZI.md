# Kaggle Run 2: Sheikh Aziz Farhan Al-Anazi Playlist (2026-12-08)

Notebook: `../kaggle/fatwa_farm_kaggle.ipynb` (Kaggle T4 ×2, launched via the upgraded `youtube_fatwas/platform` workflow).  
Playlist: `https://youtube.com/playlist?list=PLc1GC-8q6KezH3lMcxGkPTBd8ZocfWFQ5` (`314` videos planned, filtered to `1–3 min`).  
Hugging Face dataset: `ZenoAbderrahim/aziz-anazi-youtube-fatwas`, run `2026-12-08_0122_PLc1GC8q6KezH3lMcxGkPTBd8ZocfWFQ5`.  
Run metadata snapshot in this repo: [`../runs/2026-12-08_anazi/`](../runs/2026-12-08_anazi/) (full local outputs under gitignored `../work/kaggle_out_2_anazi/`).

---

## 1. What the New YouTube Fatwas Platform Delivered

Compared with [Kaggle Run 1 (Fawzan)](KAGGLE-RUN-1.md), this run exercised the new `youtube_fatwas/platform` upgrades end-to-end on a **brand-new scholar**:

| Metric | Kaggle Run 2 (Al-Anazi, 2026-12-08) | Kaggle Run 1 (Fawzan, 2026-12-01) |
|---|---|---|
| **Notebook total wall time** | **16.5 min** (`setup 1.7m + farm 12.5m + daleel 1.9m`) | 138 min (90 min wasted after YouTube block) |
| **Fatwas completed** | **102** (`184.4 min` audio, `26,572` words), **0 failures** | 1,543 (`1,003 min` audio), 0 failures |
| **Bot-check fail-safe (`bot_streak=8`)** | **Triggered cleanly** (`18` bot checks → paused once → stopped & uploaded; `212` videos queued for resume) | Did not stop; wasted 90 min |
| **Whisper configuration** | **2 workers/GPU** (`large-v3-turbo fp16`, 4 total workers, `RTF = 0.219`) | 1 worker/GPU (43% GPU idle) |
| **Multi-phrase `title_strip` + `1–3 min` filter** | Stripped 9 Arabic/English scholar name variants cleanly | Manual regex |
| **Transcript density (words/s)** | **p5 `2.00` / median `2.39` / p95 `2.74`** | p5 `1.30` / median `1.69` |
| **Title/answer mismatch flags (`< 0.30`)** | **1 / 102 (`1.0%`)** | 3 / 1,543 (`0.2%`) |

### Stage Timings (102 Fatwas, 184.4 min Audio)

| Stage | Count | Median / Fatwa | Total Time | Notes |
|---|---:|---:|---:|---|
| Download (`8` workers) | 102 | 9.27 s | 15.8 min | Stopped cleanly on `bot_streak=8` |
| Whisper `large-v3-turbo` fp16 (`2/GPU`) | 102 | 20.75 s | 40.3 min | Peak VRAM `6.4 GB` / T4 (`43%` mean util) |
| Tadqeeq Import | 102 | 0.06 s | 0.1 min | Zero backlog |
| Tadqeeq Quote Detection | 102 | 1.51 s | 6.1 min | All 102 transcripts scanned against Quran + Hadith + Adhkar corpora |
| Laya Quote Verification (`laya-wahy-r6-v3_mixed`) | 62 | 0.47 s | 4.9 min | Verified all 146 detected candidate quotes on GPU |
| Daleel Embeddings (`Qwen3-Embedding-0.6B`, fp32) | 102 | 0.49 s (`164.7 ms/text`) | 1.9 min | `1024`-dim embeddings + mismatch check (`median 532 tokens`) |

---

## 2. How This Platform Function Grew Tadqeeq's Database

Every completed run in `youtube_fatwas` is a **dual-purpose ingestion & training factory** for Tadqeeq:

1. **Rich Verified Islamic Quote Database (`62 / 102 = 60.8%` of Al-Anazi fatwas contained quotes — nearly 3× the 22% quote density of Fawzan Run 1!):**
   Across just **16.5 minutes of free Kaggle GPU**, Tadqeeq automatically transcribed **184.4 minutes of Arabic audio (`26,572` words with word-level timestamps)**, detected **146 canonical Islamic quotes**, and verified every single one with `ZenoAbderrahim/laya-wahy-r6-v3_mixed`:

   | Quote Type | Total Detected | Laya `CORRECT` | Laya `FALSE` | `COMPLETE` Span | `MISSING_START` | `MISSING_END` |
   |---|---:|---:|---:|---:|---:|---:|
   | **Quran (`QURAN`)** | 77 | **67** (`87.0%`) | 10 (`13.0%`) | 73 | 2 | 2 |
   | **Hadith (`HADITH`)** | 68 | **64** (`94.1%`) | 4 (`5.9%`) | 56 | 11 | 1 |
   | **Adhkar (`ADHKAR`)** | 1 | **1** (`100.0%`) | 0 (`0.0%`) | 1 | 0 | 0 |
   | **Total** | **146** | **132 (`90.4%`)** | **14 (`9.6%`)** | **130 (`89.0%`)** | **13 (`8.9%`)** | **3 (`2.1%`)** |

2. **Direct Fuel for Tadqeeq's Corpus & Future Verifier Training:**
   - **Verified corpus growth:** Every fatwa in `fatwas.jsonl` ships with clean word-level timestamps (`words_done/<vid>.json`), normalized spoken spans, canonical Quran/Hadith text, and verified references (`unit_id`, `ref`) ready to import straight into Tadqeeq's SQLite database (`wahy.db`).
   - **High-value hard negatives & boundary examples for Laya-Wahy:** The run naturally surfaces **14 `FALSE` detector candidates** and **16 boundary-shifted citations (`13 MISSING_START`, `3 MISSING_END`)** from a completely new scholar's speaking cadence (2.39 words/s, faster and more quote-dense than Sheikh Al-Fawzan), giving Tadqeeq fresh out-of-distribution training/eval examples for future verifier iterations.
   - **Zero-effort cross-project value for Daleel:** The exact same 16.5-minute run automatically exported `clean.csv` + `embeddings.pt` (`ZenoAbderrahim/aziz-anazi-youtube-fatwas`), immediately powering Daleel's **300-pair OOD unseen-sheikh benchmark (`C3`)** where Daleel's new `M6` relevance judge scored **`95.7%` accuracy (`42/42` hard negatives rejected)** and **`96.0%` on conversational Arabic**!

---

## 3. Resuming the Remaining 212 Videos

Because `done_ids.txt` / `done_keys.txt` and `ZenoAbderrahim/aziz-anazi-youtube-fatwas` are already synced on Hugging Face, re-running the notebook as-is will automatically skip the 102 completed fatwas and process the remaining **212 videos** in the playlist.
