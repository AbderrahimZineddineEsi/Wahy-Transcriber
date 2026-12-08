# YouTube fatwas → Tadqeeq → Daleel

Turn a YouTube playlist of short fatwas into a Daleel dataset: each video's **title** becomes the fatwa's title and
question, and its **transcript**, checked by Tadqeeq, becomes the answer. Verses and hadiths Laya confirms are
replaced by their canonical text, e.g. `﴿وَالَّذِينَ جَاهَدُوا فِينَا …﴾ [العنكبوت: 69]` where Whisper heard
"سبولنا … لماع المحسنين".

First test: the first **100** videos of
[فتاوى الدروس للشيخ صالح الفوزان](https://www.youtube.com/playlist?list=PLLDw9qEkVzfY) (4,999 videos, median 37 s,
official channel @dralfawzann). Run on 2026-11-30, on the GTX 1050 laptop (3 GB).

See also: [RESULTS-500.md](RESULTS-500.md) (the 500-fatwa run), [KAGGLE-RUN-1.md](KAGGLE-RUN-1.md) (1,543 more Fawzan fatwas on
Kaggle), [KAGGLE-RUN-2-ANAZI.md](KAGGLE-RUN-2-ANAZI.md) (102 Sheikh Aziz Farhan Al-Anazi fatwas on the upgraded platform — 146 verified quotes in 16.5 min, metadata snapshot in [runs/2026-12-08_anazi/](runs/2026-12-08_anazi/)), [ENGINE_REVIEW.md](ENGINE_REVIEW.md), [FIX-1-cue-after-honorific.md](FIX-1-cue-after-honorific.md).

## Any playlist, on Kaggle (one click)

Import [kaggle/fatwa_farm_kaggle.ipynb](kaggle/fatwa_farm_kaggle.ipynb) into Kaggle. Set GPU T4 ×2, turn Internet on,
and add the secret `HF_TOKEN` (a write token). In the first cell, set:

| | |
|---|---|
| `PLAYLIST_URL` | any playlist (or channel `/videos`) URL |
| `START`, `END` | playlist positions, 1-based and inclusive; `0` = from the start / to the end |
| `DATASET` | an existing name **adds** this run to it (videos it already has are skipped, from any playlist); a new name creates a private HF dataset |
| `SCHOLAR` | for a new dataset only: the scholar's name as Daleel shows it, e.g. `Al-Albani (YouTube)` |
| `MODE`, `THRESHOLD_MIN`, `SLICE_MIN`, `OVERLAP_S` | `fatwa` (one video = one fatwa, longer videos skipped), `lecture` (every video cut into ~3-min passages, `kaggle/slice_lectures.py`) or `auto` (videos over the threshold cut); empty / 0 = the dataset's own |
| `TITLE_STRIP` | optional title regex to remove |
| `ACTION`, `RESLICE_RUN` | `"reslice"` re-cuts and re-embeds an existing run with new slice settings (no download, no Whisper) |
| `LIVE` | upload a progress snapshot to `live/<run>.json` in the dataset every few minutes |

The notebook is two cells: these settings, and a runner that clones this branch and runs `kaggle/notebook_main.py`,
so a code change never needs a new import: paste a new settings cell into the same notebook. No `HF_TOKEN` secret?
An attached private Kaggle dataset holding `hf_token.txt` works too.

Then Save & Run All. Each dataset is an HF dataset repo (`kaggle/dataset_hub.py`): `dataset.json` plus one
`runs/<run>/` per run, holding `done_ids.txt`, `tadqeeq/` (raw Whisper words, findings, Laya verdicts, timings) and
`daleel/` (`clean.csv` + `embeddings.pt`). It is tagged `daleel-fatwas`, and **Daleel downloads every dataset with
that tag when it starts**: each one appears as its own scholar, and each fatwa's button opens its video. YouTube
blocks a Kaggle machine after roughly 1,500 downloads. The run then stops cleanly, and the next run continues.
`make_notebook.py` writes the notebook.

## Run it

