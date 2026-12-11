"""Run the Tadqeeq product pipeline over the first N videos of a YouTube fatwa playlist.

Drives a running Tadqeeq server over its HTTP API (the same path the app uses), in three phases so the
GPU holds one model at a time and every GPU sample belongs to one stage:

    1. transcribe  YouTube link -> lecture (yt-dlp download, ffmpeg, local faster-whisper large-v3-turbo int8)
    2. detect      engine v5 over the Quran + Open Hadith Data + adhkar
    3. verify      local Laya (r6 v3_mixed) on every finding (scope ALL)

Usage (server started with WAHY_DATA_DIR=youtube_fatwas/work, see youtube_fatwas/README.md):
    python youtube_fatwas/scripts/run_tadqeeq.py --n 100 --base http://127.0.0.1:8130

Outputs (youtube_fatwas/data/):
    selection.json        the N videos (id, url, raw title, clean title, duration)
    state.json            per-video progress and timings (resumable: done steps are skipped)
    metrics/gpu.csv       nvidia-smi samples every 500 ms
    metrics/events.jsonl  start/end of every step, for attributing GPU samples to stages
    fatwas.jsonl          one row per video: title, transcript, findings with Laya verdicts
"""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
METRICS = DATA / "metrics"

ASR_MODEL = "local-turbo-int8"
LAYA_CHECKPOINT = "ZenoAbderrahim/laya-wahy-r6-v3_mixed"
HADITH_SOURCE = "open_hadith_data"


def now() -> float:
    return time.time()


def clean_title(raw: str) -> str:
    """'[254 /641] question text الشيخ صالح الفوزان' -> 'question text'."""
    t = re.sub(r"^\s*\[\s*\d+\s*[/-]\s*\d+\s*\]\s*", "", raw or "")   # deleted / private videos have no title
    t = re.sub(r"\s*[-|–]?\s*(?:ل?لشيخ|الشيخ|معالي الشيخ)?\s*(?:العلامة\s*)?(?:د\.?\s*)?صالح\s*(?:بن\s*)?(?:فوزان\s*)?ال?فوزان|\s*[-|–]?\s*الشيخ\s+الفوزان\s*$", "", t)
    return t.strip()


