"""hub: read functions on the real (format 1) Fawzan dataset, read only; write functions against a mocked HfApi
(no write token on this machine; the live dataset is never written)."""
import json

import pytest
from huggingface_hub import CommitOperationAdd, CommitOperationDelete

from conftest import FAWZAN_REPO
from fatwa_platform import hub

RUN1 = "2026-12-01_0009_PLLDw9qEkVzfY"
FIRST500 = "2026-11-30_PLLDw9qEkVzfY_first-500_local"


def test_normalize_meta_format1():
    m = hub.normalize_meta({"format": 1, "runs": [{"run_id": "a", "done": 3}]}, "u/n")
    assert m["mode"] == "fatwa" and m["lecture"] == hub.LECTURE_DEFAULTS and m["name"] == "n"
    assert m["runs"][0]["mode"] == "fatwa" and m["runs"][0]["lecture"]["slice_min"] == 3
    m2 = hub.normalize_meta({"format": 2, "mode": "auto", "lecture": {"slice_min": 4},
                             "runs": [{"run_id": "b", "mode": "lecture"}, {"run_id": "c"}]})
    assert m2["runs"][0]["mode"] == "lecture" and m2["runs"][1]["mode"] == "auto"
    assert m2["runs"][1]["lecture"] == {"threshold_min": 20, "slice_min": 4, "overlap_s": 20}


@pytest.mark.network
def test_list_and_info():
    df = hub.list_datasets()
    assert FAWZAN_REPO in set(df["repo"])
    info = hub.dataset_info(FAWZAN_REPO)
    assert info["private"] is True and "daleel-fatwas" in info["tags"]
    assert info["counts"]["runs"] == 2 and info["counts"]["fatwas"] == 2043
    assert info["meta"]["mode"] == "fatwa" and info["meta"]["scholar"] == "Saleh Al-Fawzan (YouTube)"
    assert list(info["runs"]["run_id"]) == [FIRST500, RUN1]
    assert info["size_mb"] > 10 and info["counts"]["orphan_run_folders"] == []


@pytest.mark.network
def test_done_ids():
    ids = hub.done_ids(FAWZAN_REPO)
    assert len(ids) == 2043
    every = hub.all_done_ids()
    assert all(FAWZAN_REPO in every[i] for i in ids)


@pytest.mark.network
def test_run_stats_matches_kaggle_run_1():
    s = hub.run_stats(FAWZAN_REPO, RUN1)
    assert s["fatwas"] == 1543 and s["with_finding"] == 342 and s["audio_min"] == pytest.approx(1003.1, abs=0.5)
    assert s["findings"]["QURAN"]["CORRECT"] == 281 and s["findings"]["QURAN"]["FALSE"] == 63
    assert s["findings"]["HADITH"]["CORRECT"] == 114 and s["findings"]["HADITH"]["FALSE"] == 25
    assert s["words_per_s"] == {"p5": 1.3, "median": 1.69} and s["mismatch_flags"] == 3
    assert s["youtube_blocked"] is True and s["left_for_next_run"] == 2954
    s5 = hub.run_stats(FAWZAN_REPO, FIRST500)
    assert s5["fatwas"] == 500 and s5["with_finding"] == 132 and s5["mismatch_flags"] == 1


@pytest.mark.network
def test_exclusions_missing_file():
    assert hub.exclusions(FAWZAN_REPO) == {"links": {}}


# ---- writes, mocked -------------------------------------------------------------------------------------------
class FakeApi:
    def __init__(self, files=(), exists=False):
        self.commits, self.created, self.settings, self.files, self._exists = [], [], [], list(files), exists

    def repo_exists(self, repo, repo_type=None):
        return self._exists

    def create_repo(self, repo, repo_type=None, private=None):
        self.created.append((repo, repo_type, private))

    def create_commit(self, repo, repo_type=None, operations=(), commit_message=""):
        self.commits.append((repo, list(operations), commit_message))

    def update_repo_settings(self, repo, private=None, repo_type=None):
        self.settings.append((repo, private, repo_type))

    def list_repo_files(self, repo, repo_type=None):
        return self.files


