"""Cut long videos (lectures) into overlapping passages for Daleel. Stdlib only.

A fatwa video is short: one video = one Daleel row. A lecture is not: Daleel's embedder reads at most 1,024 tokens
and the reranker 2,048, so a 60-minute lecture becomes ~20 passages of ~3 minutes, each with its own row, its own
embedding and a link that opens the video at the passage's start.

    rows = [json.loads(l) for l in open("fatwas.jsonl")]           # whole videos, from fatwa_farm.py
    passages = process(rows, "auto", threshold_min=20, slice_min=3, overlap_s=20)

    python slice_lectures.py --input fatwas.jsonl --output passages.jsonl --mode auto --threshold-min 20 \
        --slice-min 3 --overlap-s 20

Modes: `fatwa` = one row per video, videos longer than threshold_min dropped; `lecture` = every video sliced;
`auto` = videos up to threshold_min whole, longer ones sliced. Whole rows pass through unchanged.

A passage's answer is its words with every Laya-CORRECT finding replaced by its canonical text, written exactly as
Tadqeeq's txt export writes it (`/api/lectures/{id}/export/txt?script=standard&show=CORRECT`, engine/src/export.ts
`formattedText`, plain): «…» / ﴿…﴾ / 〖…〗 then ` [ref]`; of two findings starting on the same word the later wins,
and a finding inside an earlier one is read as speech. Cuts fall at the longest pause (gap between two words)
within ±CUT_WINDOW_S of the target, never inside a finding.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

# Measured on the 2,043 Fawzan fatwas (1,374 min of audio; 2026-12-01): Qwen3-Embedding-0.6B tokens of the cleaned
# answer per audio minute (aggregate 213; median 205, p90 296, p95 335 over videos >= 30 s) and characters of
# answer_tadqeeq per audio minute (aggregate 548; p90 ~650). TITLE_TOKENS: a passage title "<title> · الجزء k/n
# (mm:ss–mm:ss) — " (median 49, p90 60), which Daleel embeds in front of the answer.
TOKENS_PER_MIN = 213
CHARS_PER_MIN = 548
TOKENS_PER_MIN_P90 = 296   # a dense speaker (p90 of the same 2,043 fatwas): the safe bound for warnings
CHARS_PER_MIN_P90 = 650
TITLE_TOKENS = 50
LIMITS = {"embed_tokens": 1024, "rerank_tokens": 2048, "laya_chars": 3000}
CUT_WINDOW_S = 20.0
MODES = ("fatwa", "lecture", "auto")

BRACKETS = {"QURAN": ("﴿", "﴾"), "ayah": ("﴿", "﴾"), "HADITH": ("«", "»"), "hadith": ("«", "»"),
            "ADHKAR": ("〖", "〗"), "dhikr": ("〖", "〗")}


# ---- estimates --------------------------------------------------------------------------------------------------
def plan(duration_s: float, slice_min: float, overlap_s: float) -> int:
    """Number of passages a video of `duration_s` is cut into: the fewest slices of at most slice_min minutes that
    cover it with `overlap_s` seconds shared between neighbours (slice_video spreads them evenly)."""
    length = 60.0 * slice_min
    if duration_s <= length or length <= overlap_s:
        return 1
    return max(1, math.ceil((duration_s - overlap_s) / (length - overlap_s) - 1e-9))


def fits(slice_min: float) -> dict:
    """Whether a passage of slice_min minutes fits the embedder, the reranker and Laya: for an average speaker
    (embed/rerank/laya) and for a dense one (the *_p90 keys; False there = some passages get truncated)."""
    est_tokens = round(slice_min * TOKENS_PER_MIN + TITLE_TOKENS)
    est_chars = round(slice_min * CHARS_PER_MIN)
    p90_tokens = round(slice_min * TOKENS_PER_MIN_P90 + TITLE_TOKENS)
    p90_chars = round(slice_min * CHARS_PER_MIN_P90)
    return {"embed": est_tokens <= LIMITS["embed_tokens"], "rerank": est_tokens <= LIMITS["rerank_tokens"],
            "laya": est_chars <= LIMITS["laya_chars"], "est_tokens": est_tokens, "est_chars": est_chars,
            "embed_p90": p90_tokens <= LIMITS["embed_tokens"], "rerank_p90": p90_tokens <= LIMITS["rerank_tokens"],
            "laya_p90": p90_chars <= LIMITS["laya_chars"], "est_tokens_p90": p90_tokens, "est_chars_p90": p90_chars}


# ---- Tadqeeq's txt export ---------------------------------------------------------------------------------------
def is_correct(f: dict) -> bool:
    v = f.get("laya")
    return (v.get("verdict") if isinstance(v, dict) else v) == "CORRECT"


# engine/src/captions.ts TOKEN_RE / ONLY_MARKS_RE: a finding's segments and gaps count these tokens, not words
TOKEN_RE = re.compile("[ؐ-ؚء-ٰٟٱ-ۓەۖ-ۭ]+")
ONLY_MARKS_RE = re.compile("^[ؐ-ًؚ-ٰٟۖ-ۭ]+$")


def token_word_map(words: list[str]) -> list[int]:
    """token index → word index (captions.ts tokenWordMap)."""
    out: list[int] = []
    for i, w in enumerate(words):
        out += [i for m in TOKEN_RE.finditer(str(w or "").strip()) if not ONLY_MARKS_RE.match(m.group(0))]
    return out


def _js_round(x: float) -> int:
    return math.floor(x + 0.5)


def _pieces(words: list[str], f: dict, a: int, b: int, tok_word: list[int], use_canon: bool) -> list[tuple[bool, str]]:
    """captions.ts quotePieces: [(is_gap, text)] for the finding's words a..b (canonical text when use_canon)."""
    w = lambda t: tok_word[t] if 0 <= t < len(tok_word) else t
    rng = lambda r: (w(r[0]), w(max(r[0], r[1] - 1)))
    gaps = [rng(g) for g in f.get("commentary_gaps") or [] if isinstance(g, list) and g[1] > g[0]]
    segs = [rng(g) for g in f.get("segments") or [] if isinstance(g, list) and g[1] > g[0]]
    canon = f.get("canonical_segments") if use_canon and isinstance(f.get("canonical_segments"), list) else None
    in_gap = lambda k: any(s <= k <= e for s, e in gaps)

    def part(x: int, y: int) -> str:
        if canon is not None:
            out = []
            for idx, (s, e) in enumerate(segs):
                lo, hi = max(s, x), min(e, y)
                if lo > hi or idx >= len(canon) or not isinstance(canon[idx], str):
                    continue
                cw = canon[idx].split()
                n = e - s + 1
                out.append(" ".join(cw[_js_round((lo - s) / n * len(cw)):_js_round((hi - s + 1) / n * len(cw))]))
            text = " ".join(t for t in out if t)
            if text:
                return text
        return " ".join(words[x:y + 1])

    pieces, k = [], a
    while k <= b:
        g = in_gap(k)
        end = k
        while end + 1 <= b and in_gap(end + 1) == g:
            end += 1
        pieces.append((g, " ".join(words[k:end + 1]) if g else part(k, end)))
        k = end + 1
    return pieces


