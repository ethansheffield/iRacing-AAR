# Metric definitions

Single source of truth. Workers update this file when they add or change a metric.

## Lap level

| Metric | Definition |
|---|---|
| gap_to_ref_s | own lap time minus reference lap time |
| delta_trace | time_me(d) - time_ref(d) on a common distance grid |
| coast_m | distance where Throttle < 0.05 AND Brake < 0.05 |
| top_speed_kph | max Speed * 3.6 |

## Sector level (what the report shows, W7)

The report shows sectors, not corners. Corner detection is wrong on some tracks (too many corners on Daytona Road
Course, repeated names on the Nordschleife), so **every corner based view is off until a reliable corner data source
exists**: corner cards and zoom charts, time lost per corner, the corner timing table, the corner trend, and the
corner labels on the track map. `corners.py` and the `lap_corners` table stay (the coach rules and the braking tips
still use corner rows internally); nothing from them is drawn.

Sectors come from the track's own split points (`session_meta.sector_starts_json`, SplitTimeInfo, `aar_lib/sectors.py`).
Sector k runs from split point k to split point k+1 (the first split starts S1 and anything before it is S1 too, the
same numbering as `braking.sector_of`). With no stored split points (never probed) the lap is cut into as many equal
parts as the session export has sectors, and the timing table says so.

| Metric | Definition |
|---|---|
| sector time_lost_s | change of the gap trace across the sector. S1 starts at 0 and the last sector ends at the lap time difference (the number shown at the line), so the parts add up to that total exactly; the rounding left over goes to the largest part |
| pct_of_gap | the sector's time lost as a percent of the gap, 0 when this lap is not slower |
| min / top speed | lowest and highest speed in the sector, this lap and the comparison lap |
| peak brake | highest Brake (0..1) in the sector |
| brake m | distance with Brake above 0.10 |
| full throttle % | share of the sector with Throttle above 0.98 |
| coast m | distance with Throttle and Brake both under 0.05 |
| max steer | highest absolute steering wheel angle in the sector, degrees |
| sector card / zoom | one per sector, worst first (the first three are drawn). x is metres from the sector start, ticks show track metres; speed, brake and throttle of both laps. The FIX and STOP mini traces use the zoom of the sector that holds the tip zone's corner (its map anchor, else the reference's min-speed point) |
| map badge | one numbered badge per sector at the sector's midpoint (report v14), ring in the sector's loss tone, 13 px number, sized in screen px whatever the window width. A white dot marks each sector start. The badges sit on the line by design (aar-audit `visual.label_on_marks` will see them). `visuals.place_labels` is kept but no longer used by the map. Each map point carries its distance in metres (`dist_m`) so the map and the full lap chart share one cursor |
| text naming a corner | the coach rules and braking tips name the sector and the distance, `S5 (corner at 3896 m)`, or `S5 zone 1 (corner at 3896 m)` for braking zones; a name the driver typed in the corner map wins. Corner rows keep their old name as the key |

