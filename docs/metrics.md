# Metric definitions

Single source of truth. Workers update this file when they add or change a metric.

## Lap level

| Metric | Definition |
|---|---|
| gap_to_ref_s | own lap time minus reference lap time |
| delta_trace | time_me(d) - time_ref(d) on a common distance grid |
| coast_m | distance where Throttle < 0.05 AND Brake < 0.05 |
| top_speed_kph | max Speed * 3.6 |

## Corner level

Corners are found from local minima of the REFERENCE speed trace (scipy `find_peaks` on -speed,
prominence 6 km/h, distance 40 grid points). Corner window = halfway to previous minimum through
halfway to next minimum. Corner map is cached per track in `data/tracks/<track_slug>.json`
with editable names.

| Metric | Definition |
|---|---|
| time_lost_s | delta_trace at window end minus delta_trace at window start |
| min_speed_kph | min speed inside window |
| brake_point_m | first distance in entry half where Brake > 0.10 |
| brake_diff_m | ref brake_point minus own brake_point (positive = you brake earlier) |
| peak_brake | max Brake in entry half |
| full_throttle_m | first distance after apex where Throttle > 0.98 |
| throttle_late_m | own full_throttle minus ref full_throttle (positive = you are later) |
| corner_coast_m | coast_m inside the window |
| ref_off_track | true if reference PositionType == 4 anywhere in window (curb or track limits use) |
| apex_gear | most common gear within 20 grid points (about 30m) of the reference apex |
| max_steer_deg | max absolute steering wheel angle in the window, degrees |
| steer_extra_pct | your summed absolute steering in the window vs the reference's, percent extra |

## Session level

| Metric | Definition |
|---|---|
| valid_laps | not an out lap (Lap 0), not pit in/out, all sectors present, not under 90% of the median (partial lap with all sectors), lap time <= 107% of session best |
| best_lap_s | min lap time of valid clean laps |
| theoretical_best_s | sum of best individual sectors across valid clean laps |
| on_the_table_s | best_lap_s - theoretical_best_s |
| consistency_sigma_s | std dev of valid clean lap times |
| avg5_s | mean of the 5 fastest valid clean laps |

## Prototype results (sample data, for regression checks)

Own 1:46.168 vs ref 1:42.179 at Daytona Road, Corvette Z06 GT3.R:

| Corner (lap %) | time_lost_s | min speed own/ref | brake_diff_m | throttle_late_m | peak brake own/ref |
|---|---|---|---|---|---|
| 8% | 0.53 | 96 / 99 | -7 | 14 | 0.74 / 0.66 |
| 17% | 0.47 | 78 / 75 | 6 | 9 | 0.63 / 0.70 |
| 31% | 0.43 | 73 / 82 | -9 | 14 | 0.75 / 0.64 |
| 38% | 0.52 | 86 / 97 | -7 | 33 | 0.72 / 0.60 |
| 68% (bus stop) | 1.91 | 134 / 167 | 7 | 4 | 0.87 / 0.68 |

Total gap 3.99s. Coast: own 176m, ref 104m. Ref off-track flag at 68.9%.
Note: the prototype used a fixed 5729m track length; GPS gives about 5695m, so meter values will
shift by under 1%. Time values should match within 0.02s.

## Coaching flags (aar_lib/coach.py)

| Flag | Trigger |
|---|---|
| overdriving_entry | brakes over 5m later than ref AND min speed over 3 km/h lower AND full throttle over 8m later |
| overbraking | peak brake over 0.10 above ref AND min speed over 5 km/h lower |
| coasting | corner coast over 30m more than ref |
| late_throttle | full throttle over 20m later than ref |
| low_gear | your apex gear lower than the reference's |
| ref_curb_use | ref off-track flag in the corner AND over 0.3s lost |
| inconsistent_sector | session's highest sector sigma AND over 0.2s |
| lockup (own lap only) | min front wheel speed under 85% of car speed for 0.1s while brake over 0.3 |
| instability | own countersteer moment (steering and yaw rate opposite, peak yaw over 0.45 rad/s, at least 0.07s) at a corner where the reference had none |
| wheelspin (own lap only) | max rear wheel speed over 108% of car speed for 0.1s while throttle over 0.5 |

FIX = corner with the most time at stake (problems that repeated from the previous session win ties),
using its highest-priority flag. STOP = the habit flag (overdriving_entry, overbraking, coasting) seen
in the most other corners. Training block = 3 planned sessions on the FIX metric; done after 2
sessions in a row that hit the target.

Sample data result: FIX C5 (bus stop) overbraking, with stay-in-4th and ref curb notes folded in; STOP low_gear at C2, C3, C4, C5
(you are one gear lower than the reference at the apex in each);
no lockups or wheelspin on the 1:46.168 lap.

## Report visuals

| Element | Definition |
|---|---|
| brake_before_apex_m | reference apex distance minus brake point (both drivers measured to the reference apex) |
| track map color | time lost per 100m (slope of the delta trace), smoothed over 60m, clamped at plus or minus 0.25s |
| corner zoom | -320m to +280m around the reference apex, widened to include both brake points |
| step targets | halfway from your number toward the reference; minimum speed moves at most 10 km/h per session; peak brake rounded down to 5% |