def render(words: list[str], findings: list[dict], show=is_correct) -> str:
    """Tadqeeq's plain-text export (standard script, default style) of `words` with the findings `show` accepts
    as quotes (engine/src/export.ts formattedText). Findings use fatwas.jsonl's keys (word_start, word_end, type,
    ref, canonical; canonical_text, segments, commentary_gaps, canonical_segments when the farm kept them),
    indices into `words`. A quote the engine split around the speaker's own words («part» [words] «part») needs
    commentary_gaps + canonical_segments; rows from before 2026-12-01 lack them and get the quote whole."""
    start_map: dict[int, dict] = {}
    for f in findings or []:
        if isinstance(f.get("word_start"), int) and show(f):
            start_map[f["word_start"]] = f
    out: list[str] = []
    tok_word: list[int] | None = None
    i, n = 0, len(words)
    while i < n:
        f = start_map.get(i)
        if f is None:
            out.append(words[i])
            i += 1
            continue
        end = min(n - 1, max(i, f["word_end"]))
        o, c = BRACKETS.get(f.get("type") or "", BRACKETS["QURAN"])    # an unknown kind reads as a verse (export.ts textKind)
        ref = f" [{f['ref']}]" if f.get("ref") else ""
        # the export's canonicalText; rows from before 2026-12-01 only kept `canonical` (fullText or canonicalText)
        canonical = f.get("canonical_text") if "canonical_text" in f else f.get("canonical")
        if isinstance(f.get("commentary_gaps"), list) and f["commentary_gaps"]:
            if tok_word is None:
                tok_word = token_word_map(words)
            pieces = _pieces(words, f, i, end, tok_word, bool(canonical))
            body = " ".join(f"[{t}]" if g else f"{o}{t}{c}" for g, t in pieces)
            out.append(body + ref)
        else:
            body = canonical or " ".join(words[i:end + 1])
            out.append(f"{o}{body}{c}{ref}")
        i = end + 1
    return " ".join(out)


