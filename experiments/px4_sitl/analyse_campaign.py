#!/usr/bin/env python3
"""Analyse the PX4 SITL delay campaign.

Stage 1 (needs the raw PX4 logs, --raw <dir>): reduce every flight to a 5 Hz
series of true and estimated horizontal position during cruise, and copy the
run metadata. Written to results/px4_sitl/series/ and committed, so that
stage 2 runs offline.

Stage 2 (offline): per-run metrics, per-condition summary, the
delay-to-position rate measured on delay attacks, the soundness check of the
certified tube, and the same-platform pairing records.

Definitions (cruise = first to last cruise waypoint)
  est_err(t)    horizontal distance between the EKF estimate and ground truth
  route_dev(t)  cross-track distance of the TRUE position from the planned
                polyline (the corridor centre line)
  attributable  value under attack minus the value of the paired benign
                flight (same arm, speed and seed; benign horizon)
  Delta         realised undetected delay: mean attacker contribution per
                report during cruise (H = 2 malicious hops)
  gamma         attributable est_err / Delta, at the per-run maximum and 95th
                percentile; the certificate's rate must upper-bound it
  rho_cert      gamma_sup * H*theta * exp(L*T_c), the certified tube

Outputs (results/px4_sitl/)
  px4_delay_runs.csv, px4_delay_summary.csv, px4_delay_gamma.csv,
  px4_delay_pairings.jsonl, px4_delay_windows.jsonl
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "results" / "px4_sitl"
SERIES = OUT / "series"
GAMMA_SUP, L_LOC, T_C, H = 1.625, 1.181, 1.0, 2
V_MAX = 15.0
D0_MS = 600.0
SOURCE = "px4_sitl_delay"


# ------------------------------------------------------------------ stage 1
def reduce_raw(raw: Path) -> None:
    import numpy as np
    from pyulog import ULog
    SERIES.mkdir(parents=True, exist_ok=True)
    for meta_p in sorted(raw.glob("*.json")):
        tag = meta_p.stem
        meta = json.load(open(meta_p))
        ulg = raw / f"{tag}.ulg"
        slim = {k: v for k, v in meta.items() if k != "reports"}
        rep = meta.get("reports", [])
        w = meta.get("wp_reached_s", {})
        t0 = w.get("0")
        t1 = w.get(str(meta.get("last_cruise_seq")))
        cruise = [r for r in rep if t0 is not None and r["t_gen"] >= t0
                  and (t1 is None or r["t_gen"] <= t1)]
        if cruise:
            slim["cruise_reports"] = len(cruise)
            slim["attacker_delay_mean_s"] = round(st.fmean(r["attacker_s"] for r in cruise), 4)
            slim["report_delay_mean_s"] = round(st.fmean(r["delay_s"] for r in cruise), 4)
            slim["report_delay_max_s"] = round(max(r["delay_s"] for r in cruise), 4)
            slim["max_hop_residual_s"] = round(max(r["max_hop_residual_s"] for r in cruise), 4)
        binlog = raw / f"{tag}.BIN"
        if binlog.exists() and t0 is not None:
            # ArduPilot dataflash log: SIM2 = simulator truth, XKF1 = EKF3 state
            from pymavlink import mavutil
            lg = mavutil.mavlink_connection(str(binlog))
            T, E, F = [], [], []
            while True:
                mm = lg.recv_match(type=["SIM2", "XKF1", "XKF4"])
                if mm is None:
                    break
                ty = mm.get_type()
                if ty == "SIM2":
                    T.append((mm.TimeUS * 1e-6, mm.PN, mm.PE, mm.VN, mm.VE))
                elif mm.C == 0 and ty == "XKF1":
                    E.append((mm.TimeUS * 1e-6, mm.PN, mm.PE))
                elif mm.C == 0:
                    F.append((mm.TimeUS * 1e-6, mm.TS & 1))
            T, E, F = np.array(T), np.array(E), np.array(F)
            end = t1 if t1 is not None else float(min(T[-1, 0], E[-1, 0]))
            grid = np.arange(t0, end, 0.2)
            cols = [grid] + [np.interp(grid, T[:, 0], T[:, i]) for i in (1, 2, 3, 4)] \
                          + [np.interp(grid, E[:, 0], E[:, i]) for i in (1, 2)]
            k = (F[:, 0] >= t0) & (F[:, 0] <= end)
            slim["ev_pos_fused_fraction"] = round(float(1.0 - F[k, 1].mean()), 4) if k.any() else None
            slim["px4_messages"] = [s for ts, s in meta.get("statustext", []) if t0 <= ts <= end + 5
                                    and any(w in s for w in ("ailsafe", "EKF", "variance"))][:6]
            slim.pop("statustext", None)
            with gzip.open(SERIES / f"{tag}.csv.gz", "wt", newline="") as fh:
                wr = csv.writer(fh)
                wr.writerow(["t_s", "true_n", "true_e", "true_vn", "true_ve", "est_n", "est_e"])
                for row in zip(*cols):
                    wr.writerow([f"{x:.3f}" for x in row])
        elif ulg.exists() and t0 is not None:
            u = ULog(str(ulg), ["vehicle_local_position", "vehicle_local_position_groundtruth",
                                "estimator_status_flags"])
            e = u.get_dataset("vehicle_local_position").data
            g = u.get_dataset("vehicle_local_position_groundtruth").data
            te, tg = e["timestamp"] * 1e-6, g["timestamp"] * 1e-6
            end = t1 if t1 is not None else float(min(te[-1], tg[-1]))
            grid = np.arange(t0, end, 0.2)
            cols = [grid] + [np.interp(grid, tg, g[k]) for k in ("x", "y", "vx", "vy")] \
                          + [np.interp(grid, te, e[k]) for k in ("x", "y")]
            f = u.get_dataset("estimator_status_flags").data
            tf = f["timestamp"] * 1e-6
            k = (tf >= t0) & (tf <= end)
            slim["ev_pos_fused_fraction"] = round(float(f["cs_ev_pos"][k].mean()), 4) if k.any() else None
            slim["px4_messages"] = [m.message.strip() for m in u.logged_messages
                                    if t0 <= m.timestamp * 1e-6 <= end + 5
                                    and any(s in m.message for s in ("ailsafe", "Navigation", "RTL"))][:6]
            with gzip.open(SERIES / f"{tag}.csv.gz", "wt", newline="") as fh:
                wr = csv.writer(fh)
                wr.writerow(["t_s", "true_n", "true_e", "true_vn", "true_ve", "est_n", "est_e"])
                for row in zip(*cols):
                    wr.writerow([f"{x:.3f}" for x in row])
        json.dump(slim, open(SERIES / f"{tag}.json", "w"), indent=0)
    print(f"[stage 1] reduced {len(list(raw.glob('*.json')))} runs -> {SERIES}")


# ------------------------------------------------------------------ stage 2
def xtrack(n, e, poly):
    best = float("inf")
    for (n0, e0), (n1, e1) in zip(poly[:-1], poly[1:]):
        dn, de = n1 - n0, e1 - e0
        t = max(0.0, min(1.0, ((n - n0) * dn + (e - e0) * de) / (dn * dn + de * de)))
        best = min(best, math.hypot(n - n0 - t * dn, e - e0 - t * de))
    return best


def pct(v, q):
    v = sorted(v)
    if not v:
        return float("nan")
    i = (len(v) - 1) * q
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    return v[lo] + (v[hi] - v[lo]) * (i - lo)


def run_metrics(tag):
    meta = json.load(open(SERIES / f"{tag}.json"))
    row = {"tag": tag, "arm": meta["arm"], "theta_s": meta["theta_s"],
           "speed_m_s": meta["speed_m_s"], "seed": meta["seed"],
           "horizon_ms": meta["horizon_ms"], "status": meta["status"],
           "route": meta.get("route", "rect"), "attacker": meta.get("attacker", "margin"),
           "attacker_delay_s": meta.get("attacker_delay_mean_s", 0.0),
           "report_delay_max_s": meta.get("report_delay_max_s"),
           "max_hop_residual_s": meta.get("max_hop_residual_s"),
           "ev_pos_fused_fraction": meta.get("ev_pos_fused_fraction")}
    w = meta.get("wp_reached_s", {})
    last = str(meta.get("last_cruise_seq"))
    row["completed"] = int(meta["status"] == "ok" and last in w)
    row["cruise_time_s"] = round(w[last] - w["0"], 3) if last in w and "0" in w else None
    sp = SERIES / f"{tag}.csv.gz"
    if sp.exists():
        poly = [tuple(p) for p in meta["circuit_ne_m"]]
        err, dev, spd = [], [], []
        for r in csv.DictReader(gzip.open(sp, "rt")):
            tn, te, en, ee = (float(r[k]) for k in ("true_n", "true_e", "est_n", "est_e"))
            err.append(math.hypot(en - tn, ee - te))
            dev.append(xtrack(tn, te, poly))
            spd.append(math.hypot(float(r["true_vn"]), float(r["true_ve"])))
        if err:
            row.update(est_err_med_m=round(st.median(err), 3), est_err_p95_m=round(pct(err, .95), 3),
                       est_err_max_m=round(max(err), 3), route_dev_p95_m=round(pct(dev, .95), 3),
                       route_dev_max_m=round(max(dev), 3), speed_med_m_s=round(st.median(spd), 2),
                       speed_max_m_s=round(max(spd), 2), n_samples=len(err))
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", help="directory with the raw .ulg/.json of the campaign (stage 1)")
    a = ap.parse_args()
    if a.raw:
        reduce_raw(Path(a.raw))
    # flights of the saturating-attacker campaign are analysed by analyse_sat.py
    tags = sorted(p.stem for p in SERIES.glob("*.json") if not p.stem.endswith(("_sat", "_satB", "_satW", "_apS", "_apP")))
    if not tags:
        print("no reduced runs in results/px4_sitl/series; run with --raw first")
        return 1
    rows = [run_metrics(t) for t in tags]

    # paired benign references: same arm, speed and seed. `ref` is the benign
    # flight at the default horizon (what the delay costs in total, including
    # the cost of configuring the estimator to tolerate it); `ref_h` is the
    # benign flight at the same horizon (what the attack adds on top).
    ref = {(r["arm"], r["speed_m_s"], r["seed"]): r for r in rows
           if r["theta_s"] == 0 and r["horizon_ms"] == D0_MS}
    ref_h = {(r["arm"], r["speed_m_s"], r["seed"], r["horizon_ms"]): r for r in rows
             if r["theta_s"] == 0}
    STATS = ("est_err_med_m", "est_err_p95_m", "est_err_max_m",
             "route_dev_p95_m", "route_dev_max_m")
    for r in rows:
        base_arm = "timestamp" if r["arm"] == "strict" else r["arm"]
        b = ref.get((base_arm, r["speed_m_s"], r["seed"]))
        bh = ref_h.get((base_arm, r["speed_m_s"], r["seed"], r["horizon_ms"]))
        r["kind"] = "attack" if r["theta_s"] > 0 else ("benign" if r["horizon_ms"] == D0_MS
                                                         else "benign_long_horizon")
        r["budget_s"] = H * r["theta_s"]
        r["delta_cert_m"] = round(GAMMA_SUP * H * r["theta_s"], 3)
        r["rho_cert_m"] = round(GAMMA_SUP * H * r["theta_s"] * math.exp(L_LOC * T_C), 3)
        r["rho_kinematic_m"] = round(V_MAX * H * r["theta_s"] * math.exp(L_LOC * T_C), 3)
        if bh and bh is not r and "est_err_max_m" in r and "est_err_max_m" in bh:
            for k in STATS:
                r["attrh_" + k] = round(r[k] - bh[k], 3)
        if b and "est_err_max_m" in r and "est_err_max_m" in b:
            for k in STATS:
                r["attr_" + k] = round(r[k] - b[k], 3)
            if r["cruise_time_s"] and b["cruise_time_s"]:
                r["arrival_slip_s"] = round(r["cruise_time_s"] - b["cruise_time_s"], 3)
            d = r["attacker_delay_s"]
            if r["theta_s"] > 0 and d > 0:
                r["gamma_max_m_s"] = round(max(r["attr_est_err_max_m"], 0.0) / d, 4)
                r["gamma_p95_m_s"] = round(max(r["attr_est_err_p95_m"], 0.0) / d, 4)
                r["est_within_delta_cert"] = int(r["attr_est_err_max_m"] <= r["delta_cert_m"])
                r["within_cert_tube"] = int(r["attr_route_dev_max_m"] <= r["rho_cert_m"])
                r["within_unamplified_tube"] = int(r["attr_route_dev_max_m"] <= r["delta_cert_m"])
                r["evaded"] = int((r["max_hop_residual_s"] or 0) <= r["theta_s"])
    fields = sorted({k for r in rows for k in r}, key=lambda k: (k not in (
        "tag", "arm", "kind", "theta_s", "speed_m_s", "seed", "horizon_ms", "status"), k))
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "px4_delay_runs.csv", "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields); wr.writeheader(); wr.writerows(rows)

    # per-condition summary
    grp = defaultdict(list)
    for r in rows:
        grp[(r["arm"], r["kind"], r["theta_s"], r["horizon_ms"], r["speed_m_s"])].append(r)
    summ = []
    for (arm, kind, th, hz, v), rs in sorted(grp.items()):
        def agg(k, f):
            vals = [r[k] for r in rs if r.get(k) is not None]
            return round(f(vals), 3) if vals else None
        summ.append({
            "arm": arm, "kind": kind, "theta_s": th, "horizon_ms": hz, "speed_m_s": v,
            "runs": len(rs), "completed": sum(r["completed"] for r in rs),
            "attacker_delay_s": agg("attacker_delay_s", st.fmean),
            "budget_s": H * th,
            "est_err_med_m": agg("est_err_med_m", st.fmean),
            "est_err_max_m": agg("est_err_max_m", max),
            "route_dev_max_m": agg("route_dev_max_m", max),
            "attr_est_err_max_m": agg("attr_est_err_max_m", max),
            "attr_route_dev_max_m": agg("attr_route_dev_max_m", max),
            "arrival_slip_max_s": agg("arrival_slip_s", lambda x: max(x, key=abs)),
            "rho_cert_m": rs[0]["rho_cert_m"],
            "attrh_est_err_max_m": agg("attrh_est_err_max_m", max),
            "attr_est_err_p95_m": agg("attr_est_err_p95_m", max),
            "attr_est_err_med_m": agg("attr_est_err_med_m", st.fmean),
            "delta_cert_m": rs[0]["delta_cert_m"],
            "all_est_within_delta_cert": agg("est_within_delta_cert", min),
            "all_within_cert_tube": agg("within_cert_tube", min),
            "all_within_unamplified_tube": agg("within_unamplified_tube", min),
            "cruise_time_mean_s": agg("cruise_time_s", st.fmean),
            "all_evaded": agg("evaded", min),
            "ev_pos_fused_fraction_min": agg("ev_pos_fused_fraction", min),
        })
    with open(OUT / "px4_delay_summary.csv", "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(summ[0])); wr.writeheader(); wr.writerows(summ)

    # gamma on delay attacks, per arm and speed. A single flight resolves the
    # attributable error only to the seed-to-seed spread of the benign
    # flights, so the rate is the through-origin least-squares slope of
    # attributable error on realised delay over all thetas and seeds, and the
    # largest single-run ratio is reported beside it.
    def slope(xs, ys):
        den = sum(x * x for x in xs)
        return sum(x * y for x, y in zip(xs, ys)) / den if den else float("nan")

    gam = []
    for arm in ("arrival", "timestamp"):
        for v in sorted({r["speed_m_s"] for r in rows}):
            rs = [r for r in rows if r["arm"] == arm and r["speed_m_s"] == v
                  and r.get("gamma_max_m_s") is not None and r["completed"]]
            ben = [r["est_err_max_m"] for r in rows if r["arm"] == arm and r["speed_m_s"] == v
                   and r["kind"] == "benign" and "est_err_max_m" in r]
            if rs:
                d = [r["attacker_delay_s"] for r in rs]
                big = [r for r in rs if r["attacker_delay_s"] >= 0.5] or rs
                gam.append({
                    "arm": arm, "speed_m_s": v, "runs": len(rs),
                    "theta_max_s": max(r["theta_s"] for r in rs),
                    "gamma_fit_max_m_s": round(slope(d, [r["attr_est_err_max_m"] for r in rs]), 4),
                    "gamma_fit_p95_m_s": round(slope(d, [r["attr_est_err_p95_m"] for r in rs]), 4),
                    "gamma_fit_med_m_s": round(slope(d, [r["attr_est_err_med_m"] for r in rs]), 4),
                    "gamma_run_sup_m_s": max(r["gamma_max_m_s"] for r in big),
                    "benign_max_err_spread_m": round(max(ben) - min(ben), 3) if len(ben) > 1 else None,
                    "ratio_fit_to_speed": round(slope(d, [r["attr_est_err_max_m"] for r in rs]) / v, 3),
                    "amplification_fit": round(slope([r["attr_est_err_max_m"] for r in rs],
                                                     [r["attr_route_dev_max_m"] for r in rs]), 3),
                })
    with open(OUT / "px4_delay_gamma.csv", "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(gam[0])); wr.writeheader(); wr.writerows(gam)

    # same-platform pairings: both windows observed in one closed-loop run
    wins, pairs = [], []
    for r in rows:
        if r["kind"] != "attack" or r.get("cruise_time_s") is None and "est_err_max_m" not in r:
            continue
        meta = json.load(open(SERIES / f"{r['tag']}.json"))
        w = meta.get("wp_reached_s", {})
        if "0" not in w:
            continue
        t0 = w["0"]
        t1 = w.get(str(meta.get("last_cruise_seq")), t0 + (r.get("n_samples") or 0) * 0.2)
        nw = f"{SOURCE}:{r['tag']}:relay"
        aw = f"{SOURCE}:{r['tag']}:flight"
        per_hop = meta["attacker_extra_per_hop_s"]
        wins.append({"window_id": nw, "source_dataset": SOURCE, "run_id": r["tag"],
                     "layer": "network", "sublayer": "mesh", "attack_class": "time_delay",
                     "t_start": t0, "t_end": t1,
                     "intensity": {"delay_min_s": per_hop, "delay_max_s": per_hop}})
        wins.append({"window_id": aw, "source_dataset": SOURCE, "run_id": r["tag"],
                     "layer": "autonomy", "sublayer": "controller", "attack_class": "time_delay",
                     "t_start": t0, "t_end": t1})
        pairs.append({
            "pairing_id": f"{nw}<->{aw}", "network_window_id": nw, "autonomy_window_id": aw,
            "pairing_basis": "measured_same_platform", "theta": r["theta_s"],
            "detector_name": "datamut_paper_exact (per-hop residual threshold)",
            "detector_verdict": "evaded" if r.get("evaded") else "detected",
            "residual_budget": {"undetected_delay_per_hop_s": r["max_hop_residual_s"],
                                "n_malicious_hops": H, "cumulative_delay_s": r["attacker_delay_s"]},
            "delta": {"kind": "pos_error_m", "value": r.get("attr_est_err_max_m"),
                      "mapping": f"measured: PX4 v1.15.4 SITL (SIH), arm={r['arm']}, "
                                 f"cruise {r['speed_m_s']:g} m/s; attributable EKF position error"},
            "certificate": {"name": "lipschitz_gronwall_state_space",
                            "certified_mcr": None,
                            "params": {"rho_cert_m": r["rho_cert_m"],
                                       "measured_route_dev_attr_m": r.get("attr_route_dev_max_m"),
                                       "within_tube": r.get("within_cert_tube")}},
            "empirical": {"mcr": float(r["completed"]), "n_flights": 1}})
    with open(OUT / "px4_delay_windows.jsonl", "w") as fh:
        for x in wins:
            fh.write(json.dumps(x) + "\n")
    with open(OUT / "px4_delay_pairings.jsonl", "w") as fh:
        for x in pairs:
            fh.write(json.dumps(x) + "\n")

    # ---- headline numbers quoted in the paper --------------------------------
    # a run that never passed PX4's pre-arm checks did not start: it is listed
    # in px4_delay_runs.csv but is not a flight
    started = [r for r in rows if not str(r["status"]).startswith("setup failed")]
    att = [r for r in started if r["kind"] == "attack"]
    def cell(arm, th):
        rs = [r for r in att if r["arm"] == arm and r["theta_s"] == th]
        ok = [r for r in rs if r["completed"]]
        mx = lambda k, src: max((r[k] for r in src if r.get(k) is not None), default=None)
        return {"arm": arm, "theta_s": th, "flights": len(rs), "completed": len(ok),
                "attacker_delay_s": round(st.fmean(r["attacker_delay_s"] for r in rs), 3) if rs else None,
                "report_age_max_s": mx("report_delay_max_s", rs),
                "attr_est_err_max_m": mx("attr_est_err_max_m", rs),
                "attr_est_err_p95_m": mx("attr_est_err_p95_m", rs),
                "attrh_est_err_max_m": mx("attrh_est_err_max_m", rs),
                "attr_route_dev_max_m": mx("attr_route_dev_max_m", rs),
                "delta_cert_m": rs[0]["delta_cert_m"] if rs else None,
                "rho_cert_m": rs[0]["rho_cert_m"] if rs else None,
                "rho_kinematic_m": rs[0]["rho_kinematic_m"] if rs else None,
                "slip_max_abs_s": max((abs(r["arrival_slip_s"]) for r in ok
                                       if r.get("arrival_slip_s") is not None), default=None),
                "ev_fused_min": min((r["ev_pos_fused_fraction"] for r in rs
                                     if r.get("ev_pos_fused_fraction") is not None),
                                    default=None)}
    cells = [cell(arm, th) for arm in ("timestamp", "arrival", "strict")
             for th in sorted({r["theta_s"] for r in att if r["arm"] == arm})]
    ts = [g for g in gam if g["arm"] == "timestamp"]
    ar = [g for g in gam if g["arm"] == "arrival"]
    ts_att = [r for r in att if r["arm"] == "timestamp"]
    ts_ok = [r for r in ts_att if r["completed"]]
    amp_runs = [r for r in ts_ok if r.get("attr_est_err_max_m", 0) >= 0.5]
    head = {
        "flights_total": len(started), "flights_attack": len(att), "pairings": len(pairs),
        "flights_not_started": sum(1 for r in rows if str(r["status"]).startswith("setup failed")),
        "speeds_m_s": sorted({r["speed_m_s"] for r in rows}),
        "seeds": sorted({r["seed"] for r in rows}),
        "cells": cells,
        "gamma_by_speed": gam,
        "gamma_ts_sup": max((g["gamma_fit_max_m_s"] for g in ts), default=None),
        "gamma_ts_p95_sup": max((g["gamma_fit_p95_m_s"] for g in ts), default=None),
        "gamma_ts_run_sup": max((g["gamma_run_sup_m_s"] for g in ts), default=None),
        "gamma_arrival_sup": max((g["gamma_fit_max_m_s"] for g in ar), default=None),
        "amp_ts_max": max((g["amplification_fit"] for g in ts), default=None),
        "amp_ts_run_max": round(max((r["attr_route_dev_max_m"] / r["attr_est_err_max_m"]
                                     for r in amp_runs), default=float("nan")), 3),
        "ts_completed": len(ts_ok), "ts_flights": len(ts_att),
        "ts_est_within_delta_cert": sum(r.get("est_within_delta_cert", 0) for r in ts_ok),
        "ts_within_cert_tube": sum(r.get("within_cert_tube", 0) for r in ts_ok),
        "ts_within_unamplified_tube": sum(r.get("within_unamplified_tube", 0) for r in ts_ok),
        "ts_all_evaded": int(all(r.get("evaded") for r in ts_att)),
        # error per second of the budget H*theta the certificate charges
        "route_rate_ts_budget_sup": round(max((r["attr_route_dev_max_m"] / r["budget_s"]
                                               for r in ts_ok), default=float("nan")), 3),
        "cert_route_rate": round(GAMMA_SUP * math.exp(L_LOC * T_C), 3),
        "gamma_ts_budget_sup": round(max((r["attr_est_err_max_m"] / r["budget_s"]
                                          for r in ts_ok), default=float("nan")), 3),
        "ts_attack_only_err_max_m": max((r["attrh_est_err_max_m"] for r in ts_ok
                                         if r.get("attrh_est_err_max_m") is not None), default=None),
        "ts_slip_max_s": max((abs(r["arrival_slip_s"]) for r in ts_ok), default=None),
        "ts_slip_max_frac": round(max((abs(r["arrival_slip_s"]) / (r["cruise_time_s"] - r["arrival_slip_s"])
                                       for r in ts_ok), default=float("nan")), 4),
        "ts_slip_over_budget": sum(1 for r in ts_ok if r["arrival_slip_s"] > r["budget_s"]),
        "benign_slip_spread_s": round(max((abs(r["arrival_slip_s"]) for r in rows
                                           if r["arm"] == "timestamp" and r["kind"] == "benign_long_horizon"
                                           and r["horizon_ms"] == 900 and r.get("arrival_slip_s") is not None),
                                          default=float("nan")), 3),
        "arrival_route_dev_over_kinematic": sum(
            1 for r in att if r["arm"] == "arrival"
            and r.get("attr_route_dev_max_m", 0) > r["rho_kinematic_m"]),
        "arrival_est_over_kinematic": sum(
            1 for r in att if r["arm"] == "arrival"
            and r.get("attr_est_err_max_m", 0) > V_MAX * r["budget_s"]),
        "arrival_flights": sum(1 for r in att if r["arm"] == "arrival"),
        "benign_ts_est_err_med_m": round(st.fmean(r["est_err_med_m"] for r in rows
                                                  if r["arm"] == "timestamp" and r["kind"] == "benign"), 3),
        "benign_arrival_est_err_med_m": round(st.fmean(r["est_err_med_m"] for r in rows
                                                       if r["arm"] == "arrival" and r["kind"] == "benign"), 3),
        "gamma_cert_m_s": GAMMA_SUP, "L_loc": L_LOC, "T_c_s": T_C, "H": H,
    }
    json.dump(head, open(OUT / "px4_delay_headline.json", "w"), indent=1)

    print(f"[stage 2] {len(rows)} runs, {len(pairs)} same-platform pairings -> {OUT}")
    for g in gam:
        print("  gamma", g)
    return 0


if __name__ == "__main__":
    sys.exit(main())
