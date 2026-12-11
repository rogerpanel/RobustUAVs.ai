#!/usr/bin/env bash
# R11 PX4 check of the 1 s floor, run from a separate worktree of this branch so the server's own
# checkout (its local edits and untracked results) is never switched, overwritten or written to.
#
#   bash run_r11_check.sh [/path/to/server/checkout]      (default ~/RobustUAVs.ai)
#
# Reads the 1 s missions and series of the server checkout read-only; writes every output to
# ~/r11_px4 (or $R11_OUT). Python runs in the fleet driver image p4sitl:1 (numpy, scipy), as
# run_server_paperIV.sh does; falls back to a local python3 that has numpy and scipy.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
WT="$(cd "$HERE/../../.." && pwd)"                 # this worktree
SRV="${1:-$HOME/RobustUAVs.ai}"
SPX="$SRV/paperIV/results/px4"
OUT="${R11_OUT:-$HOME/r11_px4}"
[ -d "$SPX/ta1/series" ] || { echo "no $SPX/ta1/series: give the checkout that flew the 1 s missions"; exit 1; }
mkdir -p "$OUT"
[ -f "$SPX/ta1/missions.jsonl" ] || { echo "no $SPX/ta1/missions.jsonl: run  gunzip -k $SPX/ta1/missions.jsonl.gz  first"; exit 1; }
# the 5 s cross table is only read for a comparison line in the ta1 summary
for f in px4_e2_cross_complete_cruise.csv calibration.json; do
  [ -f "$SPX/$f" ] && cp -n "$SPX/$f" "$OUT/" || true
done
CMD='cd /repo/paperIV/experiments/px4 && python3 p4_analyze.py --complete --cruise ta1 \
  && python3 p4_ta1_floor_check.py --fpr 0.05 && python3 p4_ta1_floor_check.py --fpr 0.01 \
  && python3 -c "import sys, numpy, scipy; print(\"python\", sys.version.split()[0], \"numpy\", numpy.__version__, \"scipy\", scipy.__version__)"'
if command -v docker >/dev/null && docker image inspect p4sitl:1 >/dev/null 2>&1; then
  V=(-v "$WT":/repo -v "$OUT":/px4 -v "$SPX/ta1":/px4/ta1:ro)
  [ -d "$SPX/rerun_ta1" ] && V+=(-v "$SPX/rerun_ta1":/px4/rerun_ta1:ro)
  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -e P4_PX4_RESULTS=/px4 "${V[@]}" p4sitl:1 bash -c "$CMD"
else
  echo "docker image p4sitl:1 not found; using local python3"
  ln -sfn "$SPX/ta1" "$OUT/ta1"
  [ -d "$SPX/rerun_ta1" ] && ln -sfn "$SPX/rerun_ta1" "$OUT/rerun_ta1"
  P4_PX4_RESULTS="$OUT" bash -c "${CMD//\/repo/$WT}"
fi
echo "outputs in $OUT:"; ls -1 "$OUT" | grep -E 'floor_check|ta1'
