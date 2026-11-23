#!/bin/zsh
# Generate many games in chunks, safely.
#
#   scripts/gen_games.sh <key file> <model> <base url> <out dir> <first seed> <total> [chunk] [workers] [max tokens] [env]
#
# - Every finished game is appended to <out dir>/episodes.jsonl at once, so nothing is lost if the job dies.
# - Re-running the same command resumes: seeds already played are skipped, failed ones are retried at the end.
# - If more than 30% of a chunk fails (for example the API credit ran out), the job stops there and says why in
#   <out dir>/STATUS. Top up, run the same command again, and it carries on.
# - Hard stop after MAX_HOURS (default 8).
# The key file is only sourced; it is never printed.
set -u
cd "$(dirname "$0")/.."
KEYFILE=$1; MODEL=$2; BASE=$3; OUT=$4; SEED=$5; TOTAL=$6
CHUNK=${7:-100}; WORKERS=${8:-8}; MAXTOK=${9:-16000}; ENVNAME=${10:-styles}
MAX_HOURS=${MAX_HOURS:-8}
source "$KEYFILE"
mkdir -p "$OUT"
LOG="$OUT/gen.log"; STATUS="$OUT/STATUS"
START=$(date +%s)
PY=.venv/bin/python

check() {  # check <first seed> <n> -> prints "ok err missing"; exit 3 when errors > 30% of n
  $PY - "$OUT/episodes.jsonl" "$1" "$2" <<'EOF'
import json, sys
path, s, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
last = {}
try:
    for line in open(path):
        try:
            r = json.loads(line)
        except Exception:
            continue
        last[r.get("seed")] = r
except FileNotFoundError:
    pass
rows = [last.get(sd) for sd in range(s, s + n)]
ok = sum(1 for r in rows if r and r.get("status") != "error")
err = [r for r in rows if r and r.get("status") == "error"]
missing = sum(1 for r in rows if r is None)
msg = (err[-1].get("error") or "")[:300].replace("\n", " ") if err else ""
print(f"ok {ok} errors {len(err)} not-run {missing} | last error: {msg}")
sys.exit(3 if len(err) > 0.3 * n else 0)
EOF
}

run_chunk() {  # run_chunk <first seed> <n> [extra flags]
  local s=$1 n=$2; shift 2
  PYTHONPATH=src nice -n 19 $PY -m one_deal.cli run --env "$ENVNAME" --n "$n" --seed "$s" \
    --model "$MODEL" --base-url "$BASE" --out "$OUT" --workers "$WORKERS" \
    --deadline-minutes 60 --episode-timeout 900 --max-tokens "$MAXTOK" --timeout 300 "$@" >> "$LOG" 2>&1
}

done_n=0
while [ $done_n -lt $TOTAL ]; do
  if [ $(( $(date +%s) - START )) -gt $(( MAX_HOURS * 3600 )) ]; then
    echo "STOPPED: time limit of $MAX_HOURS h reached at $done_n/$TOTAL. Run the same command again to resume." | tee "$STATUS"; exit 4
  fi
  n=$CHUNK; [ $(( TOTAL - done_n )) -lt $n ] && n=$(( TOTAL - done_n ))
  s=$(( SEED + done_n ))
  run_chunk $s $n
  res=$(check $s $n); rc=$?
  echo "$(date +%H:%M) seeds $s..$(( s + n - 1 )): $res" | tee -a "$LOG" > "$STATUS"
  if [ $rc -eq 3 ]; then
    echo "STOPPED: too many failures in seeds $s..$(( s + n - 1 )) ($res). Likely the API credit or the key. Games before this are saved; run the same command again to resume." | tee "$STATUS"; exit 3
  fi
  done_n=$(( done_n + n ))
done

# one retry pass over everything that failed
run_chunk $SEED $TOTAL --retry-errors
res=$(check $SEED $TOTAL)
echo "DONE: $TOTAL seeds from $SEED: $res" | tee "$STATUS"
