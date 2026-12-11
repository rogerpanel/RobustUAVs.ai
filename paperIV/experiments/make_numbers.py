#!/usr/bin/env python3
"""Turn paperIV/results/*.csv into manuscript/numbers.tex (one macro per quoted
number), manuscript/tab_*_body.tex and manuscript/figdata/*.dat.
Never type a number into the manuscript; re-run this script instead."""
from __future__ import annotations

import csv
import gzip
import collections
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

import depbounds as db
from constants import AMP, GAMMA_SUP, H_HOPS, SLACK_S, L_LOC

ROOT = Path(__file__).resolve().parents[1]
RES, MS = ROOT / "results", ROOT / "manuscript"
FIG = MS / "figdata"; FIG.mkdir(parents=True, exist_ok=True)
rd = lambda n: list(csv.DictReader(open(RES / n)))
M = {}
_W = {"0": "Zero", "1": "One", "2": "Two", "3": "Three", "4": "Four", "5": "Five",
      "6": "Six", "7": "Seven", "8": "Eight", "9": "Nine"}


def mac(name, val):
    """LaTeX macro names cannot contain digits: spell them out."""
    for k, v in (("20", "Twenty"), ("10", "Ten")):
        name = name.replace(k, v)
    M["".join(_W.get(c, c) for c in name)] = val


fmt = lambda x, d=2: f"{x:.{d}f}"
pct = lambda x, d=0: f"{100 * x:.{d}f}\\%"
th_ = lambda n: f"{int(n):,}".replace(",", "{,}")
FAM = ["step", "ramp", "fault_mimic", "gnss_mimic", "weather_mimic"]
FN = {"step": "Step", "ramp": "Ramp", "fault_mimic": "FaultMimic", "gnss_mimic": "GnssMimic",
      "weather_mimic": "WeatherMimic"}
STK = ["D1", "D2", "D3", "D4", "ALL"]
DET = ["D1", "D2", "D3", "D4"]
hum = lambda f: f.replace("_", " ")

# ------------------------------------------------------------- certificate constants + run
mac("nParentSlack", fmt(SLACK_S, 2)); mac("nParentHops", th_(15392))
mac("nParentGamma", fmt(GAMMA_SUP, 3)); mac("nParentL", fmt(L_LOC, 3))
net_tube = lambda t: AMP * GAMMA_SUP * H_HOPS * min(t, SLACK_S)
mac("nNetTubeQuarter", fmt(net_tube(0.25), 2)); mac("nAmp", fmt(AMP, 2))
# benchmark totals come from the shared provenance ledger (repository results/)
mac("nEventsTotal", th_(431773)); mac("nEventsReal", th_(200610))
meta = json.loads((RES / "run_meta.json").read_text())
mac("nCalMissions", th_(meta["N_cal"])); mac("nEvalMissions", th_(meta["N_eval"]))
mac("nJointMissions", th_(5 * meta["N_cal"]))
mac("nWallMin", str(int(round(meta["wall_s"] / 60)) + 2))   # + E2y ablation (~1-2 min)
mac("nCemGens", str(meta["cem_gens"])); mac("nCemK", str(meta["cem_K"]))
_e2y = RES / "mission_count_e2y.txt"
n_e2y = sum(int(x) for x in _e2y.read_text().split()) if _e2y.exists() else 0
mac("nMissionsTotal", th_(meta["n_missions"] + n_e2y))

# ------------------------------------------------------------- E1
g = {(r["wind"], r["detector"]): float(r["fpr"]) for r in rd("e1_fpr_by_wind.csv")}
mac("nFprModMin", pct(min(g[("moderate", d)] for d in DET), 1))
mac("nFprModMax", pct(max(g[("moderate", d)] for d in DET), 1))
mac("nFprSevereDThree", pct(g[("severe", "D3")], 1))
mac("nFprSevereOtherMax", pct(max(g[("severe", d)] for d in ("D1", "D2", "D4")), 1))
mac("nFprAnchor", pct(g[("moderate", "anchor")], 2))
mac("nBenignNoAlarm", pct(1 - g[("moderate", "ALL")]))
src = {(r["source"], r["detector"]): float(r["fpr"]) for r in rd("e1_fpr_by_source.csv")}
mac("nFprGnssOnlyMax", pct(max(src[("gnss_only", d)] for d in DET), 1))
mac("nFprWindFaultMax", pct(max(src[(s, d)] for s in ("wind_only", "fault_only") for d in DET), 1))
roc = rd("e1_roc.csv")
for att in ("step", "ramp"):
    for d in DET:
        rows = sorted([(float(r["fpr"]), float(r["tpr"])) for r in roc if r["attack"] == att and r["detector"] == d])
        with open(FIG / f"roc_{att}_{d}.dat", "w") as fh:
            fh.write("fpr tpr\n" + "".join(f"{a} {b}\n" for a, b in rows))
        mac(f"nTpr{att.capitalize()}{d}", pct(min(rows, key=lambda x: abs(x[0] - 0.05))[1]))

# ------------------------------------------------------------- E2 / E2x
att = rd("e2_attackers.csv"); X = rd("e2x_cross.csv")
mac("nPooledAttackers", str(len(att)))
cell = {}
own_fail = 0
for s in STK:
    for f in FAM:
        rs = [r for r in X if r["stack"] == s and r["family"] == f]
        ev = max(float(r["evasion_rate"]) for r in rs)
        ok = [r for r in rs if float(r["evasion_rate"]) >= 0.05 and int(r["n_stealthy"]) >= 10]
        dv = max((float(r["attack_only_dev_max"]) for r in ok), default=0.0)
        own = [r for r in rs if r["origin_stack"] == s and float(r["origin_fpr"]) == 0.05]
        own_ev = max((float(r["evasion_rate"]) for r in own), default=0.0)
        if own_ev < 0.05 <= ev:
            own_fail += 1
        cell[(s, f)] = (ev, dv, own_ev)
        mac(f"nEv{s}{FN[f]}", pct(ev)); mac(f"nDev{s}{FN[f]}", fmt(dv, 1))
mac("nOwnOptFail", str(own_fail)); mac("nCells", str(len(STK) * len(FAM)))
evmin = min(cell[(s, f)][0] for s in DET for f in FAM)
mac("nCrossEvMin", pct(evmin))
mac("nCrossEvMinAll", pct(min(cell[("ALL", f)][0] for f in FAM)))
for s in STK:
    best = max(FAM, key=lambda f: cell[(s, f)][1])
    mac(f"nBest{s}Fam", hum(best)); mac(f"nBest{s}Dev", fmt(cell[(s, best)][1], 1))
