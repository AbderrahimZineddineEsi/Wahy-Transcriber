"""Tests for notebook_main.py / notebook_cells.py / make_notebook.py, without Kaggle, the network or a GPU.

    python -m pytest youtube_fatwas/kaggle/test_notebook_main.py
The reslice test mocks the Hub (prepare / fetch / publish) and, by default, the Daleel build. With DALEEL_REAL=1 and
Daleel's venv it runs the real build_extra_dataset.py on CPU and loads the result through Daleel's
append_extra_datasets with an exclusions.json (load the embedder: run it in a capped unit):

    DALEEL_REAL=1 systemd-run --user --unit=reslice-test --collect --wait --pipe -p MemoryMax=4G -p MemorySwapMax=0 \
        /home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag/.venv/bin/python youtube_fatwas/kaggle/test_notebook_main.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import notebook_cells as C  # noqa: E402
import notebook_main as NM  # noqa: E402
import test_slice_lectures as TS  # noqa: E402

DALEEL_REPO = Path("/home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag")
FAKE_TOKEN = "hf_FAKEtoken0123456789abcdefFAKE"


# ---- cells -----------------------------------------------------------------------------------------------------
def test_settings_cell_round_trip():
    want = {**C.DEFAULTS, "SOURCE_URL": "https://www.youtube.com/playlist?list=PLx-1_y", "MODE": "auto",
            "TITLE_STRIP": r"\s*-\s*سلسلة الهدى والنور.*$", "SCHOLAR": "Al-Albani (YouTube)", "SLICE_MIN": 4,
            "OVERLAP_S": 0, "LIVE": False, "START": 3, "END": 90, "DATASET": "albani-fatwas",
            "INCLUDE_VIDEO": True, "GROUPS": ["أحكام الصيام", "a|b"]}
    src = C.settings_cell(want)
    ns: dict = {}
    exec(compile(src, "<settings>", "exec"), ns)
    assert {k: ns[k] for k in C.DEFAULTS} == want
    assert 'TITLE_STRIP = r"\\s*-\\s*سلسلة' in src                   # a regex stays readable
    assert NM.settings_from(ns)["MODE"] == "auto"
    for tricky in ['a"b\\d', "x\\", "\\\\", "line\nbreak\\s"]:     # quotes, trailing backslashes, newlines: repr
        ns = {}
        exec(C.settings_cell({"TITLE_STRIP": tricky}), ns)
        assert ns["TITLE_STRIP"] == tricky
    ns = {}
    exec(C.settings_cell({"NEW_KNOB": 5}), ns)                     # unknown keys are kept for a newer notebook_main
    assert ns["NEW_KNOB"] == 5


def test_playlist_url_alias():
    url = "https://archive.org/details/fawzan-durus-cut"
    for given in ({"PLAYLIST_URL": url}, {**C.DEFAULTS, "PLAYLIST_URL": url}):    # the platform merges DEFAULTS first
        ns: dict = {}
        exec(C.settings_cell(given), ns)
        assert ns["SOURCE_URL"] == ns["PLAYLIST_URL"] == url
        assert NM.settings_from(ns)["SOURCE_URL"] == url
    assert "PLAYLIST_URL" not in C.settings_cell({"SOURCE_URL": url})
    try:
        C.settings_cell({"SOURCE_URL": url, "PLAYLIST_URL": "https://www.youtube.com/playlist?list=PLother"})
        raise AssertionError("two different URLs accepted")
    except ValueError:
        pass
    assert NM.settings_from({"PLAYLIST_URL": url})["SOURCE_URL"] == url             # an old settings cell
    try:                                                                             # an old line left over
        NM.settings_from({"SOURCE_URL": url, "PLAYLIST_URL": "https://www.youtube.com/playlist?list=PLx"})
        raise AssertionError("conflict accepted")
    except SystemExit as e:
        assert "differ" in str(e)
    s = NM.settings_from({"SOURCE_URL": url, "GROUPS": "أ | ب"})
    assert s["GROUPS"] == ["أ", "ب"] and NM.source_label(url) == "fawzan-durus-cut"
    assert NM.make_run_id(s, NM.datetime(2026, 12, 1, 9, 5, tzinfo=NM.timezone.utc)) == "2026-12-01_0905_fawzan-durus-cut"
    assert NM.source_label("https://archive.org/search?query=creator%3A%28x%29") == "archive_search"
    for bad in ({"GROUPS": [1]}, {"GROUPS": "x", "SOURCE_URL": ""}):
        try:
            NM.settings_from(bad)
            raise AssertionError(bad)
        except SystemExit:
            pass


def test_notebook_two_cells_and_parses():
    out = subprocess.run([sys.executable, str(HERE / "make_notebook.py")], capture_output=True, text=True, check=True)
    assert "2 cells" in out.stdout
    nb = json.loads((HERE / "fatwa_farm_kaggle.ipynb").read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4 and len(nb["cells"]) == 2 and all(c["cell_type"] == "code" for c in nb["cells"])
    for c in nb["cells"]:
        compile(c["source"], "<cell>", "exec")
    assert "notebook_main.py" in nb["cells"][1]["source"] and "youtube-fatwas" in nb["cells"][1]["source"]
    assert "HF_TOKEN" in nb["cells"][0]["source"] and "hf_" not in nb["cells"][0]["source"].replace("hf_token", "")


# ---- settings, token, run id, mode ---------------------------------------------------------------------------
def test_settings_defaults_and_errors():
    s = NM.settings_from({})
    assert s == {**C.DEFAULTS, "ACTION": "farm", "MODE": ""} and "PLAYLIST_URL" not in C.DEFAULTS
    for bad in ({"ACTION": "x"}, {"MODE": "talk"}, {"DATASET": "a b"}, {"ACTION": "reslice"}, {"START": -1},
                {"RUN_ID": "a/b"}, {"SOURCE_URL": ""}):
        try:
            NM.settings_from(bad)
        except SystemExit:
            continue
        raise AssertionError(bad)
    assert NM.make_run_id(NM.settings_from({"ACTION": "reslice", "RESLICE_RUN": "R1"})) == "R1"
    assert NM.make_run_id(NM.settings_from({"RUN_ID": "mine"})) == "mine"
    assert NM.make_run_id(NM.settings_from({"PLAYLIST_URL": "https://www.youtube.com/@dralfawzann/videos"})).endswith("_dralfawzann")


def test_resolve_mode():
    s = NM.settings_from({})
    assert NM.resolve(s, {"mode": "auto", "lecture": {"slice_min": 4}}) == \
        ("auto", {"threshold_min": 20, "slice_min": 4, "overlap_s": 20})
    run = {"mode": "lecture", "lecture": {"threshold_min": 30, "slice_min": 2, "overlap_s": 10}}
    assert NM.resolve(s, {"mode": "fatwa"}, run) == ("lecture", run["lecture"])           # reslice: the run's own
    s2 = NM.settings_from({"MODE": "auto", "THRESHOLD_MIN": 15, "OVERLAP_S": 0})
    assert NM.resolve(s2, {}, run) == ("auto", {"threshold_min": 15, "slice_min": 2, "overlap_s": 0})


def test_hf_token_file_fallback_never_printed():
    with tempfile.TemporaryDirectory() as d:
        assert NM.hf_token(d) == (None, "")
        f = Path(d) / "my-secrets" / "sub" / "hf_token.txt"
        f.parent.mkdir(parents=True)
        f.write_text(FAKE_TOKEN + "\n")
        assert NM.hf_token(d) == (FAKE_TOKEN, "an attached hf_token.txt")
        p = NM.Pipeline(NM.settings_from({}), working=Path(d) / "w", input_root=d, sh=lambda *a, **k: None)
        old = os.environ.get("HF_TOKEN")
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                p.token()
            assert os.environ["HF_TOKEN"] == FAKE_TOKEN
        finally:
            if old is None:
                os.environ.pop("HF_TOKEN", None)
            else:
                os.environ["HF_TOKEN"] = old
        assert FAKE_TOKEN not in buf.getvalue() and "hf_token.txt" in buf.getvalue()


def test_farm_args():
    s = NM.settings_from({"TITLE_STRIP": r"\s*-\s*$x", "MODE": "auto", "LIMIT": 40})
    p = NM.Pipeline(s, working=Path("/tmp/x"), sh=lambda *a, **k: None)
    p.gpu_ids, p.asr_compute, p.node, p.ds = "0,1", "float16", "/tmp/src/node/bin/node", {"repo": "u/d"}
    args = p.farm_args("auto", {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}, "")
    parts = shlex.split(args)
    assert parts[parts.index("--max-minutes") + 1] == "0"
    assert parts[parts.index("--title-strip") + 1] == r"\s*-\s*$x"            # quoted for the shell, intact
    assert parts[parts.index("--live-repo") + 1] == "u/d" and parts[parts.index("--live-run") + 1] == p.run_id
    assert parts[parts.index("--limit") + 1] == "40" and parts[parts.index("--source-url") + 1] == C.DEFAULTS["SOURCE_URL"]
    assert parts[parts.index("--skip-keys") + 1] == "/tmp/x/farm/skip_keys.txt"
    assert "--include-video" not in parts and "--groups" not in parts
    fatwa = shlex.split(p.farm_args("fatwa", {"threshold_min": 25, "slice_min": 3, "overlap_s": 20}, "/k/cookies.txt"))
    assert fatwa[fatwa.index("--max-minutes") + 1] == "25" and fatwa[fatwa.index("--cookies") + 1] == "/k/cookies.txt"
    p.s = {**s, "LIVE": False}
    assert "--live-repo" not in p.farm_args("auto", {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}, "")
    p.s = NM.settings_from({"SOURCE_URL": "https://archive.org/details/x", "INCLUDE_VIDEO": True,
                            "GROUPS": ["أحكام الصيام", "it's"]})
    arc = shlex.split(p.farm_args("fatwa", {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}, ""))
    assert "--include-video" in arc and json.loads(arc[arc.index("--groups") + 1]) == ["أحكام الصيام", "it's"]
    # duration filter + multi-phrase title strip
    p.s = NM.settings_from({"MIN_MINUTES": 1, "MAX_MINUTES": 3,
                            "TITLE_STRIP_PHRASES": ["الشيخ عزيز فرحان العنزي", "Sheikh Aziz Farhan Al-Anazi"],
                            "TITLE_STRIP": r"\s*-\s*extra$"})
    fa_flt = shlex.split(p.farm_args("fatwa", {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}, ""))
    assert fa_flt[fa_flt.index("--min-minutes") + 1] == "1"
    assert fa_flt[fa_flt.index("--max-minutes") + 1] == "3"
    strip_arg = fa_flt[fa_flt.index("--title-strip") + 1]
    ff = NM._load("fatwa_farm")
    assert ff.clean_title("ما معنى غيرة الله _ الشيخ عزيز فرحان العنزي", strip_arg) == "ما معنى غيرة الله"
    assert ff.clean_title("Is It Permissible? Sheikh Aziz Farhan Al-Anazi", strip_arg) == "Is It Permissible?"
    assert ff.clean_title("عنوان - extra", strip_arg) == "عنوان"


# ---- dataset_hub (a fake Hub) ------------------------------------------------------------------------------------
class FakeApi:
    """The HfApi calls dataset_hub makes, on an in-memory repo {path: bytes}."""
    files: dict = {}
    commits: list = []

    def __init__(self, token=None):
        self.token = token

    def whoami(self):
        return {"name": "u"}

    def repo_exists(self, repo, repo_type=None):
        return bool(FakeApi.files)

    def list_repo_files(self, repo, repo_type=None):
        return list(FakeApi.files)

    def create_repo(self, repo, repo_type=None, private=True):
        FakeApi.private = private

    def create_commit(self, repo, repo_type=None, operations=(), commit_message=""):
        FakeApi.commits.append(commit_message)
        for op in operations:
            if type(op).__name__ == "CommitOperationDelete":
                FakeApi.files.pop(op.path_in_repo)
            else:
                src = op.path_or_fileobj
                FakeApi.files[op.path_in_repo] = src if isinstance(src, bytes) else Path(src).read_bytes()

    def upload_file(self, path_or_fileobj, path_in_repo, repo_id, repo_type=None, commit_message=""):
        FakeApi.files[path_in_repo] = path_or_fileobj


def fake_hub(tmp: Path):
    import argparse
    import dataset_hub as H

    def download(repo, f, repo_type=None, token=None):
        out = tmp / "dl" / f
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(FakeApi.files[f])
        return str(out)
    H.HfApi, H.hf_hub_download = FakeApi, download
    FakeApi.files, FakeApi.commits = {}, []
    ns = lambda **k: argparse.Namespace(**{"scholar": "", "json_out": "", "public": False, "mode": "", "threshold_min": None,
                                           "slice_min": None, "overlap_s": None, "build_json": "", "playlist": "p",
                                           "start": 0, "end": 0, "reslice": False, **k})
    return H, ns


def test_dataset_hub_format1_and_2():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        H, ns = fake_hub(d)
        # a format-1 dataset (the live Fawzan one): read as fatwa + default lecture, left at format 1
        v1 = {"name": "fz", "scholar": "Fz (YouTube)", "format": 1, "runs": [{"run_id": "R0", "done": 2}]}
        FakeApi.files = {"dataset.json": json.dumps(v1).encode(), "runs/R0/done_ids.txt": b"a\nb\n"}
        H.prepare(ns(dataset="fz", skip_out=str(d / "skip.txt"), json_out=str(d / "ds.json"), mode="lecture"))
        info = json.loads((d / "ds.json").read_text())
        assert info["mode"] == "fatwa" and info["lecture"] == H.DEFAULT_LECTURE and info["format"] == 1
        assert (d / "skip.txt").read_text().split() == ["a", "b"] and not FakeApi.commits     # prepare never writes
        farm, dal = d / "farm", d / "dal"
        farm.mkdir(), dal.mkdir()
        (farm / "done_ids.txt").write_text("c\n")
        (farm / "fatwas.jsonl").write_text("{}\n")
        (farm / "passages.jsonl").write_text("{}\n{}\n{}\n")
        (dal / "metadata.json").write_text(json.dumps({"n_rows": 3}))
        (dal / "clean.csv").write_text("x")
        H.publish(ns(dataset="fz", run_id="R1", farm=str(farm), daleel=str(dal), mode="auto", slice_min=4.0))
        meta = json.loads(FakeApi.files["dataset.json"])
        r1 = meta["runs"][-1]
        assert meta["format"] == 1 and "mode" not in meta                    # the dataset's own fields untouched
        assert r1["mode"] == "auto" and r1["lecture"]["slice_min"] == 4.0 and r1["rows"] == 3 and r1["passages"] == 3
        assert "runs/R1/tadqeeq/passages.jsonl" in FakeApi.files and "runs/R1/daleel/clean.csv" in FakeApi.files
        assert "| auto | 1 | 3 |" in FakeApi.files["README.md"].decode()
        # reslice R1 as whole fatwas: passages.jsonl goes, the run keeps its counts, tadqeeq/ is not re-uploaded
        (farm / "passages.jsonl").unlink()
        (farm / "fatwas.jsonl").write_text("CHANGED")
        (dal / "metadata.json").write_text(json.dumps({"n_rows": 1}))
        H.publish(ns(dataset="fz", run_id="R1", farm=str(farm), daleel=str(dal), mode="fatwa", reslice=True))
        meta = json.loads(FakeApi.files["dataset.json"])
        r1 = meta["runs"][-1]
        assert r1["mode"] == "fatwa" and r1["rows"] == 1 and r1["done"] == 1 and "resliced" in r1
        assert "runs/R1/tadqeeq/passages.jsonl" not in FakeApi.files
        assert FakeApi.files["runs/R1/tadqeeq/fatwas.jsonl"] == b"{}\n"
        # a new dataset: format 2 with its mode and lecture
        FakeApi.files = {}
        H.prepare(ns(dataset="new-ds", scholar="New (YouTube)", skip_out=str(d / "s2.txt"), json_out=str(d / "n.json"),
                     mode="lecture", overlap_s=10.0))
        meta = json.loads(FakeApi.files["dataset.json"])
        assert meta["format"] == 2 and meta["mode"] == "lecture" and meta["lecture"]["overlap_s"] == 10.0
        assert FakeApi.private is True and H.readme.__code__.co_varnames[:2] == ("repo", "meta")
        H.push_live("u/new-ds", "R9", {"stage": "farm", "done": 1, "total": 2})
        assert json.loads(FakeApi.files["live/R9.json"])["stage"] == "farm"


# ---- fatwa_farm: lecture runs and live snapshots (no servers) ----------------------------------------------------
def test_farm_no_cap_timeouts_and_live():
    import argparse
    import fatwa_farm as FF
    with tempfile.TemporaryDirectory() as d:
        w = Path(d)
        (w / "playlist.json").write_text(json.dumps({"id": "PL", "title": "t", "entries": [
            {"id": "short", "title": "سؤال", "duration": 60}, {"id": "lecture", "title": "درس", "duration": 5400}]}))
        (w / "fatwas.jsonl").write_text("")
        a = argparse.Namespace(work=str(w), start=0, end=0, skip_ids="", skip_keys="", only_ids="", title_strip="",
                               limit=0, max_minutes=0, live_repo="u/d", live_run="R1", live_every=300, source="",
                               playlist="https://www.youtube.com/playlist?list=PL", groups="", include_video=False)
        farm = FF.Farm(a)
        assert [v["id"] for v in farm.videos()] == ["short", "lecture"]          # 0 = no cap
        farm.a.max_minutes = 20
        assert [v["id"] for v in farm.videos()] == ["short"]
        assert FF.Farm.job_timeout(5400) == 1800 + 10800 and FF.Farm.http_timeout(5400) == 60 + 270
        sent = []

        class Hub:
            @staticmethod
            def push_live(repo, run, snap):
                sent.append((repo, run, snap))
        FF.load_dataset_hub = lambda: Hub
        farm.total, farm.stage = 2, "farm"
        farm.counts.update(done=1, download_ok=2, bot_check=3)
        farm.push_live(finished=True)
        repo, run, snap = sent[-1]
        keys = {"run_id", "t", "elapsed_min", "stage", "total", "done", "downloaded", "download_failed", "bot_checks",
                "waiting_audio", "waiting_words", "rate_h", "eta_h", "blocked", "finished"}
        assert (repo, run) == ("u/d", "R1") and set(snap) == keys and snap["finished"] is True and snap["eta_h"] == 0
        assert snap["done"] == 1 and snap["bot_checks"] == 3 and json.loads((w / "live.json").read_text()) == snap

        class Broken:
            @staticmethod
            def push_live(*_):
                raise ConnectionError("no network")
        FF.load_dataset_hub = lambda: Broken
        farm.push_live(finished=True)                                             # logged, not raised
        assert "live upload failed (ignored): ConnectionError" in (w / "progress.log").read_text()
        farm.a.live_repo = ""
        n = len(sent)
        farm.push_live(finished=True)
        assert len(sent) == n


# ---- the reslice path ------------------------------------------------------------------------------------------
class FakeHub:
    """Stands in for the shell: dataset_hub.py prepare / fetch / publish and pip are faked, slice_lectures.py runs,
    the Daleel build runs for real (real=True) or is faked."""

    def __init__(self, run_dir: Path, real: bool):
        self.run_dir, self.real, self.calls, self.published = run_dir, real, [], None

    def __call__(self, cmd: str, **kw) -> None:
        self.calls.append(cmd)
        argv = shlex.split(cmd.split(" && ")[-1].split(" > ")[0])
        opt = lambda k: argv[argv.index(k) + 1]
        if "dataset_hub.py" in cmd and argv[2] == "prepare":
            Path(opt("--skip-out")).write_text("")
            Path(opt("--json-out")).write_text(json.dumps({
                "repo": "u/test-lectures", "new": False, "scholar": "Test (YouTube)", "runs": 1, "done": 3,
                "format": 1, "mode": "fatwa", "lecture": NM.LECTURE_DEFAULTS, "run_ids": ["R1"]}))
        elif "dataset_hub.py" in cmd and argv[2] == "fetch":
            out = Path(opt("--out"))
            shutil.copy(self.run_dir / "fatwas.jsonl", out / "fatwas.jsonl")
            Path(opt("--json-out")).write_text(json.dumps({"repo": "u/test-lectures", "scholar": "Test (YouTube)",
                                                           "run": {"run_id": "R1", "done": 3}, "mode": "fatwa",
                                                           "lecture": NM.LECTURE_DEFAULTS}))
        elif "dataset_hub.py" in cmd and argv[2] == "publish":
            self.published = argv
        elif "fatwa_farm.py" in cmd:                       # the farm: its output files, as a finished run
            out = Path(opt("--work"))
            shutil.copy(self.run_dir / "fatwas.jsonl", out / "fatwas.jsonl")
            ids = [json.loads(x)["video_id"] for x in (out / "fatwas.jsonl").read_text().splitlines()]
            (out / "done_ids.txt").write_text("\n".join(ids) + "\n")
            (out / "summary.json").write_text(json.dumps({"counts": {"done": len(ids)}, "youtube_blocked": True,
                                                          "left_for_next_run": 7}))
            (out / "live.json").write_text(json.dumps({"run_id": opt("--live-run"), "done": len(ids), "finished": True}))
            self.farm_argv = argv
        elif "pip install" in cmd:
            pass
        elif "build_extra_dataset.py" in cmd and not self.real:
            data = Path(opt("--data-dir"))
            rows = [json.loads(x) for x in Path(opt("--input")).read_text().splitlines() if x.strip()]
            out = data / "extra" / opt("--name")
            out.mkdir(parents=True, exist_ok=True)
            meta = {"n_rows": len(rows), "n_passages": sum("part" in r for r in rows), "n_truncated": 0}
            (out / "metadata.json").write_text(json.dumps(meta))
            (data / "build.json").write_text(json.dumps(meta))
        else:
            subprocess.run(cmd, shell=True, check=True, **kw)


def reslice(real: bool):
    rows = TS.real_rows()
    good = [r for r in rows if r.get("words") and r["findings"]][:30] + [r for r in rows if r.get("words")][:30]
    lecture = TS.glued_lecture(good, n=60)
    if real:                       # a tiny sample for the CPU embedder: the first ~8 minutes
        keep = [w for w in lecture["words"] if w["e"] <= 480]
        lecture = {**lecture, "words": keep, "audio_s": keep[-1]["e"],
                   "findings": [f for f in lecture["findings"] if f["word_end"] < len(keep)],
                   "transcript": " ".join(w["w"] for w in keep)}
    shorts = [r for r in rows if r.get("words")][100:103]
    d = Path(tempfile.mkdtemp(prefix="reslice-test-"))
    run_dir = d / "hub_run"
    run_dir.mkdir()
    (run_dir / "fatwas.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in shorts + [lecture]))
    s = NM.settings_from({"ACTION": "reslice", "RESLICE_RUN": "R1", "MODE": "auto", "THRESHOLD_MIN": 5, "SLICE_MIN": 3, "OVERLAP_S": 20,
                          "LIVE": False, "DATASET": "test-lectures"})
    hub = FakeHub(run_dir, real)
    daleel_path = DALEEL_REPO
    if not real:
        daleel_path = d / "daleel"
        daleel_path.mkdir()
    p = NM.Pipeline(s, working=d / "working", input_root=str(d / "input"), daleel=daleel_path, device="cpu", sh=hub)
    (d / "input" / "ds").mkdir(parents=True)
    (d / "input" / "ds" / "hf_token.txt").write_text(FAKE_TOKEN)      # token() takes the attached-file fallback
    old = os.environ.get("HF_TOKEN")
    try:
        p.run()
    finally:
        os.environ.pop("HF_TOKEN", None) if old is None else os.environ.__setitem__("HF_TOKEN", old)
    passages = [json.loads(x) for x in (p.work / "passages.jsonl").read_text().splitlines()]
    n_parts = TS.SL.plan(TS.SL.duration_of(lecture), 3, 20)
    assert len(passages) == 3 + n_parts and sum("part" in x for x in passages) == n_parts
    pub = hub.published
    assert pub and "--reslice" in pub and pub[pub.index("--mode") + 1] == "auto" and pub[pub.index("--run-id") + 1] == "R1"
    assert not any("yt_dlp" in c or "fatwa_farm.py" in c or "uv sync" in c for c in hub.calls)   # no download, no Whisper
    return p, passages, d


def test_farm_path_mocked():
    rows = TS.real_rows()
    lecture = TS.glued_lecture([r for r in rows if r.get("words")], n=40)
    shorts = [r for r in rows if r.get("words")][200:203]
    d = Path(tempfile.mkdtemp(prefix="farm-test-"))
    (d / "hub_run").mkdir()
    (d / "hub_run" / "fatwas.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in shorts + [lecture]))
    (d / "input" / "ds").mkdir(parents=True)
    (d / "input" / "ds" / "hf_token.txt").write_text(FAKE_TOKEN)
    s = NM.settings_from({"MODE": "auto", "LIVE": True, "DATASET": "test-lectures",
                          "PLAYLIST_URL": "https://www.youtube.com/playlist?list=PLtest"})
    hub = FakeHub(d / "hub_run", real=False)
    p = NM.Pipeline(s, working=d / "working", input_root=str(d / "input"), daleel=DALEEL_REPO, device="cpu", sh=hub)
    lives = []
    p.live = lambda stage, **k: lives.append((stage, k))                 # no Hub
    p.gpus = lambda: setattr(p, "gpu_ids", "0,1") or setattr(p, "asr_compute", "float16") or setattr(p, "gpu_list", ["0, T4"])
    p.setup = lambda: setattr(p, "node", "/tmp/src/node/bin/node")
    old = os.environ.get("HF_TOKEN")
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            p.run()
    finally:
        os.environ.pop("HF_TOKEN", None) if old is None else os.environ.__setitem__("HF_TOKEN", old)
    out = buf.getvalue()
    assert FAKE_TOKEN not in out and FAKE_TOKEN not in " ".join(hub.calls)
    fa = hub.farm_argv
    assert fa[fa.index("--max-minutes") + 1] == "0" and fa[fa.index("--live-repo") + 1] == "u/test-lectures"
    passages = [json.loads(x) for x in (p.work / "passages.jsonl").read_text().splitlines()]
    assert len(passages) == 3 + TS.SL.plan(TS.SL.duration_of(lecture), 3, 20)
    pub = hub.published
    assert "--reslice" not in pub and pub[pub.index("--mode") + 1] == "auto" and pub[pub.index("--run-id") + 1] == p.run_id
    assert [x[0] for x in lives] == ["setup", "slicing", "embedding", "publishing", "published"]
    summ = json.loads((p.work / "summary.json").read_text())
    assert summ["mode"] == "auto" and summ["daleel_rows"] == len(passages) and "YouTube stopped this machine" in out
    shutil.rmtree(d)


def test_reslice_mocked_embed():
    p, passages, d = reslice(real=False)
    meta = json.loads((p.daleel_out / "build.json").read_text())
    assert meta["n_rows"] == len(passages)
    shutil.rmtree(d)


def real_reslice_and_daleel_load() -> None:
    """DALEEL_REAL=1: the real Daleel build on CPU, then Daleel's loader with an exclusions.json."""
    import pandas as pd
    import torch
    p, passages, d = reslice(real=True)
    out = p.daleel_out / "extra" / "R1"
    df = pd.read_csv(out / "clean.csv")
    emb = torch.load(out / "embeddings.pt", weights_only=True)
    meta = json.loads((p.daleel_out / "build.json").read_text())
    n_parts = sum("part" in x for x in passages)
    assert len(df) == len(passages) == emb.shape[0] and meta["n_passages"] == n_parts
    assert {"part", "parts", "start_s"} <= set(df.columns)
    assert df.loc[df["part"].notna(), "title_answer_sim"].isna().all()           # passages: no mismatch check
    assert df.loc[df["part"].isna(), "title_answer_sim"].notna().all()
    assert df.loc[df["part"].notna(), "links"].str.contains("&t=").all()
    print("daleel build:", {k: meta[k] for k in ("n_rows", "n_passages", "n_truncated", "encode_s", "median_tokens")})
    # Daleel's loader: data/extra/hf/<owner>__<name>/runs/<run>/daleel/ + exclusions.json at the dataset root
    sys.path.insert(0, str(DALEEL_REPO))
    import app as daleel_app
    data = d / "daleel_data"
    run = data / "extra" / "hf" / "u__test-lectures" / "runs" / "R1" / "daleel"
    run.mkdir(parents=True)
    hand = data / "extra" / "aaa_handmade"            # a hand-made copy of the same rows, loaded first
    hand.mkdir(parents=True)
    for f in ("clean.csv", "embeddings.pt", "metadata.json"):
        shutil.copy(out / f, run / f)
        shutil.copy(out / f, hand / f)
    hidden = [df["links"].iloc[0], df.loc[df["part"].notna(), "links"].iloc[1]]
    (data / "extra" / "hf" / "u__test-lectures" / "exclusions.json").write_text(json.dumps(
        {"links": {link: {"reason": "test", "at": "2026-12-01T00:00:00+00:00"} for link in hidden}}))
    main_df = pd.DataFrame({"fatwa_id": [0, 1], "source": ["Ibn Baz", "Ibn Baz"], "links": ["a", "b"]})
    main_emb = torch.nn.functional.normalize(torch.randn(2, emb.shape[1]), dim=1)
    new_df, new_emb = daleel_app.append_extra_datasets(data, main_df, main_emb)
    assert len(new_df) == 2 + len(df) - 2 and new_emb.shape[0] == len(new_df)
    assert not set(hidden) & set(new_df["links"])          # hidden in the hand-made copy too (union of exclusions)
    print("daleel load ok:", len(new_df) - 2, "rows loaded,", len(hidden), "excluded")
    shutil.rmtree(d)


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    if os.environ.get("DALEEL_REAL") == "1":
        tests = [real_reslice_and_daleel_load]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("ok  ", fn.__name__)
        except TS._Skip as e:
            print("skip", fn.__name__, e)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failed += 1
            print("FAIL", fn.__name__, repr(e)[:500])
    sys.exit(1 if failed else 0)
