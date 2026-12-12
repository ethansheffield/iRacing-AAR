"""Clean laps and braking zones (Phase 0 groundwork for the braking suite).

clean_laps(...)        which laps of a session count for braking analysis, with a reason for every other lap
find_brake_zones(...)  brake on and brake off points on one lap's 1 m grid
zone_anchors(...)      the track's braking zone anchors with their stable ids (see "Zone ids" below)
lap_zones(...)         zones of one lap with their stable zone id and min-speed point
zone_label(...)        what a zone is called on screen (a display label only, never a key)
zone_losses(...)       seconds lost to the reference in the braking and entry phase of each zone, read from the
                       two laps' sample clocks so they add up to the real lap time gap
reconcile(...)         zone losses plus the rest of the lap against the lap time gap (warns, never fails)
lap_metrics(...)       braking metrics 2 to 8 of one lap, per zone (rise time on raw samples, the rest on the grid)
summarise_metrics(...) metrics 1 to 9 per zone over the clean laps against the reference: medians, lap-to-lap SD,
                       deltas, the brief's tip condition per lap, repeat share and skip reasons
session_zones(...)     the whole thing for one session: reads the clean laps from the session's .ibt by row
                       range, the reference lap CSV, stores brake_zones rows and returns a summary (metrics in
                       out["metrics"][zone_id]). Never raises.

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

from . import channels as ch
from . import coach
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

# ---- Braking metrics 1 to 9 (brief 6.2). Every value is a proposed starting value: tune on your own laps ----
# Extra channels read for metrics (own laps from the .ibt by row range, the reference from its CSV, where
# ABSActive is renamed BrakeABSactive). BrakeRaw is read but no metric uses it yet.
METRIC_CHANNELS = ("Brake", "Speed", "LapDistPct", "LongAccel", "SteeringWheelAngle", "YawRate", "BrakeABSactive",
                   "BrakeABSCutPct", "dcABS", "BrakeRaw", "LFbrakeLinePress", "RFbrakeLinePress",
                   "LFspeed", "RFspeed", "LRspeed", "RRspeed")
GRID_CHANNELS = ("Speed", "LapDistPct", "Brake", "LongAccel", "SteeringWheelAngle")   # resampled to the 1 m grid
REPEAT_SHARE = 0.6            # share of clean laps a condition must hold on (metrics 1 and 6)
# 1 brake point
BP_DELTA_M = 5.0              # abs(own minus ref brake point) at least this ...
BP_LOSS_S = 0.05              # ... and braking plus entry loss at least this
# 2 rise time (raw samples at the header tick rate)
RISE_LO, RISE_HI = 0.10, 0.90 # rise = time from this share of the zone's own peak Brake to that one
RISE_LOOKBACK_S = 0.5         # the 10% point is searched this far before brake on
RISE_DELTA_S = 0.10           # own minus ref rise time above this ...
RISE_LOSS_S = 0.05            # ... with braking loss at least this
# 3 peak and plateau
PLATEAU_FRAC = 0.90           # plateau = metres with Brake at or above this share of the lap's own peak
UNDERBRAKE_PEAK_FRAC = 0.85   # underbraking: peak under this share of ref peak ...
UNDERBRAKE_DECEL_MS2 = 0.5    # ... and mean decel at least this much lower (m/s^2)
OVERBRAKE_PEAK_DIFF = 0.10    # overbraking (coach.py rule): peak over ref by this (Brake 0..1) ...
OVERBRAKE_PEAK_FRAC_BAR = 0.10  # ... or by this share of ref peak when compared in bar ...
OVERBRAKE_MIN_SPEED_KPH = 5.0   # ... and minimum speed lower than ref by more than this
# 4 ABS (ABS cars only: BrakeABSactive ever on, or a dcABS channel)
ABS_SHARE_TIP = 0.5           # share of the braking phase with ABS active at or above this, and decel no better than ref
# 5 lock-up (wheel speeds: coach.lockup_starts; the proxy only without wheel speeds and without ABS)
LOCKUP_MIN_LAPS = 2           # seen on this many clean laps at the same zone
PROXY_PEAK_FRAC = 0.90        # proxy: Brake held within 10% of the zone peak ...
PROXY_DECEL_DROP = 0.15       # ... while decel falls this share ...
PROXY_WINDOW_S = 0.15         # ... inside this time ...
PROXY_YAW_RISE = 0.15         # ... and abs(YawRate) rises this much (rad/s) ...
PROXY_YAW_MEDIAN_S = 0.5      # ... over its median of the previous this many seconds
# 6 release shape
RELEASE_FROM_FRAC = 0.90      # release = metres from the last metre at this share of peak to brake off
CLIFF_DROP_FRAC = 0.5         # cliff: Brake falls more than this share of peak ...
CLIFF_TIME_S = 0.1            # ... in under this time ...
CLIFF_TURN_IN_M = 15.0        # ... within this distance of turn-in
TURN_IN_FRAC = 0.20           # turn-in = first metre after brake on where abs steering passes this share of corner peak
TURN_PEAK_AFTER_M = 50.0      # corner peak steering is searched from brake on to this far past the min-speed point
RELEASE_SHORT_FRAC = 0.5      # tip when release distance is under this share of ref
# 7 trail overlap and brake-off point
TRAIL_STEER_FRAC = 0.10       # overlap = metres with Brake over BRAKE_ON and abs steering over this share of corner peak
TRAIL_OVERLAP_FRAC = 0.40     # tip: overlap under this share of ref with entry loss at least TRAIL_LOSS_S ...
TRAIL_LOSS_S = 0.05
BRAKE_OFF_EARLY_M = 15.0      # ... or brake off more than this many metres earlier (relative to min speed) than ref
# 8 decel efficiency (evidence only)
DECEL_BAND_KPH = 20.0         # speed band width
DECEL_BAND_MIN_M = 5.0        # a band counts when both laps spend at least this many metres in it
DECEL_LESS_FRAC = 0.08        # 8% or more less decel than ref
DECEL_SMOOTH_M = 5            # centred window (metres) for speed when LongAccel is derived as v dv/ds
# 9 brake point scatter
SCATTER_SD_M = 8.0
SCATTER_MIN_LAPS = 5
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
             "Pit out": int(bool(l.get("pit_out"))), "Start lap": int(bool(l.get("start_lap")))}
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


def zone_label(zone_id: str, *, user_name: str | None = None, brake_on_m: float | None = None,
               corner_m: float | None = None) -> str:
    """Display label of a zone. Never used as a key. A driver-entered corner name wins; otherwise
    'S5 zone 1 (corner at 3896 m)' with the corner's position from the track map (the anchor, so it never changes
    from session to session; brake point distances appear only in tip text and the target chip). A zone with no
    corner (id Z<metres>) reads 'Braking on a straight at 1580 m' (its brake point, the only position it has)."""
    if user_name:
        return user_name
    m = _ZONE_ID.fullmatch(str(zone_id))
    if m:
        where = f" (corner at {int(round(corner_m))} m)" if corner_m is not None and np.isfinite(corner_m) else ""
        return f"S{m[1]} zone {m[2]}{where}"
    at = brake_on_m if brake_on_m is not None else float(str(zone_id).lstrip("Z") or 0)
    return f"Braking on a straight at {int(round(at))} m"


def session_labels(anchors: list[dict], zones_by_lap: dict[str, list[dict]],
                   ref_zones: list[dict] | None = None) -> dict[str, str]:
    """{zone_id: label} for one session: corner zones by their track map position (anchor pos_m), straight-line
    zones by the median brake point over its clean laps (the reference's when the session has none)."""
    names = {a["zone_id"]: a["user_name"] for a in anchors}
    corner_at = {a["zone_id"]: a.get("pos_m") for a in anchors}
    ons: dict[str, list[float]] = {}
    for zs in zones_by_lap.values():
        for z in zs:
            ons.setdefault(z["zone_id"], []).append(z["brake_on_m"])
    for z in ref_zones or []:
        ons.setdefault(z["zone_id"], [z["brake_on_m"]])
    return {zid: zone_label(zid, user_name=names.get(zid), brake_on_m=float(np.median(v)),
                            corner_m=corner_at.get(zid)) for zid, v in ons.items()}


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


def grid_lap(d: pd.DataFrame, track_length_m: float, rate_hz: float,
             channels: tuple[str, ...] = LAP_CHANNELS) -> pd.DataFrame:
    """One lap's samples on the 1 m grid, with t_s (sample time from the rate) carried along so time thresholds
    are read from real sample times. Only `channels` (and a LapDist column) are resampled."""
    cols = [c for c in d.columns if c in channels or c == "LapDist"]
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
    raw, joined = join_across_line(raw, float(dist[0]), float(dist[-1]), detect_kw.get("merge_m", MERGE_GAP_M))
    if joined:
        # the joined zone runs past the last metre: corners and speeds near the start of the lap are read again
        # one lap length on, so it takes the stable id of the corner just after the line
        lap_m = float(dist[-1] - dist[0])
        cpts = cpts + [dict(c, min_speed_m=c["min_speed_m"] + lap_m) for c in cpts
                       if c["min_speed_m"] - dist[0] <= window_m]
        head = dist <= dist[0] + window_m
        dist = np.concatenate([dist, dist[head][1:] + lap_m])
        speed = np.concatenate([speed, speed[head][1:]])
    return assign_zones(raw, cpts, dist, speed, window_m)


def join_across_line(zones: list[tuple[float, float]], start_m: float, end_m: float,
                     merge_m: float = MERGE_GAP_M) -> tuple[list[tuple[float, float]], bool]:
    """A zone braking over the start/finish line shows on one lap as a zone ending at the last metre and one
    starting at the first. When the gap across the line is under merge_m (the same rule as any two zones), they
    become one zone from the end-of-lap brake on to the start-of-lap brake off read one lap length on, so its
    brake_off_m is past end_m. Returns (zones sorted by brake on, joined)."""
    zs = list(zones)
    if len(zs) < 2:
        return zs, False
    (a0, b0), (a1, b1) = zs[0], zs[-1]
    if (end_m - b1) + (a0 - start_m) >= merge_m:
        return zs, False
    return zs[1:-1] + [(a1, b0 + (end_m - start_m))], True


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


# ---------------------------------------------------------------- braking metrics 1 to 9
# lap_metrics() adds one lap's values to each of its zones; summarise_metrics() turns the clean laps and the
# reference into the per-zone summary. Each metric declares the channels it REQUIRES (skipped, with the missing
# names as the reason, when absent) and PREFERS (used when present). Checks run per side with channels.check, so
# a reason is "own: ..." or "ref: ...". Comparisons are relative to each lap's own peak (rise, plateau, release
# and cliff use Brake 0..1 against that lap's own peak), except the peak itself: it is compared in bar when both
# laps have front line pressure, in Brake 0..1 when the reference is your own lap (same rig), and not at all
# otherwise.

METRICS = {
    "brake_point": {"kind": "FIX", "unit": "m", "requires": ("Brake", "Speed"), "prefers": ()},
    "rise_time": {"kind": "FIX", "unit": "s", "requires": ("Brake",), "prefers": ()},
    "peak": {"kind": "FIX", "unit": None, "requires": ("Brake",),
             "prefers": ("LFbrakeLinePress", "RFbrakeLinePress", "LongAccel")},
    "plateau": {"kind": "FIX", "unit": "m", "requires": ("Brake",), "prefers": ()},
    "abs": {"kind": "FIX", "unit": "share", "requires": ("BrakeABSactive",), "prefers": ("BrakeABSCutPct", "dcABS")},
    "lockup": {"kind": "STOP", "unit": "laps", "requires": ("Brake", "Speed"),
               "prefers": ("LFspeed", "RFspeed", "LongAccel", "YawRate")},
    "release": {"kind": "STOP", "unit": "m", "requires": ("Brake",), "prefers": ("SteeringWheelAngle",)},
    "trail": {"kind": "FIX", "unit": "m", "requires": ("Brake", "SteeringWheelAngle"), "prefers": ()},
    "decel": {"kind": "Evidence", "unit": "m/s^2", "requires": ("Speed",), "prefers": ("LongAccel",)},
    "scatter": {"kind": "STOP", "unit": "m", "requires": ("Brake",), "prefers": ()},
}
LOCKUP_WHEEL_REQUIRES = ("Brake", "Speed", "LFspeed", "RFspeed")
LOCKUP_PROXY_REQUIRES = ("Brake", "LongAccel", "YawRate")
CLIFF_REQUIRES = ("Brake", "SteeringWheelAngle")
LINE_PRESS = ("LFbrakeLinePress", "RFbrakeLinePress")
ABS_CUT_REASON = "BrakeABSCutPct not recorded"
NO_ABS_REASON = "car has no ABS (BrakeABSactive never on and no dcABS channel)"
ABS_NO_WHEELS_REASON = "no wheel speeds, and the lock-up proxy only runs on cars without ABS"
NO_REF_ZONE_REASON = "ref: the reference lap has no braking zone with this id"
PEAK_RIG_REASON = ("peak not compared: the reference is not your own lap and the two laps do not both have front "
                   "line pressure")


def _missing(requires, have) -> str | None:
    ok, missing = ch.check(requires, have)
    return None if ok else "missing " + ", ".join(missing)


def _col(raw: pd.DataFrame, name: str) -> np.ndarray | None:
    for n in (name, *ch.ALIASES.get(name, ())):
        if n in raw:
            return np.nan_to_num(raw[n].to_numpy(dtype=float))
    return None


def is_abs_car(have, abs_active=None) -> bool:
    """ABS car: a dcABS channel, or BrakeABSactive on at least once."""
    if ch.has("dcABS", have):
        return True
    if abs_active is None:
        return False
    a = np.nan_to_num(np.asarray(abs_active, dtype=float))
    return bool(a.size and a.max() > 0)


def raw_dist_m(raw: pd.DataFrame, track_length_m: float) -> np.ndarray:
    """Metres along the lap for every raw sample, on the grid's axis (unwrapped, never decreasing)."""
    d, _src, _conf = ds.lap_distance_m(raw, track_length_m)
    d = ds.unwrap_distance(d, float(track_length_m))
    return np.maximum.accumulate(np.where(np.isfinite(d), d, -np.inf))


def derived_long_accel(speed_ms: np.ndarray, step_m: float = ds.GRID_STEP_M,
                       window_m: float = DECEL_SMOOTH_M) -> np.ndarray:
    """a = v dv/ds (m/s^2, negative when slowing) from speed smoothed over a centred window (brief 6.1)."""
    v = pd.Series(np.asarray(speed_ms, dtype=float)).rolling(max(1, int(round(window_m / step_m))), center=True,
                                                             min_periods=1).mean().to_numpy()
    if len(v) < 2:
        return np.zeros(len(v))
    return v * np.gradient(v, step_m)


def rise_time_s(brake: np.ndarray, i_on: int, i_off: int, rate_hz: float, *, lo: float = RISE_LO,
                hi: float = RISE_HI, lookback_s: float = RISE_LOOKBACK_S) -> float | None:
    """Seconds from lo to hi of the zone's own peak Brake, on raw samples (rows i_on..i_off are the zone), with
    the crossings interpolated between samples. The lo crossing is the last one before the first hi crossing and
    is searched up to lookback_s before brake on. None when there is no clean rise."""
    b = np.clip(np.nan_to_num(np.asarray(brake, dtype=float)), 0.0, 1.0)
    i_off = min(int(i_off), len(b) - 1)
    i_on = int(i_on)
    if i_off <= i_on or i_on < 1:
        return None
    peak = float(b[i_on:i_off + 1].max())
    if peak <= 0:
        return None
    a_lo, a_hi = lo * peak, hi * peak
    k90 = i_on + int(np.flatnonzero(b[i_on:i_off + 1] >= a_hi)[0])
    if b[k90 - 1] >= a_hi:
        return None
    start = max(0, i_on - int(round(lookback_s * rate_hz)))
    below = np.flatnonzero(b[start:k90] < a_lo)
    if not below.size:
        return None
    k10 = start + int(below[-1])

    def cross(k: int, thr: float) -> float:
        step = b[k + 1] - b[k]
        return k + ((thr - b[k]) / step if step > 0 else 0.0)

    return float((cross(k90 - 1, a_hi) - cross(k10, a_lo)) / float(rate_hz))


def has_cliff(brake: np.ndarray, raw_m: np.ndarray, i_on: int, i_off: int, rate_hz: float, turn_in_m: float,
              peak: float) -> bool:
    """Brake falls more than CLIFF_DROP_FRAC of the lap's own peak in under CLIFF_TIME_S, starting at a raw
    sample within CLIFF_TURN_IN_M of turn-in (inside the zone)."""
    b = np.clip(np.nan_to_num(np.asarray(brake, dtype=float)), 0.0, 1.0)
    k = max(1, int(np.ceil(CLIFF_TIME_S * rate_hz - 1e-9)) - 1)      # later samples strictly under CLIFF_TIME_S
    n = len(b)
    near = np.flatnonzero(np.abs(np.asarray(raw_m, dtype=float)[i_on:i_off + 1] - turn_in_m) <= CLIFF_TURN_IN_M)
    for i in near + i_on:
        nxt = b[i + 1:min(i + k + 1, n)]
        if nxt.size and b[i] - nxt.min() > CLIFF_DROP_FRAC * peak:
            return True
    return False


def proxy_lockup(brake: np.ndarray, long_accel: np.ndarray, yaw_rate: np.ndarray, i_on: int, i_off: int,
                 rate_hz: float) -> bool:
    """Brief 6.2 lock-up proxy on raw samples (only for cars without ABS and without wheel speeds): Brake held
    within 10% of the zone peak while decel falls PROXY_DECEL_DROP or more inside PROXY_WINDOW_S, with abs(YawRate)
    rising PROXY_YAW_RISE over its median of the previous PROXY_YAW_MEDIAN_S."""
    b = np.clip(np.nan_to_num(np.asarray(brake, dtype=float)), 0.0, 1.0)
    dec = -np.nan_to_num(np.asarray(long_accel, dtype=float))
    ay = np.abs(np.nan_to_num(np.asarray(yaw_rate, dtype=float)))
    n = len(b)
    i_off = min(int(i_off), n - 1)
    if i_off <= i_on:
        return False
    hold = PROXY_PEAK_FRAC * float(b[i_on:i_off + 1].max())
    w = max(1, int(round(PROXY_WINDOW_S * rate_hz)))
    m = max(1, int(round(PROXY_YAW_MEDIAN_S * rate_hz)))
    for i in np.flatnonzero(b[i_on:i_off + 1] >= hold) + i_on:
        j = min(i + w, n - 1)
        if j <= i or dec[i] <= 0 or b[i:j + 1].min() < hold:
            continue
        if dec[i + 1:j + 1].min() > (1 - PROXY_DECEL_DROP) * dec[i]:
            continue
        base = float(np.median(ay[max(0, i - m):i])) if i > 0 else float(ay[i])
        if ay[i + 1:j + 1].max() - base >= PROXY_YAW_RISE:
            return True
    return False


def lap_metrics(grid: pd.DataFrame, raw: pd.DataFrame, raw_m: np.ndarray, rate_hz: float, zones: list[dict], *,
                have, abs_car: bool, peak_unit: str = "brake") -> list[dict]:
    """Adds one lap's metric values to each of its zones (in place) and returns them.

    grid: the lap on the 1 m grid (grid_lap with GRID_CHANNELS). raw: the lap's raw samples (METRIC_CHANNELS
    present on that lap), raw_m: their metres (raw_dist_m), rate_hz: the header tick rate (CSV_RATE_HZ for CSVs).
    have: the lap's channel names. abs_car: the car shows ABS (is_abs_car). peak_unit: 'bar' when both laps of
    the comparison have front line pressure, else 'brake'.
    Adds rise_s, peak, peak_unit, plateau_m, release_m, cliff, turn_in_m, overlap_m, brake_off_to_min_m,
    abs_share, abs_cut_mean, decel_mean, decel_bands, decel_source, lockup_flag, lockup_method and skips
    ({metric: reason} for every value left None). A zone over the start/finish line (brake off or min speed past
    the last metre, see join_across_line) reads on into the start of the same lap."""
    have = set(have)
    grid, raw, raw_m = _extend_past_line(grid, raw, raw_m, zones)
    dist = grid["dist_m"].to_numpy(float)
    step = float(dist[1] - dist[0]) if len(dist) > 1 else ds.GRID_STEP_M
    gb = np.clip(np.nan_to_num(grid["Brake"].to_numpy(float)), 0.0, 1.0)
    gv = grid["Speed"].to_numpy(float)
    steer = np.abs(np.nan_to_num(grid["SteeringWheelAngle"].to_numpy(float))) \
        if "SteeringWheelAngle" in grid and ch.has("SteeringWheelAngle", have) else None
    if "LongAccel" in grid and ch.has("LongAccel", have):
        acc, acc_src = np.nan_to_num(grid["LongAccel"].to_numpy(float)), "LongAccel"
    else:
        acc, acc_src = derived_long_accel(gv, step), "derived from speed"
    rb = np.clip(np.nan_to_num(raw["Brake"].to_numpy(float)), 0.0, 1.0) if "Brake" in raw else np.zeros(len(raw))
    rate = float(rate_hz)
    raw_m = np.asarray(raw_m, dtype=float)
    for z in zones:
        sk: dict[str, str] = {}
        on, off, vmin_m = float(z["brake_on_m"]), float(z["brake_off_m"]), float(z["min_speed_m"])
        z.update(rise_s=None, peak=None, peak_unit=None, plateau_m=None, release_m=None, cliff=None, turn_in_m=None,
                 overlap_m=None, brake_off_to_min_m=vmin_m - off, abs_share=None, abs_cut_mean=None,
                 decel_mean=None, decel_bands={}, decel_source=None, lockup_flag=None, lockup_method=None, skips=sk)
        g = (dist >= on) & (dist <= off)
        ri = np.flatnonzero((raw_m >= on) & (raw_m <= off))
        if not g.any() or not ri.size:
            for k in ("rise_time", "peak", "plateau", "abs", "lockup", "release", "cliff", "trail", "decel"):
                sk[k] = "no samples inside this zone"
            continue
        i_on, i_off = int(ri[0]), int(ri[-1])
        # 2 rise time
        z["rise_s"] = rise_time_s(rb, i_on, i_off, rate)
        if z["rise_s"] is None:
            sk["rise_time"] = "no clean 10% to 90% rise in this zone"
        # 3 peak (Brake 0..1, or front line pressure in bar) and plateau
        if peak_unit == "bar" and all(ch.has(c, have) for c in LINE_PRESS):
            press = (_col(raw, LINE_PRESS[0]) + _col(raw, LINE_PRESS[1])) / 2.0
            z["peak"], z["peak_unit"] = float(press[ri].max()), "bar"
        else:
            z["peak"], z["peak_unit"] = float(rb[ri].max()), "brake"
        gpk = float(gb[g].max())
        if gpk > 0:
            z["plateau_m"] = float(np.count_nonzero(gb[g] >= PLATEAU_FRAC * gpk) * step)
            # 6 release distance: last metre at RELEASE_FROM_FRAC of peak to brake off
            z["release_m"] = float(off - dist[g][gb[g] >= RELEASE_FROM_FRAC * gpk][-1])
        else:
            sk["plateau"] = sk["release"] = "no brake pressure in this zone"
        # turn-in and corner peak steering (6 and 7)
        why = _missing(METRICS["trail"]["requires"], have)
        if why is None and steer is None:
            why = "missing SteeringWheelAngle"
        speak = 0.0
        if why is None:
            w = (dist >= on) & (dist <= vmin_m + TURN_PEAK_AFTER_M)
            speak = float(steer[w].max()) if w.any() else 0.0
            if speak > 0:
                after = (dist >= on) & (steer >= TURN_IN_FRAC * speak)
                z["turn_in_m"] = float(dist[np.argmax(after)])
                # 7 trail overlap
                z["overlap_m"] = float(np.count_nonzero(g & (gb > BRAKE_ON) & (steer > TRAIL_STEER_FRAC * speak))
                                       * step)
            else:
                why = "no steering in this zone"
        if why:
            sk["trail"] = why
        # 6 cliff
        why = _missing(CLIFF_REQUIRES, have)
        if why:
            sk["cliff"] = why
        elif z["turn_in_m"] is None:
            sk["cliff"] = "no turn-in found (no steering in this zone)"
        else:
            z["cliff"] = int(has_cliff(rb, raw_m, i_on, i_off, rate, z["turn_in_m"], float(rb[ri].max())))
        # 4 ABS share of the braking phase (raw samples, so a share of time); mean cut only when recorded
        if not abs_car:
            sk["abs"] = NO_ABS_REASON
        else:
            why = _missing(METRICS["abs"]["requires"], have)
            if why:
                sk["abs"] = why
            else:
                z["abs_share"] = float(np.mean(_col(raw, "BrakeABSactive")[ri] > 0))
            if ch.has("BrakeABSCutPct", have):
                z["abs_cut_mean"] = float(np.mean(_col(raw, "BrakeABSCutPct")[ri]))
            else:
                sk["abs_cut"] = ABS_CUT_REASON
        # 8 decel, overall and per speed band
        dec = -acc[g]
        z["decel_mean"], z["decel_source"] = float(np.mean(dec)), acc_src
        band = np.floor(gv[g] * KPH / DECEL_BAND_KPH) * DECEL_BAND_KPH
        for b_ in np.unique(band[np.isfinite(band)]):
            m = band == b_
            z["decel_bands"][str(int(b_))] = {"decel": float(np.mean(dec[m])), "m": float(m.sum() * step)}
        # 5 lock-up: wheel speeds wherever they exist, the proxy only without wheel speeds and without ABS
        if _missing(LOCKUP_WHEEL_REQUIRES, have) is None:
            sl = slice(i_on, i_off + 1)
            min_len = max(1, int(round(coach.MIN_EVENT_SAMPLES * rate / 60.0)))    # coach: 0.1 s at 60 Hz
            starts = coach.lockup_starts(_col(raw, "Speed")[sl], _col(raw, "LFspeed")[sl], _col(raw, "RFspeed")[sl],
                                         rb[sl], min_len)
            z["lockup_flag"], z["lockup_method"] = int(bool(starts)), "wheel_speed"
        elif abs_car:
            sk["lockup"] = ABS_NO_WHEELS_REASON
        else:
            why = _missing(LOCKUP_PROXY_REQUIRES, have)
            if why:
                sk["lockup"] = f"no wheel speeds and the proxy is {why}"
            else:
                z["lockup_flag"] = int(proxy_lockup(rb, _col(raw, "LongAccel"), _col(raw, "YawRate"), i_on, i_off,
                                                    rate))
                z["lockup_method"] = "proxy"
    return zones


def _extend_past_line(grid: pd.DataFrame, raw: pd.DataFrame, raw_m: np.ndarray, zones: list[dict]):
    """(grid, raw, raw_m) with the start of the lap appended one lap length on, far enough for every zone that
    runs past the last metre (plus TURN_PEAK_AFTER_M for the corner peak steering). Unchanged when none does."""
    dist = grid["dist_m"].to_numpy(float)
    raw_m = np.asarray(raw_m, dtype=float)
    if len(dist) < 2:
        return grid, raw, raw_m
    reach = max((max(float(z["brake_off_m"]), float(z["min_speed_m"])) for z in zones), default=0.0)
    if reach <= dist[-1]:
        return grid, raw, raw_m
    lap_m = float(dist[-1] - dist[0])
    upto = reach + TURN_PEAK_AFTER_M - lap_m
    head = grid[(grid["dist_m"] > dist[0]) & (grid["dist_m"] <= upto)]
    grid = pd.concat([grid, head.assign(dist_m=head["dist_m"] + lap_m)], ignore_index=True)
    rh = (raw_m > dist[0]) & (raw_m <= upto)
    raw = pd.concat([raw, raw[rh]], ignore_index=True)
    return grid, raw, np.concatenate([raw_m, raw_m[rh] + lap_m])


def decel_ratio(own_bands: dict, ref_bands: dict, min_m: float = DECEL_BAND_MIN_M) -> float | None:
    """Own decel over ref decel, band by band, weighted by own metres. Only bands where both laps spend at least
    min_m metres and the reference decelerates. None when no band is shared."""
    num = den = 0.0
    for b, o in (own_bands or {}).items():
        r = (ref_bands or {}).get(b)
        if not r or o["m"] < min_m or r["m"] < min_m or not r["decel"] > 0 or not np.isfinite(o["decel"]):
            continue
        num += o["m"] * o["decel"] / r["decel"]
        den += o["m"]
    return num / den if den else None


def _fin(x) -> bool:
    return x is not None and bool(np.isfinite(x))


def _med(vals) -> float | None:
    v = [float(x) for x in vals if _fin(x)]
    return float(np.median(v)) if v else None


def _sd(vals) -> float | None:
    v = [float(x) for x in vals if _fin(x)]
    return float(np.std(v, ddof=1)) if len(v) >= 2 else None


def _share(per_lap: dict) -> float | None:
    v = [bool(x) for x in per_lap.values() if x is not None]
    return sum(v) / len(v) if v else None


def _skip_list(keys, own: dict, ref: dict | None, needs_ref: bool) -> list[str]:
    out = []
    for key in keys:
        counts: dict[str, int] = {}
        for z in own.values():
            r = (z.get("skips") or {}).get(key)
            if r:
                counts[r] = counts.get(r, 0) + 1
        out += [f"own: {r} ({n} of {len(own)} laps)" for r, n in counts.items()]
        if needs_ref and ref and (ref.get("skips") or {}).get(key):
            out.append(f"ref: {ref['skips'][key]}")
    if needs_ref and ref is None:
        out.append(NO_REF_ZONE_REASON)
    return out


def _entry(name: str, own: dict, ref: dict | None, field: str | None, skip_keys=None, needs_ref: bool = True) -> dict:
    spec = METRICS[name]
    vals = [z.get(field) for z in own.values()] if field else []
    e = {"kind": spec["kind"], "unit": spec["unit"], "own_median": _med(vals), "own_sd": _sd(vals),
         "ref": (ref or {}).get(field) if field and needs_ref else None, "delta": None, "per_lap": {},
         "repeat_share": None, "holds": False, "skip": _skip_list(skip_keys or [name], own, ref, needs_ref)}
    if _fin(e["own_median"]) and _fin(e["ref"]):
        e["delta"] = e["own_median"] - e["ref"]
    return e


def _cond(*parts) -> bool | None:
    """All parts true; None when any part could not be evaluated."""
    if any(p is None for p in parts):
        return None
    return all(bool(p) for p in parts)


def _either(a, b) -> bool | None:
    if a is True or b is True:
        return True
    return None if a is None and b is None else False


def zone_summary(zone_id: str, own: dict[str, dict], ref: dict | None, *, peak_comparable: bool = True) -> dict:
    """Metrics 1 to 9 for one zone. own: {lap_key: zone dict with lap_metrics values and losses} over the clean
    laps that have this zone; ref: the reference lap's zone with the same id (None when it has none).

    Per metric: own_median, own_sd (lap to lap), ref, delta (own median minus ref), per_lap {lap_key: True,
    False or None (not evaluable)} for the brief's tip condition, repeat_share (share of evaluable laps where it
    holds), holds (the condition on the medians, plus the repeat share or lap count where the brief's condition
    names one), skip (reasons, 'own: ...' or 'ref: ...'), kind and unit."""
    keys = list(own)
    loss_b = {k: own[k].get("loss_brake_s") for k in keys}
    loss_e = {k: own[k].get("loss_entry_s") for k in keys}
    loss_be = {k: (loss_b[k] or 0.0) + (loss_e[k] or 0.0) if _fin(loss_b[k]) else None for k in keys}
    out = {"zone_id": zone_id, "tip_eligible": any(bool(z.get("tip_eligible")) for z in own.values()),
           "laps": len(keys), "ref_present": ref is not None}

    # 1 brake point delta
    e = _entry("brake_point", own, ref, "brake_on_m")
    sd = e["own_sd"] or 0.0
    e["loss_s"] = _med(loss_be.values())
    if e["delta"] is not None:
        sign = np.sign(e["delta"])
        for k in keys:
            d = own[k]["brake_on_m"] - ref["brake_on_m"]
            lb = loss_be[k]
            e["per_lap"][k] = _cond(abs(d) >= BP_DELTA_M, abs(d) > sd, None if lb is None else lb >= BP_LOSS_S,
                                    np.sign(d) == sign)
        e["repeat_share"] = _share(e["per_lap"])
        e["holds"] = bool(abs(e["delta"]) >= BP_DELTA_M and abs(e["delta"]) > sd and _fin(e["loss_s"])
                          and e["loss_s"] >= BP_LOSS_S and (e["repeat_share"] or 0) >= REPEAT_SHARE)
    out["brake_point"] = e

    # 2 rise time
    e = _entry("rise_time", own, ref, "rise_s")
    e["loss_s"] = _med(loss_b.values())
    if _fin(e["ref"]):
        for k in keys:
            r, lb = own[k].get("rise_s"), loss_b[k]
            e["per_lap"][k] = _cond(None if not _fin(r) else r - e["ref"] > RISE_DELTA_S,
                                    None if not _fin(lb) else lb >= RISE_LOSS_S)
        e["repeat_share"] = _share(e["per_lap"])
        e["holds"] = bool(e["delta"] is not None and e["delta"] > RISE_DELTA_S and _fin(e["loss_s"])
                          and e["loss_s"] >= RISE_LOSS_S)
    out["rise_time"] = e

    # 3 peak (underbraking and overbraking) and plateau
    e = _entry("peak", own, ref, "peak")
    e["unit"] = next((z.get("peak_unit") for z in own.values() if z.get("peak_unit")), None)
    under = {"per_lap": {}, "repeat_share": None, "holds": False}
    over = {"per_lap": {}, "repeat_share": None, "holds": False}
    if not peak_comparable or (ref and ref.get("peak_unit") != e["unit"]):
        e["ref"] = e["delta"] = None
        e["skip"].append(PEAK_RIG_REASON)
    elif _fin(e["ref"]) and e["ref"] > 0:
        rp, rd, rv = e["ref"], ref.get("decel_mean"), ref.get("min_speed_kph")
        over_by = (lambda p: p - rp > OVERBRAKE_PEAK_DIFF) if e["unit"] == "brake" \
            else (lambda p: p - rp > OVERBRAKE_PEAK_FRAC_BAR * rp)
        for k in keys:
            z = own[k]
            p, d, v = z.get("peak"), z.get("decel_mean"), z.get("min_speed_kph")
            under["per_lap"][k] = _cond(None if not _fin(p) else p < UNDERBRAKE_PEAK_FRAC * rp,
                                        None if not (_fin(d) and _fin(rd)) else d <= rd - UNDERBRAKE_DECEL_MS2)
            over["per_lap"][k] = _cond(None if not _fin(p) else over_by(p),
                                       None if not (_fin(v) and _fin(rv)) else rv - v > OVERBRAKE_MIN_SPEED_KPH)
        md, mv, mp = _med(z.get("decel_mean") for z in own.values()), \
            _med(z.get("min_speed_kph") for z in own.values()), e["own_median"]
        under["holds"] = bool(_cond(_fin(mp) and mp < UNDERBRAKE_PEAK_FRAC * rp,
                                    _fin(md) and _fin(rd) and md <= rd - UNDERBRAKE_DECEL_MS2))
        over["holds"] = bool(_cond(_fin(mp) and over_by(mp), _fin(mv) and _fin(rv) and rv - mv > OVERBRAKE_MIN_SPEED_KPH))
        under["repeat_share"], over["repeat_share"] = _share(under["per_lap"]), _share(over["per_lap"])
    e["underbraking"], e["overbraking"] = under, over
    e["holds"] = under["holds"] or over["holds"]
    out["peak"] = e
    out["plateau"] = _entry("plateau", own, ref, "plateau_m")

    # 8 decel efficiency (needed by 4): band by band against the reference
    e = _entry("decel", own, ref, "decel_mean")
    e["source"] = sorted({z["decel_source"] for z in own.values() if z.get("decel_source")})
    ratios = {k: decel_ratio(own[k].get("decel_bands"), (ref or {}).get("decel_bands")) for k in keys}
    if ref is not None:
        e["ratio"] = _med(ratios.values())
        bands = {}
        for b in sorted({b for z in own.values() for b in (z.get("decel_bands") or {})}, key=float):
            ov = _med(z["decel_bands"][b]["decel"] for z in own.values()
                      if b in (z.get("decel_bands") or {}) and z["decel_bands"][b]["m"] >= DECEL_BAND_MIN_M)
            r = (ref.get("decel_bands") or {}).get(b)
            rv = r["decel"] if r and r["m"] >= DECEL_BAND_MIN_M else None
            ratio = ov / rv if _fin(ov) and _fin(rv) and rv > 0 else None
            bands[b] = {"own": ov, "ref": rv, "ratio": ratio,
                        "less": None if ratio is None else ratio <= 1 - DECEL_LESS_FRAC}
        e["bands"] = bands
        e["per_lap"] = {k: None if r is None else r <= 1 - DECEL_LESS_FRAC for k, r in ratios.items()}
        e["repeat_share"] = _share(e["per_lap"])
        e["holds"] = bool(_fin(e["ratio"]) and e["ratio"] <= 1 - DECEL_LESS_FRAC)
    else:
        e["ratio"], e["bands"] = None, {}
    out["decel"] = e

    # 4 ABS share of the braking phase (mean cut stays NULL unless BrakeABSCutPct is recorded)
    e = _entry("abs", own, ref, "abs_share", skip_keys=["abs"])
    e["cut_mean"] = _med(z.get("abs_cut_mean") for z in own.values())
    e["cut_skip"] = None if e["cut_mean"] is not None else ABS_CUT_REASON
    if e["own_median"] is not None:
        for k in keys:
            s = own[k].get("abs_share")
            e["per_lap"][k] = _cond(None if not _fin(s) else s >= ABS_SHARE_TIP,
                                    None if ratios[k] is None else ratios[k] <= 1.0)
        e["repeat_share"] = _share(e["per_lap"])
        e["holds"] = bool(e["own_median"] >= ABS_SHARE_TIP and _fin(out["decel"]["ratio"])
                          and out["decel"]["ratio"] <= 1.0)
    out["abs"] = e

    # 5 lock-up (seen on LOCKUP_MIN_LAPS or more clean laps)
    e = _entry("lockup", own, ref, None, needs_ref=False)
    e["per_lap"] = {k: None if own[k].get("lockup_flag") is None else bool(own[k]["lockup_flag"]) for k in keys}
    e["laps_flagged"] = sum(1 for v in e["per_lap"].values() if v)
    e["methods"] = sorted({z["lockup_method"] for z in own.values() if z.get("lockup_method")})
    e["ref"] = None if not ref or ref.get("lockup_flag") is None else bool(ref["lockup_flag"])
    e["ref_method"] = (ref or {}).get("lockup_method")
    e["repeat_share"] = _share(e["per_lap"])
    e["holds"] = e["laps_flagged"] >= LOCKUP_MIN_LAPS
    out["lockup"] = e

    # 6 release shape and cliff
    e = _entry("release", own, ref, "release_m", skip_keys=["release", "cliff"])
    cl = {k: None if own[k].get("cliff") is None else bool(own[k]["cliff"]) for k in keys}
    e["cliff_share"] = _share(cl)
    e["ref_cliff"] = None if not ref or ref.get("cliff") is None else bool(ref["cliff"])
    rr = e["ref"]
    for k in keys:
        r = own[k].get("release_m")
        short = None if not (_fin(r) and _fin(rr)) else r < RELEASE_SHORT_FRAC * rr
        e["per_lap"][k] = _either(cl[k], short)
    e["repeat_share"] = _share(e["per_lap"])
    e["holds"] = bool((e["cliff_share"] or 0) >= REPEAT_SHARE
                      or (_fin(e["own_median"]) and _fin(rr) and e["own_median"] < RELEASE_SHORT_FRAC * rr))
    out["release"] = e

    # 7 trail overlap and brake-off point relative to the min-speed point
    e = _entry("trail", own, ref, "overlap_m")
    bo = [z.get("brake_off_to_min_m") for z in own.values()]
    rbo = (ref or {}).get("brake_off_to_min_m")
    e["brake_off_to_min"] = {"own_median": _med(bo), "own_sd": _sd(bo), "ref": rbo,
                             "delta": _med(bo) - rbo if _fin(_med(bo)) and _fin(rbo) else None}
    e["loss_s"] = _med(loss_e.values())
    ro = e["ref"]
    for k in keys:
        o, le, b = own[k].get("overlap_m"), loss_e[k], own[k].get("brake_off_to_min_m")
        low = _cond(None if not (_fin(o) and _fin(ro)) else o < TRAIL_OVERLAP_FRAC * ro,
                    None if not _fin(le) else le >= TRAIL_LOSS_S)
        early = None if not (_fin(b) and _fin(rbo)) else b - rbo > BRAKE_OFF_EARLY_M
        e["per_lap"][k] = _either(low, early)
    e["repeat_share"] = _share(e["per_lap"])
    mo, d_bo = e["own_median"], e["brake_off_to_min"]["delta"]
    e["holds"] = bool((_fin(mo) and _fin(ro) and mo < TRAIL_OVERLAP_FRAC * ro and _fin(e["loss_s"])
                       and e["loss_s"] >= TRAIL_LOSS_S) or (_fin(d_bo) and d_bo > BRAKE_OFF_EARLY_M))
    out["trail"] = e

    # 9 brake point scatter (own laps only)
    e = _entry("scatter", own, ref, None, skip_keys=[], needs_ref=False)
    e["own_sd"] = out["brake_point"]["own_sd"]
    e["own_median"] = e["own_sd"]
    if len(keys) < SCATTER_MIN_LAPS:
        e["skip"].append(f"needs {SCATTER_MIN_LAPS} clean laps, has {len(keys)}")
    else:
        e["holds"] = bool(_fin(e["own_sd"]) and e["own_sd"] > SCATTER_SD_M)
    out["scatter"] = e
    return out


def summarise_metrics(zones_by_lap: dict[str, list[dict]], ref_zones: list[dict], *,
                      peak_comparable: bool = True) -> dict[str, dict]:
    """{zone_id: zone_summary} over every zone id seen on the clean laps, in track order (median brake point)."""
    by_zone: dict[str, dict[str, dict]] = {}
    for key, zs in zones_by_lap.items():
        for z in zs:
            by_zone.setdefault(z["zone_id"], {})[key] = z
    ref_by = {z["zone_id"]: z for z in ref_zones or []}
    order = sorted(by_zone, key=lambda zid: _med(z["brake_on_m"] for z in by_zone[zid].values()) or 0.0)
    return {zid: zone_summary(zid, by_zone[zid], ref_by.get(zid), peak_comparable=peak_comparable) for zid in order}


# ---------------------------------------------------------------- session entry point

def lap_key(session_id: int, run: int, lap: int) -> str:
    return f"S{session_id}R{run}L{lap}"


def _mode(a) -> int | None:
    if a is None or not len(a):
        return None
    vals, counts = np.unique(np.asarray(a).astype(int), return_counts=True)
    w = int(vals[counts.argmax()])
    return w if w > 0 else None                 # 0 = unknown


def _read_lap(t, a: int, b: int, names=LAP_CHANNELS) -> pd.DataFrame:
    """`names` (LAP_CHANNELS by default) of rows a..b of an open .ibt (nothing outside those rows is read).
    Channels the file lacks are left out, so the frame's columns are the lap's channel set."""
    cols = {}
    for name in names:
        c = t.channel(name, a, b)
        if c is not None:
            cols[name] = c
    return pd.DataFrame(cols)


def _read_ref(path: str) -> pd.DataFrame:
    """The reference lap CSV: LAP_CHANNELS, METRIC_CHANNELS, distance and GPS columns. ABSActive (the CSV name)
    becomes BrakeABSactive so one name is used everywhere."""
    keep = set(LAP_CHANNELS) | set(METRIC_CHANNELS) | {"LapDist", "Lat", "Lon"} | \
        {a for n in METRIC_CHANNELS for a in ch.ALIASES.get(n, ())}
    d = pd.read_csv(path, usecols=lambda c: c in keep)
    for name, aliases in ch.ALIASES.items():
        for a in aliases:
            if a in d and name not in d:
                d = d.rename(columns={a: name})
    return d


def _same_rig(con, ref_row: dict) -> bool:
    """The reference is your own lap (an .ibt lap or one flagged is_own), so Brake 0..1 compares like for like."""
    if str(ref_row.get("lap_id") or "").startswith("ibt-") or ref_row.get("is_own"):
        return True
    try:
        r = con.execute("SELECT is_own FROM laps WHERE lap_id=?", (ref_row.get("lap_id"),)).fetchone()
        return bool(r and r[0])
    except Exception:
        return False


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
            "anchors": [], "labels": {}, "zones": {}, "ref_zones": [], "reconciliation": {}, "stored_rows": 0,
            "metrics": {}, "peak_unit": None, "peak_comparable": None, "abs_car": None,
            "_clocks": None}       # {"dist": grid metres, "ref": ref lap clock, "own": {lap_key: clock}}; not stored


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
    ref_raw = _read_ref(ref_row["source_file"])
    ref_have = set(ref_raw.columns)
    ref_grid = grid_lap(ref_raw, L, CSV_RATE_HZ, GRID_CHANNELS)
    ref_zones = lap_zones(ref_grid, corners)
    out["ref_zones"] = ref_zones
    dist = ref_grid["dist_m"].to_numpy(float)
    ref_time = ref_row.get("lap_time_s")
    clock_ref = ds.lap_clock(ref_grid["t_s"].to_numpy(float), ref_time)
    out["_clocks"] = {"dist": dist, "ref": clock_ref, "own": {}}     # tips.py reads net loss per zone from these

    # 3. clean laps' channels (METRIC_CHANNELS, lap rows only, one .ibt open per file)
    by_path: dict[str, list[dict]] = {}
    for l in clean:
        by_path.setdefault(l["path"], []).append(l)
    frames: dict[str, pd.DataFrame] = {}
    for path, ls in by_path.items():
        t = ibt_mod.read(path)
        try:
            for l in ls:
                frames[l["key"]] = _read_lap(t, l["start_idx"], l["end_idx"], METRIC_CHANNELS)
        finally:
            t.close()
    abs_car = any(is_abs_car(set(f.columns), f.get("BrakeABSactive")) for f in frames.values())
    both_press = all(all(c in f for c in LINE_PRESS) for f in frames.values()) and \
        all(ch.has(c, ref_have) for c in LINE_PRESS)
    peak_unit = "bar" if both_press else "brake"
    peak_comparable = both_press or _same_rig(con, ref_row)
    out.update(abs_car=abs_car, peak_unit=peak_unit, peak_comparable=peak_comparable)
    lap_metrics(ref_grid, ref_raw, raw_dist_m(ref_raw, L), CSV_RATE_HZ, ref_zones, have=ref_have,
                abs_car=is_abs_car(ref_have, ref_raw.get("BrakeABSactive")), peak_unit=peak_unit)

    # 4. each clean lap: zones, losses, reconciliation, metrics
    rows = [_row(z, ref_row["lap_id"], ref_row["lap_id"], None, None, None, True) for z in ref_zones]
    for l in clean:
        f = frames.pop(l["key"])
        rate = rates.get(l["run"], CSV_RATE_HZ)
        g = grid_lap(f, L, rate, GRID_CHANNELS)
        zones = lap_zones(g, corners)
        clock_own = ds.lap_clock(g["t_s"].to_numpy(float), l["lap_time_s"])
        zone_losses(dist, clock_own, clock_ref, zones)
        out["_clocks"]["own"][l["key"]] = clock_own
        gap =float(l["lap_time_s"]) - float(ref_time) if ref_time else None
        out["reconciliation"][l["key"]] = reconcile(dist, clock_own, clock_ref, zones, gap,
                                                    label=f"lap {l['key']}", log=log)
        lap_metrics(g, f, raw_dist_m(f, L), rate, zones, have=set(f.columns), abs_car=abs_car, peak_unit=peak_unit)
        out["zones"][l["key"]] = zones
        rows += [_row(z, l["key"], ref_row["lap_id"], s["id"], l["run"], l["lap"], False) for z in zones]

    out["labels"] = session_labels(anchors, out["zones"], ref_zones)
    out["metrics"] = summarise_metrics(out["zones"], ref_zones, peak_comparable=peak_comparable)
    db.replace_brake_zones(con, s["id"], ref_row["lap_id"], rows)
    out["stored_rows"] = len(rows)
    return out


def _row(z: dict, key: str, ref_lap_id: str, session_id, run, lap, is_ref: bool) -> dict:
    return {"lap_key": key, "ref_lap_id": ref_lap_id, "zone_id": z["zone_id"], "session_id": session_id,
            "run": run, "lap_no": lap, "is_ref": int(is_ref), "anchor_m": z.get("anchor_m"),
            "tip_eligible": int(bool(z["tip_eligible"])), "brake_on_m": z["brake_on_m"],
            "brake_off_m": z["brake_off_m"], "min_speed_m": z["min_speed_m"], "min_speed_kph": z["min_speed_kph"],
            "loss_brake_s": None if is_ref else z.get("loss_brake_s"),
            "loss_entry_s": None if is_ref else z.get("loss_entry_s"),
            **{c: z.get(c) for c in ("rise_s", "peak", "peak_unit", "plateau_m", "release_m", "cliff", "overlap_m",
                                     "turn_in_m", "brake_off_to_min_m", "abs_cut_mean", "abs_share", "decel_mean",
                                     "lockup_flag", "lockup_method")},
            "decel_bands_json": json.dumps(z["decel_bands"]) if z.get("decel_bands") else None,
            "metric_skips_json": json.dumps(z["skips"]) if z.get("skips") else None}
