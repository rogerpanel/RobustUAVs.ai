# Closed-loop PX4 SITL delay campaign

Flies the attack class of the composition theorem (threshold-evading
forwarding delay on a mesh-delivered aiding stream) against an unmodified PX4
estimator and controller, in cruise, and measures what the paper previously
had to transfer from jamming and spoofing hover flights.

This is software-in-the-loop. Nothing here is a flight on hardware.

## What is simulated

| Part | Implementation |
|---|---|
| Autopilot | PX4 v1.15.4 (EKF2, multicopter position control, navigator), two-line patch in `patches/px4_v1.15.4_sitl_aiding.patch` |
| Vehicle, sensors | PX4's built-in SIH quadrotor, lockstep, headless (no Gazebo needed) |
| Aiding stream | position + velocity fixes at 5 Hz from simulator truth plus noise (0.3 m, 0.2 m/s), delivered as MAVLink `ODOMETRY`; the vehicle's own GNSS is off |
| Relay path | 3 hops; benign residuals resampled from `results/hop_ledger.csv`; 2 malicious hops add the threshold-aware delay of `experiments/tuned_attacker.py` during cruise only |
| Mission | take-off to 30 m, 1 km rectangular circuit, land |

The patch changes (1) `EV_MAX_INTERVAL` from 0.2 s to 2 s, so that the
one-off arrival gap at the onset of a delay does not deselect the aiding
source, and (2) the ODOMETRY handler, so that a non-zero `time_usec` is taken
as the generation time on the shared lockstep clock (zero means "stamp on
arrival"). MAVLink time sync does not converge reliably under lockstep.

## Arms

| Arm | Estimator behaviour |
|---|---|
| `arrival` | reports are stamped on arrival: a stale fix is fused as current |
| `timestamp` | reports are fused at their generation time; the fusion horizon is raised to cover the tolerated age |
| `strict` | as `timestamp`, but the horizon stays at the benign setting, so older reports are dropped (a freshness check) |

PX4 realises a fusion horizon of `0.8 * EKF2_DELAY_MAX` (the buffer is sized
in 10 ms steps but filled with 8 ms samples) and at most 2.04 s (8-bit buffer
index). A report more than 100 ms older than the horizon is discarded.

## Reproduce

```bash
git clone --depth 1 --branch v1.15.4 --recursive https://github.com/PX4/PX4-Autopilot.git
```

```bash
cd PX4-Autopilot && git apply /path/to/this/repository/patches/px4_v1.15.4_sitl_aiding.patch && make px4_sitl_default
```

```bash
pip install pymavlink pyulog numpy
```

```bash
python3 experiments/px4_sitl/run_campaign.py --px4 PX4-Autopilot/build/px4_sitl_default --out /data/px4_campaign --jobs 3
```

```bash
python3 experiments/px4_sitl/analyse_campaign.py --raw /data/px4_campaign
```

The last command reduces the raw logs to `results/px4_sitl/series/` (5 Hz
true and estimated position during cruise, committed) and recomputes every
table. Without `--raw` it recomputes from the committed series only.

On a shallow clone the NuttX submodule may lack the tag the version header
needs; `git -C platforms/nuttx/NuttX/nuttx tag nuttx-10.3.0` fixes the build.

## Outputs (`results/px4_sitl/`)

| File | Content |
|---|---|
| `px4_delay_runs.csv` | one row per flight: status, realised delay, estimate error, route deviation, attributable values, certified bounds |
| `px4_delay_summary.csv` | per arm, threshold and airspeed |
| `px4_delay_gamma.csv` | delay-to-position rate per arm and airspeed |
| `px4_delay_headline.json` | the numbers the paper quotes |
| `px4_delay_windows.jsonl`, `px4_delay_pairings.jsonl` | schema-valid `AttackWindow` and `CrossLayerPairing` records with `pairing_basis = measured_same_platform` |

## Calibrate-then-validate campaign (saturating attacker)

The certified interface rate is calibrated and tested on a second campaign in
which each malicious hop holds every report until its residual is 5 ms below
the threshold (`--attacker saturating`), which spends essentially the whole
hidden budget `H * theta`.

| Set | Flights (attacked) | Seeds | Airspeeds (m/s) | Route | Thresholds (s) |
|---|---|---|---|---|---|
| calibration | 36 | 37-39 | 5, 10, 15 | rectangle | 0.25, 0.5, 0.75, 0.9 |
| held-out seeds | 48 | 40-43 | 5, 10, 15 | rectangle | same |
| off-grid speeds | 16 | 44, 45 | 7.5, 12.5 | rectangle | same |
| held-out route | 24 | 46, 47 | 5, 10, 15 | zigzag | same |
| off-grid thresholds | 12 | 48, 49 | 5, 10, 15 | rectangle | 0.375, 0.625 |

Every attacked flight is paired with benign flights of the same seed, airspeed
and route. The interface ratio of a flight is its largest attributable
estimate error over the cruise divided by `H * theta`; the calibrated rate is
the largest ratio over the calibration set, and the validation sets test
`error <= rate * H * theta` and `route deviation <= rate * H * theta * exp(L*T_c)`.

```bash
python experiments/px4_sitl/run_campaign.py --px4 $PX4_BUILD --out $RAW --set sat-calibration --jobs 3
python experiments/px4_sitl/run_campaign.py --px4 $PX4_BUILD --out $RAW --set sat-validation  --jobs 3
python experiments/px4_sitl/analyse_sat.py --raw $RAW
```

Outputs: `px4_sat_runs.csv`, `px4_sat_summary.csv`, `px4_sat_headline.json`,
`px4_sat_pairings.jsonl`, `px4_sat_windows.jsonl`, and reduced series under
`series/*_sat.*`.

### Runs that are not in the analysis

`results/px4_sitl/px4_sat_excluded_runs.csv` lists every run that was flown
or attempted and is not analysed, with the reason:

* **Overloaded batch (309 runs, discarded in full).** The first pass ran five
  simulator instances on a four-core host. Lockstep simulation fell behind,
  the estimator dropped external-vision reports in benign and attacked flights
  alike (fused fraction below 1 in 19 benign and 54 attacked flights, which
  never happens otherwise), and two flights disarmed on a sensor timeout. The
  whole batch was discarded and the campaign re-flown with `--jobs 3`; in the
  re-flown campaign the fused fraction is 1.0 in every flight. Do not run more
  instances than cores minus one.
* **Launch failures.** A run that fails before take-off is repeated; a run is
  never repeated for anything that happens in the air. Four runs (one benign)
  armed but did not leave the ground and were flown again. Five runs (three
  attacked, all in validation sets, and two benign) never armed in nine or
  more attempts and are absent, which is why 97 rather than 100 validation
  flights are analysed.

## Transfer campaign on a second airframe (protocol fixed before flying)

This section was committed before any flight of the second airframe was
flown, apart from two probe flights (seed 30, not part of any set) that
checked the vehicle takes off and completes the circuit.

**Airframe B** (`--airframe b`): a 2.5 kg quadrotor with 0.3 m arms, inertia
0.06/0.06/0.10 kg m^2, 10 N per motor (thrust-to-weight 1.63 against 2.04) and
drag coefficient 0.6, against the 1 kg, 0.2 m, 0.025/0.025/0.03 kg m^2, 5 N,
0.3 vehicle of the main campaign. Estimator, controller gains, attacker,
routes, seeds, grids and analysis are those of the main campaign, unchanged.

```bash
python experiments/px4_sitl/run_campaign.py --px4 $PX4_BUILD --out $RAW_B --set sat-calibration --airframe b --jobs 3
python experiments/px4_sitl/run_campaign.py --px4 $PX4_BUILD --out $RAW_B --set sat-validation  --airframe b --jobs 3
python experiments/px4_sitl/analyse_sat.py --raw $RAW_B --suffix satB
```

Two questions, each with its test fixed here:

1. **Does the constant transfer?** The rate calibrated on airframe A
   (`gamma_cl_m_s` in `px4_sat_headline.json`) is applied unchanged to every
   attacked flight of airframe B. Reported: the number of flights whose
   attributable estimate error is within `gamma * H * theta`, the number whose
   attributable and raw route deviation are within the tube, and the largest
   ratio. A ratio above the frozen rate means the constant does not transfer
   and is reported as such.
2. **Does the procedure transfer?** Airframe B is calibrated on its own
   seeds 37-39 and its own rate is tested on its held-out sets, exactly as for
   airframe A.

Launch failures are handled by the rule above: repeated only for a failure
before take-off, with every excluded run listed.

## Wind-and-gust stress campaign (protocol fixed before flying)

The transfer campaigns happened to land on stacks with a lower interface ratio
than the calibration source, so the frozen rate was not challenged. This
campaign perturbs the source stack itself (PX4, airframe A) with a disturbance
the calibration never saw.

* Simulator change: `patches/px4_v1.15.4_sih_wind.patch` adds wind to the SIH
  multicopter model (drag acts on the air-relative velocity). Wind is a
  constant 6 m/s from a seed-dependent direction (`47 x seed mod 360` degrees)
  plus gusts, a first-order Gauss-Markov process per horizontal axis with
  2 m/s standard deviation and a 2 s time constant, seeded by the flight seed.
  With the wind parameters at zero the model is the one of the main campaign.
* Flights: `--wind`, tags end `_satW`. The calibration set (seeds 37-39) and the
  held-out-seed block (seeds 40-43), same jobs as the main campaign.
* Test (the one that counts): the rate frozen from the calm campaign
  (3.39 m/s) is applied unchanged to every attacked windy flight, paired with
  the windy benign flight of the same seed, speed and route (same wind
  sequence). Reported: flights inside the estimation bound and inside the
  tube, and the largest ratio. The windy calibration ratio is reported too.
  If the frozen rate fails, that is reported as the boundary of the claim.
* Repeats: only for a failure before take-off, listed as before.

    python run_campaign.py --px4 <build> --out runs/satW --wind --jobs 3 --set sat-calibration
    python run_campaign.py --px4 <build> --out runs/satW --wind --jobs 3 --set sat-validation --seeds 40,41,42,43
    python analyse_sat.py --raw runs/satW --suffix satW

## Re-flying everything on another machine

`experiments/reproduce_closed_loop.sh` builds PX4 and both ArduCopter binaries,
flies all campaigns and runs the analysis. The toolchain it was developed with
is Ubuntu 24.04's; on a newer host use a container:

    docker run --rm -it -v "$PWD":/repo -v /opt/w2f:/opt/w2f -w /repo ubuntu:24.04 \
        bash -c 'JOBS=3 bash experiments/reproduce_closed_loop.sh /opt/w2f 2>&1 | tee /opt/w2f/reproduce.log'
