"""Clean laps and braking zones (Phase 0 groundwork for the braking suite).

clean_laps(...)        which laps of a session count for braking analysis, with a reason for every other lap
find_brake_zones(...)  brake on and brake off points on one lap's 1 m grid
zone_anchors(...)      the track's braking zone anchors with their stable ids (see "Zone ids" below)
lap_zones(...)         zones of one lap with their stable zone id and min-speed point
zone_label(...)        what a zone is called on screen (a display label only, never a key)
zone_losses(...)       seconds lost to the reference in the braking and entry phase of each zone, read from the
                       two laps' sample clocks so they add up to the real lap time gap
reconcile(...)         zone losses plus the rest of the lap against the lap time gap (warns, never fails)
session_zones(...)     the whole thing for one session: reads the clean laps from the session's .ibt by row
                       range, the reference lap CSV, stores brake_zones rows and returns a summary. Never raises.

Zone ids: every corner position in data/tracks/<slug>.json (written by corners.py) is a zone anchor. The first
time an anchor is seen it gets a permanent id S<sector>Z<n>, stored in that file as "zone_id": its sector from
the session's SplitTimeInfo split points and the next free number in that sector (anchors present at first
use are numbered in track order). The id never changes afterwards, and stored zones and tips key on it. The
display label is separate: a name the driver typed into the file's "name" (anything but the default C<n>),
else "S3 zone 2 (1580 m)". Renaming a corner, or later adding official turn numbers, changes only the label.

Library module: every value comes in as an argument; it never reads config. Tuning constants are below.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from . import distance as ds

# ---- Tuning constants -------------------------------------------------------------------------
BRAKE_ON = 0.05             # Brake (0..1) above this counts as braking
BRAKE_HOLD_S = 0.2          # a brake application must stay on this long ...
BRAKE_HOLD_M = 10.0         # ... or this far to start a zone
BRAKE_OFF_S = 0.1           # brake off = Brake below BRAKE_ON for this long (shorter dips stay inside the zone)
MERGE_GAP_M = 20.0          # zones closer than this (brake off to next brake on) merge into one
CORNER_WINDOW_M = 400.0     # a zone leads into the first corner whose min-speed point is after its start and this close
MIN_SPEED_SEARCH_M = 100.0  # a lap's own min-speed point is searched this far either side of the map's corner position
CLEAN_CUTOFF_PCT = 107.0    # clean laps: lap time at most this % of the session's settled median
MIN_CLEAN_LAPS = 3          # fewer clean laps than this: no corner tips
RECONCILE_TOL_S = 0.05      # own minus reference lap clock vs the real lap time gap; a bigger difference logs a warning
CSV_RATE_HZ = 60            # sample rate of Garage 61 and saved lap CSVs (they carry no time column)
LAP_CHANNELS = ("Speed", "LapDistPct", "Brake")      # channels read from the .ibt and the reference CSV
# PlayerTrackSurface values that make a lap unclean: -1 not in world, 0 off track, 1 pit stall, 2 pit lane.
OFF_TRACK_SURFACES = frozenset({-1, 0})
PIT_SURFACES = frozenset({1, 2})
# -----------------------------------------------------------------------------------------------

KPH = 3.6
_DEFAULT_NAME = re.compile(r"C\d+")          # corners.py's automatic names; anything else was typed by the driver
_ZONE_ID = re.compile(r"S(\d+)Z(\d+)")


# ---------------------------------------------------------------- clean laps

def _frame(laps: list[dict]) -> pd.DataFrame:
    """The lap list as a session-export-like frame, so session.py's validity and settled rules apply."""
    n_sec = max((len(l.get("sectors") or []) for l in laps), default=0)
    rows = []
    for l in laps:
        r = {"Run": int(l["run"]), "Lap": int(l["lap"]), "Lap time": float(l["lap_time_s"]),
             "Clean": int(bool(l.get("clean", True))), "Pit in": int(bool(l.get("pit_in"))),
             "Pit out": int(bool(l.get("pit_out")))}
        secs = l.get("sectors") or []
        for i in range(n_sec):
            v = secs[i] if i < len(secs) else None
            r[f"Sector {i + 1}"] = np.nan if v is None else float(v)
        rows.append(r)
    return pd.DataFrame(rows)


