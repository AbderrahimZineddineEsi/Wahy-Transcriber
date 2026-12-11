"""The UI's handlers, called directly (no browser). Reads go to the real Hub (read only, `network`); every write
(create, visibility, delete, exclude, Kaggle push, Daleel sync/search) is mocked."""
from __future__ import annotations

import json
import os
import stat
import subprocess
from types import SimpleNamespace

import gradio as gr
import pandas as pd
import pytest

from conftest import FAWZAN_REPO, FAWZAN_URL
from fatwa_platform import app, config, daleel, estimate, hub, kaggle_run, review

RUN1 = "2026-12-01_0009_PLLDw9qEkVzfY"
FAKE_TOKEN = "hf_" + "Q" * 34


def form_vals(**kw):
    base = {"url": FAWZAN_URL, "dataset": FAWZAN_REPO, "new_name": "", "new_scholar": "", "start": 1, "end": 300,
            "mode": "auto", "threshold_min": 20, "slice_min": "3", "overlap_s": 20, "title_strip": "", "limit": 0,
            "budget_h": 10, "download_workers": 8, "asr_per_gpu": 2, "consumers": 2, "live": True,
            "groups": [], "include_video": False, "min_min": 0, "max_min": 0, "title_phrases": "",
            "preview_n": "15", "preview_filter": "All"}
    base.update(kw)
    return [base[k] for k in app.FORM_KEYS]


def evt(row):
    return SimpleNamespace(index=[row, 0])


def drain(gen):
    out = None
    for out in gen:
        pass
    return out


@pytest.fixture(autouse=True)
def fresh_cache():
    app.forget()
    yield
    app.forget()


@pytest.fixture
def offline_estimate(monkeypatch):
    """No calibration download and no Kaggle CLI call inside the estimate."""
    monkeypatch.setattr(estimate, "calibrate", lambda refresh=False: {"values": dict(estimate.DEFAULTS)})
    monkeypatch.setattr(app, "kaggle_quota", lambda refresh=False: {"used_h": 2.0, "left_h": 28.0, "total_h": 30.0,
                                                                    "refresh_at": "2026-12-05T00:00:00+00:00"})


# ---- helpers ------------------------------------------------------------------------------------------------------
def test_friendly_turns_errors_into_readable_messages():
    @app.friendly("Doing X")
    def boom():
        raise RuntimeError(f"403 Forbidden for token {FAKE_TOKEN}")
    with pytest.raises(gr.Error) as e:
        boom()
    msg = str(e.value.message)
    assert msg.startswith("Doing X failed") and FAKE_TOKEN not in msg and "WRITE token" in msg

    @app.friendly("Streaming")
    def gen():
        yield 1
        raise ValueError("bad")
    with pytest.raises(gr.Error):
        list(gen())


def test_highlight_marks_findings_and_reports_missing():
    findings = [{"type": "QURAN", "ref": "البقرة: 1", "verdict": "CORRECT", "canonical": "الم", "spoken": "ألم"},
                {"type": "HADITH", "ref": "x", "verdict": "FALSE", "canonical": "ccc", "spoken": "قال <b>"},
                {"type": "HADITH", "ref": "y", "verdict": "NOT_SURE", "canonical": "zzz", "spoken": "غير موجود"}]
    h, missing = app.highlight("قال الله الم ثم قال <b> انتهى", findings)
    assert "<mark class='ff-q'" in h and "<mark class='ff-h'" in h and "v-FALSE" in h
    assert "&lt;b&gt;" in h and "<b>" not in h
    assert missing == [2]


def test_player_html():
    assert "youtube-nocookie.com/embed/abcdefghijk?start=75&end=200" in app.player_html("abcdefghijk", 75.4, 200)
    assert "iframe" not in app.player_html("bad id<script>")


