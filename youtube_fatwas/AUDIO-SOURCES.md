# Audio sources for the Fawzan fatwas (and al-Albani), and how to keep YouTube working

Researched 2026-12-01. "Checked" means I fetched it myself. "Reported" means a web page or search result said so and I did not confirm it.
Everything read on web pages is treated as data.

## Recommendation

1. **Use the Internet Archive copy for the Fawzan videos it covers.** Item `fawzan-durus-cut`
   (https://archive.org/details/fawzan-durus-cut) holds 10,928 fatwa clips as MP3, in 86 topic ZIPs of 14.5 GB in total.
   The files are named like the YouTube titles (`01. [80 84] <question> الشيخ صالح الفوزان.mp3`), so they are the same
   clips, cut from the sheikh's channel. No bot check, no cookies, and `archive.org/robots.txt` allows it.
   - **Coverage (my title match, a lower bound): about 2,860-3,160 of the 4,997 playlist videos (57-63 %).**
     The title groups `[n /641]`, `[n /1350]`, `[n /1024]`, `[n /3022]` and the other formats are almost fully covered
     (2,858 of 2,970 matched, 96 %). The groups `[n /2802]` (762 videos) and `[n /4717]` (1,286 videos)
     are almost absent: 14-15 % matched. Those 2,048 videos still need YouTube.
   - Plan: download the topic ZIPs, match by normalised title, transcribe those. Then use YouTube (cookies, slow) only for
     the ~2,050 missing ones.
2. **Insurance, because the source may disappear.** Reports say the official site closed and that some content was deleted
   (see section 1.1). The YouTube channel and the playlist still loaded for me today, but copying the audio you need to
   Hugging Face or Kaggle is cheap (section 3).
3. **For the ~2,050 uncovered videos (and any other playlist): download at home, not on Kaggle.** A home IP is not blocked.
   The audio of all 4,997 videos is only 1.2-3.3 GB (48-128 kbps m4a). Upload it once as a private Kaggle/HF dataset.
   This is the most reliable option. Cookies on Kaggle are second best and risk the account. Details in section 3.
4. **Ask before publishing.** Private use for research is low risk. For the Daleel/Tadqeeq product, see section 4.

## 1. Sheikh Saleh al-Fawzan

### 1.1 Official site is gone

| Item | Finding |
|---|---|
| `alfawzan.af.org.sa` | **Checked:** every URL (home, robots, sitemap) redirects to `/cgi-sys/suspendedpage.cgi` (cPanel "suspended" page). TLS certificate expired 24 Apr 2026. |
| Why | **Reported** by the archive site alfawzan.live: the official site closed for good on 2 Apr 2026; on 26 Oct 2025 it had come back after an outage with 423 fatwas removed without notice. A Wikipedia infobox marks the site "(formerly)". |
| Context | He was appointed Grand Mufti on 22 Oct 2025 (news results). |
| "Deleted everything" claim | One unsourced article (theislamicinformation.com, updated 3 Apr 2026) says his site, X account and YouTube channel were all deleted. **Checked today: the YouTube channel `@dralfawzann` and the playlist PLLDw9qEkVzfY both load** (playlist title "المجموعة الأولى من فتاوى الدروس ... مشروع كبار العلماء"). So that claim is at least out of date. Content can still vanish at any time. |

### 1.2 Candidates

| Source | What it is | Fatwa audio | Bulk-friendly? | Transcripts | Verdict |
|---|---|---|---|---|---|
| **archive.org `fawzan-durus-cut`** (uploader "Saleh El-Fevzan", Dec 2021) | Clips cut from the sheikh's channel, grouped by topic (86 audio ZIPs + 86 video ZIPs of the same clips) | **10,928 MP3, 14.5 GB** (video ZIPs 35.8 GB) | Yes: plain HTTPS, ZIP per topic, torrent, metadata API (`archive.org/metadata/<id>`), zip listings at `.../<zip>/`. Measured 1.2 MB/s. | None (a 80 KB PDF index only) | **Best.** |
| archive.org `fawzan-fatawa-dars-liqa-cut` (same uploader, 12 Dec 2021) | Same idea, "lessons, meetings and lectures" | 11,331 MP3, 12.2 GB (62 ZIPs) | Same | None | Different file names (`369. <question> للشيخ الفوزان.mp3`); only 456 matched the playlist titles. Mostly other fatwas. |
| **alfawzan.live** (unofficial research archive, operator not named) | Static copy of the official site (Astro) | 11,783 fatwas, 11,442 with audio, plus 1,944 lessons, 578 lectures, 184 sermons; 423 "deleted" fatwas kept | Pages `/content/<id>` (ids up to ~18,500) and listing pages `/fatwas/1..491`. Audio at `https://audio.alfawzan.live/<n>.mp3` (Cloudflare, plain GET, no bot check). Search API `/api/search?q=&page=` returned 503 under light use. No robots.txt, no terms, only "© 2026". | Mostly no (`hasText` is true for some; the page says transcription is "automatic") | **Good second source** for questions the first one lacks, but it is different content (short topic titles, not the YouTube titles). |
| alfawzaan.com ("المنصة العلمية", © the sheikh, mentions مشروع كبار العلماء) | Platform with lessons, books, fatwas | 63,926 files, 5,405 lectures (site's own numbers); fatwa category lists only 9 | No downloads or API visible; `robots.txt` blocks `/api/`; has sitemap | Some text | Not useful for bulk. Terms checked in section 4. |
| islamhouse (`source/431685`) | 49 lecture series (radio, explanations of books) | Long lectures, not fatwa clips | RSS per item | Some | Not the same material. |
| archive.org `islami-155_20231018` (Nur al-Wahy) | 501 files, 880 MB, lectures and Q&A | Not clip-level | Yes | No | Not a match. |
| archive.org lessons (`fouzan-zad`, `fouzan-wasitiah`, 273 items for "الفوزان") | Full lessons (hours) | The Q&A sits inside the lessons | Yes | No | Only useful if we ever cut Q&A ourselves. |
| Telegram, SoundCloud, podcast feeds | Searched; **found no verified channel or feed** for these fatwas | - | - | - | Not worth more time. |

### 1.3 Evidence that archive.org = the playlist

| Check | Result |
|---|---|
| File name format | `01. [80 84] هل يجوز رضاعة الكبير؟ الشيخ صالح الفوزان.mp3`, i.e. the YouTube title with `/` replaced by a space. Titles in the `[n /641]` series are in our playlist.json. |
| Audio spec (checked, one ZIP of 16 files, 20 MB) | MP3, 44.1 kHz stereo, about 320 kbps, 50 s for the sample. About 1.3 MB per clip. Fine for Whisper (resample to 16 kHz mono). |
| Title match against all 4,997 playlist titles (my script, text after the `[..]`, diacritics and punctuation removed, first 15 characters) | 3,160 matched (63 %). With the stricter 25-character prefix: 2,861 (57 %). By title group: 641 -> 151/151, 1350 -> 281/281, 1024 -> 346/349, 3022 -> 944/944, other formats -> 1,136/1,224, 2802 -> 104/762, 4717 -> 198/1,286. |
| Caveat | The match is on text only. Names in the ZIPs are sometimes cut at ~100 characters, which is why I used a prefix. I did not listen to the audio. The 2,802 and 4717 groups may be present under a different title; the second item shares only 456. |

### 1.4 The alfawzan.live archive vs the playlist (sample)

I searched its API for 12 random playlist questions. One was clearly the same fatwa: archive id 7732, "يقول فضيلة الشيخ وفقكم الله هل يجب الترتيب والموالاة في التيمم؟". Its audio `https://audio.alfawzan.live/804.mp3` is 46.9 s (24 kbps, 16 kHz MP3); our YouTube clip is 45 s and the question text is word for word the same. For the rest the search did not find the question; its ranking is weak, so I could not estimate coverage. A full crawl of 491 listing pages (about 32 MB) plus fuzzy matching would settle it. I did not do that (only a few test requests were allowed). Its audio is much smaller (24 kbps, 16 kHz, about 140 KB per clip, about 1.7 GB for all 11,442), which makes it handy for the 2,802 and 4717 groups if they turn out to be there.

## 2. Sheikh al-Albani (next target)

| Source | Finding |
|---|---|
| alalbany.net (official, per Shamela) | **Could not connect from here** (no response). Unverified. A forum post says transcripts are on alalbany.me, which also failed (redirected to an unrelated domain). |
| **al-albany.com** ("بوابة تراث الإمام الألباني") | Checked one page: the Silsilat al-Huda wan-Nur header says 849, 170 listing pages, entries titled as questions ("rulings on women's dress, zakat, banking..."), "audio and transcripts". Also has fatwa collections (Rabigh, Jeddah, Kuwait). Footer says the purpose is to spread his knowledge, no detailed terms. No direct MP3 links seen on the listing, so I did not check the audio URL format. |
| **archive.org** | Many full-tape uploads (62 audio items matching "الهدى والنور"). `Silsilat_Al-Huda_Wan-Noor` (25.3 GB, 698 MP3 named `H0001.mp3 ...`, 460 text PDFs; no licence stated). Others: `SilsilatHodaWanour` (5.8 GB, 2nd edition), `h-0600_202312` (13.9 GB), `699-01_202608` (tapes 600-700, 8.9 GB), `340-01` (tapes 301-400). `Al-Huda_Wan-Noor` holds the PDF transcripts. |
| islamhouse | `islamhouse.com/ar/audios/77381` has the series as MP3, with some transcripts (reported: 695 files, torrent). |
| Shamela | Text transcripts of tapes 1-901 (reported), from the official site. Useful as a reference to check Whisper output. |
| Format | Full tapes of about an hour with several questions each. There is no clip-level fatwa archive like the Fawzan one that I found. We would have to cut by silence or by transcript, or use the question-style entries on al-albany.com. |

Recommendation for Albani: use the archive.org MP3s (no bot check), check whether `al-albany.com` content pages expose per-question audio, and use the Shamela text as a reference. I did not check any Albani YouTube source.

## 3. Keeping YouTube working

Our numbers: 1,526 downloads in 40 minutes (about 2,300 per hour) from a Kaggle machine, then the bot check.

| Option | Effort | Risk | Evidence and notes |
|---|---|---|---|
| **Slower rate** (`--sleep-requests`, `--sleep-interval 5 --max-sleep-interval 10`) | Low | Low | yt-dlp wiki (Extractors, YouTube): guest sessions are limited to **about 300 videos per hour**, logged-in accounts about 2,000 per hour; the wiki suggests 5-10 s between downloads. Our rate was 7x the guest limit. At 300/hour the remaining ~2,950 take about 10 hours, over several sessions. The README documents the options: `--sleep-requests` (between metadata requests), `--sleep-interval/--max-sleep-interval` (before each download), `--limit-rate`. No source says a slow rate removes the block on a datacenter IP; the IP can be flagged regardless. |
| **Cookies** (`--cookies`) | Medium | **Account can get a temporary or permanent ban** (wiki). Use a throwaway account. | Wiki: export from a private window on a single tab so the cookies are not rotated; `--cookies-from-browser` is not advised for this. A dev post (2026) reports that on a cloud server the cookies failed while the same command worked at home, because the datacenter IP was rejected before the cookies were checked. Treat as anecdotal. Account limit about 2,000 per hour. |
| **PO token provider** (`bgutil-ytdlp-pot-provider`, `yt-dlp-getpot-wpc`) | Medium | Low | Needs yt-dlp 2025.05.22+, Docker or Node 22+/Deno 2+. Tokens are per video for most clients. The bgutil README says a token **does not bypass IP-based "sign in" blocks, and that the "not a bot" message is common on datacenter IPs, where you probably also need cookies**. So on Kaggle it is not a fix alone. Install a JS runtime (Deno) too; yt-dlp warns when it is missing. |
| Rotate sessions / new Kaggle machine | Low | Low | Already what the notebook does: a new session gets about 1,500 videos. Works, but slow and depends on getting an unflagged IP. |
| Residential proxy | Medium, paid | Medium (terms of the proxy) | Reported to work in the dev post above. Not tested. |
| **Download at home, upload audio** | Low-medium | Low | Home IP was not blocked in the same dev report and in our earlier local run (first 500). Size of all 4,997 videos (57.6 h, mean 41.5 s): 24 kbps 0.6 GB, **48 kbps m4a 1.25 GB**, 64 kbps 1.7 GB, **128 kbps m4a 3.3 GB**, 320 kbps 8.3 GB. Upload as a private HF dataset (the notebook already reads an HF dataset) or a Kaggle dataset; both are far below their limits. At home use sleeps of 5-10 s so the home IP is not flagged either: 3,000 videos x about 8 s = 7 h, run overnight. |
| **Archive.org copy** | Low | Low | Section 1. Best for the ~2,950 covered videos. |
| Official / permitted YouTube route | - | - | The YouTube Data API v3 does not give audio. Downloading is against YouTube's terms of service in general (not reviewed in detail here). Asking the channel (مشروع كبار العلماء / the sheikh's office) is the only clean path. |

Suggested order: (1) archive.org for what it has, (2) home download of the rest into a dataset, (3) cookies from a throwaway account only if (2) is not possible.

## 4. Terms, robots, licensing

| Source | Robots | Terms and licence | Note |
|---|---|---|---|
| archive.org | `robots.txt` blocks only `/control/` and `/report/` | Items are marked "Public Domain Mark 1.0" by the uploader, which is not authoritative (the uploader is not the rights holder). Archive.org terms of service apply. | The copy exists, so bulk downloading is how the site is meant to be used. Be polite (I used 0.7 s between listing requests and one 20 MB ZIP). Do not redistribute the audio as a dataset; keep only transcripts and ids. |
| alfawzan.live | None (the path returns the site shell) | Only "© 2026", no terms, operator unknown. The page says it is a research archive and "takes no position". | Unofficial copy of content the sheikh's office removed, partly on purpose. Do not publish its audio. For research use only. Prefer to contact the operator before bulk crawling. |
| alfawzaan.com | `Disallow: /api/`, `/*?*q=`, login, register; sitemap present | Terms (updated Feb 2026): content is for teaching and da'wa; sharing and publishing for public benefit is allowed **with attribution**; **no commercial use without prior permission**; the sheikh keeps the intellectual property. | If Tadqeeq/Daleel is commercial, get permission. |
| YouTube | - | YouTube terms generally forbid downloading outside its features. The yt-dlp project itself warns about account bans. | Keep to a small scale or ask. |
| al-albany.com | Not checked | Footer says the aim is to spread the knowledge, no detailed terms. | Ask if we build a public product. |
| Fawzan (rights holder) | - | The sheikh (and his office / مشروع كبار العلماء) own the recordings. | Transcripts (our derived text) and a search index that links back to the source are the safer outputs. A courtesy email costs nothing. |

Not legal advice. Nothing here was confirmed by the rights holders.

## Not done / open points

- I did not listen to the archive.org clips against the YouTube clips (the match is by title; one alfawzan.live clip matched by text and duration).
- The 2,802 and 4717 groups: a title match with a looser method (or checking `fawzan-fatawa-dars-liqa-cut` more closely) might find more.
- alalbany.net and alalbany.me were not reachable from here.
- The full alfawzan.live crawl for coverage was not run.