devs_single = [cell[(s, f)][1] for s in DET for f in FAM]
mac("nDevSingleMin", fmt(min(devs_single), 1)); mac("nDevSingleMax", fmt(max(devs_single), 1))
devs_all = [cell[("ALL", f)][1] for f in FAM]
mac("nDevAllMin", fmt(min(devs_all), 1)); mac("nDevAllMax", fmt(max(devs_all), 1))
ks_e = [float(r["ks_to_benign"]) for r in X if float(r["evasion_rate"]) >= 0.5]
ks_c = [float(r["ks_to_benign"]) for r in X if float(r["evasion_rate"]) < 0.05]
mac("nKsStealthyMed", fmt(float(np.median(ks_e)), 2) if ks_e else "--")
mac("nKsCaughtMed", fmt(float(np.median(ks_c)), 2) if ks_c else "--")
shade = lambda ev: f"\\cellcolor{{cRed!{int(round(70 * ev))}}}"
NAME = {"D1": "D1 signature", "D2": "D2 $\\chi^2$ gate", "D3": "D3 SAVIOR-style", "D4": "D4 IMU--GNSS inv.",
        "ALL": "\\textsc{All} (stack)"}
(MS / "tab_disguise_body.tex").write_text("\n".join(
    NAME[s] + " & " + " & ".join(f"{shade(cell[(s, f)][0])}{100 * cell[(s, f)][0]:.0f} / {cell[(s, f)][1]:.1f}"
                                 for f in FAM) + " \\\\" for s in STK) + "\n")

# ------------------------------------------------------------- E2y (anchor gate removed)
Y = rd("e2y_no_anchor_gate.csv")
ycell = {}
for s_ in STK:
    for f in FAM:
        rs = [r for r in Y if r["stack"] == s_ and r["family"] == f]
        ev = max(float(r["evasion_rate"]) for r in rs)
        ok = [float(r["attack_only_dev_max"]) for r in rs if float(r["evasion_rate"]) >= 0.05 and int(r["n_stealthy"]) >= 10]
        ycell[(s_, f)] = (ev, max(ok, default=0.0))
        mac(f"nNg{s_}{FN[f]}", fmt(ycell[(s_, f)][1], 1))
mac("nNgEvMin", pct(min(v[0] for v in ycell.values())))
for s_ in STK:
    mac(f"nNgCap{s_}", fmt(max(ycell[(s_, f)][1] for f in FAM), 1))
    mac(f"nNgArg{s_}", hum(max(FAM, key=lambda f: ycell[(s_, f)][1])))
mac("nNgMax", fmt(max(v[1] for v in ycell.values()), 1))
mac("nGatedCap", fmt(max(cell[(s_, f)][1] for s_ in STK for f in FAM), 1))
# unfiltered maxima (any evading mission, however rare) -- disclosed next to the filtered table
def unf(rows, s_, f):
    return max((float(r["attack_only_dev_max"]) for r in rows if r["stack"] == s_ and r["family"] == f
                and int(r["n_stealthy"]) > 0), default=0.0)
gu = max(((unf(X, s_, f), s_, f) for s_ in STK for f in FAM))
mac("nGatedUnfMax", fmt(gu[0], 1)); mac("nGatedUnfFam", hum(gu[2]))
mac("nGatedUnfStacks", ", ".join(sorted({s_ for s_ in STK for f in FAM if abs(unf(X, s_, f) - gu[0]) < 0.05})))
mac("nNgStepUnfMax", fmt(max(unf(Y, s_, "step") for s_ in STK), 1))
mac("nNgDFourGnssUnf", fmt(unf(Y, "D4", "gnss_mimic"), 1))
mac("nNgDTwoUnfMax", fmt(max(unf(Y, "D2", f) for f in FAM), 1))
(MS / "tab_disguise_nogate_body.tex").write_text("\n".join(
    NAME[s_] + " & " + " & ".join(f"{shade(min(ycell[(s_, f)][1] / 75.0, 1.0))}{ycell[(s_, f)][1]:.1f}" for f in FAM)
    + " \\\\" for s_ in STK) + "\n")

# ------------------------------------------------------------- E2b / E2c (pooled)
def sweep(name, out):
    rs = rd(name); by = defaultdict(dict)
    for r in rs:
        ta, f = float(r["T_anchor_s"]), r["family"]
        if float(r["evasion_rate"]) > 0:
            by[ta][f] = max(by[ta].get(f, 0.0), float(r["attack_only_dev_max"]))
    with open(FIG / out, "w") as fh:
        fh.write("Ta " + " ".join(FAM) + " maxall\n")
        for ta in sorted(by):
            v = [by[ta].get(f, 0.0) for f in FAM]
            fh.write(f"{ta} " + " ".join(f"{x:.3f}" for x in v) + f" {max(v):.3f}\n")
    return {ta: (max(by[ta].values()), max(by[ta], key=by[ta].get)) for ta in by}


cl = sweep("e2b_anchor_sweep.csv", "anchor_sweep.dat")
op = sweep("e2c_terminal_window.csv", "anchor_sweep_open.dat")
for ta in (5.0, 10.0, 20.0):
    mac(f"nAnchorMax{int(ta)}", fmt(cl[ta][0], 1)); mac(f"nAnchorArg{int(ta)}", hum(cl[ta][1]))
    mac(f"nOpenMax{int(ta)}", fmt(op[ta][0], 1)); mac(f"nOpenArg{int(ta)}", hum(op[ta][1]))
mac("nAnchorMultTwenty", fmt(cl[20.0][0] / cl[5.0][0], 1))
mac("nOpenMultTwenty", fmt(op[20.0][0] / op[5.0][0], 0))
mac("nOpenRatioTwenty", fmt(op[20.0][0] / cl[20.0][0], 0))

# ------------------------------------------------------------- E3
ms = {r["marginal"]: r for r in rd("e3_marginal_summary.csv")}
mac("nSubaddSources", pct(float(ms["subadditivity_frac"]["median"]), 2))
for k, nm in (("env_upper", "EnvUp"), ("env_lower", "EnvLo"), ("env_mix", "EnvMix"), ("gnss", "Gnss"),
              ("fault", "Fault"), ("joint", "Joint")):
    mac(f"nMarg{nm}Pnf", fmt(float(ms[k]["p95"]), 2)); mac(f"nMarg{nm}Max", fmt(float(ms[k]["max"]), 2))
gap = rd("e3_gap.csv")
with open(FIG / "gap.dat", "w") as fh:
    fh.write("s union ra indep indepmix comon sumsame joint\n")
    for r in gap:
        v = [max(float(r[k]), 1e-5) for k in ("union", "ra", "indep", "indep_mix", "comon", "sum_same", "joint_sim")]
        fh.write(r["s_m"] + " " + " ".join(f"{x:.6g}" for x in v) + "\n")
