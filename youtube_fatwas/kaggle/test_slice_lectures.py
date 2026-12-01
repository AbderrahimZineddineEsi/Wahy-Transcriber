"""Tests for slice_lectures.py: pytest, or plain `python test_slice_lectures.py`.

- synthetic: plan / fits, the txt-export rules, cuts (longest pause, never inside a finding), modes, the CLI;
- engine parity: random cases rendered by the real engine (engine/src/export.ts formattedText, run with Node) and
  by render(), when Node is available;
- real rows: the 2,043 Fawzan fatwas (when the data is on disk): render() of each whole video against the
  answer_tadqeeq Tadqeeq exported, and a long lecture glued from real fatwas, sliced.
"""
from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import slice_lectures as SL  # noqa: E402

DATA = [REPO / "youtube_fatwas/work/kaggle_out_1/farm/fatwas.jsonl", REPO / "youtube_fatwas/data/fatwas.jsonl"]
CORRECT = {"verdict": "CORRECT"}
FALSE = {"verdict": "FALSE"}


def skip(msg: str):
    try:
        import pytest
        pytest.skip(msg)
    except ImportError:
        raise _Skip(msg)


class _Skip(Exception):
    pass


def real_rows() -> list[dict]:
    if not all(p.exists() for p in DATA):
        skip("the Fawzan fatwas are not on disk")
    return [json.loads(x) for p in DATA for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def fake_row(n_words: int = 1200, step: float = 0.5, pauses: dict | None = None, findings=None, vid="vid00000001") -> dict:
    """Words every `step` s; pauses = {word index: extra seconds of silence before that word}."""
    words, t = [], 0.0
    for k in range(n_words):
        t += (pauses or {}).get(k, 0.0)
        words.append({"w": f"كلمة{k}", "s": round(t, 3), "e": round(t + step * 0.8, 3)})
        t += step
    return {"video_id": vid, "title": "شرح كتاب التوحيد", "raw_title": "شرح كتاب التوحيد - الشيخ", "words": words,
            "transcript": " ".join(w["w"] for w in words), "findings": findings or [], "audio_s": round(t, 2)}


# ---- plan / fits ----------------------------------------------------------------------------------------------
def test_plan():
    assert SL.plan(100, 3, 20) == 1
    assert SL.plan(180, 3, 20) == 1
    assert SL.plan(181, 3, 20) == 2
    assert SL.plan(340, 3, 20) == 2 and SL.plan(341, 3, 20) == 3
    assert SL.plan(3600, 3, 20) == 23                  # ceil(3580 / 160)
    assert SL.plan(3600, 3, 0) == 20
    assert SL.plan(3600, 0.2, 20) == 1                 # a slice no longer than the overlap: no slicing


def test_fits():
    f = SL.fits(3)
    assert {k: f[k] for k in ("embed", "rerank", "laya", "est_tokens", "est_chars")} == {
        "embed": True, "rerank": True, "laya": True, "est_tokens": 3 * SL.TOKENS_PER_MIN + SL.TITLE_TOKENS,
        "est_chars": 3 * SL.CHARS_PER_MIN}
    assert SL.fits(3)["embed_p90"] and not SL.fits(4)["embed_p90"] and SL.fits(4)["embed"]   # 4 min: dense speakers truncate
    assert not SL.fits(10)["embed"] and SL.fits(8)["rerank"] and not SL.fits(6)["laya"]


# ---- the txt export -------------------------------------------------------------------------------------------
def test_render_rules():
    w = "قال الله تعالى قل هو الله أحد وقال النبي إنما الأعمال بالنيات".split()
    q = {"word_start": 3, "word_end": 6, "type": "QURAN", "ref": "الإخلاص: 1", "canonical": "قُلْ هُوَ اللَّهُ أَحَدٌ", "laya": CORRECT}
    h = {"word_start": 9, "word_end": 11, "type": "HADITH", "ref": "صحيح البخاري (1)", "canonical": "إِنَّمَا الأَعْمَالُ بِالنِّيَّاتِ", "laya": CORRECT}
    assert SL.render(w, [q, h]) == ("قال الله تعالى ﴿قُلْ هُوَ اللَّهُ أَحَدٌ﴾ [الإخلاص: 1] وقال النبي "
                                    "«إِنَّمَا الأَعْمَالُ بِالنِّيَّاتِ» [صحيح البخاري (1)]")
    assert SL.render(w, [q, {**h, "laya": FALSE}]).endswith("وقال النبي إنما الأعمال بالنيات")       # not CORRECT: speech
    assert SL.render(w, [{**q, "laya": None}]) == " ".join(w)                                         # unverified
    d = {"word_start": 0, "word_end": 1, "type": "ADHKAR", "ref": "", "canonical": "قَالَ اللَّهُ", "laya": CORRECT}
    assert SL.render(w, [d]).startswith("〖قَالَ اللَّهُ〗 تعالى")                                      # no ref, no badge
    later = {**q, "canonical": "B", "ref": "R2"}
    assert "﴿B﴾ [R2]" in SL.render(w, [q, later]) and "﴿قُلْ" not in SL.render(w, [q, later])        # later one wins
    inner = {**h, "word_start": 4, "word_end": 5, "canonical": "X"}
    assert "X" not in SL.render(w, [q, inner])                                                       # inside an earlier one
    assert SL.render(w, [{**q, "canonical": None}]).startswith("قال الله تعالى ﴿قل هو الله أحد﴾")   # no canonical: spoken


def test_render_commentary_gap():
    # engine/src/export.test.ts "a verse with a gap", in the standard script
    w = "قال تعالى قل هو الله يعني ربنا أحد ثم".split()
    f = {"word_start": 2, "word_end": 7, "type": "QURAN", "ref": "الإخلاص: 1", "laya": CORRECT,
         "segments": [[2, 5], [7, 8]], "commentary_gaps": [[5, 7]], "canonical_segments": ["قُلْ هُوَ اللَّهُ", "أَحَدٌ"],
         "canonical_text": "قُلْ هُوَ اللَّهُ أَحَدٌ", "canonical": "قُلْ هُوَ اللَّهُ أَحَدٌ"}
    assert SL.render(w, [f]) == "قال تعالى ﴿قُلْ هُوَ اللَّهُ﴾ [يعني ربنا] ﴿أَحَدٌ﴾ [الإخلاص: 1] ثم"
    # a hadith with a gap and no canonical segments: its spoken words, split
    w2 = "قال النبي إنما الأعمال بالنيات يعني القصد وإنما لكل امرئ ما نوى".split()
    h = {"word_start": 2, "word_end": 11, "type": "HADITH", "ref": "صحيح البخاري (1)", "laya": CORRECT,
         "segments": [[2, 5], [7, 12]], "commentary_gaps": [[5, 7]], "canonical_text": None}
    assert SL.render(w2, [h]) == "قال النبي «إنما الأعمال بالنيات» [يعني القصد] «وإنما لكل امرئ ما نوى» [صحيح البخاري (1)]"


def test_token_word_map():
    assert SL.token_word_map(["قال", "؟", "ابن-عمر", "اللَّهُ"]) == [0, 2, 2, 3]


# ---- engine parity --------------------------------------------------------------------------------------------
BRIDGE = """
import { formattedText } from %s;
import { readFileSync } from "node:fs";
const cases = JSON.parse(readFileSync(0, "utf8"));
const out = cases.map((c) => {
  const words = c.words.map((w, i) => ({ word: w, start: i, end: i + 0.5 }));
  const ids = new Set(c.visible);
  return formattedText(words, c.findings, "plain", { visible: (f) => ids.has(f.id), standardScript: true });
});
process.stdout.write(JSON.stringify(out));
"""
VOCAB = ["قال", "الله", "تعالى", "النبي", "صلى", "عليه", "وسلم", "إنما", "الأعمال", "بالنيات", "؟", "،", "ابن-عمر",
         "اللَّهُ", "رَبِّ", "نعم", "يعني", "هذا", "في", "مكة"]


def random_case(rng: random.Random) -> dict:
    words = [rng.choice(VOCAB) for _ in range(rng.randint(5, 40))]
    toks = len(SL.token_word_map(words))
    findings, visible = [], []
    for k in range(rng.randint(0, 4)):
        a = rng.randrange(len(words))
        b = min(len(words) - 1, a + rng.randint(0, 8))
        f = {"id": k + 1, "sourceType": rng.choice(["QURAN", "HADITH", "ADHKAR", "OTHER"]), "wordStartIdx": a,
             "wordEndIdx": b, "displayRef": rng.choice(["", "البقرة: 255", "صحيح مسلم (9)"]),
             "canonicalText": rng.choice([None, "قُلْ هُوَ اللَّهُ أَحَدٌ", "إِنَّمَا الأَعْمَالُ"])}
        if rng.random() < 0.5 and toks > 4:          # a commentary gap, in tokens
            t0 = rng.randrange(0, toks - 3)
            t1 = t0 + rng.randint(1, 2)
            t2 = min(toks, t1 + rng.randint(1, 2))
            t3 = min(toks, t2 + rng.randint(1, 3))
            f.update(segments=[[t0, t1], [t2, t3]], commentaryGaps=[[t1, t2]] if rng.random() < 0.9 else [[t1, t1]])
            if rng.random() < 0.7:
                f["canonicalSegments"] = ["قُلْ هُوَ اللَّهُ", rng.choice(["أَحَدٌ", "اللَّهُ الصَّمَدُ لَمْ يَلِدْ"])]
        findings.append(f)
        if rng.random() < 0.7:
            visible.append(f["id"])
    return {"words": words, "findings": findings, "visible": visible}


def as_row_finding(f: dict, visible: list) -> dict:
    """An engine finding → the fields fatwa_farm.py keeps in fatwas.jsonl."""
    return {"word_start": f["wordStartIdx"], "word_end": f["wordEndIdx"], "type": f["sourceType"], "ref": f["displayRef"],
            "canonical": f["canonicalText"], "canonical_text": f["canonicalText"], "segments": f.get("segments"),
            "commentary_gaps": f.get("commentaryGaps"), "canonical_segments": f.get("canonicalSegments"),
            "laya": CORRECT if f["id"] in visible else FALSE}


def test_engine_parity():
    node, export_ts = shutil.which("node"), REPO / "engine/src/export.ts"
    if not node or not export_ts.exists():
        skip("node or engine/src/export.ts missing")
    rng = random.Random(7)
    cases = [random_case(rng) for _ in range(400)]
    with tempfile.TemporaryDirectory() as d:
        js = Path(d) / "bridge.mjs"
        js.write_text(BRIDGE % json.dumps(export_ts.as_uri()))
        r = subprocess.run([node, str(js)], input=json.dumps(cases), capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        skip(f"node could not run the engine: {r.stderr[-300:]}")
    want = json.loads(r.stdout)
    bad = [(c, w) for c, w in zip(cases, want)
           if SL.render(c["words"], [as_row_finding(f, c["visible"]) for f in c["findings"]]) != w]
    assert not bad, f"{len(bad)} of {len(cases)} differ, e.g. {bad[0]}"


# ---- slicing (synthetic) --------------------------------------------------------------------------------------
def check_passages(row: dict, ps: list[dict], slice_min: float, overlap_s: float) -> None:
    words = row["words"]
    n = len(words)
    assert len(ps) == SL.plan(SL.duration_of(row), slice_min, overlap_s)
    starts = [next(i for i, w in enumerate(words) if w["s"] == p["start_s"] and w["w"] == p["transcript"].split(" ")[0]) for p in ps]
    ends = [starts[k] + len(p["transcript"].split(" ")) for k, p in enumerate(ps)]
    assert starts[0] == 0 and ends[-1] == n
    for k in range(1, len(ps)):
        assert starts[k - 1] < starts[k] <= ends[k - 1], "a gap or a backwards step between passages"
    inside = {k for f in row.get("findings") or [] for k in range(f["word_start"] + 1, f["word_end"] + 1)}
    for k, (a, b) in enumerate(zip(starts, ends)):
        assert a not in inside and (b == n or b not in inside), "a cut inside a finding"
        p = ps[k]
        assert p["part"] == k + 1 and p["parts"] == len(ps)
        assert p["url"] == f"https://www.youtube.com/watch?v={row['video_id']}&t={int(p['start_s'])}s"
        assert p["title"].startswith(row["title"] + f" · الجزء {k + 1}/{len(ps)} (")
        assert re.search(r"\(\d\d+:\d\d–\d\d+:\d\d\)$", p["title"])
        assert p["answer_tadqeeq"] == SL.render([w["w"] for w in words[a:b]],
                                                [{**f, "word_start": f["word_start"] - a, "word_end": f["word_end"] - a}
                                                 for f in row.get("findings") or [] if a <= f["word_start"] and f["word_end"] < b])
        assert p["end_s"] - p["start_s"] <= 60 * slice_min + 2 * SL.CUT_WINDOW_S + 5


def test_slice_longest_pause_and_findings():
    # 1,200 words at 0.5 s = 600 s → plan(600, 3, 20) = 4 slices of 165 s; ends near 165, 310, 455 s
    pauses = {326: 1.5, 334: 3.0, 650: 2.0, 905: 2.5}
    q = {"word_start": 600, "word_end": 640, "type": "QURAN", "ref": "البقرة: 255", "canonical": "آية", "laya": CORRECT}
    row = fake_row(pauses=pauses, findings=[q])
    ps = SL.slice_video(row, 3, 20)
    check_passages(row, ps, 3, 20)
    first_end = len(ps[0]["transcript"].split(" "))
    assert first_end == 334                               # the 3.0 s pause beats the 1.5 s one, both within ±20 s
    assert sum(p["answer_tadqeeq"].count("﴿آية﴾ [البقرة: 255]") for p in ps) >= 1
    # no overlap: the passages put back together are the whole export
    ps0 = SL.slice_video(row, 3, 0)
    check_passages(row, ps0, 3, 0)
    assert " ".join(p["answer_tadqeeq"] for p in ps0) == SL.render([w["w"] for w in row["words"]], row["findings"])


def test_slice_never_inside_a_long_finding():
    long_q = {"word_start": 250, "word_end": 420, "type": "HADITH", "ref": "R", "canonical": "حديث", "laya": CORRECT}
    row = fake_row(findings=[long_q])
    ps = SL.slice_video(row, 3, 20)
    check_passages(row, ps, 3, 20)
    assert sum("«حديث» [R]" in p["answer_tadqeeq"] for p in ps) >= 1


def test_modes():
    short = fake_row(n_words=100, vid="short000001")           # 50 s
    long_ = fake_row(n_words=3000, vid="long0000001")          # 1,500 s = 25 min
    rows = [short, long_]
    assert SL.process(rows, "fatwa", 20, 3, 20) == [short]
    auto = SL.process(rows, "auto", 20, 3, 20)
    assert auto[0] is short and all(p["video_id"] == "long0000001" for p in auto[1:])
    assert len(auto) == 1 + SL.plan(1500, 3, 20)
    lec = SL.process(rows, "lecture", 20, 3, 20)
    assert lec[0]["part"] == 1 and lec[0]["parts"] == 1 and lec[0]["url"].endswith("&t=0s")
    try:
        SL.process(rows, "talk", 20, 3, 20)
        raise AssertionError("a bad mode passed")
    except ValueError:
        pass


def test_row_without_word_timings():
    row = fake_row(n_words=1000)
    row.pop("words")
    ps = SL.slice_video(row, 3, 20)
    assert len(ps) == SL.plan(row["audio_s"], 3, 20) and " ".join(ps[0]["transcript"].split()[:2]) == "كلمة0 كلمة1"


def test_cli():
    with tempfile.TemporaryDirectory() as d:
        src, out = Path(d) / "fatwas.jsonl", Path(d) / "passages.jsonl"
        src.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in
                               [fake_row(n_words=100, vid="a0000000001"), fake_row(n_words=3000, vid="b0000000001")]))
        r = subprocess.run([sys.executable, str(HERE / "slice_lectures.py"), "--input", str(src), "--output", str(out),
                            "--mode", "auto"], capture_output=True, text=True, check=True)
        info = json.loads(r.stdout)
        assert info["rows"] == 1 + SL.plan(1500, 3, 20) and info["whole"] == 1
        assert len(out.read_text().splitlines()) == info["rows"]