def _added(ops, path):
    op = next(o for o in ops if isinstance(o, CommitOperationAdd) and o.path_in_repo == path)
    return op.path_or_fileobj.decode() if isinstance(op.path_or_fileobj, bytes) else op.path_or_fileobj


def test_create_dataset_mocked(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(hub, "api", lambda: fake)
    out = hub.create_dataset("platform-selftest", "Al-Albani (YouTube)", "lecture", {"slice_min": 4}, private=True)
    assert out["repo"] == "ZenoAbderrahim/platform-selftest"
    assert fake.created == [("ZenoAbderrahim/platform-selftest", "dataset", True)]
    _, ops, _ = fake.commits[0]
    meta = json.loads(_added(ops, "dataset.json"))
    assert meta["format"] == 2 and meta["mode"] == "lecture" and meta["lecture"]["slice_min"] == 4 and meta["runs"] == []
    assert "daleel-fatwas" in _added(ops, "README.md")
    with pytest.raises(ValueError):
        hub.create_dataset("x", "Y", "weird")
    monkeypatch.setattr(hub, "api", lambda: FakeApi(exists=True))
    with pytest.raises(FileExistsError):
        hub.create_dataset("x", "Y")


def test_set_private_mocked(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(hub, "api", lambda: fake)
    hub.set_private("u/x", False)
    assert fake.settings == [("u/x", False, "dataset")]


def test_delete_run_mocked(monkeypatch):
    fake = FakeApi(files=["dataset.json", "runs/r1/done_ids.txt", "runs/r2/done_ids.txt", "live/r2.json"])
    monkeypatch.setattr(hub, "api", lambda: fake)
    meta = {"name": "x", "scholar": "S", "format": 2, "mode": "auto",
            "runs": [{"run_id": "r1", "done": 5}, {"run_id": "r2", "done": 7}]}
    monkeypatch.setattr(hub, "_read_json", lambda repo, path, refresh=True: meta if path == "dataset.json" else None)
    out = hub.delete_run("u/x", "r2")
    assert out["runs_left"] == 1
    _, ops, msg = fake.commits[0]
    dels = {o.path_in_repo for o in ops if isinstance(o, CommitOperationDelete)}
    assert dels == {"runs/r2/", "live/r2.json"}
    assert [r["run_id"] for r in json.loads(_added(ops, "dataset.json"))["runs"]] == ["r1"]
    assert "r2" not in _added(ops, "README.md").split("| run |")[1]
    for bad in ("", "../x", "a/b"):
        with pytest.raises(ValueError):
            hub.delete_run("u/x", bad)
    with pytest.raises(KeyError):
        hub.delete_run("u/x", "nope")


def test_set_excluded_mocked(monkeypatch, tmp_path):
    fake = FakeApi()
    monkeypatch.setattr(hub, "api", lambda: fake)
    store = {"links": {}}
    monkeypatch.setattr(hub, "exclusions", lambda repo: json.loads(json.dumps(store)))
    monkeypatch.setattr(hub, "local_dir", lambda repo: tmp_path)
    ex = hub.set_excluded("u/x", "https://www.youtube.com/watch?v=a", "wrong title")
    assert ex["links"]["https://www.youtube.com/watch?v=a"]["reason"] == "wrong title"
    assert json.loads(_added(fake.commits[0][1], "exclusions.json")) == ex
    store.update(ex)
    ex2 = hub.set_excluded("u/x", "https://www.youtube.com/watch?v=a", None)
    assert ex2["links"] == {} and len(fake.commits) == 2
    hub.set_excluded("u/x", "https://www.youtube.com/watch?v=zzz", None)        # not excluded: no commit
    assert len(fake.commits) == 2
