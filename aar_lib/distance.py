"""Distance base: metres along the lap from the official track length, a 1 m grid, time on the grid
and the phase loss integral.

Pure functions. Callers pass the track length (from the session's .ibt YAML) as an argument; this
module never reads config or the database. GPS is only a last-resort fallback here; the track map
keeps drawing from GPS in visuals.py.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# ---- Tuning constants -------------------------------------------------------------------------
GRID_STEP_M = 1.0          # spacing of the resampled grid, metres
BACKWARD_TOL_M = 1.0       # samples that go backwards by more than this are dropped (pit, reset noise)
MIN_SPEED_MS = 5.0         # speed floor for time on the grid and the loss integral, m/s
DIST_COL = "LapDist"       # metre distance column used when a reference has no LapDistPct
# Channels resampled by nearest sample instead of linear interpolation (gears and flags).
# Any bool or integer column is treated the same way.
NEAREST_CHANNELS = frozenset({
    "Gear", "ABSActive", "BrakeABSactive", "PositionType", "PlayerTrackSurface", "OnPitRoad",
    "CarIdxTrackSurface", "Lap", "LapCompleted",
})
# -----------------------------------------------------------------------------------------------

EARTH_R_M = 6_371_000.0

CONFIDENCE_HIGH = "high"
CONFIDENCE_LOW = "low"


def _valid_length(track_length_m: float | None) -> bool:
    return track_length_m is not None and bool(np.isfinite(track_length_m)) and track_length_m > 0


def gps_cumulative_m(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Cumulative haversine distance along the GPS trace, metres. NaN steps count as zero, so a gap
    in GPS never turns the rest of the lap into NaN."""
    la = np.radians(np.asarray(lat, dtype=float))
    lo = np.radians(np.asarray(lon, dtype=float))
    if len(la) == 0:
        return np.zeros(0)
    a = np.sin(np.diff(la) / 2) ** 2 + np.cos(la[:-1]) * np.cos(la[1:]) * np.sin(np.diff(lo) / 2) ** 2
    step = 2 * EARTH_R_M * np.arcsin(np.sqrt(np.clip(a, 0, 1)))
    step = np.nan_to_num(step, nan=0.0, posinf=0.0, neginf=0.0)
    return np.concatenate([[0.0], np.cumsum(step)])


def lap_distance_m(d: pd.DataFrame, track_length_m: float | None,
                   dist_col: str = DIST_COL) -> tuple[np.ndarray, str, str]:
    """Raw distance along the lap in metres for every sample, before unwrapping.

    Returns (dist_m, source, confidence):
    - LapDistPct present: LapDistPct * track_length_m, source "LapDistPct", confidence high.
    - Only a metre distance column: scaled so the lap total (its largest value) equals
      track_length_m, source "distance", confidence high.
    - Neither: cumulative GPS distance (today's path), source "gps", confidence low. Scaled to
      track_length_m when that is known and the GPS total is a usable number.
    """
    if "LapDistPct" in d:
        if not _valid_length(track_length_m):
            raise ValueError("track_length_m is needed to turn LapDistPct into metres")
        pct = d["LapDistPct"].astype(float).to_numpy()
        return pct * float(track_length_m), "LapDistPct", CONFIDENCE_HIGH
    if dist_col in d:
        raw = d[dist_col].astype(float).to_numpy()
        if not _valid_length(track_length_m):
            return raw, "distance", CONFIDENCE_LOW
        total = float(np.nanmax(raw)) if np.isfinite(raw).any() else float("nan")
        if not (np.isfinite(total) and total > 0):
            raise ValueError(f"distance column {dist_col!r} has no usable lap total")
        return raw * (float(track_length_m) / total), "distance", CONFIDENCE_HIGH
    if "Lat" in d and "Lon" in d:
        cum = gps_cumulative_m(d["Lat"].to_numpy(), d["Lon"].to_numpy())
        total = float(cum[-1]) if len(cum) else 0.0
        if _valid_length(track_length_m) and total > 0:
            cum = cum * (float(track_length_m) / total)
        return cum, "gps", CONFIDENCE_LOW
    raise ValueError("lap has no LapDistPct, no distance column and no GPS")


