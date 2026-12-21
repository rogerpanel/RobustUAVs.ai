#!/usr/bin/env python3
"""One closed-loop ArduPilot (ArduCopter 4.5.7) SITL cruise flight with
mesh-delivered position aiding and the saturating forwarding-delay attacker.

This is the ArduPilot counterpart of experiments/px4_sitl/run_delay_flight.py.
Route, aiding stream, relay path, attacker, seeds and noise are the same (the
constants are imported from that file); the autopilot, its estimator (EKF3),
its controller and the simulated vehicle (ArduPilot's SITL quadrotor) differ.

Arms (decided by the binary that --build points to)
---------------------------------------------------
  stock    unmodified Copter-4.5.7. Its MAVLink layer re-estimates the clock
           offset of an ODOMETRY sender from the transport (so a persistent
           relay delay is absorbed into the offset) and EKF3 caps the external
           navigation delay at 250 ms. A report is therefore fused as if it
           were at most about a quarter of a second old.
  patched  Copter-4.5.7 with patches/ardupilot_copter-4.5.7_generation_time_fusion.patch:
           the report's generation time is taken as sent and the fusion horizon
           is VISO_DELAY_MS (not capped at 250 ms).

Output: <out>/<tag>.BIN (ArduPilot dataflash log) and <out>/<tag>.json (run
metadata, the per-report delay ledger, mission timing).
"""
from __future__ import annotations

import argparse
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "px4_sitl"))
import run_delay_flight as px  # noqa: E402  (shared constants and helpers)

MODE_AUTO = 3
STOCK_VISO_DELAY_MS = 250          # the largest value stock EKF3 honours