def test_account_and_quota_parse(monkeypatch):
    outs = {"config": ("Configuration values from /home/u/.kaggle\n- username: someone\n- auth_method: ACCESS_TOKEN\n"
                       "- path: None\n", 0),
            "quota": ("resource  used   remaining  total   refreshAt\n--------  -----\n"
                      "GPU       2.31h  27.69h     30.00h  2026-12-05T00:00:00+00:00\n", 0)}
    monkeypatch.setattr(kaggle_run.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, outs[argv[1]][1], stdout=outs[argv[1]][0], stderr=""))
    assert kaggle_run.account() == {"ok": True, "username": "someone", "auth_method": "ACCESS_TOKEN", "message": ""}
    assert kaggle_run.kaggle_quota() == {"used_h": 2.31, "left_h": 27.69, "total_h": 30.0,
                                         "refresh_at": "2026-12-05T00:00:00+00:00"}


# ---- 1. Datasets ---------------------------------------------------------------------------------------------------
@pytest.mark.network
def test_datasets_tab_reads():
    df = app.datasets_overview()
    assert FAWZAN_REPO in set(df["dataset"])
    row = df[df["dataset"] == FAWZAN_REPO].iloc[0]
    assert row["videos done"] >= 1543 and row["mode"] == "fatwa" and row["visibility"] in ("private", "public")
    md, runs, dd, vis = app.dataset_detail(FAWZAN_REPO)
    assert "Saleh Al-Fawzan" in md and RUN1 in list(runs["run_id"]) and RUN1 in dd["choices"]
    md, table, samples = drain(app.run_quality(FAWZAN_REPO, RUN1))
    assert "1543 videos" in md and "mismatch" in md
    assert set(table["type"]) >= {"QURAN", "HADITH"} and "watch" in samples and "dir='rtl'" in samples


def test_dataset_writes_mocked(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "create_dataset", lambda *a: calls.append(("create", a)) or
                        {"repo": "u/new-ds", "url": "https://huggingface.co/datasets/u/new-ds"})
    monkeypatch.setattr(hub, "set_private", lambda repo, p: calls.append(("private", repo, p)))
    monkeypatch.setattr(hub, "delete_run", lambda repo, rid: calls.append(("delete", repo, rid)) or {"runs_left": 0})
    monkeypatch.setattr(app, "datasets_overview", lambda refresh=False: pd.DataFrame())
    monkeypatch.setattr(app, "dataset_choices", lambda **kw: [("new-ds", "u/new-ds")])
    monkeypatch.setattr(app, "dataset_detail", lambda repo, refresh=False: ("", pd.DataFrame(), gr.update(), None))
    with pytest.raises(gr.Error):
        app.create_dataset("bad name!", "x", "auto", 20, 3, 20, True)
    with pytest.raises(gr.Error):
        app.create_dataset("ok-name", "  ", "auto", 20, 3, 20, True)
    msg, _, dd = app.create_dataset("new-ds", "Someone (YouTube)", "lecture", 25, 4, 15, True)
    assert "Created" in msg and calls[-1] == ("create", ("new-ds", "Someone (YouTube)", "lecture",
                                                        {"threshold_min": 25.0, "slice_min": 4.0, "overlap_s": 15.0}, True))
    with pytest.raises(gr.Error):                                   # public needs the confirm box
        app.set_visibility("u/new-ds", "public", False)
    app.set_visibility("u/new-ds", "public", True)
    assert calls[-1] == ("private", "u/new-ds", False)
    n = len(calls)
    with pytest.raises(gr.Error):                                   # wrong confirmation: nothing deleted
        app.delete_run("u/new-ds", "2026-12-01_0009_PLx", "2026-12-01_0009_PL")
    assert len(calls) == n
    app.delete_run("u/new-ds", "2026-12-01_0009_PLx", " 2026-12-01_0009_PLx ")
    assert calls[-1] == ("delete", "u/new-ds", "2026-12-01_0009_PLx")


