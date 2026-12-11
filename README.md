<div align="center">

# تدقيق · Tadqeeq

**Turn an Islamic lecture into a clean transcript in which every Quranic verse, hadith and dhikr is found, checked and captioned.**

<img src="packaging/tadqeeq/screenshots/lecture-light.png" alt="Tadqeeq: a lecture transcript with the verses it quotes highlighted, next to the video" width="100%">

</div>

## What you can do with it

- **Bring a lecture in.** Paste its text, drop a `.txt`, `.srt` or `.vtt` file, paste a YouTube link, or upload an audio or video file.
- **Get the quotes found for you.** Every verse of the Quran (all 6,236, in the ten Qira'at), about 39,700 hadiths and a list of adhkar are searched for you, even when the speaker quotes only part of them.
- **Let AI check them.** With an optional free key, an AI model tells real quotes apart from the speaker's own words. It also flags a quote whose start or end was cut off.
- **Fix anything by hand.** Click a word to jump to it in the video. Add a quote that was missed, move a quote's edges, and undo or redo any change.
- **Export captions.** Download `SRT`, `VTT` or `ASS` subtitles. A verse or hadith is never split across two captions.
- **Write it up (Tafrigh).** Turn the transcript into a structured lesson with headings, the text studied and its explanation, then export it as Markdown, HTML or JSON.

Everything stays on your computer. The app runs in your browser, in Arabic or English, with a light and a dark theme.

<table>
  <tr>
    <td width="50%"><img src="packaging/tadqeeq/screenshots/lectures.png" alt="The lectures screen"><br><sub><b>Lectures:</b> paste text, a subtitle file, a YouTube link or a recording</sub></td>
    <td width="50%"><img src="packaging/tadqeeq/screenshots/editor.png" alt="The editor"><br><sub><b>Edit:</b> select words to add a quote that was missed</sub></td>
  </tr>
  <tr>
    <td colspan="2"><img src="packaging/tadqeeq/screenshots/lecture-dark.png" alt="A lecture in the dark theme"><br><sub><b>Dark theme</b></sub></td>
  </tr>
</table>

## Grave ASR mistakes caught and restored

Speech-to-text (`Whisper`) on Arabic Islamic lectures doesn't just make minor spelling typos — it routinely inverts theology, corrupts Allah's Names, or hallucinates random words inside Quranic verses and hadiths. Tadqeeq matches every quote against canonical sources and verifies it with **Laya**, rescuing transcripts verbatim (real outputs from [`youtube_fatwas/`](youtube_fatwas/README.md)):

| Recording | Raw Whisper ASR output | Restored by Tadqeeq + Laya | What Whisper broke |
|---|---|---|---|
| **Al-Fawzan**<br>[`4OeO5QlGgAo`](https://www.youtube.com/watch?v=4OeO5QlGgAo) | وهو الذي في السماء **إلى أم** وفي الأرض | ﴿وَهُوَ الَّذِي فِي السَّمَاءِ **إِلَٰهٌ** وَفِي الْأَرْضِ﴾ [الزخرف: 84] | Turned *"Deity / God"* (`إِلَٰهٌ`) into ***"to a mother"*** (`إلى أم`) inside a creed fatwa |
| **Al-Fawzan**<br>[`KPNh39sDEKk`](https://www.youtube.com/watch?v=KPNh39sDEKk) | ويبقى وجه ربك **بالجلال والإكره** | ﴿وَيَبْقَىٰ وَجْهُ رَبِّكَ **ذُو الْجَلَالِ وَالْإِكْرَامِ**﴾ [الرحمن: 27] | Turned Allah's Name *"Majesty & Honor"* (`الإكرام`) into ***"hatred / coercion"*** (`الإكره`) |
| **Al-Fawzan**<br>[`7AuOOjzHSS4`](https://www.youtube.com/watch?v=7AuOOjzHSS4) | آمنتم من في السماء أن **يخصف** بكم الأرض **فإذا تموت** | ﴿أَأَمِنتُم مَّن فِي السَّمَاءِ أَن **يَخْسِفَ** بِكُمُ الْأَرْضَ **فَإِذَا هِيَ تَمُورُ**﴾ [الملك: 16] | Turned *"swallow you… and suddenly it sways"* into ***"then she dies"*** (`فإذا تموت`) |
| **Al-Fawzan**<br>[`65y7A_Y1D1k`](https://www.youtube.com/watch?v=65y7A_Y1D1k) | **لا تشجد الرحام** إلا إلى ثلاثة المسجد الحرام **ومسجد الزيانة** والمسجد الأقصى | «**لاَ تُشَدُّ الرِّحَالُ** إِلاَّ إِلَى ثَلاَثَةِ مَسَاجِدَ الْمَسْجِدِ الْحَرَامِ **وَمَسْجِدِ الرَّسُولِ صلى الله عليه وسلم** وَمَسْجِدِ الأَقْصَى» [صحيح البخاري (1189)] | Mangled `تُشَدُّ الرِّحَالُ` into gibberish and corrupted *"Mosque of the Messenger"* into `مسجد الزيانة` |
| **Al-Anazi**<br>[`_rKE_E-TA1I`](https://www.youtube.com/watch?v=_rKE_E-TA1I) | صلاة الليل مثنى مثنى فإذا خشي أحدكم **مصطفى فلوتر** بركعة | «صَلاَةُ اللَّيْلِ مَثْنَى مَثْنَى فَإِذَا خَشِيَ أَحَدُكُمُ **الصُّبْحَ صَلَّى** رَكْعَةً» [صحيح البخاري (990)] | Hallucinated the proper name ***"Mustafa"*** instead of *"dawn \[approaching\], he prays"* |

## Start it

You need three free tools. Install them once:

| Tool | Why | Get it |
|---|---|---|
| **Node.js** 22.18 or newer | builds the app's screens | [nodejs.org](https://nodejs.org) (the LTS version) |
| **ffmpeg** | reads audio and video | Ubuntu/Debian: `sudo apt install ffmpeg` · macOS: `brew install ffmpeg` |
| **uv** | installs Python for the app | `run.sh` offers to install it for you |

Then download the app and start it:

```bash
git clone https://github.com/AbderrahimZineddineEsi/Wahy-Transcriber.git
cd Wahy-Transcriber
./run.sh
```

The first start takes a few minutes: it installs everything and downloads the Quran and hadith texts (about 90 MB). After that it starts in seconds. Your browser opens **http://127.0.0.1:8000** on its own. Press `Ctrl+C` in the terminal to stop the app.

**On Windows**, install [WSL](https://learn.microsoft.com/windows/wsl/install) (Ubuntu), open the Ubuntu terminal and follow the same steps.

## Your first lecture in one minute

1. On the **Lectures** screen, click **Sample lecture**. The verses and hadiths it quotes are highlighted right away.
2. Click a highlighted quote to see where it comes from. Open **Edit** to change it, or **Export** to download captions.
3. To use your own lectures, paste text, a YouTube link or a file on the same screen.

## Keys (optional and free)

Pasted text and subtitle files work with no key at all. Keys unlock the cloud features. Paste them on the **Settings** screen; they are saved only on your computer, in the `.env` file.

| Key | What it unlocks | Where to get it |
|---|---|---|
| **Groq** | Transcribing audio, video and YouTube links (fast, free tier) | [console.groq.com/keys](https://console.groq.com/keys) |
| **Gemini** | AI checking of quotes and Tafrigh (free tier) | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| **OpenRouter** | Use any of hundreds of other AI models instead (paid per use) | [openrouter.ai/keys](https://openrouter.ai/keys) |

Before any AI run, the app shows how many requests it will send and what they will cost, so nothing is spent by surprise.

**No internet key for transcription?** If you have an NVIDIA graphics card (3 GB is enough), you can transcribe on your own computer instead: start the app with `WAHY_EXTRAS="local-asr" ./run.sh`.

## More options

| Want | Do |
|---|---|
| another port | `PORT=9000 ./run.sh` |
| open it from your phone or another computer on the same network | `HOST=0.0.0.0 ./run.sh`, then open `http://<this computer's IP>:8000` |
| don't open the browser | `NO_BROWSER=1 ./run.sh` |
| where your data is | the `data/` folder (lectures, database, downloaded media). Back it up to keep your work. |

## Problems?

- **"Node.js is too old"**: install the LTS version from [nodejs.org](https://nodejs.org) and run `./run.sh` again.
- **Audio or YouTube fails**: check that `ffmpeg` is installed (`ffmpeg -version`) and that a Groq key is set in **Settings**.
- **The app shows an error**: open its **Error report** and press **Copy**, then paste it into a [new issue](https://github.com/AbderrahimZineddineEsi/Wahy-Transcriber/issues).

## Use case: Tadqeeq × Daleel — turning scholar archives into verified search datasets

Tadqeeq is designed not only as an interactive lecture editor, but as a reusable **verification engine** inside larger Arabic/Islamic pipelines. In [`youtube_fatwas/`](youtube_fatwas/README.md) (**Fatwa Farm**), Tadqeeq merges with **[Daleel](https://github.com/AbderrahimZineddineEsi/daleel)** (our semantic fatwa search engine) to convert raw YouTube playlists and Archive.org collections into clean, timestamped datasets on Hugging Face (`daleel-fatwas`):

- **Tadqeeq → Daleel:** Raw `Whisper` transcripts on Islamic audio frequently garble recited Quranic verses and hadiths, omit citations, and produce unsearchable blobs on long lectures. Tadqeeq fixes quotes from canonical corpora (`6,236` ayahs across the ten Qira'at + ~`39,700` hadiths + adhkar), uses **Laya** to drop false-positive matches in normal speech, strips boilerplate titles, and slices long lectures at natural pauses with `&t=` / `#t=` source links before embedding with `Qwen3-Embedding-0.6B`.
- **Pipeline → Tadqeeq:** Every run returns real, word-timed spoken recitations aligned to canonical verses and hadiths, alongside Laya-verified hard negatives (`FALSE`) and boundary flags (`MISSING_START` / `MISSING_END`), continuously expanding Tadqeeq's training and evaluation data across new speakers.

```mermaid
flowchart LR
  S["YouTube / Archive.org"] --> W["Whisper large-v3-turbo (word timings)"]
  W --> T["Tadqeeq Engine v5 + Laya"]
  T -->|"Restored quotes, [ref], false positives dropped"| P["Title cleanup + ~3 min pause slices + Qwen3-0.6B"]
  P -->|"Hugging Face (daleel-fatwas)"| D["Daleel Semantic Search"]
  T -.->|"Spoken-canonical alignments & hard negatives"| R["Tadqeeq Corpus & Laya Training Data"]
```

### Real before / after example (`cM5jNb-SQtg` · Sheikh Aziz Farhan Al-Anazi)

- **Title cleaned:** `كيف تكون الكسوة في كفارة اليمين؟ الشيخ عزيز فرحان العنزي` → `كيف تكون الكسوة في كفارة اليمين؟`
- **Raw Whisper transcript (4 misheard words, no citation):**
  > …لا **يؤخذكم** الله باللغو في أيمانكم ولكن **يؤخذكم** بما عقدتم الأيمان فكفارته إطعام عشرة مساكين من أوسط ما تطعمون أهلكم أو **كسوته** أو تحرير **رقبه** فمن لم يجد **في الصيام** ثلاثة أيام…
- **Tadqeeq + Laya output (`answer_tadqeeq` → Daleel `answer`):**
  > …﴿لَا يُؤَاخِذُكُمُ اللَّهُ بِاللَّغْوِ فِي أَيْمَانِكُمْ وَلَٰكِن يُؤَاخِذُكُم بِمَا عَقَّدتُّمُ الْأَيْمَانَ فَكَفَّارَتُهُ إِطْعَامُ عَشَرَةِ مَسَاكِينَ مِنْ أَوْسَطِ مَا تُطْعِمُونَ أَهْلِيكُمْ أَوْ كِسْوَتُهُمْ أَوْ تَحْرِيرُ رَقَبَةٍ فَمَن لَّمْ يَجِدْ فَصِيَامُ ثَلَاثَةِ أَيَّامٍ﴾ [المائدة: 89]…
- **What happened:** Engine v5 matched the verse despite ASR errors (`يؤخذكم` → `يُؤَاخِذُكُمُ`, `كسوته` → `كِسْوَتُهُمْ`, `رقبه` → `رَقَبَةٍ`, `في الصيام` → `فَصِيَامُ`), restored the Uthmani script + `[المائدة: 89]`, and Laya confirmed `CORRECT` (`COMPLETE`) while rejecting a redundant overlapping sub-span (`إطعام عشرة مساكين`) as `FALSE`.

<details>
<summary><b>Two more samples: Hadith + false-positive rejection in commentary, and phonetic ASR recovery</b></summary>

1. **Hadith fixed + false-positive Quran candidate filtered out (Sheikh Aziz Farhan Al-Anazi — [`74LDdMviVt4`](https://www.youtube.com/watch?v=74LDdMviVt4)):**
   - **Raw Whisper:** `…قال كل، واشرب، ولبس، وتصدق من غير إسراف ولا مخيل، قال العلماء هو الذي ينفق ماله كله…`
   - **Tadqeeq + Laya:** Restored `«كُلْ وَاشْرَبْ وَالْبَسْ وَتَصَدَّقْ فِي غَيْرِ سَرَفٍ وَلَا مَخِيلَةٍ» [بلوغ المرام (1453)]` (`CORRECT`), while rejecting the detector's false match on ordinary commentary `الذي ينفق ماله` → `[البقرة: 264]` (`FALSE`).

2. **Phonetic ASR errors in Quranic recitation (Sheikh Saleh Al-Fawzan — [`00J-eQl5VdI`](https://www.youtube.com/watch?v=00J-eQl5VdI)):**
   - **Raw Whisper:** `…وأعدوا لهم مستقاكم من قوة ومن رباط الخير…` *(turned «مَّا اسْتَطَعْتُم» into nonsense `مستقاكم` and *"steeds"* «الْخَيْلِ» into *"good"* `الخير`)*
   - **Tadqeeq + Laya:** `…﴿وَأَعِدُّوا لَهُم مَّا اسْتَطَعْتُم مِّن قُوَّةٍ وَمِن رِّبَاطِ الْخَيْلِ﴾ [الأنفال: 60]…`

</details>

### Measured results across runs

| Run | Volume | Quote Quality (Tadqeeq + Laya) | Daleel & Training Impact |
|---|---|---|---|
| **Fawzan 500** *(reviewed)* | 500 fatwas · 370.8 min audio | **96.2%** end-to-end precision · **98.2%** Laya hadith recall | **89.1% hit@1** (**100% hit@5**) in Daleel's reranked YouTube pool across `40,146` fatwas ([RESULTS-500.md](youtube_fatwas/docs/RESULTS-500.md)) |
| **Fawzan Kaggle Run 1** | 1,543 fatwas · 1,003 min (138 min wall) | 395 `CORRECT` · 88 `FALSE` across 342 fatwas w/ quotes | **2,043** indexed rows in `fawzan-youtube-fatwas` ([KAGGLE-RUN-1.md](youtube_fatwas/docs/KAGGLE-RUN-1.md)) |
| **Al-Anazi Kaggle Run 2** *(Fatwa Farm UI)* | 102 fatwas · 184.4 min in **16.5 min** (0 failures) | 132 `CORRECT` · 14 `FALSE` · 130 `COMPLETE` (60.8% w/ quotes) | Only **1** mismatch flag; powered Daleel's 300-pair OOD judge benchmark (**95.7%** acc) ([KAGGLE-RUN-2-ANAZI.md](youtube_fatwas/docs/KAGGLE-RUN-2-ANAZI.md)) |

Run the local **Fatwa Farm** control panel (`youtube_fatwas/platform/run.sh`, port `7870`) to inspect playlists or Archive.org collections, filter durations, clean titles, launch directly on Kaggle T4×2, review quotes with synchronized audio/video, and sync straight to Daleel — see the full walkthrough in [`youtube_fatwas/README.md`](youtube_fatwas/README.md).

## For developers

```bash
scripts/dev.sh     # hot reload: server on :8120, web app on :5173
scripts/test.sh    # every test: server (pytest, ruff), engine (vitest), web (vitest, tsc, eslint, Playwright)
```

`server/` is the FastAPI backend (Python 3.12), `engine/` is the quote detection and caption builder (TypeScript, run by Node), and `web/` is the React app. With the app running, the API documents itself at http://127.0.0.1:8000/docs.

**The developer version (studio).** The same app plus the research tools: the Training data and Request log screens, local Laya and "Save for Laya". Start it with `WAHY_EDITION=studio ./run.sh`. [docs/studio.md](docs/studio.md) covers it, along with Laya fine-tuning and running on Colab.

**Fatwa Farm (`youtube_fatwas/`).** Local Gradio control plane + 2-cell Kaggle T4×2 pipeline connecting Tadqeeq and Daleel over Hugging Face (`daleel-fatwas` datasets). See [youtube_fatwas/README.md](youtube_fatwas/README.md) and [youtube_fatwas/platform/README.md](youtube_fatwas/platform/README.md).

## Credits

Built on [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Groq](https://groq.com), [FastAPI](https://fastapi.tiangolo.com), [React](https://react.dev) and [yt-dlp](https://github.com/yt-dlp/yt-dlp), with the corpus from the Wahy-Finder project.