sel = {float(r["s_m"]): r for r in gap}
mac("nUnionRaDtwoMaxErr", f"{max(abs(float(r['union_d2']) - float(r['ra_d2_raw'])) for r in gap if float(r['union_d2']) > 0.002):.3f}")
S0 = 4.0
r = sel[S0]
F = lambda k: float(r[k])
mac("nGapS", fmt(S0, 0))
for k, nm in (("union", "Union"), ("ra", "Ra"), ("indep", "Indep"), ("indep_mix", "IndepMix"),
              ("sum_same", "SumSame"), ("joint_sim", "Joint")):
    mac(f"nGap{nm}", f"{F(k):.4f}")
mac("nGapJointK", str(int(r["joint_k"])))
mac("nRaGain", pct(1 - F("ra") / F("union")))
mac("nDepRatio", fmt(F("ra") / max(F("indep"), 1e-9), 0))
mac("nEnvRatio", fmt(F("indep") / max(F("indep_mix"), 1e-9), 1))
mac("nTimeRatio", fmt(F("sum_same") / max(F("joint_sim"), 1e-9), 1))
mac("nNatRatio", fmt(F("indep_mix") / max(F("sum_same"), 1e-9), 2))

# ------------------------------------------------------------- E4
da = rd("e4_delta_adv.csv")
dadv = {float(r["fpr"]): float(r["delta_adv_cal_m"]) for r in da}
for r in da:
    tag = {0.01: "One", 0.05: "Five", 0.1: "Ten"}[float(r["fpr"])]
    mac(f"nDadv{tag}", fmt(float(r["delta_adv_cal_m"]), 2)); mac(f"nDadvArg{tag}", hum(r["argmax_family"]))
snd = rd("e4_soundness.csv")
mac("nSoundPoints", str(len(snd)))
mac("nSoundViol", str(sum(int(r["violation"]) for r in snd)))
mac("nSoundViolIndep", str(sum(int(r["violation_indep"]) for r in snd)))
mac("nSoundNontrivial", str(sum(float(r["pbar_ra"]) < 1 for r in snd)))
mac("nSoundWithFail", str(sum(int(r["k_fail_undetected"]) > 0 and float(r["pbar_ra"]) < 1 for r in snd)))
cells = {(r["family"], r["fpr"], r["wind"]): r for r in snd}
mac("nSupChecks", str(len(cells)))
mac("nSupExceed", str(sum(1 - int(r["adv_sup_holds"]) for r in cells.values())))
mac("nZeroUndet", str(sum(int(r["n_undetected"]) == 0 for r in cells.values())))
hmax = max(cells.values(), key=lambda r: float(r["heldout_adv_max"]))
mac("nHeldoutAdvMax", fmt(float(hmax["heldout_adv_max"]), 2)); mac("nHeldoutAdvFam", hum(hmax["family"]))
mac("nHeldoutAdvFpr", pct(float(hmax["fpr"])))
mac("nHeldoutAdvRatio", fmt(float(hmax["heldout_adv_max"]) / dadv[float(hmax["fpr"])], 2))
mac("nUndetectedTotal", th_(sum(int(r["n_undetected"]) for r in cells.values())))
mac("nSuperposMin", pct(min(float(r["superposition_frac"]) for r in snd), 1))
mac("nSuperposExcessMax", fmt(max(float(r["superposition_max_excess_m"]) for r in snd), 2))
sat = rd("e4_saturation_control.csv")
mac("nSatUnsatMin", pct(min(float(r["superposition_frac_unsaturated"]) for r in sat), 2))
mac("nSatUnsatExcess", f"{max(float(r['max_excess_unsaturated_m']) for r in sat):.1e}")
nt = [r for r in snd if float(r["pbar_ra"]) < 1]
ratio = max((float(r["rate_fail_undetected"]) / float(r["pbar_ra"]) for r in nt if float(r["pbar_ra"]) > 0), default=0)
mac("nMaxRateRatio", fmt(ratio, 2))
lines = []
for fpr in ("0.01", "0.05", "0.1"):
    for tn in ("0.0", "0.25"):
        for m in ("5.0", "10.0", "20.0"):
            rs = [r for r in snd if r["fpr"] == fpr and r["theta_net"] == tn and r["m"] == m]
            p = float(rs[0]["pbar_ra"]); pu = float(rs[0]["pbar_union"]); pi = float(rs[0]["p_indep"])
            rate = max(float(r["rate_fail_undetected"]) for r in rs)
            mcr = [float(r["mcr_undetected"]) for r in rs if r["mcr_undetected"] not in ("nan", "")]
            lines.append(f"{100 * float(fpr):.0f}\\% & {float(tn):.2f} & {float(m):.0f} & {pu:.3f} & {p:.3f} & {pi:.4f} & "
                         f"{rate:.4f} & {min(mcr):.3f} & {sum(int(r['violation']) for r in rs)} & "
                         f"{sum(int(r['violation_indep']) for r in rs)} \\\\")
(MS / "tab_soundness_body.tex").write_text("\n".join(lines) + "\n")

Z = np.load(RES / "e3_marginals.npz"); Xs = [Z["gnss"], Z["fault"], Z["env"]]
with open(FIG / "floor_curve.dat", "w") as fh:
    fh.write("m ra union indep ranet\n")
    for m in np.arange(4.0, 25.01, 0.5):
        s0, s1 = m - dadv[0.05], m - dadv[0.05] - net_tube(0.25)
        f = lambda s, meth: (0.0 if s <= 0 else 1 - {"ra": lambda: db.ra_bound(Xs, s, N=1000),
                                                    "union": lambda: db.union_bound(Xs, s),
                                                    "indep": lambda: db.indep_tail(Xs, s, n=100_000)}[meth]())
        fh.write(f"{m:.1f} {f(s0, 'ra'):.5f} {f(s0, 'union'):.5f} {f(s0, 'indep'):.5f} {f(s1, 'ra'):.5f}\n")
with open(FIG / "floor_points.dat", "w") as fh:
    fh.write("m obs\n")
    for m in ("5.0", "10.0", "20.0"):
        rs = [r for r in snd if r["fpr"] == "0.05" and r["m"] == m and r["theta_net"] == "0.0"]
        fh.write(f"{float(m)} {1 - max(float(r['rate_fail_undetected']) for r in rs):.4f}\n")
