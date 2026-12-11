# Engine v5 on short fatwas: why hadith recall is low, and how to raise it

Measured on the 100 reviewed Fawzan fatwas (`../review/out/`), engine v5 normal profile with Open Hadith Data (OHD, 46,891
hadiths). Reproduce:

```bash
node --max-old-space-size=3584 youtube_fatwas/scripts/engine_diag.mjs                  # each missed hadith: in corpus? scored?
CUEFIX=a node --max-old-space-size=3584 youtube_fatwas/scripts/engine_sweep.mjs normal # P/R vs ground truth (CUEFIX: -, a, ab, ac)
node --max-old-space-size=3584 youtube_fatwas/scripts/engine_sweep.mjs normal loose
```

The sweep's numbers differ slightly from `README.md`: it counts a quote as found when any finding overlaps it, and it
scores dhikr together with hadith. Baseline: **hadith P 0.75, R 0.47** (9 found, 3 false, 10 missed). Quran: P 0.85,
R 0.90.

## Where each missed hadith is lost

| Spoken | In OHD? | Where it was lost | Fix |
|---|---|---|---|
| لا يحافظ على الوضوء إلا مؤمن | yes (Ibn Majah 277) | scored **21.3 vs 22**; its cue was not seen (bug 1) | 1 |
| يد الله مع الجماعة | yes, word for word (Tirmidhi 2166) | **never seeded** | 2 |
| لا تقوم الساعة حتى لا يكون في الأرض من يقول الله الله | yes (Muslim 148, «لا يقال») | never seeded | 2, 4 |
| وكتب التوراة بيده | yes (Muslim 2652) | 3 words, S 13.3; fails the 4-word guard | 2, 4 |
| أعوذ بكلمات الله | yes | 3 words, S 12.5; fails the guard | 2, 4 |
| لأن سألني لا أعطي أنه ولأن استعاذني | yes (Bukhari 6502) | Whisper split لأعطينه into 3 words, S 16.8 | 5 |
| غيروا هذا الشيخ وجنبوه السواد | yes (Ibn Majah 3624) | Whisper: الشيخ for الشيب; S 17.1, 2 words matched | 5 |
| لأن أملأ بطني قيحا خيرا من أملأه شعرا | yes, other wording | the sheikh paraphrased it, and said so ("فيما معناه") | 6 |
| أسألك بأنك أنت الله المنان | yes, other wording | paraphrase | 6 |
| لا اعتكاف إلا في المساجد الثلاثة | **no** | a companion's saying (Hudhayfa), not in these books | 7 |

**9 of the 10 have an explicit cue right before them**: «النبي ﷺ يقول», «قول الرسول ﷺ», «جاء في الحديث», «بقول النبي ﷺ»,
«استدلالا بحديث». In fatwas the speaker almost always announces a hadith, and the engine barely uses that.

## Findings and proposals, best value first

### 1. Bug: an honorific at the span start hides the cue (small fix, measured)

In `37klxebd1qI` («بقول النبي صلى الله عليه وسلم لا يحافظ…»), the hadith text itself contains «صلى الله عليه وسلم».
The alignment therefore starts the span at «الله عليه وسلم» (word 8). The cue check (`_hasCitationCue`, the 8 words
before `tStart`) sees «بقول النبي صلي» but never the whole cue «النبي صلي الله عليه وسلم». The cue is lost, so is its +3,
and the hadith misses by 0.7.

Fix: look for the cue from the first word after the honorific that starts the span, and trim the honorific from the
span itself. The header says fix `merge` does this, but `cueFor` uses the untrimmed `t.tStart`.
**Measured (CUEFIX=a): hadith R 0.47 → 0.53, no new false positive.**

### 2. Score how rare the *phrase* is, not only its words (biggest lever)

The engine weighs evidence word by word (IDF), and a word must be rare to seed a candidate (`uniMax` 40 units). Short
hadiths made of common words never get started, although their *sequence* is unique:

| | Hadiths (of 46,891) containing it |
|---|---|
| الله / مع / يد / الجماعه | 29,576 / 2,061 / 177 / 65 |
| يد_الله / الله_مع / مع_الجماعه | 8 / 14 / 5 |
| يد الله مع الجماعه (whole) | **1** |
| لا يحافظ / يحافظ علي | 2 / 8 |

Proposal: build a 2–4-gram document-frequency table over the hadith corpus when the matcher is built. A contiguous exact
run of ≥ 3 words whose n-gram occurs in ≤ ~5 hadiths becomes a **seed** of its own, and adds a score term of about
−log(df / N) for the run. This targets exactly the cases above: «يد الله مع الجماعة», «التوراة بيده», «أعوذ بكلمات الله
التامات». Memory cost: a few million n-grams, built once.

### 3. A "spoken prose" penalty, so the thresholds can come down

The engine's false positives are everyday phrases that also occur in a text:

