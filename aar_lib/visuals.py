"""Chart payloads for the report: track map with sector badges, friction circle, tyres. corner_zoom is kept for a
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
    """SVG-ready track outline in a 0..1000 box. Each point is [x, y, seconds lost per 100 m, distance in m] on the
    same dist_m grid the traces use, so the map and the charts share one cursor. One badge per sector at the
    sector's midpoint on the line and one dot where each sector starts (report v14: no floating labels; badges and
    lines are sized in screen pixels by the report's script). place_labels is no longer used here."""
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
    pts = [[round(float(sx[i]), 1), round(float(sy[i]), 1), round(float(rate[i]), 3), round(float(dist[i]), 1)]
           for i in idx]

    def at(pct: float) -> int:
        return int(np.clip(np.searchsorted(aligned["pct"], pct), 0, n - 1))

    badges, starts = [], []
    for k, r in enumerate(sector_rows):
        p = at(r["lap_pct"])                              # the sector's midpoint, on the line
        badges.append({"name": r["name"], "n": k + 1, "x": round(float(sx[p]), 1), "y": round(float(sy[p]), 1),
                       "dist_m": round(float(dist[p]), 1), "lost": r["time_lost_s"]})
        q = at(r["start_pct"])
        starts.append({"name": r["name"], "x": round(float(sx[q]), 1), "y": round(float(sy[q]), 1)})
    moments = []
    for e in me_events:
        i = at(e["lap_pct"])
        moments.append({"x": round(float(sx[i]), 1), "y": round(float(sy[i]), 1), "severity": e["severity"]})
    start = [round(float(sx[0]), 1), round(float(sy[0]), 1)]
    return {"x0": 0, "y0": 0, "w": round(w), "h": round(h), "pts": pts, "badges": badges, "starts": starts,
            "moments": moments, "start": start, "track_length_m": round(float(aligned["track_length_m"]), 1)}


def nearest_point(pts: list, dist_m: float) -> int:
    """Index of the map point nearest to a distance along the lap (pts as track_map gives them). The report's
    script does the same lookup for the shared cursor."""
    d = np.array([p[3] for p in pts], dtype=float)
    return int(np.argmin(np.abs(d - float(dist_m))))


G = 9.81
GG_POINTS = 300
TYRE_POS = ("LF", "RF", "LR", "RR")


def _num(d, col):
    if col not in d:
        return None
    v = d[col].astype(float).to_numpy()
    v = v[np.isfinite(v)]
    return v if len(v) else None


GG_SMOOTH = 5            # samples (about 0.08 s at 60 Hz): one light filter for the dots, the peaks and the limit
GG_LIMIT_PCTL = 99       # your grip limit on the lap: this percentile of total g (kerb spikes stay above it)
GG_MAX_EDGE_X = 1.6      # the outer edge never goes past this times the limit; a spike beyond it is pinned to the edge
GG_FLAG_POINTS = 200     # at most this many past-the-limit or slide samples are drawn on top of the GG_POINTS sample
BIAS_DEFAULT = 50.0      # dcBrakeBias flat at this value is the sim's default, not a setting (Porsche 992 Cup: 49.98)


def _ceil_half(x: float) -> float:
    return float(np.ceil(round(x, 6) / 0.5) * 0.5)


