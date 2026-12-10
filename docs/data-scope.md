# Data scope

Findings from real Garage 61 exports (Corvette Z06 GT3.R, Daytona Road Course, practice, 2026-12-10).

## 1. Lap telemetry CSV (own lap)

Filename pattern:
`Garage 61 - <Driver> - <Car> - <Track> - <MM.SS.mmm> - <LapId>.csv`
Example: `Garage 61 - Ethan Sheffield - Chevrolet Corvette Z06 GT3.R - Daytona International Speedway Road Course - 01.46.168 - 01M9EVM54XK12F1XRFY2GC108V.csv`

- Sample rate: 60 Hz (6370 rows for a 106.168s lap). Time per row = lap_time / row_count.
- 60 columns:
  - Driving: Speed (m/s), LapDistPct (0..1), Lat, Lon, Alt, Brake (0..1), Throttle (0..1), Clutch,
    SteeringWheelAngle (radians), Gear, RPM, ABSActive, DRSActive, P2PActive
  - Dynamics: LatAccel, LongAccel, VertAccel (m/s^2), Yaw, YawRate, Roll, Pitch
  - Status: PositionType (0 unknown, 1 pit lane, 2 pit stall, 3 on track, 4 off track)
  - Car controls: dcBrakeBias, dcTractionControl, dcTractionControlToggle, dcABS, dcPitSpeedLimiterToggle
  - Per corner (LF, RF, LR, RR): pressure, rideHeight, shockDefl, shockVel, speed (wheel speed),
    tireTemp[0..2] (inside/middle/outside order TBC), plus CFSRrideHeight
- Quirk: the LAST row wraps to the next lap (LapDistPct near 0). Drop rows after the max LapDistPct.

## 2. Lap telemetry CSV (other driver / reference)

Same filename pattern. Only 18 columns:
Speed, LapDistPct, Lat, Lon, Brake, Throttle, RPM, SteeringWheelAngle, Gear, Clutch, ABSActive,
DRSActive, LatAccel, LongAccel, VertAccel, Yaw, YawRate, PositionType

- No tire, suspension, pressure or car-control data. Setup analysis is own-lap only.
- Enough for a full driving comparison and understeer comparison (steering vs YawRate vs speed).
- Same wrap quirk on the last row.

Classification rule: if `<Driver>` in the filename equals `MY_DRIVER_NAME` it is an own lap,
otherwise a reference lap. Also verifiable by column count (60 vs 18).

## 3. Session export CSV

Filename pattern: `Garage 61 - <SessionType> - Export - <YYYY-MM-DD-HH-MM-SS>.csv`

Columns: Run, Lap, Lap time, Started at, Driver, Clean, Pit in, Pit out, Track temp, Track usage,
Air temperature, Cloud cover, Air density, Air pressure, Wind velocity, Wind direction,
Relative humidity, Fog level, Precipitation, Track Wetness, Fuel level, Fuel used, Fuel added,
Sector 1..Sector 5

- No telemetry, no car or track name (take those from lap files in the same batch, or config).
- "Run" = stint. Lap 0 rows are out laps.
- Junk rows to filter: pit out laps, pit in laps, rows with any missing sector, partial laps
  (e.g. 19.9s), garage-time laps (e.g. 4600s), and slow laps over 107% of the session best.
- Partial laps can still carry all 5 sectors (Run 7 lap 26, 85.16s). Reject laps under 90% of the
  median before taking the session best, or the 107% cutoff collapses.
- Some laps flagged Clean=1 are still slow (lap 20 at 119.77s). The 107% rule handles it.
- Weather columns read 0 on out laps; take conditions from valid laps only.

Reference result on the sample session (clean, filtered): 13 laps, best 1:46.168,
theoretical best 1:45.439, median 1:46.433, sigma 0.53s on the 12 laps under 1:48.

## 4. Alignment

- Align on LapDistPct, resample both laps to a common grid (4000 points works well).
- Track length from GPS haversine sum: 5700m (own) / 5691m (ref) for Daytona Road. Use the mean.
- Delta trace = time_me(dist) - time_ref(dist), time from row index / 60 Hz scaled to lap time.

## 5. Garage 61 API (not yet available, app request pending)

- Personal access token, single user. Relevant endpoints: GET /me, GET /laps, GET /laps/{id},
  GET /laps/{id}/csv, GET /me/statistics, GET /analyses.
- Default scope: own laps (and team). Searching other drivers' laps needs extra approval,
  so reference laps stay a manual download into data/inbox/ for now.