# ---- 2. New run ----------------------------------------------------------------------------------------------------
def test_form_settings_and_cell(stand_in_free):
    s = app.form_settings(*form_vals(slice_min="3.5", title_strip=r"\s*-\s*x.*$"))
    assert s["DATASET"] == "fawzan-youtube-fatwas" and s["SLICE_MIN"] == 3.5 and s["START"] == 1 and s["END"] == 300
    cell = app.make_cell(*form_vals(slice_min="3.5", title_strip=r"\s*-\s*x.*$"))
    back = kaggle_run.parse_settings_cell(cell)
    assert back["SOURCE_URL"] == FAWZAN_URL and back["SLICE_MIN"] == 3.5 and back["TITLE_STRIP"] == r"\s*-\s*x.*$"
    new = app.form_settings(*form_vals(dataset=app.NEW_DATASET, new_name="albani-lectures", new_scholar="الألباني"))
    assert new["DATASET"] == "albani-lectures" and new["SCHOLAR"] == "الألباني"
    for bad in (dict(url=""), dict(dataset=app.NEW_DATASET, new_name="a b", new_scholar="x"),
                dict(dataset=app.NEW_DATASET, new_name="ab", new_scholar=""), dict(title_strip="(")):
        with pytest.raises(gr.Error):
            app.form_settings(*form_vals(**bad))
    path = app.make_notebook_file(*form_vals())
    nb = json.loads(open(path, encoding="utf-8").read())
    assert len(nb["cells"]) == 2 and "HF_TOKEN = " not in nb["cells"][0]["source"]


@pytest.fixture
def stand_in_free(monkeypatch):
    """Datasets known without the network (form_settings reads the scholar of an existing dataset)."""
    monkeypatch.setattr(app, "info", lambda repo, refresh=False: {"meta": {"scholar": "Saleh Al-Fawzan (YouTube)"}})


def test_analyze_form(fawzan_playlist, offline_estimate, monkeypatch):
    first = fawzan_playlist["entries"][0]["id"]
    monkeypatch.setattr(app, "done_map", lambda refresh=False: {first: [FAWZAN_REPO]})
    monkeypatch.setattr(app, "done_keys", lambda repo, refresh=False: set())    # ids only here (test_archive: keys)
    out = app.analyze_form(fawzan_playlist, *form_vals(start=1, end=300, slice_min="3"))
    counts, hist, long_df, fits, titles, est_html, a, e = out
    assert "New (to download)" in counts and a["counts"]["in_range"] == 300 and a["counts"]["already_here"] == 1
    assert isinstance(hist, pd.DataFrame) and hist["videos"].sum() == a["counts"]["new"]
    assert "Wall time" in est_html and "28.0 h" in est_html and e["videos"] == a["counts"]["new"]
    assert len(titles) and {"raw", "cleaned"} <= set(titles.columns)
    assert "ff-ok" in fits or "fatwa" in fits
    four = app.analyze_form(fawzan_playlist, *form_vals(slice_min="4", mode="lecture"))[3]
    assert "ff-warn" in four and "truncated" in four
    six = app.analyze_form(fawzan_playlist, *form_vals(slice_min="6", mode="lecture"))[3]
    assert "too long" in six and "ff-bad" in six
    lim = app.analyze_form(fawzan_playlist, *form_vals(limit=10))
    assert lim[7]["videos"] == 10 and "LIMIT = 10" in lim[5]
    badre = app.analyze_form(fawzan_playlist, *form_vals(title_strip="("))
    assert "not valid" in badre[3]
    other = app.analyze_form(fawzan_playlist, *form_vals(dataset=app.NEW_DATASET, new_name="x-y"))
    assert "other datasets" in other[0] and other[6]["counts"]["in_other_datasets"] == 1
    assert app.analyze_form(None, *form_vals())[0].startswith("Fetch a playlist")
    with pytest.raises(gr.Error):
        app.analyze_form(fawzan_playlist, *form_vals(overlap_s=999))


