# Second execution of the closed-loop campaigns

Every closed-loop campaign was flown a second time, on another host (Ubuntu
26.04, gcc 15, CMake 4) with `experiments/reproduce_closed_loop.sh`. This
folder holds that execution's headline, per-run and summary files and the list
of launches it set aside under the repeat rule. Flight series are not included.

Closed-loop flights are not repeatable flight by flight: the relay process runs
beside the simulator and not in lockstep with it. `comparison_frozen_rate.json`
applies the rate frozen from the first execution (3.3861 m/s) to both.

| | first execution | second execution |
|---|---|---|
| PX4 airframe A: calibrated rate | 3.39 m/s | 3.28 m/s |
| PX4 A, wind: attacked flights inside estimate bound / tube | 83 / 83 of 83 | 81 / 81 of 81 |
| PX4 airframe B: inside estimate bound / tube | 136 / 136 of 136 | 134 / 135 of 135 |
| ArduCopter patched: inside estimate bound / tube | 136 / 136 of 136 | 136 / 136 of 136 |
| ArduCopter stock: attacked missions completed | 21 of 84 | 21 of 84 |

The one flight outside the estimate bound in the second execution
(`timestamp_th0.9_v15_s41_h2550_satB`) has a ratio of 3.81 m/s; the same seed
gave 2.20 m/s in the first.
