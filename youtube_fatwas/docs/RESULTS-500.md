# 500 Fawzan fatwas: engine, Laya and Daleel

The first 500 videos of the playlist, run on 2026-11-30 with **engine v5 + fix 1** (`FIX-1-cue-after-honorific.md`),
Open Hadith Data and Laya r6 v3_mixed, then reviewed by Sonnet agents (13 batches, `../review/out/`). Snapshots after
each chunk are in `../data/reports/report_at_{300..500}.json`; the Daleel retrieval checks in `../data/daleel_checks/`.

## Ground truth

500 fatwas, **151 with at least one quote, 228 quotes** (132 Quran, 92 hadith, 4 dhikr). The engine table counts
findings for TP/FP and quotes for FN, so its totals differ slightly from these (two findings can cover one quote). ASR as graded by the
reviewers: 369 good, 125 fair, 6 poor (batch 6 graded everything "fair" without reading each one, so this is
rough). Reviewers judged 193 of the 194 findings directly; 1 was decided by position.

## Engine (what reaches Laya)

| | TP | FP | FN | Precision | **Recall** |
|---|---|---|---|---|---|
| Quran | 116 | 14 | 13 | 0.89 | **0.90** |
| **Hadith + dhikr** | 57 | 7 | 37 | 0.89 | **0.61** |
| All | 173 | 21 | 50 | 0.89 | 0.78 |

170 of 172 real findings point to the right text. The 2 wrong ones are hadiths that contain a verse being labelled as
the verse («إن الله سميع بصير» → الحج 75, «من قاتل لتكون كلمة الله هي العليا» → التوبة 40).

**Hadith recall is the problem, and it is stable:** 0.62 at 300, 0.64 at 350, 0.61 at 400, 0.60 at 450, 0.61 at 500.
Measured against your principle (the engine should favour recall, Laya removes false positives), the engine is
the wrong way round: precision 0.89, recall 0.61. 37 hadiths never reach Laya.

What the 37 misses look like (full list: `../data/report.json` → `engine_missed`):
- **Short, famous, said word for word, and in the corpus.** «من مس ذكره فليتوضأ», «إن الله طيب لا يقبل إلا طيبا»,
  «إنما هو بضعة منك» (missed twice), «خلق آدم على صورة الرحمن» (twice), «يد الله مع الجماعة», «العظمة إزاري
  والكبرياء ردائي», «أفضل الصلاة بعد المكتوبة قيام الليل», «لا شخص أغير من الله». This is the bulk. They are made of
  common words, so the word-by-word score never gets started: proposal 2 of `ENGINE_REVIEW.md`, phrase rarity.
- **Often said by the questioner**, inside the question («ما معنى حديث…», «هل يصح حديث…»).
- **Damaged by Whisper** («الشيخ» for «الشيب», «لا أعطي أنه» for «لأعطينه»), **paraphrased** («فيما معناه»), or
  **not in the corpus** (Hudhayfa's «لا اعتكاف إلا في المساجد الثلاثة», twice).

Fix 1 recovers 1 of them (0.60 → 0.61 over 500, no new FP). It was a real bug but a rare one.

## Laya (on the engine's 194 findings, positive = CORRECT)

| | TP | FP | FN | TN | Precision | **Recall** |
|---|---|---|---|---|---|---|
| Quran | 96 | 1 | 20 | 13 | 0.99 | **0.83** |
| **Hadith** | 56 | 5 | 1 | 2 | 0.92 | **0.98** |
| All | 152 | 6 | 21 | 15 | 0.96 | 0.88 (accuracy 0.86) |

**On hadith Laya does its job:** it kept 56 of the 57 real hadiths the engine handed it. Its errors, as training
targets for the next run:
- **20 real verses rejected (Quran FN).** Mostly short verse phrases used as names or terms in 'aqidah Q&A («ليس
  كمثله شيء», «ومكروا ومكر الله», «بديع السماوات والأرض», «ما ننسخ من آية»). This is the biggest Laya error class.
- **5 non-hadiths accepted (hadith FP).** Spans that read like a hadith: a description of a companion's act, a
  verse plus the sheikh's comment, a list of month names.
- **Boundaries:** of 172 real findings, 140 right and Laya agreed, 7 cut off and Laya flagged them, 12 right but Laya
  called them cut (a deliberately partial quote), 13 wrong and Laya said COMPLETE.

**End to end** (what reaches the Daleel answer): precision 0.96, recall 0.68. Of the 71 quotes lost, 50 are engine
misses and 21 are Laya rejections.

## Resources (GTX 1050 laptop, 370.8 min of audio)

