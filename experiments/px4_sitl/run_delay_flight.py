#!/usr/bin/env python3
"""One closed-loop PX4 SITL cruise flight with mesh-delivered position aiding
and a threshold-evading forwarding-delay attacker on the aiding path.

What is real and what is modelled
---------------------------------
* Autopilot: unmodified PX4 v1.15.4 (EKF2, position controller, navigator)
  except for patches/px4_v1.15.4_sitl_aiding.patch: one constant that keeps
  the aiding source selected across the one-off arrival gap that the onset
  of a delay produces (EV_MAX_INTERVAL 0.2 s -> 2 s), and one line that takes
  a report's generation time from the shared (lockstep) clock instead of
  MAVLink round-trip time sync.
* Vehicle and sensors: PX4's built-in SIH quadrotor simulator in lockstep.
  This is software-in-the-loop, not a flight.
* Navigation aiding: the vehicle's own GNSS is switched off (the GNSS-denied
  member of a swarm). Position and velocity fixes are generated at 5 Hz from
  simulator ground truth plus Gaussian noise and reach the autopilot as
  MAVLink ODOMETRY over a three-hop relay path. This is the paper's
  "peer correction delivered over the mesh".
* Relay path: every hop adds a benign forwarding residual resampled from the
  benign hops of results/hop_ledger.csv (DATAMUt replay). Two of the three
  hops are malicious (H = 2) and add the threshold-aware attacker's extra
  delay min(theta, s) - B_MAX - GUARD of experiments/tuned_attacker.py, so
  every per-hop residual stays below theta and the detector never fires.

Arms
----
  arrival    reports are time-stamped on arrival (what PX4 does when the
             sender's time base is not synchronised): the filter treats a
             stale fix as current.
  timestamp  reports carry their generation time and the EKF fuses them at
             its delayed horizon, which is set to cover the tolerated age
             (EKF2_DELAY_MAX = horizon_ms; the horizon PX4 realises is
             0.8 * EKF2_DELAY_MAX and at most 2.04 s, see run_campaign.py).
  strict     as `timestamp`, but the delayed horizon stays at the benign
             setting, so reports older than it are discarded: a freshness
             check that converts delay into denial.

Output: <out>/<tag>.ulg (PX4 log) and <out>/<tag>.json (run metadata, the
per-report delay ledger, mission timing).
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from pymavlink import mavutil

REPO = Path(__file__).resolve().parents[2]
SLACK_S, B_MAX, GUARD = 5.0, 0.18, 0.005      # as experiments/tuned_attacker.py
N_HOPS, MAL_HOPS = 3, (1, 2)                  # hop 0 benign, hops 1-2 malicious
REPORT_PERIOD_S = 0.2                         # 5 Hz aiding stream (the certificate uses T_c = 1 s, an upper bound)
FIX_SIGMA_M = 0.30                            # per-axis position noise of an aiding fix
VEL_SIGMA_M_S = 0.20                          # per-axis velocity noise of an aiding fix
HOME = (30.0, 90.0, 489.4)                     # magnetic declination ~0 (-0.03 deg): EV frame = mag frame
CRUISE_ALT = 30.0
WIND_MEAN, WIND_GUST = 6.0, 2.0                # m/s: mean wind and per-axis gust std (--wind)
# Rectangular circuit, local N/E metres from home: four cruise legs, three
# 90-degree turns. Total path 1000 m.
CIRCUIT = [(0.0, 0.0), (300.0, 0.0), (300.0, 200.0), (0.0, 200.0), (0.0, 0.0)]
# Held-out route for validation: eight legs of 120-134 m with seven turns of
# 63 to 127 degrees (a sawtooth out and back). Total path 1044 m.
ZIGZAG = [(0.0, 0.0), (120.0, 60.0), (240.0, 0.0), (360.0, 60.0), (360.0, 180.0),
          (240.0, 120.0), (120.0, 180.0), (0.0, 120.0), (0.0, 0.0)]
ROUTES = {"rect": CIRCUIT, "zig": ZIGZAG}


def benign_residuals() -> list[float]:
    rows = csv.DictReader(open(REPO / "results" / "hop_ledger.csv"))
    vals = [float(r["residual_s"]) for r in rows
            if r["malicious_sender"] == "0" and float(r["residual_s"]) <= B_MAX]
    if not vals:
        raise SystemExit("no benign hops in results/hop_ledger.csv")
    return vals


def attacker_extra(theta: float) -> float:
    return max(min(theta, SLACK_S) - B_MAX - GUARD, 0.0) if theta > 0 else 0.0


def ll_to_ne(lat, lon, lat0, lon0):
    r = 6371000.0
    return (math.radians(lat - lat0) * r,
            math.radians(lon - lon0) * r * math.cos(math.radians(lat0)))


def ne_to_ll(n, e, lat0, lon0):
    r = 6371000.0
    return (lat0 + math.degrees(n / r),
            lon0 + math.degrees(e / (r * math.cos(math.radians(lat0)))))


def write_params(etc: Path, a) -> None:
    p = [
        ("SENS_EN_GPSSIM", 0), ("EKF2_GPS_CTRL", 0),
        ("EKF2_EV_CTRL", 5), ("EKF2_HGT_REF", 0), ("EKF2_EV_DELAY", 0),
        ("EKF2_EV_NOISE_MD", 1), ("EKF2_EVP_NOISE", FIX_SIGMA_M),
        ("EKF2_EVV_NOISE", VEL_SIGMA_M_S),
        ("EKF2_DELAY_MAX", a.horizon_ms),
        ("SIH_LOC_LAT0", int(HOME[0] * 1e7)), ("SIH_LOC_LON0", int(HOME[1] * 1e7)),
        ("SIH_KDV", 0.3),                      # drag: lets a 1 kg quad cruise at 15 m/s
        ("MPC_XY_CRUISE", a.speed), ("MPC_XY_VEL_MAX", 20.0),
        ("MPC_XY_VEL_ALL", -10.0),
        ("MIS_TAKEOFF_ALT", CRUISE_ALT), ("NAV_ACC_RAD", 5.0),
        ("COM_RC_IN_MODE", 4), ("NAV_RCL_ACT", 0), ("NAV_DLL_ACT", 0),
        ("COM_DL_LOSS_T", 300), ("COM_ARM_WO_GPS", 1),
        ("COM_DISARM_PRFLT", -1), ("SIM_BAT_DRAIN", 80000), ("COM_LOW_BAT_ACT", 0), ("SDLOG_MODE", 1),
    ]
    if getattr(a, "airframe", "a") == "b":
        # Second airframe: a 2.5 kg quadrotor with longer arms, 2.4x the inertia,
        # lower thrust-to-weight (1.63 against 2.04) and twice the drag coefficient.
        # Controller and estimator gains are left at the PX4 defaults.
        p += [("SIH_MASS", 2.5), ("SIH_IXX", 0.06), ("SIH_IYY", 0.06), ("SIH_IZZ", 0.10),
              ("SIH_L_ROLL", 0.3), ("SIH_L_PITCH", 0.3), ("SIH_T_MAX", 10.0),
              ("SIH_Q_MAX", 0.25), ("SIH_KDV", 0.6)]
    if getattr(a, "wind", False):
        # Wind stress (needs patches/px4_v1.15.4_sih_wind.patch): mean wind of
        # WIND_MEAN from a seed-dependent direction, plus gusts.
        d = math.radians((a.seed * 47) % 360)
        p += [("SIH_WIND_N", round(WIND_MEAN * math.cos(d), 3)), ("SIH_WIND_E", round(WIND_MEAN * math.sin(d), 3)),
              ("SIH_WIND_GUST", WIND_GUST), ("SIH_WIND_SEED", a.seed)]
    with open(etc / "init.d-posix" / "px4-rc.params", "a") as fh:
        fh.write("\n# --- run_delay_flight.py ---\n")
        for k, v in p:
            fh.write(f"param set {k} {v}\n")
    # ground truth and landed state on the link this script listens to
    port = 14580 + a.instance
    with open(etc / "init.d-posix" / "px4-rc.mavlink", "a") as fh:
        fh.write(f"\nmavlink stream -r 50 -s HIL_STATE_QUATERNION -u {port}\n")
        fh.write(f"mavlink stream -r 5 -s EXTENDED_SYS_STATE -u {port}\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--px4", required=True, help="PX4 build dir (build/px4_sitl_default)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--arm", choices=["arrival", "timestamp", "strict"], required=True)
    ap.add_argument("--theta", type=float, default=0.0, help="detector threshold; 0 = no attacker")
    ap.add_argument("--speed", type=float, default=10.0)
    ap.add_argument("--seed", type=int, default=37)
    ap.add_argument("--horizon-ms", type=float, default=600.0)
    ap.add_argument("--route", choices=sorted(ROUTES), default="rect")
    ap.add_argument("--attacker", choices=["margin", "saturating"], default="margin",
                    help="margin: a fixed extra delay min(theta,s)-B_MAX-GUARD on every malicious "
                         "hop; saturating: each malicious hop is topped up to theta-GUARD, the "
                         "largest residual that still evades (uses the whole budget)")
    ap.add_argument("--airframe", choices=["a", "b"], default="a",
                    help="a: the 1 kg SIH quadrotor of the main campaign; b: a 2.5 kg quadrotor "
                         "with lower thrust-to-weight, used for the transfer campaign")
    ap.add_argument("--wind", action="store_true",
                    help="6 m/s mean wind from a seed-dependent direction with 2 m/s gusts")
    ap.add_argument("--instance", type=int, default=0)
    ap.add_argument("--speed-factor", type=float, default=4.0)
    ap.add_argument("--timeout", type=float, default=900.0, help="wall seconds")
    a = ap.parse_args()

    circuit = ROUTES[a.route]
    rng = random.Random(a.seed * 100003 + int(a.theta * 1000) * 7 + int(a.speed))
    benign = benign_residuals()
    extra = attacker_extra(a.theta)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    px4 = Path(a.px4).resolve()
    run = out / f"_run_{a.tag}"
    shutil.rmtree(run, ignore_errors=True)
    (run / "rootfs").mkdir(parents=True)
    shutil.copytree(px4 / "etc", run / "etc", symlinks=False)
    write_params(run / "etc", a)

    env = dict(os.environ, PX4_SYS_AUTOSTART="10040", PX4_SIM_MODEL="sihsim_quadx",
               PX4_SIMULATOR="sihsim", PX4_SIM_SPEED_FACTOR=str(a.speed_factor),
               HEADLESS="1")
    log = open(run / "px4.out", "w")
    proc = subprocess.Popen([str(px4 / "bin" / "px4"), "-d", "-i", str(a.instance),
                             "-w", str(run / "rootfs"), str(run / "etc")],
                            env=env, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    meta = {"tag": a.tag, "airframe": a.airframe, "wind": bool(a.wind), "arm": a.arm, "theta_s": a.theta, "speed_m_s": a.speed,
            "seed": a.seed, "horizon_ms": a.horizon_ms, "attacker_extra_per_hop_s": extra,
            "H": len(MAL_HOPS) if a.theta > 0 else 0, "fix_sigma_m": FIX_SIGMA_M,
            "report_period_s": REPORT_PERIOD_S, "route": a.route, "attacker": a.attacker, "circuit_ne_m": circuit,
            "cruise_alt_m": CRUISE_ALT, "reports": [], "status": "started"}
    t_wall0 = time.time()
    try:
        m = mavutil.mavlink_connection(f"udpin:0.0.0.0:{14540 + a.instance}",
                                       source_system=245, source_component=191)
        hb = m.wait_heartbeat(timeout=60)
        if hb is None:
            raise RuntimeError("no heartbeat")
        tsys, tcomp = m.target_system, m.target_component

        def cmd(c, *p, timeout=5):
            p = list(p) + [0] * (7 - len(p))
            m.mav.command_long_send(tsys, tcomp, c, 0, *p)

        cmd(mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
            mavutil.mavlink.MAVLINK_MSG_ID_HIL_STATE_QUATERNION, 20000)
        cmd(mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
            mavutil.mavlink.MAVLINK_MSG_ID_EXTENDED_SYS_STATE, 200000)

        lat0 = lon0 = alt0 = None
        now_us = 0
        clock_us = 0
        next_gen = None
        queue: list = []
        attack_on = False
        phase = "align"       # align -> origin -> upload -> arm -> fly -> done
        t_phase = 0.0
        wp_reached = {}
        landed_state = None
        mission_ack = None
        mission_req = None
        n_sent = 0
        armed = False
        ever_armed = False
        t_retry = 0.0
        t_start_fly = None
        t_done = None

        items = []
        first_cruise_seq = last_cruise_seq = None

        def send_item(seq):
            c, la, lo, al, p1, p2 = items[seq]
            m.mav.mission_item_int_send(
                tsys, tcomp, seq, mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
                c, 0, 1, p1, p2, 0, float("nan"),
                int(la * 1e7), int(lo * 1e7), al, mavutil.mavlink.MAV_MISSION_TYPE_MISSION)

        while True:
            if time.time() - t_wall0 > a.timeout:
                meta["status"] = f"timeout in phase {phase}"
                break
            if proc.poll() is not None:
                meta["status"] = f"px4 exited in phase {phase}"
                break
            msg = m.recv_match(blocking=True, timeout=0.5)
            if msg is None:
                continue
            t = msg.get_type()
            if t == "HEARTBEAT" and msg.get_srcComponent() == 1:
                armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                ever_armed = ever_armed or armed
            if t == "EXTENDED_SYS_STATE":
                landed_state = msg.landed_state
            elif t == "MISSION_ITEM_REACHED":
                if msg.seq not in wp_reached:
                    wp_reached[msg.seq] = now_us * 1e-6
                    if msg.seq == 0:
                        attack_on = a.theta > 0      # attack during cruise only
                    if msg.seq == last_cruise_seq:
                        attack_on = False
            elif t in ("MISSION_REQUEST_INT", "MISSION_REQUEST"):
                mission_req = msg.seq
            elif t == "MISSION_ACK":
                mission_ack = msg.type
            # PX4 (lockstep) clock: HIL_STATE_QUATERNION carries no time in
            # this release, so the clock is read from the stamped streams.
            if t == "HIGHRES_IMU":
                clock_us = max(clock_us, msg.time_usec)
            elif t in ("ATTITUDE", "LOCAL_POSITION_NED"):
                clock_us = max(clock_us, msg.time_boot_ms * 1000)
            if t != "HIL_STATE_QUATERNION" or clock_us == 0:
                continue

            now_us = clock_us
            now = now_us * 1e-6
            lat, lon = msg.lat * 1e-7, msg.lon * 1e-7
            if lat0 is None:
                lat0, lon0 = lat, lon
                items.clear()
                items.append((mavutil.mavlink.MAV_CMD_NAV_TAKEOFF, lat0, lon0, CRUISE_ALT, 0.0, 0.0))
                for (wn, we) in circuit[1:]:
                    la, lo = ne_to_ll(wn, we, lat0, lon0)
                    items.append((mavutil.mavlink.MAV_CMD_NAV_WAYPOINT, la, lo, CRUISE_ALT, 0.0, 0.0))
                items.append((mavutil.mavlink.MAV_CMD_NAV_LAND, lat0, lon0, 0.0, 0.0, 0.0))
                first_cruise_seq, last_cruise_seq = 1, len(items) - 2
                next_gen = math.ceil(now) + 1.0
                t_phase = now
            n, e = ll_to_ne(lat, lon, lat0, lon0)
            if alt0 is None:
                alt0 = msg.alt * 1e-3
            dn = -(msg.alt * 1e-3 - alt0)

            # --- generate one aiding report per period ---
            if now >= next_gen:
                hops = [rng.choice(benign) for _ in range(N_HOPS)]
                if not attack_on:
                    resid = list(hops)
                elif a.attacker == "saturating":
                    top = min(a.theta, SLACK_S) - GUARD
                    resid = [max(h, top) if i in MAL_HOPS else h for i, h in enumerate(hops)]
                else:
                    resid = [h + (extra if i in MAL_HOPS else 0.0) for i, h in enumerate(hops)]
                d = sum(resid)
                rec = {"t_gen": round(now, 4), "hop_residual_s": [round(x, 4) for x in resid],
                       "delay_s": round(d, 4), "attacker_s": round(d - sum(hops), 4),
                       "max_hop_residual_s": round(max(resid), 4)}
                queue.append((now + d, now, n + rng.gauss(0, FIX_SIGMA_M),
                              e + rng.gauss(0, FIX_SIGMA_M), dn,
                              msg.vx * 1e-2 + rng.gauss(0, VEL_SIGMA_M_S),
                              msg.vy * 1e-2 + rng.gauss(0, VEL_SIGMA_M_S),
                              msg.vz * 1e-2 + rng.gauss(0, VEL_SIGMA_M_S), rec))
                next_gen += REPORT_PERIOD_S

            # --- deliver the reports whose relay delay has elapsed ---
            queue.sort(key=lambda q: q[0])
            while queue and queue[0][0] <= now:
                _, t_gen, rn, re, rd, rvn, rve, rvd, rec = queue.pop(0)
                nan = float("nan")
                cov = [nan] * 21
                m.mav.odometry_send(
                    # generation time in the shared clock, or 0 = stamp on arrival
                    0 if a.arm == "arrival" else int(t_gen * 1e6),
                    mavutil.mavlink.MAV_FRAME_LOCAL_NED,
                    mavutil.mavlink.MAV_FRAME_LOCAL_NED, rn, re, rd,  # vertical unused (EKF2_EV_CTRL=5)
                    [nan, nan, nan, nan], rvn, rve, rvd, nan, nan, nan,
                    cov, cov, 0, mavutil.mavlink.MAV_ESTIMATOR_TYPE_NAIVE, 100)
                rec["t_deliver"] = round(now, 4)
                meta["reports"].append(rec)
                n_sent += 1

            # --- mission state machine (PX4 time) ---
            if phase == "align" and n_sent >= 50:
                m.mav.set_gps_global_origin_send(tsys, int(lat0 * 1e7), int(lon0 * 1e7),
                                                 int(HOME[2] * 1000), now_us)
                phase, t_phase = "origin", now
            elif phase == "origin" and now - t_phase > 10:
                mission_req = mission_ack = None
                m.mav.mission_count_send(tsys, tcomp, len(items),
                                         mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
                phase, t_phase = "upload", now
            elif phase == "upload":
                if mission_req is not None:
                    send_item(mission_req); mission_req = None
                if mission_ack is not None:
                    if mission_ack != 0:
                        meta["status"] = f"mission rejected ({mission_ack})"; break
                    phase, t_phase = "arm", now
                elif now - t_phase > 30:
                    meta["status"] = "mission upload timeout"; break
            elif phase == "arm" and now - t_phase > 3:
                # AUTO.MISSION, then arm
                cmd(mavutil.mavlink.MAV_CMD_DO_SET_MODE, 1, 4, 4)
                cmd(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1)
                phase, t_phase, t_start_fly = "fly", now, now
            elif phase == "fly":
                if not armed and not wp_reached and now - t_retry > 3:
                    t_retry = now
                    cmd(mavutil.mavlink.MAV_CMD_DO_SET_MODE, 1, 4, 4)
                    cmd(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1)
                if last_cruise_seq in wp_reached and t_done is None:
                    t_done = now
                if t_done is not None and ((landed_state == 1 and not armed) or now - t_done > 90):
                    meta["status"] = "ok"; break
                if wp_reached and t_done is None and not armed and now - t_start_fly > 30:
                    meta["status"] = "aborted: disarmed before the last cruise waypoint"; break
                if not ever_armed and now - t_start_fly > 90:
                    # the estimator never passed PX4's pre-flight checks: the
                    # run never started, so nothing was measured
                    meta["status"] = "setup failed: never armed"; break
                if now - t_start_fly > 600:
                    meta["status"] = "flight did not finish"; break
        meta["wp_reached_s"] = {str(k): round(v, 3) for k, v in sorted(wp_reached.items())}
        meta["first_cruise_seq"], meta["last_cruise_seq"] = first_cruise_seq, last_cruise_seq
        meta["home_latlon"] = [lat0, lon0]
    except Exception as exc:                                 # noqa: BLE001
        meta["status"] = f"error: {exc!r}"
    finally:
        try:
            os.killpg(proc.pid, signal.SIGINT)
            proc.wait(timeout=20)
        except Exception:                                    # noqa: BLE001
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:                                # noqa: BLE001
                pass
        log.close()

    ulgs = sorted((run / "rootfs" / "log").rglob("*.ulg"), key=lambda p: p.stat().st_size)
    if ulgs:
        shutil.copy(ulgs[-1], out / f"{a.tag}.ulg")
    meta["wall_s"] = round(time.time() - t_wall0, 1)
    json.dump(meta, open(out / f"{a.tag}.json", "w"))
    if (run / "px4.out").exists() and meta["status"] != "ok":
        shutil.copy(run / "px4.out", out / f"{a.tag}.px4.out")
    shutil.rmtree(run, ignore_errors=True)
    print(f"[{a.tag}] {meta['status']}  wall={meta['wall_s']}s  reports={len(meta['reports'])}"
          f"  wps={meta.get('wp_reached_s')}")
    return 0 if meta["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
