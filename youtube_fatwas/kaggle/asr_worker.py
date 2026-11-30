"""One Whisper worker per GPU, fed through folders (no shared Python process with the orchestrator).

Claims an audio file from IN_DIR by renaming it into its own claim folder (atomic: two workers never take the same
file), transcribes it exactly as Tadqeeq's local backend does (features/transcription/backends.py: language "ar",
word_timestamps, vad_filter, Tadqeeq's Arabic prompt), writes OUT_DIR/<video_id>.json, deletes the audio. Exits when
the DONE flag exists and nothing is left.

Run with the server's venv (it has faster-whisper and the CUDA libraries Tadqeeq preloads):
    CUDA_VISIBLE_DEVICES=0 server/.venv/bin/python youtube_fatwas/kaggle/asr_worker.py --name gpu0 \
        --in-dir W/audio --out-dir W/words --done W/downloads.done --model large-v3-turbo --compute float16
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2] / "server"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--in-dir", required=True, type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--done", required=True, type=Path)
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--compute", default="float16")
    ap.add_argument("--device", default="cuda")
    a = ap.parse_args()

    from wahy.core.ai.groq import ARABIC_PROMPT
    from wahy.features.transcription.backends import _preload_cuda_libraries
    _preload_cuda_libraries()
    from faster_whisper import WhisperModel
    from wahy.features.transcription.audio import AudioTools
    tools = AudioTools()

    t0 = time.time()
    model = WhisperModel(a.model, device=a.device, compute_type=a.compute)
    load_s = time.time() - t0
    claim = a.in_dir.parent / f"claimed_{a.name}"
    claim.mkdir(exist_ok=True)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    log = (a.out_dir.parent / f"asr_{a.name}.log").open("a")
    print(f"{a.name}: model {a.model}/{a.compute} loaded in {load_s:.1f}s", file=log, flush=True)
    for leftover in claim.iterdir():                    # a restart: put unfinished claims back
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
        else:
            leftover.rename(a.in_dir / leftover.name)

    while True:
        files = sorted(p for p in a.in_dir.iterdir() if not p.name.endswith(".part"))
        if not files:
            if a.done.exists() and not any(p for p in a.in_dir.iterdir() if not p.name.endswith(".part")):
                break
            time.sleep(0.5)
            continue
        src = files[0]
        mine = claim / src.name
        try:
            src.rename(mine)
        except FileNotFoundError:                        # the other worker took it
            continue
        vid = mine.stem
        t1 = time.time()
        try:
            # Tadqeeq's own path: ffmpeg to a 16 kHz mono WAV, then the samples (audio.py AudioTools.prepare)
            prepared = tools.prepare(mine, claim / f"{vid}_wav")
            segments, info = model.transcribe(prepared.array(), language="ar", word_timestamps=True, vad_filter=True,
                                              initial_prompt=ARABIC_PROMPT)
            words = []
            for seg in segments:
                if getattr(seg, "words", None):
                    words += [{"w": str(w.word or "").strip(), "s": round(float(w.start or 0), 3),
                               "e": round(float(w.end or 0), 3)} for w in seg.words]
                else:   # no word timings: spread the segment's words over it (as backends._words_of_segment)
                    toks = str(seg.text or "").split()
                    st, en = float(seg.start or 0), float(seg.end or 0)
                    step = (en - st) / max(1, len(toks))
                    words += [{"w": t, "s": round(st + k * step, 3), "e": round(st + (k + 1) * step, 3)}
                              for k, t in enumerate(toks)]
            out = {"video_id": vid, "worker": a.name, "model": f"faster-whisper-{a.model}-{a.compute}",
                   "audio_s": round(float(prepared.duration_s or info.duration or 0), 2), "asr_s": round(time.time() - t1, 2),
                   "words": [w for w in words if w["w"]]}
            tmp = a.out_dir / f"{vid}.json.part"
            tmp.write_text(json.dumps(out, ensure_ascii=False))
            tmp.rename(a.out_dir / f"{vid}.json")
        except Exception as e:  # one bad file must not stop the worker
            (a.out_dir.parent / "asr_failed").mkdir(exist_ok=True)
            (a.out_dir.parent / "asr_failed" / f"{vid}.txt").write_text(repr(e)[:2000])
            print(f"{a.name}: {vid} failed: {e!r}", file=log, flush=True)
        finally:
            mine.unlink(missing_ok=True)
            shutil.rmtree(claim / f"{vid}_wav", ignore_errors=True)
    print(f"{a.name}: done", file=log, flush=True)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
