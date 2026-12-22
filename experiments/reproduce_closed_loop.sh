#!/usr/bin/env bash
# Rebuild both autopilots and re-fly every closed-loop campaign of the paper.
#
#   bash experiments/reproduce_closed_loop.sh [WORKDIR]      (default: /opt/w2f)
#
# Needs: Ubuntu 22.04/24.04, 4+ cores, about 60 GB of disk, 8-10 hours.
# The individual steps were run for the paper; this wrapper as a whole was
# not run end to end. Never raise JOBS above (cores - 1): an overloaded host
# drops aiding reports and the batch has to be discarded.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
W="${1:-/opt/w2f}"; JOBS="${JOBS:-3}"
mkdir -p "$W"; cd "$W"

sudo apt-get update
sudo apt-get install -y git build-essential cmake ninja-build python3-venv python3-dev rsync
python3 -m venv venv
PY="$W/venv/bin/python"
"$W/venv/bin/pip" install -q pymavlink pyulog numpy pexpect "empy==3.3.4" future "setuptools<81" \
    kconfiglib jinja2 jsonschema pyyaml pyros-genmsg packaging toml
export PATH="$W/venv/bin:$PATH"

# ---- PX4 v1.15.4 with the two-line aiding patch and the simulator wind patch
# (with the wind parameters at zero the simulator is unchanged)
if [ ! -x PX4-Autopilot/build/px4_sitl_default/bin/px4 ]; then
  git clone --depth 1 -b v1.15.4 --recurse-submodules --shallow-submodules \
      https://github.com/PX4/PX4-Autopilot
  (cd PX4-Autopilot && git apply "$REPO/patches/px4_v1.15.4_sitl_aiding.patch" \
      && git apply "$REPO/patches/px4_v1.15.4_sih_wind.patch" && make px4_sitl_default)
fi
PX4="$W/PX4-Autopilot/build/px4_sitl_default"

# ---- ArduCopter 4.5.7, stock and patched --------------------------------
if [ ! -x ap_stock/build/sitl/bin/arducopter ]; then
  git clone --depth 1 -b Copter-4.5.7 https://github.com/ArduPilot/ardupilot ap_stock
  (cd ap_stock && git submodule update --init --depth 1 modules/waf modules/mavlink \
      modules/DroneCAN/DSDL modules/DroneCAN/pydronecan modules/DroneCAN/dronecan_dsdlc \
      modules/DroneCAN/libcanard && ./waf configure --board sitl && ./waf copter)
fi
if [ ! -x ap_patched/build/sitl/bin/arducopter ]; then
  cp -a ap_stock ap_patched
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

# ---- analysis (sat first: the others read its frozen rate) ----------
for s in sat satW satB apP apS; do
  "$PY" experiments/px4_sitl/analyse_sat.py --raw "$W/runs/$s" --suffix "$s"
done
"$PY" experiments/make_paper_figures.py
echo "done: results/px4_sitl/*_headline.json, results/paper_figures/"
echo "PX4 flights with status 'flight did not finish' and no waypoint reached stalled before take-off:"
echo "move their files out of the run directory and run this script again (experiments/px4_sitl/README.md)."