| Stage | Total | Per fatwa (median) | Notes |
|---|---|---|---|
| YouTube download | 67 min | 6.5 s | half of all time; 2 empty downloads, both retried fine |
| Whisper turbo int8 | 56 min | 5.1 s | real-time factor 0.152 (1 h of audio ≈ 9 min) |
| Detection | 3.5 min | 0.27 s | CPU |
| Laya (132 fatwas, 194 findings) | 9 min wall | 1.3 s | ~1.0 s of model time per finding; wall time includes model swaps while Whisper shared the GPU |
| Daleel embed (GPU, fp32) | 114 s first build, then ~20 s per 50 fatwas | 0.13 s/text | incremental: only new or changed texts |

GPU: Whisper and Laya peak at 1.6 GB VRAM, the Daleel embedder at 2.5 GB. **RAM is the real limit**: twice,
`systemd-oomd` killed the editor's whole scope (server, jobs and session together) when the server and a second
model ran at once. With zram the laptop has about 4 GB to spare. Since then everything has run through
`../scripts/pipeline.sh`, one heavy job at a time, each in its own capped systemd unit.

## Daleel

500 fatwas indexed as **Saleh Al-Fawzan (YouTube)**, next to the 1,714 text fatwas of Fawzan.

- **Outro stripped:** videos 403–450 end with a spoken series outro («المكتبة الصوتية لمعالي الشيخ… فتاوى شرح كتاب
  العمدة…»). It is now removed from the answers, along with Whisper's "ترجمة نانسي قنقر" and "موسيقى" tails.
- **Title/answer mismatch check** (cosine of title vs answer, flag below 0.30): **1 in 500.** That's `d3uFzS2PD2M`,
  a video titled on qadar whose answer is about udhiya (0.197; the next lowest is 0.40, median 0.75). A real but
  rare problem. One more fatwa is a non-answer ("أدري والله"), which this check can't and shouldn't catch.
- **Retrieval test**, 55 questions written by the reviewers (natural, reworded), dense retrieval only (no rerank,
  no Laya):

  | | hit@1 | hit@3 | hit@5 |
  |---|---|---|---|
  | within the YouTube source | 71% | 93% | 95% |
  | over all 40,146 fatwas | 53% | – | 69% (hit@20 89%) |

  Of the 16 within-source misses, **5 are another Fawzan video answering the same question** (the playlist repeats
  questions, e.g. two videos on touching a child's awra while washing). Counting those, a right answer is first for
  44/55 (80%). The other 11 are real dense-retrieval misses: short queries like «هل التقيؤ ينقض الوضوء؟» pulled to a
  long general wudu fatwa. Daleel's reranker and Laya relevance stage exist for exactly this, and they are not part
  of this check.

## Next steps, by value

1. **Engine hadith recall (0.61).** Phrase-rarity seeding and scoring, plus the prose-frequency penalty, together
   (`ENGINE_REVIEW.md` proposals 2 + 3). The 500 reviewed fatwas are now a regression set big enough to measure it
   (96 hadith and dhikr quotes: one ≈ 1 point of recall).
2. **Laya training data from this run:** the 20 rejected verses (names and terms in 'aqidah) and the 5 accepted
   non-hadiths are labelled, real-world negatives and positives.
3. **Daleel:** test the 11 real misses through the app (rerank + Laya), and group near-duplicate fatwas (the same
   question answered in several videos).
4. **Engine follow-up from fix 1:** «الله» fuzzy-matches «الصلاة»; make «الله» exact-only (needs the golden tests).

## How it was made

1. **Fix 1 first:** traced the miss with `engine_diag.mjs`, fixed it in `v5.js` behind `fix.cueAfterFree`, pinned it
   with `engine/src/v5-fatwas.test.ts`, and checked golden + engine suite + `tsc`. Then traced the root cause by dumping
   the candidate's alignment («الله» ≈ «الصلاه»).
2. **Videos 101–500 in 50-video chunks** with `../scripts/pipeline.sh 0:300 300:350 … 450:500`, a systemd unit:
   server unit (transcribe → detect → Laya → collect), then the server is stopped and the Daleel embed and retrieval
   checks run in capped units. `run_tadqeeq.py` merges `state.json` per key under a lock, so phases can overlap safely.
3. **Reviews in the cloud, overlapping the local work:** after each chunk, `review_tools.py packets --first N` then a
   Sonnet (medium) agent with `review/RUBRIC.md`. It also wrote 5 test questions per chunk (a low-effort agent wrote
   15 for 101–250). The first 100 were not re-reviewed: their verdicts carry over by (reference, word span).
4. **Scoring:** `review_tools.py report` (quote found = any finding overlapping its words; finding real = reviewer's
   verdict), snapshot per chunk; `engine_sweep.mjs` with and without `BASELINE=1` for the fix's before/after; the
   final Daleel check over all 55 questions.