# ---- slicing ----------------------------------------------------------------------------------------------------
def duration_of(row: dict) -> float:
    w = row.get("words") or []
    return float(row.get("audio_s") or row.get("duration_s") or (w[-1]["e"] if w else 0) or 0)


def timed_words(row: dict) -> list[dict]:
    """The row's words [{w, s, e}]; a row without timings (the first 500) gets them spread evenly over its length."""
    if row.get("words"):
        return row["words"]
    toks = (row.get("transcript") or "").split(" ")
    d = duration_of(row) or len(toks)
    step = d / max(1, len(toks))
    return [{"w": t, "s": k * step, "e": (k + 1) * step} for k, t in enumerate(toks)]


def mmss(x: float) -> str:
    x = int(x)
    return f"{x // 60:02d}:{x % 60:02d}"


def _cuts(words: list[dict], findings: list[dict]) -> list[int]:
    """Word indices k where a cut (between word k-1 and word k) is allowed: not inside any finding."""
    inside = [False] * (len(words) + 1)
    for f in findings or []:
        a, b = f.get("word_start"), f.get("word_end")
        if isinstance(a, int) and isinstance(b, int):
            for k in range(max(1, a + 1), min(len(words), b + 1)):
                inside[k] = True
    return [k for k in range(1, len(words)) if not inside[k]]


def _pick(words: list[dict], allowed: list[int], target: float, lo_k: int, hi_k: int, window: float) -> int | None:
    """The allowed cut in (lo_k, hi_k) with the longest pause within ±window s of `target` (ties: the nearest);
    with none in the window, the allowed cut nearest the target; None when there is no allowed cut at all."""
    cands = [k for k in allowed if lo_k < k < hi_k]
    if not cands:
        return None
    t = lambda k: words[k]["s"]
    near = [k for k in cands if abs(t(k) - target) <= window]
    if near:
        return max(near, key=lambda k: (round(words[k]["s"] - words[k - 1]["e"], 3), -abs(t(k) - target)))
    return min(cands, key=lambda k: abs(t(k) - target))


def at_time(row: dict, seconds: float) -> str:
    """The link that opens the row's recording at `seconds`: YouTube `&t=<s>s`; anything else (archive.org) a media
    fragment `#t=<s>`."""
    url = str(row.get("url") or "")
    vid = row["video_id"]
    if not url or "youtube.com/" in url or "youtu.be/" in url:
        return f"https://www.youtube.com/watch?v={vid}&t={int(seconds)}s"
    return f"{url.split('#', 1)[0]}#t={int(seconds)}"


