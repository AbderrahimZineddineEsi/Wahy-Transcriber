"""archive.org as a source, end to end through the platform: fetch (cached listing, progress), analyze (groups,
START/END, counts by id AND by title key), estimate (bytes-based download, no YouTube block, calibration), the
settings cell / run ids / continue, and the archive.org player and links. No network: archive.org's answers are the
pipeline's recorded fixtures (youtube_fatwas/kaggle/fixtures/archive/) served by its FakeArchive
(kaggle/test_sources.py); the Hub is mocked."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime

import pandas as pd
import pytest

from fatwa_platform import app, config, estimate, hub, kaggle_run, playlist, review

FA = config.kaggle_module("test_sources")          # FakeArchive + the fixtures
S = playlist.sources()
DURUS_URL = "https://archive.org/details/fawzan-durus-cut"
HUDA_URL = "https://archive.org/details/Silsilat_Al-Huda_Wan-Noor"
GROUP = "أحكام الرضاع"
QUOTA = {"week_start": "", "weekly_gpu_h": 30.0, "used_h": 0.0, "left_h": 30.0, "runs_this_week": []}


@pytest.fixture(autouse=True)
def tmp_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    playlist._KEYS.clear()
    app.forget()
    yield
    app.forget()


class NoNetwork:
    headers: dict = {}

    def get(self, *a, **k):
        raise AssertionError("the cached listing should have been used")


@pytest.fixture
def durus():
    return playlist.fetch(DURUS_URL, session=FA.FakeArchive())


def form_vals(**kw):
    base = {"url": DURUS_URL, "dataset": "u/fz", "new_name": "", "new_scholar": "", "start": 0, "end": 0,
            "mode": "auto", "threshold_min": 20, "slice_min": "3", "overlap_s": 20, "title_strip": "", "limit": 0,
            "budget_h": 10, "download_workers": 8, "asr_per_gpu": 2, "consumers": 2, "live": True,
            "groups": [], "include_video": False, "min_min": 0, "max_min": 0, "title_phrases": "",
            "preview_n": "15", "preview_filter": "All"}
    base.update(kw)
    return [base[k] for k in app.FORM_KEYS]


# ---- fetch -------------------------------------------------------------------------------------------------------
def test_fetch_archive_is_cached_by_url(durus):
    assert durus["source"] == "archive" and durus["kind"] == "item" and len(durus["entries"]) == 15
    assert durus["skipped"]["video_twin"] == 15 and durus["formats"] == {"mp3": 15}
    assert playlist.playlist_id(DURUS_URL) == "fawzan-durus-cut" and playlist.source_kind(DURUS_URL) == "archive"
    assert playlist.is_cached(DURUS_URL) and not playlist.is_cached(DURUS_URL, include_video=True)
    again = playlist.fetch(DURUS_URL, session=NoNetwork())
    assert [e["id"] for e in again["entries"]] == [e["id"] for e in durus["entries"]]
    g = playlist.archive_groups(durus)
    assert list(g["group"]) == [GROUP] and g["files"][0] == 15 and g["GB"][0] > 0
    assert playlist.group_names(durus) == [GROUP]


def test_loose_files_and_collections():
    huda = playlist.fetch(HUDA_URL, session=FA.FakeArchive())
    assert [e["title"] for e in huda["entries"]] == ["H0001", "H0002"] and huda["skipped"]["derivative"] == 2
    assert playlist.group_names(huda) == [] and list(playlist.archive_groups(huda)["group"]) == ["(top level)"]
    a = playlist.analyze(huda, mode="lecture", done_by_dataset={}, done_keys=())
    assert a["counts"]["estimated"] == 0 and a["counts"]["sliced"] == 2 and a["durations"]["new_h"] > 2
    coll = playlist.fetch("https://archive.org/details/fav-user_24688", session=FA.FakeArchive())
    assert coll["kind"] == "collection" and coll["items"] == 3 and len(playlist.group_names(coll)) == 2
    assert "collection" in app.archive_header(coll) and "3 items" in app.archive_header(coll)


# ---- analyze -----------------------------------------------------------------------------------------------------
def test_analyze_counts_by_id_and_by_title(durus):
    e = durus["entries"]
    ia = e[2]["title"]                                   # "[n m] question الشيخ صالح الفوزان" (a cut file name)
    m = re.match(r"\[(\d+) -?(\d+)\] (.*?) ?الشيخ صالح الفوزان$", ia)
    yt = f"[{m.group(1)} /{m.group(2)}] {m.group(3)} - الشيخ صالح الفوزان" if m else ia
    assert S.title_key(yt) == S.title_key(config.kaggle_module("fatwa_farm").clean_title(ia))
    done = {e[0]["id"]: ["u/fz"], e[1]["id"]: ["u/other"]}
    a = playlist.analyze(durus, 0, 0, "u/fz", "auto", done_by_dataset=done, done_keys=[S.title_key(yt)])
    c = a["counts"]
    assert a["source"] == "archive" and c["in_range"] == 15
    assert (c["already_here"], c["already_by_title"], c["in_other_datasets"], c["new"]) == (1, 1, 1, 12)
    assert c["estimated"] == 12 and len(a["sizes_b"]) == 12 and all(a["sizes_b"])
    assert a["archive"]["groups"] == 1 and a["archive"]["new_gb"] > 0 and not a["archive"]["errors"]
    assert e[2]["id"] not in a["new_ids"] and len(a["titles"])
    # GROUPS first, then START/END count positions inside them (as the farm)
    assert playlist.analyze(durus, 3, 5, done_by_dataset={}, done_keys=())["counts"]["in_range"] == 3
    assert playlist.analyze(durus, groups=[GROUP], done_by_dataset={}, done_keys=())["counts"]["in_range"] == 15
    none = playlist.analyze(durus, groups=["nope"], done_by_dataset={}, done_keys=())
    assert none["counts"]["in_range"] == 0 and none["archive"]["unknown_groups"] == ["nope"]


def test_youtube_playlist_title_keys_and_shared_titles():
    q = "هل يجوز للمرأة أن تكشف أمام زوج ابنتها من الرضاعة"
    pl = {"source": "youtube", "id": "PLk", "title": "t", "entries": [
        {"id": "a1", "title": "[1] شرح كتاب التوحيد", "duration": 60},
        {"id": "a2", "title": "[2] شرح كتاب التوحيد", "duration": 60},
        {"id": "b1", "title": f"[858 /1024] {q}؟ - الشيخ صالح الفوزان", "duration": 60},
        {"id": "c1", "title": "سؤال آخر عن الصيام في السفر", "duration": 60}]}
    keys = [S.title_key("شرح كتاب التوحيد"), S.title_key(f"[858 1024] {q} الشيخ صالح الفوز")]   # from archive.org
    a = playlist.analyze(pl, dataset_repo="u/fz", mode="fatwa", done_by_dataset={}, done_keys=keys)
    assert a["counts"]["already_by_title"] == 1 and a["counts"]["shared_titles"] == 2
    assert a["new_ids"] == ["a1", "a2", "c1"]         # a shared title proves nothing: by id only


# ---- estimate ----------------------------------------------------------------------------------------------------
def test_estimate_archive_is_bytes_based_without_youtube_block(durus):
    a = playlist.analyze(durus, done_by_dataset={}, done_keys=())
    e = estimate.estimate(a, {}, cal=estimate.DEFAULTS, quota_info=QUOTA)
    b = sum(a["sizes_b"])
    assert e["source"] == "archive" and e["download_gb"] == round(b / 1e9, 2) and e["archive_mb_s"] == 5.0
    assert e["stages_min"]["download"] == round((b / 5e6 + 15 * 1.0 / 6) / 60, 1)
    big = {"source": "archive", "counts": {"new": 10892, "rows_to_daleel": 10892, "passages": 0},
           "durations_s": [300.0] * 10892, "sizes_b": [2_400_000] * 10892}
    yt = {**big, "source": "youtube"}
    ea, ey = (estimate.estimate(x, {}, cal=estimate.DEFAULTS, quota_info=QUOTA) for x in (big, yt))
    assert ey["sessions"] == 8 and "YouTube" in ey["sessions_reason"]
    assert ea["sessions"] < ey["sessions"] and "YouTube" not in ea["sessions_reason"]
    assert ea["stages_min"]["download"] == round((10892 * 2.4e6 / 5e6 + 10892 / 6) / 60, 1)


def test_calibrate_from_an_archive_run(monkeypatch, tmp_path):
    done = tmp_path / "done_ids.txt"
    done.write_text("x\n")
    files = {"runs/R1/tadqeeq/summary.json": {"source": "archive", "settings": {"archive_workers": 6},
                                              "stages": {"download_s": {"total_min": 10, "median_s": 3.0}}},
             "runs/R1/tadqeeq/playlist.json": {"entries": [{"id": "x", "bytes": 300_000_000}, {"id": "y", "bytes": 9}]}}
    monkeypatch.setattr(hub, "list_datasets", lambda: pd.DataFrame({"repo": ["u/a"]}))
    monkeypatch.setattr(hub, "run_ids", lambda repo, files=None: ["R1"])
    monkeypatch.setattr(hub, "_read_json", lambda repo, path, refresh=True: files.get(path))
    monkeypatch.setattr(hub, "run_file", lambda repo, rid, rel, refresh=False: done if rel == "done_ids.txt" else None)
    c = estimate.calibrate(refresh=True)
    assert c["values"]["archive_mb_s"] == 3.0 and c["measured"]["archive_mb_s"] == ["R1"]   # 300 MB / (600 s / 6)
    assert "download_s_per_video" not in c["measured"]                  # never mixed into YouTube's speed


# ---- hub ---------------------------------------------------------------------------------------------------------
def test_hub_done_keys_new_and_old_runs(monkeypatch, tmp_path):
    rows = [{"video_id": "v1", "title": "هل يجوز رضاعة الكبير؟"}, {"video_id": "v2", "title": "سؤال"}]
    src = {"runs/R0/tadqeeq/fatwas.jsonl": "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
           "runs/R1/done_keys.txt": "مفتاحمحفوظ\n"}
    calls = []

    def fetch_file(repo, path, refresh=False):
        calls.append(path)
        p = tmp_path / path.replace("/", "_")
        p.write_text(src[path], encoding="utf-8")
        return p
    monkeypatch.setattr(hub, "list_files", lambda repo: [*src, "runs/R0/done_ids.txt", "runs/R1/done_ids.txt"])
    monkeypatch.setattr(hub, "fetch_file", fetch_file)
    want = {S.title_key(r["title"]) for r in rows} | {"مفتاحمحفوظ"}
    assert hub.done_keys("u/fz") == want
    assert hub.done_keys("u/fz") == want and calls.count("runs/R0/tadqeeq/fatwas.jsonl") == 1   # computed once


# ---- settings cell, run ids, launch ------------------------------------------------------------------------------
def test_settings_cell_run_id_and_launch_for_archive(monkeypatch):
    config._MODULES.pop("notebook_cells", None)
    s = {"SOURCE_URL": DURUS_URL, "GROUPS": [GROUP], "INCLUDE_VIDEO": True, "DATASET": "fz"}
    back = kaggle_run.parse_settings_cell(kaggle_run.settings_cell(s))
    assert back["SOURCE_URL"] == DURUS_URL and back["GROUPS"] == [GROUP] and back["INCLUDE_VIDEO"] is True
    assert kaggle_run.make_run_id(DURUS_URL, when=datetime(2026, 12, 1, 0, 9)) == "2026-12-01_0009_fawzan-durus-cut"
    rec = kaggle_run.launch(s, dry_run=True)
    assert rec["playlist_id"] == "fawzan-durus-cut" and rec["source"] == "archive"
    assert rec["run_id"].endswith("_fawzan-durus-cut") and rec["settings"]["GROUPS"] == [GROUP]
    found = {**rec, "run_id": None, "launched": "2026-12-01T00:05:00+00:00"}
    assert kaggle_run.find_run_id(found, ["live/2026-12-01_0009_fawzan-durus-cut.json",
                                          "live/2026-12-01_0010_PLx.json"]) == "2026-12-01_0009_fawzan-durus-cut"


# ---- the app -----------------------------------------------------------------------------------------------------
def drain_all(gen):
    return list(gen)


def test_app_fetch_shows_progress_then_groups(durus, monkeypatch):
    def slow_fetch(url, refresh=False, include_video=False, progress=None, **kw):
        progress("15 audio/video files in 1 item(s)")
        time.sleep(1.6)
        return durus
    monkeypatch.setattr(playlist, "is_cached", lambda url, include_video=False: False)
    monkeypatch.setattr(playlist, "fetch", slow_fetch)
    outs = drain_all(app.fetch_playlist(DURUS_URL, False, False, [GROUP, "gone"]))
    assert len(outs) >= 2 and "Listing archive.org" in outs[0][0]
    assert any("15 audio/video files" in o[0] for o in outs[:-1])
    head, pl, box, groups, table = outs[-1]
    assert "archive.org item" in head and "15 files" in head and "estimated" in head and "video twins" in head
    assert pl is durus and box["visible"] is True and groups["choices"] == [GROUP] and groups["value"] == [GROUP]
    assert list(table["group"]) == [GROUP]
    monkeypatch.setattr(playlist, "is_cached", lambda url, include_video=False: True)
    monkeypatch.setattr(playlist, "fetch", lambda url, include_video=False, **kw: durus)
    assert len(drain_all(app.fetch_playlist(DURUS_URL))) == 1           # cached: no progress needed


def test_app_analyze_estimate_and_settings(durus, monkeypatch):
    monkeypatch.setattr(estimate, "calibrate", lambda refresh=False: {"values": dict(estimate.DEFAULTS)})
    monkeypatch.setattr(app, "quota_info", lambda: {**QUOTA, "source": "test"})
    e = durus["entries"]
    monkeypatch.setattr(app, "done_map", lambda refresh=False: {e[0]["id"]: ["u/fz"]})
    monkeypatch.setattr(app, "done_keys", lambda repo, refresh=False: {S.title_key(e[1]["title"])})
    counts, hist, long_df, fits, titles, est_html, a, est = app.analyze_form(durus, *form_vals(groups=[GROUP]))
    assert "same title, e.g. from YouTube" in counts and "estimated" in counts and "GROUPS: <b>1</b> of 1" in counts
    assert a["counts"]["already_here"] == 1 and a["counts"]["already_by_title"] == 1 and a["counts"]["new"] == 13
    assert "no bot check" in est_html and "MB/s" in est_html and est["source"] == "archive"
    lim = app.analyze_form(durus, *form_vals(limit=5))
    assert lim[7]["videos"] == 5 and lim[7]["download_gb"] < est["download_gb"]
    monkeypatch.setattr(app, "info", lambda repo, refresh=False: {"meta": {"scholar": "Fawzan"}})
    st = app.form_settings(*form_vals(groups=[GROUP], include_video=True))
    assert st["SOURCE_URL"] == DURUS_URL and st["GROUPS"] == [GROUP] and st["INCLUDE_VIDEO"] is True
    yt = app.form_settings(*form_vals(url="https://www.youtube.com/playlist?list=PLx", groups=[GROUP], include_video=True))
    assert yt["GROUPS"] == [] and yt["INCLUDE_VIDEO"] is False
    assert kaggle_run.parse_settings_cell(app.make_cell(*form_vals(groups=[GROUP])))["GROUPS"] == [GROUP]


def test_app_continue_an_archive_run(monkeypatch):
    run = {"run_id": "2026-12-02_0100_fawzan-durus-cut", "playlist": DURUS_URL, "source": "archive", "mode": "fatwa",
           "groups": [GROUP], "include_video": True, "lecture": {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}}
    monkeypatch.setattr(hub, "dataset_meta", lambda repo: {"runs": [run], "mode": "fatwa", "lecture": run["lecture"]})
    out = app.continue_run(f"d:u/fz::{run['run_id']}")
    assert out[1] == DURUS_URL and out[5] == "fatwa" and out[11]["value"] == [GROUP] and out[12] is True
    rec = {"key": "k1", "launched": "2026-12-02T01:00:00+00:00", "kernel": "u/k", "dataset": "u/fz",
           "settings": {"PLAYLIST_URL": DURUS_URL, "GROUPS": [GROUP], "INCLUDE_VIDEO": False, "MODE": "auto"}}
    kaggle_run._save_history([rec])
    out = app.continue_run("p:k1")
    assert out[1] == DURUS_URL and out[11]["value"] == [GROUP] and out[12] is False


def test_player_and_links():
    url = "https://archive.org/download/fawzan-durus-cut/a.zip/b.mp3"
    h = app.player_html("ia_123", 75.4, 200, audio_url=url)
    assert "<audio" in h and f"src='{url}#t=75,200'" in h and "Listen on archive.org" in h and "iframe" not in h
    assert "#t=0'" in app.player_html("ia_1", 0, None, audio_url=url)
    assert "<audio" not in app.player_html("ia_1", 0, audio_url="https://evil.example/x.mp3")
    assert "youtube-nocookie.com/embed/abcdefghijk?start=5" in app.player_html("abcdefghijk", 5)
    assert app.link_label("https://archive.org/details/x/H0001.mp3") == "Listen on archive.org"
    assert app.link_label("https://www.youtube.com/watch?v=x") == "▶ watch"


def test_review_archive_rows_get_an_audio_player(monkeypatch, tmp_path):
    row = {"video_id": "ia_abc", "source": "archive", "item": "fawzan-durus-cut", "path": f"{GROUP} - صوتي.zip/01. x.mp3",
           "url": S.download_url("fawzan-durus-cut", f"{GROUP} - صوتي.zip/01. x.mp3"), "title": "هل يجوز",
           "raw_title": "[80 84] هل يجوز", "duration_s": 120, "audio_s": 120, "transcript": "a b",
           "answer_tadqeeq": "a b", "findings": [{"type": "QURAN", "ref": "r", "word_start": 1, "laya": {"verdict": "CORRECT"}}],
           "words": [{"w": "a", "s": 0.0, "e": 1.0}, {"w": "b", "s": 50.0, "e": 51.0}]}
    yt = {"video_id": "abcdefghijk", "url": "https://www.youtube.com/watch?v=abcdefghijk", "title": "t", "findings": []}
    f = tmp_path / "fatwas.jsonl"
    f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (row, yt)), encoding="utf-8")
    monkeypatch.setattr(hub, "run_file", lambda repo, rid, rel, refresh=False: f if rel == "tadqeeq/fatwas.jsonl" else None)
    monkeypatch.setattr(hub, "exclusions", lambda repo: {"links": {}})
    review._CACHE.clear()
    one = review.fatwa("u/fz", "R", "ia_abc")
    assert one["source"] == "archive" and one["audio_url"] == row["url"] and one["embed_url"] == row["url"] + "#t=0"
    assert one["findings"][0]["player_url"] == row["url"] + "#t=50"
    head, player, _, _ = app.fatwa_view(one)
    assert "<audio" in player and "Listen on archive.org" in head
    keep = app.review_open_key("u/fz", "R", "ia_abc")[0]
    assert "<audio" in app.review_jump(keep, type("E", (), {"index": [0, 0]})()) and "#t=47" in app.review_jump(
        keep, type("E", (), {"index": [0, 0]})())
    other = review.fatwa("u/fz", "R", "abcdefghijk")
    assert other["audio_url"] is None and "iframe" in app.fatwa_view(other)[1]
    review._CACHE.clear()
