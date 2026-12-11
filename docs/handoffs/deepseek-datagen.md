# Handoff: mass data generation with DeepSeek V4.1 Flash

Date: 2026-12-05. You are an AI agent with shell and file access to the owner's laptop. Read this whole file first.

## 1. Goal

The owner has an "unlimited" API for **DeepSeek V4.1 Flash 1017** and wants to use it for four jobs:

1. **Quote labels** (Tadqeeq): judge engine findings, for Laya fine-tuning and benchmarking.
2. **Relevance labels** (Daleel): does a fatwa answer a question? For Laya fine-tuning and benchmarking.
3. **Quote extraction** from raw fatwas, to evaluate the detection engine.
4. **Structuring** raw auto-transcribed fatwas into title / question / answer, and splitting long ones. Used by the
   Daleel website and to train future models.

Test each job against known answers first, report to the owner, and mass-run only the jobs they approve.

## 2. Projects

| | Path | Branch |
|---|---|---|
| Tadqeeq (transcription, Quran/hadith detection engine, Laya quote verifier) | `/home/zeno/Documents/work/new_projects/Wahy-Transcriber` | `youtube-fatwas` |
| Daleel (fatwa search app, Laya relevance judge) | `/home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag` | `youtube-fatwas` |

Paths below are relative to Tadqeeq unless they start with `daleel:`.
**Laya** is the small classifier the owner fine-tunes. The **engine** matches transcript spans to Quran and hadith.
The owner's principle: the engine should favour recall and Laya removes false positives. A missed hadith is
unacceptable; some Laya errors are acceptable.

## 3. Rules

- **Keys:** never write a key into any file in git, a notebook, a log, a document or agent memory, and never print it.
  Read it from `.env` (gitignored). Send it only to the base URL the owner gives. Do not guess endpoints.
- **Money:** the API is said to be unlimited. Do not use any other paid API without asking.
- **Machine:** 15 GB RAM, GTX 1050. One heavy job at a time. Run engine / Node / model work under
  `systemd-run --user --scope -p MemoryMax=6G`, with `NODE_OPTIONS=--max-old-space-size=3500`.
- **Git:** no commit or push unless the owner asks. No AI attribution lines in commits or PRs. In `daleel:`, leave the
  untracked summary `.md` and demo `.mp4` alone.
- **Existing labels:** never write into `data/laya_datagen/labels/sonnet*.json`, `findings.json` or `sprint.json`.
  Use new files (for example `labels/deepseek.json`).
- **Long runs:** save every API response as soon as it arrives, resume by skipping finished ids, and run in the
  background. The earlier harness saved only at the end and lost a whole paid run to a 10-minute timeout.
- **Publishing:** do not upload to Hugging Face or Kaggle without asking.
- Report results faithfully, with sample sizes. Say what was not tested.

## 4. API setup

Ask the owner to add these to `.env` in Tadqeeq (the key is not in this file on purpose):

```
DEEPSEEK_API_KEY=...
DEEPSEEK_BASE_URL=...
```

The base URL, the model name on that provider, the rate limits and the allowed concurrency are **unknown**. Ask for
what you cannot read from the provider's model list. On OpenRouter the model is `deepseek/deepseek-v4.1-flash-1017`
(1M context). Check whether the endpoint supports JSON mode, a thinking on/off switch and log probabilities; do not
assume it takes OpenRouter's `reasoning` / `usage` fields. Find the concurrency by raising it slowly (1, 2, 5, 10) and
backing off on 429 or errors. The existing OpenRouter keys are empty or expired.

## 5. Existing test harness and results

Folder `data/laya_datagen/results/deepseek/` (gitignored):

| File | Content |
|---|---|
| `api.py` | OpenRouter caller with thread pool, retries and cost log. Adapt it to the new endpoint: URL, key name, model, payload; remove the cost cap; **add per-response saving** |
| `cards.json` | `{guide, cards:[{id, card, user, sonnet}]}`: the 198 hand-labelled test cards |
| `t1.py` | job 1 runner and scorer. Only the scoring line runs now; the two `job(...)` calls were removed |
| `t1_off.json` | DeepSeek answers, thinking off |
| `calls.jsonl` | per-call tokens, latency, cost |
| `dump_cards.py` | rebuilds `cards.json`: `cd server && .venv/bin/python <script> <repo path> <output json>`. It aliases the old module name `backend.laya_datagen` that cached pickles still use |

