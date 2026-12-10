"""Build the compare section: one own lap against one reference lap."""
from __future__ import annotations

from pathlib import Path

from . import align as al
from . import corners as cn
from .loaders import load_lap, parse_g61_filename, slug


def build_compare(me_path: str | Path, ref_path: str | Path, *, tracks_dir: str | Path,
                  me_lap_time_s: float | None = None, ref_lap_time_s: float | None = None,
                  grid_points: int = 4000, prominence_kph: float = 6, spacing: int = 40) -> dict:
    me_meta = parse_g61_filename(me_path)
    ref_meta = parse_g61_filename(ref_path)
    me_lt = me_lap_time_s or me_meta.get("lap_time_s")
    ref_lt = ref_lap_time_s or ref_meta.get("lap_time_s")
    if not me_lt or not ref_lt:
        raise ValueError("Lap time unknown. Keep the Garage 61 filename or pass --me-time / --ref-time.")

    me = load_lap(me_path, me_lt)
    ref = load_lap(ref_path, ref_lt)
    aligned = al.align(me, ref, grid_points)
    corners = cn.detect_corners(aligned, prominence_kph, spacing)
    track_slug = slug(me_meta.get("track") or ref_meta.get("track") or "unknown-track")
    cn.load_or_create_corner_map(tracks_dir, track_slug, corners)
    rows = cn.corner_metrics(aligned, corners)
    summary = cn.lap_summary(aligned)
    biggest = max(rows, key=lambda r: r["time_lost_s"]) if rows else None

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
        "_aligned": aligned,   # kept for the coaching layer, not rendered
        "_me_df": me,
    }
