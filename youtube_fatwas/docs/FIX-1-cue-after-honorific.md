# Fix 1: a hadith cue hidden by the honorific it ends with

Commit `7957b72` on branch `youtube-fatwas`. Engine v5, switch `fix.cueAfterFree` (on by default).

## The symptom

Fatwa `37klxebd1qI` (Whisper's words):

> يقول فضيلة الشيخ وفقكم الله **بقول النبي صلى الله عليه وسلم** «لا يحافظ على الوضوء إلا مؤمن» فلو أن هناك شخصا يتوضأ كل ساعة…

The hadith is Ibn Majah 277, it is in Open Hadith Data, and the sheikh announces it plainly. The engine found it:
the candidate matched 7 words, an exact run of 6, and scored **S = 21.3**. The bar for a hadith candidate is
**22**, so the engine dropped it. A cue («قال النبي ﷺ» and similar) adds **+3**, which would have given 24.3, but the
engine reported `cue = false` for this candidate.

## The cause

Two facts meet here.

1. **The candidate's span starts inside the honorific.** Measured with `engine_diag.mjs`: the hadith candidate's
   `tStart` is word 8, «الله», in the middle of «صلى الله عليه وسلم»:

   ```
   5:بقول 6:النبي 7:صلي | 8:الله 9:عليه 10:وسلم 11:لا 12:يحافظ 13:علي 14:الوضوء 15:الا 16:مءمن
                        ^ candidate tStart = 8
   ```

   **Why it starts there (verified with the candidate's alignment):** transcript word 8, «الله», is aligned to
   hadith word 7, «الصلاه», then the free words «عليه وسلم» (9–10) are crossed at no cost, and the real quote
   begins at word 11:

   ```
   transcript 8..16  «الله عليه وسلم لا يحافظ علي الوضوء الا مءمن»
   hadith     7..13  «الصلاه ولا يحافظ علي الوضوء الا مءمن»
   ```

   «الله» ≈ «الصلاه» comes from v3's fuzzy matcher (`v3.js`, `matchWordWithQiraat`, the ASR fallback): two words of
   4+ letters within one edit *after medial alefs are removed* match at quality 0.85. «الصلاه» without its medial
   alef is «الصله», one letter (ص) away from «الله». So the most common word in any Islamic speech fuzzy-matches one
   of the most common words in the hadith corpus. That one spurious word is also why the candidate showed
   "matched 7, exact run 6". (It is *not* that the hadith text holds the honorific: OHD's matn starts at
   «اسْتَقِيمُوا» and has none. An earlier version of this report said otherwise; that was wrong.)

2. **The cue is looked for before `tStart`.** `_hasCitationCue` (v3.js) scans the 8 words before the span for a cue
   such as «النبي صلي الله عليه وسلم». With `tStart = 8` the window is words 0–7, which ends at «صلي». The cue needs
   words 6–10, so it can never be seen. `_hadithCueStrength` (v5) has the same limit.

v5 already knows a finding must not start inside an honorific: `_trimParenthetical` moves the start of such a finding
to word 11. But it runs at **output**, on accepted findings. The cue is decided earlier, in `_finalize`, on the
**untrimmed** span. So the trimming was right but too late to help the cue.

## The fix

In `_finalize`, the cue is looked for before the span's first word that is not *free* (an honorific or aside, the
same `this._free` mask the trimming uses), which is where the trimmed finding will start:

```js
const cueStart = (t) => {
  let s = t.tStart;
  if (P.fix.cueAfterFree && t.type !== "QURAN" && this._free) while (s < t.tEnd - 1 && this._free[s]) s++;
  return s;
};
// cueFor(g): the hadith and dhikr cue checks now use cueStart(t) instead of t.tStart
```

- **Hadith and dhikr only.** Quran cues are unchanged: Quran detection is already strong (recall 0.90), and the
  Quran cue logic has its own rules about hadith markers nearby that I did not want to disturb.
- **The span stays bounded:** `s < t.tEnd - 1`, so a span made only of free words can't run past its end.
- **A switch like the other v5 fixes:** `detect(words, { engine: "v5", v5: { fix: { cueAfterFree: false } } })`
  gives the old behaviour, so the effect can be measured on and off.
- **Nothing else changes:** the score, thresholds and guards are untouched. The fix only stops the cue from being lost.

## Verification

| Check | Result |
|---|---|
| Golden findings (4 lectures × v3, v4, v5, v5:loose; 57 tests) | all pass: no golden finding changes |
| Rest of the engine suite (213 tests) and `tsc` | pass |
| New `engine/src/v5-fatwas.test.ts` (real corpus + Open Hadith Data) | finds Ibn Majah 277 starting at «لا»; with the switch off, finds nothing |
| First 100 fatwas, re-detected through the app | findings identical to before, plus **one** new one (Ibn Majah 277 in `37klxebd1qI`); none lost or moved |

Measured against the reviewed ground truth (`engine_sweep.mjs`, `BASELINE=1` for "before"):

| Fatwas reviewed | Hadith quotes | Hadith recall before → after | Hadith FP | Quran |
|---|---|---|---|---|
| 100 | 19 | 0.47 → **0.53** | 3 → 3 | unchanged |
| 247 | 48 | 0.58 → **0.60** | 8 → 8 | unchanged |
| 500 | 96 (by position) | 0.60 → **0.61** | 12 → 12 | unchanged |

## A follow-up it points to (not done)

The spurious «الله» ≈ «الصلاه» match can add noise wherever «الصلاة» appears in a hadith, not only here. Making
«الله» match exactly only (no fuzzy variants), as some formula words already are, would remove it at the root. That
changes matching everywhere, so it needs the golden tests and a sweep on the 500 reviewed fatwas before it can go in.

## What it does not do

It recovers one hadith in 247 fatwas. That is the only place this pattern occurs in this data, so the fix is right
but small. The remaining hadith misses (19 in 247, see `ENGINE_REVIEW.md`) are mostly short, famous hadiths of
common words, said word for word and present in the corpus («إن الله طيب لا يقبل إلا طيبا», «يد الله مع الجماعة»,
«العظمة إزاري والكبرياء ردائي», «أفضل الصلاة بعد المكتوبة قيام الليل»). Those need proposal 2 of the review (scoring
how rare the *phrase* is, not only its words), not cue fixes.
