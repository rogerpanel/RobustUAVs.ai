#!/usr/bin/env python3
"""R11 -- end-to-end certified floor at short re-anchoring intervals, recalibrated at each T_a.

Why this run exists. The paper proves the stealth budget delta_cert(T_a) for every adaptive GNSS
attacker (Prop. 2; r8_bound_vs_anchor.py, r10_confidence_bound.py) and reports 10.6 m at T_a = 1 s,
but it never states the floor of Theorem 1 with that proved budget at an interval where it is
informative: the revised instantiation (e4_revised.py) uses T_a = 5 s, where the proved budget
(33.5 m) leaves no slack in any tested corridor. Two further gaps are closed here:

  (a) consistency: r8/r10 computed the T_a = 1 s bound with detector thresholds, anchor-gate
      threshold and benign margins calibrated on T_a = 5 s missions. Here every one of them is
      re-calibrated on benign missions flown at the T_a being certified;
  (b) scope: Prop. 2 covers missions without a GNSS outage and with constant actuator
      effectiveness. Benign marginals, the floor and the soundness test are therefore reported
      on the proof's scope (no outage, no mid-mission LoE onset), and separately, as an empirical
      check only, on the missions outside it.

No network term: the budget here is delta_adv (proved) + gnss + fault + env, so the result does not
depend on any constant measured elsewhere.

Stages (each writes its own file and can be re-run on its own; later stages read earlier ones):
  calib   benign calibration at T_a: stack thresholds for FPR in OPS, anchor gate at 1 % FPR,
          finite-sample (order-statistic) margins for S1, SA, umax            -> r11_calib.json
  bound   LP stealth budget delta_cert(T_a) with those thresholds and margins,
          worst over LoE in {1.0, 0.7}                                         -> r11_bound.csv
  marg    benign marginals at T_a (gnss, fault, env at the upper envelope), in-scope and all
                                                                               -> r11_marginals.npz
  floor   floor f(m) = 1 - min(1, pbar_U^CP(m - delta_cert) + eps), m in M_GRID -> r11_floor.csv
  attack  held-out CEM attackers optimised against the revised stack AT T_a  -> r11_heldout.csv
  eval    soundness test of the floor, Holm across all points, plus a check that no
          stealthy in-scope mission exceeds delta_cert                         -> r11_soundness.csv
  summary one JSON with the numbers the paper needs                            -> r11_summary.json

Seed block (never used before in this artifact): 130000-139999.
  1300xx calibration, 1310xx marginals, 1320xx + h held-out CEM, 1330000 + 10 h + w evaluation.
Usage:
  python3 r11_ta_floor.py --stage all --par 4                 # T_a = 1 s and 0.5 s (default)
  python3 r11_ta_floor.py --stage all --ta 1 0.5 2 5 --par 4  # with 2 s and the 5 s control
  python3 r11_ta_floor.py --stage all --quick                 # smoke test (minutes), own seeds
Outputs go to $P4_RESULTS/<--out> (default paperIV/results/r11).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy.stats import binom

import run_pilot as RP
import r8_analytic_bound as R8
from r10_confidence_bound import order_index
from constants import DT, U_MAX
from sim import simulate, alarms
from depbounds import cp_tails, pbar_union_cp

FAMS = ("step", "ramp", "fault_mimic", "gnss_mimic", "weather_mimic", "mixed")
OPS = (0.01, 0.05)                 # stack FPR operating points; the LP uses the 1 % thresholds
EPS, DELTA = 0.01, 0.05            # Prop. 2: prob. 1 - eps over noise, confidence 1 - delta over calibration
M_GRID = (5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0)
LOES = (1.0, 0.7)
WINDS = (("light", (RP.W_LO, RP.W_LO)), ("moderate", (RP.W_HI, RP.W_HI)), ("envelope", (RP.W_LO, RP.W_HI)))
STACK = ("D1", "D2", "D3", "D4")

OUT = Path(os.environ.get("P4_RESULTS") or Path(__file__).resolve().parents[1] / "results") / "r11"
OFF = 0                            # --quick adds 5000 to every seed so the smoke run never touches the real block
CFG = dict(n_cal=4000, n_marg=6000, n_eval=5000, cem_seeds=3, gens=RP.CEM_GENS, k=RP.CEM_K, stride=20)


def tkey(ta):
    return f"{float(ta):g}"


def log(msg, _t0=[time.time()]):
    print(f"[{time.time() - _t0[0]:7.0f}s] {msg}", flush=True)


def write_csv(name, rows):
    if rows:
        with open(OUT / name, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)


def read_csv(name):
    return list(csv.DictReader((OUT / name).open()))


def load_json(name):
    return json.loads((OUT / name).read_text())


# ------------------------------------------------------------------ calib
def calib(tas):
    res = {}
    for i, ta in enumerate(tas):
        n = CFG["n_cal"]; s = OFF + 130001 + 10 * i
        b = simulate(n, s, w20=RP.wind(n, s), anchor=ta)
        stack = {str(f): {d: float(np.quantile(b["S" + d[1]], 1 - f / 4)) for d in STACK} for f in OPS}
        anchor = float(np.quantile(b["SA"], 0.99))
        q = 1 - EPS / 3
        k = order_index(n, q, DELTA / 3)
        marg = {key: {"empirical": float(np.quantile(b[key], q)), "corrected": float(np.sort(b[key])[k - 1])}
                for key in ("S1", "SA", "umax")}
        quiet = ~(alarms(b, {d: stack["0.01"][d] for d in STACK}, STACK) | (b["SA"] > anchor))
        res[tkey(ta)] = {"T_a": ta, "n": n, "seed": s, "stack": stack, "anchor": anchor, "order_k": k, "q": q,
                         "margins": marg, "benign_no_alarm_1pct": float(quiet.mean()),
                         "sat_alarm_benign": float(b["sat"].mean()),
                         "frac_in_scope": float((~b["outage_any"] & ~b["loe_any"]).mean())}
        log(f"calib T_a={ta}: anchor gate {anchor:.2f}, margins "
            + ", ".join(f"{kk} {v['corrected']:.3f}" for kk, v in marg.items())
            + f"; benign in proof scope {res[tkey(ta)]['frac_in_scope']:.3f}")
    (OUT / "r11_calib.json").write_text(json.dumps(res, indent=1))


# ------------------------------------------------------------------ bound
def _bound_job(a):
    ta, loe, which, c = a
    c1 = c["stack"]["0.01"]["D1"] + c["margins"]["S1"][which]
    ca = np.sqrt(c["anchor"]) + np.sqrt(c["margins"]["SA"][which])
    cu = U_MAX + c["margins"]["umax"][which]
    b, kb = R8.bound(ta, loe, c1, ca, True, stride=CFG["stride"], cu=cu)
    return ta, loe, which, b, kb


def bound(tas, par):
    cal = load_json("r11_calib.json")
    jobs = [(ta, loe, w, cal[tkey(ta)]) for ta in tas for loe in LOES for w in ("empirical", "corrected")]
    rows = []
    with Pool(par) as p:
        for ta, loe, w, b, kb in p.imap_unordered(_bound_job, jobs):
            log(f"LP T_a={ta} LoE={loe} {w}: {b:.3f} m at t={kb * DT:.2f} s")
            rows.append({"T_anchor_s": ta, "loe": loe, "margins": w, "fpr_thresholds": 0.01, "eps": EPS,
                         "delta": DELTA, "constraints": "anchor gate + D1 + D_sat (recalibrated at T_a)",
                         "delta_cert_m": round(b, 3), "argmax_t_s": round(kb * DT, 2),
                         "stride_steps": CFG["stride"], "provenance": "physics_model"})
    rows.sort(key=lambda r: (r["T_anchor_s"], r["margins"], -r["loe"]))
    write_csv("r11_bound.csv", rows)


def dcert():
    out = {}
    for r in read_csv("r11_bound.csv"):
        if r["margins"] == "corrected":
            k = tkey(float(r["T_anchor_s"]))
            out[k] = max(out.get(k, 0.0), float(r["delta_cert_m"]))
    return out


# ------------------------------------------------------------------ marginals
def marg(tas):
    z = {}
    for i, ta in enumerate(tas):
        n = CFG["n_marg"]; s = OFF + 131001 + 10 * i
        env = simulate(n, s, w20=RP.W_HI, gnss=False, fault=False, anchor=ta)
        gn = simulate(n, s + 1, env_on=False, fault=False, anchor=ta)
        fa = simulate(n, s + 2, env_on=False, gnss=False, anchor=ta)
        k = tkey(ta).replace(".", "p")
        z[f"env_{k}"] = env["maxdev"]
        z[f"gnss_{k}"] = gn["maxdev"]; z[f"gnss_out_{k}"] = gn["outage_any"]
        z[f"fault_{k}"] = fa["maxdev"]; z[f"fault_loe_{k}"] = fa["loe_any"]
        log(f"marginals T_a={ta}: p99 env {np.quantile(env['maxdev'], .99):.2f}, "
            f"gnss {np.quantile(gn['maxdev'], .99):.2f} (in scope {np.quantile(gn['maxdev'][~gn['outage_any']], .99):.2f}), "
            f"fault {np.quantile(fa['maxdev'], .99):.2f} (in scope {np.quantile(fa['maxdev'][~fa['loe_any']], .99):.2f}) m")
    np.savez(OUT / "r11_marginals.npz", **z)


def tails(ta, scope):
    z = np.load(OUT / "r11_marginals.npz"); k = tkey(ta).replace(".", "p")
    g, f, e = z[f"gnss_{k}"], z[f"fault_{k}"], z[f"env_{k}"]
    if scope == "in_scope":
        g = g[~z[f"gnss_out_{k}"]]; f = f[~z[f"fault_loe_{k}"]]
    return cp_tails([g, f, e]), (len(g), len(f), len(e))


# ------------------------------------------------------------------ floor
def floor(tas):
    dc = dcert(); rows = []
    for ta in tas:
        for scope in ("in_scope", "all"):
            U, ns = tails(ta, scope)
            for m in M_GRID:
                s_av = m - dc[tkey(ta)]
                p = pbar_union_cp(U, s_av)
                b = min(1.0, p + EPS)
                rows.append({"T_anchor_s": ta, "scope": scope, "m": m, "delta_cert_m": round(dc[tkey(ta)], 3),
                             "s_available_m": round(s_av, 3), "pbar_union_cp": round(p, 6), "eps": EPS,
                             "bound": round(b, 6), "f_cert": round(1 - b, 6),
                             "n_gnss": ns[0], "n_fault": ns[1], "n_env": ns[2]})
    write_csv("r11_floor.csv", rows)
    for r in rows:
        if r["scope"] == "in_scope":
            log(f"floor T_a={r['T_anchor_s']} m={r['m']:g}: f = {r['f_cert']:.4f} (slack {r['s_available_m']} m)")


# ------------------------------------------------------------------ held-out attackers
CAL = {}


def cal_for(ta):
    if tkey(ta) not in CAL:
        c = load_json("r11_calib.json")[tkey(ta)]
        CAL[tkey(ta)] = {"stack": {float(f): v for f, v in c["stack"].items()},
                         "single": {float(f): v for f, v in c["stack"].items()}, "anchor": c["anchor"]}
    return CAL[tkey(ta)]


def stealth(o, cal, fpr):
    """Full stack + anchor gate + saturation alarm (the revised stack), thresholds at T_a."""
    return ~(alarms(o, cal["stack"][fpr], STACK) | (o["SA"] > cal["anchor"]) | o["sat"])


RP.stealth_mask = lambda o, cal, stack_name, fpr: stealth(o, cal, fpr)   # every CEM call sees the revised stack


def _attack_job(a):
    ta, fam, fpr, h = a
    J, u = RP.cem(fam, "ALL", fpr, cal_for(ta), OFF + 132000 + h, gens=CFG["gens"], K=CFG["k"], anchor=ta)
    return ta, fam, fpr, OFF + 132000 + h, J, [float(x) for x in u]


def attack(tas, par):
    jobs = []
    h = 0
    for ta in tas:
        for fpr in OPS:
            for fam in FAMS:
                for _ in range(CFG["cem_seeds"]):
                    jobs.append((ta, fam, fpr, h)); h += 1
    rows = []
    with Pool(par) as p:
        for ta, fam, fpr, seed, J, u in p.imap_unordered(_attack_job, jobs):
            rows.append({"T_anchor_s": ta, "family": fam, "fpr": fpr, "seed": seed, "J_train": round(J, 4),
                         "params": json.dumps([round(x, 5) for x in u])})
            log(f"attacker T_a={ta} {fam} fpr={fpr} seed={seed}: J={J:.3f} ({len(rows)}/{len(jobs)})")
    rows.sort(key=lambda r: (r["T_anchor_s"], r["fpr"], r["family"], r["seed"]))
    write_csv("r11_heldout.csv", rows)


# ------------------------------------------------------------------ evaluation
def _eval_job(a):
    ta, fam, fpr, seed, u, floors, dc = a
    cal = cal_for(ta); rows = []
    for wi, (wname, (wl, wh)) in enumerate(WINDS):
        s = OFF + 1330000 + 10 * (seed % 10000) + wi
        o, oa, ob = RP.run_attack(fam, u, CFG["n_eval"], s, wl=wl, wh=wh, anchor=ta)
        st = stealth(o, cal, fpr)
        insc = ~o["outage_any"] & ~o["loe_any"]
        for scope, mask in (("in_scope", st & insc), ("all", st), ("out_of_scope", st & ~insc)):
            n = int(st.size if scope == "all" else (insc.sum() if scope == "in_scope" else (~insc).sum()))
            adv = float(oa["maxdev"][mask].max()) if mask.any() else 0.0
            ex = (o["maxdev"] - oa["maxdev"] - ob["maxdev"])[mask]
            for m in M_GRID:
                bnd = floors[(scope if scope != "out_of_scope" else "all", m)]
                k = int((o["maxdev"][mask] > m).sum())
                rows.append({"T_anchor_s": ta, "family": fam, "fpr": fpr, "seed": seed, "wind": wname,
                             "scope": scope, "m": m, "n": n, "n_undetected": int(mask.sum()),
                             "k_fail_undetected": k, "rate": round(k / max(n, 1), 6), "bound": bnd,
                             "p_violation": float(binom.sf(k - 1, n, bnd)) if (k > 0 and n > 0) else 1.0,
                             "adv_max_m": round(adv, 3), "delta_cert_m": dc,
                             "adv_within_cert": int(adv <= dc + 1e-9),
                             "superposition_max_excess_m": round(float(ex.max()) if ex.size else 0.0, 6),
                             "provenance": "sim"})
    return rows


def evaluate(par):
    dc = dcert()
    fl = {}
    for r in read_csv("r11_floor.csv"):
        fl.setdefault(tkey(float(r["T_anchor_s"])), {})[(r["scope"], float(r["m"]))] = float(r["bound"])
    held = read_csv("r11_heldout.csv")
    jobs = [(float(h["T_anchor_s"]), h["family"], float(h["fpr"]), int(h["seed"]), json.loads(h["params"]),
             fl[tkey(float(h["T_anchor_s"]))], dc[tkey(float(h["T_anchor_s"]))]) for h in held]
    rows = []
    with Pool(par) as p:
        for i, rr in enumerate(p.imap_unordered(_eval_job, jobs)):
            rows += rr
            log(f"evaluated {i + 1}/{len(jobs)} attackers")
    for scope in ("in_scope", "all"):                 # one Holm family per scope; out_of_scope is descriptive
        rv = [r for r in rows if r["scope"] == scope]
        for r, x in zip(rv, RP.holm([r["p_violation"] for r in rv])):
            r["p_holm"] = round(float(x), 6); r["violation"] = int(x < 0.05)
    for r in rows:
        r["p_violation"] = round(r["p_violation"], 6)
        r.setdefault("p_holm", ""); r.setdefault("violation", "")
    rows.sort(key=lambda r: (r["T_anchor_s"], r["scope"], r["fpr"], r["family"], r["seed"], r["wind"], r["m"]))
    write_csv("r11_soundness.csv", rows)


# ------------------------------------------------------------------ summary
def summary(tas):
    cal = load_json("r11_calib.json"); dc = dcert()
    fl = read_csv("r11_floor.csv"); so = read_csv("r11_soundness.csv") if (OUT / "r11_soundness.csv").exists() else []
    old = {tkey(float(r["T_anchor_s"])): float(r["delta_cert_corrected_m"])
           for r in csv.DictReader((RP.RES / "r10_bound_conf.csv").open()) if r["loe"] in ("1.0", "1")}
    S = {"config": {**CFG, "eps": EPS, "delta": DELTA, "ops": OPS, "quick": OFF != 0}}
    for ta in tas:
        k = tkey(ta); c = cal[k]
        d = {"delta_cert_recalibrated_m": dc.get(k), "delta_cert_paper_m": old.get(k),
             "anchor_gate_threshold": c["anchor"], "benign_no_alarm_1pct": c["benign_no_alarm_1pct"],
             "sat_alarm_benign": c["sat_alarm_benign"], "frac_missions_in_proof_scope": c["frac_in_scope"],
             "floor": {r["scope"]: {} for r in fl if tkey(float(r["T_anchor_s"])) == k}}
        for r in fl:
            if tkey(float(r["T_anchor_s"])) == k:
                d["floor"][r["scope"]][r["m"]] = float(r["f_cert"])
        rs = [r for r in so if tkey(float(r["T_anchor_s"])) == k]
        for scope in ("in_scope", "all", "out_of_scope"):
            x = [r for r in rs if r["scope"] == scope]
            if not x:
                continue
            cells = {(r["family"], r["fpr"], r["seed"], r["wind"]): r for r in x}
            inf = [r for r in x if float(r["bound"]) < 1.0]
            d[f"test_{scope}"] = {
                "tests": len(x), "informative_tests": len(inf),
                "holm_violations": sum(int(r["violation"] or 0) for r in x) if scope != "out_of_scope" else None,
                "tests_with_any_undetected_failure": sum(int(r["k_fail_undetected"]) > 0 for r in inf),
                "undetected_missions": sum(int(c_["n_undetected"]) for c_ in cells.values()),
                "max_adv_m": max(float(c_["adv_max_m"]) for c_ in cells.values()),
                "cells_adv_within_cert": f"{sum(int(c_['adv_within_cert']) for c_ in cells.values())}/{len(cells)}",
                "max_rate_over_bound": max((float(r["rate"]) / float(r["bound"]) for r in inf), default=None),
                "max_superposition_excess_m": max(float(c_["superposition_max_excess_m"]) for c_ in cells.values())}
        S[k] = d
    (OUT / "r11_summary.json").write_text(json.dumps(S, indent=1))
    print(json.dumps(S, indent=1))


def main():
    global OFF, OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", nargs="+", default=["all"],
                    choices=["calib", "bound", "marg", "floor", "attack", "eval", "summary", "all"])
    ap.add_argument("--ta", nargs="+", type=float, default=[1.0, 0.5])
    ap.add_argument("--par", type=int, default=4)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default="r11", help="output subdirectory of the results directory (default r11)")
    a = ap.parse_args()
    OUT = OUT.parent / a.out
    if a.quick:
        OFF = 5000
        CFG.update(n_cal=4000, n_marg=1500, n_eval=300, cem_seeds=1, gens=3, k=8, stride=100)
    OUT.mkdir(parents=True, exist_ok=True)
    st = ["calib", "bound", "marg", "floor", "attack", "eval", "summary"] if "all" in a.stage else a.stage
    log(f"stages {st}, T_a {a.ta}, par {a.par}, config {CFG}, out {OUT}")
    for s in st:
        {"calib": lambda: calib(a.ta), "bound": lambda: bound(a.ta, a.par), "marg": lambda: marg(a.ta),
         "floor": lambda: floor(a.ta), "attack": lambda: attack(a.ta, a.par), "eval": lambda: evaluate(a.par),
         "summary": lambda: summary(a.ta)}[s]()
        log(f"stage {s} done")


if __name__ == "__main__":
    main()
