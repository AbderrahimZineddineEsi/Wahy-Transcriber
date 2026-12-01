"""Daleel search worker: runs in DALEEL's venv (not the platform's), started by daleel.py under a capped systemd scope.

Loads Daleel's corpus exactly as the app does (`app.load_project_assets`: main corpus + every data/extra/ folder) and
the Qwen3 embedder, then answers JSON lines on stdin, one JSON line each on stdout:

    {"cmd": "search", "id": 1, "q": "...", "k": 10, "source": "Saleh Al-Fawzan (YouTube)"|null, "repo": "owner/name"|null}
    {"cmd": "info"}            -> {"rows": N, "sources": {source: rows}}
    {"cmd": "quit"}

`repo` limits the search to the rows whose link is in that dataset's synced copy (data/extra/hf/<owner>__<name>/);
`source` limits it to one Daleel source. Retrieval is Daleel's first stage (cosine on normalized embeddings), no
reranker. Everything Daleel prints goes to stderr; stdout carries only the protocol.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--daleel", required=True)
    ap.add_argument("--data-dir", default="")
    ap.add_argument("--device", default="cpu")
    a = ap.parse_args()

    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)                      # Daleel's prints (and C-level output) go to stderr
    sys.stdout = sys.stderr

    def send(obj: dict) -> None:
        proto.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proto.flush()

    t0 = time.time()
    try:
        sys.path.insert(0, a.daleel)
        os.chdir(a.daleel)
        import numpy as np
        import pandas as pd
        import torch
        import app  # Daleel's app.py
        from sentence_transformers import SentenceTransformer

        torch.set_num_threads(max(1, (os.cpu_count() or 2) // 2))
        data_dir = Path(a.data_dir or Path(a.daleel) / "data")
        df, emb, _ = app.load_project_assets(data_dir)
        model = SentenceTransformer(app.EMBEDDER_MODEL_NAME, device=a.device)
        model.max_seq_length = app.EMBEDDER_MAX_SEQ_LENGTH
    except Exception as e:
        send({"ready": False, "error": f"{type(e).__name__}: {e}"[:500]})
        return
    links = df["links"].fillna("").astype(str) if "links" in df.columns else pd.Series([""] * len(df))
    sources = df["source"].fillna("").astype(str)
    repo_links: dict[str, set] = {}

    def links_of(repo: str) -> set:
        if repo not in repo_links:
            root = data_dir / app.EXTRA_DATASETS_DIRNAME / "hf" / repo.replace("/", "__")
            s: set = set()
            for csv in root.rglob("clean.csv"):
                if ".cache" not in csv.parts:
                    s |= set(pd.read_csv(csv, usecols=["links"])["links"].dropna().astype(str))
            repo_links[repo] = s
        return repo_links[repo]

    send({"ready": True, "rows": len(df), "load_s": round(time.time() - t0, 1), "device": a.device,
          "sources": {k: int(v) for k, v in sources.value_counts().items()}})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            send({"error": "bad json"})
            continue
        cmd = req.get("cmd", "search")
        if cmd == "quit":
            break
        if cmd == "info":
            send({"id": req.get("id"), "rows": len(df), "sources": {k: int(v) for k, v in sources.value_counts().items()}})
            continue
        try:
            t = time.time()
            mask = np.ones(len(df), dtype=bool)
            if req.get("source"):
                mask &= (sources == req["source"]).to_numpy()
            if req.get("repo"):
                mask &= links.isin(links_of(req["repo"])).to_numpy()
            idx = np.where(mask)[0]
            if len(idx) == 0:
                send({"id": req.get("id"), "results": [], "searched": 0, "ms": 0})
                continue
            q = model.encode(req["q"], convert_to_tensor=True, normalize_embeddings=True,
                             show_progress_bar=False).detach().cpu().float()
            scores = torch.mv(emb[torch.from_numpy(idx)], q)
            k = max(1, min(int(req.get("k", 10)), len(idx)))
            vals, top = torch.topk(scores, k=k)
            res = []
            for rank, (v, j) in enumerate(zip(vals.tolist(), top.tolist()), 1):
                row = df.iloc[int(idx[j])]
                res.append({"rank": rank, "score": round(float(v), 4), "source": str(row.get("source", "")),
                            "title": str(row.get("title", "")), "link": str(row.get("links", "") or ""),
                            "answer": str(row.get("answer", ""))[:600]})
            send({"id": req.get("id"), "results": res, "searched": int(len(idx)), "ms": round(1000 * (time.time() - t))})
        except Exception as e:
            send({"id": req.get("id"), "error": f"{type(e).__name__}: {e}"[:500]})


if __name__ == "__main__":
    main()