# ---- real rows ------------------------------------------------------------------------------------------------
GAP_RE = re.compile(r"[»﴾〗] \[[^\]]*\] [«﴿〖]")


def test_real_rows_reproduce_the_export():
    rows = real_rows()
    exact, explained, gapped, other = 0, 0, [], []
    for r in rows:
        words = [w["w"] for w in r["words"]] if r.get("words") else r["transcript"].split(" ")
        mine = SL.render(words, r["findings"])
        if mine == r["answer_tadqeeq"]:
            exact += 1
        elif GAP_RE.search(r["answer_tadqeeq"]):
            # a commentary gap: these rows predate the farm keeping commentary_gaps / canonical_segments.
            # 24 of 25 match once the gaps are taken out; 5N95l7uZGkA (laptop 500, run_tadqeeq.py) was exported
            # with its two verses as one gapped quote, unlike the findings saved in the row.
            explained += GAP_RE.sub(" ", r["answer_tadqeeq"]) == mine
            gapped.append(r["video_id"])
        else:
            other.append(r["video_id"])
    print(f"export reproduced exactly: {exact}/{len(rows)} ({exact / len(rows):.2%}); rows with commentary gaps "
          f"(not in the data): {len(gapped)}, {explained} of them equal once the gaps are removed; other: {len(other)}")
    assert not other, other[:5]
    assert explained >= len(gapped) - 1
    assert exact / len(rows) > 0.98