def friction(lat_ms2, lon_ms2, slide_windows: list[tuple[int, int]] | None = None) -> dict | None:
    """Friction circle payload for one lap. lat positive = to the left (iRacing; it follows yaw rate and steering),
    lon positive = accelerating. Dots, peaks and the limit all come from the same lightly filtered signal
    (GG_SMOOTH samples). limit_g: GG_LIMIT_PCTL percentile of total g. edge_g: the largest drawn point rounded up
    to 0.5 g (capped at GG_MAX_EDGE_X times the limit, points past it are pinned to the edge). flag per point:
    0 inside the limit, 1 past the limit, 2 inside a countersteer (slide) window."""
    lat = np.asarray(lat_ms2, dtype=float) / G
    lon = np.asarray(lon_ms2, dtype=float) / G
    n = min(len(lat), len(lon))
    if n < 3:
        return None
    lat, lon = lat[:n], lon[:n]
    k = min(GG_SMOOTH, n)
    sm = lambda a: np.convolve(a, np.ones(k) / k, mode="same")
    lat, lon = sm(lat), sm(lon)
    tot = np.hypot(lat, lon)
    limit = float(np.percentile(tot, GG_LIMIT_PCTL))
    slide = np.zeros(n, dtype=bool)
    for i0, i1 in slide_windows or []:
        slide[max(0, i0):min(n, i1)] = True
    flag = np.where(slide, 2, np.where(tot > limit, 1, 0))
    idx = set(np.linspace(0, n - 1, min(GG_POINTS, n)).astype(int).tolist())
    hot = np.flatnonzero(flag > 0)
    if len(hot) > GG_FLAG_POINTS:
        hot = hot[np.linspace(0, len(hot) - 1, GG_FLAG_POINTS).astype(int)]
    idx = sorted(idx | set(hot.tolist()))
    edge = min(_ceil_half(float(tot[idx].max())), _ceil_half(limit * GG_MAX_EDGE_X))
    edge = max(edge, _ceil_half(limit), 0.5)
    return {"lat": [round(float(lat[i]), 2) for i in idx], "lon": [round(float(lon[i]), 2) for i in idx],
            "flag": [int(flag[i]) for i in idx], "limit_g": round(limit, 2), "edge_g": edge,
            "pctl": GG_LIMIT_PCTL, "past_n": int(sum(1 for i in idx if flag[i] > 0)),
            "slide_n": int(sum(1 for i in idx if flag[i] == 2)),
            "pinned_n": int(sum(1 for i in idx if tot[i] > edge)),
            "peak_brake_g": round(float(np.percentile(-lon, GG_LIMIT_PCTL)), 2),
            "peak_lat_g": round(float(np.percentile(np.abs(lat), GG_LIMIT_PCTL)), 2), "left_positive": True}


def brake_bias(values) -> float | None:
    """Median dcBrakeBias, or None when the channel is missing or flat at the sim's default (50%), which means the
    car has no bias setting recorded rather than a real 50% setting."""
    if values is None or not len(values):
        return None
    v = np.asarray(values, dtype=float)
    if float(np.ptp(v)) < 0.05 and abs(float(np.median(v)) - BIAS_DEFAULT) < 0.1:
        return None
    return round(float(np.median(v)), 1)


def lap_extras(me, ref) -> dict:
    """Friction circle of this lap (see friction), lap-average tyre temps (inside, middle, outside per corner) and
    brake bias for both laps. Any part whose channels are missing is None."""
    from . import stability
    out: dict = {"gg": None, "tyres": None, "bias": None}
    if "LatAccel" in me and "LongAccel" in me:
        g = me[["LatAccel", "LongAccel"]].astype(float)
        ok = np.isfinite(g.to_numpy()).all(axis=1)
        windows = stability.countersteer_windows(me) if ok.all() else []
        if ok.sum() >= 3:
            out["gg"] = friction(g["LatAccel"].to_numpy()[ok], g["LongAccel"].to_numpy()[ok], windows)
    tyres = {}
    for pos in TYRE_POS:
        vals = [_num(me, f"{pos}tireTemp[{i}]") for i in range(3)]
        if not all(v is not None for v in vals):       # .ibt laps: carcass temps tempCL/CM/CR, same left to right order
            vals = [_num(me, f"{pos}temp{s}") for s in ("CL", "CM", "CR")]
        if all(v is not None for v in vals):
            # iRacing order is left to right across the tyre; report inside, middle, outside
            t = [round(float(v.mean()), 1) for v in vals]
            tyres[pos] = t if pos in ("RF", "RR") else t[::-1]
    out["tyres"] = tyres or None
    mb, rb = brake_bias(_num(me, "dcBrakeBias")), brake_bias(_num(ref, "dcBrakeBias"))
    if mb is not None:
        out["bias"] = {"me": mb, "ref": rb}
    return out
