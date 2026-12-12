"""Instability moments: countersteer events (steering and yaw rate in opposite directions).

In these exports SteeringWheelAngle and YawRate share a sign convention (correlation about 0.9 on
both sample laps), so opposite signs at speed mean the driver is steering against a slide.
Fast drivers have small ones too, so the report shows yours next to the reference's.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MIN_SPEED_MS = 15
MIN_STEER_RAD = 0.05
MIN_YAW_RAD_S = 0.10
MIN_SAMPLES = 4          # about 0.07s at 60 Hz (scaled to the lap's real sample rate)
BIG_YAW_RAD_S = 0.45     # above this it is a real moment, not a flick
CSV_RATE_HZ = 60.0       # fallback when a frame has no usable t column


def sample_rate_hz(d: pd.DataFrame | None, default: float = CSV_RATE_HZ) -> float:
    """Samples per second of a lap frame from its t column (seconds, median step), else default (#13)."""
    if d is None or "t" not in getattr(d, "columns", ()):
        return float(default)
    dt = np.diff(pd.to_numeric(d["t"], errors="coerce").to_numpy(dtype=float))
    dt = dt[np.isfinite(dt) & (dt > 0)]
    return float(1.0 / np.median(dt)) if len(dt) else float(default)


def min_samples(seconds_at_60: int, rate_hz: float) -> int:
    """A minimum given in samples at 60 Hz, as a sample count at rate_hz."""
    return max(1, int(round(seconds_at_60 * float(rate_hz) / 60.0)))


def countersteer_windows(d: pd.DataFrame) -> list[tuple[int, int]]:
    """Sample index windows [i0, i1) where the driver steers against a slide (the detector behind
    countersteer_events). The friction circle marks the samples inside them."""
    need = {"SteeringWheelAngle", "YawRate", "Speed"}
    if d is None or not need.issubset(d.columns):
        return []
    s = d["SteeringWheelAngle"].to_numpy()
    y = d["YawRate"].to_numpy()
    v = d["Speed"].to_numpy()
    m = (v > MIN_SPEED_MS) & (np.abs(s) > MIN_STEER_RAD) & (np.abs(y) > MIN_YAW_RAD_S) & (np.sign(s) != np.sign(y))
    need_n = min_samples(MIN_SAMPLES, sample_rate_hz(d))
    out, start = [], None
    for i, flag in enumerate(np.append(m, False)):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if i - start >= need_n:
                out.append((start, i))
            start = None
    return out


def countersteer_events(d: pd.DataFrame) -> list[dict]:
    if d is None or "LapDistPct" not in d.columns:
        return []
    y = d["YawRate"].to_numpy() if "YawRate" in d.columns else None
    rate = sample_rate_hz(d)
    events = []
    for start, i in countersteer_windows(d):
        peak = float(np.abs(y[start:i]).max())
        events.append({
            "lap_pct": round(float(d["LapDistPct"].iloc[start]), 4),
            "duration_s": round((i - start) / rate, 2),
            "peak_yaw": round(peak, 2),
            "severity": "moment" if peak >= BIG_YAW_RAD_S else "small",
        })
    return events


def attach_corners(events: list[dict], corners: list[dict], max_gap: float = 0.04) -> list[dict]:
    for e in events:
        best = min(corners, key=lambda c: abs(c["lap_pct"] - e["lap_pct"]), default=None)
        near = best and abs(best["lap_pct"] - e["lap_pct"]) <= max_gap
        e["corner"] = best["name"] if near else None
        e["label"] = (best.get("label") or best["name"]) if near else None     # for text; "corner" stays the key
    return events
