"""Chart payloads for the report: corner zoom traces, track map, time-lost bars."""
from __future__ import annotations

import numpy as np

MAP_POINTS = 700
ZOOM_POINTS = 140
ZOOM_BEFORE_M = 320     # meters shown before the apex (extended to fit the earliest brake point)
ZOOM_AFTER_M = 280


def corner_zoom(aligned: dict, corner: dict, row: dict) -> dict:
    """Speed, brake and throttle around one corner, x in meters relative to the reference apex."""
    a, p, b = corner["start"], corner["apex"], corner["end"]
    dist = aligned["dist_m"]
    brakes = [v for v in (row.get("me_brake_before_apex_m"), row.get("ref_brake_before_apex_m")) if v is not None]
    before = max([ZOOM_BEFORE_M] + [v + 80 for v in brakes])
    a = max(a, int(np.searchsorted(dist, dist[p] - before)))
    b = min(b, int(np.searchsorted(dist, dist[p] + ZOOM_AFTER_M)))
    idx = np.linspace(a, b, min(ZOOM_POINTS, b - a + 1)).astype(int)
    x = aligned["dist_m"][idx] - aligned["dist_m"][p]
    r = lambda arr, k=1: [round(float(v), k) for v in arr]
    return {
        "name": row["name"], "lap_pct": row["lap_pct"], "time_lost_s": row["time_lost_s"],
        "x": r(x, 0),
        "me_kph": r(aligned["me_kph"][idx]), "ref_kph": r(aligned["ref_kph"][idx]),
        "me_brake": r(aligned["me_Brake"][idx] * 100, 0), "ref_brake": r(aligned["ref_Brake"][idx] * 100, 0),
        "me_thr": r(aligned["me_Throttle"][idx] * 100, 0), "ref_thr": r(aligned["ref_Throttle"][idx] * 100, 0),
        "me_brake_before_apex_m": row.get("me_brake_before_apex_m"),
        "ref_brake_before_apex_m": row.get("ref_brake_before_apex_m"),
        "me_min_kph": row["me_min_kph"], "ref_min_kph": row["ref_min_kph"],
        "me_peak": round(row["me_peak_brake"] * 100), "ref_peak": round(row["ref_peak_brake"] * 100),
        "ref_off_track": row["ref_off_track"],
    }


def _xy(lat: np.ndarray, lon: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    lat0 = np.nanmean(lat)
    x = (lon - np.nanmean(lon)) * 111_320 * np.cos(np.radians(lat0))
    y = (lat - lat0) * 110_540
    return x, y


def track_map(aligned: dict, corner_rows: list[dict], corners: list[dict], me_events: list[dict]) -> dict | None:
    """SVG-ready track outline in a 0..1000 box, each segment tagged with time gained or lost per 100m."""
    lat, lon = aligned.get("ref_Lat"), aligned.get("ref_Lon")
    if lat is None or np.isnan(lat).all():
        return None
    x, y = _xy(lat, lon)
    span = max(x.max() - x.min(), y.max() - y.min()) or 1
    pad = 40
    sx = (x - x.min()) / span * (1000 - 2 * pad) + pad
    sy = (y.max() - y) / span * (1000 - 2 * pad) + pad   # north up
    w = float((x.max() - x.min()) / span * (1000 - 2 * pad) + 2 * pad)
    h = float((y.max() - y.min()) / span * (1000 - 2 * pad) + 2 * pad)

    n = len(sx)
    idx = np.linspace(0, n - 1, MAP_POINTS).astype(int)
    delta = aligned["delta"]
    dist = aligned["dist_m"]
    # time lost per 100m, smoothed over about 60m
    rate = np.gradient(delta, dist) * 100
    k = max(1, int(60 / (dist[1] - dist[0])))
    rate = np.convolve(rate, np.ones(k) / k, mode="same")
    pts = [[round(float(sx[i]), 1), round(float(sy[i]), 1), round(float(rate[i]), 3)] for i in idx]

    labels = []
    for c, row in zip(corners, corner_rows):
        p = c["apex"]
        labels.append({"name": row["name"], "x": round(float(sx[p]), 1), "y": round(float(sy[p]), 1),
                       "lost": row["time_lost_s"]})
    moments = []
    for e in me_events:
        i = int(np.clip(np.searchsorted(aligned["pct"], e["lap_pct"]), 0, n - 1))
        moments.append({"x": round(float(sx[i]), 1), "y": round(float(sy[i]), 1), "severity": e["severity"]})
    # start/finish marker
    return {"w": round(w), "h": round(h), "pts": pts, "labels": labels, "moments": moments,
            "start": [round(float(sx[0]), 1), round(float(sy[0]), 1)]}


G = 9.81
GG_POINTS = 300
TYRE_POS = ("LF", "RF", "LR", "RR")


def _num(d, col):
    if col not in d:
        return None
    v = d[col].astype(float).to_numpy()
    v = v[np.isfinite(v)]
    return v if len(v) else None


def lap_extras(me, ref) -> dict:
    """Friction circle of this lap (lateral and longitudinal g), lap-average tyre temps (inside, middle,
    outside per corner) and brake bias for both laps. Any part whose channels are missing is None."""
    out: dict = {"gg": None, "tyres": None, "bias": None}
    lat, lon = _num(me, "LatAccel"), _num(me, "LongAccel")
    if lat is not None and lon is not None and len(lat) == len(lon):
        idx = np.linspace(0, len(lat) - 1, min(GG_POINTS, len(lat))).astype(int)
        out["gg"] = {"lat": [round(float(v) / G, 2) for v in lat[idx]],
                     "lon": [round(float(v) / G, 2) for v in lon[idx]],
                     "peak_brake_g": round(float(-np.percentile(lon, 1)) / G, 2),
                     "peak_lat_g": round(float(np.percentile(np.abs(lat), 99)) / G, 2)}
    tyres = {}
    for pos in TYRE_POS:
        vals = [_num(me, f"{pos}tireTemp[{i}]") for i in range(3)]
        if all(v is not None for v in vals):
            # iRacing order is left to right across the tyre; report inside, middle, outside
            t = [round(float(v.mean()), 1) for v in vals]
            tyres[pos] = t if pos in ("RF", "RR") else t[::-1]
    out["tyres"] = tyres or None
    mb, rb = _num(me, "dcBrakeBias"), _num(ref, "dcBrakeBias")
    if mb is not None:
        out["bias"] = {"me": round(float(np.median(mb)), 1), "ref": round(float(np.median(rb)), 1) if rb is not None else None}
    return out