def _surface_reason(surface) -> str | None:
    if surface is None:
        return None
    s = np.asarray(surface).astype(int)
    if np.isin(s, list(OFF_TRACK_SURFACES)).any():
        return "off track"
    if np.isin(s, list(PIT_SURFACES)).any():
        return "on pit road"
    return None


def clean_laps(laps: list[dict], *, ref_wetness: int | None = None, cutoff_pct: float = CLEAN_CUTOFF_PCT,
               min_laps: int = MIN_CLEAN_LAPS) -> dict:
    """Pick the laps that count for braking analysis.

    laps: dicts with key, run, lap, lap_time_s, pit_in, pit_out, clean (the summary flag: no off-track sample and
    no incident), sectors, and optionally surface (PlayerTrackSurface samples of the lap, None when the channel
    is missing) and wetness (TrackWetness of the lap, None when unknown).

    A lap is clean when it is valid (session.py rules: not an out, pit in or pit out lap, all sectors, not a
    partial lap), has no off-track or pit-road sample (PlayerTrackSurface when present) and no incident
    (summary flag), is settled (session.py warm-up rule, per run), is within cutoff_pct of the settled median,
    and has the same TrackWetness as the reference when both are known.

    Returns {"clean": [lap dicts], "rejected": [{key, run, lap, lap_time_s, reason}], "settled_median_s",
    "laps_needed"} where laps_needed is how many more clean laps tips need (0 when enough)."""
    from .session import rejected_laps, settled_flags
    out = {"clean": [], "rejected": [], "settled_median_s": None, "laps_needed": min_laps}
    if not laps:
        return out
    d = _frame(laps)
    reason: dict[int, str] = {}
    rej = rejected_laps(d, cutoff_pct=float("inf"))           # validity only; the time cutoff comes below
    for i, r in rej["reason"].items():
        reason[int(i)] = str(r)
    for i, l in enumerate(laps):
        if i in reason:
            continue
        why = _surface_reason(l.get("surface"))
        if why is None and not l.get("clean", True):
            why = "incident or off track"
        if why:
            reason[i] = why
    cand = d[[i not in reason for i in range(len(laps))]]
    if len(cand):
        settled = settled_flags(cand)
        for i in cand.index[~settled.to_numpy()]:
            reason[int(i)] = "warm-up lap"
        st = cand[settled.to_numpy()]
        if len(st):
            med = float(st["Lap time"].median())
            out["settled_median_s"] = med
            for i, t in st["Lap time"].items():
                if t > med * cutoff_pct / 100:
                    reason[int(i)] = f"slower than {cutoff_pct:g}% of the settled median"
    for i, l in enumerate(laps):
        if i in reason:
            continue
        w = l.get("wetness")
        if ref_wetness is not None and w is not None and int(w) != int(ref_wetness):
            reason[i] = "track wetness differs from the reference lap"
    for i, l in enumerate(laps):
        if i in reason:
            out["rejected"].append({"key": l.get("key"), "run": l["run"], "lap": l["lap"],
                                    "lap_time_s": l["lap_time_s"], "reason": reason[i]})
        else:
            out["clean"].append(l)
    out["laps_needed"] = max(0, min_laps - len(out["clean"]))
    return out


# ---------------------------------------------------------------- zone detection

