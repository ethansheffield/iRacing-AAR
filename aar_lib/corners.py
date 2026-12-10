"""Corner detection, per-corner metrics and the editable per-track corner map."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from scipy.signal import find_peaks

from .align import coast_mask

BRAKE_ON = 0.10
FULL_THROTTLE = 0.98
MAP_MATCH_TOLERANCE = 0.02


def detect_corners(aligned: dict, prominence_kph: float = 6, spacing: int = 40) -> list[dict]:
    """Corners = local minima of the reference speed trace. Window runs halfway to the neighbours."""
    sr = aligned["ref_kph"]
    pk, _ = find_peaks(-sr, prominence=prominence_kph, distance=spacing)
    n = len(sr)
    corners = []
    for i, p in enumerate(pk):
        lo = pk[i - 1] if i > 0 else 0
        hi = pk[i + 1] if i + 1 < len(pk) else n - 1
        corners.append({
            "index": i,
            "apex": int(p),
            "start": int((lo + p) // 2),
            "end": int((p + hi) // 2),
            "lap_pct": round(float(aligned["pct"][p]), 3),
        })
    return corners


def _first(mask: np.ndarray) -> int | None:
    idx = np.flatnonzero(mask)
    return int(idx[0]) if len(idx) else None


def corner_metrics(aligned: dict, corners: list[dict]) -> list[dict]:
    dist = aligned["dist_m"]
    step_m = float(dist[1] - dist[0])
    rows = []
    for c in corners:
        a, p, b = c["start"], c["apex"], c["end"]
        row = {"lap_pct": c["lap_pct"], "name": c.get("name", f"C{c['index'] + 1}")}
        row["time_lost_s"] = round(float(aligned["delta"][b] - aligned["delta"][a]), 3)
        for who in ("me", "ref"):
            kph = aligned[f"{who}_kph"]
            brk = aligned[f"{who}_Brake"]
            thr = aligned[f"{who}_Throttle"]
            bi = _first(brk[a:p] > BRAKE_ON)
            ti = _first(thr[p:b] > FULL_THROTTLE)
            row[f"{who}_min_kph"] = round(float(kph[a:b].min()), 1)
            row[f"{who}_brake_m"] = round(float(dist[a + bi]), 1) if bi is not None else None
            row[f"{who}_full_throttle_m"] = round(float(dist[p + ti]), 1) if ti is not None else None
            row[f"{who}_peak_brake"] = round(float(brk[a:p].max()), 2) if p > a else 0.0
            row[f"{who}_coast_m"] = round(float(coast_mask(thr[a:b], brk[a:b]).sum() * step_m), 1)
            gear = aligned.get(f"{who}_Gear")
            if gear is not None and not np.isnan(gear).all():
                lo, hi = max(a, p - 20), min(b, p + 20)
                g = np.rint(gear[lo:hi]).astype(int)
                g = g[g > 0]
                row[f"{who}_apex_gear"] = int(np.bincount(g).argmax()) if len(g) else None
            else:
                row[f"{who}_apex_gear"] = None
            st = aligned.get(f"{who}_SteeringWheelAngle")
            if st is not None and not np.isnan(st).all():
                row[f"{who}_max_steer_deg"] = round(float(np.degrees(np.abs(st[a:b]).max())))
                row[f"{who}_steer_total"] = float(np.abs(st[a:b]).sum())
            else:
                row[f"{who}_max_steer_deg"] = None
                row[f"{who}_steer_total"] = None
        apex_m = float(dist[p])
        row["apex_m"] = round(apex_m, 1)
        for who in ("me", "ref"):
            bm = row[f"{who}_brake_m"]
            row[f"{who}_brake_before_apex_m"] = round(apex_m - bm) if bm is not None else None
        row["brake_diff_m"] = _diff(row["ref_brake_m"], row["me_brake_m"])
        row["throttle_late_m"] = _diff(row["me_full_throttle_m"], row["ref_full_throttle_m"])
        row["min_speed_diff_kph"] = round(row["me_min_kph"] - row["ref_min_kph"], 1)
        row["ref_off_track"] = bool(aligned["ref_offtrack"][a:b].any())
        if row["me_steer_total"] and row["ref_steer_total"]:
            row["steer_extra_pct"] = round((row["me_steer_total"] / row["ref_steer_total"] - 1) * 100)
        else:
            row["steer_extra_pct"] = None
        row.pop("me_steer_total"); row.pop("ref_steer_total")
        rows.append(row)
    return rows


def _diff(x: float | None, y: float | None) -> float | None:
    if x is None or y is None:
        return None
    return round(x - y, 1)


def lap_summary(aligned: dict) -> dict:
    step_m = float(aligned["dist_m"][1] - aligned["dist_m"][0])
    coast = lambda who: float(coast_mask(aligned[f"{who}_Throttle"], aligned[f"{who}_Brake"]).sum() * step_m)
    return {
        "gap_s": round(float(aligned["delta"][-1]), 3),
        "me_coast_m": round(coast("me")),
        "ref_coast_m": round(coast("ref")),
        "me_top_kph": round(float(np.nanmax(aligned["me_kph"])), 1),
        "ref_top_kph": round(float(np.nanmax(aligned["ref_kph"])), 1),
        "track_length_m": round(aligned["track_length_m"]),
    }


# ---------- corner map cache ----------

def load_or_create_corner_map(tracks_dir: str | Path, track_slug: str, corners: list[dict]) -> list[dict]:
    """Attach names from data/tracks/<slug>.json. Creates the file (C1..Cn) on first run.

    Detected corners are matched to saved ones by nearest lap_pct within MAP_MATCH_TOLERANCE.
    Unmatched detections keep a C<n> name and are appended to the file.
    """
    path = Path(tracks_dir) / f"{track_slug}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = json.loads(path.read_text()) if path.exists() else []
    changed = not path.exists()
    for c in corners:
        match = min(saved, key=lambda s: abs(s["lap_pct"] - c["lap_pct"]), default=None)
        if match and abs(match["lap_pct"] - c["lap_pct"]) <= MAP_MATCH_TOLERANCE:
            c["name"] = match["name"]
        else:
            c["name"] = f"C{len(saved) + 1}"
            saved.append({"lap_pct": c["lap_pct"], "name": c["name"]})
            changed = True
    if changed:
        saved.sort(key=lambda s: s["lap_pct"])
        path.write_text(json.dumps(saved, indent=2))
    return corners