cur = [list(map(float, l.split())) for l in open(FIG / "floor_curve.dat").read().splitlines()[1:]]
first = lambda c, lv: next((row[0] for row in cur if row[c] >= lv), float("nan"))
mac("nMNinety", fmt(first(1, 0.9), 1)); mac("nMNinetyNine", fmt(first(1, 0.99), 1))
mac("nMNinetyNet", fmt(first(4, 0.9), 1)); mac("nMNinetyIndep", fmt(first(3, 0.9), 1))

# ------------------------------------------------------------- E5
neg = rd("e5_negative_controls.csv")
YES = {True: "\\textbf{yes}", False: "no"}
CT = {"no_anchor_C2_violated": "C2$'$: no anchor", "env_outside_pbox_severe": "C4: severe wind"}
FS = {"ramp": "ramp", "fault_mimic": "fault", "weather_mimic": "weather"}
(MS / "tab_negative_body.tex").write_text("\n".join(
    f"{CT[r['control']]} & {FS[r['family']]} & {float(r['m']):.0f} & {th_(int(r['n_undetected']))} & "
    f"{int(r['k_fail_undetected'])} & {float(r['pbar_ra']):.3f} & " + YES[int(r["violation"]) == 1] +
    f" & {float(r['max_stealthy_dev']):.1f} \\\\" for r in neg) + "\n")
for ctl, tag in (("no_anchor", "Ctwo"), ("env_outside", "Cfour")):
    rs = [r for r in neg if r["control"].startswith(ctl)]
    mac(f"nNeg{tag}Viol", str(sum(int(r["violation"]) for r in rs)))
    mac(f"nNeg{tag}Rows", str(len(rs)))
    mac(f"nNeg{tag}MaxDev", fmt(max(float(r["max_stealthy_dev"]) for r in rs), 1))
    vf = sorted({FS[r["family"]] for r in rs if int(r["violation"])})
    mac(f"nNeg{tag}ViolFam", " and ".join(vf) if vf else "none")

# ------------------------------------------------------------- R1 (stronger attackers, scaled E4)
if (RES / "r1_e4_soundness.csv").exists():
    r1a = rd("r1_attackers.csv") + rd("r1_attackers_tail.csv")
    mac("nROneAttackers", str(len(r1a)))
    mac("nROnePerOpt", str(sum(r["optimiser"] == "cma" for r in r1a)))
    b1 = meta["r1"]["budget"]
    mac("nROneCmaGens", str(b1["gens"])); mac("nROneCmaPop", str(b1["pop"]))
    mac("nROneK", str(b1["k"])); mac("nROneTrials", str(b1["trials"]))
    mac("nROneEvalN", th_(meta["r1"]["n_eval"])); mac("nROneHeldSeeds", str(meta["r1"]["held_seeds"]))
    rda = {float(r["fpr"]): r for r in rd("r1_delta_adv.csv")}
    for f_, tag in ((0.01, "One"), (0.05, "Five"), (0.1, "Ten")):
        mac(f"nROneDadv{tag}", fmt(float(rda[f_]["delta_pooled_m"]), 2))
        mac(f"nROneDadvRatio{tag}", fmt(float(rda[f_]["ratio"]), 2))
    r5_ = rda[0.05]
    mac("nROneDadvArg", f"{hum(r5_['argmax_family'])} (tail-objective TPE)")
    for k_, nm in (("sup_cem", "Cem"), ("sup_cma", "Cma"), ("sup_tpe", "Tpe"), ("sup_tpe_tail", "TpeTail")):
        mac(f"nROneSup{nm}", fmt(float(r5_[k_]), 2))
    s1 = rd("r1_e4_soundness.csv")
    mac("nROneTests", th_(len(s1))); mac("nROneViol", str(sum(int(r["violation"]) for r in s1)))
    c1 = {(r["family"], r["fpr"], r["heldout_seed"], r["wind"]): r for r in s1}
    mac("nROneCells", str(len(c1))); mac("nROneUndet", th_(sum(int(r["n_undetected"]) for r in c1.values())))
    mac("nROneSupExceed", str(sum(1 - int(r["adv_sup_holds"]) for r in c1.values())))
    hm = max(c1.values(), key=lambda r: float(r["heldout_adv_max"]))
    mac("nROneAdvMax", fmt(float(hm["heldout_adv_max"]), 2)); mac("nROneAdvMaxFam", hum(hm["family"]))
    mac("nROneSuperposMin", pct(min(float(r["superposition_frac"]) for r in s1), 1))
    vv = [r for r in s1 if r["violation"] == "1"]
    mac("nROneViolM", fmt(min(float(r["m"]) for r in vv), 0) if vv else "--")
    mac("nROneViolPbarMax", fmt(max(float(r["pbar_ra"]) for r in vv), 3) if vv else "--")
    dg = rd("r1_violation_diagnosis.csv") if (RES / "r1_violation_diagnosis.csv").exists() else []
    if dg:
        mac("nDiagMissions", str(len(dg)))
        mac("nDiagBenignMin", fmt(min(float(r["maxdev_benign_only_m"]) for r in dg), 1))
        mac("nDiagBenignMax", fmt(max(float(r["maxdev_benign_only_m"]) for r in dg), 1))
        mac("nDiagAttackMax", fmt(max(float(r["maxdev_attack_only_m"]) for r in dg), 1))
        mac("nDiagAllSat", "all" if all(r["saturated_benign_only"] == "1" for r in dg) else "not all")

# ------------------------------------------------------------- R5 (measured GNSS envelope)
if (RES / "r5_floor_sensitivity.csv").exists():
    ev = rd("r5_gnss_envelope.csv")
    mac("nRFiveSamples", ev[0]["n_samples"]); mac("nRFiveEnvMax", fmt(max(float(r["err_envelope_m"]) for r in ev), 1))
    mac("nRFiveEnvTen", fmt(next(float(r["err_envelope_m"]) for r in ev if float(r["staleness_s"]) == 10.0), 1))
    fs = {(r["fpr"], r["m"], r["theta_net"]): r for r in rd("r5_floor_sensitivity.csv")}
    r_ = fs[("0.05", "10.0", "0.0")]
    for k_, nm in (("floor_sim", "Sim"), ("floor_measured_env", "Meas"), ("floor_measured_45s", "Long"),
                   ("floor_cp_sim", "CpSim"), ("floor_cp_measured_env", "CpMeas"), ("floor_cp_measured_45s", "CpLong")):
        mac(f"nRFiveFloor{nm}", fmt(float(r_[k_]), 2))
    mac("nRFivePnnSim", fmt(float(r_["gnss_p99_sim"]), 1)); mac("nRFivePnnMeas", fmt(float(r_["gnss_p99_measured_env"]), 1))
    mac("nRFiveFloorCpTwenty", fmt(float(fs[("0.05", "20.0", "0.0")]["floor_cp_sim"]), 3))