def test_duration_filter_multi_strip_and_preview_count(stand_in_free, offline_estimate, monkeypatch):
    pl = {
        "source": "youtube", "id": "PLanazi", "title": "جميع الفتاوى", "uploader": "ch", "fetched": "2026-12-07",
        "entries": [
            {"id": "v1", "title": "حكم قصير؟ الشيخ عزيز فرحان العنزي", "duration": 45},          # < 1 min
            {"id": "v2", "title": "ما معنى غيرة الله _ الشيخ عزيز فرحان العنزي", "duration": 150}, # 2.5 min
            {"id": "v3", "title": "Is It Permissible? Sheikh Aziz Farhan Al-Anazi", "duration": 120}, # 2.0 min
            {"id": "v4", "title": "سؤال بدون اسم شيخ", "duration": 90},                             # 1.5 min
            {"id": "v5", "title": "درس طويل؟ الشيخ عزيز فرحان العنزي", "duration": 240},           # > 3 min
        ] + [{"id": f"e{i}", "title": f"سؤال {i}؟ الشيخ عزيز فرحان العنزي", "duration": 100} for i in range(25)],
    }
    monkeypatch.setattr(app, "done_map", lambda refresh=False: {})
    monkeypatch.setattr(app, "done_keys", lambda repo, refresh=False: set())
    phrases = "الشيخ عزيز فرحان العنزي\nSheikh Aziz Farhan Al-Anazi"
    # Duration 1-3 min keeps 28 videos (v2, v3, v4 + 25 e*), filtering out v1 (<1m) and v5 (>3m)
    out = app.analyze_form(pl, *form_vals(start=0, end=0, min_min=1, max_min=3, title_phrases=phrases, preview_n="All"))
    counts, hist, _, _, titles, _, a, _ = out
    assert a["counts"]["filtered_short"] == 1 and a["counts"]["filtered_long"] == 1
    assert a["counts"]["filtered_duration"] == 2 and a["counts"]["new"] == 28
    assert "Filtered (duration)" in counts and "1–3 min" in counts
    assert len(titles) == 28
    by_raw = dict(zip(titles["raw"], titles["cleaned"]))
    assert by_raw["ما معنى غيرة الله _ الشيخ عزيز فرحان العنزي"] == "ما معنى غيرة الله"
    assert by_raw["Is It Permissible? Sheikh Aziz Farhan Al-Anazi"] == "Is It Permissible?"
    assert by_raw["سؤال بدون اسم شيخ"] == "سؤال بدون اسم شيخ"
    assert "28" in app.preview_info_html(a)
    # Preview filter: Unchanged only shows only v4
    unch = app.analyze_form(pl, *form_vals(start=0, end=0, min_min=1, max_min=3, title_phrases=phrases,
                                           preview_n="50", preview_filter="Unchanged only"))
    assert list(unch[4]["raw"]) == ["سؤال بدون اسم شيخ"]
    # Settings cell roundtrip preserves MIN_MINUTES, MAX_MINUTES, TITLE_STRIP_PHRASES
    cell = app.make_cell(*form_vals(min_min=1, max_min=3, title_phrases=phrases, title_strip=r"\s*\|\s*فتاوى$"))
    back = kaggle_run.parse_settings_cell(cell)
    assert back["MIN_MINUTES"] == 1 and back["MAX_MINUTES"] == 3
    assert back["TITLE_STRIP_PHRASES"] == ["الشيخ عزيز فرحان العنزي", "Sheikh Aziz Farhan Al-Anazi"]
    assert back["TITLE_STRIP"] == r"\s*\|\s*فتاوى$"
    with pytest.raises(gr.Error):
        app.form_settings(*form_vals(min_min=5, max_min=2))


def test_fetch_playlist_validation(monkeypatch):
    with pytest.raises(gr.Error):
        drain(app.fetch_playlist(""))
    with pytest.raises(gr.Error):
        drain(app.fetch_playlist("https://example.com/x"))
    monkeypatch.setattr(app.playlist, "fetch", lambda url, refresh=False: {
        "id": "PLx", "title": "دروس", "uploader": "ch", "fetched": "2026-12-01",
        "entries": [{"id": "a", "title": "t", "duration": 3600}, {"id": "b", "title": None, "duration": None}]})
    head, pl, box, groups, _ = drain(app.fetch_playlist("https://www.youtube.com/playlist?list=PLx"))
    assert box["visible"] is False and groups["choices"] == []
    assert "2 videos" in head and "1 deleted/private" in head and "1.0 hours" in head and pl["id"] == "PLx"


