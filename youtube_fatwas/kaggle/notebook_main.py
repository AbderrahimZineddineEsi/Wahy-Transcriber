"""Everything the Kaggle notebook does after its settings cell. The runner cell (notebook_cells.runner_cell) clones this
repo and exec()s this file in the notebook's namespace, so the settings are globals; a missing one takes its default
(notebook_cells.SETTINGS).

ACTION = "farm" (a YouTube playlist or an archive.org item / collection / search → a new run):
    token → dataset (create, or read its mode and skip list) → setup (Node, ffmpeg, uv, Daleel, Tadqeeq's venv, corpus,
    models) → fatwa_farm.py (downloads, Whisper, Tadqeeq + Laya; live snapshots) → slice_lectures.py (lecture/auto)
    → Daleel embeddings → publish runs/<run>/ → summary
ACTION = "reslice" (an existing run, no download, no Whisper):
    token → fetch runs/<run>/tadqeeq/fatwas.jsonl → slice with the new MODE / SLICE_MIN / OVERLAP_S → Daleel
    embeddings → replace runs/<run>/daleel/ and passages.jsonl

The HF token: the Kaggle secret HF_TOKEN, else a file hf_token.txt in an attached Kaggle dataset
(/kaggle/input/**/hf_token.txt). It goes into the environment only; it is never printed or written.

Locally: python notebook_main.py --selftest   (the pure parts; test_notebook_main.py covers the rest)
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

if globals().get("TADQEEQ_SRC"):     # exec'd by the runner cell (no __file__ there)
    _SRC_DIR = Path(globals()["TADQEEQ_SRC"])
elif globals().get("__file__"):
    _SRC_DIR = Path(__file__).resolve().parents[2]
else:
    _SRC_DIR = Path("/tmp/src/tadqeeq")
KAGGLE_DIR = _SRC_DIR / "youtube_fatwas" / "kaggle"
_MODS: dict = {}                       # per exec: a re-run after `git reset` loads the new code


def _load(name: str):
    if name not in _MODS:
        spec = importlib.util.spec_from_file_location(f"_nb_{name}", KAGGLE_DIR / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MODS[name] = mod
    return _MODS[name]


cells = _load("notebook_cells")
MODES = ("fatwa", "lecture", "auto")
LECTURE_DEFAULTS = {"threshold_min": 20, "slice_min": 3, "overlap_s": 20}   # = dataset_hub.DEFAULT_LECTURE


# ---- settings, token, ids (pure: tested locally) -----------------------------------------------------------------
def settings_from(g: dict) -> dict:
    """The settings from the notebook's globals, defaults filled in, checked."""
    s = {k: g.get(k, v) for k, v in cells.DEFAULTS.items()}
    errors = []
    old = g.get("PLAYLIST_URL")                       # the older name of SOURCE_URL
    if old and "SOURCE_URL" not in g:
        s["SOURCE_URL"] = old
    elif old and g.get("SOURCE_URL") and str(old).strip() != str(g["SOURCE_URL"]).strip():
        errors.append("SOURCE_URL and PLAYLIST_URL (its older name) differ: keep only SOURCE_URL")
    s["SOURCE_URL"] = str(s["SOURCE_URL"] or "").strip()
    if isinstance(s["GROUPS"], str):
        s["GROUPS"] = [x.strip() for x in s["GROUPS"].split("|") if x.strip()]
    if isinstance(s["TITLE_STRIP_PHRASES"], str):
        s["TITLE_STRIP_PHRASES"] = [x.strip() for x in s["TITLE_STRIP_PHRASES"].splitlines() if x.strip()]
    s["ACTION"] = str(s["ACTION"] or "farm").strip().lower()
    s["MODE"] = str(s["MODE"] or "").strip().lower()
    if s["ACTION"] not in ("farm", "reslice"):
        errors.append(f'ACTION must be "farm" or "reslice", not {s["ACTION"]!r}')
    if s["MODE"] and s["MODE"] not in MODES:
        errors.append(f"MODE must be one of {MODES} or empty, not {s['MODE']!r}")
    if not re.fullmatch(r"[\w.-]+(/[\w.-]+)?", str(s["DATASET"] or "")):
        errors.append("DATASET: letters, digits, - _ . only (optionally owner/name)")
    if s["ACTION"] == "reslice" and not s["RESLICE_RUN"]:
        errors.append('ACTION="reslice" needs RESLICE_RUN (the run id to re-cut)')
    if s["ACTION"] == "farm" and not s["SOURCE_URL"]:
        errors.append("SOURCE_URL is empty")
    if not isinstance(s["GROUPS"], (list, tuple)) or not all(isinstance(x, str) for x in s["GROUPS"]):
        errors.append('GROUPS must be a list of names, e.g. ["أحكام الصيام"] (or [] for all)')
    if not isinstance(s["TITLE_STRIP_PHRASES"], (list, tuple)) or not all(isinstance(x, str) for x in s["TITLE_STRIP_PHRASES"]):
        errors.append('TITLE_STRIP_PHRASES must be a list of strings (or [] for none)')
    if s["RUN_ID"] and not re.fullmatch(r"[\w.-]+", str(s["RUN_ID"])):
        errors.append("RUN_ID: letters, digits, - _ . only")
    for k in ("START", "END", "LIMIT", "DOWNLOAD_WORKERS", "ASR_PER_GPU", "CONSUMERS_PER_SERVER"):
        if not isinstance(s[k], int) or s[k] < 0:
            errors.append(f"{k} must be a whole number >= 0")
    for k in ("MIN_MINUTES", "MAX_MINUTES"):
        if not isinstance(s[k], (int, float)) or isinstance(s[k], bool) or s[k] < 0:
            errors.append(f"{k} must be a number >= 0")
    if (isinstance(s["MIN_MINUTES"], (int, float)) and isinstance(s["MAX_MINUTES"], (int, float))
            and s["MIN_MINUTES"] > 0 and s["MAX_MINUTES"] > 0 and s["MIN_MINUTES"] > s["MAX_MINUTES"]):
        errors.append("MIN_MINUTES cannot be greater than MAX_MINUTES")
    if errors:
        raise SystemExit("Settings: " + "; ".join(errors))
    return s


