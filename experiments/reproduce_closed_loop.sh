#!/usr/bin/env bash
# Rebuild both autopilots and re-fly every closed-loop campaign of the paper.
#
#   bash experiments/reproduce_closed_loop.sh [WORKDIR]      (default: /opt/w2f)
#
# Needs: 4+ cores, about 60 GB of disk, 8-10 hours. Developed on Ubuntu 24.04
# (gcc 13, CMake 3.28). On a newer host, run it inside an ubuntu:24.04
# container (see experiments/px4_sitl/README.md) to get the same toolchain.
# The individual steps were run for the paper; this wrapper as a whole was
# not run end to end. Never raise JOBS above (cores - 1): an overloaded host
# drops aiding reports and the batch has to be discarded.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
W="${1:-/opt/w2f}"; JOBS="${JOBS:-3}"
mkdir -p "$W"; cd "$W"

SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO="sudo"
export DEBIAN_FRONTEND=noninteractive
$SUDO apt-get update
$SUDO apt-get install -y git build-essential cmake ninja-build python3-venv python3-dev rsync \
    ca-certificates curl wget zip unzip bc file pkg-config
# CMake 4 refuses projects that declare a minimum below 3.5 (some PX4 v1.15.4 sub-projects do)
export CMAKE_POLICY_VERSION_MINIMUM=3.5
[ -x venv/bin/python ] || python3 -m venv venv
PY="$W/venv/bin/python"
"$PY" -m pip --version >/dev/null 2>&1 || "$PY" -m ensurepip --upgrade \
    || { rm -rf venv; python3 -m venv venv; }
"$PY" -m pip install -q pymavlink pyulog numpy pexpect "empy==3.3.4" future "setuptools<81" \
    kconfiglib jinja2 jsonschema pyyaml pyros-genmsg packaging toml
export PATH="$W/venv/bin:$PATH"

# ---- PX4 v1.15.4 with the two-line aiding patch and the simulator wind patch
# (with the wind parameters at zero the simulator is unchanged)
if [ ! -x PX4-Autopilot/build/px4_sitl_default/bin/px4 ]; then
  [ -d PX4-Autopilot/.git ] || git clone --depth 1 -b v1.15.4 --recurse-submodules --shallow-submodules \
      https://github.com/PX4/PX4-Autopilot
  (cd PX4-Autopilot
   for p in px4_v1.15.4_sitl_aiding px4_v1.15.4_sih_wind; do
     git apply --reverse --check "$REPO/patches/$p.patch" 2>/dev/null || git apply "$REPO/patches/$p.patch"
   done
   # a shallow clone has no NuttX tags, which the version header needs (the
   # NuttX sources are not built for SITL; this only fills a version string)
   if [ -e platforms/nuttx/NuttX/nuttx/.git ]; then
     git -C platforms/nuttx/NuttX/nuttx tag | grep -q 'nuttx-[0-9]' || git -C platforms/nuttx/NuttX/nuttx tag nuttx-10.3.0
   fi
   # build-only: newer compilers than the release was written for add warnings
   sed -i '/^[[:space:]]*-Werror$/d' cmake/px4_add_common_flags.cmake
   rm -rf build/px4_sitl_default
   make px4_sitl_default)
fi
PX4="$W/PX4-Autopilot/build/px4_sitl_default"

# ---- ArduCopter 4.5.7, stock and patched --------------------------------
if [ ! -x ap_stock/build/sitl/bin/arducopter ]; then
  [ -d ap_stock/.git ] || git clone --depth 1 -b Copter-4.5.7 https://github.com/ArduPilot/ardupilot ap_stock
  (cd ap_stock && git submodule update --init --depth 1 modules/waf modules/mavlink \
      modules/DroneCAN/DSDL modules/DroneCAN/pydronecan modules/DroneCAN/dronecan_dsdlc \
      modules/DroneCAN/libcanard && ./waf configure --board sitl && ./waf copter)
fi
if [ ! -x ap_patched/build/sitl/bin/arducopter ]; then
  rm -rf ap_patched && cp -a ap_stock ap_patched
  (cd ap_patched && git apply "$REPO/patches/ardupilot_copter-4.5.7_generation_time_fusion.patch" \
      && ./waf configure --board sitl && ./waf copter)
fi

# ---- flights: every set twice, the second pass retries runs that never started
cd "$REPO"
for pass in 1 2; do
  for set in sat-calibration sat-validation; do
    "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/sat"  --airframe a --jobs "$JOBS" --set "$set"
    "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/satB" --airframe b --jobs "$JOBS" --set "$set"
    "$PY" experiments/ardupilot_sitl/run_campaign_ap.py --build "$W/ap_patched" --arm patched --out "$W/runs/apP" --jobs "$JOBS" --set "$set"
  done
  "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/satW" --wind --jobs "$JOBS" --set sat-calibration
  "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/satW" --wind --jobs "$JOBS" --set sat-validation --seeds 40,41,42,43
  "$PY" experiments/ardupilot_sitl/run_campaign_ap.py --build "$W/ap_stock" --arm stock --out "$W/runs/apS" --jobs "$JOBS" --set sat-calibration
  "$PY" experiments/ardupilot_sitl/run_campaign_ap.py --build "$W/ap_stock" --arm stock --out "$W/runs/apS" --jobs "$JOBS" --set sat-validation --seeds 40,41,42,43
done

# ---- repeat rule: a PX4 flight that armed but never left the ground is set aside and re-flown
for round in 1 2 3; do
  for d in sat satB satW; do "$PY" experiments/px4_sitl/set_aside_launch_failures.py "$W/runs/$d"; done
  for set in sat-calibration sat-validation; do
    "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/sat"  --airframe a --jobs "$JOBS" --set "$set"
    "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/satB" --airframe b --jobs "$JOBS" --set "$set"
  done
  "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/satW" --wind --jobs "$JOBS" --set sat-calibration
  "$PY" experiments/px4_sitl/run_campaign.py --px4 "$PX4" --out "$W/runs/satW" --wind --jobs "$JOBS" --set sat-validation --seeds 40,41,42,43
done

# ---- analysis (sat first: the others read its frozen rate) ----------
for s in sat satW satB apP apS; do
  "$PY" experiments/px4_sitl/analyse_sat.py --raw "$W/runs/$s" --suffix "$s"
done
"$PY" experiments/make_paper_figures.py
echo "done: results/px4_sitl/*_headline.json, results/paper_figures/"
echo "runs set aside under the repeat rule: $W/runs/*_launch_failures/launch_failures.csv"