def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Half-open index ranges [i, j) where mask is True."""
    m = np.concatenate([[False], np.asarray(mask, dtype=bool), [False]])
    edges = np.flatnonzero(np.diff(m.astype(int)))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def find_brake_zones(dist_m: np.ndarray, brake: np.ndarray, t_s: np.ndarray, *, on: float = BRAKE_ON,
                     hold_s: float = BRAKE_HOLD_S, hold_m: float = BRAKE_HOLD_M, off_s: float = BRAKE_OFF_S,
                     merge_m: float = MERGE_GAP_M) -> list[tuple[float, float]]:
    """(brake_on_m, brake_off_m) of every braking zone on one lap's grid.

    Braking = Brake above `on`. Dips below it shorter than off_s stay inside the application. An application
    counts when it lasts at least hold_s or hold_m. Zones closer than merge_m (brake off to next brake on)
    merge. brake_off_m is the first metre of the sustained release."""
    dist = np.asarray(dist_m, dtype=float)
    t = np.asarray(t_s, dtype=float)
    n = len(dist)
    if n < 2:
        return []
    b = np.nan_to_num(np.clip(np.asarray(brake, dtype=float), 0.0, 1.0)) > on
    at = lambda j: min(j, n - 1)
    apps: list[list[int]] = []
    for i, j in _runs(b):
        if apps and t[i] - t[at(apps[-1][1])] < off_s:
            apps[-1][1] = j                                 # a short dip: same application
        else:
            apps.append([i, j])
    kept = [(i, j) for i, j in apps
            if t[at(j)] - t[i] >= hold_s - 1e-9 or dist[at(j)] - dist[i] >= hold_m - 1e-9]
    zones: list[list[float]] = []
    for i, j in kept:
        on_m, off_m = float(dist[i]), float(dist[at(j)])
        if zones and on_m - zones[-1][1] < merge_m:
            zones[-1][1] = off_m
        else:
            zones.append([on_m, off_m])
    return [(a, b_) for a, b_ in zones]


def sector_of(lap_pct: float, sector_starts: list[float]) -> int:
    """1-based sector holding lap_pct, from SplitTimeInfo sector start points (0..1)."""
    starts = sorted(float(s) for s in sector_starts) or [0.0]
    return max(1, int(np.searchsorted(starts, float(lap_pct), side="right")))


def _user_name(name) -> str | None:
    n = str(name or "").strip()
    return None if not n or _DEFAULT_NAME.fullmatch(n) else n


def zone_anchors(tracks_dir, track_slug: str, track_length_m: float, sector_starts: list[float] | None, *,
                 assign: bool = True) -> list[dict]:
    """The track's zone anchors from data/tracks/<slug>.json, sorted by position:
    [{zone_id, pos_m, lap_pct, user_name}]. Empty when there is no map.

    An anchor without a stored "zone_id" gets one (when assign and sector_starts are given) and the file is
    written back with every other key untouched: S<sector>Z<n>, n = one more than the highest number already
    used in that sector. Stored ids are never changed or renumbered, so a corner that is renamed, or a split
    point that moves in a later iRacing build, never orphans stored zones or tips. Anchors still without an id
    (no sector split points known) are left out."""
    path = Path(tracks_dir) / f"{track_slug}.json"
    if not path.exists():
        return []
    saved = json.loads(path.read_text(encoding="utf-8"))
    if assign and sector_starts:
        used: dict[int, int] = {}
        for s in saved:
            m = _ZONE_ID.fullmatch(str(s.get("zone_id") or ""))
            if m:
                used[int(m[1])] = max(used.get(int(m[1]), 0), int(m[2]))
        changed = False
        for s in sorted(saved, key=lambda s: float(s["lap_pct"])):
            if s.get("zone_id"):
                continue
            k = sector_of(float(s["lap_pct"]), sector_starts)
            used[k] = used.get(k, 0) + 1
            s["zone_id"] = f"S{k}Z{used[k]}"
            changed = True
        if changed:
            path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    out = [{"zone_id": str(s["zone_id"]), "pos_m": float(s["lap_pct"]) * float(track_length_m),
            "lap_pct": float(s["lap_pct"]), "user_name": _user_name(s.get("name"))}
           for s in saved if s.get("zone_id")]
    return sorted(out, key=lambda a: a["pos_m"])


def zone_label(zone_id: str, *, user_name: str | None = None, brake_on_m: float | None = None) -> str:
    """Display label of a zone. Never used as a key. A driver-entered corner name wins; otherwise
    'S3 zone 2 (1580 m)' with the brake point (the session's median when given). A zone with no corner (id
    Z<metres>) reads 'Braking on a straight at 1580 m'."""
    if user_name:
        return user_name
    m = _ZONE_ID.fullmatch(str(zone_id))
    if m:
        where = f" ({int(round(brake_on_m))} m)" if brake_on_m is not None and np.isfinite(brake_on_m) else ""
        return f"S{m[1]} zone {m[2]}{where}"
    at = brake_on_m if brake_on_m is not None else float(str(zone_id).lstrip("Z") or 0)
    return f"Braking on a straight at {int(round(at))} m"


def session_labels(anchors: list[dict], zones_by_lap: dict[str, list[dict]],
                   ref_zones: list[dict] | None = None) -> dict[str, str]:
    """{zone_id: label} for one session: the median brake point over its clean laps (the reference's when the
    session has none for that zone)."""
    names = {a["zone_id"]: a["user_name"] for a in anchors}
    ons: dict[str, list[float]] = {}
    for zs in zones_by_lap.values():
        for z in zs:
            ons.setdefault(z["zone_id"], []).append(z["brake_on_m"])
    for z in ref_zones or []:
        ons.setdefault(z["zone_id"], [z["brake_on_m"]])
    return {zid: zone_label(zid, user_name=names.get(zid), brake_on_m=float(np.median(v)))
            for zid, v in ons.items()}


def corner_points(dist_m: np.ndarray, speed_ms: np.ndarray, corners: list[tuple[str, float]],
                  search_m: float = MIN_SPEED_SEARCH_M) -> list[dict]:
    """This lap's own min-speed point for each anchor (corners: (zone_id, metres)): the slowest metre within
    search_m of the anchor position (never past halfway to a neighbouring anchor). Anchors outside the lap are
    left out."""
    dist = np.asarray(dist_m, dtype=float)
    v = np.asarray(speed_ms, dtype=float)
    cs = sorted(corners, key=lambda c: c[1])
    out = []
    for k, (name, pos) in enumerate(cs):
        lo, hi = pos - search_m, pos + search_m
        if k > 0:
            lo = max(lo, (cs[k - 1][1] + pos) / 2)
        if k + 1 < len(cs):
            hi = min(hi, (pos + cs[k + 1][1]) / 2)
        idx = np.flatnonzero((dist >= lo) & (dist <= hi) & np.isfinite(v))
        if not len(idx):
            continue
        i = int(idx[np.argmin(v[idx])])
        out.append({"name": name, "anchor_m": float(pos), "min_speed_m": float(dist[i]),
                    "min_speed_kph": float(v[i] * KPH)})
    return out


def _z_id(on_m: float) -> str:
    return f"Z{int(round(on_m / 10.0) * 10)}"


def assign_zones(zones: list[tuple[float, float]], cpts: list[dict], dist_m: np.ndarray, speed_ms: np.ndarray,
                 window_m: float = CORNER_WINDOW_M) -> list[dict]:
    """Give each zone its corner and phases.

    Zone id = stable id of the first anchor whose min-speed point lies after the zone start and within window_m.
    Zones leading into the same anchor become one zone (first brake on to last brake off). A zone with no
    corner gets Z<brake on rounded to 10 m>, its own slowest metre before the next zone (or window_m) as the
    min-speed point, and is never tip-eligible. Entry = brake off to min-speed point; 0 when still braking at
    the min-speed point."""
    dist = np.asarray(dist_m, dtype=float)
    v = np.asarray(speed_ms, dtype=float)
    cs = sorted(cpts, key=lambda c: c["min_speed_m"])
    out: list[dict] = []
    for k, (on_m, off_m) in enumerate(zones):
        c = next((c for c in cs if on_m < c["min_speed_m"] <= on_m + window_m), None)
        if c is not None and out and out[-1]["zone_id"] == c["name"]:
            out[-1]["brake_off_m"] = max(out[-1]["brake_off_m"], off_m)
            continue
        if c is not None:
            z = {"zone_id": c["name"], "anchor_m": c.get("anchor_m"), "tip_eligible": True,
                 "min_speed_m": c["min_speed_m"], "min_speed_kph": c["min_speed_kph"]}
        else:
            end = on_m + window_m
            if k + 1 < len(zones):
                end = min(end, zones[k + 1][0])
            end = max(end, off_m)
            idx = np.flatnonzero((dist >= on_m) & (dist <= end) & np.isfinite(v))
            i = int(idx[np.argmin(v[idx])]) if len(idx) else int(np.searchsorted(dist, off_m).clip(0, len(dist) - 1))
            z = {"zone_id": _z_id(on_m), "anchor_m": None, "tip_eligible": False,
                 "min_speed_m": float(dist[i]), "min_speed_kph": float(v[i] * KPH)}
        z["brake_on_m"], z["brake_off_m"] = float(on_m), float(off_m)
        out.append(z)
    for z in out:
        z["entry_m"] = max(0.0, z["min_speed_m"] - z["brake_off_m"])
    return out


def grid_lap(d: pd.DataFrame, track_length_m: float, rate_hz: float) -> pd.DataFrame:
    """One lap's samples on the 1 m grid, with t_s (sample time from the rate) carried along so time thresholds
    are read from real sample times."""
    cols = [c for c in d.columns if c in LAP_CHANNELS or c == "LapDist"]
    x = d[cols].copy()
    x["t_s"] = np.arange(len(x), dtype=float) / float(rate_hz)
    g, _info = ds.resample_to_grid(x, track_length_m)
    return g


def lap_zones(grid: pd.DataFrame, corners: list[tuple[str, float]], *, window_m: float = CORNER_WINDOW_M,
              search_m: float = MIN_SPEED_SEARCH_M, **detect_kw) -> list[dict]:
    """Braking zones of one gridded lap (dist_m, Speed in m/s, Brake 0..1, optional t_s)."""
    dist = grid["dist_m"].to_numpy(float)
    speed = grid["Speed"].to_numpy(float)
    t = grid["t_s"].to_numpy(float) if "t_s" in grid else ds.time_on_grid(speed)
    raw = find_brake_zones(dist, grid["Brake"].to_numpy(float), t, **detect_kw)
    cpts = corner_points(dist, speed, corners, search_m)
    return assign_zones(raw, cpts, dist, speed, window_m)


# ---------------------------------------------------------------- loss per phase and reconciliation

def zone_losses(dist_m: np.ndarray, clock_own: np.ndarray, clock_ref: np.ndarray, zones: list[dict]) -> list[dict]:
    """Adds loss_brake_s (brake on to brake off) and loss_entry_s (brake off to min-speed point, 0 when the
    entry is empty) to each zone: own time over the span minus reference time over the same metres, read from
    the two laps' sample clocks (distance.lap_clock). Phase bounds come from the own lap. Positive = own slower."""
    for z in zones:
        z["loss_brake_s"] = ds.phase_time_loss_s(dist_m, clock_own, clock_ref, z["brake_on_m"], z["brake_off_m"])
        z["loss_entry_s"] = (ds.phase_time_loss_s(dist_m, clock_own, clock_ref, z["brake_off_m"], z["min_speed_m"])
                             if z["min_speed_m"] > z["brake_off_m"] else 0.0)
    return zones


