"""Daleel from the platform: which datasets it will load, syncing them, and a test search.

Daleel (`config.get("daleel_repo")`, its own `.venv`) loads its main corpus plus every folder with clean.csv +
embeddings.pt under `data/extra/` (by hand) and `data/extra/hf/<owner>__<name>/` (HF datasets tagged
`daleel-fatwas`, downloaded by `app.sync_hf_extra_datasets`). Folders load in sorted path order and a link already
loaded is skipped, so `datasets()` reports how many rows of each folder Daleel will really add.

Heavy work runs in Daleel's venv under a capped systemd scope (`systemd-run --user --scope -p MemoryMax=4G
-p MemorySwapMax=0`). A scope inherits this process's environment, so the HF token (when set) reaches Daleel through
the environment, never through a command line. `search()` starts one long-lived worker (daleel_worker.py: corpus +
Qwen3 embedder, ~3 GB RAM on CPU) on first use; `stop_search()` ends it. One heavy job at a time: don't run it next to
a Tadqeeq server or another model.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pandas as pd
import requests

from . import config, hub

WORKER = Path(__file__).with_name("daleel_worker.py")
MIN_FREE_GB = 4.0


def daleel_dir() -> Path:
    return Path(config.get("daleel_repo"))


def extra_dir() -> Path:
    return daleel_dir() / "data" / "extra"


def _env() -> dict:
    env = dict(os.environ)
    tok = config.hf_token()
    if tok:
        env["HF_TOKEN"] = tok
    env["PYTHONUNBUFFERED"] = "1"
    return env


def free_gb() -> float:
    """MemAvailable from /proc/meminfo, in GB."""
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def _scope(unit: str) -> list[str]:
    mem = config.get("daleel_memory_max")
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}",
            "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0"]


# ---- what Daleel loads -------------------------------------------------------------------------------------------
def datasets(include_hub: bool = True) -> pd.DataFrame:
    """One row per folder Daleel will load from data/extra/ (in Daleel's order), plus tagged HF datasets that are
    not synced yet. Columns: folder, origin (local|hf), repo, run, rows, new_rows (after Daleel's link
    de-duplication), source, embeddings, excluded (links hidden by the dataset's exclusions.json)."""
    root = extra_dir()
    rows, seen = [], set()
    folders = sorted({p.parent for p in root.rglob("clean.csv") if ".cache" not in p.parts}) if root.is_dir() else []
    repos_local = set()
    excl_cache: dict[str, set] = {}
    for folder in folders:
        rel = folder.relative_to(root).as_posix()
        parts = rel.split("/")
        repo = parts[1].replace("__", "/", 1) if parts[0] == "hf" and len(parts) > 1 else None
        run = parts[3] if repo and len(parts) > 3 and parts[2] == "runs" else None
        if repo:
            repos_local.add(repo)
        df = pd.read_csv(folder / "clean.csv", usecols=lambda c: c in ("links", "source"))
        links = df["links"].fillna("").astype(str) if "links" in df else pd.Series([""] * len(df))
        new = (~links.isin(seen) & ~links.duplicated()) | (links == "")
        seen |= set(links[new & (links != "")])
        excluded = 0
        if repo:
            if repo not in excl_cache:
                p = hub.local_dir(repo) / "exclusions.json"
                ex = Path(folder.parents[2] / "exclusions.json")
                src = ex if ex.exists() else p
                excl_cache[repo] = set(json.loads(src.read_text()).get("links", {})) if src.exists() else set()
            excluded = int(links.isin(excl_cache[repo]).sum())
        rows.append({"folder": rel, "origin": "hf" if repo else "local", "repo": repo, "run": run, "rows": len(df),
                     "new_rows": int(new.sum()), "source": df["source"].iloc[0] if "source" in df and len(df) else "",
                     "embeddings": (folder / "embeddings.pt").exists(), "excluded": excluded})
    if include_hub:
        try:
            for repo in hub.list_datasets()["repo"]:
                if repo not in repos_local:
                    rows.append({"folder": "(not synced)", "origin": "hf", "repo": repo, "run": None, "rows": 0,
                                 "new_rows": 0, "source": "", "embeddings": False, "excluded": 0})
        except Exception:
            pass
    return pd.DataFrame(rows, columns=["folder", "origin", "repo", "run", "rows", "new_rows", "source", "embeddings", "excluded"])


def app_status() -> dict:
    """Is the Daleel web app answering at daleel_url?"""
    url = config.get("daleel_url")
    try:
        r = requests.get(url, timeout=3)
        return {"url": url, "up": r.status_code < 500, "code": r.status_code}
    except requests.RequestException as e:
        return {"url": url, "up": False, "error": type(e).__name__}


def sync(timeout: int = 1800) -> dict:
    """Run Daleel's own `sync_hf_extra_datasets(data/)` in its venv under a capped scope. Returns {ok, output}."""
    code = ("import sys; sys.path.insert(0, '.'); from pathlib import Path; import app; "
            "app.sync_hf_extra_datasets(Path('data'))")
    unit = f"tadqeeq-daleel-sync-{int(time.time())}"
    cmd = _scope(unit) + [str(config.daleel_python()), "-c", code]
    p = subprocess.run(cmd, cwd=daleel_dir(), env=_env(), capture_output=True, text=True, timeout=timeout)
    lines = [x for x in (p.stdout + "\n" + p.stderr).splitlines() if x.strip()]
    keep = [x for x in lines if x.startswith(("Synced", "Notice", "Error", "Traceback")) or "Error" in x]
    return {"ok": p.returncode == 0, "output": "\n".join(keep or lines[-20:])[-4000:]}


# ---- search worker -----------------------------------------------------------------------------------------------
class SearchWorker:
    """A long-lived daleel_worker.py process (JSON lines over stdin/stdout) in Daleel's venv, capped by systemd."""

    def __init__(self, device: str | None = None):
        self.device = device or config.get("embedder_device")
        self.proc: subprocess.Popen | None = None
        self.info: dict = {}
        self.lock = threading.Lock()
        self.n = 0
        self.unit = ""
        self.log = config.cache_dir("logs") / "daleel_worker.log"

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, timeout: int = 900) -> dict:
        if self.running():
            return self.info
        if free_gb() < MIN_FREE_GB:
            raise RuntimeError(f"only {free_gb():.1f} GB of RAM free; the search worker needs about 3 GB "
                               f"(close a Tadqeeq server or another model first)")
        self.unit = f"tadqeeq-daleel-search-{int(time.time())}"
        cmd = _scope(self.unit) + [str(config.daleel_python()), str(WORKER), "--daleel", str(daleel_dir()),
                                    "--device", self.device]
        self.proc = subprocess.Popen(cmd, cwd=daleel_dir(), env=_env(), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self.log.open("w"), text=True, bufsize=1)
        t0 = time.time()
        line = self._readline(timeout)
        if not line:
            self.stop()
            raise RuntimeError(f"the search worker did not start in {timeout} s (log: {self.log})")
        info = json.loads(line)
        if not info.get("ready"):
            self.stop()
            raise RuntimeError(f"the search worker failed: {info.get('error')} (log: {self.log})")
        info["start_s"] = round(time.time() - t0, 1)
        self.info = info
        return info

    def _readline(self, timeout: float) -> str:
        out: list[str] = []
        t = threading.Thread(target=lambda: out.append(self.proc.stdout.readline()), daemon=True)
        t.start()
        t.join(timeout)
        return out[0] if out else ""

    def ask(self, req: dict, timeout: float = 120) -> dict:
        with self.lock:
            if not self.running():
                self.start()
            self.n += 1
            req = {**req, "id": self.n}
            self.proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            line = self._readline(timeout)
            if not line:
                raise RuntimeError("the search worker did not answer")
            return json.loads(line)

    def stop(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            if p.poll() is None:
                p.stdin.write('{"cmd": "quit"}\n')
                p.stdin.flush()
                p.wait(timeout=15)
        except Exception:
            pass
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        if self.unit:
            subprocess.run(["systemctl", "--user", "stop", f"{self.unit}.scope"], capture_output=True)


_worker: SearchWorker | None = None


def worker(device: str | None = None) -> SearchWorker:
    global _worker
    if _worker is None or (device and _worker.device != device):
        if _worker is not None:
            _worker.stop()
        _worker = SearchWorker(device)
    return _worker


def search(question: str, repo: str | None = None, k: int = 10, source: str | None = None,
           device: str | None = None) -> pd.DataFrame:
    """Top-k of Daleel's first stage (embedding similarity) for `question`, within one dataset (`repo`: its
    synced rows) and/or one `source`, or over everything. Starts the worker on first use (~1-2 min on CPU).
    Columns: rank, score, source, title, link, answer."""
    if repo and not source:
        try:
            source = hub.dataset_meta(repo).get("scholar") or None
        except Exception:
            source = None
    r = worker(device).ask({"cmd": "search", "q": question, "k": int(k), "repo": repo, "source": source})
    if r.get("error"):
        raise RuntimeError(r["error"])
    return pd.DataFrame(r["results"], columns=["rank", "score", "source", "title", "link", "answer"])


def worker_status() -> dict:
    w = _worker
    return {"running": bool(w and w.running()), "device": w.device if w else config.get("embedder_device"),
            "info": {k: v for k, v in (w.info if w else {}).items() if k != "sources"},
            "sources": (w.info if w else {}).get("sources", {})}


def stop_search() -> None:
    if _worker is not None:
        _worker.stop()