def write_params(path: Path, a) -> None:
    viso_delay = int(round(0.8 * a.horizon_ms)) if a.arm == "patched" else STOCK_VISO_DELAY_MS
    p = [
        ("AHRS_EKF_TYPE", 3), ("EK3_ENABLE", 1), ("EK2_ENABLE", 0), ("EK3_IMU_MASK", 1),
        # horizontal position and velocity from the aiding stream; height from
        # the barometer; heading from the compass; no GNSS
        ("EK3_SRC1_POSXY", 6), ("EK3_SRC1_VELXY", 6), ("EK3_SRC1_POSZ", 1),
        ("EK3_SRC1_VELZ", 0), ("EK3_SRC1_YAW", 1),
        ("GPS_TYPE", 0), ("SIM_GPS_DISABLE", 1),
        ("VISO_TYPE", 1), ("VISO_DELAY_MS", viso_delay),
        ("VISO_POS_M_NSE", px.FIX_SIGMA_M), ("VISO_VEL_M_NSE", px.VEL_SIGMA_M_S),
        ("WPNAV_SPEED", int(a.speed * 100)), ("WPNAV_RADIUS", 500),
        ("WPNAV_SPEED_UP", 500), ("WPNAV_SPEED_DN", 300), ("ANGLE_MAX", 4500),
        ("AUTO_OPTIONS", 3),               # arm and take off in AUTO without a pilot
        ("FS_THR_ENABLE", 0), ("FS_GCS_ENABLE", 0), ("DISARM_DELAY", 0),
        ("LOG_DISARMED", 0), ("LOG_BITMASK", 2 + 4 + 128 + 1024 + 2048),  # att, gps, nav(EKF), cmd, rcin
    ]
    with open(path, "w") as fh:
        for k, v in p:
            fh.write(f"{k} {v}\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", required=True, help="ArduPilot tree that holds build/sitl/bin/arducopter")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--arm", choices=["stock", "patched"], required=True)
    ap.add_argument("--theta", type=float, default=0.0, help="detector threshold; 0 = no attacker")
    ap.add_argument("--speed", type=float, default=10.0)
    ap.add_argument("--seed", type=int, default=37)
    ap.add_argument("--horizon-ms", type=float, default=600.0,
                    help="as the PX4 campaign: the realised fusion horizon is 0.8 x this value")
    ap.add_argument("--route", choices=sorted(px.ROUTES), default="rect")
    ap.add_argument("--instance", type=int, default=0)
    ap.add_argument("--speed-factor", type=float, default=4.0)
    ap.add_argument("--timeout", type=float, default=420.0, help="wall seconds")
    a = ap.parse_args()

    circuit = px.ROUTES[a.route]
    rng = random.Random(a.seed * 100003 + int(a.theta * 1000) * 7 + int(a.speed))
    benign = px.benign_residuals()
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    tree = Path(a.build).resolve()
    run = out / f"_run_{a.tag}"
    shutil.rmtree(run, ignore_errors=True)
    run.mkdir(parents=True)
    write_params(run / "extra.parm", a)
    defaults = f"{tree / 'Tools' / 'autotest' / 'default_params' / 'copter.parm'},{run / 'extra.parm'}"
    log = open(run / "ap.out", "w")
    proc = subprocess.Popen(
        [str(tree / "build" / "sitl" / "bin" / "arducopter"), "-w", "--model", "quad",
         "--speedup", str(a.speed_factor), "--home", f"{px.HOME[0]},{px.HOME[1]},{px.HOME[2]},0",
         "--defaults", defaults, "-I", str(a.instance), "--sim-address", "127.0.0.1"],
        cwd=run, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True)
    meta = {"tag": a.tag, "autopilot": "ArduCopter-4.5.7", "arm": a.arm, "theta_s": a.theta,
            "speed_m_s": a.speed, "seed": a.seed, "horizon_ms": a.horizon_ms,
            "H": len(px.MAL_HOPS) if a.theta > 0 else 0, "fix_sigma_m": px.FIX_SIGMA_M,
            "report_period_s": px.REPORT_PERIOD_S, "route": a.route, "attacker": "saturating",
            "circuit_ne_m": circuit, "cruise_alt_m": px.CRUISE_ALT, "reports": [],
            "statustext": [], "status": "started"}
    t_wall0 = time.time()
    try:
        m = None
        for _ in range(60):
            try:
                m = mavutil.mavlink_connection(f"tcp:127.0.0.1:{5760 + 10 * a.instance}",
                                               source_system=245, source_component=191,
                                               autoreconnect=False)
                break
            except OSError:
                time.sleep(0.5)
        if m is None or m.wait_heartbeat(timeout=60) is None:
            raise RuntimeError("no heartbeat")
        tsys, tcomp = m.target_system, m.target_component

        def cmd(c, *p):
            p = list(p) + [0] * (7 - len(p))
            m.mav.command_long_send(tsys, tcomp, c, 0, *p)

        def streams():
            for mid, us in ((mavutil.mavlink.MAVLINK_MSG_ID_SIM_STATE, 20000),
                            (mavutil.mavlink.MAVLINK_MSG_ID_ATTITUDE, 10000),
                            (mavutil.mavlink.MAVLINK_MSG_ID_EXTENDED_SYS_STATE, 200000)):
                cmd(mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, mid, us)

        streams()
        lat0 = lon0 = alt0 = None
        clock_ms, clock_wall = 0, 0.0
        now = 0.0
        next_gen = None
        queue: list = []
        attack_on = False
        phase = "align"
        t_phase = 0.0
        wp_reached = {}
        landed_state = None
        mission_ack = mission_req = None
        n_sent = 0
        armed = ever_armed = False
        t_retry = t_streams = 0.0
        t_start_fly = t_done = None
        items = []
        first_cruise_seq = last_cruise_seq = None

        def send_item(seq):
            c, la, lo, al = items[seq]
            m.mav.mission_item_int_send(
                tsys, tcomp, seq, mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
                c, 0, 1, 0, 0, 0, 0, int(la * 1e7), int(lo * 1e7), al,
                mavutil.mavlink.MAV_MISSION_TYPE_MISSION)

        while True:
            if time.time() - t_wall0 > a.timeout:
                meta["status"] = f"timeout in phase {phase}"; break
            if proc.poll() is not None:
                meta["status"] = f"autopilot exited in phase {phase}"; break
            msg = m.recv_match(blocking=True, timeout=0.5)
            if msg is None:
                continue
            t = msg.get_type()
            if t == "HEARTBEAT" and msg.get_srcComponent() == 1:
                armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                ever_armed = ever_armed or armed
            elif t == "EXTENDED_SYS_STATE":
                landed_state = msg.landed_state
            elif t == "STATUSTEXT":
                if len(meta["statustext"]) < 200:
                    meta["statustext"].append([round(now, 2), msg.text])
            elif t == "MISSION_ITEM_REACHED":
                # ArduPilot's item 0 is home; item k+1 is item k of the PX4 mission
                k = msg.seq - 1
                if k >= 0 and k not in wp_reached:
                    wp_reached[k] = now
                    if k == 0:
                        attack_on = a.theta > 0          # attack during cruise only
                    if k == last_cruise_seq:
                        attack_on = False
            elif t in ("MISSION_REQUEST_INT", "MISSION_REQUEST"):
                mission_req = msg.seq
            elif t == "MISSION_ACK":
                mission_ack = msg.type
            elif t == "ATTITUDE":
                if msg.time_boot_ms > clock_ms:
                    clock_ms, clock_wall = msg.time_boot_ms, time.time()
            if t != "SIM_STATE" or clock_ms == 0:
                continue

            # autopilot clock at this truth sample: the last stamped message plus
            # the (scaled) wall time since it arrived, at most one stream period
            now = max(now, clock_ms * 1e-3 + min((time.time() - clock_wall) * a.speed_factor, 0.01))
            lat = msg.lat_int * 1e-7 if msg.lat_int else msg.lat
            lon = msg.lon_int * 1e-7 if msg.lon_int else msg.lon
            if lat0 is None:
                lat0, lon0, alt0 = lat, lon, msg.alt
                items.append((mavutil.mavlink.MAV_CMD_NAV_WAYPOINT, lat0, lon0, 0.0))      # home
                items.append((mavutil.mavlink.MAV_CMD_NAV_TAKEOFF, lat0, lon0, px.CRUISE_ALT))
                for (wn, we) in circuit[1:]:
                    la, lo = px.ne_to_ll(wn, we, lat0, lon0)
                    items.append((mavutil.mavlink.MAV_CMD_NAV_WAYPOINT, la, lo, px.CRUISE_ALT))
                items.append((mavutil.mavlink.MAV_CMD_NAV_LAND, lat0, lon0, 0.0))
                first_cruise_seq, last_cruise_seq = 1, len(items) - 3
                next_gen = math.ceil(now) + 1.0
                t_phase = now
            n, e = px.ll_to_ne(lat, lon, lat0, lon0)
            dn = -(msg.alt - alt0)
            if now - t_streams > 5 and n_sent == 0:
                t_streams = now; streams()

            # --- generate one aiding report per period ---
            if now >= next_gen:
                hops = [rng.choice(benign) for _ in range(px.N_HOPS)]
                if attack_on:
                    top = min(a.theta, px.SLACK_S) - px.GUARD
                    resid = [max(h, top) if i in px.MAL_HOPS else h for i, h in enumerate(hops)]
                else:
                    resid = list(hops)
                d = sum(resid)
                rec = {"t_gen": round(now, 4), "hop_residual_s": [round(x, 4) for x in resid],
                       "delay_s": round(d, 4), "attacker_s": round(d - sum(hops), 4),
                       "max_hop_residual_s": round(max(resid), 4)}
                queue.append((now + d, now, n + rng.gauss(0, px.FIX_SIGMA_M),
                              e + rng.gauss(0, px.FIX_SIGMA_M), dn,
                              msg.vn + rng.gauss(0, px.VEL_SIGMA_M_S),
                              msg.ve + rng.gauss(0, px.VEL_SIGMA_M_S),
                              msg.vd + rng.gauss(0, px.VEL_SIGMA_M_S), rec))
                next_gen += px.REPORT_PERIOD_S

            # --- deliver the reports whose relay delay has elapsed ---
            queue.sort(key=lambda q: q[0])
            while queue and queue[0][0] <= now:
                _, t_gen, rn, re, rd, rvn, rve, rvd, rec = queue.pop(0)
                nan = float("nan")
                cov = [nan] * 21
                # identity attitude: the velocity is then already in NED and the
                # attitude is not fused (EK3_SRC1_YAW = compass)
                m.mav.odometry_send(
                    int(t_gen * 1e6), mavutil.mavlink.MAV_FRAME_LOCAL_FRD,
                    mavutil.mavlink.MAV_FRAME_BODY_FRD, rn, re, rd,
                    [1.0, 0.0, 0.0, 0.0], rvn, rve, rvd, nan, nan, nan,
                    cov, cov, 0, mavutil.mavlink.MAV_ESTIMATOR_TYPE_NAIVE, 100)
                rec["t_deliver"] = round(now, 4)
                meta["reports"].append(rec)
                n_sent += 1

            # --- mission state machine (autopilot time) ---
            if phase == "align" and n_sent >= 50:
                m.mav.set_gps_global_origin_send(tsys, int(lat0 * 1e7), int(lon0 * 1e7),
                                                 int(px.HOME[2] * 1000), int(now * 1e6))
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
                cmd(mavutil.mavlink.MAV_CMD_DO_SET_MODE, 1, MODE_AUTO)
                cmd(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1)
                phase, t_phase, t_start_fly = "fly", now, now
            elif phase == "fly":
                if not armed and not wp_reached and now - t_retry > 3:
                    t_retry = now
                    cmd(mavutil.mavlink.MAV_CMD_DO_SET_MODE, 1, MODE_AUTO)
                    cmd(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1)
                if last_cruise_seq in wp_reached and t_done is None:
                    t_done = now
                if t_done is not None and ((landed_state == 1 and not armed) or now - t_done > 90):
                    meta["status"] = "ok"; break
                if wp_reached and t_done is None and not armed and now - t_start_fly > 30:
                    meta["status"] = "aborted: disarmed before the last cruise waypoint"; break
                if not ever_armed and now - t_start_fly > 90:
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

    bins = sorted((run / "logs").glob("*.BIN"), key=lambda p: p.stat().st_size) if (run / "logs").exists() else []
    if bins:
        shutil.copy(bins[-1], out / f"{a.tag}.BIN")
    meta["wall_s"] = round(time.time() - t_wall0, 1)
    json.dump(meta, open(out / f"{a.tag}.json", "w"))
    if (run / "ap.out").exists() and meta["status"] != "ok":
        shutil.copy(run / "ap.out", out / f"{a.tag}.ap.out")
    shutil.rmtree(run, ignore_errors=True)
    print(f"[{a.tag}] {meta['status']}  wall={meta['wall_s']}s  reports={len(meta['reports'])}"
          f"  wps={meta.get('wp_reached_s')}")
    return 0 if meta["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
