"""kaggle_run: settings cell round trip (real notebook_cells.py when it exists, a local stand-in otherwise, and the
built-in fallback), notebook shape, launch with a mocked `kaggle` CLI (nothing is pushed), status/history."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from fatwa_platform import config, kaggle_run

SETTINGS = {"SOURCE_URL": "https://www.youtube.com/playlist?list=PLxyz", "START": 3, "END": 40,
            "DATASET": "albani-lectures", "SCHOLAR": "الألباني (YouTube)", "MODE": "auto", "THRESHOLD_MIN": 20,
            "SLICE_MIN": 3.5, "OVERLAP_S": 20, "TITLE_STRIP": r"\s*-\s*سلسلة الهدى والنور.*$", "LIMIT": 0,
            "BUDGET_H": 10.5, "LIVE": True}

STAND_IN = '''
def settings_cell(s):
    return "# settings\\n" + "\\n".join(f"{k} = {v!r}" for k, v in s.items()) + "\\n"

def runner_cell():
    return "exec(open('/tmp/src/tadqeeq/youtube_fatwas/kaggle/notebook_main.py').read())\\n"
'''


@pytest.fixture
def stand_in_cells(tmp_path, monkeypatch):
    p = tmp_path / "notebook_cells.py"
    p.write_text(STAND_IN)
    spec = importlib.util.spec_from_file_location("stand_in_cells", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setitem(config._MODULES, "notebook_cells", mod)
    return mod


def _roundtrip():
    src = kaggle_run.settings_cell({**SETTINGS, "HF_TOKEN": "dummy-not-a-token", "api_key": "x"})
    assert "dummy-not-a-token" not in src
    back = kaggle_run.parse_settings_cell(src)
    for k, v in SETTINGS.items():
        assert back[k] == v, k
    assert "HF_TOKEN" not in back


def test_settings_cell_roundtrip_stand_in(stand_in_cells):
    _roundtrip()
    assert "notebook_main.py" in kaggle_run.runner_cell()


def test_settings_cell_roundtrip_fallback(monkeypatch):
    monkeypatch.setattr(kaggle_run, "_cells_module", lambda: None)
    _roundtrip()
    assert "notebook_main.py" in kaggle_run.runner_cell()


@pytest.mark.skipif(not (config.KAGGLE_DIR / "notebook_cells.py").exists(), reason="notebook_cells.py not written yet")
def test_settings_cell_roundtrip_real():
    config._MODULES.pop("notebook_cells", None)
    _roundtrip()


def test_playlist_url_is_the_old_name_of_source_url():
    """Older run records have PLAYLIST_URL: it is read as SOURCE_URL (and never left beside it)."""
    old = {k: v for k, v in SETTINGS.items() if k != "SOURCE_URL"} | {"PLAYLIST_URL": SETTINGS["SOURCE_URL"]}
    s = kaggle_run.clean_settings(old)
    assert s["SOURCE_URL"] == SETTINGS["SOURCE_URL"] and "PLAYLIST_URL" not in s
    assert kaggle_run.source_url(old) == SETTINGS["SOURCE_URL"]
    back = kaggle_run.parse_settings_cell(kaggle_run.settings_cell(old))
    assert back["SOURCE_URL"] == SETTINGS["SOURCE_URL"]


def test_full_notebook(stand_in_cells):
    nb = json.loads(kaggle_run.full_notebook(SETTINGS))
    assert [c["cell_type"] for c in nb["cells"]] == ["code", "code"]
    assert kaggle_run.parse_settings_cell(nb["cells"][0]["source"])["DATASET"] == "albani-lectures"
    assert nb["metadata"]["kaggle"]["isInternetEnabled"] is True


class FakeRun:
    def __init__(self, outputs):
        self.calls, self.outputs = [], outputs

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out, rc = self.outputs.get(argv[1] if argv[1] != "kernels" else argv[2], ("", 0))
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")


def test_launch_mocked(stand_in_cells, monkeypatch):
    fake = FakeRun({"push": ("Kernel version 7 successfully pushed.  Please check progress at "
                             "https://www.kaggle.com/code/abderrahimzineddine/tadqeeq-fatwa-farm", 0),
                    "status": ('abderrahimzineddine/tadqeeq-fatwa-farm has status "KernelWorkerStatus.RUNNING"', 0)})
    monkeypatch.setattr(kaggle_run.subprocess, "run", fake)
    config.save({"kaggle_dataset_sources": "personal-hf-token"})
    rec = kaggle_run.launch(SETTINGS, estimate={"gpu_h": 1.5, "wall_h": 1.5, "sessions": 1})
    argv = fake.calls[0]
    assert argv[1:3] == ["kernels", "push"] and argv[argv.index("--accelerator") + 1] == "NvidiaTeslaT4"
    meta = json.loads((Path(argv[argv.index("-p") + 1]) / "kernel-metadata.json").read_text())
    assert meta["id"] == "abderrahimzineddine/tadqeeq-fatwa-farm" and meta["title"] == "Tadqeeq Fatwa Farm"
    assert meta["dataset_sources"] == ["abderrahimzineddine/personal-hf-token"]
    assert meta["enable_gpu"] and meta["enable_internet"] and meta["is_private"] and meta["kernel_type"] == "notebook"
    nb = json.loads((Path(argv[argv.index("-p") + 1]) / meta["code_file"]).read_text())
    assert len(nb["cells"]) == 2
    assert rec["status"] == "queued" and rec["version"] == 7 and rec["dataset"].endswith("/albani-lectures")
    assert rec["dataset_sources"] == ["abderrahimzineddine/personal-hf-token"]
    assert kaggle_run.history()[-1]["key"] == rec["key"] and rec["gpu_h_estimated"] == 1.5
    assert rec["run_id"].endswith("_PLxyz_3-40") and kaggle_run.parse_settings_cell(nb["cells"][0]["source"])["RUN_ID"] == rec["run_id"]
    st = kaggle_run.status(rec["key"])
    assert st == {"status": "running", "done": False, "raw": st["raw"]}
    assert fake.calls[1][-1] == "abderrahimzineddine/tadqeeq-fatwa-farm/7"
    assert kaggle_run.get_run(rec["key"])["status"] == "running"
    assert "dummy" not in config.RUNS_FILE.read_text()
    again = kaggle_run.relaunch(rec["key"])                  # continue after a YouTube block: a NEW run id
    assert again["settings"]["SOURCE_URL"] == SETTINGS["SOURCE_URL"] and again["run_id"]
    assert again["dataset_sources"] == ["abderrahimzineddine/personal-hf-token"]
    assert len(kaggle_run.history()) == 2
    assert kaggle_run.parse_dataset_sources("a, user2/b\na") == ["abderrahimzineddine/a", "user2/b"]
    with pytest.raises(ValueError):
        kaggle_run.parse_dataset_sources("bad/slug/extra")


def test_launch_failed_push_and_dry_run(stand_in_cells, monkeypatch):
    fake = FakeRun({"push": ("403 Client Error: Forbidden", 1)})
    monkeypatch.setattr(kaggle_run.subprocess, "run", fake)
    rec = kaggle_run.launch(SETTINGS)
    assert rec["status"] == "push failed"
    dry = kaggle_run.launch(SETTINGS, dry_run=True)
    assert dry["status"] == "dry run" and "--accelerator" in dry["command"] and len(fake.calls) == 1
    with pytest.raises(ValueError):
        kaggle_run.launch({"DATASET": ""})


def test_find_run_id_and_make_run_id():
    from datetime import datetime, timezone
    assert kaggle_run.make_run_id("https://www.youtube.com/playlist?list=PLx", when=datetime(2026, 12, 1, 0, 9)) == "2026-12-01_0009_PLx"
    assert kaggle_run.make_run_id("https://www.youtube.com/playlist?list=PLx", 1, 500,
                                  datetime(2026, 12, 1, 0, 9)).endswith("_PLx_1-500")
    rec = {"launched": datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc).isoformat(), "playlist_id": "PLLDw9qEkVzfY",
           "dataset": "x/y"}
    files = ["runs/2026-11-30_PLLDw9qEkVzfY_first-500_local/done_ids.txt", "live/2026-12-01_0009_PLLDw9qEkVzfY.json",
             "runs/2026-12-01_0009_PLLDw9qEkVzfY/done_ids.txt", "live/2026-12-01_0010_PLother.json"]
    assert kaggle_run.find_run_id(rec, files) == "2026-12-01_0009_PLLDw9qEkVzfY"


def test_live_mocked(monkeypatch, tmp_path):
    p = tmp_path / "live.json"
    p.write_text(json.dumps({"run_id": "r", "total": 200, "done": 50, "stage": "farm", "finished": False}))
    monkeypatch.setattr(kaggle_run.hub, "fetch_file", lambda repo, path, refresh=False: p if path == "live/r.json" else None)
    assert kaggle_run.live("x/y", "r")["pct"] == 25.0
    assert kaggle_run.live("x/y", "nope") is None
