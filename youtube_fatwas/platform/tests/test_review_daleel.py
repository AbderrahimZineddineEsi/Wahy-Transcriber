"""review on the real dataset (read only) and on a synthetic lecture run with passages; daleel.datasets() on the
real Daleel folder; the Daleel search worker for real only with RUN_HEAVY=1 (~3 GB RAM)."""
import json

import pandas as pd
import pytest

from conftest import FAWZAN_REPO
from fatwa_platform import daleel, review

RUN1 = "2026-12-01_0009_PLLDw9qEkVzfY"


@pytest.mark.network
def test_review_real_run():
    p = review.fatwas(FAWZAN_REPO, RUN1, 1, {"verdict": "FALSE", "type": "HADITH"})
    assert p["unit"] == "fatwa" and 0 < p["total"] <= 25
    assert (p["table"]["false"] >= 1).all()
    assert review.fatwas(FAWZAN_REPO, RUN1, 1, {"mismatch": True})["total"] == 3
    allp = review.fatwas(FAWZAN_REPO, RUN1, 2)
    assert allp["total"] == 1543 and allp["page"] == 2 and len(allp["table"]) == 25
    one = review.fatwa(FAWZAN_REPO, RUN1, p["table"]["key"].iloc[0])
    assert one["findings"] and one["embed_url"].startswith("https://www.youtube.com/embed/")
    assert any(f["verdict"] == "FALSE" for f in one["findings"]) and one["raw_title"]
    assert all(f["at_s"] is not None for f in one["findings"])


def test_review_passages(monkeypatch, tmp_path):
    words = [{"w": f"w{i}", "s": float(i), "e": i + 0.5} for i in range(400)]
    video = {"video_id": "L1", "url": "https://www.youtube.com/watch?v=L1", "title": "درس", "audio_s": 400,
             "words": words, "transcript": " ".join(w["w"] for w in words), "answer_tadqeeq": "",
             "findings": [{"type": "QURAN", "word_start": 10, "word_end": 15, "laya": {"verdict": "CORRECT"}},
                          {"type": "HADITH", "word_start": 250, "word_end": 260, "laya": {"verdict": "FALSE"}}]}
    passages = [{"video_id": "L1", "url": "https://www.youtube.com/watch?v=L1&t=0s", "title": "درس · الجزء 1/2",
                 "part": 1, "parts": 2, "start_s": 0, "end_s": 200, "answer_tadqeeq": "a", "transcript": "x y"},
                {"video_id": "L1", "url": "https://www.youtube.com/watch?v=L1&t=180s", "title": "درس · الجزء 2/2",
                 "part": 2, "parts": 2, "start_s": 180, "end_s": 400, "answer_tadqeeq": "b", "transcript": "z"}]
    (tmp_path / "f.jsonl").write_text(json.dumps(video) + "\n")
    (tmp_path / "p.jsonl").write_text("".join(json.dumps(p) + "\n" for p in passages))
    files = {"tadqeeq/fatwas.jsonl": tmp_path / "f.jsonl", "tadqeeq/passages.jsonl": tmp_path / "p.jsonl"}
    monkeypatch.setattr(review.hub, "run_file", lambda repo, run, rel, refresh=False: files.get(rel))
    monkeypatch.setattr(review.hub, "exclusions",
                        lambda repo: {"links": {"https://www.youtube.com/watch?v=L1&t=180s": {"reason": "music"}}})
    review._CACHE.clear()
    p = review.fatwas("u/x", "lec", 1)
    assert p["unit"] == "passage" and p["total"] == 2
    assert list(p["table"]["findings"]) == [1, 1] and list(p["table"]["excluded"]) == [False, True]
    two = review.fatwa("u/x", "lec", "L1#2")
    assert two["embed_url"].endswith("start=180") and two["findings"][0]["type"] == "HADITH"
    assert two["excluded_reason"] == "music"
    assert review.fatwas("u/x", "lec", 1, {"excluded": "hide"})["total"] == 1
    review._CACHE.clear()


def test_daleel_datasets_local():
    if not daleel.extra_dir().is_dir():
        pytest.skip("no Daleel data/extra here")
    df = daleel.datasets(include_hub=False)
    assert isinstance(df, pd.DataFrame) and len(df) >= 1
    assert (df["new_rows"] <= df["rows"]).all()
    hf = df[df["repo"] == FAWZAN_REPO]
    if len(hf):
        assert set(hf["run"]) <= {"2026-11-30_PLLDw9qEkVzfY_first-500_local", RUN1}


@pytest.mark.heavy
def test_daleel_search_worker_real():
    try:
        info = daleel.worker().start()
        assert info["ready"] and info["rows"] > 1000
        res = daleel.search("ما حكم العقيقة عن الغلام والجارية؟", FAWZAN_REPO, k=5)
        assert len(res) == 5 and (res["source"] == "Saleh Al-Fawzan (YouTube)").all()
        assert res["score"].is_monotonic_decreasing and res["link"].str.contains("youtube.com").all()
        anywhere = daleel.search("ما حكم العقيقة؟", None, k=3)
        assert len(anywhere) == 3
        assert daleel.worker_status()["running"]
    finally:
        daleel.stop_search()
    assert not daleel.worker_status()["running"]
