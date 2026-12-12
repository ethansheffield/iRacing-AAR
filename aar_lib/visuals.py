"""Chart payloads for the report: track map with sector labels, friction circle, tyres. corner_zoom is kept for a
future corner data source; the report shows sector zooms (sectors.py)."""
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


MAP_PAD = 40             # room around the track inside the 0..1000 box
LABEL_ROOM = 300         # how far outside the track a label may go; the SVG box then grows to hold the labels
LABEL_H = 46
LABEL_CHAR_W = 18
TRACK_CLEARANCE = 24     # a label box stays this far from the track centre line (the road is 30 wide)
LABEL_GAP = 8
_SHIFTS = (0, 40, -40, 80, -80, 120, -120, 170, -170, 230, -230)


def _rect_hits(pts: np.ndarray, x: float, y: float, w: float, h: float, pad: float) -> bool:
    """True when any point lies within pad of the rectangle."""
    if not len(pts):
        return False
    dx = np.maximum(np.maximum(x - pts[:, 0], pts[:, 0] - (x + w)), 0)
    dy = np.maximum(np.maximum(y - pts[:, 1], pts[:, 1] - (y + h)), 0)
    return bool((np.hypot(dx, dy) < pad).any())


def rects_touch(a: tuple, b: tuple, gap: float = 0.0) -> bool:
    """Two (x, y, w, h) rectangles closer than gap."""
    return not (a[0] + a[2] + gap <= b[0] or b[0] + b[2] + gap <= a[0]
                or a[1] + a[3] + gap <= b[1] or b[1] + b[3] + gap <= a[1])


def place_labels(labels: list[dict], track: np.ndarray, bounds: tuple[float, float, float, float],
                 obstacles: list[tuple] | None = None) -> list[dict]:
    """Give every label a box that sits outside the track line.

    labels: [{"x", "y" (point on the track), "nx", "ny" (unit outward normal), "text", "lost", ...}]. The box starts
    on the outward normal at the point and, where that spot is taken, slides along the track, moves further out, or
    goes to the inside of the bend. A box never touches the track (TRACK_CLEARANCE), another box, an obstacle
    rectangle (x, y, w, h), nor leaves bounds (x0, y0, x1, y1). Adds bx, by, bw, bh and lx, ly (where the short leader
    line meets the box). Biggest losses are placed first; if no free spot exists the least bad one is used."""
    obstacles = list(obstacles or [])
    x0, y0, x1, y1 = bounds
    placed: list[tuple] = []
    result: dict[int, dict] = {}
    for i in sorted(range(len(labels)), key=lambda i: -abs(labels[i].get("lost", 0.0))):
        l = labels[i]
        bw = float(len(l["text"]) * LABEL_CHAR_W + 20)
        tx, ty = -l["ny"], l["nx"]                      # along the track
        best, best_cost = None, None
        for side in (1, -1):
            for off in range(50, 360, 25):
                for shift in _SHIFTS:
                    cx = l["x"] + side * l["nx"] * off + tx * shift
                    cy = l["y"] + side * l["ny"] * off + ty * shift
                    bx, by = cx - bw / 2, cy - LABEL_H / 2
                    rect = (bx, by, bw, LABEL_H)
                    bad = (bx < x0 or by < y0 or bx + bw > x1 or by + LABEL_H > y1)
                    bad += _rect_hits(track, bx, by, bw, LABEL_H, TRACK_CLEARANCE)
                    bad += any(rects_touch(rect, p, LABEL_GAP) for p in placed)
                    bad += any(rects_touch(rect, o, 0) for o in obstacles)
                    cost = bad * 10000 + off + abs(shift) * 0.6 + (150 if side < 0 else 0)
                    if best_cost is None or cost < best_cost:
                        best, best_cost = (bx, by, bw), cost
        bx, by, bw = best
        placed.append((bx, by, bw, LABEL_H))
        result[i] = {**{k: v for k, v in l.items() if k not in ("nx", "ny")}, "bx": round(bx, 1), "by": round(by, 1),
                     "bw": round(bw), "bh": LABEL_H, "lx": round(min(max(l["x"], bx), bx + bw), 1),
                     "ly": round(min(max(l["y"], by), by + LABEL_H), 1)}
    return [result[i] for i in range(len(labels))]


def track_map(aligned: dict, sector_rows: list[dict], me_events: list[dict]) -> dict | None:
    """SVG-ready track outline in a 0..1000 box, each segment tagged with time gained or lost per 100m, and one label
    per sector at the sector's midpoint (placed outside the line by place_labels)."""
    lat, lon = aligned.get("ref_Lat"), aligned.get("ref_Lon")
    if lat is None or np.isnan(lat).all():
        return None
    x, y = _xy(lat, lon)
    span = max(x.max() - x.min(), y.max() - y.min()) or 1
    pad = MAP_PAD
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
    line = np.column_stack([sx, sy])

    cx, cy = float(np.mean(sx)), float(np.mean(sy))
    labels = []
    for r in sector_rows:
        p = int(np.clip(np.searchsorted(aligned["pct"], r["lap_pct"]), 1, n - 2))
        tx, ty = float(sx[p + 1] - sx[p - 1]), float(sy[p + 1] - sy[p - 1])
        norm = float(np.hypot(tx, ty)) or 1.0
        nx, ny = ty / norm, -tx / norm                    # a normal of the track at this point
        if (float(sx[p]) - cx) * nx + (float(sy[p]) - cy) * ny < 0:
            nx, ny = -nx, -ny                             # the one pointing away from the middle of the map
        lost = r["time_lost_s"]
        labels.append({"name": r["name"], "x": round(float(sx[p]), 1), "y": round(float(sy[p]), 1), "nx": nx, "ny": ny,
                       "lost": lost, "text": f"{r['name']} {'+' if lost > 0 else ''}{lost:.2f}"})
    moments = []
    for e in me_events:
        i = int(np.clip(np.searchsorted(aligned["pct"], e["lap_pct"]), 0, n - 1))
        moments.append({"x": round(float(sx[i]), 1), "y": round(float(sy[i]), 1), "severity": e["severity"]})
    start = [round(float(sx[0]), 1), round(float(sy[0]), 1)]
    obstacles = [(m["x"] - 16, m["y"] - 38, 32, 44) for m in moments] + [(start[0] - 10, start[1] - 22, 20, 44)]
    labels = place_labels(labels, line, (-LABEL_ROOM, -LABEL_ROOM, w + LABEL_ROOM, h + LABEL_ROOM), obstacles)
    # the SVG box grows only as far as the labels need, so they always sit outside the line and inside the box
    xs = [0.0, w] + [b for l in labels for b in (l["bx"], l["bx"] + l["bw"])]
    ys = [0.0, h] + [b for l in labels for b in (l["by"], l["by"] + l["bh"])]
    bx0, by0 = min(xs) - 6, min(ys) - 6
    return {"x0": round(bx0), "y0": round(by0), "w": round(max(xs) + 6 - round(bx0)), "h": round(max(ys) + 6 - round(by0)),
            "pts": pts, "labels": labels, "moments": moments, "start": start}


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
