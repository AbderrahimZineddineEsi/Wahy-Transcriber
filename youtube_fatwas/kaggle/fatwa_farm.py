"""Run the YouTube-fatwa pipeline over a whole playlist with every stage working in parallel.

    downloads (threads) ──► audio/ ──► Whisper workers (one process per GPU) ──► words/
    words/ ──► consumers ──► Tadqeeq servers (one per GPU): import .srt → detect → Laya on every finding → export
           ──► fatwas.jsonl (+ timings.jsonl, gpu.csv, progress.log, summary.json)

Folders are the queues, so a crash or a time-out loses at most the items in flight, and a re-run resumes: a video
already in fatwas.jsonl, or listed in --skip-ids, is never redone. Stdlib + requests only (runs in Kaggle's Python);
the servers and Whisper run in Tadqeeq's own venv.

    python youtube_fatwas/kaggle/fatwa_farm.py --work /kaggle/working/farm --gpus 0,1
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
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
clean_title = _rt.clean_title          # the same title cleaning as the first 500


def now() -> float:
    return time.time()


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


class Farm:
    def __init__(self, a: argparse.Namespace):
        self.a = a
        self.w = Path(a.work)
        for d in ("audio", "audio_tmp", "words", "logs"):
            (self.w / d).mkdir(parents=True, exist_ok=True)
        self.t0 = now()
        self.lock = threading.Lock()
        self.stop_downloads = threading.Event()
        self.abort = threading.Event()
        self.counts: Counter = Counter()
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
    def videos(self) -> list[dict]:
        pl = self.w / "playlist.json"
        if not pl.exists():
            self.say("fetching the playlist")
            raw = subprocess.run([str(VPY), "-m", "yt_dlp", "--flat-playlist", "-J", *self.cookie_args(),
                                  self.a.playlist], capture_output=True, text=True, timeout=600).stdout
            d = json.loads(raw)
            pl.write_text(json.dumps({"id": d.get("id"), "title": d.get("title"), "entries": [
                {"id": e["id"], "title": e.get("title"), "duration": e.get("duration")} for e in d["entries"]]},
                ensure_ascii=False))
        entries = json.loads(pl.read_text())["entries"]
        skip = set()
        if self.a.skip_ids and Path(self.a.skip_ids).exists():
            skip |= {x.strip() for x in Path(self.a.skip_ids).read_text().split() if x.strip()}
        done = set()
        for line in (self.w / "fatwas.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                done.add(json.loads(line)["video_id"])
        only = set(self.a.only_ids.split(",")) if self.a.only_ids else None
        vids = [{"id": e["id"], "title": clean_title(e.get("title")), "raw_title": e.get("title"),
                 "duration": e.get("duration")} for e in entries
                if e.get("title") and e["id"] not in done and (e["id"] in only if only else e["id"] not in skip)]
        self.say(f"playlist {len(entries)} videos: {len(skip & {e['id'] for e in entries})} skipped (done before), "
                 f"{len(done)} already in this work dir, {len(vids)} to do")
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

    def wait_job(self, base: str, job_id: str, timeout: float = 1800) -> dict:
        end = now() + timeout
        while now() < end:
            j = requests.get(f"{base}/api/jobs/{job_id}", timeout=30).json()
            if j["status"] in ("done", "failed", "cancelled", "interrupted"):
                return j
            time.sleep(0.2)
        raise TimeoutError(f"job {job_id} on {base}")

    # ---- stage 1: downloads -------------------------------------------------------------------------------------
    def downloader(self, queue: list[dict], k: int) -> None:
        while not self.stop_downloads.is_set() and not self.abort.is_set():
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
            for attempt in range(2):
                r = subprocess.run([str(VPY), "-m", "yt_dlp", "-f", "bestaudio[ext=m4a]/bestaudio", "--no-playlist",
                                    "--retries", "3", "--socket-timeout", "30", "--no-progress", *self.cookie_args(),
                                    "-o", str(tmpdir / f"{v['id']}.%(ext)s"), f"https://www.youtube.com/watch?v={v['id']}"],
                                   capture_output=True, text=True, timeout=600)
                files = [p for p in tmpdir.iterdir() if p.stat().st_size > 0 and not p.name.endswith(".part")]
                if r.returncode == 0 and files:
                    ok = True
                    break
                err = (r.stderr or r.stdout)[-400:]
                time.sleep(3 + 5 * attempt)
            with self.lock:
                self.counts["download_ok" if ok else "download_failed"] += 1
                tried = self.counts["download_ok"] + self.counts["download_failed"]
                okc = self.counts["download_ok"]
            if ok:
                f = files[0]
                f.rename(self.w / "audio" / f"{v['id']}{f.suffix}")   # same filesystem: atomic hand-over
                (self.w / "meta").mkdir(exist_ok=True)
                (self.w / "meta" / f"{v['id']}.json").write_text(json.dumps(v, ensure_ascii=False))
            else:
                (self.w / "download_failed").mkdir(exist_ok=True)
                (self.w / "download_failed" / f"{v['id']}.txt").write_text(err)
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.timing(video_id=v["id"], stage="download", ok=ok, s=round(now() - t1, 2), worker=f"dl{k}")
            if tried >= 25 and okc / tried < 0.2:
                self.say("ABORT: YouTube refuses most downloads from this machine (bot check). "
                         "Add a cookies.txt (see the notebook) and run again.")
                self.abort.set()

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
        t1 = now()
        lec = s.post(base + "/api/lectures/import", files={"file": (f"{vid}.srt", self.srt(asr["words"]).encode(), "text/plain")},
                     data={"title": meta["title"]}, timeout=120)
        lec.raise_for_status()
        lid = lec.json()["id"]
        t["import_s"] = round(now() - t1, 3)
        t1 = now()
        job = s.post(f"{base}/api/lectures/{lid}/detect", json={}, timeout=120).json()["job"]
        j = self.wait_job(base, job["id"])
        if j["status"] != "done":
            raise RuntimeError(f"detect {j['status']}: {j.get('error')}")
        t["detect_s"] = round(now() - t1, 3)
        fnd = s.get(f"{base}/api/lectures/{lid}/findings", timeout=60).json()
        metrics = None
        if fnd["count"]:
            t1 = now()
            started = s.post(f"{base}/api/lectures/{lid}/verification", json={"scope": "ALL"}, timeout=120).json()
            job_id = started.get("job", started)["id"]
            j = self.wait_job(base, job_id)
            if j["status"] != "done":
                raise RuntimeError(f"verify {j['status']}: {j.get('error')}")
            metrics = s.get(f"{base}/api/verification/passes/{job_id}", timeout=60).json()
            t["verify_s"] = round(now() - t1, 3)
            fnd = s.get(f"{base}/api/lectures/{lid}/findings", timeout=60).json()
        lecture = s.get(f"{base}/api/lectures/{lid}", timeout=60).json()
        words = [w["text"] for w in lecture["words"]]
        answer = s.get(f"{base}/api/lectures/{lid}/export/txt", params={"script": "standard", "show": "CORRECT"},
                       timeout=60).text
        self.timing(video_id=vid, stage="tadqeeq", server=base, findings=fnd["count"], **t)
        return {
            "video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "raw_title": meta["raw_title"],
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
            } for x in fnd["findings"]],
        }

    def asr_finished(self) -> bool:
        return (self.w / "downloads.done").exists() and all(
            p.poll() is not None for p in self.procs if "asr_worker.py" in " ".join(p.args))

    # ---- monitoring ---------------------------------------------------------------------------------------------
    def monitor(self, total: int) -> None:
        smi = self.spawn(["nvidia-smi", "--query-gpu=timestamp,index,utilization.gpu,memory.used",
                          "--format=csv,noheader,nounits", "-l", "1"], "gpu.csv.log")
        last = 0.0
        while not self.finished.is_set():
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
                         f"(failed {c.get('download_failed', 0)}) | waiting: audio {audio}, words {words} | "
                         f"tadqeeq failed {c.get('tadqeeq_failed', 0)} | {rate:.0f}/h, ETA {eta}")
            time.sleep(1)
        smi.terminate()

    # ---- the run ------------------------------------------------------------------------------------------------
    def run(self) -> None:
        vids = self.videos()
        leftover = [p for p in (self.w / "audio").iterdir()] + list((self.w / "words").glob("*.json"))
        if leftover:
            self.say(f"resuming {len(leftover)} items left in audio/ and words/ by an earlier run")
        if not vids and not leftover:
            self.say("nothing to do")
            return
        self.finished = threading.Event()
        (self.w / "downloads.done").unlink(missing_ok=True)   # a previous run's flag would stop Whisper at once
        self.start_servers()
        self.start_asr()
        mon = threading.Thread(target=self.monitor, args=(len(vids),), daemon=True)
        mon.start()
        queue = list(vids)
        dls = [threading.Thread(target=self.downloader, args=(queue, k)) for k in range(self.a.download_workers)]
        claimed: set = set()
        cons = [threading.Thread(target=self.consumer, args=(base, k, claimed))
                for base in self.servers for k in range(self.a.consumers_per_server)]
        for t in dls + cons:
            t.start()
        for t in dls:
            t.join()
        (self.w / "downloads.done").touch()
        self.say("downloads finished; waiting for Whisper and Tadqeeq to drain")
        for t in cons:
            t.join()
        self.finished.set()
        mon.join(timeout=5)
        self.summary(len(vids))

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
            "videos_planned": total, "counts": dict(self.counts), "wall_min": round((now() - self.t0) / 60, 1),
            "audio_min": round(audio_s / 60, 1), "asr_realtime_factor_per_worker": round(sum(stage["asr_s"]) / max(1, audio_s), 3),
            "stages": {k: st(v) for k, v in stage.items()},
            "gpu": {k: {"util_mean_pct": round(sum(v["util"]) / len(v["util"]), 1), "vram_peak_mb": max(v["mem"])}
                    for k, v in gpu.items() if v["util"]},
            "settings": {k: v for k, v in vars(self.a).items() if k != "cookies"},
            "finished_utc": datetime.now(timezone.utc).isoformat(),
        }
        (self.w / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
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
    ap.add_argument("--playlist", default="https://www.youtube.com/playlist?list=PLLDw9qEkVzfY")
    ap.add_argument("--skip-ids", default=str(REPO / "youtube_fatwas/kaggle/done_ids.txt"))
    ap.add_argument("--gpus", default="0,1", type=lambda s: [x.strip() for x in s.split(",") if x.strip()])
    ap.add_argument("--asr-per-gpu", type=int, default=1)
    ap.add_argument("--asr-model", default="large-v3-turbo")
    ap.add_argument("--asr-compute", default="float16", help="float16 on T4/P100; int8 on small GPUs")
    ap.add_argument("--laya-device", default="cuda")
    ap.add_argument("--download-workers", type=int, default=6)
    ap.add_argument("--consumers-per-server", type=int, default=2)
    ap.add_argument("--max-backlog", type=int, default=150, help="audio files waiting for Whisper before downloads pause")
    ap.add_argument("--limit", type=int, default=0, help="only the first N videos (0 = all)")
    ap.add_argument("--budget-h", type=float, default=11.0, help="stop starting downloads after this many hours")
    ap.add_argument("--cookies", default="")
    ap.add_argument("--only-ids", default="", help="comma-separated video ids (testing); ignores --skip-ids")
    ap.add_argument("--node", default=shutil.which("node") or "node")
    ap.add_argument("--report-every", type=float, default=60)
    farm = Farm(ap.parse_args())
    try:
        farm.run()
    finally:
        farm.close()


if __name__ == "__main__":
    main()
