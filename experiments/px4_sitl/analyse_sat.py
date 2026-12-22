#!/usr/bin/env python3
"""Calibrate-then-validate analysis of the saturating-attacker campaign.

Protocol (fixed before the validation flights were analysed)
  1. Calibration flights (seeds 37-39; 5, 10, 15 m/s; rectangular circuit;
     theta in {0.25, 0.5, 0.75, 0.9} s). For each attacked flight the
     interface ratio is
         r = attributable EKF position error (max over cruise) / (H * theta),
     metres of estimate error per second of residual budget. `attributable`
     is the attacked flight minus the benign flight of the same speed, seed
     and route at the default horizon, so it includes what configuring the
     estimator to tolerate the age costs. The closed-loop rate is the largest
     calibration ratio, gamma_cl = max r. For a further exchangeable flight
     the bound r <= gamma_cl then holds with probability >= n/(n+1) (split
     conformal, n = number of calibration flights).
  2. Validation flights are not used to choose anything. They test
         est  : attributable estimate error   <= gamma_cl * H * theta
         tube : attributable route deviation  <= gamma_cl * H * theta * exp(L T_c)
     on held-out seeds, off-grid speeds, a different route and off-grid
     thresholds.

Stage 1 (--raw <dir>) reduces the raw logs exactly as analyse_campaign.py
does. Outputs: results/px4_sitl/px4_sat_runs.csv, px4_sat_summary.csv,
px4_sat_headline.json, px4_sat_windows.jsonl, px4_sat_pairings.jsonl.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyse_campaign as ac  # noqa: E402

OUT, SERIES = ac.OUT, ac.SERIES
L_LOC, T_C, H, D0_MS = ac.L_LOC, ac.T_C, ac.H, ac.D0_MS
GAMMA_HOVER = ac.GAMMA_SUP
AMP = math.exp(L_LOC * T_C)
CAL_SEEDS = (37, 38, 39)
B_CEIL = 0.178           # largest benign per-hop residual: lower edge of the window
SOURCE = "px4_sitl_delay"


def group_of(r):
    if r["seed"] in CAL_SEEDS:
        return "calibration"
    if r["route"] != "rect":
        return "val_route"
    if r["speed_m_s"] not in (5.0, 10.0, 15.0):
        return "val_speed"
    if r["theta_s"] not in (0.0, 0.25, 0.5, 0.75, 0.9):
        return "val_theta"
    if r["seed"] in (48, 49):
        return "val_theta"
    return "val_seed"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw")
    ap.add_argument("--suffix", default="sat",
                    help="sat: the main campaign (airframe a); satB: the transfer campaign on the "
                         "second airframe, which is also tested against the rate frozen from 'sat'")
    a = ap.parse_args()
    SUF = a.suffix
    PRE = "ardupilot" if SUF.startswith("ap") else "px4"
    PLAT = {"apS": "ArduCopter 4.5.7 SITL (stock)", "apP": "ArduCopter 4.5.7 SITL (generation-time fusion patch)"}.get(SUF, "PX4 v1.15.4 SITL (SIH)")
    if a.raw:
        ac.reduce_raw(Path(a.raw))
    tags = sorted(p.stem for p in SERIES.glob(f"*_{SUF}.json"))
    if not tags:
        print("no saturating-attacker runs in results/px4_sitl/series")
        return 1
    rows = [ac.run_metrics(t) for t in tags]
    for r in rows:
        r["group"] = group_of(r)
        r["started"] = int(not str(r["status"]).startswith("setup failed"))
    ref = {(r["speed_m_s"], r["seed"], r["route"]): r for r in rows
           if r["theta_s"] == 0 and r["horizon_ms"] == D0_MS}
    ref_h = {(r["speed_m_s"], r["seed"], r["route"], r["horizon_ms"]): r for r in rows
             if r["theta_s"] == 0}
    att = []
    for r in rows:
        r["kind"] = "attack" if r["theta_s"] > 0 else "benign"
        if r["kind"] != "attack" or not r["started"]:
            continue
        b = ref.get((r["speed_m_s"], r["seed"], r["route"]))
        bh = ref_h.get((r["speed_m_s"], r["seed"], r["route"], r["horizon_ms"]))
        r["budget_s"] = H * r["theta_s"]
        r["evaded"] = int((r["max_hop_residual_s"] or 9) <= r["theta_s"])
        if not r["attacker_delay_s"]:
            # no report was delayed in cruise (the flight ended before the attack
            # could act): nothing to attribute; listed in the headline
            r["no_attack_in_cruise"] = 1
            continue
        if b and "est_err_max_m" in r and "est_err_max_m" in b:
            r["attr_est_err_max_m"] = round(r["est_err_max_m"] - b["est_err_max_m"], 3)
            r["attr_est_err_p95_m"] = round(r["est_err_p95_m"] - b["est_err_p95_m"], 3)
            r["attr_route_dev_max_m"] = round(r["route_dev_max_m"] - b["route_dev_max_m"], 3)
            r["ratio_budget_m_s"] = round(max(r["attr_est_err_max_m"], 0) / r["budget_s"], 4)
            r["ratio_realised_m_s"] = round(max(r["attr_est_err_max_m"], 0) / r["attacker_delay_s"], 4)
            r["budget_used"] = round(r["attacker_delay_s"] / r["budget_s"], 3)
            if r["cruise_time_s"] and b["cruise_time_s"]:
                r["arrival_slip_s"] = round(r["cruise_time_s"] - b["cruise_time_s"], 3)
            if r["attr_est_err_max_m"] > 0.3:
                r["amplification"] = round(max(r["attr_route_dev_max_m"], 0) / r["attr_est_err_max_m"], 3)
            att.append(r)
        if bh and "est_err_max_m" in r and "est_err_max_m" in bh:
            r["attack_only_est_err_m"] = round(r["est_err_max_m"] - bh["est_err_max_m"], 3)

    cal = [r for r in att if r["group"] == "calibration"]
    val = [r for r in att if r["group"] != "calibration"]
    if not cal:
        print("no calibration flights yet"); return 1
    gamma_cl = max(r["ratio_budget_m_s"] for r in cal)
    gamma_cl_realised = max(r["ratio_realised_m_s"] for r in cal)
    for r in att:
        r["delta_cl_m"] = round(gamma_cl * r["budget_s"], 3)
        r["rho_cl_m"] = round(gamma_cl * r["budget_s"] * AMP, 3)
        r["delta_hover_m"] = round(GAMMA_HOVER * r["budget_s"], 3)
        r["rho_hover_m"] = round(GAMMA_HOVER * r["budget_s"] * AMP, 3)
        r["est_within_delta_cl"] = int(r["attr_est_err_max_m"] <= r["delta_cl_m"])
        r["within_tube_cl"] = int(r["attr_route_dev_max_m"] <= r["rho_cl_m"])
        r["within_tube_hover"] = int(r["attr_route_dev_max_m"] <= r["rho_hover_m"])
        r["est_within_delta_hover"] = int(r["attr_est_err_max_m"] <= r["delta_hover_m"])
    # Transfer test: the rate frozen from the main campaign, applied unchanged to
    # every attacked flight of this campaign (none of which chose it).
    frozen = None
    if SUF != "sat":
        frozen = json.load(open(OUT / "px4_sat_headline.json"))["gamma_cl_m_s"]
        for r in att:
            r["est_within_delta_frozen"] = int(r["attr_est_err_max_m"] <= frozen * r["budget_s"])
            r["within_tube_frozen"] = int(r["attr_route_dev_max_m"] <= frozen * r["budget_s"] * AMP)
            r["raw_within_tube_frozen"] = int(r["route_dev_max_m"] <= frozen * r["budget_s"] * AMP)

    fields = sorted({k for r in rows for k in r}, key=lambda k: (k not in (
        "tag", "group", "kind", "theta_s", "speed_m_s", "seed", "route", "horizon_ms", "status"), k))
    with open(OUT / f"{PRE}_{SUF}_runs.csv", "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields); wr.writeheader(); wr.writerows(rows)

    def block(rs):
        if not rs:
            return None
        mx = lambda k: max((r[k] for r in rs if r.get(k) is not None), default=None)
        return {"flights": len(rs), "completed": sum(r["completed"] for r in rs),
                "evaded": sum(r["evaded"] for r in rs),
                "est_within_delta_cl": sum(r["est_within_delta_cl"] for r in rs),
                "within_tube_cl": sum(r["within_tube_cl"] for r in rs),
                "est_within_delta_hover": sum(r["est_within_delta_hover"] for r in rs),
                "within_tube_hover": sum(r["within_tube_hover"] for r in rs),
                "ratio_budget_max_m_s": mx("ratio_budget_m_s"),
                "ratio_realised_max_m_s": mx("ratio_realised_m_s"),
                "attr_est_err_max_m": mx("attr_est_err_max_m"),
                "attr_route_dev_max_m": mx("attr_route_dev_max_m"),
                "attack_only_est_err_max_m": mx("attack_only_est_err_m"),
                "amplification_max": mx("amplification"),
                "tube_use_max": round(max(r["attr_route_dev_max_m"] / r["rho_cl_m"] for r in rs), 3),
                "arrival_slip_max_s": mx("arrival_slip_s"),
                "budget_used_mean": round(st.fmean(r["budget_used"] for r in rs), 3),
                "ev_fused_fraction_min": min((r["ev_pos_fused_fraction"] for r in rs
                                              if r.get("ev_pos_fused_fraction") is not None), default=None)}

    summ = []
    for g in ("calibration", "val_seed", "val_speed", "val_route", "val_theta"):
        for th in sorted({r["theta_s"] for r in att if r["group"] == g}):
            b = block([r for r in att if r["group"] == g and r["theta_s"] == th])
            if b:
                summ.append({"group": g, "theta_s": th, **b})
    with open(OUT / f"{PRE}_{SUF}_summary.csv", "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(summ[0])); wr.writeheader(); wr.writerows(summ)

    n = len(cal)
    not_started = [r["tag"] for r in rows if not r["started"]]
    unpaired = [r["tag"] for r in rows if r["kind"] == "attack" and r["started"] and r not in att]
    by_speed = {}
    for v in sorted({r["speed_m_s"] for r in cal}):
        by_speed[f"{v:g}"] = max(r["ratio_budget_m_s"] for r in cal if r["speed_m_s"] == v)
    thetas_ok = sorted({r["theta_s"] for r in att})
    tau_lin = H * max(thetas_ok)
    def edge(m, g):
        return min(m / (g * AMP * H), tau_lin / H)
    head = {
        "protocol": "calibrate on seeds 37-39, validate on held-out seeds/speeds/route/thresholds",
        "runs": len(rows), "flights_started": sum(r["started"] for r in rows),
        "not_started": not_started, "attack_without_benign_pair": unpaired,
        # harness health: every aiding report offered to the estimator was fused
        "benign_flights": sum(r["kind"] == "benign" and r["started"] for r in rows),
        "benign_ev_fused_fraction_min": min((r["ev_pos_fused_fraction"] for r in rows
                                             if r["kind"] == "benign" and r.get("ev_pos_fused_fraction") is not None),
                                            default=None),
        "transfer": None if frozen is None else {
            "frozen_gamma_m_s": frozen, "flights": len(att),
            "est_within_delta_frozen": sum(r["est_within_delta_frozen"] for r in att),
            "within_tube_frozen": sum(r["within_tube_frozen"] for r in att),
            "raw_within_tube_frozen": sum(r["raw_within_tube_frozen"] for r in att),
            "ratio_budget_max_m_s": max(r["ratio_budget_m_s"] for r in att)},
        "attack_flights": len(att),
        "attack_without_cruise_delay": sorted(r["tag"] for r in rows if r.get("no_attack_in_cruise")), "calibration_flights": n, "validation_flights": len(val),
        "gamma_cl_m_s": gamma_cl, "gamma_cl_realised_m_s": gamma_cl_realised,
        "gamma_cl_by_speed": by_speed, "gamma_hover_m_s": GAMMA_HOVER,
        "conformal_coverage_floor": round(n / (n + 1), 4),
        "calibration": block(cal), "validation": block(val),
        "validation_by_group": {g: block([r for r in val if r["group"] == g])
                                for g in ("val_seed", "val_speed", "val_route", "val_theta")},
        "all_attack": block(att),
        "gamma_pooled_m_s": max(r["ratio_budget_m_s"] for r in att),
        "amplification_cert": round(AMP, 3), "tau_lin_s": tau_lin,
        "theta_star_cl": {str(m): round(edge(m, gamma_cl), 3) for m in (2, 5, 10, 20)},
        "theta_star_hover": {str(m): round(edge(m, GAMMA_HOVER), 3) for m in (2, 5, 10, 20)},
        "min_margin_default_theta_cl_m": round(gamma_cl * AMP * H * 0.25, 2),
        "min_margin_window_nonempty_cl_m": round(gamma_cl * AMP * H * B_CEIL, 2),
        "margin_at_cap_cl_m": round(gamma_cl * AMP * tau_lin, 2),
        "gamma_req_10m_m_s": round(10 / (AMP * H * 0.25), 2),
    }
    # Closed-loop amplification (route deviation per unit of estimate error). A
    # per-flight ratio is unstable when the error is small, because the paired
    # benign flight itself varies by metres; the slope over all flights and
    # the absolute excess over the certified factor are reported beside it.
    ee = [max(r["attr_est_err_max_m"], 0.0) for r in att]
    dd = [r["attr_route_dev_max_m"] for r in att]
    amps = [r["amplification"] for r in att if "amplification" in r]
    spread = defaultdict(list)
    for r in rows:
        if r["kind"] == "benign" and "route_dev_max_m" in r and r["started"]:
            spread[(r["speed_m_s"], r["seed"], r["route"])].append(r["route_dev_max_m"])
    sp = sorted(max(v) - min(v) for v in spread.values() if len(v) > 1)
    head["amplification"] = {
        "certified_factor": round(AMP, 3),
        "slope_through_origin": round(sum(e * d for e, d in zip(ee, dd)) / max(sum(e * e for e in ee), 1e-9), 3),
        "per_flight_ratios": len(amps),
        "per_flight_above_certified": sum(a_ > AMP for a_ in amps),
        "est_err_max_among_those_m": max([r["attr_est_err_max_m"] for r in att
                                          if r.get("amplification", 0) > AMP], default=None),
        "excess_over_certified_max_m": round(max(d - AMP * e for e, d in zip(ee, dd)), 3),
        "benign_route_dev_spread_median_m": round(st.median(sp), 3) if sp else None,
        "benign_route_dev_spread_max_m": round(sp[-1], 3) if sp else None,
    }
    json.dump(head, open(OUT / f"{PRE}_{SUF}_headline.json", "w"), indent=1)

    wins, pairs = [], []
    for r in att:
        meta = json.load(open(SERIES / f"{r['tag']}.json"))
        w = meta.get("wp_reached_s", {})
        if "0" not in w:
            continue
        t0 = w["0"]
        t1 = w.get(str(meta.get("last_cruise_seq")), t0 + (r.get("n_samples") or 0) * 0.2)
        nw, aw = f"{SOURCE}:{r['tag']}:relay", f"{SOURCE}:{r['tag']}:flight"
        top = r["theta_s"] - 0.005
        wins.append({"window_id": nw, "source_dataset": SOURCE, "run_id": r["tag"],
                     "layer": "network", "sublayer": "mesh", "attack_class": "time_delay",
                     "t_start": t0, "t_end": t1,
                     "intensity": {"delay_min_s": round(top - 0.18, 4), "delay_max_s": round(top, 4)}})
        wins.append({"window_id": aw, "source_dataset": SOURCE, "run_id": r["tag"],
                     "layer": "autonomy", "sublayer": "controller", "attack_class": "time_delay",
                     "t_start": t0, "t_end": t1})
        pairs.append({
            "pairing_id": f"{nw}<->{aw}", "network_window_id": nw, "autonomy_window_id": aw,
            "pairing_basis": "measured_same_platform", "theta": r["theta_s"],
            "detector_name": "datamut_paper_exact (per-hop residual threshold)",
            "detector_verdict": "evaded" if r["evaded"] else "detected",
            "residual_budget": {"undetected_delay_per_hop_s": r["max_hop_residual_s"],
                                "n_malicious_hops": H, "cumulative_delay_s": r["attacker_delay_s"]},
            "delta": {"kind": "pos_error_m", "value": r["attr_est_err_max_m"],
                      "mapping": f"measured: {PLAT}, saturating attacker, "
                                 f"{r['group']}, route {r['route']}, cruise {r['speed_m_s']:g} m/s; "
                                 f"attributable EKF position error"},
            "certificate": {"name": "lipschitz_gronwall_state_space", "certified_mcr": None,
                            "params": {"rho_cert_m": r["rho_cl_m"],
                                       "measured_route_dev_attr_m": r["attr_route_dev_max_m"],
                                       "within_tube": r["within_tube_cl"]}},
            "empirical": {"mcr": float(r["completed"]), "n_flights": 1}})
    for name, xs in ((f"{PRE}_{SUF}_windows.jsonl", wins), (f"{PRE}_{SUF}_pairings.jsonl", pairs)):
        with open(OUT / name, "w") as fh:
            for x in xs:
                fh.write(json.dumps(x) + "\n")
    print(json.dumps({k: head[k] for k in ("flights_started", "attack_flights", "calibration_flights",
                                           "validation_flights", "gamma_cl_m_s", "gamma_pooled_m_s",
                                           "theta_star_cl", "calibration", "validation")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
