#!/usr/bin/env python3
"""PX4 check of the 1 s end-to-end floor (no new flights).

Reads the T_a = 1 s SITL missions that run_server_paperIV.sh `ta1` already flew
(results/px4/ta1/missions.jsonl.gz, plus rerun_ta1/ when present) and the floor that
r11_ta_floor.py computed for the linear loop at T_a = 1 s (results/r11/r11_floor.csv,
r11_bound.csv). For every attacker and corridor margin m it reports:

  * the frequency of {fail and undetected} in PX4, i.e. maxdev > m with no alarm from the full
    stack (D1-D4 at the 1 s stack thresholds), the anchor gate and the saturation alarm;
  * the bound min(1, pbar + eps) from r11 (the linear loop's floor; for PX4 a consistency check,
    not a certificate);
  * the largest undetected attack-only deviation (from the benign twin) against delta_cert(1 s),
    on missions inside the proof's scope (no GNSS outage, no LoE onset) and outside it.

Thresholds are those of calibration_ta1.json, recalibrated by p4_analyze.py on the 1 s benign
missions; the validity and cruise rules of PX4_PREREG.md deviations 4 and 5 apply (--complete --cruise).
Output: results/px4/px4_ta1_floor_check_fprNN[_complete_cruise].csv and
px4_ta1_floor_check_summary_fprNN[_complete_cruise].json, NN = 100 * fpr (01, 05), so both runs coexist
Usage:  python3 p4_ta1_floor_check.py [--fpr 0.05] [--no-complete]
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import p4_analyze as A  # noqa: E402

R11 = A.RES / "r11"


def in_scope(r):
    b = r.get("benign_meta") or {}
    return not b.get("outage", False) and not b.get("loe", False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fpr", type=float, default=0.05)
    ap.add_argument("--no-complete", action="store_true")
    a = ap.parse_args()
    A.COMPLETE = A.CRUISE = not a.no_complete
    calf = A.PX / A.out_name("calibration_ta1.json")
    if not calf.exists():
        sys.exit(f"missing {calf}: run `python3 p4_analyze.py --complete --cruise ta1` first")
    cal = json.loads(calf.read_text())
    floor = {float(r["m"]): float(r["bound"]) for r in csv.DictReader((R11 / "r11_floor.csv").open())
             if float(r["T_anchor_s"]) == 1.0 and r["scope"] == "in_scope"}
    dcert = max(float(r["delta_cert_m"]) for r in csv.DictReader((R11 / "r11_bound.csv").open())
                if float(r["T_anchor_s"]) == 1.0 and r["margins"] == "corrected")
    if not (A.PX / "ta1" / "missions.jsonl").exists():
        sys.exit(f"missing {A.PX / 'ta1' / 'missions.jsonl'}: the 1 s SITL missions (run_server_paperIV.sh ta1) "
                 "are not in this checkout; run this on the server that flew them")
    out, worst = [], {"in_scope": 0.0, "out_of_scope": 0.0}
    for exp in ("ta1_e2", "ta1_e3", "ta1_e1"):
        R = [r for r in A.rows("ta1", exp) if r["family"] != "none"]
        for aid in sorted({str(r["attacker_id"]) for r in R}):
            sub = [r for r in R if str(r["attacker_id"]) == aid]
            und = [r for r in sub if not A.alarm(r, cal, "ALL", a.fpr, True) and not float(r.get("Ssat") or 0) > 0]
            for scope, keep in (("in_scope", in_scope), ("out_of_scope", lambda r: not in_scope(r))):
                n = sum(keep(r) for r in sub)
                us = [r for r in und if keep(r)]
                ao = [x for x in (A.attack_only(r, r["_src"]) for r in us) if x is not None]
                adv = max(ao, default=0.0)
                worst[scope] = max(worst[scope], adv)
                for m, bnd in sorted(floor.items()):
                    k = sum(r["maxdev"] > m for r in us)
                    out.append({"exp": exp, "attacker_id": aid, "family": sub[0]["family"], "scope": scope,
                                "fpr": a.fpr, "m": m, "n": n, "n_undetected": len(us), "k_fail_undetected": k,
                                "rate": round(k / n, 5) if n else "", "bound_linear_loop": bnd,
                                "within_bound": int(n == 0 or k / n <= bnd), "attack_only_max_m": round(adv, 3),
                                "delta_cert_1s_m": dcert, "provenance": "px4_sitl"})
    tag = f"fpr{round(a.fpr * 100):02d}"
    A.write(f"px4_ta1_floor_check_{tag}.csv", out)
    inf = [r for r in out if r["bound_linear_loop"] < 1.0 and r["scope"] == "in_scope" and r["n"]]
    s = {"fpr": a.fpr, "delta_cert_1s_m": dcert, "worst_attack_only_in_scope_m": worst["in_scope"],
         "worst_attack_only_out_of_scope_m": worst["out_of_scope"],
         "informative_points_in_scope": len(inf),
         "points_above_bound_in_scope": sum(1 - r["within_bound"] for r in inf),
         "max_rate_over_bound_in_scope": max((r["rate"] / r["bound_linear_loop"] for r in inf), default=None),
         "undetected_missions_in_scope": sum(r["n_undetected"] for r in out if r["scope"] == "in_scope"
                                             and r["m"] == min(floor)),
         "provenance": "px4_sitl"}
    (A.PX / A.out_name(f"px4_ta1_floor_check_summary_{tag}.json")).write_text(json.dumps(s, indent=1))
    print(json.dumps(s, indent=1))


if __name__ == "__main__":
    main()