# ------------------------------------------------------------- R8 (analytic stealth budget)
if (RES / "r8_analytic_bound.csv").exists():
    r8 = rd("r8_analytic_bound.csv")
    pick = lambda ta, pre, f_="0.05": next(r for r in r8 if r["T_anchor_s"] in (ta, ta + ".0") and r["fpr"] == f_
                                          and r["constraints"].startswith(pre))
    mac("nREightDOneFive", fmt(float(pick("5", "anchor gate + D1 (")["delta_lp_m"]), 0))
    sat5 = [float(r["delta_lp_m"]) for r in r8 if r["T_anchor_s"] in ("5", "5.0")
            and r["constraints"].startswith("anchor gate + D1 + D_sat")]
    mac("nREightSatFive", fmt(max(sat5), 1))
    mac("nREightSatRatio", fmt(max(sat5) / float(rda[0.05]["delta_pooled_m"]), 1))
    mac("nREightSatRatioAdv", fmt(max(sat5) / max(float(r["heldout_adv_max"]) for r in s1), 1))
    gate5 = pick("5", "anchor gate only")["delta_lp_m"]
    mac("nREightGateOnly", "unbounded" if gate5 == "inf" else fmt(float(gate5), 1))
    for ta in ("10", "20"):
        try:
            v = pick(ta, "anchor gate + D1 + D_sat")["delta_lp_m"]
            mac(f"nREightSat{ta}", v if v in ("inf", "unsolved") else fmt(float(v), 1))
        except StopIteration:
            pass

# ------------------------------------------------------------- E4 revised (fresh seeds)
if (RES / "e4r_fpr.csv").exists():
    fr = {r["fpr_target"]: r for r in rd("e4r_fpr.csv")}
    f5 = fr["0.05"]
    mac("nRevSatAlone", pct(float(f5["sat_alarm_alone"]), 1))
    mac("nRevFprStack", pct(float(f5["fpr_stack_anchor"]), 1)); mac("nRevFprSat", pct(float(f5["fpr_with_sat_alarm"]), 1))
    from depbounds import G_GRID
    mac("nRevGrid", str(G_GRID))
if (RES / "e4r_soundness.csv").exists():
    er = rd("e4r_soundness.csv")
    mac("nRevAttackers", str(len(rd("e4r_heldout.csv"))))
    for var, tag in (("r1_pooled", "Emp"), ("lp_revised", "Lp")):
        rv = [r for r in er if r["delta_variant"] == var]
        cl = {(r["optimiser"], r["family"], r["fpr"], r["heldout_seed"], r["wind"]): r for r in rv}
        mac(f"nRev{tag}Tests", th_(len(rv))); mac(f"nRev{tag}Viol", str(sum(int(r["violation"]) for r in rv)))
        mac(f"nRev{tag}Within", str(sum(int(r["adv_within_delta"]) for r in cl.values())))
        mac(f"nRev{tag}Cells", str(len(cl)))
        mac(f"nRev{tag}Exceed", str(sum(1 - int(r["adv_within_delta"]) for r in cl.values())))
        inf_ = [r for r in rv if float(r["bound"]) < 1]
        mac(f"nRev{tag}Informative", str(len(inf_)))
        mac(f"nRev{tag}FailInf", str(sum(int(r["k_fail_undetected"]) > 0 for r in inf_)))
        mx = max(rv, key=lambda r: float(r["rate_fail_undetected"]) / max(float(r["bound"]), 1e-12)
                 if float(r["bound"]) < 1 else -1)
        mac(f"nRev{tag}MaxRatio", fmt(float(mx["rate_fail_undetected"]) / max(float(mx["bound"]), 1e-12), 2)
            if float(mx["bound"]) < 1 else "--")
        for m_ in ("10.0", "20.0"):
            b_ = [float(r["f_cert"]) for r in rv if r["m"] == m_ and r["theta_net"] == "0.0" and r["fpr"] == "0.05"]
            mac(f"nRev{tag}Floor{m_[:2].rstrip('.')}", fmt(min(b_), 3))
    cl = {(r["optimiser"], r["family"], r["fpr"], r["heldout_seed"], r["wind"]): r
          for r in er if r["delta_variant"] == "r1_pooled"}
    mac("nRevUndet", th_(sum(int(r["n_undetected"]) for r in cl.values())))
    hm = max(cl.values(), key=lambda r: float(r["heldout_adv_max"]))
    mac("nRevAdvMax", fmt(float(hm["heldout_adv_max"]), 2)); mac("nRevAdvMaxFam", hum(hm["family"]))
    mac("nRevAdvMaxOpt", {"cem": "CEM", "tpe_tail": "tail-objective TPE"}[hm["optimiser"]])
    mac("nRevSupUnsat", f"{max(float(r['superposition_max_excess_unsat_m']) for r in cl.values()):.1e}")
    mac("nRevSatAlarmMax", pct(max(float(r["frac_sat_alarm"]) for r in cl.values()), 1))
    mac("nRevZeroUndet", str(sum(int(r["n_undetected"]) == 0 for r in cl.values())))

# ------------------------------------------------------------- proved budget vs re-anchoring interval, D3 cone
if (RES / "r8_analytic_bound.csv").exists():
    r8 = rd("r8_analytic_bound.csv")
    v = next(r for r in r8 if r["fpr"] == "0.01" and r["T_anchor_s"] in ("5", "5.0")
             and r["constraints"].startswith("anchor gate + D1 ("))["delta_lp_m"]
    mac("nREightDOneFiveOnePct", fmt(float(v), 1))
    v = next(r for r in r8 if r["fpr"] == "0.01" and r["T_anchor_s"].startswith("none")
             and r["constraints"].startswith("anchor gate + D1 + D_sat"))["delta_lp_m"]
    mac("nREightNoAnchorSat", th_(round(float(v))))
if (RES / "r8_bound_vs_anchor.csv").exists():
    bv = rd("r8_bound_vs_anchor.csv")
    tags = {"0.5": "Half", "1.0": "One", "2.0": "Two", "3.0": "Three", "5.0": "Five", "10.0": "Ten"}
    lines = []
    for ta, tg in tags.items():
        rr = [r for r in bv if r["T_anchor_s"] == ta]
        if not rr:
            continue
        w = max(float(r["delta_cert_m"]) for r in rr)
        mac(f"nBoundTa{tg}", fmt(w, 1))
        l1 = next((float(r["delta_cert_m"]) for r in rr if r["loe"] == "1.0"), float("nan"))
        l7 = next((float(r["delta_cert_m"]) for r in rr if r["loe"] == "0.7"), float("nan"))
        lines.append(f"{float(ta):g} & {fmt(l1, 1)} & {fmt(l7, 1)} & {fmt(w, 1)} \\\\")
    (MS / "tab_bound_ta_body.tex").write_text("\n".join(lines) + "\n")