def hf_token(input_root: str = "/kaggle/input") -> tuple[str | None, str]:
    """(token, where it came from). The Kaggle secret HF_TOKEN first, then an attached hf_token.txt."""
    try:
        from kaggle_secrets import UserSecretsClient     # only inside Kaggle
        tok = (UserSecretsClient().get_secret("HF_TOKEN") or "").strip()
        if tok:
            return tok, "Kaggle secret HF_TOKEN"
    except Exception:
        pass
    for path in sorted(glob.glob(f"{input_root}/**/hf_token.txt", recursive=True)):
        try:
            tok = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if tok:
            return tok, "an attached hf_token.txt"
    return None, ""


def source_label(url: str) -> str:
    """The id part of a run id: the playlist / channel id, the archive.org item or collection, or "archive_search"."""
    url = str(url or "")
    if re.search(r"^https?://([\w-]+\.)*archive\.org/", url):
        m = re.search(r"archive\.org/(?:details|download|embed|metadata)/([^/?#]+)", url)
        return re.sub(r"[^\w-]", "", m.group(1))[:60] if m else "archive_search"
    m = re.search(r"list=([\w-]+)", url) or re.search(r"youtube\.com/(@[\w.-]+|channel/[\w-]+)", url)
    return re.sub(r"\W", "", m.group(1) if m else "videos")


def make_run_id(s: dict, when: datetime | None = None) -> str:
    """YYYY-MM-DD_HHMM_<playlist id or archive.org item>[_<start>-<end>] (or RUN_ID / RESLICE_RUN when set)."""
    if s["ACTION"] == "reslice":
        return str(s["RESLICE_RUN"])
    if s["RUN_ID"]:
        return str(s["RUN_ID"])
    stamp = (when or datetime.now(timezone.utc)).strftime("%Y-%m-%d_%H%M")
    return (stamp + "_" + source_label(s["SOURCE_URL"])
            + (f"_{s['START'] or 1}-{s['END'] or 'end'}" if s["START"] or s["END"] else ""))


def resolve(s: dict, ds: dict, run: dict | None = None) -> tuple[str, dict]:
    """The mode and lecture settings of this run: the settings cell first, then the run being resliced, then the
    dataset's own defaults (a format-1 dataset: fatwa, 20/3/20)."""
    base = {**LECTURE_DEFAULTS, **(ds.get("lecture") or {}), **((run or {}).get("lecture") or {})}
    mode = s["MODE"] or (run or {}).get("mode") or ds.get("mode") or "fatwa"
    lec = {"threshold_min": s["THRESHOLD_MIN"] or base["threshold_min"],
           "slice_min": s["SLICE_MIN"] or base["slice_min"],
           "overlap_s": s["OVERLAP_S"] if s["OVERLAP_S"] is not None and s["OVERLAP_S"] >= 0 else base["overlap_s"]}
    return mode, lec


