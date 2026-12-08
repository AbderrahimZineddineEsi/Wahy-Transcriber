# Handoff: Daleel Laya v2 Fine-Tuning Experiments (8 Runs + Multi-Slice Evaluation)

Date: 2026-12-06. Goal: compare continual fine-tuning vs. retraining from base, single-teacher (DeepSeek-only, MiniMax-only) vs. clean 3-teacher 20k (GPT-4o Mini official + MiniMax-M3.1 repaired + DeepSeek V4.1), and balanced vs. unbalanced training for Daleel's local relevance judge (`laya-multilingual`, 322M).

---

## 1. Projects, Data & Rules

| Resource | Path |
|---|---|
| Tadqeeq repo (where DeepSeek 10k lives) | `/home/zeno/Documents/work/new_projects/Wahy-Transcriber` |
| Daleel repo (corpus, old 10k, eval scripts, notebooks) | `/home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag` |
| Previous GPT-4o Mini raw pool (`10,044` pairs, `942` Qs; only `2,996` `official` clean!) | `daleel:data/dataset_10k_multi_scholar.csv` |
| MiniMax-M3.1 repaired written pool (`7,034` pairs, `692` Qs, full answers restored & re-labeled) | `data/laya_datagen/results/deepseek/minimax_relabel/minimax_7034_full.jsonl` |
| New DeepSeek 10k (`10,000` pairs, `1,667` Qs, zero leakage) | `data/laya_datagen/results/deepseek/job2_mass/daleel_deepseek_10k_full.jsonl` |
| Frozen dataset bundle (`v2_clean_3teacher`, 22.24 MB) | `data/laya_datagen/results/deepseek/daleel_laya_v2/daleel_laya_v2_bundle.zip` |
| 4-commit Kaggle notebook (`M1`–`M8`) | `data/laya_datagen/results/deepseek/daleel_laya_v2/daleel_laya_v2_kaggle.ipynb` |
| HF Experiment Hub (models, logs, preds, live leaderboard) | `ZenoAbderrahim/daleel-laya-v2-experiments` (private) |
| DeepSeek 10k report & pre-built splits | `data/laya_datagen/results/deepseek/job2_mass/report.md` |
| Previous training notebook (reference) | `daleel:notebooks/02_kaggle_laya_eval_and_finetune_9k.ipynb` |
| Current production model (`M0`) | `ZenoAbderrahim/laya-multilingual-fatwa-relevance` |
| Base untuned model | `convaiinnovations/laya-multilingual` |

**Rules (same as `deepseek-datagen.md`):**
- Never print or commit API keys; read from `.env`.
- Local laptop has 15 GB RAM + GTX 1050 (3 GB VRAM): run one heavy local job at a time under `systemd-run --user --scope -p MemoryMax=6G`. Heavy DDP fine-tuning runs on Kaggle (T4×2).
- Never overwrite existing label files or existing Daleel datasets/untracked demo files. Write all new scripts, splits, predictions, and reports to a new folder (e.g. `data/laya_datagen/results/deepseek/daleel_laya_v2/`).
- No git commit/push and no Hugging Face / Kaggle upload without asking.

---

## 2. Exact Clean 3-Teacher Data Inventory (`v2_clean_3teacher`)