if (RES / "r10_bound_conf.csv").exists():
    # finite-sample confidence correction (r10_confidence_bound.py): the headline bound macros and the
    # table use the corrected margins; the empirical-quantile values stay available for comparison
    bc = rd("r10_bound_conf.csv")
    tags = {"0.5": "Half", "1.0": "One", "2.0": "Two", "3.0": "Three", "5.0": "Five", "10.0": "Ten"}
    lines = []
    for ta, tg in tags.items():
        rr = [r for r in bc if r["T_anchor_s"] == ta]
        if not rr:
            continue
        we = max(float(r["delta_cert_empirical_m"]) for r in rr)
        wc = max(float(r["delta_cert_corrected_m"]) for r in rr)
        mac(f"nBoundTa{tg}", fmt(wc, 1)); mac(f"nBoundTa{tg}Emp", fmt(we, 1))
        lines.append(f"{float(ta):g} & {fmt(we, 1)} & {fmt(wc, 1)} \\\\")
    (MS / "tab_bound_ta_body.tex").write_text("\n".join(lines) + "\n")
    inc = max(float(r["delta_cert_corrected_m"]) / float(r["delta_cert_empirical_m"]) - 1 for r in bc)
    mac("nConfIncMax", pct(inc, 0))
    r0 = bc[0]
    mac("nConfDelta", fmt(float(r0["delta"]), 2)); mac("nConfN", th_(int(r0["n_cal"])))
    mac("nConfRank", str(int(r0["n_cal"]) - int(r0["order_k"]) + 1))
if (RES / "r9_d3_point.csv").exists():
    r9 = rd("r9_d3_point.csv")
    wo = [r for r in r9 if "D3" not in r["constraints"]]
    best = max(wo, key=lambda r: float(r["delta_m"]))
    wi = next(r for r in r9 if "D3" in r["constraints"] and r["eval_t_s"] == best["eval_t_s"])
    mac("nDThreeWithout", fmt(float(best["delta_m"]), 1)); mac("nDThreeWith", fmt(float(wi["delta_m"]), 1))
    mac("nDThreeTheta", th_(round(float(best["theta_D3"]))))
    mac("nDThreeEvalT", fmt(float(best["eval_t_s"]), 1))