```bash
# 0. playlist metadata (already in data/playlist.json: id, title, duration of all 4,999 videos)
# 1. an isolated Tadqeeq server: its own DB and media in youtube_fatwas/work/ (git-ignored), the main corpora shared
mkdir -p youtube_fatwas/work && ln -sfn ../../data/corpora youtube_fatwas/work/corpora
cd server && WAHY_EDITION=studio WAHY_DATA_DIR=../youtube_fatwas/work WAHY_CORPUS_PATH=../data/corpus.json \
  uv run --extra local-asr --extra laya uvicorn wahy.main:app --port 8130
# 2. the pipeline (resumable; re-run to retry failures)
.venv/bin/python youtube_fatwas/scripts/run_tadqeeq.py --n 100
# 3. review packets -> reviewer agents write review/out/*.json (rubric: review/RUBRIC.md) -> metrics
.venv/bin/python youtube_fatwas/scripts/review_tools.py packets --batches 4
.venv/bin/python youtube_fatwas/scripts/review_tools.py report          # -> data/report.json
# 4. Daleel (repo daleel, branch youtube-fatwas)
python scripts/build_extra_dataset.py --input <this>/data/fatwas.jsonl --name fawzan_youtube \
  --source "Saleh Al-Fawzan (YouTube)" --batch-size 1
python scripts/check_extra_retrieval.py --questions data/youtube_fawzan_test_questions.csv
```

Pipeline settings: ASR = faster-whisper **large-v3-turbo int8** (local), detection = engine **v5**, hadiths =
**Open Hadith Data**, Qira'at auto, adhkar on; Laya = **r6 v3_mixed** on every finding (scope ALL).

## Files

| | |
|---|---|
| `data/playlist.json` | the whole playlist: id, title, duration |
| `data/selection.json` | the 100 videos, with the cleaned title (`[254 /641]` and `الشيخ صالح الفوزان` stripped) |
| `data/fatwas.jsonl` | per video: title, raw transcript, `answer_tadqeeq`, findings with Laya verdicts |
| `data/state.json` | per video: status and timings of every stage |
| `data/metrics/` | `gpu.csv` (nvidia-smi every 500 ms) and `events.jsonl` (stage start/end) |
| `data/report.json` | every number below |
| `review/` | the rubric, the packets the reviewers read, and their verdicts (`out/`) |

## Resources (100 videos, 69.0 min of audio)

| Stage | Total | Per fatwa (median / mean / max) | GPU util (mean) | VRAM peak |
|---|---|---|---|---|
| YouTube download | 13.6 min | 7.2 / 8.2 / 16.5 s | (idle) | – |
| ffmpeg audio | 40 s | 0.5 / 0.4 / 0.8 s | – | – |
| Whisper turbo int8 | 10.1 min | 5.1 / 6.1 / 26.1 s | 37 %* | 1.6 GB |
| Detection (v5 + OHD) | 49 s | 0.29 / 0.49 / 10.2 s** | 0 % (CPU) | – |
| Laya (30 fatwas, 41 findings) | 76 s | 1.3 / 2.5 / 32.4 s** | 54 % | 1.6 GB |
| Daleel embedding (Qwen3-0.6B fp32, bs 1) | 20 s + 12 s load | 0.20 s | – | 2.4 GB |

- **ASR real-time factor 0.147**: 1 h of audio takes about 9 min on the GTX 1050.
- **End to end: about 26.6 min for 100 fatwas (~16 s each)**, more than half of it the YouTube download. The full
  4,999 would take about **22 h** on this laptop at this rate, or less if downloads overlap with ASR.
- \* The transcription window includes the download, when the GPU is idle. \** The max is the first call, which
  loads the corpus or the model.
- Laya cost $0 (local), about 1 s per finding once loaded. Envelope building took 95 ms in total.
- One video downloaded empty on the first try (`zQfusCyHuaY`, a YouTube hiccup). The retry worked.
- Power draw is not reported by this laptop GPU.

## Quality (100 fatwas reviewed by 4 Sonnet agents against `review/RUBRIC.md`)