def unwrap_distance(dist_m: np.ndarray, track_length_m: float) -> np.ndarray:
    """Undo the start-finish wrap. Wherever distance drops by more than half a lap, the samples after
    it get one track length added. The result is then shifted by whole laps so the bulk of the lap
    sits in 0..track_length_m: samples from just before the line come out negative, samples from
    just after the line come out above track_length_m."""
    dist = np.asarray(dist_m, dtype=float)
    if len(dist) < 2:
        return dist.copy()
    drops = np.diff(dist) < -0.5 * track_length_m
    wraps = np.concatenate([[0], np.cumsum(drops)])
    counts = np.bincount(wraps)
    bulk = int(counts.argmax())
    return dist + (wraps - bulk) * track_length_m


def keep_forward(dist_m: np.ndarray, tol_m: float = BACKWARD_TOL_M) -> np.ndarray:
    """Boolean mask of samples to keep. Drops NaN distances and any sample more than tol_m behind
    the furthest distance seen so far, then any sample that does not move strictly forward, so the
    kept distances are strictly increasing (needed for interpolation)."""
    dist = np.asarray(dist_m, dtype=float)
    finite = np.isfinite(dist)
    keep = finite.copy()
    if not finite.any():
        return keep
    run = np.maximum.accumulate(np.where(finite, dist, -np.inf))
    keep &= dist >= run - tol_m
    # Small jitter (under tol_m) is kept above but must not break monotonicity: drop the repeats.
    idx = np.flatnonzero(keep)
    kept = dist[idx]
    prev_max = np.concatenate([[-np.inf], np.maximum.accumulate(kept)[:-1]])
    keep[idx[kept <= prev_max]] = False
    return keep


def _nearest(grid: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    i = np.searchsorted(x, grid).clip(1, len(x) - 1)
    left_closer = (grid - x[i - 1]) <= (x[i] - grid)
    return y[np.where(left_closer, i - 1, i)]


def _is_nearest(name: str, s: pd.Series, nearest: frozenset[str]) -> bool:
    return name in nearest or pd.api.types.is_bool_dtype(s) or pd.api.types.is_integer_dtype(s)


def resample_to_grid(d: pd.DataFrame, track_length_m: float | None, *, step_m: float = GRID_STEP_M,
                     tol_m: float = BACKWARD_TOL_M, dist_col: str = DIST_COL,
                     nearest: frozenset[str] = NEAREST_CHANNELS) -> tuple[pd.DataFrame, dict]:
    """Resample every numeric channel of one lap onto a grid from 0 to the lap length in step_m steps.

    Linear interpolation, except nearest sample for gears and flags. Outside the sampled range the
    edge value is held. Returns (frame with a dist_m column first, info) where info has
    track_length_m, source, confidence and dropped (samples removed as backwards or NaN).
    For a GPS-only lap with no known track length, the lap length is the GPS total.
    """
    raw, source, confidence = lap_distance_m(d, track_length_m, dist_col)
    if _valid_length(track_length_m):
        length = float(track_length_m)
    else:
        finite = raw[np.isfinite(raw)]
        length = float(finite.max()) if len(finite) else 0.0
        if not length > 0:
            raise ValueError("lap length unknown: no track length and no usable distance")
    dist = unwrap_distance(raw, length)
    keep = keep_forward(dist, tol_m)
    if keep.sum() < 2:
        raise ValueError("fewer than two usable distance samples")
    x = dist[keep]
    n = int(np.floor(length / step_m + 1e-9)) + 1
    grid = np.arange(n) * step_m
    cols: dict[str, np.ndarray] = {"dist_m": grid}
    for name in d.columns:
        if name == "dist_m":
            continue
        s = d[name]
        if not (pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s)):
            continue
        y = s.to_numpy()[keep]
        if _is_nearest(name, s, nearest):
            cols[name] = _nearest(grid, x, y)
        else:
            cols[name] = np.interp(grid, x, y.astype(float))
    info = {"track_length_m": length, "source": source, "confidence": confidence,
            "dropped": int(len(dist) - keep.sum())}
    return pd.DataFrame(cols), info


