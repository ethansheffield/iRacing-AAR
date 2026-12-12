# Lap 1 times that disagree with iRacing (W8, F-P0-07 and F-P0-10)

Method: read the original .ibt files in `Documents/iRacing/telemetry` with the app's own reader and
`ibt_import._laps_from_ibt`, then compared every lap in all 750 files with iRacing's `LapLastLapTime`.
Telemetry was read only; nothing was written to the database or the exports.

## Short answer

1. Five of the six laps are the first lap of a race with a rolling start. iRacing starts that lap's clock about
   1.05 s before `SessionState` turns to 4 (green), while the car is still behind the start line. The app starts
   the clock at the line. Both numbers are correct for what they measure. Neither is a normal timed lap.
2. The sixth (Daytona lap 11) is a real app bug on a pit in-lap: the lap end was extrapolated past the sample.
   Fixed (one line, tested).
3. Lap 1 of a race is not marked as an out lap, so it is counted in best lap, theoretical best, avg5, sigma and
   clean lap counts. In 12 race sessions that changes the best lap, theoretical best or avg5 shown in the report.
   Proposal below, not implemented.

## Per lap

Start state is read at the first sample where `SessionState` is 4. Offset is how much earlier iRacing's clock
started than the app's (app time plus offset equals the iRacing time).

| Session | Lap | App | iRacing | Offset | Cause | Which is right |
|---|---|---|---|---|---|---|
| 355 Toyota GR86, Spa | run 1 lap 1 | 177.825 | 179.437 | 1.612 s | Rolling start. Green at 26 m/s, 0.57 s before the line. iRacing clock began 1.06 s before green. Lap also had 8 incidents (not clean) | App is the line to line time. Not a timed lap |
| 366 Mustang GT4, Roval | run 1 lap 1 | 76.823 | 80.650 | 3.827 s | Rolling start. Green at 31.7 m/s, 2.78 s before the line | Same |
| 378 BMW M2 G87, Navarra Long | run 1 lap 1 | 118.339 | 127.054 | 8.715 s | Rolling start. Green at 31.9 m/s, 7.7 s before the line | Same |
| 483 Corvette GT3, Road Atlanta | run 1 lap 1 | 86.354 | 89.836 | 3.482 s | Rolling start. Green at 42.5 m/s, 2.47 s before the line | Same |
| 488 Corvette GT3, Daytona | run 1 lap 1 | 121.456 | 138.971 | 17.515 s | Rolling start. Green at 23.1 m/s, 16.4 s before the line (long run to the line) | Same |
| 488 Corvette GT3, Daytona | run 1 lap 11 | 143.535 | 143.361 | 0.173 s | Pit in-lap. See below | iRacing. App was 0.173 s too long |

The offset to the line matches the clock offset: iRacing's `LapCurrentLapTime` already reads 3.85 s (Roval), 8.74 s
(Navarra), 3.51 s (Road Atlanta) and 17.46 s (Daytona) at the first line crossing. Over all 109 race first laps that
have a valid iRacing time, the app time is shorter by a median 5.47 s (range 0.89 to 17.52 s), and 107 of the 109
match the `LapCurrentLapTime` offset within 0.15 s. So this is systematic, not six odd cases.

None of these first laps start on pit road or off the green: `OnPitRoad` is false, `PlayerTrackSurface` is 3 (on
track) at the line, `Lap` counts 0 then 1, and `LapDistPct` runs 0.90 to 0.998 at green. They are rolling starts
from the grid, so the pit_out rule (on pit road at the start of the lap) correctly does not fire.

Which number to trust for what: iRacing's lap 1 includes the run up to the line at parade speed, so it overstates
lap pace. The app's line to line time is a true lap duration but starts at 23 to 42 m/s with the whole field around,
so it is not comparable with a flying lap either. Preferring `LapLastLapTime` on lap 1 would make things worse, so do
not do that.

## Daytona lap 11 (0.173 s)

Not a tow, reset or off track. `PlayerTrackSurface` is on track then pit lane (1, 2, 3 only, no 0), speed drops to 0
in the stall, incident count unchanged. It is the in-lap of a pit stop, and lap 12 is the out lap (flagged `pit_out`).

Cause: on pit road `LapDistPct` does not run 0.9993 to 0.0007 across the line. It goes 0.99927 then -0.00065. The
old `_wrap_time` computed `span = (1 - a) + b = 0.00073 - 0.00065 = 0.00008`, so the interpolation fraction was about
9 instead of 0 to 1, and the lap boundary landed 0.15 s after the real sample. The same boundary ends lap 11 and starts
lap 12, so lap 11 came out 0.173 s long and lap 12 0.158 s short (122.184 vs iRacing 122.342).

The same thing shows on other pit laps: 29 laps in the scan were off by 0.05 to 0.5 s with the same signature (in and
out laps, for example Daytona 2026-12-07 lap 7 and 20, Sebring 2026-11-02 lap 4, Nordschleife lap 2).

## Fix made (one line, tested)

`aar_lib/ibt_import.py`, `_wrap_time`: the fraction is now clamped to 0..1 so the boundary stays between the two
samples. Test: `tests/test_w8_wrap_time.py` (normal wrap unchanged, the real Daytona numbers stay inside the samples).

