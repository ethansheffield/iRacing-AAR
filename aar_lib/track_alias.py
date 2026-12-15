"""Garage 61 and iRacing name some layouts differently.

iRacing leaves the config name empty for some tracks (Monza, Imola, Laguna Seca, Summit Point) while Garage 61 adds
one in brackets: 'Autodromo Nazionale Monza' vs 'Autodromo Nazionale Monza (Grand Prix)'. Without help the two land
in different car/track combos and a reference lap never shows up for your sessions.

A Garage 61 lap is filed with your sessions only when all of these hold:
- its track name ends in '(Config)' and no session uses that exact name;
- you have sessions under the name without the brackets, and iRacing gave none of them a config name;
- its GPS path lies on top of one of your own laps there (every point within MAX_DEVIATION_M, both ways).
Anything less and the lap stays where its name puts it. A different layout of the same venue (a skipped chicane,
a short course) never matches the GPS check.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd

from . import db
from .loaders import slug

MAX_DEVIATION_M = 25.0     # same layout measured 15 m at worst; different layouts of one venue 45 m and up
SAMPLE_POINTS = 400        # points checked on each path
DENSE_POINTS = 2000        # points of the other path they are measured against
MIN_GPS_POINTS = 50
MAX_OWN_LAPS_TRIED = 3     # own lap files tried when one has no usable GPS
NO_MATCH_KEY = "track_alias_no:"   # sync_state key prefix: this lap was checked and is a different layout

_CONFIG_RE = re.compile(r"^(?P<base>.*\S)\s*\((?P<config>[^()]+)\)\s*$")


def split_config(track: str | None) -> tuple[str, str] | None:
    """'Track (Config)' -> ('Track', 'Config'). None when the name has no bracketed config at the end."""
    m = _CONFIG_RE.match(track or "")
    return (m.group("base"), m.group("config").strip()) if m else None


def _gps_xy(path: str, n: int) -> np.ndarray | None:
    """n points along one lap's GPS path as (lat, lon) degrees. None when the file or its GPS is unusable."""
    try:
        d = pd.read_csv(path, usecols=lambda k: k in ("Lat", "Lon", "LapDistPct"))
    except (OSError, ValueError):
        return None
    if "Lat" not in d or "Lon" not in d:
        return None
    if "LapDistPct" in d and len(d):
        d = d.iloc[: int(pd.to_numeric(d["LapDistPct"], errors="coerce").fillna(-1).to_numpy().argmax()) + 1]
    lat = pd.to_numeric(d["Lat"], errors="coerce").to_numpy(float)
    lon = pd.to_numeric(d["Lon"], errors="coerce").to_numpy(float)
    ok = np.isfinite(lat) & np.isfinite(lon) & (lat != 0) & (lon != 0)
    lat, lon = lat[ok], lon[ok]
    if len(lat) < MIN_GPS_POINTS:
        return None
    i = np.linspace(0, len(lat) - 1, n).round().astype(int)
    return np.column_stack([lat[i], lon[i]])


def _worst_gap_m(points: np.ndarray, path: np.ndarray, lat0: float) -> float:
    """The largest distance from any of `points` to the nearest point of `path`, in metres."""
    k = 111_320.0
    sx = k * np.cos(np.radians(lat0))
    px, py = points[:, 1] * sx, points[:, 0] * k
    qx, qy = path[:, 1] * sx, path[:, 0] * k
    nearest = np.sqrt((px[:, None] - qx[None]) ** 2 + (py[:, None] - qy[None]) ** 2).min(axis=1)
    return float(nearest.max())


def layout_deviation_m(file_a: str, file_b: str) -> float | None:
    """How far apart two laps' paths get at worst, checked both ways, in metres. None when either has no GPS."""
    a_s, b_d = _gps_xy(file_a, SAMPLE_POINTS), _gps_xy(file_b, DENSE_POINTS)
    b_s, a_d = _gps_xy(file_b, SAMPLE_POINTS), _gps_xy(file_a, DENSE_POINTS)
    if a_s is None or b_s is None or a_d is None or b_d is None:
        return None
    lat0 = float(np.mean(a_s[:, 0]))
    return max(_worst_gap_m(a_s, b_d, lat0), _worst_gap_m(b_s, a_d, lat0))


