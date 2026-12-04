#!/usr/bin/env python3
"""R10 -- paired significance tests and the sample statement behind gamma_sup.

(1) Learned allocators against the non-learned references. Every evaluation uses
    the same three evaluation seeds (fleets, tasks and threat draws are identical),
    so the comparison is paired: d_s = mean over eval seeds of
    r_cert(method, train seed s, eval seed e) - r_cert(reference, eval seed e).
    We report the mean difference, a 95% bootstrap CI over training seeds and the
    exact two-sided Wilcoxon signed-rank p-value.
(2) gamma_sup is the maximum of n post-onset samples. Distribution-free: with
    confidence 1 - a, at least a fraction a^(1/n) of the sampled population lies
    at or below the sample maximum (i.i.d. samples; serial correlation within a
    flight makes the effective n smaller, which we report per flight as well).
Output: results/r10_stats.csv, results/r10_gamma.csv
"""
from __future__ import annotations

import csv
import glob
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.stats import wilcoxon

sys.path.insert(0, str(Path(__file__).resolve().parent))
from certcmdp.certificate import OUT  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

# (label, learned dir, learned method name, reference dir, reference name)
PAIRS = [
    ("ours vs keep-or-nearest+projection", "e5_marl", "ours", "e5_marl", "heuristic+proj"),
    ("ours vs CBBA", "e5_marl", "ours", "e5_marl", "cbba"),
    ("ours vs masking+projection", "e5_marl", "ours", "e5_marl", "mask+proj"),
    ("ours-prox vs keep-or-nearest+projection (prox)", "r10_prox", "ours-prox", "r10_prox", "heuristic+proj"),
    ("ours-prox vs CBBA", "r10_prox", "ours-prox", "r10_prox", "cbba"),
    ("ours-prox vs ours", "r10_prox", "ours-prox", "e5_marl", "ours"),
]


def load(d, method):
    """{train_seed: {eval_seed: r_cert}} for one method name in one directory."""
    out = defaultdict(dict)
    for f in sorted(glob.glob(str(OUT / d / "*_eval.csv"))):
        with open(f) as fh:
            for r in csv.DictReader(fh):
                if r["method"] == method:
                    out[int(r["train_seed"])][int(r["eval_seed"])] = float(r["r_cert"])
    return out


def paired(a, b):
    """Per-training-seed differences a - b, paired on evaluation seeds."""
    if set(b) == {-1}:                     # deterministic reference
        return np.array([np.mean([a[s][e] - b[-1][e] for e in a[s]]) for s in sorted(a)])
    common = sorted(set(a) & set(b))       # learned vs learned: pair on training seed too
    return np.array([np.mean([a[s][e] - b[s][e] for e in a[s]]) for s in common])


def main():
    rows = []
    rng = np.random.default_rng(0)
    for label, da, ma, db, mb in PAIRS:
        a, b = load(da, ma), load(db, mb)
        if not a or not b:
            print("skip (no data):", label)
            continue
        d = paired(a, b)
        boot = [d[rng.integers(0, d.size, d.size)].mean() for _ in range(10000)]
        p = float(wilcoxon(d, alternative="two-sided", method="exact").pvalue) if d.size >= 5 else float("nan")
        rows.append({"comparison": label, "n_train_seeds": d.size,
                     "mean_diff": round(float(d.mean()), 4),
                     "ci_lo": round(float(np.percentile(boot, 2.5)), 4),
                     "ci_hi": round(float(np.percentile(boot, 97.5)), 4),
                     "n_positive": int((d > 0).sum()), "wilcoxon_p": round(p, 5)})
        print(rows[-1])
    if rows:
        with (OUT / "r10_stats.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)

    src = ROOT / "results" / "gamma_campaign_samples.csv"
    with src.open() as fh:
        S = list(csv.DictReader(fh))
    g = np.array([float(r["gamma_delta_m_s"]) for r in S])
    n, a = g.size, 0.05
    grow = [{"scope": "all samples", "n": n, "max_m_s": round(float(g.max()), 4),
             "q99_m_s": round(float(np.quantile(g, 0.99)), 4),
             "covered_fraction_95conf": round(a ** (1.0 / n), 5)}]
    flights = sorted({r["flight"] for r in S})
    for f in flights:
        x = np.array([float(r["gamma_delta_m_s"]) for r in S if r["flight"] == f])
        grow.append({"scope": f, "n": x.size, "max_m_s": round(float(x.max()), 4),
                     "q99_m_s": round(float(np.quantile(x, 0.99)), 4),
                     "covered_fraction_95conf": round(a ** (1.0 / x.size), 5)})
    k = len(flights)
    grow.append({"scope": "flights as units", "n": k, "max_m_s": round(float(g.max()), 4),
                 "q99_m_s": "", "covered_fraction_95conf": round(a ** (1.0 / k), 5)})
    with (OUT / "r10_gamma.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(grow[0])); w.writeheader(); w.writerows(grow)
    for r in grow:
        print(r)


if __name__ == "__main__":
    main()