def time_on_grid(speed_ms: np.ndarray, step_m: float = GRID_STEP_M,
                 min_speed_ms: float = MIN_SPEED_MS) -> np.ndarray:
    """Elapsed seconds at each grid point: dt = step_m / max(v, min_speed_ms) per step, starting at 0.
    A step with NaN speed adds no time."""
    v = np.maximum(np.asarray(speed_ms, dtype=float), min_speed_ms)
    if len(v) == 0:
        return np.zeros(0)
    dt = np.nan_to_num(step_m / v[:-1], nan=0.0)
    return np.concatenate([[0.0], np.cumsum(dt)])


def phase_loss_s(dist_m: np.ndarray, v_own: np.ndarray, v_ref: np.ndarray, start_m: float, end_m: float,
                 step_m: float = GRID_STEP_M, min_speed_ms: float = MIN_SPEED_MS) -> float:
    """Seconds the own lap loses to the reference over grid metres start_m <= d < end_m:
    sum of step_m * (1 / v_own - 1 / v_ref), both speeds floored at min_speed_ms. Positive means own
    is slower. Both speeds must be on the same grid as dist_m. A metre where either speed is NaN
    adds nothing."""
    dist = np.asarray(dist_m, dtype=float)
    m = (dist >= start_m) & (dist < end_m)
    vo = np.maximum(np.asarray(v_own, dtype=float)[m], min_speed_ms)
    vr = np.maximum(np.asarray(v_ref, dtype=float)[m], min_speed_ms)
    return float(np.nansum(step_m * (1.0 / vo - 1.0 / vr)))


# ---------------------------------------------------------------- sample clock (used for phase times)
# The 1 / v integral above runs over the official track length, but the car's real path is not exactly that
# long, so on real laps it misses the lap time by up to about half a second. Phase times are read from the
# sample clock instead: each sample's time, carried onto the 1 m grid, then pinned to the lap's real time.

def lap_clock(t_grid: np.ndarray, lap_time_s: float | None = None) -> np.ndarray:
    """Elapsed seconds at each grid metre from a lap's sample times (t_grid: the samples' own times,
    resampled onto the grid). Starts at 0. When lap_time_s is given, the clock is stretched uniformly so the
    last metre reads exactly lap_time_s (the samples start and end up to one sample inside the line, so the
    stretch is a few hundredths of a percent). The result never decreases."""
    t = np.asarray(t_grid, dtype=float)
    if len(t) == 0:
        return t
    t = np.maximum.accumulate(np.nan_to_num(t - t[0], nan=0.0))
    span = float(t[-1])
    if lap_time_s and span > 0:
        t = t * (float(lap_time_s) / span)
    return t


def clock_at(dist_m: np.ndarray, clock: np.ndarray, x_m: float) -> float:
    """Clock reading at x_m metres (linear between grid metres, held at the ends)."""
    return float(np.interp(x_m, np.asarray(dist_m, dtype=float), np.asarray(clock, dtype=float)))


def phase_time_loss_s(dist_m: np.ndarray, clock_own: np.ndarray, clock_ref: np.ndarray,
                      start_m: float, end_m: float) -> float:
    """Seconds the own lap loses to the reference between start_m and end_m, from the two lap clocks on the
    same grid: (own time over the span) - (reference time over the span). Positive means own is slower.
    Phase times read this way add up to the real lap time gap. A span running past the last metre (a braking
    zone over the start/finish line) reads on from the start of the same lap's clock."""
    if end_m <= start_m:
        return 0.0
    own = clock_across_line(dist_m, clock_own, end_m) - clock_across_line(dist_m, clock_own, start_m)
    ref = clock_across_line(dist_m, clock_ref, end_m) - clock_across_line(dist_m, clock_ref, start_m)
    return float(own - ref)


def clock_across_line(dist_m: np.ndarray, clock: np.ndarray, x_m: float) -> float:
    """clock_at, except that a point past the last metre reads the full lap plus the clock that far into the
    lap (the lap length on the grid is its last metre minus its first)."""
    d = np.asarray(dist_m, dtype=float)
    c = np.asarray(clock, dtype=float)
    if len(d) > 1 and x_m > d[-1]:
        return float(c[-1] - c[0]) + clock_at(d, c, x_m - (d[-1] - d[0]))
    return clock_at(d, c, x_m)