def q(x) -> str:
    return shlex.quote(str(x))


def is_archive(url: str) -> bool:
    return bool(re.search(r"^https?://([\w-]+\.)*archive\.org/", str(url or "").strip()))


def lecture_flags(mode: str, lec: dict) -> str:
    return (f"--mode {mode} --threshold-min {lec['threshold_min']:g} --slice-min {lec['slice_min']:g} "
            f"--overlap-s {lec['overlap_s']:g}")


# ---- the pipeline ------------------------------------------------------------------------------------------------
class Pipeline:
    def __init__(self, s: dict, *, working: Path = Path("/kaggle/working"), src: Path = Path("/tmp/src"),
                 input_root: str = "/kaggle/input", python: str = sys.executable, device: str | None = None,
                 daleel: Path | None = None, sh=None):
        self.s = s
        self.t0 = time.time()
        self.working, self.src, self.input_root, self.py = Path(working), Path(src), input_root, python
        self.tadqeeq, self.daleel = _SRC_DIR, Path(daleel) if daleel else self.src / "daleel"
        self.device = device or ("cuda" if shutil.which("nvidia-smi") else "cpu")
        self.work = self.working / ("farm" if s["ACTION"] == "farm" else "reslice")
        self.daleel_out = self.working / "daleel"
        self.sh = sh or self._sh
        self.minutes: dict[str, float] = {}
        self.ds: dict = {}
        self.run_id = make_run_id(s)
        self.live_last: dict = {}

    @staticmethod
    def _sh(cmd: str, **kw) -> None:
        print("$", cmd, flush=True)
        subprocess.run(cmd, shell=True, check=True, **kw)

    def hub(self, args: str) -> None:
        # Kaggle's own Python has huggingface_hub: the dataset is read before the 5-8 min setup
        self.sh(f"{self.py} {q(KAGGLE_DIR / 'dataset_hub.py')} {args}")

    def live(self, stage: str, **extra) -> None:
        """A notebook-level snapshot in live/<run>.json (the farm writes its own while it runs). Best effort."""
        if not self.s["LIVE"] or not self.ds.get("repo"):
            return
        snap = {**self.live_last, "run_id": self.run_id, "t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "elapsed_min": round((time.time() - self.t0) / 60, 1), "stage": stage, "action": self.s["ACTION"], **extra}
        for k in ("total", "done", "downloaded", "download_failed", "bot_checks", "waiting_audio", "waiting_words",
                  "rate_h", "eta_h"):
            snap.setdefault(k, 0 if k != "eta_h" else None)
        snap.setdefault("blocked", False)
        snap.setdefault("finished", False)
        self.live_last = snap
        try:
            _load("dataset_hub").push_live(self.ds["repo"], self.run_id, snap)
        except Exception as e:
            print(f"(live snapshot not uploaded: {type(e).__name__})")

    # ---- shared steps
    def token(self) -> None:
        tok, where = hf_token(self.input_root)
        if not tok:
            raise SystemExit("No Hugging Face token: add a WRITE token as the Kaggle secret HF_TOKEN (Add-ons → "
                             "Secrets), or attach a private Kaggle dataset holding hf_token.txt; then run again.")
        os.environ["HF_TOKEN"] = tok
        print("Hugging Face token: from", where)

    def prepare(self) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        s = self.s
        extra = f" --mode {s['MODE']}" if s["MODE"] else ""
        if s["THRESHOLD_MIN"]:
            extra += f" --threshold-min {s['THRESHOLD_MIN']:g}"
        if s["SLICE_MIN"]:
            extra += f" --slice-min {s['SLICE_MIN']:g}"
        if s["OVERLAP_S"] is not None and s["OVERLAP_S"] >= 0:
            extra += f" --overlap-s {s['OVERLAP_S']:g}"
        self.hub(f"prepare --dataset {q(s['DATASET'])} --scholar {q(s['SCHOLAR'])} --skip-out {q(self.work / 'skip_ids.txt')} "
                 f"--skip-keys-out {q(self.work / 'skip_keys.txt')} --json-out {q(self.work / 'dataset.json')}{extra}")
        self.ds = json.loads((self.work / "dataset.json").read_text())
        print(f"dataset {self.ds['repo']}: " + ("new" if self.ds["new"] else
              f"{self.ds['done']} videos already, in {self.ds['runs']} run(s)") +
              f"; scholar in Daleel: {self.ds['scholar']}; its mode: {self.ds.get('mode', 'fatwa')}")

    def slice(self, mode: str, lec: dict) -> Path:
        """fatwas.jsonl → the rows Daleel embeds. Fatwa mode: fatwas.jsonl itself (minus videos over the threshold);
        lecture / auto: passages.jsonl, which is also published."""
        src = self.work / "fatwas.jsonl"
        out = self.work / ("passages.jsonl" if mode != "fatwa" else "daleel_rows.jsonl")
        self.sh(f"{self.py} {q(KAGGLE_DIR / 'slice_lectures.py')} --input {q(src)} --output {q(out)} "
                f"{lecture_flags(mode, lec)}")
        if mode == "fatwa":
            (self.work / "passages.jsonl").unlink(missing_ok=True)
        return out

    def embed(self, rows: Path, n: int) -> dict:
        """Daleel's embeddings of the rows (same schema and embedder as its main corpus)."""
        t = time.time()
        self.daleel_out.mkdir(parents=True, exist_ok=True)
        self.sh(f"cd {q(self.daleel)} && {self.py} scripts/build_extra_dataset.py --input {q(rows)} --name {q(self.run_id)} "
                f"--source {q(self.ds['scholar'])} --data-dir {q(self.daleel_out)} --device {self.device} --batch-size {8 if self.device == 'cuda' else 1} "
                f"> {q(self.daleel_out / 'build.json')}")
        m = json.loads((self.daleel_out / "build.json").read_text())
        print({k: m.get(k) for k in ("n_rows", "n_passages", "n_truncated", "encode_s", "n_mismatch", "title_answer_sim")})
        self.minutes["daleel"] = round((time.time() - t) / 60, 1)
        return m

    def setup_daleel(self) -> None:
        if not self.daleel.exists():
            self.sh(f"git clone -q --depth 1 -b {q(self.s['DALEEL_BRANCH'])} "
                    f"https://github.com/AbderrahimZineddineEsi/daleel.git {q(self.daleel)}")
        self.pip_daleel()

    def pip_daleel(self) -> None:
        self.sh(f'{self.py} -m pip install -q "sentence-transformers>=5.1" "transformers>=4.55,<5"')

    # ---- ACTION = "farm"
    def setup(self) -> None:
        """Node 22, ffmpeg, uv, Daleel, Tadqeeq's venv, the corpus, the models (about 5-8 minutes)."""
        t = time.time()
        sh, src = self.sh, self.src
        src.mkdir(parents=True, exist_ok=True)
        if not shutil.which("ffmpeg"):
            sh("apt-get -qq update && apt-get -qq install -y ffmpeg > /dev/null")
        node_dir = src / "node"
        if not (node_dir / "bin/node").exists():
            name = subprocess.run("curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt | "
                                  "grep -o 'node-v22[^ ]*-linux-x64.tar.xz'", shell=True, capture_output=True,
                                  text=True).stdout.split()[0]
            sh(f"curl -fsSL https://nodejs.org/dist/latest-v22.x/{name} | tar -xJ -C {src} && mv {src}/{name[:-7]} {node_dir}")
        self.node = str(node_dir / "bin/node")
        os.environ["PATH"] = f"{node_dir}/bin:" + os.environ["PATH"]
        sh(f"{self.node} --version")
        sh(f"{self.py} -m pip install -q uv")
        if not self.daleel.exists():
            sh(f"git clone -q --depth 1 -b {q(self.s['DALEEL_BRANCH'])} "
               f"https://github.com/AbderrahimZineddineEsi/daleel.git {q(self.daleel)}")
        sh(f"cd {q(self.tadqeeq)} && bash scripts/fetch_corpus.sh data/corpus.json")
        sh(f"cd {q(self.tadqeeq / 'server')} && uv sync --quiet --extra local-asr --extra laya")
        vpy = self.tadqeeq / "server/.venv/bin/python"
        sh(f"uv pip install --quiet --python {vpy} -U yt-dlp")     # YouTube changes often: always the newest yt-dlp
        # the models once, before the parallel workers start (they would race for the same files)
        sh(f"{vpy} -c \"from faster_whisper import download_model; download_model('large-v3-turbo')\"")
        sh(f"{vpy} -c \"from huggingface_hub import snapshot_download; snapshot_download('ZenoAbderrahim/laya-wahy-r6-v3_mixed')\"")
        self.minutes["setup"] = round((time.time() - t) / 60, 1)
        print(f"setup done in {self.minutes['setup']} min")

    def gpus(self) -> None:
        out = subprocess.run("nvidia-smi --query-gpu=index,name --format=csv,noheader", shell=True,
                             capture_output=True, text=True).stdout.strip().splitlines()
        print("GPUs:", out)
        if not out:
            raise SystemExit("No GPU: set Settings → Accelerator → GPU T4 x2")
        self.gpu_list = out
        self.gpu_ids = ",".join(g.split(",")[0].strip() for g in out)
        # CTranslate2 runs float16 fast on T4 (sm75); older cards (P100) are safer in float32
        self.asr_compute = "float16" if all(any(x in g for x in ("T4", "A100", "L4")) for g in out) else "float32"

    def farm_args(self, mode: str, lec: dict, cookies: str) -> str:
        s = self.s
        budget = s["BUDGET_H"] - (time.time() - self.t0) / 3600
        min_min = float(s.get("MIN_MINUTES") or 0)
        max_caps = [x for x in (lec["threshold_min"] if mode == "fatwa" else 0, float(s.get("MAX_MINUTES") or 0)) if x > 0]
        max_min = min(max_caps) if max_caps else 0
        strip = _load("fatwa_farm").compile_title_strip(s.get("TITLE_STRIP_PHRASES"), s.get("TITLE_STRIP") or "") \
            if s.get("TITLE_STRIP_PHRASES") else (s.get("TITLE_STRIP") or "")
        args = (f"--work {q(self.work)} --source-url {q(s['SOURCE_URL'])} --start {s['START']} --end {s['END']} "
                f"--skip-ids {q(self.work / 'skip_ids.txt')} --skip-keys {q(self.work / 'skip_keys.txt')} "
                f"--title-strip {q(strip)} "
                + (f"--min-minutes {min_min:g} " if min_min > 0 else "")
                + f"--max-minutes {max_min:g} "
                f"--gpus {self.gpu_ids} --asr-per-gpu {s['ASR_PER_GPU']} --asr-compute {self.asr_compute} "
                f"--download-workers {s['DOWNLOAD_WORKERS']} --consumers-per-server {s['CONSUMERS_PER_SERVER']} "
                f"--budget-h {budget:.2f} --node {q(self.node)} --limit {s['LIMIT']}")
        if cookies:
            args += f" --cookies {q(cookies)}"
        if s["INCLUDE_VIDEO"]:
            args += " --include-video"
        if s["GROUPS"]:
            args += f" --groups {q(json.dumps(list(s['GROUPS']), ensure_ascii=False))}"
        if s["LIVE"] and self.ds.get("repo"):
            args += f" --live-repo {q(self.ds['repo'])} --live-run {q(self.run_id)} --live-every {s['LIVE_EVERY_S']:g}"
        return args

    def farm(self) -> None:
        s = self.s
        self.gpus()
        self.prepare()
        mode, lec = resolve(s, self.ds)
        cookies = "" if is_archive(s["SOURCE_URL"]) else \
            next(iter(sorted(glob.glob(f"{self.input_root}/**/cookies*.txt", recursive=True))), "")
        print(f"run: {self.run_id} | mode: {mode} {lec} | ASR compute: {self.asr_compute} | cookies: {cookies or 'none'}")
        self.live("setup")
        self.setup()
        t = time.time()
        self.sh(f"cd {q(self.tadqeeq)} && {self.py} youtube_fatwas/kaggle/fatwa_farm.py {self.farm_args(mode, lec, cookies)}")
        self.minutes["farm"] = round((time.time() - t) / 60, 1)
        if (self.work / "live.json").exists():
            self.live_last = json.loads((self.work / "live.json").read_text())
        n_done = len((self.work / "done_ids.txt").read_text().split()) if (self.work / "done_ids.txt").exists() else 0
        build = None
        if n_done:
            self.live("slicing", finished=True)
            rows = self.slice(mode, lec)
            self.live("embedding", finished=True)
            self.pip_daleel()
            build = self.embed(rows, n_done)
        s_path = self.work / "summary.json"
        summ = json.loads(s_path.read_text()) if s_path.exists() else {}
        summ["notebook_minutes"] = {**self.minutes, "total": round((time.time() - self.t0) / 60, 1)}
        summ["gpus"] = self.gpu_list
        summ["run_id"], summ["dataset"], summ["mode"], summ["lecture"] = self.run_id, self.ds["repo"], mode, lec
        if build:
            summ["daleel_rows"] = build.get("n_rows")
        s_path.write_text(json.dumps(summ, ensure_ascii=False, indent=1))
        print(json.dumps({k: v for k, v in summ.items() if k != "settings"}, ensure_ascii=False, indent=1))
        if n_done:
            self.live("publishing", finished=True)
            self.hub(f"publish --dataset {q(s['DATASET'])} --run-id {q(self.run_id)} --farm {q(self.work)} "
                     f"--daleel {q(self.daleel_out / 'extra' / self.run_id)} --build-json {q(self.daleel_out / 'build.json')} "
                     f"--scholar {q(self.ds['scholar'])} --playlist {q(s['SOURCE_URL'])} --start {s['START']} "
                     f"--end {s['END']} {lecture_flags(mode, lec)}")
            self.live("published", finished=True, notebook_done=True)
        else:
            print("nothing new was finished: nothing to upload")
            self.live("nothing new", finished=True, notebook_done=True)
        if summ.get("youtube_blocked"):
            print(f"\nYouTube stopped this machine. {summ.get('left_for_next_run')} videos are left: "
                  "run the notebook again as it is.")

    # ---- ACTION = "reslice"
    def reslice(self) -> None:
        s = self.s
        self.prepare()
        if self.run_id not in self.ds.get("run_ids", [self.run_id]):
            raise SystemExit(f"{self.ds['repo']} has no run {self.run_id}; its runs: {self.ds.get('run_ids')}")
        self.hub(f"fetch --dataset {q(s['DATASET'])} --run-id {q(self.run_id)} --out {q(self.work)} "
                 f"--json-out {q(self.work / 'run.json')}")
        info = json.loads((self.work / "run.json").read_text())
        mode, lec = resolve(s, self.ds, info["run"])
        print(f"reslice {self.run_id}: mode {mode} {lec} (was {info['run'].get('mode', 'fatwa')} "
              f"{info['run'].get('lecture') or LECTURE_DEFAULTS})")
        self.live("reslice: setup", finished=True)
        self.setup_daleel()
        n = sum(1 for x in (self.work / "fatwas.jsonl").read_text(encoding="utf-8").splitlines() if x.strip())
        rows = self.slice(mode, lec)
        self.live("reslice: embedding", finished=True)
        self.embed(rows, n)
        self.live("reslice: publishing", finished=True)
        self.hub(f"publish --reslice --dataset {q(s['DATASET'])} --run-id {q(self.run_id)} --farm {q(self.work)} "
                 f"--daleel {q(self.daleel_out / 'extra' / self.run_id)} --build-json {q(self.daleel_out / 'build.json')} "
                 f"{lecture_flags(mode, lec)}")
        self.live("resliced", finished=True, notebook_done=True)

    def run(self) -> None:
        self.token()
        (self.farm if self.s["ACTION"] == "farm" else self.reslice)()
        print(f"\nall done in {(time.time() - self.t0) / 60:.1f} min")


def selftest() -> None:
    """The pure parts, without Kaggle or the network."""
    s = settings_from({"SOURCE_URL": "https://www.youtube.com/playlist?list=PLabc-1", "START": 5, "END": 0})
    assert s["ACTION"] == "farm" and s["MODE"] == "" and s["LIVE"] is True
    assert make_run_id(s, datetime(2026, 12, 1, 9, 5, tzinfo=timezone.utc)) == "2026-12-01_0905_PLabc1_5-end"
    assert source_label("https://archive.org/details/fawzan-durus-cut") == "fawzan-durus-cut"
    assert settings_from({"PLAYLIST_URL": "https://archive.org/details/x"})["SOURCE_URL"] == "https://archive.org/details/x"
    assert resolve(s, {}) == ("fatwa", {"threshold_min": 20, "slice_min": 3, "overlap_s": 20})
    assert resolve({**s, "MODE": "auto", "SLICE_MIN": 4, "OVERLAP_S": 0}, {"mode": "fatwa"}) == \
        ("auto", {"threshold_min": 20, "slice_min": 4, "overlap_s": 0})
    for bad in ({"ACTION": "x"}, {"MODE": "talk"}, {"DATASET": "a b"}, {"ACTION": "reslice"}):
        try:
            settings_from(bad)
        except SystemExit:
            continue
        raise AssertionError(bad)
    print("selftest ok")


if globals().get("RUNNER"):          # exec'd by the notebook's runner cell
    Pipeline(settings_from(globals())).run()
elif __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        selftest()
    else:
        print(__doc__)
