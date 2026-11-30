#!/usr/bin/env bash
# The whole YouTube-fatwa pipeline, chunk by chunk, with ONE heavy job in memory at a time (15 GB laptop with zram:
# systemd-oomd killed the VS Code scope twice when the Tadqeeq server and a second model ran together).
#
#   for each chunk a:b
#     [unit tadqeeq-fatwas, MemoryMax 5.5G]  transcribe a:b -> detect + Laya on 0:b -> collect fatwas.jsonl
#     stop the server (frees RAM and the GPU)
#     [unit daleel-embed, MemoryMax 3G]      rebuild data/extra/fawzan_youtube on the GPU (only new texts are encoded)
#     [unit daleel-check, MemoryMax 3G]      retrieval test for every question file -> data/daleel_checks/
#     echo "READY a:b" to work/follower.log   (the reviews run meanwhile, in the cloud)
#
# Run it as its own unit, outside the editor's cgroup:
#   systemd-run --user --unit=fatwa-pipeline --collect bash youtube_fatwas/scripts/pipeline.sh 0:300 300:350 ...
set -u
REPO=/home/zeno/Documents/work/new_projects/Wahy-Transcriber
DALEEL=/home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag
UV=/home/zeno/.local/bin/uv
W=$REPO/youtube_fatwas/work
LOG=$W/follower.log
PY="$REPO/.venv/bin/python $REPO/youtube_fatwas/scripts/run_tadqeeq.py"
export PATH=/home/zeno/.local/bin:/usr/local/bin:/usr/bin:/bin

say() { echo "$* $(date -u +%H:%M)" >> "$LOG"; }

server_up() {
  curl -sf http://127.0.0.1:8130/api/corpora/sources >/dev/null && return 0
  systemctl --user reset-failed tadqeeq-fatwas 2>/dev/null
  systemd-run --user --unit=tadqeeq-fatwas --collect -p MemoryMax=5.5G -p MemorySwapMax=1G \
    --working-directory="$REPO/server" \
    --setenv=WAHY_EDITION=studio --setenv=WAHY_DATA_DIR=../youtube_fatwas/work --setenv=WAHY_CORPUS_PATH=../data/corpus.json \
    --setenv=PATH="$PATH" \
    bash -c "exec $UV run --extra local-asr --extra laya uvicorn wahy.main:app --host 127.0.0.1 --port 8130 >> $W/server.log 2>&1"
  for _ in $(seq 1 120); do curl -sf http://127.0.0.1:8130/api/corpora/sources >/dev/null && return 0; sleep 1; done
  say "FAILED server start"; return 1
}
server_down() { systemctl --user stop tadqeeq-fatwas 2>/dev/null; sleep 3; }

capped() {  # capped <unit> <cmd...>: run in its own unit with a memory cap, wait for it
  local unit=$1; shift
  systemctl --user reset-failed "$unit" 2>/dev/null
  systemd-run --user --unit="$unit" --collect --wait --quiet -p MemoryMax=3G -p MemorySwapMax=512M \
    --setenv=PATH="$PATH" "$@"
}

for r in "$@"; do
  hi=${r#*:}
  server_up || exit 1
  for pass in 1 2; do $PY --range "$r" --phases transcribe >> "$W/transcribe_chunks.log" 2>&1; done
  say "TRANSCRIBED $r"
  $PY --range "0:$hi" --phases detect,verify,collect --no-gpu >> "$W/process_chunks.log" 2>&1 || say "FAILED process $r"
  server_down
  capped daleel-embed bash -c "cd $DALEEL && .venv/bin/python scripts/build_extra_dataset.py \
    --input $REPO/youtube_fatwas/data/fatwas.jsonl --name fawzan_youtube --source 'Saleh Al-Fawzan (YouTube)' \
    --device cuda --batch-size 1 > $W/daleel_build_$hi.json 2>> $W/daleel.log" || say "FAILED daleel build $r"
  for q in "$DALEEL"/data/youtube_fawzan_test_questions*.csv; do
    name=$(basename "$q" .csv)
    capped daleel-check bash -c "cd $DALEEL && .venv/bin/python scripts/check_extra_retrieval.py --questions $q \
      --device cuda --out $REPO/youtube_fatwas/data/daleel_checks/${name}__at_$hi.json >> $W/daleel.log 2>&1" \
      || say "FAILED daleel check $name $r"
  done
  say "READY $r $(grep -c . "$REPO/youtube_fatwas/data/fatwas.jsonl") collected"
done
say "ALL CHUNKS PROCESSED"
