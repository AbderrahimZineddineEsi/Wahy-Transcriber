# YouTube & Archive.org → Tadqeeq → Daleel (`youtube_fatwas`)

Turn any YouTube playlist/channel or Archive.org collection of Islamic lectures and short fatwas into a verified, searchable **[Daleel](https://github.com/AbderrahimZineddineEsi/daleel)** dataset — while growing **Tadqeeq**'s aligned audio-to-canonical-quote database.

This pipeline is one of the practical use cases built on top of Tadqeeq: rather than using Tadqeeq interactively on one lecture at a time, **Fatwa Farm** runs Tadqeeq's transcription, quotation detection, and Laya verification over entire scholar archives on Kaggle (`T4 × 2`), packages clean answers and passage slices with timestamp links, computes embeddings, and publishes datasets to Hugging Face (`daleel-fatwas`) that Daleel loads automatically.

---

## How Tadqeeq and Daleel merge into one pipeline

Raw speech-to-text (`faster-whisper`) on Arabic Islamic recordings frequently misspells Quranic recitation and hadiths, misses citations, strips episode context, and produces transcripts too long for embedding models (`1,024` tokens) when videos are full lectures. Merging Tadqeeq and Daleel fixes both sides:

```
  1. Source (YouTube / Archive.org)
         │
         ▼  Fatwa Farm Platform (local Gradio UI: inspect, filter durations, clean titles, estimate)
  2. Kaggle T4 × 2 Worker (`kaggle/fatwa_farm.py` + `asr_worker.py`)
         ├── Download audio (bot-check safe on YouTube; polite HTTP Range on Archive.org)
         ├── Whisper large-v3-turbo (2 workers/GPU, word-level timestamps)
         └── Tadqeeq API servers (Engine v5 + Open Hadith Data + Laya `r6-v3_mixed`)
                ├── Restores verified Quran / Hadith / Adhkar to canonical script + [ref]
                └── Rejects false detector matches (`FALSE`) so normal speech stays untouched
         │
         ▼  Post-processing (`kaggle/slice_lectures.py` + Daleel `build_extra_dataset.py`)
  3. Passage slicing & embedding
         ├── Short fatwas → 1 row/video (title = cleaned question, answer = Tadqeeq export)
         ├── Long lectures → ~3 min pause-aligned slices with `&t=` / `#t=` source links
         └── Qwen3-Embedding-0.6B (`1024`-dim) + title/answer cosine mismatch check (`< 0.30`)
         │
         ▼  Hugging Face Hub (`kaggle/dataset_hub.py`, tag: `daleel-fatwas`)
  4. Shared outputs for BOTH projects
         ├── Daleel app: auto-syncs `clean.csv` + `embeddings.pt` + `exclusions.json` per scholar
         └── Tadqeeq research: word timings, canonical alignments, `FALSE` hard negatives & boundary cases
```

---

## Real before / after examples (directly observed)

Every sample below comes verbatim from the published pipeline outputs (`fatwas.jsonl` and Daleel's `clean.csv`):

### 1. Fixing severe ASR errors on Quranic verses + filtering nested false fragments
**Sheikh Aziz Farhan Al-Anazi** — [`cM5jNb-SQtg`](https://www.youtube.com/watch?v=cM5jNb-SQtg)

- **Raw YouTube title:** `كيف تكون الكسوة في كفارة اليمين؟ الشيخ عزيز فرحان العنزي`
- **Cleaned Daleel question:** `كيف تكون الكسوة في كفارة اليمين؟`
- **Raw Whisper transcript:**
  > …يقول الله جل وعلا لا يؤخذكم الله باللغو في أيمانكم ولكن يؤخذكم بما عقدتم الأيمان فكفارته إطعام عشرة مساكين من أوسط ما تطعمون أهلكم أو كسوته أو تحرير رقبه فمن لم يجد في الصيام ثلاثة أيام…
- **Tadqeeq + Laya output (`answer_tadqeeq` → Daleel `answer`):**
  > …يقول الله جل وعلا ﴿لَا يُؤَاخِذُكُمُ اللَّهُ بِاللَّغْوِ فِي أَيْمَانِكُمْ وَلَٰكِن يُؤَاخِذُكُم بِمَا عَقَّدتُّمُ الْأَيْمَانَ فَكَفَّارَتُهُ إِطْعَامُ عَشَرَةِ مَسَاكِينَ مِنْ أَوْسَطِ مَا تُطْعِمُونَ أَهْلِيكُمْ أَوْ كِسْوَتُهُمْ أَوْ تَحْرِيرُ رَقَبَةٍ فَمَن لَّمْ يَجِدْ فَصِيَامُ ثَلَاثَةِ أَيَّامٍ﴾ [المائدة: 89]…

Whisper misheard `يُؤَاخِذُكُمُ` (`يؤخذكم`), `كِسْوَتُهُمْ` (`كسوته`), `رَقَبَةٍ` (`رقبه`), and `فَصِيَامُ` (`في الصيام`). Engine v5 matched the ayah and Laya confirmed `CORRECT` (`COMPLETE`), while rejecting a redundant overlapping sub-span (`إطعام عشرة مساكين`) as `FALSE`.

### 2. Restoring a Hadith + rejecting a false Quran match in the speaker's prose
**Sheikh Aziz Farhan Al-Anazi** — [`74LDdMviVt4`](https://www.youtube.com/watch?v=74LDdMviVt4) (*هل الإكثار من الصدقة يكون تبذير؟*)

- **Raw Whisper transcript:**
  > …لأن النبي عليه الصلاة والسلام قال كل، واشرب، ولبس، وتصدق من غير إسراف ولا مخيل، قال العلماء هو الذي ينفق ماله كله…
- **Tadqeeq + Laya output:**
  > …لأن النبي عليه الصلاة والسلام قال «كُلْ وَاشْرَبْ وَالْبَسْ وَتَصَدَّقْ فِي غَيْرِ سَرَفٍ وَلَا مَخِيلَةٍ» [بلوغ المرام (1453)] قال العلماء هو الذي ينفق ماله كله…
- **Why Laya matters:** Engine v5 proposed two candidates: the hadith (`ولبس ... ولا مخيل` → `بلوغ المرام (1453)`) and the sheikh's ordinary phrase `الذي ينفق ماله` → `[البقرة: 264]`. Laya marked the hadith `CORRECT` (fixing the ASR corruption) and the commentary phrase `FALSE`, keeping the explanation clean.

### 3. Restoring heavily corrupted Quranic words
**Sheikh Saleh Al-Fawzan** — [`drtyckyEGqI`](https://www.youtube.com/watch?v=drtyckyEGqI)

- **Raw YouTube title:** `[332 /641] الجهاد في سبيل الله هل هو بمعناه الخاص قتال الكفار..؟ الشيخ صالح الفوزان`
- **Cleaned Daleel question:** `الجهاد في سبيل الله هل هو بمعناه الخاص قتال الكفار..؟`
- **Raw Whisper transcript:** `…والذين جاهدوا فينا لنهدينهم سبولنا، وإن الله لماع المحسنين، وجاهدوا في الله حق جهاده…`
- **Tadqeeq + Laya output:** `…﴿وَالَّذِينَ جَاهَدُوا فِينَا لَنَهْدِيَنَّهُمْ سُبُلَنَا وَإِنَّ اللَّهَ لَمَعَ الْمُحْسِنِينَ﴾ [العنكبوت: 69] ﴿وَجَاهِدُوا فِي اللَّهِ حَقَّ جِهَادِهِ﴾ [الحج: 78]…`

### 4. Grave meaning-inverting ASR mistakes rescued verbatim

| Recording | Raw Whisper ASR output | Restored by Tadqeeq + Laya | What Whisper broke |
|---|---|---|---|
| **Al-Fawzan** · [`4OeO5QlGgAo`](https://www.youtube.com/watch?v=4OeO5QlGgAo) | وهو الذي في السماء **إلى أم** وفي الأرض | ﴿وَهُوَ الَّذِي فِي السَّمَاءِ **إِلَٰهٌ** وَفِي الْأَرْضِ﴾ [الزخرف: 84] | Turned *"Deity / God"* (`إِلَٰهٌ`) into ***"to a mother"*** (`إلى أم`) |
| **Al-Fawzan** · [`KPNh39sDEKk`](https://www.youtube.com/watch?v=KPNh39sDEKk) | ويبقى وجه ربك **بالجلال والإكره** | ﴿وَيَبْقَىٰ وَجْهُ رَبِّكَ **ذُو الْجَلَالِ وَالْإِكْرَامِ**﴾ [الرحمن: 27] | Turned Allah's Name *"Majesty & Honor"* into ***"hatred / coercion"*** (`الإكره`) |
| **Al-Fawzan** · [`7AuOOjzHSS4`](https://www.youtube.com/watch?v=7AuOOjzHSS4) | آمنتم من في السماء أن **يخصف** بكم الأرض **فإذا تموت** | ﴿أَأَمِنتُم مَّن فِي السَّمَاءِ أَن **يَخْسِفَ** بِكُمُ الْأَرْضَ **فَإِذَا هِيَ تَمُورُ**﴾ [الملك: 16] | Turned *"and suddenly it sways"* (`تَمُورُ`) into ***"then she dies"*** (`تموت`) |
| **Al-Fawzan** · [`65y7A_Y1D1k`](https://www.youtube.com/watch?v=65y7A_Y1D1k) | **لا تشجد الرحام** إلا إلى ثلاثة المسجد الحرام **ومسجد الزيانة** والمسجد الأقصى | «**لاَ تُشَدُّ الرِّحَالُ** إِلاَّ إِلَى ثَلاَثَةِ مَسَاجِدَ الْمَسْجِدِ الْحَرَامِ **وَمَسْجِدِ الرَّسُولِ صلى الله عليه وسلم** وَمَسْجِدِ الأَقْصَى» [صحيح البخاري (1189)] | Mangled `تُشَدُّ الرِّحَالُ` and corrupted *"Mosque of the Messenger"* into `مسجد الزيانة` |
| **Al-Anazi** · [`_rKE_E-TA1I`](https://www.youtube.com/watch?v=_rKE_E-TA1I) | صلاة الليل مثنى مثنى فإذا خشي أحدكم **مصطفى فلوتر** بركعة | «صَلاَةُ اللَّيْلِ مَثْنَى مَثْنَى فَإِذَا خَشِيَ أَحَدُكُمُ **الصُّبْحَ صَلَّى** رَكْعَةً» [صحيح البخاري (990)] | Hallucinated the proper name ***"Mustafa"*** instead of *"dawn \[approaching\], he prays"* |
| **Al-Fawzan** · [`00J-eQl5VdI`](https://www.youtube.com/watch?v=00J-eQl5VdI) | وأعدوا لهم **مستقاكم** من قوة ومن رباط **الخير** | ﴿وَأَعِدُّوا لَهُم **مَّا اسْتَطَعْتُم** مِّن قُوَّةٍ وَمِن رِّبَاطِ **الْخَيْلِ**﴾ [الأنفال: 60] | Corrupted `مَّا اسْتَطَعْتُم` into `مستقاكم` and *"steeds"* (`الْخَيْلِ`) into *"good"* (`الخير`) |

---

## Measured results across runs

| Run | Hardware & Setup | Volume | Quote Quality / Verification | Daleel / Downstream Impact | Report |
|---|---|---|---|---|---|
| **Fawzan 500** (reviewed) | Local GTX 1050 (3 GB), `turbo int8`, engine v5 + Fix 1, OHD | 500 fatwas (370.8 min audio) | 151 fatwas w/ quotes (228 GT); **96.2% end-to-end precision**, Laya hadith recall **98.2%** | 55-question check over 40,146 fatwas: **89.1% hit@1** (**100% hit@5**) w/ Daleel reranker | [docs/RESULTS-500.md](docs/RESULTS-500.md) |
| **Kaggle Run 1** (Fawzan) | Kaggle T4 ×2 (`1` ASR worker/GPU) | 1,543 fatwas (1,003 min audio) in 138 min | 342 fatwas w/ quotes (395 `CORRECT` / 88 `FALSE`) | Total **2,043** Fawzan fatwas in `ZenoAbderrahim/fawzan-youtube-fatwas` | [docs/KAGGLE-RUN-1.md](docs/KAGGLE-RUN-1.md) |
| **Kaggle Run 2** (Al-Anazi) | Upgraded Fatwa Farm platform, Kaggle T4 ×2 (`2` ASR workers/GPU) | **102** fatwas (`184.4` min, `26,572` words) in **16.5 min**, 0 failures | **62 / 102 (60.8%)** w/ quotes; **146 quotes**: **132 `CORRECT` (90.4%)**, **14 `FALSE` (9.6%)**, **130 `COMPLETE` (89.0%)** | `ZenoAbderrahim/aziz-anazi-youtube-fatwas`; only **1** mismatch flag; fueled Daleel's 300-pair OOD judge benchmark (`95.7%` acc) | [docs/KAGGLE-RUN-2-ANAZI.md](docs/KAGGLE-RUN-2-ANAZI.md) |

---

## Quick start

### Option A: Fatwa Farm local web platform (recommended)

```bash
youtube_fatwas/platform/run.sh          # opens http://127.0.0.1:7870
```

From the 6-tab Gradio UI (`Datasets`, `New run`, `Runs`, `Daleel`, `Review`, `Settings`) you can:
1. Inspect any YouTube playlist/channel or Archive.org item/collection, check duplicates against existing Hugging Face datasets (by ID and normalized title key), filter durations (`MIN_MINUTES` / `MAX_MINUTES`), and test multi-phrase title cleaning live.
2. Check slice fit against embedder/reranker/Laya token limits (`slice_lectures.py`) and view calibrated Kaggle session/GPU estimates.
3. Either **Copy settings cell** into an existing Kaggle notebook, **Download full notebook** (`.ipynb`), or **Launch on Kaggle** directly via the Kaggle CLI (attach a private Kaggle dataset containing `hf_token.txt` in **Settings → Kaggle dataset sources** for CLI pushes, or use *Add-ons → Secrets → `HF_TOKEN`* when running manually via *Save & Run All*).
4. Monitor live progress snapshots (`live/<run_id>.json`), continue runs stopped by YouTube's bot check without redoing finished videos, browse highlighted transcripts alongside the timestamped video/audio player, exclude bad clips (`exclusions.json`), and run Daleel sync + first-stage test search.

See [platform/README.md](platform/README.md) and [platform/SPEC.md](platform/SPEC.md) for full details.

### Option B: Standalone 2-cell Kaggle notebook

Import [kaggle/fatwa_farm_kaggle.ipynb](kaggle/fatwa_farm_kaggle.ipynb) into Kaggle (`GPU T4 ×2`, Internet **On**, Kaggle secret `HF_TOKEN` set to a Hugging Face write token), edit Cell 1 (`SOURCE_URL`, `DATASET`, `SCHOLAR`, `MODE`, `MIN_MINUTES`/`MAX_MINUTES`, `TITLE_STRIP_PHRASES`), and click **Save & Run All**. Cell 2 clones this branch and runs [`kaggle/notebook_main.py`](kaggle/notebook_main.py).

---

## Directory layout

| Path | Purpose |
|---|---|
| [`platform/`](platform/README.md) | Fatwa Farm Gradio app (`fatwa_platform/`), `run.sh`, `SPEC.md`, and pytest suite (`63` tests) |
| [`kaggle/`](kaggle/) | Kaggle 2-cell notebook (`fatwa_farm_kaggle.ipynb`, `make_notebook.py`), orchestrator (`notebook_main.py`, `fatwa_farm.py`), Whisper workers (`asr_worker.py`), Archive.org/YouTube source adapters (`sources.py`), pause-aware lecture slicer (`slice_lectures.py`), HF dataset publisher (`dataset_hub.py`), and tests (`40` tests) |
| [`docs/`](docs/) | Benchmark & technical reports: [RESULTS-500.md](docs/RESULTS-500.md), [KAGGLE-RUN-1.md](docs/KAGGLE-RUN-1.md), [KAGGLE-RUN-2-ANAZI.md](docs/KAGGLE-RUN-2-ANAZI.md), [AUDIO-SOURCES.md](docs/AUDIO-SOURCES.md), [ENGINE_REVIEW.md](docs/ENGINE_REVIEW.md), [FIX-1-cue-after-honorific.md](docs/FIX-1-cue-after-honorific.md) |
| [`runs/`](runs/2026-12-08_anazi/) | Tracked metadata snapshots of Kaggle runs (`summary.json`, `dataset.json`, `daleel_build.json`, `daleel_metadata.json`) |
| [`scripts/`](scripts/) | Local single-GPU laptop pipeline (`run_tadqeeq.py`, `pipeline.sh`), reviewer packet generator/scorer (`review_tools.py`), and engine diagnostics (`engine_diag.mjs`, `engine_sweep.mjs`) |
| [`review/`](review/RUBRIC.md) | Review rubric (`RUBRIC.md`), 500-fatwa review packets (`packets/`), and agent ground-truth verdicts (`out/`) |
| [`data/`](data/) | Local 500-fatwa benchmark outputs (`playlist.json`, `selection.json`, `report.json`, `reports/`, `daleel_checks/`) |

## Tests

```bash
cd youtube_fatwas/platform && uv run pytest -q             # 62 tests (passages, archive, hub, estimates, UI handlers)
RUN_HEAVY=1 uv run pytest -q -k search_worker              # +1 real Daleel search worker test (~3 GB RAM)
cd ../kaggle && ../platform/.venv/bin/python -m pytest -q  # 40 tests (notebook, slicer, engine parity, sources)
```