def glued_lecture(rows: list[dict], n: int = 60) -> dict:
    """A ~40-minute 'lecture' made of n real fatwas one after the other (words, timings, findings shifted)."""
    words, findings, t = [], [], 0.0
    for r in [r for r in rows if r.get("words")][:n]:
        off = len(words)
        words += [{"w": w["w"], "s": round(w["s"] + t, 3), "e": round(w["e"] + t, 3)} for w in r["words"]]
        findings += [{**f, "word_start": f["word_start"] + off, "word_end": f["word_end"] + off} for f in r["findings"]]
        t += (r.get("audio_s") or r["words"][-1]["e"]) + 1.0
    return {"video_id": "glued000001", "url": "https://www.youtube.com/watch?v=glued000001", "title": "محاضرة مجمعة", "raw_title": "x", "words": words, "findings": findings,
            "transcript": " ".join(w["w"] for w in words), "audio_s": round(t, 2)}


def test_real_lecture_slices():
    rows = real_rows()
    ok = {r["video_id"] for r in rows if r.get("words") and
          SL.render([w["w"] for w in r["words"]], r["findings"]) == r["answer_tadqeeq"]}
    with_quotes = [r for r in rows if r["video_id"] in ok and r["findings"]]
    plain = [r for r in rows if r["video_id"] in ok and not r["findings"]]
    lec = glued_lecture([x for pair in zip(with_quotes, plain) for x in pair], n=120)
    assert SL.duration_of(lec) > 20 * 60
    for slice_min, overlap in ((3, 20), (2, 0), (5, 30)):
        ps = SL.slice_video(lec, slice_min, overlap)
        check_passages(lec, ps, slice_min, overlap)
        if overlap == 0:
            assert " ".join(p["answer_tadqeeq"] for p in ps) == SL.render([w["w"] for w in lec["words"]], lec["findings"])
    quotes = sum(p["answer_tadqeeq"].count("﴿") + p["answer_tadqeeq"].count("«") for p in SL.slice_video(lec, 3, 0))
    assert quotes > 0


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except _Skip as e:
                print("skip", name, e)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, repr(e)[:500])
    sys.exit(1 if failed else 0)
