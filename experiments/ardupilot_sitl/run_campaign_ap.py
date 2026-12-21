#!/usr/bin/env python3
"""ArduPilot counterpart of px4_sitl/run_campaign.py for the saturating-attacker
campaign: the same job lists (seeds, speeds, thresholds, routes, horizons),
flown on ArduCopter SITL with either the stock or the patched binary.

    run_campaign_ap.py --build /opt/ardupilot/patched --arm patched \
        --set sat-calibration --out /opt/ardupilot/runs/apP --jobs 3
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
sys.path.insert(0, str(HERE.parent / "px4_sitl"))
import run_campaign as pc  # noqa: E402

SUFFIX = {"stock": "apS", "patched": "apP"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", required=True)
    ap.add_argument("--arm", choices=sorted(SUFFIX), required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--set", choices=["sat-calibration", "sat-validation"], required=True)
    ap.add_argument("--seeds", default="", help="comma-separated subset of seeds (default: all)")
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    slots: Queue = Queue()
    for i in range(a.jobs):
        slots.put(i)

    def run(job):
        _, th, v, seed, hz, _kind, route, _att = job
        tag = (f"timestamp_th{th:g}_v{v:g}_s{seed}_h{hz:g}" + ("" if route == "rect" else f"_r{route}")
               + f"_{SUFFIX[a.arm]}")
        meta = out / f"{tag}.json"
        if meta.exists() and json.load(open(meta)).get("status", "").startswith(("ok", "aborted", "flight")):
            return tag, "cached"
        inst = slots.get()
        try:
            for attempt in range(3):       # a run that never armed did not start; repeat it
                r = subprocess.run([sys.executable, str(HERE / "run_delay_flight_ap.py"),
                                    "--build", a.build, "--out", str(out), "--tag", tag, "--arm", a.arm,
                                    "--theta", str(th), "--speed", str(v), "--seed", str(seed),
                                    "--horizon-ms", str(hz), "--route", route,
                                    "--instance", str(inst)], capture_output=True, text=True)
                line = (r.stdout.strip().splitlines() or ["? " + r.stderr.strip()[-200:]])[-1]
                if "setup failed" not in line:
                    break
                print(f"{line}  [attempt {attempt + 1}, repeating]", flush=True)
        finally:
            slots.put(inst)
        print(line, flush=True)
        return tag, line

    todo = {"sat-calibration": pc.jobs_sat_calibration, "sat-validation": pc.jobs_sat_validation}[a.set]()
    if a.seeds:
        keep = {int(x) for x in a.seeds.split(",")}
        todo = [j for j in todo if j[3] in keep]
    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(run, todo))
    return 0


if __name__ == "__main__":
    sys.exit(main())