def reconcile(dist_m: np.ndarray, clock_own: np.ndarray, clock_ref: np.ndarray, zones: list[dict],
              lap_gap_s: float | None, *, tol_s: float = RECONCILE_TOL_S, label: str = "", log=print) -> dict:
    """Zone losses plus the rest of the lap against the real lap time gap. With both clocks pinned to their real
    lap times (distance.lap_clock) this holds by construction; a warning means a lap time or clock is wrong.
    Logs when they differ by more than tol_s; never raises."""
    total = float(clock_own[-1] - clock_ref[-1]) if len(clock_own) and len(clock_ref) else 0.0
    zsum = float(sum(z.get("loss_brake_s", 0.0) + z.get("loss_entry_s", 0.0) for z in zones))
    res = {"zones_s": zsum, "rest_s": total - zsum, "lap_gap_s": lap_gap_s, "diff_s": None, "ok": True}
    if lap_gap_s is not None:
        res["diff_s"] = total - float(lap_gap_s)
        res["ok"] = abs(res["diff_s"]) <= tol_s
        if not res["ok"]:
            log(f"Braking zones{' ' + label if label else ''}: zones {zsum:+.3f}s plus rest {total - zsum:+.3f}s "
                f"is {res['diff_s']:+.3f}s off the lap time gap {lap_gap_s:+.3f}s")
    return res


