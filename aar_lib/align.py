"""Distance alignment of two laps and the delta trace."""
from __future__ import annotations

import numpy as np
import pandas as pd

EARTH_R_M = 6_371_000.0

_CHANNELS = ["t", "kph", "Brake", "Throttle", "SteeringWheelAngle", "YawRate", "Gear", "Lat", "Lon"]


def track_length_m(d: pd.DataFrame) -> float:
    """Sum of haversine distances between consecutive GPS points."""
    la = np.radians(d["Lat"].to_numpy())
    lo = np.radians(d["Lon"].to_numpy())
    a = np.sin(np.diff(la) / 2) ** 2 + np.cos(la[:-1]) * np.cos(la[1:]) * np.sin(np.diff(lo) / 2) ** 2
    return float((2 * EARTH_R_M * np.arcsin(np.sqrt(a))).sum())


def _interp(grid: np.ndarray, d: pd.DataFrame, col: str) -> np.ndarray:
    if col not in d:
        return np.full_like(grid, np.nan)
    return np.interp(grid, d["LapDistPct"].to_numpy(), d[col].astype(float).to_numpy())


def lap_length_m(me: pd.DataFrame, ref: pd.DataFrame, official_m: float | None = None) -> float:
    """The one place that decides the metre length of the distance axis.

    official_m (the session's TrackLength from the .ibt YAML) wins when it is a positive number; the
    GPS track is then never touched, so NaN GPS cannot leak into distances. Otherwise the old
    behaviour: mean GPS length of the two laps. GPS stays the source for drawing the track map."""
    if official_m is not None and np.isfinite(official_m) and official_m > 0:
        return float(official_m)
    return (track_length_m(me) + track_length_m(ref)) / 2


def align(me: pd.DataFrame, ref: pd.DataFrame, grid_points: int = 4000,
          track_length_m: float | None = None) -> dict:
    """Resample both laps onto a common LapDistPct grid.

    Returns a dict of numpy arrays: pct, dist_m, delta (s, positive = me behind),
    and me_<ch> / ref_<ch> for each channel, plus ref_offtrack (bool) and track_length_m.
    track_length_m: official track length in metres; None (or not a positive number) uses GPS.
    """
    grid = np.linspace(0.001, 0.999, grid_points)
    length = lap_length_m(me, ref, track_length_m)
    out: dict = {"pct": grid, "dist_m": grid * length, "track_length_m": length}
    for ch in _CHANNELS:
        out[f"me_{ch}"] = _interp(grid, me, ch)
        out[f"ref_{ch}"] = _interp(grid, ref, ch)
    out["delta"] = out["me_t"] - out["ref_t"]
    # Off-track flag: nearest-sample lookup, not interpolation.
    if "PositionType" in ref:
        idx = np.searchsorted(ref["LapDistPct"].to_numpy(), grid).clip(0, len(ref) - 1)
        out["ref_offtrack"] = ref["PositionType"].to_numpy()[idx] == 4
    else:
        out["ref_offtrack"] = np.zeros_like(grid, dtype=bool)
    return out


def coast_mask(throttle: np.ndarray, brake: np.ndarray) -> np.ndarray:
    return (throttle < 0.05) & (brake < 0.05)


def downsample(aligned: dict, points: int = 400) -> dict:
    """Small payload for charts."""
    n = len(aligned["pct"])
    idx = np.linspace(0, n - 1, points).astype(int)
    return {
        "pct": [round(float(x) * 100, 2) for x in aligned["pct"][idx]],
        "dist": [round(float(x), 1) for x in aligned["dist_m"][idx]] if "dist_m" in aligned else None,
        "me_kph": [round(float(x), 1) for x in aligned["me_kph"][idx]],
        "ref_kph": [round(float(x), 1) for x in aligned["ref_kph"][idx]],
        "delta": [round(float(x), 3) for x in aligned["delta"][idx]],
        "me_throttle": [round(float(x), 2) for x in aligned["me_Throttle"][idx]],
        "ref_throttle": [round(float(x), 2) for x in aligned["ref_Throttle"][idx]],
        "me_brake": [round(float(x), 2) for x in aligned["me_Brake"][idx]],
        "ref_brake": [round(float(x), 2) for x in aligned["ref_Brake"][idx]],
        "me_gear": [None if np.isnan(x) else int(round(float(x))) for x in aligned["me_Gear"][idx]],
        "ref_gear": [None if np.isnan(x) else int(round(float(x))) for x in aligned["ref_Gear"][idx]],
    }
