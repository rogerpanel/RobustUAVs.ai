#!/usr/bin/env python3
"""Apply the repeat rule of the README to a PX4 run directory.

A flight that armed but stayed on the ground (it never climbed above 2 m, or
did so more than 120 s after arming) failed before take-off: no attack was
applied in cruise and nothing was measured. Its files are moved to
<runs>_launch_failures and it is listed in launch_failures.csv there, so that
run_campaign.py flies it again. Flights that failed in the air are left alone.

    set_aside_launch_failures.py /opt/w2f/runs/satB
"""
import csv
import json
import shutil
import sys
from pathlib import Path

from pyulog import ULog

runs = Path(sys.argv[1])
dst = Path(str(runs).rstrip("/") + "_launch_failures"); dst.mkdir(exist_ok=True)
moved = 0
with open(dst / "launch_failures.csv", "a", newline="") as fh:
    wr = csv.writer(fh)
    for meta_p in sorted(runs.glob("*.json")):
        try:
            meta = json.load(open(meta_p))
        except Exception:                       # noqa: BLE001  (truncated file)
            meta = {"status": "unreadable"}
        st = meta.get("status", "")
        if st == "ok" or st.startswith("setup failed"):
            continue
        ulg = meta_p.with_suffix(".ulg")
        t_arm = t_air = None
        try:
            u = ULog(str(ulg), ["vehicle_local_position_groundtruth", "vehicle_status"])
            d = {x.name: x.data for x in u.data_list}
            s = d["vehicle_status"]; a = s["timestamp"][s["arming_state"] == 2]
            g = d["vehicle_local_position_groundtruth"]; up = g["timestamp"][-g["z"] > 2.0]
            t_arm = a[0] * 1e-6 if len(a) else None
            t_air = up[0] * 1e-6 if len(up) else None
        except Exception:                       # noqa: BLE001  (no or broken log)
            pass
        if st != "unreadable" and t_arm is not None and t_air is not None and t_air - t_arm <= 120:
            continue                            # took off normally: what happened in the air stands
        n = moved; moved += 1
        wr.writerow([meta_p.stem, st, t_arm, t_air])
        for f in runs.glob(meta_p.stem + ".*"):
            shutil.move(str(f), str(dst / f"{f.name}.{sum(1 for _ in dst.glob(f.name + '*'))}"))
print(f"[launch failures] {runs.name}: set aside {moved}")
