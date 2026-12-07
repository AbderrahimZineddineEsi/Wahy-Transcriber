"""Run the YouTube-fatwa pipeline over a whole playlist with every stage working in parallel.

    downloads (threads) ──► audio/ ──► Whisper workers (one process per GPU) ──► words/
    words/ ──► consumers ──► Tadqeeq servers (one per GPU): import .srt → detect → Laya on every finding → export
           ──► fatwas.jsonl (+ timings.jsonl, gpu.csv, progress.log, summary.json)

Folders are the queues, so a crash or a time-out loses at most the items in flight, and a re-run resumes: a video
already in fatwas.jsonl, or listed in --skip-ids (the dataset's earlier runs, see dataset_hub.py), is never redone.
Any playlist or channel URL works, and archive.org items, collections and searches (sources.py; --source picks
by the URL); --start/--end pick a slice (1-based positions, inclusive). --max-minutes skips longer videos (fatwa
mode); 0 keeps every video (lecture/auto runs: slice_lectures.py cuts long ones afterwards). A video is skipped when
its id (--skip-ids) or its title key (--skip-keys, sources.title_key: the same fatwa from another source) is done.
When YouTube starts answering "confirm you're not a bot", the farm pauses once, then stops downloading and finishes
what it has: the videos it could not fetch are not marked done, so the next run picks them up. archive.org has no
bot check: plain HTTP downloads (retries, resume, --archive-workers in parallel); --groups keeps only some ZIPs /
folders, --include-video lets video files in where a recording has no audio copy. Stdlib + requests only (runs in
Kaggle's Python); the servers and Whisper run in Tadqeeq's own venv. With --live-repo, a progress snapshot goes to
live/<run_id>.json in that HF dataset every --live-every seconds (best effort, huggingface_hub).

    python youtube_fatwas/kaggle/fatwa_farm.py --work /kaggle/working/farm --gpus 0,1 \
        --source-url https://www.youtube.com/playlist?list=PLLDw9qEkVzfY --start 1 --end 200
    python youtube_fatwas/kaggle/fatwa_farm.py --work W --gpus 0 --source-url https://archive.org/details/fawzan-durus-cut
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "server"
VPY = SERVER / ".venv" / "bin" / "python"
LAYA_CHECKPOINT = "ZenoAbderrahim/laya-wahy-r6-v3_mixed"
HADITH_SOURCE = "open_hadith_data"

_spec = importlib.util.spec_from_file_location("run_tadqeeq", REPO / "youtube_fatwas/scripts/run_tadqeeq.py")
_rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_rt)
_fawzan_title = _rt.clean_title        # the cleaning used for the first 500 (Fawzan's channel)
_sspec = importlib.util.spec_from_file_location("sources", Path(__file__).with_name("sources.py"))
SRC = sys.modules.get("sources") or importlib.util.module_from_spec(_sspec)
if "sources" not in sys.modules:
    _sspec.loader.exec_module(SRC)
    sys.modules["sources"] = SRC
BOT_CHECK = ("confirm you’re not a bot", "confirm you're not a bot", "Sign in to confirm")
_HONORIFIC = r"(?:الشيخ|للشيخ|لشيخ|العلامة|فضيلة|سماحة|معالي|المحدث|الإمام|رحمه\s+الله|حفظه\s+الله)"


def compile_title_strip(phrases: list[str] | str | None = None, regex: str = "") -> str:
    """Turn plain phrases (list or newline-separated) plus an optional regex into one regex for `clean_title`.
    Adjacent separators (`-`, `|`, `–`, `—`, `_`, `:`) around a phrase are stripped too; ASCII phrases match
    case-insensitively. Raises re.error if `regex` is invalid."""
    if isinstance(phrases, str):
        items = [line.strip() for line in phrases.splitlines() if line.strip()]
    else:
        items = [str(p).strip() for p in (phrases or []) if str(p).strip()]
    phrase_pat = ""
    if items:
        uniq = sorted(set(items), key=len, reverse=True)
        parts = []
        for p in uniq:
            esc_p = r"\s+".join(re.escape(tok) for tok in p.split())
            if re.search(r"[A-Za-z]", p):
                esc_p = f"(?i:{esc_p})"
            parts.append(esc_p)
        phrase_pat = r"(?:\s*[-|–—_:]+\s*)?(?:" + "|".join(parts) + r")(?:\s*[-|–—_:]+\s*)?"
    regex = (regex or "").strip()
    if regex:
        re.compile(regex)
    if phrase_pat and regex:
        return f"(?:{phrase_pat})|(?:{regex})"
    return phrase_pat or regex


def clean_title(raw: str | None, extra: str = "", phrases: list[str] | str | None = None) -> str:
    """Video title -> fatwa title. Drops a leading episode number ('[254 /641]', '[30]', '[80 84]'), a trailing ' - الشيخ …'
    or ' | العلامة …' credit, Fawzan's own credit (also cut short: '… صالح الفوز'), and the optional --title-strip regex
    and/or plain phrases."""
    t = _fawzan_title(raw or "")
    t = re.sub(r"^\s*\[\s*\d+\s*(?:[/-]?\s*\d+\s*)?\]\s*[-–:.]?\s*", "", t)   # also archive.org's "[80 84]"
    t = re.sub(rf"\s*[-|–—]\s*[^-|–—]*{_HONORIFIC}[^-|–—]*$", "", t)
    t = re.sub(r"\s*[-|–—]?\s*(?:الشيخ\s+)?صالح\s+(?:ال)?ف(?:و(?:ز(?:ا)?)?)?$", "", t)   # Fawzan's credit cut short (archive.org)
    pat = compile_title_strip(phrases, extra) if phrases else extra
    if pat:
        t = re.sub(pat, " ", t)
        t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" -|–—:_.") or (raw or "").strip()


SRC._clean = clean_title                 # sources.title_key cleans titles the same way


def load_dataset_hub():
    """dataset_hub.py (huggingface_hub), loaded only when a live snapshot is uploaded."""
    if "dataset_hub" not in sys.modules:
        spec = importlib.util.spec_from_file_location("dataset_hub", Path(__file__).with_name("dataset_hub.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["dataset_hub"] = mod
    return sys.modules["dataset_hub"]


def now() -> float:
    return time.time()


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


class Farm:
    def __init__(self, a: argparse.Namespace):
        self.a = a
        self.source = a.source or SRC.kind(a.playlist)
        self.w = Path(a.work)
        for d in ("audio", "audio_tmp", "words", "logs"):
            (self.w / d).mkdir(parents=True, exist_ok=True)
        self.t0 = now()
        self.lock = threading.Lock()
        self.stop_downloads = threading.Event()
        self.abort = threading.Event()
        self.counts: Counter = Counter()
        self.bot_streak = 0              # consecutive "confirm you're not a bot" answers
        self.bot_pauses = 0
        self.paused_until = 0.0
        self.left_for_next_run = 0       # videos not downloaded (YouTube block or time budget): a later run does them
        self.blocked = False
        self.total = 0
        self.stage = "starting"
        self.live_sent_final = False
        self.live_busy = threading.Lock()
        self.procs: list[subprocess.Popen] = []
        self.servers: list[str] = []
        self.timings = (self.w / "timings.jsonl").open("a", encoding="utf-8")
        self.out = (self.w / "fatwas.jsonl").open("a", encoding="utf-8")
        self.log = (self.w / "progress.log").open("a", encoding="utf-8")

    # ---- small helpers ------------------------------------------------------------------------------------------
    def say(self, msg: str) -> None:
        line = f"[{stamp()} +{(now() - self.t0) / 60:5.1f}m] {msg}"
        print(line, flush=True)
        self.log.write(line + "\n")
        self.log.flush()

    def timing(self, **row) -> None:
        with self.lock:
            self.timings.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.timings.flush()

    def spawn(self, argv: list[str], log: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.Popen:
        p = subprocess.Popen(argv, stdout=(self.w / "logs" / log).open("a"), stderr=subprocess.STDOUT,
                             env={**os.environ, **(env or {})}, cwd=cwd, start_new_session=True)
        self.procs.append(p)
        return p

    # ---- the playlist -------------------------------------------------------------------------------------------
    def fetch_list(self) -> dict:
        """The playlist (yt-dlp) or the archive.org listing (sources.list_archive), saved once as playlist.json."""
        if self.source == "archive":
            self.say("listing archive.org (file lists, ZIP directories, one bitrate sample per group)")
            d = SRC.list_archive(self.a.playlist, include_video=self.a.include_video, progress=self.say)
            for e in d["entries"]:
                e["source"] = "archive"
            return {"source": "archive", "url": self.a.playlist, **d}
        self.say("fetching the playlist")
        raw = subprocess.run([str(VPY), "-m", "yt_dlp", "--flat-playlist", "-J", *self.cookie_args(),
                              self.a.playlist], capture_output=True, text=True, timeout=600).stdout
        d = json.loads(raw)
        return {"source": "youtube", "url": self.a.playlist, "id": d.get("id"), "title": d.get("title"), "entries": [
            {"id": e["id"], "title": e.get("title"), "duration": e.get("duration")} for e in d["entries"]]}

    def videos(self) -> list[dict]:
        pl = self.w / "playlist.json"
        if not pl.exists():
            pl.write_text(json.dumps(self.fetch_list(), ensure_ascii=False))
        listing = json.loads(pl.read_text())
        entries = listing["entries"]
        if listing.get("source") == "archive":
            for k, v in (listing.get("skipped") or {}).items():
                if v:
                    self.say(f"archive.org: skipped {v} {k.replace('_', ' ')}")
            groups = json.loads(self.a.groups) if self.a.groups.strip().startswith("[") else \
                [g for g in self.a.groups.split("|") if g.strip()]
            if groups:
                entries = SRC.keep_groups(entries, groups)
                self.say(f"groups {groups}: {len(entries)} of {len(listing['entries'])} files")
        # a title shared by several entries of this list ("[1] شرح كتاب التوحيد", "[2] شرح كتاب التوحيد") says
        # nothing about which one is done: those are matched by id only
        key_of = {e["id"]: SRC.title_key(clean_title(e.get("title"), self.a.title_strip)) for e in entries}
        shared = {k for k, n in Counter(key_of.values()).items() if n > 1}
        n_all = len(entries)
        start = max(1, self.a.start or 1)
        end = min(n_all, self.a.end or n_all)
        entries = entries[start - 1:end]                     # positions in the playlist, 1-based, inclusive
        skip = set()
        if self.a.skip_ids and Path(self.a.skip_ids).exists():
            skip |= {x.strip() for x in Path(self.a.skip_ids).read_text().split() if x.strip()}
        keys = SRC.KeySet()
        if self.a.skip_keys and Path(self.a.skip_keys).exists():
            for k in Path(self.a.skip_keys).read_text(encoding="utf-8").split():
                keys.add(k)
        done = set()
        for line in (self.w / "fatwas.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done.add(row["video_id"])
                keys.add(SRC.title_key(row.get("title")))
        only = set(self.a.only_ids.split(",")) if self.a.only_ids else None
        min_min = getattr(self.a, "min_minutes", 0) or 0
        too_short = {e["id"] for e in entries if min_min and (e.get("duration") or 0) < 60 * min_min}
        too_long = {e["id"] for e in entries if self.a.max_minutes and (e.get("duration") or 0) > 60 * self.a.max_minutes}
        vids, by_key = [], 0
        for e in entries:
            if not e.get("title") or e["id"] in done or e["id"] in too_short or e["id"] in too_long:
                continue
            if only is not None:
                if e["id"] not in only:
                    continue
            elif e["id"] in skip:
                continue
            title = clean_title(e.get("title"), self.a.title_strip)
            if only is None and key_of[e["id"]] not in shared and key_of[e["id"]] in keys:
                by_key += 1
                continue
            v = {"id": e["id"], "title": title, "raw_title": e.get("title"), "duration": e.get("duration"),
                 "source": self.source}
            if self.source == "archive":
                v.update({k: e.get(k) for k in ("item", "path", "group", "url", "download_url", "bytes", "format",
                                                "zip", "member", "duration_est")})
            vids.append(v)
        self.say(f"{'archive.org' if self.source == 'archive' else 'playlist'} {n_all} "
                 f"{'files' if self.source == 'archive' else 'videos'}, positions {start}-{end}: "
                 f"{len(skip & {e['id'] for e in entries})} already in the dataset (by id), {by_key} by title, "
                 f"{len(done)} already in this work dir, "
                 + (f"{len(too_short)} shorter than {min_min:g} min (skipped), " if min_min else "")
                 + (f"{len(too_long)} longer than {self.a.max_minutes:g} min (skipped), " if self.a.max_minutes else "")
                 + f"{len(vids)} to do")
        return vids[: self.a.limit] if self.a.limit else vids

    def cookie_args(self) -> list[str]:
        """yt-dlp options shared by every call: cookies when given, and Node as the JavaScript runtime (YouTube's
        player challenges need one; Node is installed for the engine anyway)."""
        out = ["--js-runtimes", f"node:{self.a.node}"] if os.path.sep in self.a.node else []
        return out + (["--cookies", self.a.cookies] if self.a.cookies and Path(self.a.cookies).exists() else [])

    # ---- Tadqeeq servers ----------------------------------------------------------------------------------------
    def start_servers(self) -> None:
        corpora = self.w / "corpora"
        corpora.mkdir(exist_ok=True)
        for i, gpu in enumerate(self.a.gpus):
            data = self.w / f"server{i}"
            data.mkdir(exist_ok=True)
            link = data / "corpora"
            if not link.exists():
                link.symlink_to(corpora)
            port = 8140 + i
            env = {"WAHY_EDITION": "studio", "WAHY_DATA_DIR": str(data), "WAHY_CORPUS_PATH": str(REPO / "data/corpus.json"),
                   "CUDA_VISIBLE_DEVICES": gpu, "WAHY_NODE": self.a.node, "PYTHONUNBUFFERED": "1"}
            self.spawn([str(VPY), "-m", "uvicorn", "wahy.main:app", "--host", "127.0.0.1", "--port", str(port)],
                       f"server{i}.log", env=env, cwd=SERVER)
            self.servers.append(f"http://127.0.0.1:{port}")
        for base in self.servers:
            for _ in range(240):
                try:
                    if requests.get(base + "/api/corpora/sources", timeout=5).ok:
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                raise SystemExit(f"server {base} did not start: see {self.w}/logs")
        # Open Hadith Data: prepared once (server 0), the others read the same folder
        s0 = self.servers[0]
        src = {s["id"]: s for s in requests.get(s0 + "/api/corpora/sources", timeout=30).json()}[HADITH_SOURCE]
        if src["status"] != "ready":
            self.say("preparing Open Hadith Data (one download)")
            job = requests.post(f"{s0}/api/corpora/sources/{HADITH_SOURCE}/prepare", timeout=60).json()
            self.wait_job(s0, job["id"] if "id" in job else job["job"]["id"], timeout=1800)
        for base in self.servers:
            r = requests.put(base + "/api/corpora/active-hadith-source", json={"source_id": HADITH_SOURCE}, timeout=600)
            r.raise_for_status()
            requests.patch(base + "/api/detection/settings", json={"engine": "v5", "qiraat": "AUTO", "adhkar": True},
                           timeout=30).raise_for_status()
            requests.patch(base + "/api/verification/settings", json={"provider": "laya", "laya_checkpoint": LAYA_CHECKPOINT,
                           "laya_device": self.a.laya_device}, timeout=30).raise_for_status()
        self.say(f"{len(self.servers)} Tadqeeq servers ready (engine v5, Open Hadith Data, Laya {LAYA_CHECKPOINT})")

    @staticmethod
    def job_timeout(audio_s: float | None) -> float:
        """Detection and Laya of one video: 30 min, plus 2 s per second of audio (a 2-hour lecture: 4.5 h)."""
        return 1800 + 2 * float(audio_s or 0)

    @staticmethod
    def http_timeout(audio_s: float | None, base: float = 60) -> float:
        """An HTTP call that carries a whole lecture (import, findings, words, export): longer for long audio."""
        return base + float(audio_s or 0) / 20

    def wait_job(self, base: str, job_id: str, timeout: float = 1800) -> dict:
        end = now() + timeout
        while now() < end:
            j = requests.get(f"{base}/api/jobs/{job_id}", timeout=30).json()
            if j["status"] in ("done", "failed", "cancelled", "interrupted"):
                return j
            time.sleep(0.2)
        raise TimeoutError(f"job {job_id} on {base}")

    # ---- stage 1: downloads -------------------------------------------------------------------------------------
    def fetch_archive(self, v: dict, tmpdir: Path, s: requests.Session) -> tuple[bool, str]:
        """One archive.org file into tmpdir (sources.download: Range reads, resume, CRC check for ZIP members)."""
        try:
            SRC.download(v, tmpdir / v["id"], s, timeout=max(120, (v.get("bytes") or 0) / 2e5))
            return True, ""
        except Exception as e:  # noqa: BLE001  logged in download_failed.tsv; a later run tries again
            return False, f"{type(e).__name__}: {e}"

    def downloader(self, queue: list[dict], k: int) -> None:
        sess = SRC.session() if self.source == "archive" else None
        while not self.stop_downloads.is_set() and not self.abort.is_set():
            while now() < self.paused_until and not self.stop_downloads.is_set():   # YouTube asked us to slow down
                time.sleep(5)
            if self.stop_downloads.is_set():
                return
            with self.lock:
                if not queue:
                    return
                v = queue.pop(0)
                backlog = len(list((self.w / "audio").iterdir()))
            while backlog > self.a.max_backlog and not self.abort.is_set():   # do not run far ahead of Whisper
                time.sleep(2)
                backlog = len(list((self.w / "audio").iterdir()))
            if now() - self.t0 > self.a.budget_h * 3600:
                self.stop_downloads.set()
                self.say(f"time budget reached: no new downloads ({len(queue)} left for a later run)")
                return
            t1 = now()
            tmpdir = self.w / "audio_tmp" / v["id"]
            tmpdir.mkdir(exist_ok=True)
            ok, err = False, ""
            for attempt in range(0 if sess else 2):
                r = subprocess.run([str(VPY), "-m", "yt_dlp", "-f", "bestaudio[ext=m4a]/bestaudio", "--no-playlist",
                                    "--retries", "3", "--socket-timeout", "30", "--no-progress", *self.cookie_args(),
                                    "-o", str(tmpdir / f"{v['id']}.%(ext)s"), f"https://www.youtube.com/watch?v={v['id']}"],
                                   capture_output=True, text=True, timeout=max(600, 0.5 * (v.get("duration") or 0)))
                files = [p for p in tmpdir.iterdir() if p.stat().st_size > 0 and not p.name.endswith(".part")]
                if r.returncode == 0 and files:
                    ok = True
                    break
                err = (r.stderr or r.stdout)[-400:]
                if any(b in err for b in BOT_CHECK):
                    break
                time.sleep(3 + 5 * attempt)
            if sess:
                ok, err = self.fetch_archive(v, tmpdir, sess)
                files = [p for p in tmpdir.iterdir() if p.stat().st_size > 0 and not p.name.endswith(".part")]
                ok = ok and bool(files)
            if not ok and any(b in err for b in BOT_CHECK):
                shutil.rmtree(tmpdir, ignore_errors=True)
                self.on_bot_check(queue, v)
                continue
            with self.lock:
                self.counts["download_ok" if ok else "download_failed"] += 1
                if ok:
                    self.bot_streak = 0
            if ok:
                (self.w / "meta").mkdir(exist_ok=True)       # before the hand-over: the consumer reads it
                (self.w / "meta" / f"{v['id']}.json").write_text(json.dumps(v, ensure_ascii=False))
                f = files[0]
                f.rename(self.w / "audio" / f"{v['id']}{f.suffix}")   # same filesystem: atomic hand-over
            else:   # deleted, private, members-only...: logged, retried by a later run
                with self.lock, (self.w / "download_failed.tsv").open("a", encoding="utf-8") as f:
                    f.write(f"{v['id']}\t{' '.join(err.split())[-300:]}\n")
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.timing(video_id=v["id"], stage="download", ok=ok, s=round(now() - t1, 2), worker=f"dl{k}")

    def on_bot_check(self, queue: list[dict], v: dict) -> None:
        """YouTube's "confirm you're not a bot": the video goes back in the queue (it is not a failure). After
        --bot-streak in a row, pause --bot-pause-min once; if it is still blocked after that, stop downloading."""
        with self.lock:
            queue.insert(0, v)
            self.counts["bot_check"] += 1
            self.bot_streak += 1
            if self.bot_streak < self.a.bot_streak or now() < self.paused_until or self.stop_downloads.is_set():
                return
            self.bot_streak = 0
            if self.bot_pauses < self.a.bot_pauses:
                self.bot_pauses += 1
                self.paused_until = now() + 60 * self.a.bot_pause_min
                self.say(f"YouTube bot check after {self.counts['download_ok']} downloads: pausing downloads "
                         f"{self.a.bot_pause_min:g} min (Whisper and Tadqeeq keep working)")
                return
            self.blocked = True
            self.stop_downloads.set()
            self.say(f"YouTube still blocks this machine: no more downloads. {len(queue)} videos are left for the next "
                     f"run (run the notebook again later, or add cookies.txt)")

    # ---- stage 2: Whisper workers -------------------------------------------------------------------------------
    def start_asr(self) -> None:
        for i, gpu in enumerate(self.a.gpus):
            for j in range(self.a.asr_per_gpu):
                self.spawn([str(VPY), str(REPO / "youtube_fatwas/kaggle/asr_worker.py"), "--name", f"gpu{gpu}_{j}",
                            "--in-dir", str(self.w / "audio"), "--out-dir", str(self.w / "words"),
                            "--done", str(self.w / "downloads.done"), "--model", self.a.asr_model,
                            "--compute", self.a.asr_compute], f"asr_gpu{gpu}_{j}.log",
                           env={"CUDA_VISIBLE_DEVICES": gpu, "PYTHONUNBUFFERED": "1"}, cwd=SERVER)

    # ---- stage 3: Tadqeeq ---------------------------------------------------------------------------------------
    @staticmethod
    def srt(words: list[dict]) -> str:
        """One cue per Whisper word, with its own timings, so Tadqeeq imports exactly Whisper's words."""
        def ts(x: float) -> str:
            ms = int(round(x * 1000))
            return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
        out, prev = [], 0.0
        for k, w in enumerate(words, 1):
            s = max(prev, float(w["s"]))
            e = max(s + 0.01, float(w["e"]))
            out.append(f"{k}\n{ts(s)} --> {ts(e)}\n{w['w']}\n")
            prev = s
        return "\n".join(out)

    def consumer(self, base: str, k: int, claimed: set) -> None:
        s = requests.Session()
        while not self.abort.is_set():
            with self.lock:
                ready = [p for p in sorted((self.w / "words").glob("*.json")) if p.stem not in claimed]
                p = ready[0] if ready else None
                if p:
                    claimed.add(p.stem)
            if p is None:
                if self.asr_finished() and not [q for q in (self.w / "words").glob("*.json") if q.stem not in claimed]:
                    return
                time.sleep(0.5)
                continue
            asr = json.loads(p.read_text(encoding="utf-8"))
            vid = asr["video_id"]
            meta = json.loads((self.w / "meta" / f"{vid}.json").read_text(encoding="utf-8"))
            try:
                row = self.process(s, base, meta, asr)
                with self.lock:
                    self.out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    self.out.flush()
                    self.counts["done"] += 1
                (self.w / "words_done").mkdir(exist_ok=True)
                p.rename(self.w / "words_done" / p.name)
            except Exception as e:  # keep the words: a re-run picks it up again
                with self.lock:
                    self.counts["tadqeeq_failed"] += 1
                    claimed.discard(vid)
                self.say(f"tadqeeq failed on {vid} ({base}): {e!r}"[:300])
                time.sleep(5)

    def process(self, s: requests.Session, base: str, meta: dict, asr: dict) -> dict:
        vid, t = meta["id"], {}
        audio_s = asr.get("audio_s") or meta.get("duration")
        tmo, job_tmo = self.http_timeout(audio_s), self.job_timeout(audio_s)
        t1 = now()
        lec = s.post(base + "/api/lectures/import", files={"file": (f"{vid}.srt", self.srt(asr["words"]).encode(), "text/plain")},
                     data={"title": meta["title"]}, timeout=2 * tmo)
        lec.raise_for_status()
        lid = lec.json()["id"]
        t["import_s"] = round(now() - t1, 3)
        t1 = now()
        job = s.post(f"{base}/api/lectures/{lid}/detect", json={}, timeout=2 * tmo).json()["job"]
        j = self.wait_job(base, job["id"], job_tmo)
        if j["status"] != "done":
            raise RuntimeError(f"detect {j['status']}: {j.get('error')}")
        t["detect_s"] = round(now() - t1, 3)
        fnd = s.get(f"{base}/api/lectures/{lid}/findings", timeout=tmo).json()
        metrics = None
        if fnd["count"]:
            t1 = now()
            started = s.post(f"{base}/api/lectures/{lid}/verification", json={"scope": "ALL"}, timeout=2 * tmo).json()
            job_id = started.get("job", started)["id"]
            j = self.wait_job(base, job_id, job_tmo)
            if j["status"] != "done":
                raise RuntimeError(f"verify {j['status']}: {j.get('error')}")
            metrics = s.get(f"{base}/api/verification/passes/{job_id}", timeout=60).json()
            t["verify_s"] = round(now() - t1, 3)
            fnd = s.get(f"{base}/api/lectures/{lid}/findings", timeout=tmo).json()
        lecture = s.get(f"{base}/api/lectures/{lid}", timeout=tmo).json()
        words = [w["text"] for w in lecture["words"]]
        answer = s.get(f"{base}/api/lectures/{lid}/export/txt", params={"script": "standard", "show": "CORRECT"},
                       timeout=tmo).text
        self.timing(video_id=vid, stage="tadqeeq", server=base, findings=fnd["count"], **t)
        return {
            "video_id": vid, "url": meta.get("url") or f"https://www.youtube.com/watch?v={vid}", "raw_title": meta["raw_title"],
            "source": meta.get("source") or "youtube", "item": meta.get("item"), "path": meta.get("path"),
            "group": meta.get("group"),
            "title": meta["title"], "duration_s": meta.get("duration"), "audio_s": asr.get("audio_s"),
            "asr_model": asr["model"], "asr_worker": asr["worker"], "asr_s": asr["asr_s"], "server": base,
            "lecture_id": lid, "transcript": " ".join(words), "answer_tadqeeq": answer, "timings": t,
            "laya_pass": metrics,
            "words": asr["words"],   # Whisper's raw words with timings
            "findings": [{
                "id": x["id"], "type": x["source_type"], "unit_id": x["unit_id"], "ref": x["display_ref"],
                "word_start": x["word_start"], "word_end": x["word_end"],
                "spoken": " ".join(words[x["word_start"]:x["word_end"] + 1]),
                "canonical": x["data"].get("fullText") or x["data"].get("canonicalText") or x["data"].get("text"),
                "laya": x["verdict"],
                # what the txt export writes (slice_lectures.render needs them to write a slice the same way)
                "canonical_text": x["data"].get("canonicalText"),
                "segments": x["data"].get("segments"), "commentary_gaps": x["data"].get("commentaryGaps"),
                "canonical_segments": x["data"].get("canonicalSegments"),
            } for x in fnd["findings"]],
        }

    def asr_finished(self) -> bool:
        return (self.w / "downloads.done").exists() and all(
            p.poll() is not None for p in self.procs if "asr_worker.py" in " ".join(p.args))

    # ---- monitoring ---------------------------------------------------------------------------------------------
    def snapshot(self, finished: bool = False) -> dict:
        """The live progress record (live/<run_id>.json; the platform's Runs tab reads it)."""
        audio = len(list((self.w / "audio").iterdir())) if (self.w / "audio").exists() else 0
        words = len(list((self.w / "words").glob("*.json")))
        with self.lock:
            c = dict(self.counts)
        hours = (now() - self.t0) / 3600
        done = c.get("done", 0)
        rate = done / max(1e-9, hours)
        left = max(0, self.total - done - c.get("download_failed", 0))
        return {"run_id": self.a.live_run, "t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "elapsed_min": round(hours * 60, 1), "stage": self.stage, "total": self.total, "done": done,
                "downloaded": c.get("download_ok", 0), "download_failed": c.get("download_failed", 0),
                "bot_checks": c.get("bot_check", 0), "waiting_audio": audio, "waiting_words": words,
                "rate_h": round(rate, 1), "eta_h": 0.0 if finished else (round(left / rate, 2) if rate else None),
                "blocked": self.blocked, "finished": finished}

    def push_live(self, finished: bool = False) -> None:
        """Upload the snapshot to <live-repo>/live/<live-run>.json. Best effort: a failure is logged, never raised;
        a regular snapshot is skipped while the previous upload is still running, the final one waits for it."""
        if not (self.a.live_repo and self.a.live_run):
            return
        try:
            snap = self.snapshot(finished)
            (self.w / "live.json").write_text(json.dumps(snap, ensure_ascii=False))
        except Exception as e:
            self.say(f"live snapshot failed (ignored): {type(e).__name__}")
            return

        def go() -> None:
            if not self.live_busy.acquire(blocking=finished, timeout=120 if finished else -1):
                return
            try:
                hub = load_dataset_hub()
                hub.push_live(self.a.live_repo, self.a.live_run, snap)
            except Exception as e:   # no network, no token, HF rate limit...: the farm goes on
                self.say(f"live upload failed (ignored): {type(e).__name__}: {str(e)[:120]}")
            finally:
                self.live_busy.release()
        if finished:
            self.live_sent_final = True
            go()
        else:
            threading.Thread(target=go, daemon=True).start()

    def monitor(self, total: int) -> None:
        smi = self.spawn(["nvidia-smi", "--query-gpu=timestamp,index,utilization.gpu,memory.used",
                          "--format=csv,noheader,nounits", "-l", "1"], "gpu.csv.log")
        last = 0.0
        last_live = now()
        while not self.finished.is_set():
            if now() - last_live >= self.a.live_every:
                last_live = now()
                self.push_live()
            if now() - last >= self.a.report_every:
                last = now()
                audio = len(list((self.w / "audio").iterdir()))
                words = len(list((self.w / "words").glob("*.json")))
                with self.lock:
                    c = dict(self.counts)
                rate = c.get("done", 0) / max(1e-9, (now() - self.t0) / 3600)
                left = total - c.get("done", 0) - c.get("download_failed", 0)
                eta = f"{left / rate:.1f} h" if rate else "?"
                self.say(f"done {c.get('done', 0)}/{total} | downloaded {c.get('download_ok', 0)} "
                         f"(failed {c.get('download_failed', 0)}, bot checks {c.get('bot_check', 0)}) | waiting: audio {audio}, words {words} | "
                         f"tadqeeq failed {c.get('tadqeeq_failed', 0)} | {rate:.0f}/h, ETA {eta}")
            time.sleep(1)
        smi.terminate()

    # ---- the run ------------------------------------------------------------------------------------------------
    def run(self) -> None:
        self.stage = "playlist"
        self.push_live()
        vids = self.videos()
        self.total = len(vids)
        leftover = [p for p in (self.w / "audio").iterdir()] + list((self.w / "words").glob("*.json"))
        if leftover:
            self.say(f"resuming {len(leftover)} items left in audio/ and words/ by an earlier run")
        if not vids and not leftover:
            self.say("nothing to do")
            self.stage = "nothing to do"
            self.push_live(finished=True)
            return
        self.finished = threading.Event()
        (self.w / "downloads.done").unlink(missing_ok=True)   # a previous run's flag would stop Whisper at once
        self.stage = "starting servers"
        self.push_live()
        self.start_servers()
        self.start_asr()
        self.stage = "farm"
        mon = threading.Thread(target=self.monitor, args=(len(vids),), daemon=True)
        mon.start()
        queue = list(vids)
        n_dl = self.a.archive_workers if self.source == "archive" else self.a.download_workers
        dls = [threading.Thread(target=self.downloader, args=(queue, k)) for k in range(max(1, n_dl))]
        claimed: set = set()
        cons = [threading.Thread(target=self.consumer, args=(base, k, claimed))
                for base in self.servers for k in range(self.a.consumers_per_server)]
        for t in dls + cons:
            t.start()
        for t in dls:
            t.join()
        self.left_for_next_run = len(queue)                  # final: in-flight videos were put back by now
        (self.w / "downloads.done").touch()
        self.say("downloads finished; waiting for Whisper and Tadqeeq to drain")
        self.stage = "draining"
        for t in cons:
            t.join()
        self.finished.set()
        mon.join(timeout=5)
        self.summary(len(vids))
        self.stage = "farm done"
        self.push_live(finished=True)

    def summary(self, total: int) -> None:
        rows = [json.loads(x) for x in (self.w / "timings.jsonl").read_text().splitlines() if x.strip()]
        stage = defaultdict(list)
        for r in rows:
            if r["stage"] == "download" and r.get("ok"):
                stage["download_s"].append(r["s"])
            if r["stage"] == "tadqeeq":
                for k in ("import_s", "detect_s", "verify_s"):
                    if k in r:
                        stage[k].append(r[k])
        asr = [json.loads(p.read_text()) for p in (self.w / "words_done").glob("*.json")] if (self.w / "words_done").exists() else []
        stage["asr_s"] = [x["asr_s"] for x in asr]
        audio_s = sum(x.get("audio_s") or 0 for x in asr)

        def st(v: list[float]) -> dict:
            v = sorted(v)
            return {"n": len(v), "total_min": round(sum(v) / 60, 1), "median_s": v[len(v) // 2] if v else None,
                    "mean_s": round(sum(v) / len(v), 2) if v else None}

        gpu = defaultdict(lambda: {"util": [], "mem": []})
        gl = self.w / "logs" / "gpu.csv.log"
        if gl.exists():
            for line in gl.read_text().splitlines():
                p = [x.strip() for x in line.split(",")]
                if len(p) == 4 and p[2].replace(".", "").isdigit():
                    gpu[p[1]]["util"].append(float(p[2]))
                    gpu[p[1]]["mem"].append(float(p[3]))
        out = {
            "videos_planned": total, "counts": dict(self.counts), "left_for_next_run": self.left_for_next_run,
            "source": self.source, "youtube_blocked": self.blocked, "wall_min": round((now() - self.t0) / 60, 1),
            "audio_min": round(audio_s / 60, 1), "asr_realtime_factor_per_worker": round(sum(stage["asr_s"]) / max(1, audio_s), 3),
            "stages": {k: st(v) for k, v in stage.items()},
            "gpu": {k: {"util_mean_pct": round(sum(v["util"]) / len(v["util"]), 1), "vram_peak_mb": max(v["mem"])}
                    for k, v in gpu.items() if v["util"]},
            "settings": {k: v for k, v in vars(self.a).items() if k != "cookies"},
            "finished_utc": datetime.now(timezone.utc).isoformat(),
        }
        (self.w / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
        rows = [json.loads(x) for x in (self.w / "fatwas.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        (self.w / "done_ids.txt").write_text("".join(r["video_id"] + "\n" for r in rows))
        keys = dict.fromkeys(k for k in (SRC.title_key(r.get("title")) for r in rows) if k)
        (self.w / "done_keys.txt").write_text("".join(k + "\n" for k in keys), encoding="utf-8")
        self.say("summary: " + json.dumps({k: out[k] for k in ("counts", "wall_min", "audio_min")}, ensure_ascii=False))

    def close(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--source-url", "--playlist", dest="playlist", required=True,
                    help="a YouTube playlist or channel URL, or an archive.org item / collection / search URL")
    ap.add_argument("--source", default="", choices=("", "youtube", "archive"), help="empty: from the URL")
    ap.add_argument("--include-video", action="store_true",
                    help="archive.org: use video files for recordings that have no audio copy")
    ap.add_argument("--groups", default="", help='archive.org: only these ZIPs / folders: a JSON list, or names '
                    'separated by "|" (empty = all)')
    ap.add_argument("--archive-workers", type=int, default=6, help="parallel archive.org downloads")
    ap.add_argument("--start", type=int, default=0, help="first playlist position to do (1-based; 0 = the first)")
    ap.add_argument("--end", type=int, default=0, help="last playlist position to do (inclusive; 0 = the last)")
    ap.add_argument("--skip-ids", default="", help="file of video ids already done (whitespace-separated)")
    ap.add_argument("--skip-keys", default="", help="file of title keys already done (sources.title_key, one per line)")
    ap.add_argument("--title-strip", default="", help="extra regex removed from every title")
    ap.add_argument("--min-minutes", type=float, default=0, help="skip shorter videos (minutes); 0 = no minimum")
    ap.add_argument("--max-minutes", type=float, default=20, help="skip longer videos (one video = one fatwa); 0 = no cap")
    ap.add_argument("--bot-streak", type=int, default=8, help="bot checks in a row that count as a block")
    ap.add_argument("--bot-pause-min", type=float, default=10)
    ap.add_argument("--bot-pauses", type=int, default=1, help="pauses before giving up on downloads for this run")
    ap.add_argument("--gpus", default="0,1", type=lambda s: [x.strip() for x in s.split(",") if x.strip()])
    ap.add_argument("--asr-per-gpu", type=int, default=2, help="Whisper workers per GPU (1 left a T4 ~43%% busy)")
    ap.add_argument("--asr-model", default="large-v3-turbo")
    ap.add_argument("--asr-compute", default="float16", help="float16 on T4/P100; int8 on small GPUs")
    ap.add_argument("--laya-device", default="cuda")
    ap.add_argument("--download-workers", type=int, default=6, help="parallel YouTube downloads")
    ap.add_argument("--consumers-per-server", type=int, default=2)
    ap.add_argument("--max-backlog", type=int, default=150, help="audio files waiting for Whisper before downloads pause")
    ap.add_argument("--limit", type=int, default=0, help="only the first N videos (0 = all)")
    ap.add_argument("--budget-h", type=float, default=11.0, help="stop starting downloads after this many hours")
    ap.add_argument("--cookies", default="")
    ap.add_argument("--only-ids", default="", help="comma-separated video ids (testing); ignores --skip-ids")
    ap.add_argument("--node", default=shutil.which("node") or "node")
    ap.add_argument("--report-every", type=float, default=60)
    ap.add_argument("--live-repo", default="", help="HF dataset repo that gets live/<live-run>.json (needs HF_TOKEN)")
    ap.add_argument("--live-run", default="", help="the run id, the snapshot's file name")
    ap.add_argument("--live-every", type=float, default=300, help="seconds between live snapshots")
    farm = Farm(ap.parse_args())
    try:
        farm.run()
    except BaseException:
        farm.stage = "failed"
        raise
    finally:
        if not farm.live_sent_final:
            farm.push_live(finished=True)
        farm.close()


if __name__ == "__main__":
    main()