def test_launch_mocked(stand_in_free, monkeypatch):
    with pytest.raises(gr.Error):
        drain(app.launch_run({}, False, *form_vals()))
    seen = []

    def fake_run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="Kernel version 3 successfully pushed. Please check "
                                           "progress at https://www.kaggle.com/code/u/k", stderr="")
    monkeypatch.setattr(kaggle_run.subprocess, "run", fake_run)
    html = drain(app.launch_run({"gpu_h": 1.0, "wall_h": 1.0}, True, *form_vals()))
    assert "Queued" in html and "version 3" in html and seen[0][1:3] == ["kernels", "push"]
    rec = kaggle_run.history()[-1]
    assert rec["gpu_h_estimated"] == 1.0 and rec["settings"]["DATASET"] == "fawzan-youtube-fatwas"
    monkeypatch.setattr(kaggle_run.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, stdout="", stderr="403 Forbidden"))
    assert "refused" in drain(app.launch_run({}, True, *form_vals()))


# ---- 3. Runs -------------------------------------------------------------------------------------------------------
def test_runs_tab_mocked(monkeypatch):
    rec = {"key": "20261201-0100_PLx", "launched": "2026-12-01T01:00:00+00:00", "kernel": "u/k", "version": 4,
           "url": "https://www.kaggle.com/code/u/k", "dataset": "u/ds", "playlist_id": "PLx", "run_id": None,
           "status": "queued", "settings": {"PLAYLIST_URL": "https://www.youtube.com/playlist?list=PLx", "START": 5,
                                            "END": 90, "MODE": "lecture", "THRESHOLD_MIN": 20, "SLICE_MIN": 4,
                                            "OVERLAP_S": 15, "TITLE_STRIP": "", "LIMIT": 0},
           "gpu_h_estimated": 2.0, "gpu_h_actual": None}
    kaggle_run._save_history([rec])
    monkeypatch.setattr(app, "repo_list", lambda refresh=False: ["u/ds"])
    monkeypatch.setattr(app, "info", lambda repo, refresh=False: {
        "meta": {"runs": [{"run_id": "2026-11-30_0000_PLold", "done": 10, "finished": "x", "playlist":
                           "https://www.youtube.com/playlist?list=PLold", "mode": "fatwa",
                           "lecture": {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}}],
                 "mode": "fatwa", "lecture": {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}},
        "counts": {"live": ["2026-12-01_0102_PLx"]}})
    df, dd = app.runs_overview()
    assert list(df["where"]) == ["launched here", "dataset", "dataset (in progress)"]
    assert dd["value"] == "p:20261201-0100_PLx" and len(dd["choices"]) == 3
    monkeypatch.setattr(kaggle_run, "status", lambda r: {"status": "running", "done": False, "raw": ""})
    monkeypatch.setattr(kaggle_run, "find_run_id", lambda r, files=None: "2026-12-01_0102_PLx")
    monkeypatch.setattr(hub, "dataset_meta", lambda repo: {"runs": [], "mode": "fatwa",
                                                           "lecture": {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}})
    snap = {"run_id": "2026-12-01_0102_PLx", "t": "2026-12-01T01:30:00+00:00", "stage": "farm", "total": 200,
            "done": 50, "pct": 25.0, "blocked": True, "finished": False, "eta_h": 1.5}
    monkeypatch.setattr(kaggle_run, "live", lambda repo, rid: dict(snap))
    h = app.run_progress("p:20261201-0100_PLx")
    assert "running" in h and "50 / 200" in h and "25.0 %" in h and "blocked" in h
    snap.update(finished=True, stage="embedding", blocked=False)
    assert "now at stage <b>embedding</b>" in app.run_progress("p:20261201-0100_PLx")
    snap.update(notebook_done=True)
    assert "Run complete" in app.run_progress("p:20261201-0100_PLx")
    monkeypatch.setattr(kaggle_run, "live", lambda repo, rid: None)
    assert "No live progress" in app.run_progress("d:u/ds::2026-12-01_0102_PLx")
    out = app.continue_run("p:20261201-0100_PLx")
    assert out[1] == rec["settings"]["PLAYLIST_URL"] and out[2] == "u/ds" and out[3:8] == (5, 90, "lecture", 20, "4")
    monkeypatch.setattr(hub, "dataset_meta", lambda repo: app.info(repo)["meta"])
    out = app.continue_run("d:u/ds::2026-11-30_0000_PLold")
    assert out[1].endswith("PLold") and out[5] == "fatwa"
    with pytest.raises(gr.Error):
        app.continue_run("d:u/ds::2026-12-01_0102_PLx")          # still live: not in dataset.json
    monkeypatch.setattr(kaggle_run, "fetch_output", lambda r: {"folder": "/x", "files": ["a/summary.json"], "ok": True,
                                                               "message": ""})
    assert "summary.json" in drain(app.fetch_output("p:20261201-0100_PLx"))
    with pytest.raises(gr.Error):
        drain(app.fetch_output("d:u/ds::2026-11-30_0000_PLold"))