# ---------------------------------------------------------------- session entry point

def lap_key(session_id: int, run: int, lap: int) -> str:
    return f"S{session_id}R{run}L{lap}"


def _mode(a) -> int | None:
    if a is None or not len(a):
        return None
    vals, counts = np.unique(np.asarray(a).astype(int), return_counts=True)
    w = int(vals[counts.argmax()])
    return w if w > 0 else None                 # 0 = unknown


def _read_lap(t, a: int, b: int) -> pd.DataFrame:
    """LAP_CHANNELS of rows a..b of an open .ibt (nothing outside those rows is read)."""
    cols = {}
    for name in LAP_CHANNELS:
        c = t.channel(name, a, b)
        if c is not None:
            cols[name] = c
    return pd.DataFrame(cols)


def _read_ref(path: str) -> pd.DataFrame:
    keep = set(LAP_CHANNELS) | {"LapDist", "Lat", "Lon"}
    return pd.read_csv(path, usecols=lambda c: c in keep)


def _ref_wetness(con, ref_row: dict, log=print) -> int | None:
    """TrackWetness of the reference lap when it is one of your .ibt laps (lap id ibt-<tag>-R<run>L<lap>) and
    that file is on disk. None for Garage 61 laps (their CSVs carry no wetness) and on any problem."""
    lap_id = str(ref_row.get("lap_id") or "")
    if not lap_id.startswith("ibt-"):
        return None
    try:
        from . import ibt as ibt_mod
        from . import pipeline
        _, tag, rl = lap_id.split("-", 2)
        run, lap = int(rl[1:].split("L")[0]), int(rl.split("L")[1])
        r = con.execute("SELECT export_file FROM sessions WHERE export_file LIKE ?", (f"% - {tag}.csv",)).fetchone()
        group = pipeline._ibt_group_for(con, r["export_file"]) if r else None
        if not group or run > len(group) or not Path(group[run - 1].path).exists():
            return None
        fl = group[run - 1]
        l = next((x for x in fl.laps if x["lap"] == lap), None)
        if not l:
            return None
        t = ibt_mod.read(fl.path)
        try:
            return _mode(t.channel("TrackWetness", l["start_idx"], l["end_idx"]))
        finally:
            t.close()
    except Exception as e:
        log(f"Braking zones: reference wetness unknown ({type(e).__name__}: {e})")
        return None