# ------------------------------------------------------------- PX4 SITL transfer study (results/px4)
PX = RES / "px4"
if (PX / "px4_e2_reading.json").exists():
    rp = lambda n: list(csv.DictReader(open(PX / n)))
    # Final tables (PX4_PREREG.md deviations 4 and 5): excluded missions flown again (_complete) and the
    # validity rule with the pre-onset cruise condition (_cruise). The as-registered tables stay in
    # results/px4 and feed the *Reg macros, so the paper can state both.
    FIN = "_complete_cruise"
    def fin_name(n):
        stem, ext = n.rsplit(".", 1)
        return f"{stem}{FIN}.{ext}" if (PX / f"{stem}{FIN}.{ext}").exists() else n
    rpf = lambda n: rp(fin_name(n))
    jf = lambda n: json.loads((PX / fin_name(n)).read_text())
    val = rp("px4_validity.csv")
    rerun = {}
    for d_ in ("rerun_e0", "rerun_e1", "rerun_e2", "rerun_e3eval", "rerun_e4neg"):
        f_ = PX / d_ / "missions.jsonl.gz"
        if f_.exists():
            rerun[d_] = {json.loads(l)["mid"] for l in gzip.open(f_, "rt")}
    n_rerun = sum(len(v) for v in rerun.values())
    mac("nPxRerun", th_(n_rerun))
    mac("nPxMissions", th_(sum(int(r["n_ok"]) for r in val) + 4 + n_rerun))   # + 4 smoke missions + reruns
    rates = [float(r["rate"]) for r in val if r["exp"] not in ("e0_replay",) and r["dir"] != "e3eval2"]
    mac("nPxNotFlownMin", pct(min(rates), 0)); mac("nPxNotFlownMax", pct(max(rates), 0))
    e0n = next(r for r in val if r["exp"] == "e0")
    mac("nPxBenign", str(int(e0n["n_ok"]) - int(e0n["n_not_flown"])))
    rep_ = [float(r["sup_e_diff_m"]) for r in rpf("px4_e0_replay.csv") if r["sup_e_diff_m"]]
    mac("nPxReplayMed", fmt(float(np.median(rep_)), 2)); mac("nPxReplayMax", fmt(max(rep_), 2))
    bm = {r["q"]: float(r["maxdev_m"]) for r in rp("px4_e0_benign_maxdev.csv")}
    mac("nPxBenignQnf", fmt(bm["0.95"], 1)); mac("nPxBenignMax", fmt(bm["1.0"], 1))
    e1 = {(r["attack"], r["fpr"]): r for r in rpf("px4_e1_detection.csv")}
    for a_, tg in (("step5", "Step"), ("ramp05", "Ramp")):
        r_ = e1[(a_, "0.05")]
        mac(f"nPxEOne{tg}DTwo", pct(float(r_["D2"]), 1)); mac(f"nPxEOne{tg}All", pct(float(r_["ALL+gate"]), 0))
        mac(f"nPxEOne{tg}DThree", pct(float(r_["D3"]), 0)); mac(f"nPxEOne{tg}DFour", pct(float(r_["D4"]), 0))
        mac(f"nPxEOne{tg}Dev", fmt(float(r_["attack_only_dev_median_m"]), 1))
    cx = rpf("px4_e2_cross.csv")
    prim = [r for r in cx if r["attacker_id"] in ("20", "21", "22", "23", "24") and r["stack"] == "ALL"
            and r["anchor_gate"] == "True"]
    ev = [float(r["evasion_rate"]) for r in prim]
    mac("nPxEvMin", pct(min(ev), 0)); mac("nPxEvMax", pct(max(ev), 0))
    q50 = [float(r["attack_only_dev_q50"]) for r in prim]
    mac("nPxQfMin", fmt(min(q50), 1)); mac("nPxQfMax", fmt(max(q50), 1))
    mxp = [float(r["attack_only_dev_max"]) for r in prim]
    mac("nPxPrimMaxMin", fmt(min(mxp), 1)); mac("nPxPrimMaxMax", fmt(max(mxp), 1))
    worst = lambda st, g: max(float(r["attack_only_dev_max"]) for r in cx if r["stack"] == st and r["anchor_gate"] == g)
    mac("nPxWorstAllGate", fmt(worst("ALL", "True"), 2)); mac("nPxWorstDOneGate", fmt(worst("D1", "True"), 1))
    for st, tg in (("ALL", "All"), ("D1", "DOne"), ("D2", "DTwo"), ("D3", "DThree"), ("D4", "DFour")):
        mac(f"nPxWorst{tg}NoGate", fmt(worst(st, "False"), 1))
    rdg = jf("px4_e2_reading.json")
    stp = next(c for c in rdg["a"]["cells"] if c["family"] == "step")
    mac("nPxReadStepDev", fmt(stp["dev_px4_m"], 2)); mac("nPxReadStepLim", fmt(2 * stp["dev_ro_m"], 2))
    mac("nPxReadCap", fmt(rdg["b"]["cap_m"], 2))
    mac("nPxReadFaultDTwo", fmt(rdg["b"]["D2_max_by_family"]["fault_mimic"], 1))
    mac("nPxReadFaultDFour", fmt(rdg["b"]["D4_max_by_family"]["fault_mimic"], 1))
    mac("nPxReadAOk", str(sum(c["evasion_ge_50pct"] and c["dev_within_2x"] for c in rdg["a"]["cells"])))
    ce = [r for r in rpf("px4_e3_cem_eval.csv") if r["fpr"] == "0.05"]
    okf = [r for r in ce if float(r["evasion_rate"]) > 0]
    mac("nPxCemEvMin", pct(min(float(r["evasion_rate"]) for r in okf), 0))
    mac("nPxCemEvMax", pct(max(float(r["evasion_rate"]) for r in okf), 0))
    mac("nPxCemDevMax", fmt(max(float(r["attack_only_dev_max"]) for r in okf), 1))
    da = {r["fpr"]: r for r in rpf("px4_e3_delta_adv.csv")}
    mac("nPxDadv", fmt(float(da["0.05"]["delta_adv_px4_m"]), 2))
    mac("nPxDadvMed", fmt(float(da["0.05"]["attack_only_q50_m"]), 1)); mac("nPxDadvQnf", fmt(float(da["0.05"]["attack_only_q95_m"]), 1))
    mac("nPxDadvRoPilot", fmt(float(da["0.01"]["delta_adv_ro_pilot_m"]), 2))
    mac("nPxDadvRoPooled", fmt(float(da["0.01"]["delta_adv_ro_pooled_m"]), 2))
    ro = [r for r in rd("e2x_cross.csv") if r["attacker_id"] in ("20", "21", "22", "23", "24") and r["stack"] == "ALL"]
    mac("nRoPrimEvMin", pct(min(float(r["evasion_rate"]) for r in ro), 0))
    mac("nRoPrimEvMax", pct(max(float(r["evasion_rate"]) for r in ro), 0))
    mac("nRoPrimMaxMin", fmt(min(float(r["attack_only_dev_max"]) for r in ro), 1))
    mac("nRoPrimMaxMax", fmt(max(float(r["attack_only_dev_max"]) for r in ro), 1))
    ng = rpf("px4_e4neg.csv")[0]
    mac("nPxNoAnchorEv", pct(float(ng["evasion_rate"]), 0)); mac("nPxNoAnchorDev", fmt(float(ng["attack_only_dev_median_m"]), 1))
    cal = json.loads((PX / "calibration.json").read_text())
    mac("nPxDThreeTheta", th_(round(cal["single"]["0.05"]["D3"])))
    if (PX / "px4_ta1_summary.json").exists():          # E5: re-anchoring every 1 s
        ta = jf("px4_ta1_summary.json")
        mac("nPxTaWorstAllGate", fmt(ta["worst_ALL_gate_1s_m"], 2))
        mac("nPxTaWorstDOneGate", fmt(ta["worst_D1_gate_1s_m"], 2))
        mac("nPxTaWorstAllNoGate", fmt(ta["worst_ALL_nogate_1s_m"], 2))
        mac("nPxTaWorstDOneNoGate", fmt(ta["worst_D1_nogate_1s_m"], 1))
        mac("nPxTaRampEv", pct(float(ta["naive_ramp_1s"]["evasion_rate"]), 0))
        assert ta["P1_D1gate_within_bound"] and ta["P2_D1gate_smaller_than_5s"] and ta["P2_ALLgate_smaller_than_5s"]

    # as registered (before deviations 4 and 5), for the text that states both
    cx0 = rp("px4_e2_cross.csv")
    mac("nPxWorstAllGateReg", fmt(max(float(r["attack_only_dev_max"]) for r in cx0
                                      if r["stack"] == "ALL" and r["anchor_gate"] == "True"), 2))
    mac("nPxDadvReg", fmt(float({r["fpr"]: r for r in rp("px4_e3_delta_adv.csv")}["0.05"]["delta_adv_px4_m"]), 2))
    rdg0 = json.loads((PX / "px4_e2_reading.json").read_text())
    mac("nPxReadAOkReg", str(sum(c["evasion_ge_50pct"] and c["dev_within_2x"] for c in rdg0["a"]["cells"])))
    mac("nPxReadStepDevReg", fmt(next(c for c in rdg0["a"]["cells"] if c["family"] == "step")["dev_px4_m"], 2))
    mac("nPxReadAHolds", "held" if rdg["a"]["holds"] else "did not hold")
    vc = rp(fin_name("px4_validity.csv"))
    v14 = [r for r in vc if r["dir"] != "stock"]
    mac("nPxStillExcl", str(sum(int(r["n_still_excluded"]) for r in v14)))
    mac("nPxStillExclPct", pct(sum(int(r["n_still_excluded"]) for r in v14) / sum(int(r["n_ok"]) for r in v14), 1))

    # E6: linear loop vs PX4 on the flown offsets, attacks undetected by D1 + anchor gate (one-sided M+ and
    # the registered pointwise M, eps = 0.01, delta = 0.05)
    mm = {r["anchor_s"]: r for r in rpf("px4_mismatch_summary.csv") if r["subset"] == "undetected_D1_gate"}
    for a_, tg in (("5.0", "Five"), ("1.0", "One")):
        r_ = mm[a_]
        mac(f"nMm{tg}N", th_(int(r_["n"])))
        mac(f"nMm{tg}Feas", pct(float(r_["share_offsets_feasible_in_linear_bound"]), 0))
        mac(f"nMm{tg}PlusMax", fmt(float(r_["Mplus_max_m"]), 2))
        mac(f"nMm{tg}PlusUb", fmt(float(r_["Mplus_ub_eps0.01_m"]), 2))
        mac(f"nMm{tg}PlusStat", fmt(float(r_["stat_bound_Mplus_eps0.01_m"]), 1))
        mac(f"nMm{tg}PointUb", fmt(float(r_["M_ub_eps0.01_m"]), 1))
        mac(f"nMm{tg}PointStat", fmt(float(r_["stat_bound_eps0.01_m"]), 1))
        mac(f"nMm{tg}PointMed", fmt(float(r_["mismatch_q50_m"]), 2))

    # E7: stock EKF2, PX4 v1.17.0
    if (PX / "px4_stock_summary.json").exists():
        st0 = json.loads((PX / "px4_stock_summary.json").read_text())
        st = jf("px4_stock_summary.json")
        recs = [json.loads(l) for l in gzip.open(PX / "stock" / "missions.jsonl.gz", "rt")]
        per = collections.Counter(r["mid"] for r in recs)
        mac("nStMissions", th_(len(per))); mac("nStRetried", str(sum(v > 1 for v in per.values())))
        mac("nPxMissionsAll", th_(sum(int(r["n_ok"]) for r in val) + 4 + n_rerun + len(per)))
        mac("nStRetriedPct", pct(sum(v > 1 for v in per.values()) / len(per), 0))
        vs = [r for r in vc if r["dir"] == "stock"]
        mac("nStExcl", str(sum(int(r["n_still_excluded"]) for r in vs)))
        for k_, tg in (("worst_D1_gate_5s_m", "DOneGateFive"), ("worst_D1_gate_1s_m", "DOneGateOne"),
                       ("worst_ALL_gate_5s_m", "AllGateFive"), ("worst_ALL_gate_1s_m", "AllGateOne"),
                       ("worst_D1_nogate_5s_m", "DOneNoGateFive"), ("worst_ALL_nogate_5s_m", "AllNoGateFive")):
            mac(f"nSt{tg}", fmt(st[k_], 2))
        mac("nStRegDOneGateFive", fmt(st0["worst_D1_gate_5s_m"], 2)); mac("nStRegDOneGateOne", fmt(st0["worst_D1_gate_1s_m"], 2))
        mac("nStNoAnchorEv", pct(st["no_anchor_ramp"]["evasion_rate"], 0)); mac("nStNoAnchorDev", fmt(st["no_anchor_ramp"]["q50"], 1))
        sc = [r for r in rpf("px4_stock_cross.csv") if r["exp"] == "st5_e2" and r["stack"] == "ALL" and r["anchor_gate"] == "True"]
        mac("nStEvMin", pct(min(float(r["evasion_rate"]) for r in sc), 0)); mac("nStEvMax", pct(max(float(r["evasion_rate"]) for r in sc), 0))
        assert st["P1_D1gate_within_bound_1s"] and st["P1_D1gate_within_bound_5s"] and st["P2_D1gate_1s_below_5s"]
        assert not st0["P1_D1gate_within_bound_5s"]          # as registered: failed (deviation 5)

    # diagnosis of the start-up failure (kept ULogs of failed attempts)
    dg = rp("px4_unflown_diagnosis.csv")
    mac("nDiagFailed", str(len(dg)))
    mac("nDiagExec", str(sum("Executing Mission" in r["messages"] for r in dg)))
    mac("nDiagTkoItem", str(sum("Takeoff to 25" in r["messages"] for r in dg)))