def slice_video(row: dict, slice_min: float, overlap_s: float) -> list[dict]:
    """One fatwas.jsonl row → plan(duration) passages, each a dict with video_id, url, title, raw_title,
    answer_tadqeeq, transcript, part, parts, start_s, end_s, duration_s, findings (indices into the passage), and
    the row's source / item / path / group when it has them. The url opens the recording at the passage: YouTube
    `&t=<s>s`, archive.org `#t=<s>`."""
    words = timed_words(row)
    findings = row.get("findings") or []
    dur = duration_of(row)
    n = plan(dur, slice_min, overlap_s) if words else 0
    if not words:
        return []
    length = (dur + (n - 1) * overlap_s) / n           # every slice the same length, at most slice_min
    allowed = _cuts(words, findings)
    spans: list[tuple[int, int]] = []
    a = 0
    for i in range(n):
        if i == n - 1:
            spans.append((a, len(words)))
            break
        b = _pick(words, allowed, (i + 1) * (length - overlap_s) + overlap_s, a, len(words), CUT_WINDOW_S)
        if b is None:                                   # one finding covers the rest: no cut possible
            spans.append((a, len(words)))
            break
        spans.append((a, b))
        if overlap_s <= 0:
            a = b
        else:                                           # the next slice starts ~overlap_s before this cut
            a = _pick(words, allowed, words[b]["s"] - overlap_s, a, b + 1, overlap_s / 2) or b
    parts = len(spans)
    vid = row["video_id"]
    out = []
    for k, (a, b) in enumerate(spans, 1):
        ws = words[a:b]
        texts = [w["w"] for w in ws]
        fs = [{**f, "word_start": f["word_start"] - a, "word_end": f["word_end"] - a} for f in findings
              if isinstance(f.get("word_start"), int) and a <= f["word_start"] and f["word_end"] < b]
        s0, s1 = float(ws[0]["s"]), float(ws[-1]["e"])
        out.append({
            "video_id": vid, "url": at_time(row, s0),
            "title": f"{row['title']} · الجزء {k}/{parts} ({mmss(s0)}–{mmss(s1)})",
            "raw_title": row.get("raw_title"), "lecture_title": row["title"],
            "answer_tadqeeq": render(texts, fs), "transcript": " ".join(texts),
            "part": k, "parts": parts, "start_s": round(s0, 2), "end_s": round(s1, 2), "duration_s": round(dur, 2),
            "findings": fs,
            **{k: row[k] for k in ("source", "item", "path", "group") if k in row},
        })
    return out


def process(rows: list[dict], mode: str, threshold_min: float, slice_min: float, overlap_s: float) -> list[dict]:
    """The Daleel rows of a run: whole rows unchanged, long videos (or every video, in lecture mode) sliced."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, not {mode!r}")
    out: list[dict] = []
    for r in rows:
        long = duration_of(r) > 60 * threshold_min
        if mode == "fatwa":
            if not long:
                out.append(r)
        elif mode == "lecture" or long:
            out += slice_video(r, slice_min, overlap_s)
        else:
            out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--mode", default="auto", choices=MODES)
    ap.add_argument("--threshold-min", type=float, default=20)
    ap.add_argument("--slice-min", type=float, default=3)
    ap.add_argument("--overlap-s", type=float, default=20)
    a = ap.parse_args()
    rows = [json.loads(x) for x in a.input.read_text(encoding="utf-8").splitlines() if x.strip()]
    out = process(rows, a.mode, a.threshold_min, a.slice_min, a.overlap_s)
    a.output.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
    sliced = sum(1 for r in out if "part" in r)
    print(json.dumps({"videos": len(rows), "rows": len(out), "passages": sliced, "whole": len(out) - sliced,
                      "mode": a.mode, "fits": fits(a.slice_min)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
