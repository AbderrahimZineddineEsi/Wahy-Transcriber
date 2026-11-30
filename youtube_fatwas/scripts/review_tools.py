"""Review packets for the reviewer agents, and the metrics report from their verdicts.

    python youtube_fatwas/scripts/review_tools.py packets --batches 4   # data/fatwas.jsonl -> review/packets/*.json
    python youtube_fatwas/scripts/review_tools.py report                # review/out/*.json + metrics -> data/report.json

Scoring (see review/RUBRIC.md):
- engine:  TP = finding that is a real quote, FP = finding that is not, FN = a ground-truth quote with no finding
- Laya (over the engine's findings, positive = CORRECT):  TP = CORRECT on a real quote, FP = CORRECT on a non-quote,
           FN = FALSE / NOT_SURE on a real quote, TN = FALSE / NOT_SURE on a non-quote
- end to end (engine then Laya; what reaches the Daleel answer): TP = Laya TP, FP = Laya FP, FN = engine FN + Laya FN
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics as st
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA, REVIEW = ROOT / "data", ROOT / "review"


def load_fatwas() -> list[dict]:
    return [json.loads(x) for x in (DATA / "fatwas.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]


def packets(n_batches: int) -> None:
    out = REVIEW / "packets"
    out.mkdir(parents=True, exist_ok=True)
    items = []
    for r in load_fatwas():
        items.append({
            "video_id": r["video_id"], "title": r["title"], "transcript": r["transcript"],
            "findings": [{
                "id": f["id"], "type": f["type"], "ref": f["ref"], "spoken": f["spoken"],
                "canonical": (f["canonical"] or "")[:600],
                "laya": None if not f["laya"] else {k: f["laya"].get(k) for k in ("verdict", "boundary", "confidence")},
            } for f in r["findings"]],
        })
    size = -(-len(items) // n_batches)
    for b in range(n_batches):
        chunk = items[b * size:(b + 1) * size]
        (out / f"batch{b + 1}.json").write_text(json.dumps(chunk, ensure_ascii=False, indent=1))
        print(f"batch{b + 1}: {len(chunk)} fatwas, {sum(len(c['findings']) for c in chunk)} findings")


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f1 = 2 * p * r / (p + r) if p and r else None
    return {"tp": tp, "fp": fp, "fn": fn, "precision": p and round(p, 3), "recall": r and round(r, 3),
            "f1": f1 and round(f1, 3)}


def quality() -> dict:
    fatwas = {r["video_id"]: r for r in load_fatwas()}
    reviews = {}
    for p in sorted((REVIEW / "out").glob("*.json")):
        for rv in json.loads(p.read_text(encoding="utf-8")):
            reviews[rv["video_id"]] = rv
    eng = defaultdict(Counter)    # by type: tp fp fn
    laya = defaultdict(Counter)   # by type: tp fp fn tn not_sure
    ref_ok, bnd = Counter(), Counter()
    asr = Counter()
    per_fatwa, missing = [], [v for v in fatwas if v not in reviews]
    for vid, rv in reviews.items():
        fw = fatwas.get(vid)
        if not fw:
            continue
        asr[rv.get("asr_quality", "?")] += 1
        fmap = {f["id"]: f for f in fw["findings"]}
        judged = {j["id"]: j for j in rv.get("findings", [])}
        for fid, f in fmap.items():
            j = judged.get(fid)
            if j is None:
                continue
            t, real = f["type"], bool(j.get("real_quote"))
            verdict = (f["laya"] or {}).get("verdict")
            eng[t]["tp" if real else "fp"] += 1
            if verdict == "NOT_SURE":
                laya[t]["not_sure"] += 1
            accepted = verdict == "CORRECT"
            laya[t][("tp" if accepted else "fn") if real else ("fp" if accepted else "tn")] += 1
            if real and j.get("ref_ok") is not None:
                ref_ok["ok" if j["ref_ok"] else "wrong"] += 1
            if real and j.get("boundary_ok") is not None:
                claimed_cut = (f["laya"] or {}).get("boundary") not in (None, "", "OK", "COMPLETE")
                bnd[("span_ok" if j["boundary_ok"] else "span_bad") + ("/laya_says_cut" if claimed_cut else "/laya_says_ok")] += 1
        for q in rv.get("gt_quotes", []):
            if q.get("finding_id") in (None, "null") or q.get("finding_id") not in fmap:
                eng[q.get("type", "?")]["fn"] += 1
        per_fatwa.append({"video_id": vid, "gt": len(rv.get("gt_quotes", [])), "findings": len(fmap)})

    def total(c: dict) -> Counter:
        s = Counter()
        for v in c.values():
            s.update(v)
        return s

    et, lt = total(eng), total(laya)
    return {
        "reviewed": len(reviews), "not_reviewed": missing,
        "fatwas_with_quotes": sum(1 for p in per_fatwa if p["gt"]),
        "gt_quotes": sum(p["gt"] for p in per_fatwa),
        "asr_quality": dict(asr),
        "engine": {"all": prf(et["tp"], et["fp"], et["fn"]),
                   **{t: prf(c["tp"], c["fp"], c["fn"]) for t, c in eng.items()}},
        "engine_ref_accuracy": dict(ref_ok),
        "laya": {"all": {**prf(lt["tp"], lt["fp"], lt["fn"]), "tn": lt["tn"], "not_sure": lt["not_sure"],
                         "accuracy": round((lt["tp"] + lt["tn"]) / max(1, sum(lt[k] for k in ("tp", "fp", "fn", "tn"))), 3)},
                 **{t: {**prf(c["tp"], c["fp"], c["fn"]), "tn": c["tn"], "not_sure": c["not_sure"]} for t, c in laya.items()}},
        "end_to_end": prf(lt["tp"], lt["fp"], et["fn"] + lt["fn"]),
        "boundary": dict(bnd),
    }


def resources() -> dict:
    state = json.loads((DATA / "state.json").read_text())
    stages = defaultdict(list)
    sub = defaultdict(list)
    for s in state.values():
        for stage in ("transcribe", "detect", "verify"):
            x = s.get(stage) or {}
            if x.get("status") == "done" and not x.get("skipped"):
                stages[stage].append(x["wall_s"])
        for k, v in ((s.get("transcribe") or {}).get("stages") or {}).items():
            sub[k].append(v)
    # GPU samples -> stage windows from events.jsonl
    windows = []
    for line in (DATA / "metrics" / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        if e.get("edge") in ("start", "end"):
            windows.append(e)
    spans = defaultdict(list)
    open_ = {}
    for e in windows:
        key = (e["stage"], e["vid"])
        if e["edge"] == "start":
            open_[key] = e["t"]
        elif key in open_:
            spans[e["stage"]].append((open_.pop(key), e["t"]))
    gpu = defaultdict(lambda: {"util": [], "mem": [], "power": []})
    with (DATA / "metrics" / "gpu.csv").open() as f:
        for row in csv.reader(f):
            try:
                t = datetime.strptime(row[0].strip(), "%Y/%m/%d %H:%M:%S.%f").timestamp()
                util, mem = float(row[1]), float(row[2])
                power = float(row[3]) if row[3].strip().replace(".", "", 1).isdigit() else None
            except (ValueError, IndexError):
                continue
            for stage, ss in spans.items():
                if any(a <= t <= b for a, b in ss):
                    gpu[stage]["util"].append(util); gpu[stage]["mem"].append(mem); (power is not None and gpu[stage]["power"].append(power))

    def summ(xs: list[float]) -> dict:
        return {"n": len(xs), "total_s": round(sum(xs), 1), "mean_s": round(st.mean(xs), 2),
                "median_s": round(st.median(xs), 2), "max_s": round(max(xs), 2)} if xs else {"n": 0}

    out = {"wall": {k: summ(v) for k, v in stages.items()},
           "transcribe_substages": {k: summ(v) for k, v in sub.items()},
           "gpu": {k: {"samples": len(v["util"]),
                       "util_mean_pct": round(st.mean(v["util"]), 1) if v["util"] else None,
                       "util_busy_pct": round(100 * sum(u > 0 for u in v["util"]) / len(v["util"]), 1) if v["util"] else None,
                       "vram_peak_mb": max(v["mem"]) if v["mem"] else None,
                       "vram_mean_mb": round(st.mean(v["mem"])) if v["mem"] else None,
                       "power_mean_w": round(st.mean(v["power"]), 1) if v["power"] else None}
                   for k, v in gpu.items()}}
    verify_metrics = [s["verify"]["metrics"] for s in state.values() if (s.get("verify") or {}).get("metrics")]
    if verify_metrics:
        out["laya_requests"] = {
            "passes": len(verify_metrics),
            "findings_verified": sum(m["findings_verified"] for m in verify_metrics),
            "total_latency_ms": sum(m["total_latency_ms"] for m in verify_metrics),
            "envelope_ms": sum(m.get("envelope_ms") or 0 for m in verify_metrics),
            "cost_usd": sum(m["cost_usd"] for m in verify_metrics),
        }
    audio = [json.loads(x)["duration_s"] or 0 for x in (DATA / "fatwas.jsonl").read_text().splitlines() if x.strip()]
    out["audio_total_min"] = round(sum(audio) / 60, 1)
    if stages.get("transcribe"):
        asr = sum(sub.get("transcribe", []))
        out["asr_real_time_factor"] = round(asr / max(1, sum(audio)), 3)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["packets", "report"])
    ap.add_argument("--batches", type=int, default=4)
    a = ap.parse_args()
    if a.cmd == "packets":
        packets(a.batches)
    else:
        rep = {"resources": resources(), "quality": quality() if (REVIEW / "out").exists() else None}
        (DATA / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
        print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