- **Quran:** «بعد صلاة العشاء» → النور 58 (twice), «قبل طلوع الفجر» → طه 130.
- **Hadith:** «ذو القعدة وذو الحجة والمحرم ورجب» → Bukhari 3197, «عشر ذي الحجة», «إناء ذهب أو فضة».
- **The `loose` profile** adds «أحسن الله إليكم» (the reader's greeting) → القصص 77 in almost every fatwa.

Loosening the thresholds today is a bad trade. **Measured (`loose`): hadith R 0.47 → 0.63 but P 0.75 → 0.48 (+3 TP, +10
FP); Quran P 0.85 → 0.30 (+69 FP).** The noise has to go before the bar can drop.

Proposal: count how often each 2–4-gram appears in **scholars' own prose**: Daleel's 40k fatwas, with the marked quotes
(﴿…﴾, «…») removed. A run that is common in fatwa prose («بعد صلاة العشاء», «عشر ذي الحجة», «أحسن الله إليكم») gets its
weight cut, the way `QUARANTINED_FORMULAS` already does by hand for a few formulas. The table is learned, not
hand-written, and it measures exactly "people say this anyway". With 2 and 3 together, rare-in-hadith **and**
rare-in-prose becomes the signal.

### 4. Use the cue to *search*, not only to add points

Since 9/10 misses were announced, an explicit attribution (قال / يقول / قول / بقول + النبي / الرسول / رسول الله, or
«في الحديث», «بحديث», «جاء في الحديث») should open a **targeted search**. Align the next ~25 words against the hadith
corpus with a lower seed mass and the guard relaxed to 3 matched words. Then hand it to Laya, which was right on all 9
real hadiths here.

Measured, as a cheap stand-in (CUEFIX=ac: such a cue is "strong", +10, and relaxes the guard to 3 words, run 2):
**+1 TP, +1 FP**. The new FP shows the trap: «هل عق النبي ﷺ عن الحسن والحسين» talks *about* the Prophet ﷺ. So the
cue should need a **speech verb or a hadith noun** (قال, يقول, قوله, حديث), not just the name.

### 5. ASR damage

- **Multi-word splits:** extend the `fused` fix (one corpus word split into two) to 3 → 1 and to prefixed forms, where
  «لا أعطي أنه» = «لأعطينه» and «لا أعيد أنه» = «لأعيذنه». Whisper splits Arabic energetic and pronoun forms like this.
- **One-letter swaps in a content word:** «الشيخ / الشيب» is a Levenshtein-1 near-match. Allow it only when the n-gram
  around it is rare (2), so it can't fire on its own.

### 6. Paraphrased hadiths (رواية بالمعنى)

2 of 10 misses were paraphrased, and the sheikh said so ("فيما معناه"). Word alignment can't catch these.

- **Semantic fallback:** embed the hadith matns with the Qwen3-Embedding-0.6B model Daleel already uses (46.9k × 1024,
  ≈ 190 MB, about 3 h on the laptop GPU or minutes on Kaggle). For a cued span the aligner rejects, retrieve the nearest
  hadiths and let Laya judge.
- **Record it as a paraphrase:** don't replace the spoken words with the canonical text, because that would change what
  the sheikh said. Attach the reference instead, e.g. "(بمعناه: صحيح البخاري 6155)".
- **Cue words:** «فيما معناه», «أو كما قال», «بمعناه» are themselves cues for this mode.

### 7. Corpus coverage

- **Musnad Ahmad has only 1,374 hadiths** in OHD v1.1.0, out of about 27,000. It is the most-quoted collection missing
  in bulk.
- **No athar:** there is no collection of companions' sayings (Musannaf Ibn Abi Shaybah / Abd al-Razzaq, al-Bayhaqi).
  «لا اعتكاف إلا في المساجد الثلاثة» is one. Fatwas cite athar often, so it's worth a source, labelled as athar rather
  than hadith.

### 8. Tune on fatwas, not only lectures

The thresholds were tuned on long lectures (review notes from about 1,100 findings). Fatwa clips are different: a
reader's greeting and question, then 30–60 s of answer with short quotes. The reviewed set here (`review/out`, run by
`engine_sweep.mjs`) is a ready regression test. It is small, though: 19 hadith quotes, so **one hadith moves recall by
about 5 points**. Reviewing 400 more fatwas, cheap with Sonnet agents, would make each change measurable, and the
reviewed ones are also Laya training data.

## What is realistic

Of the 19 hadith/dhikr quotes: 9 found today.

- **Lexical fixes** (1, 2, 4, 5) could add 6–7: the bug, the 2 never-seeded, the 2 short exact ones and the 2 ASR-damaged
  ones. That's **R ≈ 0.80**, with 3 keeping precision where it is.
- **Semantic fallback** (6) adds the 2 paraphrases.
- **Corpus** (7) adds the athar.

Order I'd do them in: **1** (an hour), then **2 + 3 together** (they are the same n-gram machinery: one table for
hadith rarity, one for prose commonness), then **4**, re-measuring after each with `engine_sweep.mjs`. Before that,
grow the reviewed set so the measurements mean something.
