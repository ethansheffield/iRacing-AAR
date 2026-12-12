"""Sector views of one lap against a reference lap. Corner views are off until a reliable corner data source
exists (docs/metrics.md), so the report shows the track's own sectors (SplitTimeInfo) instead.

Pure functions on the dict that align.align returns. Library module: takes every value as an argument."""
from __future__ import annotations

import re

import numpy as np

from .align import coast_mask

BRAKE_ON = 0.10
FULL_THROTTLE = 0.98
ZOOM_POINTS = 160
_AUTO_NAME = re.compile(r"(C\d+|Corner at \d+ m)", re.IGNORECASE)


def resolve_starts(starts, n_fallback: int = 3) -> tuple[list[float], bool]:
    """(sector starts as 0..1 fractions, taken from the track). The track's own split points when there are any;
    otherwise n_fallback equal parts (False), so a session with no probe still gets sector views."""
    vals: list[float] = []
    for x in starts or []:
        try:
            f = float(x)
        except (TypeError, ValueError):
            continue
        if np.isfinite(f) and 0.0 <= f < 1.0:
            vals.append(round(f, 6))
    vals = sorted(set(vals))
    if vals:
        return vals, True
    n = max(1, int(n_fallback or 3))
    return [round(i / n, 6) for i in range(n)], False


def bounds(starts: list[float]) -> list[float]:
    """Sector edges 0 = b[0] < ... < b[n] = 1. Sector k runs from b[k-1] to b[k]. Same numbering as
    braking.sector_of: the first split point starts S1 and anything before it belongs to S1 as well."""
    return [0.0] + [float(s) for s in starts[1:]] + [1.0]


def sector_of(lap_pct: float, starts: list[float]) -> int:
    """1-based sector holding lap_pct."""
    b = bounds(starts)
    return int(min(max(np.searchsorted(b, float(lap_pct), side="right"), 1), len(b) - 1))


def corner_label(name: str, lap_pct: float, starts: list[float], length_m: float) -> str:
    """How a detected corner is named in text: a name the driver typed wins, otherwise the sector and the
    distance, 'S5 (corner at 3896 m)'. Never used as a key."""
    n = str(name or "").strip()
    if n and not _AUTO_NAME.fullmatch(n):
        return n
    return f"S{sector_of(lap_pct, starts)} (corner at {int(round(float(lap_pct) * float(length_m)))} m)"


def where(row: dict) -> str:
    """'S5, 3500 to 4100 m'."""
    return f"{row['name']}, {int(round(row['start_m']))} to {int(round(row['end_m']))} m"


def _who(aligned: dict, who: str, a: int, z: int, step_m: float) -> dict:
    kph = aligned[f"{who}_kph"][a:z]
    brk = aligned[f"{who}_Brake"][a:z]
    thr = aligned[f"{who}_Throttle"][a:z]
    out = {f"{who}_min_kph": round(float(np.nanmin(kph)), 1), f"{who}_top_kph": round(float(np.nanmax(kph)), 1),
           f"{who}_peak_brake": round(float(np.nanmax(brk)), 2),
           f"{who}_brake_m": round(float((brk > BRAKE_ON).sum() * step_m)),
           f"{who}_full_throttle_pct": round(float((thr > FULL_THROTTLE).mean() * 100)),
           f"{who}_coast_m": round(float(coast_mask(thr, brk).sum() * step_m))}
    st = aligned.get(f"{who}_SteeringWheelAngle")
    out[f"{who}_max_steer_deg"] = (round(float(np.degrees(np.nanmax(np.abs(st[a:z]))))) if st is not None
                                   and not np.isnan(st[a:z]).all() else None)
    return out


