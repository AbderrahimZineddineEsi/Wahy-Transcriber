"""Browse a run's fatwas (or passages, for lecture runs) with their findings and Laya verdicts, and hide bad ones
from Daleel.

    page = fatwas(repo, run, page=1, filters={"verdict": "FALSE"})     # {"table": DataFrame, "total", "pages", ...}
    one = fatwa(repo, run, page["table"].key[0])                       # answer, findings, player URL at start_s
    set_excluded(repo, one["link"], True, "wrong title")               # through hub.set_excluded (write token)

A review unit is what Daleel shows: a whole video (fatwas.jsonl) or, when the run has passages.jsonl, a passage
(its link carries `&t=<start>s`, or `#t=<start>` for archive.org). Passages get their video's findings that fall
inside [start_s, end_s]. An archive.org unit has `source: "archive"` and an `audio_url` (the file's download URL,
for an HTML5 player); a YouTube unit has `audio_url: None` (the YouTube player is used).
"""
from __future__ import annotations

import math
from collections import OrderedDict

import pandas as pd

from . import config, hub

PAGE_SIZE = 25
_CACHE: OrderedDict = OrderedDict()
_CACHE_MAX = 3


def _verdict(f: dict) -> str:
    return (f.get("laya") or {}).get("verdict") or "UNCHECKED"


def _word_time(row: dict, k: int | None) -> float | None:
    words = row.get("words") or []
    if k is None or not words or not (0 <= k < len(words)):
        return None
    return float(words[k]["s"])


def source_of(row: dict, link: str | None = None) -> str:
    """"archive" or "youtube" (rows from before the `source` field are YouTube ones)."""
    return row.get("source") or ("archive" if "archive.org/" in str(link or row.get("url") or "") else "youtube")


def audio_url(row: dict, link: str | None = None) -> str | None:
    """archive.org: the recording's download URL (a ZIP member through archive.org's zip view), from the row's
    item + path, else from its link; None for YouTube."""
    if source_of(row, link) != "archive":
        return None
    if row.get("item") and row.get("path"):
        return config.kaggle_module("sources").download_url(row["item"], row["path"])
    base = str(link or row.get("url") or "").split("#", 1)[0]
    return base.replace("archive.org/details/", "archive.org/download/", 1) or None


def load_run(repo: str, run_id: str, refresh: bool = False) -> dict:
    """The run's review units, cached in memory (3 runs): {"unit": "fatwa"|"passage", "units": [...], "videos": {id: row},
    "sim": {link: (sim, mismatch)}}."""
    key = (repo, run_id)
    if key in _CACHE and not refresh:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    rows = hub.read_jsonl(hub.run_file(repo, run_id, "tadqeeq/fatwas.jsonl", refresh))
    videos = {r["video_id"]: r for r in rows}
    pas = hub.run_file(repo, run_id, "tadqeeq/passages.jsonl", refresh)
    sim = {}
    csv = hub.run_file(repo, run_id, "daleel/clean.csv", refresh)
    if csv:
        df = pd.read_csv(csv, usecols=lambda c: c in ("links", "title_answer_sim", "title_mismatch"))
        for r in df.itertuples(index=False):
            sim[str(r.links)] = (getattr(r, "title_answer_sim", None),
                                 str(getattr(r, "title_mismatch", "")).lower() == "true")
    units = []
    if pas:
        for p in hub.read_jsonl(pas):
            v = videos.get(p["video_id"], {})
            s, e = float(p.get("start_s") or 0), float(p.get("end_s") or 1e12)
            fs = [f for f in v.get("findings") or []
                  if (t := _word_time(v, f.get("word_start"))) is None or s <= t < e]
            src = p if p.get("item") else v
            units.append({"key": f"{p['video_id']}#{p.get('part', 1)}", "video_id": p["video_id"], "title": p.get("title"),
                          "link": p.get("url"), "source": source_of(src, p.get("url")),
                          "audio_url": audio_url(src, p.get("url")), "start_s": s, "end_s": p.get("end_s"), "part": p.get("part"),
                          "parts": p.get("parts"), "answer": p.get("answer_tadqeeq"), "transcript": p.get("transcript"),
                          "findings": fs, "duration_s": (p.get("end_s") or 0) - s, "n_words": len((p.get("transcript") or "").split())})
        unit = "passage"
    else:
        for r in rows:
            dur = float(r.get("audio_s") or r.get("duration_s") or 0)
            units.append({"key": r["video_id"], "video_id": r["video_id"], "title": r.get("title"), "link": r.get("url"),
                          "source": source_of(r), "audio_url": audio_url(r),
                          "start_s": 0.0, "end_s": dur, "part": None, "parts": None, "answer": r.get("answer_tadqeeq"),
                          "transcript": r.get("transcript"), "findings": r.get("findings") or [], "duration_s": dur,
                          "n_words": len(r["words"]) if r.get("words") else len((r.get("transcript") or "").split())})
        unit = "fatwa"
    data = {"unit": unit, "units": units, "videos": videos, "sim": sim}
    _CACHE[key] = data
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)
    return data


