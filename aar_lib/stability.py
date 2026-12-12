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
MIN_SAMPLES = 4          # about 0.07s at 60 Hz
BIG_YAW_RAD_S = 0.45     # above this it is a real moment, not a flick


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
    out, start = [], None
    for i, flag in enumerate(np.append(m, False)):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if i - start >= MIN_SAMPLES:
                out.append((start, i))
            start = None
    return out


def countersteer_events(d: pd.DataFrame) -> list[dict]:
    if d is None or "LapDistPct" not in d.columns:
        return []
    y = d["YawRate"].to_numpy() if "YawRate" in d.columns else None
    events = []
    for start, i in countersteer_windows(d):
        peak = float(np.abs(y[start:i]).max())
        events.append({
            "lap_pct": round(float(d["LapDistPct"].iloc[start]), 4),
            "duration_s": round((i - start) / 60, 2),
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