def sector_rows(aligned: dict, starts: list[float], gap_s: float | None = None) -> list[dict]:
    """One row per sector: where it is, the time lost in it and this lap against the reference.

    time_lost_s of every sector is the change of the gap trace across the sector, the first starting at 0 and the
    last ending at gap_s (the lap time difference, the number shown at the line). The parts therefore add up to
    that stated total exactly (the rounding left over goes to the largest part)."""
    b = bounds(starts)
    n = len(b) - 1
    pct, dist, delta = aligned["pct"], aligned["dist_m"], aligned["delta"]
    length = float(aligned["track_length_m"])
    step_m = float(dist[1] - dist[0])
    end = float(gap_s) if gap_s is not None else float(delta[-1])
    edges = [0.0] + [float(np.interp(x, pct, delta)) for x in b[1:-1]] + [end]
    lost = [round(edges[k + 1] - edges[k], 3) for k in range(n)]
    off = round(round(end, 3) - sum(lost), 3)
    if off:
        k = int(np.argmax(np.abs(lost)))
        lost[k] = round(lost[k] + off, 3)
    rows = []
    for k in range(n):
        a = int(np.searchsorted(pct, b[k], side="left"))
        z = int(np.searchsorted(pct, b[k + 1], side="left")) if k < n - 1 else len(pct)
        z = max(z, a + 2)
        row = {"name": f"S{k + 1}", "index": k, "start_pct": round(b[k], 4), "end_pct": round(b[k + 1], 4),
               "lap_pct": round((b[k] + b[k + 1]) / 2, 4), "start_m": round(b[k] * length, 1),
               "end_m": round(b[k + 1] * length, 1), "time_lost_s": lost[k],
               "pct_of_gap": round(lost[k] / end * 100) if end > 0 else 0,
               "ref_off_track": bool(np.asarray(aligned["ref_offtrack"][a:z]).any()), "a": a, "z": z}
        row.update(_who(aligned, "me", a, z, step_m))
        row.update(_who(aligned, "ref", a, z, step_m))
        rows.append(row)
    return rows


def sector_zoom(aligned: dict, row: dict) -> dict:
    """Speed, brake and throttle over one sector, x in metres from the sector's start."""
    a, z = row["a"], row["z"]
    idx = np.linspace(a, z - 1, min(ZOOM_POINTS, z - a)).astype(int)
    x = aligned["dist_m"][idx] - row["start_m"]
    r = lambda arr, k=1: [round(float(v), k) for v in arr]
    keep = ("name", "index", "start_pct", "end_pct", "lap_pct", "start_m", "end_m", "time_lost_s", "pct_of_gap",
            "ref_off_track", "me_min_kph", "ref_min_kph", "me_top_kph", "ref_top_kph", "me_peak_brake",
            "ref_peak_brake", "me_full_throttle_pct", "ref_full_throttle_pct", "me_coast_m", "ref_coast_m",
            "me_brake_m", "ref_brake_m")
    out = {k: row[k] for k in keep}
    out.update({"x": r(x, 0),
                "me_kph": r(aligned["me_kph"][idx]), "ref_kph": r(aligned["ref_kph"][idx]),
                "me_brake": r(aligned["me_Brake"][idx] * 100, 0), "ref_brake": r(aligned["ref_Brake"][idx] * 100, 0),
                "me_thr": r(aligned["me_Throttle"][idx] * 100, 0), "ref_thr": r(aligned["ref_Throttle"][idx] * 100, 0),
                "me_peak": round(row["me_peak_brake"] * 100), "ref_peak": round(row["ref_peak_brake"] * 100)})
    return out


def sector_bars(rows: list[dict], gap_s: float) -> list[dict]:
    """Time lost per sector for the bars panel. Widths are relative to the largest part."""
    gaining = gap_s <= 0
    mx = max([abs(r["time_lost_s"]) if gaining else r["time_lost_s"] for r in rows] + [0.01])
    return [{"name": r["name"], "lap_pct": r["lap_pct"], "lost": r["time_lost_s"],
             "pct_of_gap": r["pct_of_gap"] if gap_s > 0 else 0,
             "width": round((abs(r["time_lost_s"]) if gaining else max(r["time_lost_s"], 0)) / mx * 100),
             "gain": r["time_lost_s"] < 0, "ref_off_track": r["ref_off_track"],
             "start_m": r["start_m"], "end_m": r["end_m"]} for r in rows]


def public(rows: list[dict]) -> list[dict]:
    """The rows without the array indexes (for the page and for storage)."""
    return [{k: v for k, v in r.items() if k not in ("a", "z")} for r in rows]