class Run:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.state_path = DATA / "state.json"
        METRICS.mkdir(parents=True, exist_ok=True)
        self.events = (METRICS / "events.jsonl").open("a", encoding="utf-8")

    # ---- plumbing -----------------------------------------------------------------------------------------
    def api(self, method: str, path: str, **kw):
        r = self.s.request(method, self.base + path, timeout=120, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.content else None

    # state.json is shared by processes running different phases at once (transcription in the background while
    # detection and Laya run on what is already transcribed): every read reloads it, every write merges only the keys
    # it sets, under a lock.
    def _load(self) -> dict:
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def get(self, vid: str) -> dict:
        return self._load().get(vid, {})

    def put(self, vid: str, **keys) -> None:
        with (DATA / "state.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._load()
            state.setdefault(vid, {}).update(keys)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
            tmp.replace(self.state_path)

    def event(self, **e) -> None:
        e["t"] = now()
        self.events.write(json.dumps(e, ensure_ascii=False) + "\n")
        self.events.flush()

    def wait_job(self, job_id: str) -> tuple[dict, dict[str, float]]:
        """Poll a job to its end; returns the final snapshot and the seconds spent in each progress stage."""
        stages: dict[str, float] = {}
        cur, since = None, now()
        while True:
            j = self.api("GET", f"/api/jobs/{job_id}")
            st = (j.get("progress") or {}).get("stage")
            if st != cur:
                if cur is not None:
                    stages[cur] = stages.get(cur, 0) + now() - since
                cur, since = st, now()
            if j["status"] in ("done", "succeeded", "completed", "failed", "cancelled", "error"):
                if cur is not None:
                    stages[cur] = stages.get(cur, 0) + now() - since
                return j, {k: round(v, 3) for k, v in stages.items()}
            time.sleep(0.25)

    # ---- setup --------------------------------------------------------------------------------------------
    def setup(self) -> None:
        sources = {s["id"]: s for s in self.api("GET", "/api/corpora/sources")}
        src = sources.get(HADITH_SOURCE)
        if not src or src.get("status") != "ready":
            raise SystemExit(f"hadith source {HADITH_SOURCE} not ready: {src}")
        if not src.get("active"):
            self.api("PUT", "/api/corpora/active-hadith-source", json={"source_id": HADITH_SOURCE})
        self.api("PATCH", "/api/detection/settings", json={"engine": "v5", "qiraat": "AUTO", "adhkar": True})
        self.api("PATCH", "/api/verification/settings",
                 json={"provider": "laya", "laya_checkpoint": LAYA_CHECKPOINT, "laya_device": "auto"})

    # ---- phases -------------------------------------------------------------------------------------------
    def transcribe(self, v: dict) -> None:
        st = self.get(v["id"])
        if st.get("lecture_id") and st.get("transcribe", {}).get("status") == "done":
            return
        self.event(stage="transcribe", vid=v["id"], edge="start")
        t0 = now()
        started = self.api("POST", "/api/transcriptions/youtube",
                           json={"url": v["url"], "title": v["title"], "model": ASR_MODEL, "auto_fallback": False})
        job, stages = self.wait_job(started["job"]["id"])
        self.put(v["id"], lecture_id=started["lecture"]["id"],
                 transcribe={"status": job["status"], "wall_s": round(now() - t0, 3), "stages": stages,
                             "error": job.get("error")})
        self.event(stage="transcribe", vid=v["id"], edge="end", status=job["status"])

    def detect(self, v: dict) -> None:
        st = self.get(v["id"])
        if not st.get("lecture_id") or st.get("transcribe", {}).get("status") != "done":
            return
        if st.get("detect", {}).get("status") == "done":
            return
        lid = st["lecture_id"]
        self.event(stage="detect", vid=v["id"], edge="start")
        t0 = now()
        started = self.api("POST", f"/api/lectures/{lid}/detect", json={})
        job, _ = self.wait_job(started["job"]["id"])
        n = self.api("GET", f"/api/lectures/{lid}/findings")["count"]
        self.put(v["id"], detect={"status": job["status"], "wall_s": round(now() - t0, 3), "findings": n,
                                  "error": job.get("error")})
        self.event(stage="detect", vid=v["id"], edge="end", status=job["status"])

    def verify(self, v: dict) -> None:
        st = self.get(v["id"])
        if st.get("detect", {}).get("status") != "done" or st.get("verify", {}).get("status") == "done":
            return
        lid = st["lecture_id"]
        if st["detect"]["findings"] == 0:
            self.put(v["id"], verify={"status": "done", "wall_s": 0.0, "skipped": "no findings"})
            return
        self.event(stage="verify", vid=v["id"], edge="start")
        t0 = now()
        started = self.api("POST", f"/api/lectures/{lid}/verification", json={"scope": "ALL"})
        job_id = started.get("job", started).get("id")
        job, _ = self.wait_job(job_id)
        metrics = self.api("GET", f"/api/verification/passes/{job_id}")
        self.put(v["id"], verify={"status": job["status"], "wall_s": round(now() - t0, 3), "metrics": metrics,
                                  "error": job.get("error")})
        self.event(stage="verify", vid=v["id"], edge="end", status=job["status"])

    def collect(self, videos: list[dict]) -> None:
        with (DATA / "fatwas.jsonl").open("w", encoding="utf-8") as f:
            for v in videos:
                st = self.get(v["id"])
                if (st.get(self.collect_after) or {}).get("status") != "done":   # only videos past that phase
                    continue
                lid = st["lecture_id"]
                lec = self.api("GET", f"/api/lectures/{lid}")
                fnd = self.api("GET", f"/api/lectures/{lid}/findings")["findings"]
                words = [w["text"] for w in lec["words"]]
                row = {
                    "video_id": v["id"], "url": v["url"], "raw_title": v["raw_title"], "title": v["title"],
                    "duration_s": v["duration"], "lecture_id": lid, "asr_model": lec.get("transcription_model"),
                    "transcript": " ".join(words),
                    # the Tadqeeq answer: quotes Laya confirmed, in their canonical text, bracketed, with refs
                    "answer_tadqeeq": self.s.get(f"{self.base}/api/lectures/{lid}/export/txt",
                                                 params={"script": "standard", "show": "CORRECT"},
                                                 timeout=60).text,
                    "findings": [{
                        "id": x["id"], "type": x["source_type"], "unit_id": x["unit_id"], "ref": x["display_ref"],
                        "word_start": x["word_start"], "word_end": x["word_end"],
                        "spoken": " ".join(words[x["word_start"]:x["word_end"] + 1]),
                        "canonical": (x["data"].get("fullText") or x["data"].get("canonicalText")
                                      or x["data"].get("text")),
                        "laya": x["verdict"],
                    } for x in fnd],
                }
                f.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--range", help="a:b, playlist entries a..b-1 (overrides --n); collect still covers 0..b-1")
    ap.add_argument("--collect-after", default="verify", choices=["detect", "verify"],
                    help="collect videos once this phase is done (detect: for review packets before Laya ran)")
    ap.add_argument("--no-gpu", action="store_true", help="do not sample the GPU (another process already does)")
    ap.add_argument("--base", default="http://127.0.0.1:8130")
    ap.add_argument("--phases", default="transcribe,detect,verify,collect")
    a = ap.parse_args()

    raw = json.loads((DATA / "playlist.json").read_text())
    videos = [{"id": e["id"], "url": f"https://www.youtube.com/watch?v={e['id']}", "raw_title": e["title"],
               "title": clean_title(e["title"]), "duration": e.get("duration")} for e in raw["entries"]]
    lo, hi = (int(x) for x in a.range.split(":")) if a.range else (0, a.n)
    sel = DATA / "selection.json"
    if not sel.exists() or len(json.loads(sel.read_text())) < hi:
        sel.write_text(json.dumps(videos[:hi], ensure_ascii=False, indent=1))
    upto, videos = videos[:hi], videos[lo:hi]

    METRICS.mkdir(parents=True, exist_ok=True)
    gpu = None if a.no_gpu else subprocess.Popen(
        ["nvidia-smi", "--query-gpu=timestamp,utilization.gpu,memory.used,power.draw",
         "--format=csv,noheader,nounits", "-lms", "500"],
        stdout=(METRICS / "gpu.csv").open("a"), stderr=subprocess.DEVNULL)
    run = Run(a.base)
    run.collect_after = a.collect_after
    try:
        run.setup()
        phases = a.phases.split(",")
        for phase in ("transcribe", "detect", "verify"):
            if phase not in phases:
                continue
            run.event(stage=phase, edge="phase_start")
            for i, v in enumerate(videos, 1):
                try:
                    getattr(run, phase)(v)
                except Exception as e:  # one bad video must not stop the run
                    run.put(v["id"], **{phase: {"status": "error", "error": str(e)[:500]}})
                print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {phase} {i}/{len(videos)} {v['id']} "
                      f"{run.get(v['id']).get(phase, {}).get('status')}", flush=True)
            run.event(stage=phase, edge="phase_end")
        if "collect" in phases:
            run.collect(upto)
    finally:
        if gpu:
            gpu.terminate()


if __name__ == "__main__":
    main()
