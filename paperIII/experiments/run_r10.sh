#!/usr/bin/env bash
# Paper III R10: revision experiments.
#   n12    headline size (N = 12, 200 updates): proximity tie-break in the projection
#          weights (--eps-dist), keep term (--eps-prev, negative result), and the
#          predictive rule of Theorem 3 at 5.3 Hz (--dt 0.19 --predictive).   ~3 CPU-hours
#   scale  N = 24, 48, 96 at the larger budgets (400 / 600 / 600 updates), scaled keep
#          prior, with and without the proximity tie-break.                   ~21 CPU-hours
# Resumable: a job is skipped when its *_eval.csv already exists.
#   PAR=4 bash run_r10.sh                 # both blocks
#   BLOCKS=scale PAR=4 bash run_r10.sh    # the large-fleet block only
set -euo pipefail
cd "$(dirname "$0")"
PAR=${PAR:-4}
BLOCKS=${BLOCKS:-"n12 scale"}
R=../results
JOBS=$(mktemp)
mkdir -p "$R/logs_r10"

add() {  # add <outdir> <name> <seed> <args...>
  local out=$1 name=$2 seed=$3; shift 3
  [ -f "$R/$out/${name}_s${seed}_eval.csv" ] && return 0
  echo "$out|${name}_s${seed}|$* --seed $seed --outdir $out" >> "$JOBS"
}
ref() {  # ref <outdir> <args...>   non-learned references under the same projection
  local out=$1; shift
  mkdir -p "$R/$out"
  [ -f "$R/$out/references_eval.csv" ] || \
    python3 e5_marl.py --references "$@" --outdir "$out" > "$R/logs_r10/ref_${out}.txt" 2>&1
}

PRED="--dt 0.19 --predictive"
for blk in $BLOCKS; do case $blk in
  n12)
    ref r10_prox --eps-dist 0.5
    ref r10_keep --eps-prev 0.5
    ref r10_pred $PRED
    ref r10_predprox $PRED --eps-dist 0.5
    for s in 0 1 2 3 4 5 6 7 8 9; do
      add r10_prox ours-prox $s --method ours --updates 200 --eps-dist 0.5 --tag prox; done
    for s in 0 1 2 3 4; do
      add r10_prox mask-prox $s --method mask --updates 200 --eps-dist 0.5 --tag prox
      add r10_pred ours-pred $s --method ours --updates 200 $PRED --tag pred
      add r10_predprox ours-predprox $s --method ours --updates 200 $PRED --eps-dist 0.5 --tag predprox
    done
    for s in 0 1 2; do
      add r10_keep ours-keep $s --method ours --updates 200 --eps-prev 0.5 --tag keep
      add r10_pred lagrangian-hz5 $s --method lagrangian --updates 200 --dt 0.19 --tag hz5
    done ;;
  scale)
    # keep prior scaled as in run_r1_kbs*.sh: bias = ln(0.69/0.31 * (A-1))
    for cfg in "24 400 8 mlp 3.63 0 1 2 3 4" "48 600 4 mlp 4.30 0 1 2 3 4" "96 600 2 attn 3.63 0 1 2"; do
      set -- $cfg; N=$1; U=$2; B=$3; ACT=$4; KB=$5; shift 5
      EB=$(( B < 4 ? 4 : B )); out=r10_N$N
      ref ${out}_prox --N $N --eval-B $EB --eps-dist 0.5
      for s in "$@"; do
        add ${out}_prox ours-kbsprox $s --method ours --updates $U --N $N --B $B --eval-B $EB \
            --actor $ACT --keep-bias $KB --eps-dist 0.5 --tag kbsprox
        add $out ours-kbs $s --method ours --updates $U --N $N --B $B --eval-B $EB \
            --actor $ACT --keep-bias $KB --tag kbs
      done
    done ;;
esac; done

echo "$(wc -l < "$JOBS") jobs"
while IFS='|' read -r out key args; do
  echo "$key|$out|$args"
done < "$JOBS" | xargs -P "$PAR" -d '\n' -I{} sh -c '
  line="{}"; key=${line%%|*}; rest=${line#*|}; out=${rest%%|*}; args=${rest#*|}
  python3 e5_marl.py $args > ../results/logs_r10/${out}_${key}.txt 2>&1 && echo "done $out $key" || echo "FAIL $out $key"'
rm -f "$JOBS"
echo "all R10 jobs finished"