# ---- 4. Daleel -----------------------------------------------------------------------------------------------------
def test_daleel_tab_mocked(monkeypatch):
    monkeypatch.setattr(hub, "list_datasets", lambda: pd.DataFrame(columns=["repo", "private", "last_modified", "url"]))
    monkeypatch.setattr(daleel, "app_status", lambda: {"url": "http://127.0.0.1:7860", "up": False, "error": "x"})
    df, status = app.daleel_overview()
    assert isinstance(df, pd.DataFrame) and "not running" in status
    monkeypatch.setattr(daleel, "sync", lambda: {"ok": True, "output": "Synced 1 dataset"})
    msg, df2, _ = drain(app.daleel_sync())
    assert "Sync done" in msg and "Synced 1 dataset" in msg
    asked = []
    monkeypatch.setattr(daleel, "search", lambda q, repo, k: asked.append((q, repo, k)) or pd.DataFrame(
        [{"rank": 1, "score": 0.8, "source": "S", "title": "عنوان", "link": "https://www.youtube.com/watch?v=a",
          "answer": "جواب"}]))
    states = list(app.daleel_search("ما حكم العقيقة؟", app.ALL_DATASETS, 5))
    assert "Loading the search model" in states[0][0] and "عنوان" in states[-1][0]
    assert asked == [("ما حكم العقيقة؟", None, 5)]
    list(app.daleel_search("سؤال", FAWZAN_REPO, 3))
    assert asked[-1][1] == FAWZAN_REPO
    with pytest.raises(gr.Error):
        drain(app.daleel_search("  ", None, 5))
    assert "not loaded" in app.daleel_stop()


# ---- 5. Review -----------------------------------------------------------------------------------------------------
@pytest.mark.network
def test_review_tab_real_reads_mocked_writes(monkeypatch):
    dd = app.review_runs(FAWZAN_REPO)
    assert RUN1 in dd["choices"]
    table, keys, page, info = drain(app.review_page(FAWZAN_REPO, RUN1, 1, True, "HADITH", "FALSE", False,
                                                    "Show all", False, ""))
    assert len(table) == len(keys) > 0 and "match" in info and list(table.columns) == app.REVIEW_COLS
    cur, head, player, answer, fdf, transcript, reason = app.review_open(FAWZAN_REPO, RUN1, keys, evt(0))
    assert "dir='rtl'" in head and "youtube-nocookie.com/embed/" in player and "v-FALSE" in answer
    assert len(fdf) == len(cur["findings"]) and transcript
    assert "start=" in app.review_jump(cur, evt(0))
    last = drain(app.review_page(FAWZAN_REPO, RUN1, 9999, False, app.ANY, app.ANY, False, "Show all", False, ""))
    assert last[2] == 62                                            # 1,543 fatwas / 25 per page
    filt = (False, app.ANY, app.ANY, False, "Show all", False, "")
    assert drain(app.review_next_page(FAWZAN_REPO, RUN1, 3, *filt))[2] == 4
    assert drain(app.review_prev_page(FAWZAN_REPO, RUN1, 1, *filt))[2] == 1
    assert drain(app.review_first_page(FAWZAN_REPO, RUN1, *filt))[2] == 1
    # exclude / include: the Hub write is mocked, the state lives in memory
    ex = {"links": {}}
    monkeypatch.setattr(hub, "exclusions", lambda repo: ex)
    monkeypatch.setattr(hub, "set_excluded", lambda repo, link, reason: (
        ex["links"].__setitem__(link, {"reason": reason}) if reason else ex["links"].pop(link, None)) or ex)
    with pytest.raises(gr.Error):
        app.review_set_excluded(FAWZAN_REPO, RUN1, cur, True, "")
    msg, head = app.review_set_excluded(FAWZAN_REPO, RUN1, cur, True, "wrong title")
    assert "Hidden" in msg and "hidden from Daleel: wrong title" in head and cur["link"] in ex["links"]
    only = drain(app.review_page(FAWZAN_REPO, RUN1, 1, False, app.ANY, app.ANY, False, "Only excluded", False, ""))
    assert only[1] == [cur["key"]]
    msg, head = app.review_set_excluded(FAWZAN_REPO, RUN1, cur, False, "")
    assert "again" in msg and "hidden from Daleel" not in head and not ex["links"]


