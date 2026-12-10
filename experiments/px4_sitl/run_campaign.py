#!/usr/bin/env python3
"""Run the PX4 SITL delay campaign: every (arm, theta, speed, seed) flight.

Grid
----
  speeds     5, 10, 15 m/s cruise
  arrival    theta in {0 (benign), 0.25, 0.5, 1.0, 1.5, 2.0} s; horizon 600 ms
  timestamp  theta in {0, 0.25, 0.5, 1.0} s with the EKF delayed horizon set to
             cover the tolerated report age, 600 ms + H*extra(theta); and the
             benign stream at each of those horizons (cost of the horizon alone)
  strict     theta in {0.25, 0.5, 1.0} s with the horizon left at 600 ms

theta > 1 s is not run in the timestamp arm: the horizon it needs exceeds the
2.55 s that the PX4 EKF buffers can hold (255 samples at 10 ms).

Usage: python3 experiments/px4_sitl/run_campaign.py --px4 <build dir> --out <dir> [--jobs 3]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run_delay_flight import attacker_extra, MAL_HOPS  # noqa: E402

SPEEDS = (5.0, 10.0, 15.0)
SEEDS = (37, 38, 39)
D0_MS = 600.0


def horizon_ms(theta: float) -> float:
    """EKF2_DELAY_MAX that lets the estimator fuse reports of the age the
    attack produces. PX4 sizes its delay buffer as DELAY_MAX / 10 ms samples
    of the 8 ms down-sampled IMU, so the fusion horizon is 0.8 * DELAY_MAX,
    and the buffer index is 8 bit, which caps the horizon at 255 * 8 ms =
    2.04 s (DELAY_MAX = 2550)."""
    age_max_s = 0.55 + len(MAL_HOPS) * attacker_extra(theta)
    return float(min(2550, 50 * round(1000.0 * age_max_s / 0.8 / 50 + 0.5)))


def jobs():
    out = []
    for v in SPEEDS:
        for seed in SEEDS:
            for th in (0.0, 0.25, 0.5, 1.0):
                out.append(("arrival", th, v, seed, D0_MS, "attack" if th else "benign"))
            out.append(("timestamp", 0.0, v, seed, D0_MS, "benign"))
            for th in (0.25, 0.5, 1.0):
                out.append(("timestamp", th, v, seed, horizon_ms(th), "attack"))
                out.append(("timestamp", 0.0, v, seed, horizon_ms(th), "benign"))
        for seed in SEEDS[:2]:
            for th in (0.25, 0.5, 1.0):
                out.append(("strict", th, v, seed, D0_MS, "attack"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--px4", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=3)
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    slots: Queue = Queue()
    for i in range(a.jobs):
        slots.put(i)

    def run(job):
        arm, th, v, seed, hz, kind = job
        tag = f"{arm}_th{th:g}_v{v:g}_s{seed}_h{hz:g}"
        meta = out / f"{tag}.json"
        if meta.exists() and json.load(open(meta)).get("status", "").startswith(("ok", "aborted", "flight")):
            return tag, "cached"
        inst = slots.get()
        try:
            # A run whose estimator never passes PX4's pre-flight checks did
            # not start (no attack was applied, nothing was measured). It is
            # repeated, at most twice, and every repeat is logged.
            for attempt in range(3):
                r = subprocess.run([sys.executable, str(HERE / "run_delay_flight.py"),
                                    "--px4", a.px4, "--out", str(out), "--tag", tag,
                                    "--arm", arm, "--theta", str(th), "--speed", str(v),
                                    "--seed", str(seed), "--horizon-ms", str(hz),
                                    "--instance", str(inst), "--timeout", "420"],
                                   capture_output=True, text=True)
                line = (r.stdout.strip().splitlines() or ["?"])[-1]
                if "setup failed" not in line:
                    break
                print(f"{line}  [attempt {attempt + 1}, repeating]", flush=True)
        finally:
            slots.put(inst)
        print(line, flush=True)
        return tag, line

    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(run, jobs()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