def _matches(u: dict, f: dict, excluded: set, sim: dict) -> bool:
    if f.get("text"):
        t = f["text"]
        if t not in (u["title"] or "") and t not in (u["answer"] or "") and t != u["video_id"]:
            return False
    fs = u["findings"]
    if f.get("has_findings") and not fs:
        return False
    if f.get("type") and not any(x.get("type") == f["type"] for x in fs):
        return False
    if f.get("verdict") and not any(_verdict(x) == f["verdict"] and (not f.get("type") or x.get("type") == f["type"])
                                    for x in fs):
        return False
    ex = u["link"] in excluded
    if f.get("excluded") == "only" and not ex:
        return False
    if f.get("excluded") == "hide" and ex:
        return False
    if f.get("mismatch") and not sim.get(u["link"], (None, False))[1]:
        return False
    if f.get("sparse") and not (u["duration_s"] and u["n_words"] / u["duration_s"] < 1.0):
        return False
    return True


def fatwas(repo: str, run_id: str, page: int = 1, filters: dict | None = None, page_size: int = PAGE_SIZE) -> dict:
    """One page of the run's review units. `filters`: text (in title/answer, or a video id), has_findings (bool),
    type ("QURAN"|"HADITH"), verdict ("CORRECT"|"FALSE"|"NOT_SURE"|"UNCHECKED"), excluded ("only"|"hide"),
    mismatch (bool: title/answer mismatch flag), sparse (bool: < 1 word/s).
    Returns {"table": DataFrame(key, title, minutes, findings, correct, false, sim, mismatch, excluded, link),
    "total", "page", "pages", "unit"}."""
    d = load_run(repo, run_id)
    excluded = set(hub.exclusions(repo)["links"])
    f = filters or {}
    sel = [u for u in d["units"] if _matches(u, f, excluded, d["sim"])]
    pages = max(1, math.ceil(len(sel) / page_size))
    page = min(max(1, int(page)), pages)
    rows = []
    for u in sel[(page - 1) * page_size: page * page_size]:
        s, mm = d["sim"].get(u["link"], (None, False))
        rows.append({"key": u["key"], "title": u["title"], "minutes": round((u["duration_s"] or 0) / 60, 1),
                     "findings": len(u["findings"]),
                     "correct": sum(_verdict(x) == "CORRECT" for x in u["findings"]),
                     "false": sum(_verdict(x) == "FALSE" for x in u["findings"]),
                     "sim": s, "mismatch": mm, "excluded": u["link"] in excluded, "link": u["link"]})
    cols = ["key", "title", "minutes", "findings", "correct", "false", "sim", "mismatch", "excluded", "link"]
    return {"table": pd.DataFrame(rows, columns=cols), "total": len(sel), "page": page, "pages": pages, "unit": d["unit"]}


def fatwa(repo: str, run_id: str, key: str) -> dict:
    """One review unit in full: title (+ raw title), link, video_id, source, audio_url (archive.org), start_s,
    embed_url (the YouTube player, or the archive.org audio with `#t=`, at start_s),
    answer (Tadqeeq's, quotes restored), transcript, findings (type, ref, spoken, canonical, verdict, boundary,
    at_s, player_url), Laya summary, title/answer similarity, excluded + reason."""
    d = load_run(repo, run_id)
    u = next((x for x in d["units"] if x["key"] == key), None)
    if u is None:
        raise KeyError(key)
    v = d["videos"].get(u["video_id"], {})
    ex = hub.exclusions(repo)["links"].get(u["link"])
    start = int(u["start_s"] or 0)
    au = u.get("audio_url")

    def at_url(t: float) -> str:
        return f"{au}#t={int(t)}" if au else f"https://www.youtube.com/embed/{u['video_id']}?start={int(t)}"
    finds = []
    for x in u["findings"]:
        at = _word_time(v, x.get("word_start"))
        lay = x.get("laya") or {}
        finds.append({"type": x.get("type"), "ref": x.get("ref"), "spoken": x.get("spoken"), "canonical": x.get("canonical"),
                      "verdict": _verdict(x), "boundary": lay.get("boundary"), "reason": lay.get("reason") or lay.get("explanation"),
                      "at_s": at, "player_url": at_url(at) if at is not None else None})
    s, mm = d["sim"].get(u["link"], (None, False))
    return {
        "key": key, "unit": d["unit"], "title": u["title"], "raw_title": v.get("raw_title"), "link": u["link"],
        "video_id": u["video_id"], "start_s": u["start_s"], "end_s": u["end_s"], "part": u["part"], "parts": u["parts"],
        "source": u.get("source") or "youtube", "audio_url": au, "embed_url": at_url(start),
        "answer": u["answer"], "transcript": u["transcript"], "findings": finds,
        "findings_table": pd.DataFrame(finds, columns=["type", "ref", "verdict", "boundary", "spoken", "canonical", "at_s"]),
        "laya": v.get("laya_pass") if isinstance(v.get("laya_pass"), dict) else None,
        "sim": s, "mismatch": mm, "excluded": ex is not None, "excluded_reason": (ex or {}).get("reason"),
        "words_per_s": round(u["n_words"] / u["duration_s"], 2) if u["duration_s"] else None,
    }


def set_excluded(repo: str, link: str, excluded: bool, reason: str = "") -> dict:
    """Hide (`excluded`) or show again one link in Daleel; writes exclusions.json on the Hub (write token)."""
    return hub.set_excluded(repo, link, (reason or "excluded by review") if excluded else None)