def _summary(session_id, ref_lap_id, track_length_m) -> dict:
    return {"session_id": session_id, "ref_lap_id": ref_lap_id, "track_length_m": track_length_m,
            "skip_reason": None, "tips_blocked": None, "clean_count": 0, "laps_needed": MIN_CLEAN_LAPS,
            "clean_laps": [], "rejected": [], "settled_median_s": None, "corner_map": False,
            "anchors": [], "labels": {}, "zones": {}, "ref_zones": [], "reconciliation": {}, "stored_rows": 0}


def session_zones(con, session: dict, ref_row: dict | None, *, tracks_dir, track_length_m: float | None,
                  sector_starts: list[float] | None = None, log=print) -> dict:
    """Clean laps, braking zones and phase losses for one session against one reference lap.

    session: a sessions row (db.session). ref_row: the reference lap row (db.reference_for or db.own_reference:
    lap_id, source_file, lap_time_s). track_length_m: the session's official length (session_meta).
    sector_starts: SplitTimeInfo sector starts (0..1); read from session_meta when None. They give new zone
    anchors their permanent ids (written once into data/tracks/<slug>.json). `labels` in the result maps each
    zone id to its display label.
    Clean laps are read from the session's .ibt by row range; the reference from its lap CSV. brake_zones rows
    are replaced for this session and reference. Returns a summary dict (see _summary); `skip_reason` says why
    nothing was computed, `tips_blocked` why tips must not be made (fewer than MIN_CLEAN_LAPS clean laps).
    Never raises."""
    sid = (session or {}).get("id")
    out = _summary(sid, (ref_row or {}).get("lap_id"), track_length_m)
    try:
        return _session_zones(con, session, ref_row, out, tracks_dir=tracks_dir, track_length_m=track_length_m,
                              sector_starts=sector_starts, log=log)
    except Exception as e:
        log(f"Braking zones skipped for session {sid}: {type(e).__name__}: {e}")
        out["skip_reason"] = f"braking zones failed: {type(e).__name__}: {e}"
        return out