Measured on 2026-12-02, 198 cards (171 real, 27 fake), 10 cards per call, no written text:

| | DeepSeek, thinking off (OpenRouter) | Sonnet high (saved) |
|---|---|---|
| Accuracy | 93.9% | 97.5% |
| Fakes caught | 16/27 | 22/27 |
| Real wrongly rejected | 1/171 | 0/171 |
| Boundary balanced accuracy (n≈142) | 0.38 | 0.78 |

Calling everything real scores 86.4%. Thinking off used about 500 input and 46 output tokens per card, about 3.4 s per
call. Thinking high used about 1,000 output tokens per card and about 50 s per call (up to 113 s; one call hit a
24,000 token limit), and **its answers were lost, so its quality is unknown**. Jobs 2–4 have not been tested.

## 6. The jobs, in the order to do them

Pass marks below are proposals. Show the owner the numbers and let them decide.

### Job 1: quote labels

- **Guide:** `server/wahy/laya/agent_eval_files/instructions.md` (use `agent_eval.guide()`, which drops the CLI part).
- **Card text:** `agent_eval.card_text()`. **Existing Sonnet labeller to copy:** `server/wahy/laya/autolabel.py`
  (replace `label_batch` with a DeepSeek call; keep the answer format and the `store` argument).
- **Gold:** `data/laya_datagen/datasets/laya_v1/test_user.jsonl`; verdict = highest-probability key in `gold`.
- **Scoring:** as in `t1.py`: IN_HADITH and PARAPHRASE count as real; report fakes caught, real wrongly rejected,
  accuracy and boundary balanced accuracy.
- **Output per card:** verdict (CORRECT, IN_HADITH, PARAPHRASE, FALSE, NOT_SURE), boundary (COMPLETE_SPAN,
  MISSING_START, MISSING_END, MISSING_BOTH, NONE), short reason.
- **To do:** run thinking on. If you tune the prompt, tune on the owner's other labelled cards (440 in total, loaded by
  `server/wahy/laya/sonnet_eval.py`), then score the 198 once.
- **Proposed pass:** at least 22/27 fakes caught and at most 2% of real quotes rejected. Do not use its boundary labels
  unless balanced accuracy gets close to Sonnet's 0.78. If it fails, propose DeepSeek as a first pass with Sonnet on
  rejections and doubtful cards, plus a random check of accepted ones.
- **For reference on the same test:** fine-tuned Laya 89–91% accuracy, 78–85% fakes caught, 6–10% real rejected.
- **Training data:** split by lecture and keep test lectures out. See `docs/laya-finetune/` and
  `server/wahy/laya/laya_dataset.py`.
- **New YouTube findings:** `youtube_fatwas/data/fatwas.jsonl`, each with `transcript` and `findings`
  (`id, type, unit_id, ref, word_start, word_end, spoken, canonical, laya`). These need their own card builder or the
  bundle format `card_text` expects.

### Job 3: quote extraction

- **Gold:** `youtube_fatwas/review/out/batch*.json`, per `video_id`: `gt_quotes[{type, ref, excerpt, finding_id}]`.
  It covers 500 fatwas: 151 with quotes, 228 quotes (132 Quran, 92 hadith, 4 dhikr). Reviewed by Sonnet, not a human.
- **Input:** `transcript` and `title` from `youtube_fatwas/data/fatwas.jsonl`. Do not show it the engine findings.
- **Definition of a quote:** copy the section "What counts as a quote" from `youtube_fatwas/review/RUBRIC.md`.
- **Output:** `{video_id, quotes:[{type, excerpt (copied exactly from the transcript), ref_guess}]}`.
- **Scoring:** same video, normalised Arabic, a match when at least half the words of the shorter excerpt overlap.
  Report recall per type and precision. Read the unmatched predictions: some may be quotes the reviewers missed.
  Reject excerpts that are not in the transcript.
