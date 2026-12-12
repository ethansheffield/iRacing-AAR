"""Build the compare section: one own lap against one reference lap."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from . import align as al
from . import corners as cn
from . import sectors as sec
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
                  metrics_only: bool = False, track_length_m: float | None = None,
                  sector_starts: list[float] | None = None, n_sectors: int = 3) -> dict:
    """metrics_only skips everything only the report needs (trace, zooms, map, stability) and returns
    the per-corner rows (saved to the database) and the per-sector rows.
    track_length_m: the session's official track length in metres; None keeps the GPS length.
    sector_starts: the track's SplitTimeInfo sector starts (0..1); none known gives n_sectors equal parts.
    Corner rows stay (the coach and the braking tips read them) but the report shows sectors: every corner row
    carries a "label" ('S5 (corner at 3896 m)') for text, while "name" stays the key."""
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
    starts, from_track = sec.resolve_starts(sector_starts, n_sectors)
    for r in rows:
        r["label"] = sec.corner_label(r["name"], r["lap_pct"], starts, aligned["track_length_m"])
    lap_gap = round(float(me_lt) - float(ref_lt), 3)
    srows = sec.sector_rows(aligned, starts, lap_gap)
    if metrics_only:
        return {"corners": rows, "sectors": sec.public(srows), "track_slug": track_slug,
                "me": {"lap_id": me_meta.get("lap_id"), "path": str(me_path)},
                "ref": {"lap_id": ref_meta.get("lap_id"), "path": str(ref_path)}}
    summary = cn.lap_summary(aligned)
    # The one "at the line" number: this lap's time minus the comparison lap's time. The delta trace stops at
    # 0.999 of the lap and keeps its own clock, so its end is not the lap gap (kept as trace_end_s).
    summary["trace_end_s"] = summary["gap_s"]
    summary["gap_s"] = lap_gap
    biggest = max(rows, key=lambda r: r["time_lost_s"]) if rows else None

    me_events = st.attach_corners(st.countersteer_events(me), rows)
    ref_events = st.attach_corners(st.countersteer_events(ref), rows)
    for e in me_events + ref_events:
        e["sector"] = f"S{sec.sector_of(e['lap_pct'], starts)}"
    zooms = [sec.sector_zoom(aligned, r) for r in srows]
    zooms.sort(key=lambda z: z["time_lost_s"], reverse=True)        # worst sector first
    bars = sec.sector_bars(srows, lap_gap)

    return {
        "me": {"driver": me_meta.get("driver", "You"), "lap_time_s": me_lt, "lap_id": me_meta.get("lap_id"), "path": str(me_path)},
        "ref": {"driver": ref_meta.get("driver", "Reference"), "lap_time_s": ref_lt, "lap_id": ref_meta.get("lap_id"), "path": str(ref_path)},
        "car": me_meta.get("car") or ref_meta.get("car"),
        "track": me_meta.get("track") or ref_meta.get("track"),
        "track_slug": track_slug,
        "summary": summary,
        "corners": rows,                 # not shown: corner views are off until a corner data source exists
        "sectors": sec.public(srows),
        "sector_starts": starts,
        "sectors_from_track": from_track,
        "biggest": biggest,
        "trace": al.downsample(aligned),
        "bars": bars,
        "zooms": zooms,
        "map": vz.track_map(aligned, srows, me_events),
        "stability": {"me": me_events, "ref": ref_events},
        "extras": vz.lap_extras(me, ref),
        "track_length_m": round(float(aligned["track_length_m"])),
        "_aligned": aligned,   # kept for the coaching layer, not rendered
        "_me_df": me,
    }