Checked on the real files: of the 29 laps that were off by more than 0.05 s, 24 now agree with iRacing within 0.05 s
(the existing rule then takes iRacing's own value), none got worse, and no lap that was already within tolerance moved.
Five stay off (Daytona 2026-12-09 lap 1, Interlagos 2026-12-05 laps 9 and 10 at 0.083 s, Sebring 2026-11-02 lap 4 at
0.483 s, Oxford lap 1 at 0.057 s). Interlagos and Sebring are not the pit road signature and were left alone.

Existing sessions keep their old times until the files are re-imported. These laps are in or out laps and are already
excluded from best lap and theoretical best, so the visible effect is small (lap list, stint times).

## Report numbers changed by lap 1 (question 2)

What-if: drop each session's run 1 lap 1 (treat it as an out lap) and recompute `session_stats` and `sector_table` on
the 520 exports. Race sessions with a non-pit lap 1: 97. Lap 1 is inside the stats (valid, not rejected) in 48 of them.

Race sessions where best lap, theoretical best or avg5 would change:

| Session | Car, track | Lap 1 | What changes without it |
|---|---|---|---|
| 101 | Porsche Cup, Road Atlanta | 87.966 | best lap 87.966 to 83.545 (lap 1 is the only clean lap, so it became "the best lap") |
| 122 | Porsche Cup, Road Atlanta | 86.824 | best lap 86.824 to 81.513, same reason |
| 137 | Porsche Cup, Road Atlanta | 86.975 | best lap 86.975 to 82.648, same reason |
| 448 | MX-5 Cup, Nordschleife | 525.316 | best lap 525.316 to 518.196, theoretical 525.316 to 516.353 |
| 358 | Kia Optima, Nordschleife | 453.149 | best lap 453.149 to 453.289, theoretical 449.718 to 449.944 |
| 378 | BMW M2, Navarra Long | 118.339 | best lap 118.339 to 118.429, theoretical 118.339 to 117.188, avg5 118.339 to 118.876 |
| 123 | Porsche Cup, Road Atlanta | 86.409 | theoretical 81.123 to 81.965, avg5 84.187 to 81.966 |
| 195 | Porsche Cup, Miami | 129.662 | theoretical 123.844 to 124.314, avg5 126.990 to 124.317 |
| 395 | Porsche GT3 R, Sebring | 137.653 | theoretical 128.206 to 133.380, avg5 135.517 to 133.381 |
| 349 | Porsche Cup, Road Atlanta | 89.708 | avg5 87.141 to 84.574 |
| 366 | Mustang GT4, Roval | 76.823 | theoretical 72.673 to 72.695 |
| 347 | Toyota GR86, Oulton Fosters | 68.182 | theoretical 65.592 to 65.602 |

The big ones are the short sessions (101, 122, 137, 448) where the rest of the laps are dirty, so the clean-lap basis
falls to lap 1 alone. Across all 97 race sessions the what-if also changes the sigma shown in 27, the settled sigma in
7, and the clean lap count in 29. Sector bests change in 11 (that is the theoretical best list above).

Qualifying, practice and test are not concluded. In qualifying 18 first laps carry an iRacing time of -1 (iRacing
treats them as invalid) and lap 1 often is the real flying lap, so dropping it blindly would be wrong. Needs its own
look before any rule is written. Practice laps that start from the pits are already `pit_out`.

Also seen, outside this task: 22 first laps (qualifying, a few races, Nordschleife) and 40 other laps have an
iRacing time of -1, meaning iRacing itself marked the lap invalid (cut track, reset). The app calls some of these
clean. Worth a separate check against `Clean`.

## W8b: what was built, and what -1 means

Ethan confirmed both decisions. Race lap 1 is now a start lap (see `docs/metrics.md`, "start lap").

What `LapLastLapTime` -1 means, read from all 750 files (3229 laps): iRacing gave no usable time to 140 laps (4.3%).
62 of them show a literal -1 after the line, 78 show no new value in the 300 samples after it (the old time stays).
Of the 140, 63 were called clean by the app (not a pit lap). Where the lap could be compared with the clean laps
of its own session (16 laps), their pace is 0.99 to 1.08 of the median, mostly a little slower, never faster. So -1
is not a marker for plainly good laps: it is iRacing's own invalid or untimed verdict (cut, reset, tow), most of it
invisible to the app's off-track and incident checks. Rule built: only a literal -1 makes a lap not clean
(`iracing_invalid`). The 78 "no new value" laps are left alone, because that case cannot be told from a late
update. The nearly-normal pace of the lap-8 Miami practice lap (0.992 of median) is the one that looks fine; it is
treated as not clean on iRacing's word. Ethan can reverse this by dropping `iracing_invalid` from the clean flag in
`ibt_import._laps_from_ibt`.

## Proposal for Ethan (now built, see W8b above)

Mark the rolling or standing start lap of a Race as a start lap and treat it like an out lap.

- Detect in `_laps_from_ibt`: the first lap of a file in a Race session where `SessionState` became 4 inside the
  segment before this lap's first line crossing (no earlier wrap), or equivalently iRacing's `LapCurrentLapTime` is
  above about 0.5 s at the crossing.
- Export it as `Lap` 0 with a new reason, for example "start lap" (or reuse "out lap"), so `session._reasons` drops it
  from every stat and the sector bests.
- It needs a summary version bump (the stored `v: 1` lap summaries have no flag) and a re-import of race files, plus a
  line in `docs/metrics.md`. That is more than one small change, which is why it is left for a decision.
- Do not switch lap 1 to `LapLastLapTime`: it includes the run to the line.

## Reproduce

Scratch scripts are not kept in the repo. The checks are: read a file with `ibt.read`, find the first `SessionState`
4, the first `Lap` increment and `LapCurrentLapTime` at that sample, and compare the lap end with the first new
`LapLastLapTime` value (the same rule `ibt_import` uses).