- **Compare:** engine recall on this set is 0.90 Quran and 0.61 hadith + dhikr (`youtube_fatwas/docs/RESULTS-500.md`).
- **Proposed pass:** recall at least 0.90 on both. Then list the quotes DeepSeek finds that the engine misses.

### Job 2: relevance labels

- **Gold:** `daleel:data/evaluation_candidates_100.csv` joined on `id` with `daleel:data/evaluation_ground_truth.json`
  (49 answers-it, 13 related-only, 38 unrelated). Daleel's README suggests these are the owner's hand labels; confirm.
- **Task:** binary, `answers-it` vs `does-not-answer` (related-only counts as does-not-answer). Definitions:
  `daleel:app.py`, `LAYA_QUESTION_SCHEMA`. Previous labelling prompt: `daleel:notebooks/01_kaggle_dataset_generation_and_labeling_6k_balanced.ipynb`.
- **Baselines (Daleel README):** GPT-4o Mini 89% (macro F1 0.823), Gemini 3.5 Flash Lite 80%, an earlier DeepSeek
  Flash v4.1 79%.
- **Proposed pass:** at least 89% accuracy. Test thinking off and on. n=100 is small, so state that.
- **Mass data:** corpus `daleel:data/multi_scholar_clean.csv` (40,062 fatwas: `fatwa_id, source, title, answer, links,
  embed_text`; mean answer about 700 characters). Take candidates from retrieval so there are hard negatives, not only
  random ones. Format: `daleel:data/laya_finetune_binary_dataset.jsonl`. Split train/test **by question**, not by pair.
- **Known gap:** Daleel's judge accepts only 42/60 correct answers on YouTube fatwas against 86% on written ones, so
  include YouTube pairs. See `daleel:scripts/eval_youtube_judge.py` and `daleel:data/youtube_fawzan_test_questions*.csv`
  (keep those questions out of training).

### Job 4: structuring and splitting

- **Input:** raw transcripts (`youtube_fatwas/data/fatwas.jsonl`, and the Hugging Face dataset
  `ZenoAbderrahim/fawzan-youtube-fatwas`, synced under `daleel:data/extra/hf/`).
- **Method:** the model must not rewrite the sheikh's words. Cut the transcript into numbered segments (on punctuation),
  and have it return `{fatwas:[{start_segment, question_end_segment, title}]}`. Build question and answer texts in
  code from those numbers. Only the title is generated text, and it must not add a ruling that is not in the answer.
- **Splitting test with free gold:** join 6–10 consecutive fatwas into one stream and score the start positions
  (precision and recall). This is easier than real lectures, so also have the owner check real long ones.
- **Title and question checks:** no gold. Give the owner 30 samples to judge. YouTube titles are a rough reference.
- **Proposed pass:** boundary F1 at least 0.95 on the joined test and the owner accepts the 30 samples.
- **Related code:** `youtube_fatwas/kaggle/slice_lectures.py` (current slicing by length),
  `youtube_fatwas/kaggle/dataset_hub.py` and `daleel:scripts/build_extra_dataset.py` (dataset format Daleel loads).
  Daleel truncates long texts, and 3-minute slices fit every model.

## 7. Volume

| Job | Tokens per item, thinking off (in / out) | Data available |
|---|---|---|
| 1 | 500 / 46 (measured) | about 800 findings in the 2,043 transcribed fatwas, about 5,500 if all ~14k Fawzan get transcribed |
| 2 | about 600 / 40 (estimate) | 40k written fatwas, about 200k pairs at 5 each |
| 3 | about 350 / 100 (estimate) | about 54k written and audio fatwas |
| 4 | about 400 / 150 (estimate) | 2,043 now, about 14k later |

The limit is likely to be input data, not API capacity. Measure real throughput on the new endpoint and report how many
items per day each job can do. A daily task should process only new, unlabelled items and stop when there are none.

## 8. What to report to the owner

For each job: the test numbers next to the baselines, sample size, thinking setting, tokens and seconds per item,
items per day at the safe concurrency, a few real mistakes, and your recommendation (mass-run, first pass only, or do
not use). Put each job's scripts and outputs under `data/laya_datagen/results/deepseek/job<N>/`.

The owner is a final-year AI student focused on Laya fine-tuning. Explain new ideas plainly with an example, and give
your honest opinion on their choices.