# ---- 6. Settings ---------------------------------------------------------------------------------------------------
def test_settings_token_and_values(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hub, "api", lambda: SimpleNamespace(whoami=lambda: {
        "name": "Someone", "auth": {"accessToken": {"role": "write"}}}))
    with pytest.raises(gr.Error):
        app.save_token("not-a-token")
    box, status = app.save_token(FAKE_TOKEN)
    assert box == "" and FAKE_TOKEN not in status and "Someone" in status and "can write" in status
    assert stat.S_IMODE(os.stat(config.SETTINGS_FILE).st_mode) == 0o600
    assert config.hf_token() == FAKE_TOKEN
    assert FAKE_TOKEN not in capsys.readouterr().out
    box, status = app.clear_token()
    assert config.hf_token() is None and "cache login" in status
    vals = app.settings_values()
    vals[0] = str(tmp_path)
    vals[3] = "user/my-kernel"
    vals[9] = 25
    vals[10] = "Friday"
    vals[11] = "personal-hf-token"
    with pytest.raises(gr.Error):
        app.save_settings(*vals[:3], "no slash", *vals[4:])
    with pytest.raises(gr.Error):
        app.save_settings(str(tmp_path / "missing-daleel"), *vals[1:])
    with pytest.raises(gr.Error):
        app.save_settings(*vals[:11], "bad/dataset/ref")
    assert "Saved" in app.save_settings(*vals)
    s = config.load()
    assert s["kaggle_kernel"] == "user/my-kernel" and s["weekly_gpu_h"] == 25 and s["quota_reset_weekday"] == 4
    assert s["kaggle_dataset_sources"] == "abderrahimzineddine/personal-hf-token"
    monkeypatch.setattr(kaggle_run, "account", lambda: {"ok": True, "username": "kuser", "auth_method": "ACCESS_TOKEN",
                                                        "message": ""})
    monkeypatch.setattr(app, "kaggle_quota", lambda refresh=False: None)
    assert "kuser" in app.kaggle_status_html() and "personal-hf-token" in app.kaggle_status_html()


def test_ui_builds_and_no_lambda_hides_a_generator():
    """A lambda that calls a generator handler returns a generator object Gradio cannot stream: forbid it."""
    import inspect
    import re
    demo = app.build()
    assert isinstance(demo, gr.Blocks)
    gens = {n for n, f in vars(app).items() if inspect.isgeneratorfunction(f)}
    fns = demo.fns.values() if isinstance(demo.fns, dict) else demo.fns
    for bf in fns:
        fn = bf.fn
        if fn is None or fn.__name__ != "<lambda>":
            continue
        src = inspect.getsource(fn)
        bad = [g for g in gens if re.search(rf"\b{g}\(", src)]
        assert not bad, f"lambda wraps generator {bad}: {src.strip()}"