def _session_zones(con, s, ref_row, out, *, tracks_dir, track_length_m, sector_starts, log) -> dict:
    from . import db
    from . import ibt as ibt_mod
    from . import pipeline
    from .loaders import slug
    if not s:
        out["skip_reason"] = "no such session"
        return out
    if not ref_row or not ref_row.get("source_file"):
        out["skip_reason"] = "no reference lap"
        return out
    if not Path(ref_row["source_file"]).exists():
        out["skip_reason"] = "reference lap file is missing"
        return out
    if not (track_length_m and np.isfinite(track_length_m) and track_length_m > 0):
        out["skip_reason"] = "no official track length (session not probed or its .ibt is gone)"
        return out
    L = float(track_length_m)
    sid = s["id"]
    if not sector_starts:
        meta = db.session_meta(con, sid)
        sector_starts = (meta or {}).get("sector_starts")
    if not sector_starts:
        out["skip_reason"] = "no sector split points (session not probed or its .ibt is gone)"
        return out
    group = pipeline._ibt_group_for(con, s.get("export_file") or "")
    if not group:
        out["skip_reason"] = "no .ibt file known for this session"
        return out
    if not any(Path(fl.path).exists() for fl in group):
        out["skip_reason"] = "the session's .ibt file is no longer on disk"
        return out

    # 1. lap list with PlayerTrackSurface and TrackWetness per lap (two small channels, lap rows only)
    laps, rates, missing = [], {}, []
    for run, fl in enumerate(group, start=1):
        if not Path(fl.path).exists():
            missing += [{"key": lap_key(sid, run, l["lap"]), "run": run, "lap": l["lap"],
                         "lap_time_s": l["lap_time_s"], "reason": ".ibt file is no longer on disk"} for l in fl.laps]
            continue
        t = ibt_mod.read(fl.path)
        try:
            rates[run] = int(t.tick_rate) if t.tick_rate else CSV_RATE_HZ
            for l in fl.laps:
                a, b = l["start_idx"], l["end_idx"]
                laps.append(dict(l, key=lap_key(s["id"], run, l["lap"]), run=run, path=fl.path,
                                 surface=t.channel("PlayerTrackSurface", a, b),
                                 wetness=_mode(t.channel("TrackWetness", a, b))))
        finally:
            t.close()

    ref_wet = _ref_wetness(con, ref_row, log)
    picked = clean_laps(laps, ref_wetness=ref_wet)
    clean = picked["clean"]
    out["rejected"] = picked["rejected"] + missing
    out["settled_median_s"] = picked["settled_median_s"]
    out["clean_count"] = len(clean)
    out["clean_laps"] = [l["key"] for l in clean]
    out["laps_needed"] = picked["laps_needed"]
    if picked["laps_needed"]:
        out["tips_blocked"] = (f"{len(clean)} clean lap{'s' if len(clean) != 1 else ''}; "
                               f"{picked['laps_needed']} more needed for braking tips")
    if not clean:
        out["skip_reason"] = "no clean laps"
        return out

    # 2. reference lap on the grid and its zones
    anchors = zone_anchors(tracks_dir, slug(s.get("track") or ""), L, sector_starts)
    corners = [(a["zone_id"], a["pos_m"]) for a in anchors]
    out["anchors"] = anchors
    out["corner_map"] = bool(corners)
    ref_grid = grid_lap(_read_ref(ref_row["source_file"]), L, CSV_RATE_HZ)
    ref_zones = lap_zones(ref_grid, corners)
    out["ref_zones"] = ref_zones
    dist = ref_grid["dist_m"].to_numpy(float)
    ref_time = ref_row.get("lap_time_s")
    clock_ref = ds.lap_clock(ref_grid["t_s"].to_numpy(float), ref_time)

    # 3. each clean lap: zones, losses, reconciliation (one .ibt open per file)
    rows = [_row(z, ref_row["lap_id"], ref_row["lap_id"], None, None, None, True) for z in ref_zones]
    by_path: dict[str, list[dict]] = {}
    for l in clean:
        by_path.setdefault(l["path"], []).append(l)
    for path, ls in by_path.items():
        t = ibt_mod.read(path)
        try:
            frames = {l["key"]: _read_lap(t, l["start_idx"], l["end_idx"]) for l in ls}
        finally:
            t.close()
        for l in ls:
            g = grid_lap(frames[l["key"]], L, rates.get(l["run"], CSV_RATE_HZ))
            zones = lap_zones(g, corners)
            clock_own = ds.lap_clock(g["t_s"].to_numpy(float), l["lap_time_s"])
            zone_losses(dist, clock_own, clock_ref, zones)
            gap = float(l["lap_time_s"]) - float(ref_time) if ref_time else None
            out["reconciliation"][l["key"]] = reconcile(dist, clock_own, clock_ref, zones, gap,
                                                        label=f"lap {l['key']}", log=log)
            out["zones"][l["key"]] = zones
            rows += [_row(z, l["key"], ref_row["lap_id"], s["id"], l["run"], l["lap"], False) for z in zones]

    out["labels"] = session_labels(anchors, out["zones"], ref_zones)
    db.replace_brake_zones(con, s["id"], ref_row["lap_id"], rows)
    out["stored_rows"] = len(rows)
    return out


def _row(z: dict, key: str, ref_lap_id: str, session_id, run, lap, is_ref: bool) -> dict:
    return {"lap_key": key, "ref_lap_id": ref_lap_id, "zone_id": z["zone_id"], "session_id": session_id,
            "run": run, "lap_no": lap, "is_ref": int(is_ref), "anchor_m": z.get("anchor_m"),
            "tip_eligible": int(bool(z["tip_eligible"])), "brake_on_m": z["brake_on_m"],
            "brake_off_m": z["brake_off_m"], "min_speed_m": z["min_speed_m"], "min_speed_kph": z["min_speed_kph"],
            "loss_brake_s": None if is_ref else z.get("loss_brake_s"),
            "loss_entry_s": None if is_ref else z.get("loss_entry_s")}
