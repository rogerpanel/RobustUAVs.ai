# Second autopilot: ArduCopter 4.5.7 SITL (protocol fixed before flying)

The closed-loop campaign of `experiments/px4_sitl` is repeated on a second,
independently developed autopilot. Estimator (EKF3 instead of EKF2),
controller (ArduCopter's S-curve waypoint navigation instead of PX4's
position controller) and simulated vehicle (ArduPilot's SITL quadrotor
instead of PX4's SIH model) all differ. Route, aiding stream (5 Hz position
and velocity fixes, 0.30 m and 0.20 m/s noise), three-hop relay path with two
malicious hops, saturating attacker, seeds, speeds, thresholds and fusion
horizons are the ones of the PX4 campaign; the job lists are imported from
`px4_sitl/run_campaign.py` and the constants from `px4_sitl/run_delay_flight.py`.

## Two arms

* **stock** – unmodified `Copter-4.5.7`. Read from the source before any
  flight: `GCS_MAVLINK::correct_offboard_timestamp_usec_to_ms` re-estimates the
  sender's clock offset from the transport, so a persistent relay delay is
  absorbed into the offset, and EKF3 limits the external-navigation delay to
  250 ms. Stock ArduPilot therefore does not satisfy the certificate's
  condition that a report is fused at its generation time.
  `VISO_DELAY_MS = 250` (the largest value it honours) in every flight.
* **patched** – `patches/ardupilot_copter-4.5.7_generation_time_fusion.patch`
  (three small changes): the ODOMETRY timestamp is taken as sent, it is not
  shifted by `VISO_DELAY_MS`, and the 250 ms cap on the fusion horizon is
  lifted. `VISO_DELAY_MS = 0.8 x horizon_ms`, the horizon the PX4 flights
  realise for the same job.

## What is tested (written before the campaign flights)

1. *Condition, stock arm.* Expectation: without generation-time fusion the
   estimator error attributable to the attack grows with speed x delay and
   the bound calibrated on PX4 does not hold. Reported whatever the outcome.
2. *Constant transfer, patched arm.* The rate frozen from the PX4 campaign
   (3.39 m/s, `results/px4_sitl/px4_sat_headline.json`) is applied unchanged
   to every attacked flight: count of flights inside the estimation bound and
   inside the tube.
3. *Procedure transfer, patched arm.* The rate is calibrated on ArduPilot's
   own calibration flights (seeds 37-39) and tested on its held-out flights
   (seeds 40-49: new seeds, off-grid speeds, the zigzag route, off-grid
   thresholds), exactly as for PX4.

Metrics, pairing with the same-seed benign flight and the rule for repeated
runs (only a run that failed before take-off is repeated; every excluded run
is listed) are those of the PX4 campaign. No more than three simulator
instances run at a time. The stock arm flies the calibration set and the
held-out-seed block; the patched arm flies the full calibration and
validation sets.

Before the campaign, seven probe flights on seed 30 (not a campaign seed) were
used to debug the harness; they are not analysed. They showed that the stock
binary, attacked at theta = 0.9 s and 15 m/s, raises ArduPilot's EKF-variance
failsafe and lands before the first waypoint, so for the stock arm mission
completion is reported next to the error figures. A stock flight that ends
this way has started and is not repeated.

## Reproduce

    git clone --depth 1 -b Copter-4.5.7 https://github.com/ArduPilot/ardupilot stock
    (cd stock && git submodule update --init --depth 1 modules/waf modules/mavlink \
        modules/DroneCAN/DSDL modules/DroneCAN/pydronecan modules/DroneCAN/dronecan_dsdlc \
        modules/DroneCAN/libcanard && ./waf configure --board sitl && ./waf copter)
    cp -r stock patched
    (cd patched && git apply <repo>/patches/ardupilot_copter-4.5.7_generation_time_fusion.patch && ./waf copter)
    python run_campaign_ap.py --build patched --arm patched --set sat-calibration --out runs/apP --jobs 3
    python run_campaign_ap.py --build patched --arm patched --set sat-validation  --out runs/apP --jobs 3
    python run_campaign_ap.py --build stock --arm stock --set sat-calibration --out runs/apS --jobs 3
    python run_campaign_ap.py --build stock --arm stock --set sat-validation --seeds 40,41,42,43 --out runs/apS --jobs 3
    python ../px4_sitl/analyse_sat.py --raw runs/apP --suffix apP