36 of the 100 fatwas quote something: **51 quotes** in total (32 Quran, 18 hadith, 1 du'a). ASR was rated
good for 89 and fair for 11. No video was poor; the main slip is Whisper's hallucinated tail
"ترجمة نانسي قنقر" on silence, which the Daleel builder strips.

**Engine** (a finding is TP if it is a real quote):

| | TP | FP | FN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|
| All | 36 | 5 | 15 | 0.88 | 0.71 | 0.78 |
| Quran | 27 | 2 | 5 | 0.93 | 0.84 | 0.89 |
| Hadith | 9 | 3 | 9 | 0.75 | 0.50 | 0.60 |
| Dhikr | 0 | 0 | 1 | – | 0 | – |

Every real finding pointed to the right verse or hadith (36/36).

**Laya** over the engine's 41 findings (positive = CORRECT):

| | TP | FP | FN | TN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|
| All | 31 | 3 | 5 | 2 | 0.91 | 0.86 | 0.89 |
| Quran | 22 | 0 | 5 | 2 | 1.00 | 0.81 | 0.90 |
| Hadith | 9 | 3 | 0 | 0 | 0.75 | 1.00 | 0.86 |

Accuracy 80.5 %, no NOT_SURE. **End to end** (what reaches the Daleel answer): precision 0.91, recall 0.61 (31
TP, 3 FP, 20 FN). Laya filtered out 2 of the engine's 5 false findings and kept all 9 real hadiths.

Boundaries of real quotes (reviewer vs Laya): 29 spans right and Laya agreed; 2 cut off and Laya flagged them; 3
right but Laya said cut (it flags a deliberately partial quote); 2 wrong and Laya said COMPLETE.

### What goes wrong

- **Engine misses hadiths** (recall 0.50): "لا يحافظ على الوضوء إلا مؤمن", "لأن أملأ بطني قيحا…",
  "غيروا هذا الشيب" (Whisper wrote الشيخ), "لا اعتكاف إلا في المساجد الثلاثة", "يد الله مع الجماعة",
  "ولئن سألني لأعطينه", "أسألك بأنك أنت الله المنان". Quran misses: short phrases such as "ويحذركم الله نفسه" and "فبعزتك لأغوينهم".
- **Engine false positives** come from everyday phrases that happen to match a text: "بعد صلاة العشاء" → النور 58
  (twice; Laya rejected both), a list of the sacred month names → a Bukhari hadith, and a description of Ibn Umar's
  tayammum.
- **Laya's FALSE on real Quran** (all 5 of its misses) happens when a verse phrase is quoted as a name or a word
  under discussion: "بديع السماوات والأرض", "فاطر السماوات والأرض", "ما ننسخ من آية", "نار الله الموقدة". These
  are typical of 'aqidah Q&A about the names and attributes of Allah, which this playlist is full of.
- **Laya's wrong CORRECTs are all hadith** (3): spans that only look like a hadith (a description, or a verse plus
  the sheikh's comment).

Caveat: the reviewers worked from the transcript, not the audio, and FN relies on Sonnet recognising a hadith
from memory. Counts are small (51 quotes), so treat ±0.1 as noise.

## Daleel

Daleel loads every `data/extra/<name>/` (`clean.csv` + `embeddings.pt`, same schema and Qwen3-Embedding-0.6B
recipe as the main corpus) after the main corpus, as its own scholar, **Saleh Al-Fawzan (YouTube)**, next to the
1,714 text fatwas of **Saleh Al-Fawzan**. The answer's link opens the video. The 100 fatwas are 121–992 characters
(median 352), median 165 tokens, none truncated.

Retrieval check (`data/youtube_fawzan_test_questions.csv`, 15 paraphrased questions, dense retrieval only):
**within the source hit@1 80 %, hit@3 93 %, hit@5 100 %**. Over all 39,746 fatwas the expected one ranks #1 for 8
of 15; where it doesn't, a fatwa by Ibn Baz or Ibn Uthaymeen on the same question ranks above it.

## How it was made

1. Fetched the playlist with yt-dlp, `--flat-playlist -J`.
2. Rather than call the engine directly, `run_tadqeeq.py` drives the product's own HTTP API: `/api/transcriptions/youtube`,
   `/detect`, `/verification` with `{"scope":"ALL"}` and provider laya, then `/export/txt?script=standard&show=CORRECT` for the
   answer. That way the numbers are those of the real app. It runs in three phases (all ASR, then all detection,
   then all Laya), so only one model is in the 3 GB at a time and each GPU sample belongs to one stage.
3. I smoke-tested on 2 videos, then ran 100, then re-ran to retry the one failed download (the run is resumable).
4. Reviewing: `review_tools.py packets` split the output into 4 × 25. Four Sonnet agents (medium effort) applied the rubric
   and wrote per-finding verdicts plus every quote they found. `review_tools.py report` turned that into
   TP/FP/FN.
5. Daleel: `build_extra_dataset.py` (out-of-memory at batch 8 in fp32 on 3 GB, so batch 1; the app also runs the
   embedder in fp32), `check_extra_retrieval.py` for the 15 test questions.
