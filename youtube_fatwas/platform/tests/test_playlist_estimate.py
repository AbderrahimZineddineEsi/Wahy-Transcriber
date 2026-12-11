import pytest

from conftest import FAWZAN_REPO
from fatwa_platform import config, estimate, hub, playlist

QUOTA = {"week_start": "", "weekly_gpu_h": 30.0, "used_h": 0.0, "left_h": 30.0, "runs_this_week": []}


@pytest.fixture(scope="module")
def fawzan_done():
    return hub.all_done_ids()


def test_playlist_id():
    assert playlist.playlist_id("https://www.youtube.com/playlist?list=PLLDw9qEkVzfY") == "PLLDw9qEkVzfY"
    assert playlist.playlist_id("https://www.youtube.com/@x/videos") == "_x_videos"


@pytest.mark.network
def test_analyze_fawzan_vs_dataset(fawzan_playlist, fawzan_done):
    a = playlist.analyze(fawzan_playlist, 0, 0, FAWZAN_REPO, "fatwa", 20, 3, 20, "", done_by_dataset=fawzan_done)
    c = a["counts"]
    assert c["in_range"] == len(fawzan_playlist["entries"]) == 4999
    assert c["unavailable"] == 2                    # 2 deleted videos
    assert c["already_here"] == 2043                # 500 + 1,543 done
    assert c["in_other_datasets"] == 0
    assert c["new"] == 4999 - 2 - 2043 == 2954      # = run 1's left_for_next_run
    assert c["rows_to_daleel"] == c["new"]
    assert len(a["new_ids"]) == 2954 and len(set(a["new_ids"]) & set(fawzan_done)) == 0
    assert a["histogram"]["videos"].sum() == 2954
    t = a["titles"].iloc[0]
    assert "الفوزان" not in t["cleaned"] and not t["cleaned"].startswith("[")


@pytest.mark.network
def test_analyze_range_and_other_dataset(fawzan_playlist, fawzan_done):
    a = playlist.analyze(fawzan_playlist, 1, 500, None, "fatwa", done_by_dataset=fawzan_done)
    assert a["counts"]["in_range"] == 500
    # no target dataset: the first 500 are all "in other datasets"
    assert a["counts"]["in_other_datasets"] + a["counts"]["unavailable"] == 500
    assert a["other_datasets"] == [FAWZAN_REPO]


def _lecture_playlist():
    durs = [40, 90, 19 * 60, 21 * 60, 3600, 2 * 3600 + 5]
    return {"id": "PLtest", "title": "t", "entries": [{"id": f"v{i}", "title": f"[{i}] درس {i} - الشيخ الألباني",
                                                         "duration": d} for i, d in enumerate(durs)]
            + [{"id": "gone", "title": None, "duration": None}]}


def test_analyze_modes():
    pl = _lecture_playlist()
    fat = playlist.analyze(pl, mode="fatwa", threshold_min=20, done_by_dataset={})
    assert fat["counts"]["new"] == 3 and fat["counts"]["long_skipped"] == 3 and fat["counts"]["rows_to_daleel"] == 3
    auto = playlist.analyze(pl, mode="auto", threshold_min=20, slice_min=3, overlap_s=20, done_by_dataset={})
    k = [playlist.slices_for(d, 3, 20) for d in (21 * 60, 3600, 2 * 3600 + 5)]
    assert auto["counts"]["new"] == 6 and auto["counts"]["sliced"] == 3
    assert auto["counts"]["rows_to_daleel"] == 3 + sum(k)
    assert list(auto["long"]["slices"]) == k
    lec = playlist.analyze(pl, mode="lecture", threshold_min=20, slice_min=3, overlap_s=20, done_by_dataset={})
    assert lec["counts"]["sliced"] == 6 and lec["counts"]["rows_to_daleel"] >= auto["counts"]["rows_to_daleel"]
    assert auto["counts"]["unavailable"] == 1


def test_slices_rule():
    assert playlist.slices_for(100, 3, 20) == 1
    assert playlist.slices_for(180, 3, 20) == 1
    assert playlist.slices_for(181, 3, 20) == 2
    assert playlist.slices_for(3600, 3, 20) == 23           # ceil((3600-20)/160)


def _est(a, **st):
    return estimate.estimate(a, st, cal=estimate.DEFAULTS, quota_info=QUOTA)


@pytest.mark.network
def test_estimate_fawzan_rest(fawzan_playlist, fawzan_done):
    a = playlist.analyze(fawzan_playlist, 0, 0, FAWZAN_REPO, "fatwa", done_by_dataset=fawzan_done)
    e = _est(a)
    assert e["videos"] == 2954 and e["sessions"] == 2                  # YouTube block at ~1,500 per machine
    assert e["bottleneck"] == "whisper"
    assert 0.5 < e["wall_h"] < 3.0 and e["gpu_h"] == e["wall_h"]
    assert 10 < e["mb"] < 100
    one = _est(a, COOKIES=True)
    assert one["sessions"] == 1 and one["wall_h"] < e["wall_h"]
    slow = _est(a, ASR_PER_GPU=1)
    assert slow["stages_min"]["whisper"] > e["stages_min"]["whisper"]
    # run 1 check: 1,543 fatwas / 1,003 audio min with 1 worker per GPU took 131 min, ~43 min of it Whisper-bound
    r1 = {"counts": {"new": 1543, "rows_to_daleel": 1543, "passages": 0}, "durations_s": [1003 * 60 / 1543] * 1543}
    e1 = _est(r1, ASR_PER_GPU=1)
    assert 35 < e1["stages_min"]["whisper"] < 50


def test_estimate_lectures_and_quota():
    pl = _lecture_playlist()
    a = playlist.analyze(pl, mode="auto", done_by_dataset={})
    e = _est(a)
    assert e["rows_to_daleel"] == a["counts"]["rows_to_daleel"] and e["sessions"] == 1
    assert e["fits_quota"]
    tight = estimate.estimate(a, {}, cal=estimate.DEFAULTS, quota_info={**QUOTA, "left_h": 0.01})
    assert not tight["fits_quota"] and tight["warnings"]
    empty = _est({"counts": {"new": 0, "rows_to_daleel": 0, "passages": 0}, "durations_s": []})
    assert empty["wall_min"] == 0 and empty["sessions"] == 0


def test_quota_from_history():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)     # a Wednesday
    ws = estimate.week_start(now)
    assert ws.weekday() == config.get("quota_reset_weekday") and ws <= now
    hist = [{"run_id": "a", "launched": (ws + timedelta(hours=1)).isoformat(), "gpu_h_estimated": 2.0},
            {"run_id": "b", "launched": (ws + timedelta(hours=2)).isoformat(), "gpu_h_estimated": 9.0, "gpu_h_actual": 3.5},
            {"run_id": "old", "launched": (ws - timedelta(days=1)).isoformat(), "gpu_h_estimated": 20.0}]
    q = estimate.quota(now, hist)
    assert q["used_h"] == 5.5 and q["left_h"] == 24.5 and q["runs_this_week"] == ["a", "b"]


@pytest.mark.network
def test_calibrate_reads_run_1():
    c = estimate.calibrate(refresh=True)
    assert "2026-12-01_0009_PLLDw9qEkVzfY" in c["measured"]["asr_rtf_per_worker"]
    assert "2026-12-01_0009_PLLDw9qEkVzfY" in c["measured"]["download_s_per_video"]
    assert c["values"]["asr_rtf_per_worker"] == pytest.approx(0.085)
    assert c["values"]["download_s_per_video"] > 0