def same_layout(file_a: str, file_b: str, max_dev_m: float = MAX_DEVIATION_M) -> bool:
    dev = layout_deviation_m(file_a, file_b)
    return dev is not None and dev <= max_dev_m


def _check(con, car: str, track: str, combo: str, lap_file: str, max_dev_m: float) -> tuple[str | None, str]:
    """(candidate combo, verdict). verdict: 'match', 'different' (GPS says another layout) or 'unchecked'."""
    split = split_config(track)
    if not split or not lap_file or not Path(lap_file).exists():
        return None, "unchecked"
    if con.execute("SELECT 1 FROM sessions WHERE combo=? LIMIT 1", (combo,)).fetchone():
        return None, "unchecked"                 # the bracketed name already has sessions of its own
    cand = f"{slug(car)}__{slug(split[0])}"
    if cand == combo:
        return None, "unchecked"
    sids = [r[0] for r in con.execute("SELECT id FROM sessions WHERE combo=?", (cand,))]
    if not sids:
        return None, "unchecked"
    named = con.execute(f"""SELECT 1 FROM session_meta WHERE session_id IN ({",".join("?" * len(sids))})
                            AND COALESCE(TRIM(track_config), '') <> '' LIMIT 1""", sids).fetchone()
    if named:
        return cand, "different"                 # iRacing named a config there, so it is not this layout
    tried = 0
    for r in con.execute("SELECT source_file FROM laps WHERE combo=? AND is_own=1 ORDER BY lap_time_s", (cand,)):
        own = r[0]
        if not own or not Path(own).exists():
            continue
        dev = layout_deviation_m(lap_file, own)
        tried += 1
        if dev is not None:
            return cand, ("match" if dev <= max_dev_m else "different")
        if tried >= MAX_OWN_LAPS_TRIED:
            break
    return cand, "unchecked"


def alias_combo(con, meta: dict, lap_file: str, max_dev_m: float = MAX_DEVIATION_M) -> str | None:
    """The combo of your sessions this Garage 61 lap belongs to under another name, or None to keep its own."""
    cand, verdict = _check(con, meta["car"], meta["track"], meta["combo"], lap_file, max_dev_m)
    return cand if verdict == "match" else None


def reconcile(con, log, max_dev_m: float = MAX_DEVIATION_M) -> set[str]:
    """Move Garage 61 reference laps stored under a bracketed name to your sessions' combo when the GPS check
    matches (laps added before this fix, or before you first drove there). A lap that was the default of its old
    name becomes the default of the new one only when that has none yet or uses your own PB.
    A lap found to be a different layout is remembered and not read again. Returns the combos that changed."""
    con.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT)")
    rows = con.execute("""SELECT lap_id, car, track, combo, source_file FROM laps
                          WHERE is_own=0 AND track LIKE '%(%)'
                          AND combo NOT IN (SELECT combo FROM sessions WHERE combo IS NOT NULL)""").fetchall()
    moved: set[str] = set()
    for r in rows:
        lap_id, old = r["lap_id"], r["combo"]
        split = split_config(r["track"])
        if not split:
            continue
        guess = f"{slug(r['car'])}__{slug(split[0])}"
        seen = con.execute("SELECT value FROM sync_state WHERE key=?", (NO_MATCH_KEY + lap_id,)).fetchone()
        if seen and seen[0] == guess:
            continue
        cand, verdict = _check(con, r["car"], r["track"], old, r["source_file"], max_dev_m)
        if verdict == "different":
            con.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (NO_MATCH_KEY + lap_id, cand))
            con.commit()
            log(f"Garage 61 lap {lap_id} ({r['track']}) is a different layout from your {split[0]} sessions. "
                f"Left as is.")
            continue
        if verdict != "match":
            continue
        was_default = db.combo_choice(con, old) == lap_id
        con.execute("UPDATE laps SET combo=? WHERE lap_id=?", (cand, lap_id))
        if was_default:
            con.execute("DELETE FROM refs WHERE combo=?", (old,))
        con.commit()
        if was_default and db.combo_choice(con, cand) in (None, db.OWN_PB):
            db.set_combo_choice(con, cand, lap_id)
        moved.add(cand)
        log(f"Garage 61 lap {lap_id} ({r['track']}) matches your {split[0]} sessions by GPS. Moved it there.")
    return moved
