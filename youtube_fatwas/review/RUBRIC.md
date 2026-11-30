# Review rubric: Tadqeeq engine + Laya on YouTube fatwas

Each packet in `packets/<batch>.json` is a list of fatwas. Each fatwa has its title (the question as YouTube shows
it), the ASR transcript (Whisper large-v3-turbo; expect spelling slips), and the engine's **findings**: spans of the
transcript the engine matched to a Quran verse (`QURAN`), a hadith (`HADITH`) or a dhikr (`DHIKR`), each with the
spoken words, the matched canonical text, and Laya's verdict (`CORRECT` / `FALSE` / `NOT_SURE`, plus `boundary`).

You cannot hear the audio. Judge from the transcript; read through ASR slips (a misspelled verse is still a verse).

## What counts as a quote (ground truth)

A **quote** is a passage where someone (the sheikh, the questioner or the reader) says the actual words of a Quran
verse, a hadith (the Prophet's ﷺ words, or a companion's report of them), or a well-known dhikr/du'a, **at least a
recognisable phrase of ~3+ words**. Count it even when partial, or with small ASR errors.

Not a quote: naming a topic ("حديث أبي ذر", "آية الكرسي") without saying its words; the sheikh's paraphrase in his
own words; common formulas said in passing (بسم الله, الحمد لله, صلى الله عليه وسلم, رضي الله عنه, وفقكم الله,
نعم, السلام عليكم); a line of poetry (نظم) or a scholar's words.

## For each fatwa, write

```json
{
  "video_id": "...",
  "asr_quality": "good | fair | poor",
  "asr_note": "one short line, only if fair/poor or something notable (hallucinated tail, cut-off)",
  "gt_quotes": [
    {"type": "QURAN|HADITH|DHIKR", "ref": "best guess, e.g. البقرة 255 or 'إنما الأعمال بالنيات'",
     "excerpt": "the few transcript words where it is said", "finding_id": 123 }
  ],
  "findings": [
    {"id": 123, "real_quote": true, "ref_ok": true, "laya_ok": true, "boundary_ok": true, "note": ""}
  ]
}
```

- `gt_quotes`: **every** quote in the transcript, found by you, whether the engine found it or not. `finding_id` is
  the finding that covers it, or `null` if the engine missed it.
- `findings`: one entry per engine finding.
  - `real_quote`: is this span really a quote of that kind (by the definition above)?
  - `ref_ok`: when it is real, did the engine match the right verse/hadith (or an equivalent wording of the same
    hadith)? `null` when not real.
  - `laya_ok`: is Laya's verdict right? CORRECT on a real quote or FALSE on a non-quote → true. NOT_SURE → false.
  - `boundary_ok`: when real, do the span's edges cover the quote as said (Laya's `boundary` claims MISSING_START /
    MISSING_END if cut off)? true if the span is right, false if it is cut off or overruns. `null` when not real.
  - `note`: only when something is worth saying (≤ 1 line).

Be strict and consistent; do not guess hadiths you do not recognise as hadiths. When unsure whether something is a
quote, decide and add a note.