## Corner level (not shown, see above)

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
| valid_laps | not an out lap (Lap 0), not a start lap (below), not pit in/out, all sectors present, not under 90% of the median (partial lap with all sectors), lap time <= 107% of session best |
| iRacing untimed lap | an .ibt lap is not clean when iRacing published `LapLastLapTime` -1 for it (stored as `iracing_invalid`; the summary clean flag is no off-track sample, no incident point, and not this). iRacing gives -1 to laps it invalidates. A lap whose `LapLastLapTime` simply did not change after the line is not treated as untimed (see docs/lap1-investigation.md) |
| start lap | Race sessions only: the first timed lap of the session (lap counter 1 at the first line crossing of the first .ibt file, not starting on pit road). It is a rolling or standing start lap, timed line to line from 23 to 42 m/s with the field around, so it is not a flying lap. It stays in the lap list (export column `Start lap` 1, lap number kept) with the reason "start lap", and like an out lap it is left out of valid laps, best lap, theoretical best, sector bests, avg5, consistency, clean lap counts, settled laps and the braking clean laps. Qualifying, practice and test lap 1 are not touched. A session whose only clean lap was the start lap has no clean lap and uses the "No clean laps this session" basis |
| pit in, pit out (.ibt) | pit out: on pit road (OnPitRoad) at the first sample of the lap. Pit in: on pit road at the last sample of the lap, or a mid-lap drive-through: drove onto pit road during the lap and stayed on it at least 2 s (`PIT_ENTRY_MIN_S`, measured on SessionTime; shorter blips are flicker). Leaving pit road at the start of an out lap is not an entry. Pit in and pit out laps stay in the lap list and are left out of the same stats as the start lap: valid laps, best lap, theoretical best, sector bests, avg5, consistency, clean lap counts, settled laps and the braking clean laps |
| best_lap_s | min lap time of valid clean laps |
| theoretical_best_s | sum of the best individual sectors across valid clean laps, each sector rounded to 3 dp first (the values the Sectors table shows, so the parts on screen add up to the total on screen). Capped at best_lap_s: the export rounds sectors, so the sum can land a fraction above the real best lap, and a theoretical best slower than the best lap is never shown |
| on_the_table_s | best_lap_s - theoretical_best_s (rounded to 3 dp, so it equals the two numbers shown) |
| gap at the line (`compare.summary.gap_s`) | this lap's lap time minus the comparison lap's lap time. The one number shown in the header pill, the Summary card and the Full lap heading. The delta trace stops at 0.999 of the lap on its own clock, so its end (`trace_end_s`) is not the lap gap and is never shown as one |
| typical lap | the median clean lap after warm-up (settled), a real lap that was driven (the best lap itself left out; the lap at index n // 2 of the sorted times). One meaning everywhere: the Avg best 5 card line and the "Best lap vs your typical lap" section show this same lap. Not a median of all laps and not a lap summed from sectors |
| consistency_sigma_s | std dev of valid clean lap times (all laps, warm-up included; shown as a sub-line) |
| settled laps | per run, laps from the first one within 1% of that run's best lap onward (earlier laps are warm-up) |
| settled_sigma_s | std dev of settled lap times. The headline consistency number in the report and the library. Good under 0.2s, amber under 0.4s |
| settled_spread_s | slowest minus fastest settled lap |
| warmup_laps | clean laps before the run settled |
| avg5_s | mean of the 5 fastest valid clean laps |
| trend_s_per_lap (stint) | slope of a straight-line fit of settled lap time against lap number, 3 or more settled laps |

## Sector level (session export, no reference needed)

| Metric | Definition |
|---|---|
| best | fastest time in the sector over the basis laps |
| typical sector | median sector time over settled laps (all basis laps if fewer than 2 settled), shown in the "Typical sector" column. The typical sectors do not make a lap that was driven; the footer says "Your typical sectors add up to X more than your best sectors" |
| typical_loss | typical sector minus best. The largest one is flagged "biggest gap" and drives the no-reference focus |
| best_lap_delta | the session's best lap's sector time minus the best sector time |
| spread | std dev of the sector time over the same laps as typical |

## Session insights (aar_lib/insights.py)

Rules that turn the session export into sentences. Every number comes from the metrics above.

| Insight | Trigger |
|---|---|
| Warm-up / On pace early | warm-up laps exist / the first clean lap was already settled |
| Consistency | 3 or more settled laps; verdict steady under 0.2s, a bit up and down under 0.4s; names an outlier lap over 1.0s off best |
| Where your normal lap loses time | the two sectors with typical_loss of at least 0.05s |
| Left on your best lap | the sector with the largest best_lap_delta of at least 0.05s |
| Pace faded / Still improving | settled slope above +0.05 / below -0.05 s per lap, with 5 or more settled laps in the run |
| Incidents | valid laps that were not clean, when clean laps exist |
| Best lap came last | best lap is the last settled lap, 3 or more settled laps |
| Next session focus | sector with the largest typical_loss (at least 0.05s); target = best + half the typical loss. Lists the corners in that sector when a comparison lap exists (sector edges found on the best lap's telemetry by cumulative sector time) |

## References

| Case | What the report compares with |
|---|---|
| Garage 61 reference in `refs` | that lap; coaching and training blocks as before |
| no Garage 61 reference | your fastest own lap on the car and track from another session ("Your PB"); coaching text says "your best lap"; no training blocks (they need a fixed reference). Laps in hidden sessions, and any own lap within 0.002s of this session's best (the Garage 61 copy of the same drive), are skipped |
| this session is your PB | your previous best ("NEW PB"); sector bars show time gained; no Fix/Stop coaching, the session insights focus is used |
| best vs typical | the session's best lap against its median settled clean lap, extracted from the session .ibt on first render and cached in `typical/` |

### Choosing the reference (W9)

Every Garage 61 lap added for a car and track stays in `laps` (`is_own = 0`) and is an option in the dropdown in the
report header, newest added first, followed by "Your PB" (`own_pb`, what `db.own_reference` returns). The dropdown
shows when there is more than one option.

- **Default.** `refs` holds the chosen default per car and track: a Garage 61 `lap_id`, or `own_pb`. A lap added from
  the report upload or the inbox becomes the default, even when it is slower than the current one. A lap that was
  already known when it comes in again does not change the default.
- **Switching.** Picking an option in the report makes it the default for that car and track from then on and
  rebuilds only the report on screen (`POST /api/reference`). Other sessions are not recompared or rebuilt.
- **Older reports keep theirs.** `session_ref` stores the reference each session's report was built with. A report
  uses its own stored choice first, then the car and track default, then your own PB, and stores what it used. A
  `REPORT_VERSION` bump rebuilds a report against the same reference. A session with no stored choice (not built
  yet) follows the default. If a stored Garage 61 lap's file is gone, the report falls back to your own PB.
- **Upload.** Another driver's lap uploaded from a report is added to the list and becomes the default and that
  session's choice. Your own laps uploaded this way are added to your laps, never used as a reference.
- **Existing databases.** On first start after W9 each session gets the reference its report already used (the
  fastest Garage 61 lap on its car and track, else `own_pb`), so no current report changes.

Reports carry `REPORT_VERSION` (aar_lib/report.py). The app rebuilds a report when it is opened if the stamp is
older, or if a corner names file for that track is newer than the report.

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
| overbraking | peak brake over 0.10 above ref AND min speed over 5 km/h lower; only when the reference is your own lap (same rig, braking._same_rig), never against another driver's pedal |
| coasting | corner coast over 30m more than ref |
| late_throttle | full throttle over 20m later than ref |
| low_gear | your apex gear lower than the reference's. Both apex gears are kept in lap_corners (apex_gear, ref_apex_gear), so low_gear counts as repeated from the previous session; rows saved before that have no gear and never repeat it |
| ref_curb_use | ref off-track flag in the corner AND over 0.3s lost |
| inconsistent_sector | session's highest sector spread (settled laps) AND over 0.2s |
| lockup (own lap only) | min front wheel speed under 85% of car speed for 0.1s while brake over 0.3 |
| instability | own countersteer moment (steering and yaw rate opposite, peak yaw over 0.45 rad/s, at least 4 samples at 60 Hz, about 0.07s, scaled to the lap's real sample rate from its t column) at a corner where the reference had none |
| wheelspin (own lap only) | max rear wheel speed over 108% of car speed for 0.1s while throttle over 0.5 |

FIX = corner with the most time at stake (problems that repeated from the previous session win ties),
using its highest-priority flag. STOP = the habit flag (overdriving_entry, overbraking, coasting) seen
in the most other corners. Training block = 3 planned sessions on the FIX metric; done after 2
sessions in a row that hit the target. No overbraking block starts against another rig, and an active overbraking
block (stored before this rule) ends as expired the first time it would be judged against another rig.

Sample data result: FIX C5 (bus stop) overbraking, with stay-in-4th and ref curb notes folded in; STOP low_gear at C2, C3, C4, C5
(you are one gear lower than the reference at the apex in each);
no lockups or wheelspin on the 1:46.168 lap.

## Report visuals

| Element | Definition |
|---|---|
| brake_before_apex_m | reference apex distance minus brake point (both drivers measured to the reference apex) |
| track map color | thin grey base line; colour only where the gap trace moves: losing stretches (time lost per 100 m at or above 0.02 s, smoothed over 60 m) from the small loss fill to the big loss colour and from 4 to 12 screen px thick as the rate goes to 0.25 s per 100 m; gaining stretches (at or below -0.02 s per 100 m) green at 4 px |
| corner zoom | not shown (corner views are off). The sector zoom replaces it, see Sector level |
| step targets | halfway from your number toward the reference; minimum speed moves at most 10 km/h per session; peak brake rounded down to 5% |
| full lap traces | gap, speed, throttle, brake and gear of both laps on the 400 point downsampled grid, x in metres (`dist` = lap % x track length). No hover tooltip: one shared cursor (`setCursor(dist_m)`) draws a line through every lane, a dot on each trace and a small box per lane with both values, and a readout above the chart (metres, sector and its range, gap). Hovering the track map within 20 px of the line moves the same cursor; the sector cards join it when the cursor is inside their sector. The cursor stays where it was left |
| sector grid | every basis lap of the session by sector; each cell is that lap's sector time minus the best time in that sector this session; color full at 0.6s |
| friction circle | LatAccel and LongAccel of this lap in g, smoothed over 5 samples (`GG_SMOOTH`); dots, peaks and the limit all come from that one signal. Your limit = 99th percentile of total g (`GG_LIMIT_PCTL`), drawn as a white ring with a dashed ring at half of it. Outer edge = the largest drawn point rounded up to 0.5 g, capped at 1.6 x the limit (`GG_MAX_EDGE_X`) so a kerb spike (101: one 11.5 g sample) cannot set the scale; points past the cap are drawn on the edge and counted ("N off scale"). Dots past the limit, and every dot inside a countersteer window (stability.countersteer_windows), are drawn in the loss colour: a slide, kerb or lock-up. 300 evenly spaced points plus up to 200 flagged ones. LatAccel is positive to the left in iRacing (it follows yaw rate and steering), so left turns plot on the left. Peak braking = 99th percentile of -LongAccel, peak cornering = 99th percentile of absolute LatAccel |
| tyre temps | lap average of each tireTemp channel (Garage 61) or tempCL, tempCM, tempCR channel (.ibt, same left to right order), shown inside, middle, outside (left tyres reversed so index 0 is the inside); panel hidden when the lap has no tyre channels |
| brake bias | median dcBrakeBias over the lap, this lap ("you 57.0%") and the comparison lap ("<ref> 56.0%"). A channel that is flat (spread under 0.05) within 0.1 of 50% is the sim's default, not a setting (101 records 49.98 on every sample), so it is hidden |

## Distance base (aar_lib/distance.py)

Metres come from the official track length (`TrackLength` in the session's .ibt YAML), not GPS.
GPS is kept only for drawing the track map. Constants sit at the top of `distance.py`.

| Metric | Definition |
|---|---|
| dist_m | LapDistPct * track_length_m. The start-finish wrap is unwrapped (a drop of more than half a lap adds one track length, then the lap is shifted so its bulk sits in 0..track_length_m; samples from before the line are negative). Samples more than 1 m behind the furthest distance so far are dropped (pit and reset noise), and so are exact repeats |
| 1 m grid | 0 to track_length_m in 1 m steps. Every numeric channel linear; Gear, flags (ABSActive, BrakeABSactive, PositionType and similar) and any bool or integer column take the nearest sample. Outside the sampled range the edge value is held |
| reference distance | LapDistPct present: own session's track_length_m, confidence high. Only a metre distance column (`LapDist`): scaled so its largest value equals track_length_m, confidence high. Neither: cumulative GPS distance (scaled to track_length_m when known), confidence low |
| time on grid | elapsed s = sum of 1 m / max(v, 5 m/s) over the grid steps |
| phase loss_s | sum over grid metres start <= d < end of (1 / v_own - 1 / v_ref), both speeds floored at 5 m/s. Positive means own is slower. A metre with NaN speed adds nothing |
| compare distance axis | `align.align(..., track_length_m=)` uses the official length when it is a positive number; None, 0 or NaN keeps the old mean GPS length of the two laps |

## Channel probe and session meta (aar_lib/channels.py)

Every Phase 1 metric checks its channels before it runs and is skipped with a stated reason when one is missing.

| Item | Definition |
|---|---|
| probe | per .ibt file: every channel's name, unit and array length (1, or 6 for `_ST` channels) from the variable table, the tick rate from the header, car (screen name, `CarPath`, `CarID`) and track (`TrackID`, `TrackName`, `TrackConfigName`). Header and YAML only, never the sample block. Stored at import in `ibt_probe` and `ibt_channels`, keyed by the .ibt path |
| session_meta | per session, from the YAML: track_length_m, track_id, track_name, track_config, num_turns, redline_rpm, sl_first/shift/last/blink_rpm, gears_fwd, est_lap_s, fuel_max_l, sector_starts (sorted `SectorStartPct`), car_id, car_path, tick_rate. Filled the first time the session's report builds, from a stored probe or the .ibt if still on disk |
| probe_state | `ok`, or `probe_unavailable` when no .ibt for the session is known or on disk (Garage 61 sessions, deleted files). Phase 1 metrics skip such sessions with that reason |
| track_length_m | `TrackLength` text parsed to metres: km x 1000, mi x 1609.344, m as is, a bare number is km. "5.6873 km" (Daytona Road Course) gives 5687.3 |
| REQUIRES / PREFERS check | `channels.check(REQUIRES, own, ref)` returns (ok, missing). Own-lap names come bare, reference names carry `ref:` (for example `ref:LongAccel`). `missing_preferred(PREFERS, ...)` lists absent optional channels and never blocks. A channel set is an .ibt probe or a plain set of CSV column names; `ABSActive` in a CSV counts as `BrakeABSactive` |
| doctor "Phase 1 channels" | information only, never FAIL: per car seen in the last IBT_RECENT_DAYS, how many of Brake, BrakeRaw, LFbrakeLinePress, RFbrakeLinePress, BrakeABSactive, BrakeABSCutPct, LongAccel, SteeringWheelAngle, YawRate, Lat, Lon, dcABS its files carry, from the stored probe rows (one .ibt header read for a car with none, at most 5 per run) |

### Garage 61 reference CSV columns (checked on Corvette Z06 GT3.R laps, Daytona and Interlagos)

| Column | Unit and notes |
|---|---|
| Speed | m/s |
| LapDistPct | 0 to 1 |
| Lat, Lon | degrees |
| Brake, Throttle, Clutch | 0 to 1 (Brake is a fraction, the same as the .ibt; do not rescale) |
| RPM, Gear | rpm, gear number |
| SteeringWheelAngle | rad |
| ABSActive | flag; the .ibt name is BrakeABSactive |
| LatAccel, LongAccel, VertAccel | m/s^2 |
| Yaw, YawRate | rad, rad/s |
| PositionType | 0 unknown, 1 pit lane, 2 pit stall, 3 on track, 4 off track |
| dcBrakeBias, dcABS, dcTractionControl | in-car settings |
| LFspeed, RFspeed, LRspeed, RRspeed | wheel speeds, plus tyre pressures, ride heights, shock data and tyre temps per corner |
| SessionTime | .ibt laps written from this version on: seconds since the lap's first sample; `loaders.load_lap` uses it for t |

Not in the CSV: a time column for Garage 61 laps and older .ibt laps (rows are 60 per second, t is a uniform clock), line pressure, BrakeRaw, BrakeABSCutPct, track temperature,
wetness and fuel. Peak brake comparisons against a Garage 61 lap are made relative to each lap's own peak.


## Clean laps and braking zones (aar_lib/braking.py)

Groundwork for the braking suite. Constants sit at the top of `braking.py`. Distances are metres on the 1 m grid
from `distance.py` (official track length). Time thresholds use real sample times (index / tick rate from the
.ibt header, 60 per second for CSV laps).

| Item | Definition |
|---|---|
| clean lap | all of: valid (session.py rules: not an out, start, pit in or pit out lap, all sectors present, not a partial lap); no PlayerTrackSurface sample off track (-1 or 0) or on pit road (1 or 2) when the channel exists; summary clean flag set (no off-track sample, no incident); settled (session.py warm-up rule per run, applied to the laps left so far); lap time at most 107% of the median of the settled laps; TrackWetness (most common value over the lap) equal to the reference lap's when both are known. Garage 61 references carry no wetness, so the check is skipped for them. Every other lap gets one reason |
| laps needed | fewer than 3 clean laps: no corner tips, and the summary says how many more clean laps are needed |
| braking zone | starts where Brake (clamped to 0..1) goes above 0.05 and stays there for 0.2 s or 10 m. Dips below 0.05 shorter than 0.1 s stay inside the zone. Brake off = first metre of a release that stays below 0.05 for 0.1 s. Zones closer than 20 m (brake off to next brake on) merge. A zone braking over the start/finish line (the lap's last zone ends and its first zone starts less than 20 m apart across the line) is joined into one zone: brake on at the end of the lap, brake off and min-speed point read on into the start of the same lap (so they sit past the lap length, for example 5040 m on a 5000 m lap). It takes the stable id of the corner just after the line, and its metrics and phase losses read the samples on both sides |
| zone anchor | each corner position in the saved corner map (`tracks/<slug>.json`). The first time an anchor is used it gets a permanent `zone_id` written into that file: `S<sector>Z<n>`, the sector from the session's SplitTimeInfo split points and n the next free number in that sector (anchors present at first use are numbered in track order). Stored ids are never renumbered, even if the split points change later |
| zone id | the id of the first anchor whose min-speed point lies after the zone start and within 400 m. Each lap finds its own min-speed point: the slowest metre within 100 m of the anchor (`lap_pct` x track length), never past halfway to a neighbouring anchor. Zones leading into the same anchor become one zone (first brake on to last brake off). A zone with no anchor gets `Z<brake on rounded to 10 m>`, uses its slowest metre before the next zone (at most 400 m on) as its min-speed point, and is never tip-eligible. Stored zones and tips key on the id, never on a name |
| zone label | display only, never stored as a key: the corner name typed into the map's `name` field when it is not the automatic `C<n>`, else `S5 zone 1 (corner at 3896 m)` with the corner's position from the track map (`lap_pct` x track length), so the label never changes from session to session. Brake point distances appear only in tip text and the target chip. Z zones read `Braking on a straight at 1580 m` (their median brake point, the only position they have). Renaming a corner, or adding official turn numbers later, changes only the label |
| braking phase | brake on to brake off |
| entry phase | brake off to the min-speed point; length 0 when still braking at the min-speed point (all of it counts as braking) |
| lap clock | elapsed time at each grid metre from the lap's own samples (index / tick rate, carried onto the grid), stretched uniformly so the last metre reads the real lap time (the first and last samples sit up to one sample inside the line, so the stretch is a few hundredths of a percent) |
| loss_brake_s, loss_entry_s | own lap clock time over the phase minus the reference lap clock time over the same metres. Phase bounds come from the own lap. Stored for own laps only; reference rows carry their own zone points and no loss. The 1 / v integral over the official length is not used here: the car's real path is not exactly that long, and on Daytona it missed real lap times by -0.6 to +0.1 s |
| across the line | a phase that runs past the last metre (a joined start/finish zone) reads the full lap clock plus the clock that far into the same lap, for both laps |
| reconciliation | zone losses plus the rest of the lap against the real lap time gap. With both clocks pinned to their real lap times this holds by construction; more than 0.05 s apart logs a warning (a wrong lap time or clock) and never fails |
| brake_zones table | one row per zone per clean lap (`lap_key` S<session>R<run>L<lap>) measured against `ref_lap_id`, plus the reference lap's own zones (`lap_key` = its lap id, `is_ref` 1, `session_id` empty). Rerunning a session replaces its rows for that reference. Metric columns (rise_s to metric_skips_json) hold the braking metrics below for that lap and zone; a skipped metric is NULL and `metric_skips_json` gives the reason. An older table missing any current column is dropped and rebuilt (it is a derived cache) |

### Braking metrics 1 to 9 (aar_lib/braking.py, brief 6.2)

Computed per clean own lap and for the reference lap, per zone, keyed on the zone id. Inputs: Brake (0..1),
Speed, LongAccel, SteeringWheelAngle (absolute value), YawRate, BrakeABSactive (CSV: ABSActive), dcABS,
LFbrakeLinePress and RFbrakeLinePress, the four wheel speeds; own laps read from the .ibt by row range, the
reference from its CSV (no line pressure, BrakeRaw or BrakeABSCutPct there). BrakeRaw is read but not used yet.
Rise time, peak, cliff, ABS share and lock-up use the raw samples (header tick rate, 60 per second for CSVs);
everything else uses the 1 m grid. All thresholds are proposed starting values in the constants block at the
top of `braking.py`.

Each metric declares REQUIRES and PREFERS channels (`braking.METRICS`) and is checked per side with
`channels.check`. A missing channel skips the metric for that lap or the reference, with the reason, for
example `own: missing SteeringWheelAngle (3 of 12 laps)` or `ref: missing LongAccel`. Nothing is guessed.

Comparisons with the reference are relative to each lap's own peak (rise time, plateau, release and cliff use
Brake against that lap's own peak). The peak itself is compared in bar (front line pressure, mean of LF and RF)
when both laps have line pressure, in Brake 0..1 when the reference is your own lap (same rig), and not at all
otherwise (skip reason given).

| # | Metric | Per lap | Tip condition (per lap, then on the medians) | Kind |
|---|---|---|---|---|
| 1 | brake point delta | `brake_on_m` own minus ref; negative = earlier | abs(delta) >= 5 m, abs(delta) > own brake point SD, braking plus entry loss >= 0.05 s, same sign as the median delta; holds when the medians pass and the repeat share is at least 0.6 | FIX |
| 2 | rise time `rise_s` | raw samples: interpolated time from 10% to 90% of the zone's own peak Brake. The 90% point is the first crossing after brake on, the 10% point the last crossing before it (searched up to 0.5 s before brake on) | own minus ref > 0.10 s and braking loss >= 0.05 s | FIX |
| 3 | peak `peak`, `peak_unit`; plateau `plateau_m` | peak = highest raw Brake in the zone (or front line pressure in bar when both laps have it). Plateau = grid metres with Brake at or above 90% of the lap's own peak | underbraking: peak under 85% of ref and mean decel at least 0.5 m/s^2 lower. Overbraking (coach.py rule): peak over ref by more than 0.10 (Brake) or 10% (bar) and minimum speed more than 5 km/h lower | FIX |
| 4 | ABS `abs_share`, `abs_cut_mean` | share of the braking phase's raw samples (so a share of time) with BrakeABSactive on. Mean BrakeABSCutPct only when recorded; otherwise NULL with "BrakeABSCutPct not recorded" (no car checked records it). Only on ABS cars: BrakeABSactive on at least once in the session's clean laps, or a dcABS channel | ABS share >= 0.5 (`ABS_SHARE_TIP`) and decel (metric 8, band ratio) no better than ref (ratio <= 1.0) | FIX |
| 5 | lock-up `lockup_flag`, `lockup_method` | wheel speeds wherever the lap has LFspeed and RFspeed: `coach.lockup_starts` on the zone's raw samples (car over 15 m/s, Brake over 0.3, slower front wheel under 85% of car speed for 0.1 s; the same rule as the coach's lockup flag). Only when the lap has no wheel speeds and the car has no ABS: the brief's proxy (Brake within 10% of the zone peak while decel falls 15% or more inside 0.15 s, with abs(YawRate) rising 0.15 rad/s over its median of the previous 0.5 s). An ABS car without wheel speeds is skipped | seen on 2 or more clean laps at the zone | STOP |
| 6 | release `release_m`, cliff `cliff` | release = metres from the last metre at 90% of the lap's own peak to brake off. Turn-in `turn_in_m` = first metre after brake on where abs steering passes 20% of the corner's peak steering (searched from brake on to 50 m past the min-speed point). Cliff = on the raw samples, Brake falls more than 50% of the lap's own peak in under 0.1 s, starting within 15 m of turn-in | cliff on 60% or more of clean laps, or release under half the ref's | STOP |
| 7 | trail overlap `overlap_m`, brake-off point `brake_off_to_min_m` | overlap = grid metres in the braking phase with Brake over 0.05 and abs steering over 10% of the corner's peak steering. Brake-off point = min-speed point minus brake off (positive = released before the min-speed point) | overlap under 40% of ref with entry loss >= 0.05 s, or brake off more than 15 m earlier (relative to the min-speed point) than ref | FIX |
| 8 | decel efficiency `decel_mean`, `decel_bands_json` | mean -LongAccel over the braking phase on the grid, overall and per 20 km/h speed band ({band low km/h: {decel, metres}}). Without LongAccel it is derived as v dv/ds from speed smoothed over a centred 5 m window | band by band against ref (bands where both laps spend 5 m or more), ratio weighted by own metres; 8% or more less decel (ratio <= 0.92). Evidence for 3 and 4 only, never its own tip | Evidence |
| 9 | brake point scatter | SD (n - 1) of `brake_on_m` across clean laps | SD > 8 m; needs at least 5 clean laps (skip reason otherwise). The tip shows the SD to one decimal ("8.4 m") so it never reads the same as the 8 m target | STOP |

Per-zone summary (`session_zones(...)["metrics"][zone_id]`): for each metric the median over clean laps, the
lap-to-lap SD, the reference value, own median minus reference, the tip condition per lap (True, False, or None
when it cannot be evaluated), the repeat share (share of evaluable clean laps where it holds), `holds` (the
condition on the medians, plus the repeat share or lap count where the condition names one) and skip reasons.
Z zones (no corner) get metrics but stay not tip-eligible. Ranking, confidence and tip wording are below.

### Ranking, confidence and follow-through (aar_lib/tips.py, brief 6.3 to 6.6)

Constants and every wording template sit at the top of `tips.py`. `tips.pick(...)` makes the FIX and STOP; it
never raises and writes nothing. `tips.store_tips(...)` saves what a report showed (wired in task 7, see Report
wiring below).

| Item | Definition |
|---|---|
| braking candidate | a metric whose tip condition holds at a zone (metrics 1 to 7 and 9; 3 splits into underbraking and overbraking; 8 is evidence only) |
| coach candidate | coach.py's rules (`corner_flags`, `wheel_flags`, `stability_flags`) run on every clean lap, each aligned on the official length against the reference like `build_compare`. Only flags the old coach could surface: PRIORITY flags can be FIX, HABIT_FLAGS can be STOP. Corners take the name and zone id of the saved map entry within 0.02 of lap_pct (the map is only read); a corner with no entry keeps its own name and is never a tip. Per lap seconds = the flag's severity_s on that lap (0 when it does not fire); candidate seconds = median over the clean laps where the corner was compared; repeat share = share of those laps where it fired. A coach flag holds only when its repeat share is at least 0.6. Coach overbraking is dropped where metric 3 is evaluable, coach lockup where metric 5 is. Coach overbraking compares pedal travel (0..1), so against a Garage 61 lap it is never a tip, with the reason "not compared: coach overbraking reads pedal travel, and the reference is not your own lap (another rig)" |
| seconds | phase loss median over clean laps: braking plus entry for 1 and 9, braking for 2 to 5, entry for 6 and 7; coach: the median above. Scatter seconds are never below 0 |
| net loss (confirmed by Ethan) | own lap clock minus reference lap clock from the own brake on to the own min-speed point plus 200 m (`EXIT_AFTER_APEX_M`), or the next zone's brake on if sooner; median over clean laps. With `NET_LOSS_CAP` on (default) a candidate's seconds are capped at max(net loss, 0), so time won back after the apex counts. Both numbers are kept per candidate |
| eligible | tip-eligible zone (an `S<sector>Z<n>` id), the spread rule passes, and not covered by a braking metric (coach overbraking and lockup above) |
| spread rule | own median minus reference smaller than your own lap-to-lap SD of that metric: not a tip. Checked for 1, 2, 3, 4 (when the reference has ABS data), 6 (release distance) and 7 (the branch that fired); not for cliff, lock-up, scatter or coach flags |
| root cause | one per zone, across both sources: brake point (1) > underbraking or overbraking (3) > rise time (2) > ABS (4) > trail and brake-off (7) > release (6) > lock-up (5) > scatter (9), then coach flags in coach.PRIORITY order. The others at that zone become "Also seen here" evidence lines |
| score | seconds x repeat share x confidence weight (high 1.0, medium 0.7, low 0.4) |
| dropped | repeat share under 0.6, or score under 0.05 s (scatter exempt from the score rule; it already needs 5 clean laps) |
| tie | scores within 0.02 s of the best: the zone with the longer straight after it wins (reference lap, min-speed point to the next zone's brake on) |
| FIX, STOP | FIX = top FIX-kind root, STOP = top STOP-kind root that is not the FIX (STOP kinds: 5, 6, 9 and coach HABIT_FLAGS). Low confidence only when nothing else qualifies. No qualifying candidate: no pick, and the report keeps today's coach output |
| conditions check | only TrackWetness: when it differs between this session and the reference (both known), the reference is skipped and there are no tips (follow-through still runs). There is no fallback reference |
| track temp | context only, never a calculation or a gate: no skip, no score change, no confidence drop, no effect on follow-through. Own: median of the session's lap TrackTempCrew; reference: that lap's own value from its .ibt summary, else its session's track temp; Garage 61 laps: unknown. Every tip names it (see wording). When both are known and more than 10 C apart, one plain line goes under the tip: "Track was 13 C hotter than your reference lap, so treat brake point distances as a guide." ("colder" the other way) |
| confidence | starts high, one level down per check: fuel gap over 15 l or unknown (brake point tips: metric 1 and coach overdriving_entry); top speed on the reference's longest straight more than 3% apart (brake point tips); 3 or 4 clean laps. Fuel and setup checks are skipped when the reference is your own lap. Lock-up proxy is always low; a wheel-speed lock-up is a direct measurement and gets no extra drop. Reference more than 3% faster than your settled median lap: target halfway, level unchanged |
| target | the reference's value, or halfway to it when the reference is more than 3% faster. Stored as an absolute value (brake_on_m, rise_s, peak, abs_share, overlap_m or brake_off_to_min_m, release_m or cliff_share, lockup_share, brake-point SD, coach: the flag's repeat share with target 0). ABS: the tip always says ease the first hit, so the target is always under your own share: the reference's share when it is lower, else 0.45 (just under the 0.5 tip threshold); a Garage 61 driver who uses more ABS than you never turns it into a "use more ABS" check |
| direction | stored with each tip: down or up, the way the tip asks the value to move. ABS, cliff and lock-up shares, scatter and coach shares are always down; the others follow the target against your own value. Follow-through judges that move; a stored target on the wrong side of the old value (an ABS tip saved before this rule) is not judged |
| wording | every tip starts "Against <reference> at <temp> C." (for example "Against your Dec 10 PB at 23 C.") ("..., track temp unknown." for Garage 61), plus the track temp line above when it applies. High confidence gets the plain instruction, medium and low the "try" wording; coach texts are reused (reference relabelled for your own laps) and end "Confidence is medium, so treat this as something to try." when not high. Every tip ends with a check sentence naming the measure and the threshold follow-through really uses (the tolerance below, so for example "moves 4 m earlier, give or take 2.2 m" when the tip asks for a 4.5 m move): brake point "moves N m later (earlier), give or take 5 m"; rise time "comes down to N s, give or take 0.05 s"; peak "reaches (comes down to) N%, give or take N points"; ABS "no more than N% of your braking time" (target plus tolerance); release cliff "drop straight to zero on no more than N% of clean laps"; release distance "takes N m, give or take 5 m"; brake off "come off the brake N m later, give or take 5 m"; trail "brake while turning for N m, give or take 5 m"; scatter "the spread is 8 m or less"; lock-up "no more than N% of clean laps"; coach rules "this shows on no more than N% of your clean laps" (20% and 40% unless half the asked move is smaller). Labels come from braking.zone_label. Metres and km/h whole, seconds 2 decimals |
| tips table | one row per tip shown: car, track_config, zone_id, metric (or coach:<flag>), measure, own and target value, tolerance, direction, phase and its loss, net loss, track temp and wetness at the time, ref id, label and temp, confidence, text, short text, status open, moving, done, retired or withdrawn (a rebuilt report no longer shows it: the row is deleted, or marked withdrawn when a later session already checked it; withdrawn tips are never checked). Index on (car, track_config, status). `tip_checks` holds one check per later session with its outcome (done, moving, not_yet, retired, not_judged) |
| follow-through | the tips last shown in the most recent earlier session on the same car and track config that are open or moving. Track temp never holds a check back. Not judged first, and the tip's status stays as it is: fewer than 3 clean laps this session (`MIN_FOLLOW_LAPS`); a coach tip when the coach rules did not run on every clean lap (too few clean laps, a wetness difference, no braking data, or the per-lap coach run failing); a coach tip when the reference lap changed (the coach rules fire against the reference); a peak tip when the reference lap changed (pedal travel and bar are never compared). The line reads "This session can't judge it (<why>), so the tip stays open." Progress = (old - now) / (old - target) on stored absolute values (a new reference changes nothing), in the stored direction. Moved (progress >= 0.3 or within tolerance) but the phase loss did not drop by 0.02 s: retired; when the reference lap changed since the tip (tips.ref_id differs) that loss gate is skipped, because the stored loss was against the old reference, and the tip is judged on progress only; its done or moving line then gives no seconds figure and says "(reference changed, time gain not compared)". Else done (progress >= 1 or within tolerance), moving (0.3 to 1) or not yet. Tolerance (`tolerance_for`) = the smaller of the usual one (5 m, 0.05 s, 5% of the target peak, 0.05 ABS share, 0.2 cliff or lock-up share, 0 for the 8 m spread, 0.4 coach repeat share) and half the move the tip asks for (own to target), rounded down to 0.1 m, 0.01 s or 0.1 percentage point, so staying put can never pass. Upper-bound measures (ABS, cliff, lock-up, spread, coach) are done at or under target plus tolerance, the others within tolerance of the target. It needs only the stored own and target values, so tips stored before this rule are checked the same way. A stored tip is restated before it is checked or repeated: this session's zone label replaces the stored one, and its check sentence is rebuilt with this tolerance The old value is the stored one, else the old session's brake_zones rows, else computed from its .ibt; if that is gone, no line. A stored tip with no target gets no line and is logged; the other tips are still checked. When this session measured nothing (its .ibt gone, the reference file missing, no track length) there is no line either, and the tip is left untouched |
| repeat | moving and not yet tips replace the new pick in their role (moving uses fresh numbers when the candidate still holds, the others the stored text); a not judged tip fills its role only when there is no new pick there. All three are marked as shown in this session, so the next session checks them again. The follow-through lines come first |

### Report wiring (aar_lib/pipeline.py and aar_lib/report.py, task 7, report version 9)

`pipeline.render_session` calls `pipeline.session_tips`, which runs `tips.build` against the same reference
the report uses (Garage 61 lap, your PB, or your previous best when this session is the new PB) with the
official track length, then `tips.store_tips`.
Tips are saved only when the session is the newest (not hidden) one on its car and track, on every build of it, so a rebuild that worked tips out and no longer shows a FIX or STOP drops that row. Only a build that really worked tips out (braking zones and the coach rules on every clean lap both ran) drops a row: a crash, no reference, the .ibt gone, too few clean laps, a wetness difference or the coach rules not running keep the stored rows; an older report opened again still shows its tips but saves nothing, so a later session is never checked against a tip made after the fact. Rebuilding a report saves into the same rows. Any failure is logged and the report still builds. The old coach
(`coach.build_coach`) still runs as before. `report.tips_view` turns the result into what the template shows.

| Item | Definition |
|---|---|
| coach row order (v14) | follow-through lines first, one full-width section above the row. Then the hero: the braking FIX (else the STOP, else the old coach FIX, else the next session pick) with chips, zone, confidence, title (action and zone), text, up to three stat boxes (brake point vs the reference, apex speed vs the reference, what it is worth a lap) and the mini trace. Under it the next tips in the existing ranking (`report.ranked_after`: the STOP first when the hero is the FIX, then kept root candidates by score), titled with the action only and never the hero's zone again, then "What this session says". The grid has exactly one column per card. The old 60% rule for coach cards and the no-pick line are unchanged |
| Next session card | gone in v14: the hero is the next session focus and carries the FIX's target chip ("Next session: Brake on at N m from the line") |
| tip card | the zone label, Fix next or Stop doing, the confidence word, the seconds it costs a lap (when known), the short tip as the heading, the mini trace, the full tip text, the track temp line under it when set, and a collapsed "Why this tip" list (confidence reasons and "Also seen here" evidence) |
| mini trace | the sector zoom holding the tip zone's corner (its corner map anchor, else the reference lap's min-speed point for that zone). Position unknown: no mini trace |
| Braking panel | one row per corner zone of this session (zone label), plus each straight-line (Z) zone that appears on at least 60% of clean laps (a one-off lift or brake in traffic gets no row and is not in the zones total, since its median would count it as happening every lap); sorted by braking plus entry loss, largest first. Columns: brake point delta (own median minus reference, m), peak own and reference (pedal % or bar), rise time own and reference (s), release own and reference (m), trail overlap own and reference (m), ABS share own and reference (where the car has ABS), braking loss (s), entry loss (s), and the repeat share of the zone's root cause candidate (the issue ranked first at that zone). A value that could not be measured shows a dash with the skip reason behind an (i). Zones with a tip carry a "tip" tag |
| panel footer | "Zones total X s against the Y s gap of the median clean lap vs <reference>": X is the sum of the rows' braking plus entry loss, Y the median over clean laps of the lap time minus the reference lap time. The header pill is the best lap vs the reference, and "Best lap vs your typical lap" is the typical lap vs the best lap: three different laps, each labelled |
| panel clean lap count | "7 of 11 clean laps used (stricter braking filter)": 11 is the session's clean laps (the Avg best 5 card), 7 the laps that also pass the braking filter (no off-track or pit-road sample, settled, within 107% of the settled median, same track wetness as the reference). The (i) tip lists how many laps each reason left out. Shown as plain "N clean laps" when both counts agree |
| no-pick line | when there is no FIX and no STOP, one line at the top of the panel says why: not enough clean laps ("Corner tips need at least 3 clean laps; this session has 2."), the track wetness differs, "No braking change stood out this session: nothing held on enough clean laps or cost enough time.", or "No braking analysis this session: <reason>." (for example the session's .ibt file is no longer on disk, or no official track length). A report with no reference at all has no panel |
| compute_old | when a follow-through tip lacks its stored value and the old session's brake_zones rows are gone, `braking.session_zones` runs once for that old session against the reference its tips were made with (tips.ref_id); if its .ibt is gone too, that tip gets no line |

## Layout rules (W7)

| Element | Rule |
|---|---|
| section titles | every report `h2` and panel title is bold (700) at 13px |
| minimum text | 13px everywhere in the report and the app (the glyph inside the round (i) icon is the one exception) |
| coach card header | first row: "Fix next" or "Stop doing", the confidence badge, the seconds; the row wraps by whole items, none breaks mid-label. The zone label is a pill on its own row below it |
| lap time chart | y ticks every 0.5 s (every 1 s when the range is over 5 s), the range rounded to those steps; the x axis starts at the first lap shown (the out lap is not drawn) |
| consistency card | "all laps" is shown only when it differs from the settled value at 3 decimals |

## Report v14 (W10)

| Element | Rule |
|---|---|
| loss tone | `report.loss_tone(lost_s, total_s)` is the one rule for every loss colour (map, bars, waterfall, sector timing, zoom pills, typical bars, braking losses, Best lap column, gap per lap): at or under -0.005 s gain (green); under 0.005 s neutral (grey); with a total over 0 (the gap being explained), big when the loss is at least 0.10 s and at least 25% of the total, else small; with no total, big from 0.30 s. Big is the full loss colour, small the dark loss fill with light text |
| few clean laps | `MIN_CLEAN_LAPS_FOR_STATS` (config, default 3). Below it Avg best 5 and consistency show "--" with "needs 3 clean laps", there is no consistency focus or item (the focus asks for 3 clean laps), and the gap per lap tab, typical sector columns, typical lap panel and run trend lines are hidden. The theoretical tile shows only when it is at least 0.002 s under the best lap. A session export with no valid lap at all gets one empty-state line per session panel |
| header | car at track, session type and time in 12-hour form ("Sun, Jan 18, 2:32 PM"), temps, and "Compare with:" (the dropdown in the app). Two big numbers: best lap (with its lap) and the gap to the reference in its loss tone ("faster" and green when negative). Four tiles: Theoretical, Avg best 5, Consistency σ, Laps |
| time lost tabs | Build-up (waterfall, default), Ranked and Along the lap (one block per sector, width = sector length, colour = seconds per km). All three use the same sector numbers, so each adds up to the gap at the line. The choice is kept in localStorage `aar.lostTab` |
| lap chart tabs | By stint (default): clean laps joined by a line that breaks at laps left out, warm-up and pit laps shaded, the theoretical line and a dotted typical line; left out laps off the scale are up arrows. Gap per lap: one row per lap, a bar for the gap to the best lap in its loss tone, grey with "off" for incident laps, and a text line for laps left out ("start 2:01.510", "pit in 2:23.361"). Every lap gets its own tick. localStorage `aar.lapsTab` |
| sector chart axis | distance ticks on round track metres (100, 250, 500 or 1000 m steps, at most 4), plus the sector's start and end; a round tick within 15% of either end is dropped. At least 3 speed ticks |
