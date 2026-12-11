"""Build the compare section: one own lap against one reference lap."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from . import align as al
from . import corners as cn
from . import stability as st
from . import visuals as vz
from .loaders import load_lap, parse_g61_filename, slug


@lru_cache(maxsize=2)
def _load_cached(path: str, mtime_ns: int, lap_time_s: float):
    return load_lap(path, lap_time_s)


def load_lap_cached(path: str | Path, lap_time_s: float):
    """Reference laps are compared against many own laps in a row: parse the CSV once.
    The returned frame is shared, so callers must treat it as read-only."""
    p = Path(path)
    return _load_cached(str(p), p.stat().st_mtime_ns, float(lap_time_s))


def build_compare(me_path: str | Path, ref_path: str | Path, *, tracks_dir: str | Path,
                  me_lap_time_s: float | None = None, ref_lap_time_s: float | None = None,
                  grid_points: int = 4000, prominence_kph: float = 6, spacing: int = 40,
                  metrics_only: bool = False, track_length_m: float | None = None) -> dict:
    """metrics_only skips everything only the report needs (trace, zooms, map, stability) and returns
    just the per-corner rows, which is all that saving a lap's corners to the database uses.
    track_length_m: the session's official track length in metres; None keeps the GPS length."""
    me_meta = parse_g61_filename(me_path)
    ref_meta = parse_g61_filename(ref_path)
    me_lt = me_lap_time_s or me_meta.get("lap_time_s")
    ref_lt = ref_lap_time_s or ref_meta.get("lap_time_s")
    if not me_lt or not ref_lt:
        raise ValueError("Lap time unknown. Keep the Garage 61 filename or pass --me-time / --ref-time.")

    me = load_lap(me_path, me_lt)
    ref = load_lap_cached(ref_path, ref_lt)
    aligned = al.align(me, ref, grid_points, track_length_m=track_length_m)
    corners = cn.detect_corners(aligned, prominence_kph, spacing)
    track_slug = slug(me_meta.get("track") or ref_meta.get("track") or "unknown-track")
    cn.load_or_create_corner_map(tracks_dir, track_slug, corners)
    rows = cn.corner_metrics(aligned, corners)
    if metrics_only:
        return {"corners": rows, "track_slug": track_slug,
                "me": {"lap_id": me_meta.get("lap_id"), "path": str(me_path)},
                "ref": {"lap_id": ref_meta.get("lap_id"), "path": str(ref_path)}}
    summary = cn.lap_summary(aligned)
    biggest = max(rows, key=lambda r: r["time_lost_s"]) if rows else None

    me_events = st.attach_corners(st.countersteer_events(me), rows)
    ref_events = st.attach_corners(st.countersteer_events(ref), rows)
    zooms = [vz.corner_zoom(aligned, c, r) for c, r in zip(corners, rows)]
    zooms.sort(key=lambda z: z["time_lost_s"], reverse=True)
    gaining = summary["gap_s"] <= 0          # this lap is faster than the comparison lap (a new PB)
    max_lost = max([abs(r["time_lost_s"]) if gaining else r["time_lost_s"] for r in rows] + [0.01])
    bars = [{"name": r["name"], "lap_pct": r["lap_pct"], "lost": r["time_lost_s"],
             "pct_of_gap": round(r["time_lost_s"] / summary["gap_s"] * 100) if summary["gap_s"] > 0 else 0,
             "width": round((abs(r["time_lost_s"]) if gaining else max(r["time_lost_s"], 0)) / max_lost * 100),
             "gain": r["time_lost_s"] < 0, "ref_off_track": r["ref_off_track"]}
            for r in rows]

    return {
        "me": {"driver": me_meta.get("driver", "You"), "lap_time_s": me_lt, "lap_id": me_meta.get("lap_id"), "path": str(me_path)},
        "ref": {"driver": ref_meta.get("driver", "Reference"), "lap_time_s": ref_lt, "lap_id": ref_meta.get("lap_id"), "path": str(ref_path)},
        "car": me_meta.get("car") or ref_meta.get("car"),
        "track": me_meta.get("track") or ref_meta.get("track"),
        "track_slug": track_slug,
        "summary": summary,
        "corners": rows,
        "biggest": biggest,
        "trace": al.downsample(aligned),
        "bars": bars,
        "zooms": zooms,
        "map": vz.track_map(aligned, rows, corners, me_events),
        "stability": {"me": me_events, "ref": ref_events},
        "extras": vz.lap_extras(me, ref),
        "track_length_m": round(float(aligned["track_length_m"])),
        "_aligned": aligned,   # kept for the coaching layer, not rendered
        "_me_df": me,
    }