# ------------------------------------------------------------- R11: end-to-end floor at T_a = 1 s, 0.5 s
# results/r11/ (r11_ta_floor.py): thresholds, anchor gate and margins recalibrated at each T_a, no
# network term (theta_net = 0); results/px4/px4_ta1_floor_check_summary_fpr*.json (PX4 check).
if (RES / "r11" / "r11_summary.json").exists():
    r11 = json.loads((RES / "r11" / "r11_summary.json").read_text())
    for key, nm in (("1", "One"), ("0.5", "Half")):
        s = r11[key]; fl = s["floor"]["in_scope"]; ts = s["test_in_scope"]
        mac(f"nRElevenCert{nm}", fmt(s["delta_cert_recalibrated_m"], 2))
        for m in ("10", "15", "20"):
            mac(f"nRElevenFloor{nm}{ {'10': 'Ten', '15': 'Fifteen', '20': 'Twenty'}[m]}", fmt(fl[m + ".0"], 3))
        mac(f"nRElevenAdvMax{nm}", fmt(ts["max_adv_m"], 2))
        mac(f"nRElevenScope{nm}", pct(s["frac_missions_in_proof_scope"], 0))
        assert ts["holm_violations"] == 0 and s["test_all"]["holm_violations"] == 0
        assert ts["max_adv_m"] <= s["delta_cert_recalibrated_m"]
    both = [r11[k] for k in ("1", "0.5")]
    mac("nRElevenTests", th_(sum(s["test_in_scope"]["tests"] for s in both)))
    mac("nRElevenInformative", th_(sum(s["test_in_scope"]["informative_tests"] for s in both)))
    mac("nRElevenViol", str(sum(s["test_in_scope"]["holm_violations"] for s in both)))
    mac("nRElevenFailUndet", str(sum(s["test_all"]["tests_with_any_undetected_failure"] for s in both)))
    mac("nRElevenUndet", th_(sum(s["test_all"]["undetected_missions"] for s in both)))
    mac("nRElevenAdvMaxOut", fmt(max(s["test_out_of_scope"]["max_adv_m"] for s in both), 2))
    fc = {f: PX / f"px4_ta1_floor_check_summary_fpr{f}_complete_cruise.json" for f in ("01", "05")}
    if all(p.exists() for p in fc.values()):
        fs = [json.loads(p.read_text()) for p in fc.values()]
        mac("nPxRElevenAdvIn", fmt(max(s["worst_attack_only_in_scope_m"] for s in fs), 2))
        mac("nPxRElevenAdvOut", fmt(max(s["worst_attack_only_out_of_scope_m"] for s in fs), 2))
        mac("nPxRElevenInformative", str(fs[0]["informative_points_in_scope"]))
        mac("nPxRElevenAbove", str(sum(s["points_above_bound_in_scope"] for s in fs)))
        assert all(s["points_above_bound_in_scope"] == 0 for s in fs)

with open(MS / "numbers.tex", "w") as fh:
    fh.write("% Generated by experiments/make_numbers.py -- do not edit by hand.\n")
    for k in sorted(M):
        fh.write(f"\\newcommand{{\\{k}}}{{{M[k]}}}\n")
print(f"{len(M)} macros; missions={meta['n_missions']}")