**Critical bug discovered & fixed in old GPT-4o Mini CSV (`dataset_10k_multi_scholar.csv`)**:
- `7,048 / 10,044` rows (`new_6k_batch` + `big3_expansion`) had **`answer_text = NaN`** because `multi_scholar_clean.csv` names the column `answer`, not `answer_text`. GPT-4o Mini labeled those 7k rows from titles only (`16.0%` pos vs `official`'s `49.2%`), and `M0` trained on ~70% empty answers.
- We joined `(scholar, fatwa_id)` against `multi_scholar_clean.csv` to restore **7,034** full answers (dropping 14 truly empty rows) and re-labeled all **7,034** rows with **`MiniMax-M3.1-Flash`** (`94.8%` acc / `89.1%` pos recall on `eval_100`) using strictly 1-question-per-call prompts.
- Result: **950 label errors fixed (13.5%)** — **+813** recovered positives (`does-not-answer -> answers-it`) and **-137** false positives removed (`answers-it -> does-not-answer`), lifting pos rate from `16.0%` → **`25.6%`** (`1,801` pos).

| Pool | Total | `answers-it` (pos) | `does-not-answer` (neg) | Pos % | Unique Qs | YouTube pairs |
|---|---:|---:|---:|---:|---:|---:|
| **GPT-4o Mini (`official` clean only)** | 2,996 | 1,477 | 1,519 | 49.3% | 250 | 0 |
| **MiniMax-M3.1 (repaired 7k)** | 7,034 | 1,801 | 5,233 | 25.6% | 692 | 0 |
| **DeepSeek V4.1 (10k, repaired & verified)** | 10,000 | 3,721 | 6,279 | 37.2% | 1,667 | 2,840 (881 pos / 1,959 neg) |
| **Grand Total (Clean 3-Teacher 20k)** | **20,030** | **6,999** | **13,031** | **34.9%** | **2,609** *(0 overlap)* | **2,840** |

### Frozen Bundle Splits (`daleel_laya_v2_bundle.zip`, `version="v2_clean_3teacher"`, 0 test overlap)
Every pool is split **90/10 strictly by `question_id`** (`seed=20261206`; `ds_*` and `eval_100` SHA-256 checksums are byte-for-byte identical to Pair 1/2):

| Split | Train rows (pos %) | Val rows (pos %) | YouTube (tr / va) | Used by |
|---|---:|---:|---:|---|
| **`ds_bal`** | 6,730 (50.0%) | 712 (50.0%) | 1,596 / 166 | `M1`, `M3` *(done)* |
| **`ds_unbal`** | 8,994 (37.4%) | 1,006 (35.4%) | 2,561 / 279 | `M2`, `M4` *(done)* |
| **`mm_bal`** | 3,226 (50.0%) | 376 (50.0%) | 0 / 0 | `M7` *(Pair 4)* |
| **`mm_unbal`** | 6,349 (25.4%) | 685 (27.4%) | 0 / 0 | `M8` *(Pair 4)* |
| **`full_bal`** | 12,586 (50.0%) | 1,412 (50.0%) | 1,596 / 166 | `M5` *(Pair 3)* |
| **`full_unbal`** | 18,039 (34.9%) | 1,991 (35.5%) | 2,561 / 279 | `M6` *(Pair 3)* |

---

## 3. Previous Baseline (`M0`) Training Summary (for Reference)
- Trained in a **single session** from `convaiinnovations/laya-multilingual` on **5,420 balanced GPT-4o Mini pairs** (2,606 pos + 2,814 hard neg; 85/15 split by pair → 4,607 train including ~369 calibration holdout, 813 test).
- Settings: 4 epochs, DDP T4×2, AdamW (`lr_encoder=2e-5`, `lr_head=1e-4`, cosine to `1e-6`), `MICRO_BATCH=8`, `GRAD_ACCUM=4`, RLCD loss (`sigma: 0.4 → 0.1`, `w_sph=0.75`, `w_rps=1.0`), `max_len=1024`, `fatwa_answer[:1400]`, post-training temperature calibration.

---

## 4. The 9-Model Experiment Matrix (`M0`–`M8`, 4 Kaggle Pair Commits)

| ID | Pair | Status | Starting weights | Training data | Balance | LR (`enc / head`) | Epochs | Time (Kaggle T4×2) | Research question tested |
|---|---|---|---|---|---|---|---:|---:|---|
| **M0** | — | Baseline | `laya-multilingual-fatwa-relevance` | *(current production)* | — | — | 0 | — | Baseline |
| **M1** | `pair1` | **DONE** | `M0` (current) | DeepSeek 10k | **Balanced** (6,730) | `5e-6 / 3e-5` | 3 (best ep3) | **30.7 min** | Continual FT + balanced |
| **M2** | `pair1` | **DONE** | `M0` (current) | DeepSeek 10k | **Unbalanced** (8,994) | `5e-6 / 3e-5` | 3 (best ep1) | **39.6 min** | Continual FT + unbalanced |
| **M3** | `pair2` | **DONE** | `laya-multilingual` (base) | DeepSeek 10k | **Balanced** (6,730) | `2e-5 / 1e-4` | 4 (best ep1) | **40.7 min** | Pure DeepSeek balanced from base |
| **M4** | `pair2` | **DONE** | `laya-multilingual` (base) | DeepSeek 10k | **Unbalanced** (8,994) | `2e-5 / 1e-4` | 4 (best ep1) | **52.5 min** | Pure DeepSeek unbalanced from base |
| **M5** | `pair3` | Queued | `laya-multilingual` (base) | **Clean 3-Teacher 20k** | **Balanced** (12,586) | `1.5e-5 / 8e-5` | 3 (`pick_best`) | **~55–65 min** | Clean 3-teacher balanced from base |
| **M6** | `pair3` | Queued | `laya-multilingual` (base) | **Clean 3-Teacher 20k** | **Unbalanced** (18,039) | `1.5e-5 / 8e-5` | 3 (`pick_best`) | **~75–90 min** | Clean 3-teacher unbalanced from base |
| **M7** | `pair4` | Queued | `laya-multilingual` (base) | **MiniMax-M3.1 7k** | **Balanced** (3,226) | `1.5e-5 / 8e-5` | 3 (`pick_best`) | **~15–20 min** | Pure MiniMax (higher-recall teacher) balanced |
| **M8** | `pair4` | Queued | `laya-multilingual` (base) | **MiniMax-M3.1 7k** | **Unbalanced** (6,349) | `1.5e-5 / 8e-5` | 3 (`pick_best`) | **~25–35 min** | Pure MiniMax unbalanced |

### Pair 1 & Pair 2 (`M1`–`M4`) Completed Kaggle Results
*(Saved on `ZenoAbderrahim/daleel-laya-v2-experiments`, logs in `manually_kaggle_outputs/`)*

| Model | Val Acc | Val Macro F1 | Val Pos Rec | Val Neg Spec | Val AUC | Val YT Acc / Rec / MF1 | `eval_100` @0.50 (TP/TN/FP/FN) | `eval_100` AUC |
|---|---:|---:|---:|---:|---:|---|---|---:|
| **`M0` (before FT, bal val)** | 67.4% | 0.657 | 89.6% | 45.2% | 0.801 | — | — | — |
| **`M0` (before FT, unbal val)** | 68.2% | 0.681 | 89.6% | 56.5% | 0.853 | — | — | — |
| **`M1_cont_ds_bal`** | 77.4% | 0.774 | 78.6% | 76.1% | 0.853 | 82.5% / 81.9% / 0.825 | 76.0% (`26/50/1/23`) | 0.9036 |
| **`M2_cont_ds_unbal`** | 83.9% | 0.824 | 77.5% | 87.4% | 0.899 | 91.0% / 80.7% / 0.890 | 75.0% (`26/49/2/23`) | 0.9300 |
| **`M3_base_ds_bal`** | 78.6% | 0.786 | 77.2% | 80.1% | 0.858 | 86.1% / 85.5% / 0.861 | 79.0% (`30/49/2/19`) | 0.9156 |
| **`M4_base_ds_unbal`** | **84.7%** | **0.833** | 79.2% | **87.7%** | **0.909** | **91.8% / 85.5% / 0.901** | 76.0% (`27/49/2/22`) | **0.9298** |

**Key findings applied to Pair 3 & Pair 4:**
1. **From-base (`M3`/`M4`) beat continual FT (`M1`/`M2`)** on Val, YouTube, and `eval_100` — confirming old `M0`'s empty-answer bias was better discarded than preserved.
2. **Unbalanced (`M2`/`M4`) achieved stronger ranking** (`eval_100` ROC-AUC `0.930` vs `0.904`/`0.916`).
3. **Epoch-1 peak**: `M2`, `M3`, and `M4` all peaked at Epoch 1 (`--pick-best` restored Epoch 1 on all three). Reduced Pair 3 & Pair 4 to `epochs=3` and gentler `lr=1.5e-5 / 8e-5` (still with `--pick-best`).
4. **Strictness at `p=0.50`**: DeepSeek-only models had very few FPs (`1–2`) but `19–23` FNs at `p=0.50` (shifting cutoff to `p=0.24–0.28` lifts `M3` to `88%` and `M2`/`M4` to `86%`). Adding higher-recall MiniMax (`89.1%` pos recall) in Pair 3 (`M5`/`M6`) and testing MiniMax-only in Pair 4 (`M7`/`M8`) directly tests whether teacher blend fixes `@0.50` recall without sacrificing ROC-AUC.

---

## 5. Evaluation Plan (Build BEFORE Training Any Model!)

All 7 models (`M0`–`M6`) are evaluated on the **exact same 5 slices**, reporting every metric **per class** (`answers-it` and `does-not-answer` separately!) as well as overall:

### Primary Unseen Gold Benchmarks (Zero Leakage for ALL 7 Models)
1. **Slice A — Existing Written Gold (`n = 100`)**:
   - `daleel:data/evaluation_candidates_100.csv` + `evaluation_ground_truth.json` (49 `answers-it`, 13 `related-only`, 38 `unrelated`).
   - Report overall AND breakdown on `answers-it` vs `related-only` (hard neg) vs `unrelated`.
2. **Slice B — Existing YouTube Judge Eval (`n = 55` questions)**:
   - `daleel:scripts/eval_youtube_judge.py` on `youtube_fawzan_test_questions*.csv` (60 positives + easy negatives + unlabelled top-1).
   - Directly tracks the **42/60 → ?/60** YouTube recall fix (both `app_label` and `plain_label`).
3. **Slice C — NEW Independent Gold Test Set (`n = 1,000` pairs, ~170 brand-new unseen questions, 3 sub-buckets)**:
   - **C1 — Existing Written Scholars (`400` pairs)**: unseen questions across Ibn Baz, Ibn Uthaymeen, Al-Lajnah, Saleh Al-Fawzan (written) → tests *in-domain written* generalization & catches forgetting in `M1`/`M2`.
   - **C2 — Fawzan YouTube (`300` pairs)**: unseen questions & non-test videos → tests *in-domain spoken/ASR* generalization.
   - **C3 — Brand-New YouTube Sheikh (`300` pairs)**: transcribed via the new `youtube_fatwas/platform` (~150–300 short fatwas is enough to retrieve realistic hard negatives with Qwen3 + Mizan) → tests *true out-of-distribution (OOD) unseen scholar + ASR* generalization.
   - Strictly disjoint from `dataset_10k_multi_scholar.csv`, `daleel_deepseek_10k_full.jsonl`, `evaluation_candidates_100.csv`, and `youtube_fawzan_test_questions*.csv` (and excluding all 55 YouTube test `video_id`s).
   - Label all 1,000 pairs with **Gemini Pro** (independent of both GPT-4o Mini and DeepSeek teachers so neither teacher gets home-court bias!), using **single-question calls** (never mixing two questions in one prompt!) + agent supervision & spot-checking ambiguous cases.
   - Report overall Slice C **and** `C1`, `C2`, `C3` separately!

### Teacher-Pool & Per-Class Diagnostic Slices (GPT-4o Mini Data & DeepSeek Data)
4. **Slice D — GPT-4o Mini Pool (`dataset_10k_multi_scholar.csv`, 10,044 pairs)**:
   - Evaluate every model on **both** the **10% held-out val split** (unseen by `M3`–`M6`) **and** the **full 10,044 pool**, broken down **per class individually** (`answers-it` recall vs `does-not-answer` specificity) and **per scholar**.
   - **Mandatory transparency tag**: explicitly mark which cells are *in-sample* (`M0`, `M1/M2` prior, `M5/M6` train) vs *out-of-sample* (`M3/M4` full, `M5/M6` val). This cleanly reveals:
     - Whether `M1/M2` suffer **catastrophic forgetting** on GPT-4o Mini's positives or negatives when fine-tuned further on DeepSeek.
     - How well pure DeepSeek models (`M3/M4`) transfer to GPT-4o Mini's label distribution per class.
5. **Slice E — DeepSeek 10k Pool (`daleel_deepseek_10k_full.jsonl`, 10,000 pairs)**:
   - Evaluate every model on **both** the **10% held-out val split** (unseen by `M0`–`M6`!) **and** the **full 10,000 pool**, broken down **per class individually** (`answers-it` vs `does-not-answer`) AND **Written vs. YouTube**!
   - Cleanly reveals how `M0` fails on unseen DeepSeek written vs. YouTube pairs (recall vs. specificity), and compares `M1`–`M6` generalization on held-out DeepSeek questions.

---

## 6. Metrics & Analysis to Report for Every `(Model, Slice)` Pair

- **Raw confusion counts**: `TP, TN, FP, FN`
- **Per-class performance**:
  - Positive class (`answers-it`): **Recall** *(Daleel's top priority)*, **Precision**, **F1**
  - Negative class (`does-not-answer`): **Specificity (TNR)**, **NPV**, **F1**
- **Aggregate**: **Accuracy**, **Macro F1**
- **Threshold-independent & calibration**:
  - **ROC-AUC** and **PR-AUC** (tests if unbalanced `M2/M4/M6` learned better ranking than balanced `M1/M3/M5`!)
  - **Threshold sweep** (tuned on held-out val, evaluated on Slice C): check if `M6` (Unbalanced 20k) + tuned threshold beats `M5` (Balanced 12.6k) at `p = 0.5`!
  - **Brier score / ECE** (probability calibration) and **median GPU latency (ms/item)**.

---

## 7. Execution Status & Next Steps

**Completed & Ready for Parallel Kaggle Commits (`pair3` + `pair4`):**
- **MiniMax-M3.1 7k re-labeling**: `7,034 / 7,034` rows 100% complete (`0` missing, `0` empty answers) → `data/laya_datagen/results/deepseek/minimax_relabel/minimax_7034_full.jsonl`.
- **Updated frozen dataset bundle (`v2_clean_3teacher`)**: `data/laya_datagen/results/deepseek/daleel_laya_v2/daleel_laya_v2_bundle.zip` (22.24 MB; `ds_*` & `eval_100` SHA-256 identical to v1; adds `mm_*` and clean 3-teacher `full_*`; `0` test overlap).
- **Updated 4-commit Kaggle notebook**: `data/laya_datagen/results/deepseek/daleel_laya_v2/daleel_laya_v2_kaggle.ipynb` (`COMMIT_PAIR = "pair3" | "pair4"`, tuned `epochs=3`, `lr=1.5e-5/8e-5`, DDP/`GradScaler` warning fixes, v2-bundle safety guard, honest val-threshold transfer on `eval_100`).

**Next Steps:**
1. **Upload the updated `daleel_laya_v2_bundle.zip`** as a new version of your Kaggle Dataset.
2. **Run `pair3` (`M5+M6`, ~2.2–2.5 hr) and `pair4` (`M7+M8`, ~40–55 min) in parallel** on Kaggle (`GPU T4 x2`) — models, logs, and leaderboard auto-sync to `ZenoAbderrahim/daleel-laya-v2-experiments`.
3. **Build Slice C (`n = 1,000` Gemini Pro gold set: 400 written + 300 Fawzan YT + 300 new YT sheikh from platform)** with zero overlap against all training/eval sets.
4. **Run unified evaluation across `M0`–`M8`** on Slices A, B, C (`C1/C2/C3`), D, and E (per class individually + ROC-AUC + threshold sweep), then promote the winner to `ZenoAbderrahim/laya-multilingual-fatwa-relevance`.
