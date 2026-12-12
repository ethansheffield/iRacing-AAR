"""Turn iRacing .ibt files into the same session-export and lap files the rest of the app already reads.

One iRacing session (subsession) is often split across several .ibt files: a new file starts every time
you get in the car. Files are grouped by session key, and each group becomes one session export with a
Run per file (same as Garage 61's 'Run' column). The best lap of the group is saved as telemetry.

Lap rules (no Garage 61 flags exist in an .ibt, so they are derived):
  lap boundary   Lap counter goes up by one while LapDistPct wraps from about 1 to about 0
  lap time       SessionTime at the wrap, interpolated between samples
  out lap        on pit road at the start of the lap      -> 'Pit out'
  in lap         on pit road at the end of the lap, or on pit road for 2 s or more during it (drive-through)
                 -> 'Pit in'
  start lap      Race only: the first timed lap of the session (rolling or standing start) -> 'Start lap',
                 treated like an out lap (kept in the lap list, left out of every stat)
  clean          never off track (PlayerTrackSurface 0), incident count unchanged, and iRacing did not time
                 the lap as invalid (LapLastLapTime -1 for that lap)
  discontinuity  reset or tow (Lap counter jumps, LapDistPct jumps, SessionTime gap) -> lap dropped
Sectors come from the track's own split points in the session info (SplitTimeInfo).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import ibt as ibt_mod

LAP_CHANNELS = ["Speed", "LapDistPct", "Lat", "Lon", "Alt", "Brake", "Throttle", "Clutch", "SteeringWheelAngle",
                "Gear", "RPM", "LatAccel", "LongAccel", "VertAccel", "Yaw", "YawRate", "Roll", "Pitch",
                "dcBrakeBias", "dcTractionControl", "dcABS", "FuelLevel"]
CORNER_CHANNELS = ["speed", "pressure", "rideHeight", "shockDefl", "shockVel", "tempCL", "tempCM", "tempCR"]
# PlayerTrackSurface -> Garage 61 PositionType (0 unknown, 1 pit lane, 2 pit stall, 3 on track, 4 off track)
SURFACE_TO_POSITION = {-1: 0, 0: 4, 1: 2, 2: 1, 3: 3}
PIT_ENTRY_MIN_S = 2.0        # a mid-lap stretch on pit road this long or longer is a drive-through (shorter: flicker)
SUMMARY_VERSION = 3          # stored lap summaries of an older version are read again from the .ibt
                             # 3: Batch 1 (.ibt pit in rule, files split at session changes, SessionTime)
SESSION_TYPES = {"practice": "Practice", "open practice": "Practice", "lone practice": "Practice",
                 "qualify": "Qualifying", "lone qualify": "Qualifying", "open qualify": "Qualifying",
                 "race": "Race", "warmup": "Warmup", "offline testing": "Test", "time trial": "Time Trial"}


@dataclass
class FileLaps:
    path: str
    session_key: str
    meta: dict
    laps: list[dict] = field(default_factory=list)
    probe: dict | None = None      # channels.probe() of the file; not part of the stored summary JSON
    segments: list["FileLaps"] = field(default_factory=list)   # later sessions in the same file (SessionNum
                                                               # changed without leaving the car); stored apart


def _num(text, default=None):
    m = re.search(r"-?\d+(\.\d+)?", str(text or ""))
    return float(m.group()) if m else default


def file_meta(t: ibt_mod.IBT, snum: int | None = None) -> dict:
    """Session details of the file; of session `snum` when given, else of the session at the first sample."""
    si = t.session_info()
    w = si.get("WeekendInfo", {}) or {}
    d = si.get("DriverInfo", {}) or {}
    drivers = d.get("Drivers") or []
    idx = d.get("DriverCarIdx", 0)
    me = next((x for x in drivers if x.get("CarIdx") == idx), drivers[idx] if idx < len(drivers) else {})
    sessions = (si.get("SessionInfo") or {}).get("Sessions") or []
    if snum is None:
        sn = t.channel("SessionNum", 0, 1) if t.record_count else None
        snum = int(sn[0]) if sn is not None else 0
    sess = next((s for s in sessions if s.get("SessionNum") == snum), sessions[0] if sessions else {})
    stype = SESSION_TYPES.get(str(sess.get("SessionType", "")).lower(), str(sess.get("SessionType") or "Session").title())
    sectors = [float(s["SectorStartPct"]) for s in (si.get("SplitTimeInfo") or {}).get("Sectors", [])] or [0.0]
    sub = w.get("SubSessionID") or 0
    key = f"{w.get('SessionID', 0)}-{sub}-{snum}" if sub else None
    return {
        "track": " ".join(str(x) for x in (w.get("TrackDisplayName"), w.get("TrackConfigName")) if x).strip(),
        "track_length_m": (_num(w.get("TrackLength"), 0) or 0) * 1000,
        "car": me.get("CarScreenName", "Unknown car"),
        "car_path": me.get("CarPath", ""),
        "driver": me.get("UserName", "Me"),
        "user_id": me.get("UserID"),
        "session_type": stype,
        "event_type": w.get("EventType"),
        "subsession": sub,
        "session_key": key,
        "sectors": sorted(sectors),
        "track_temp_c": _num(w.get("TrackSurfaceTemp")),
        "air_temp_c": _num(w.get("TrackAirTemp")),
        "start": t.start,
    }


def _wrap_time(st, pct, i) -> float:
    """SessionTime when LapDistPct crossed 1 -> 0, between samples i-1 and i."""
    a, b = float(pct[i - 1]), float(pct[i])
    span = (1.0 - a) + b
    frac = (1.0 - a) / span if span > 1e-6 else 0.0
    # On pit road LapDistPct can land slightly below 0 after the line (for example 0.9993 -> -0.0007), which
    # makes the span tiny and the fraction about 9: the lap end would be extrapolated 0.15 s past the sample.
    frac = min(max(frac, 0.0), 1.0)
    return float(st[i - 1] + frac * (st[i] - st[i - 1]))


def _cross_time(st, pct, lo, hi, target) -> float | None:
    seg = pct[lo:hi]
    j = np.flatnonzero((seg[:-1] < target) & (seg[1:] >= target))
    if not len(j):
        return None
    k = lo + int(j[0])
    a, b = float(pct[k]), float(pct[k + 1])
    frac = (target - a) / (b - a) if b > a else 0.0
    return float(st[k] + frac * (st[k + 1] - st[k]))


def laps_from_file(path: str | Path) -> FileLaps:
    """Read a file's lap summary. The telemetry itself is memory-mapped and released before returning."""
    t = ibt_mod.read(path)
    try:
        return _laps_from_ibt(t, path)
    finally:
        t.close()


def _laps_from_ibt(t: ibt_mod.IBT, path: str | Path) -> FileLaps:
    meta = file_meta(t)
    fallback = "file-" + hashlib.sha1(Path(path).name.encode()).hexdigest()[:10]
    stamp = None
    if meta["start"] is None:
        # no start time (zeroed header): the file time, taken now and kept in the summary, names the export,
        # so the name stays the same after the file is deleted
        try:
            stamp = datetime.fromtimestamp(Path(path).stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d-%H-%M-%S")
        except OSError:
            stamp = None
        meta["export_stamp"] = stamp
    out = FileLaps(str(path), meta["session_key"] or fallback, meta)
    try:                                       # variable table and YAML only; a failed probe never stops the import
        from . import channels
        out.probe = channels.probe(t)
    except Exception:
        out.probe = None
    if t.record_count < 120:
        return out
    ch = t.channels(["Lap", "LapDistPct", "SessionTime", "PlayerTrackSurface", "PlayerCarMyIncidentCount",
                     "OnPitRoad", "LapLastLapTime", "FuelLevel", "TrackTempCrew", "AirTemp", "SessionNum"])
    # A file runs on across a session change (practice into race without leaving the car): each session is
    # its own segment, filed under its own session key.
    sn = ch.get("SessionNum")
    cuts = (np.flatnonzero(sn[1:] != sn[:-1]) + 1).tolist() if sn is not None else []
    bounds = list(zip([0] + cuts, cuts + [len(ch["Lap"])]))
    # Time since the file started, for lap dates. SessionTime may restart at a session change (the race clock
    # starts at 0); one sample interval is added across such a cut instead.
    st = ch["SessionTime"]
    elapsed = st.astype(float) - float(st[0])
    for c in cuts:
        if elapsed[c] < elapsed[c - 1]:
            elapsed[c:] += elapsed[c - 1] - elapsed[c] + 1.0 / (t.tick_rate or 60)
    for k, (lo, hi) in enumerate(bounds):
        if k == 0:
            seg = out
        else:
            m = file_meta(t, int(sn[lo]))
            if stamp is not None:
                m["export_stamp"] = stamp
            seg = FileLaps(str(path), m["session_key"] or f"{fallback}-{int(sn[lo])}", m)
            out.segments.append(seg)
        seg.laps = _segment_laps(ch, lo, hi, seg.meta, elapsed)
    return out


def _segment_laps(ch: dict, lo: int, hi: int, meta: dict, elapsed) -> list[dict]:
    """Laps of samples lo..hi (one session) of a file. Sample indexes stay file-wide; elapsed is the time since
    the file started at each sample (lap dates)."""
    laps: list[dict] = []
    lap, pct, st = ch.get("Lap"), ch.get("LapDistPct"), ch.get("SessionTime")
    surf = ch.get("PlayerTrackSurface")
    inc = ch.get("PlayerCarMyIncidentCount")
    pit = ch.get("OnPitRoad")
    last = ch.get("LapLastLapTime")
    fuel = ch.get("FuelLevel")
    ttemp, atemp = ch.get("TrackTempCrew"), ch.get("AirTemp")

    # lap starts: counter +1 with a 1 -> 0 wrap
    wrap = (lap[1:] == lap[:-1] + 1) & (pct[:-1] > 0.9) & (pct[1:] < 0.1)
    starts = [i for i in (np.flatnonzero(wrap) + 1).tolist() if lo <= i <= hi]   # a lap may end on the cut
    for a, b in zip(starts, starts[1:]):
        if lap[b - 1] != lap[a]:
            continue                                        # reset/tow inside the lap
        seg_st = st[a:b]
        if np.any(np.diff(seg_st) > 0.5) or np.any(np.diff(pct[a:b]) < -0.05) or np.any(np.diff(pct[a:b]) > 0.05):
            continue                                        # discontinuity
        t0, t1 = _wrap_time(st, pct, a), _wrap_time(st, pct, b)
        lt = t1 - t0
        # iRacing's own lap time arrives in LapLastLapTime a moment after the line: take the first NEW value
        official = -1.0
        iracing_invalid = False                             # iRacing published -1: it did not time this lap
        if last is not None:
            before = float(last[b - 1])
            win = last[b:min(b + 300, hi)]
            changed = np.flatnonzero(np.abs(win - before) > 1e-4)
            if len(changed):
                official = float(win[changed[0]])
                iracing_invalid = official <= 0
        if official > 0 and abs(official - lt) < 0.05:
            lt = official
        secs, edges = [], meta["sectors"] + [1.0]
        times = [t0] + [_cross_time(st, pct, a, b, p) for p in edges[1:-1]] + [t1]
        for x, y in zip(times, times[1:]):
            secs.append(None if x is None or y is None else round(y - x, 4))
        off = bool(np.any(surf[a:b] == 0)) if surf is not None else False
        incs = bool(inc is not None and inc[b - 1] > inc[a])
        # in lap: on pit road at the line, or drove onto pit road during the lap and stayed there at least
        # PIT_ENTRY_MIN_S (a drive-through that is over before the line; shorter blips are flicker). Leaving pit
        # road at the start of an out lap is not an entry.
        on = pit[a:b].astype(bool) if pit is not None else None
        pit_in = on is not None and bool(on[-1])
        if on is not None and not pit_in:
            for e in (np.flatnonzero(~on[:-1] & on[1:]) + 1).tolist():
                off_after = np.flatnonzero(~on[e:])
                end = e + int(off_after[0]) if len(off_after) else len(on) - 1
                if st[a + end] - st[a + e] >= PIT_ENTRY_MIN_S:
                    pit_in = True
                    break
        laps.append({
            "lap": int(lap[a]), "lap_time_s": round(lt, 4), "start_idx": a, "end_idx": b,
            "started_at": (meta["start"] + timedelta(seconds=float(elapsed[a]))).isoformat() if meta["start"] else None,
            "clean": not off and not incs and not iracing_invalid, "iracing_invalid": iracing_invalid,
            "pit_out": bool(pit is not None and pit[a]), "start_lap": False,
            "pit_in": pit_in, "sectors": secs,
            "track_temp": float(np.mean(ttemp[a:b])) if ttemp is not None else meta["track_temp_c"],
            "air_temp": float(np.mean(atemp[a:b])) if atemp is not None else meta["air_temp_c"],
            "fuel_level": float(fuel[a]) if fuel is not None else None,
            "fuel_used": float(fuel[a] - fuel[b - 1]) if fuel is not None else None,
        })
    # Race start lap: the first timed lap of the session (lap counter 1 at the first line crossing of the first
    # file). It is a rolling or standing start lap, not a flying lap. A start from the pits is already an out lap.
    if laps and meta["session_type"] == "Race":
        first = laps[0]
        if first["lap"] == 1 and not first["pit_out"]:
            first["start_lap"] = True
    return laps


def lap_frame(t: ibt_mod.IBT, a: int, b: int) -> pd.DataFrame:
    """One lap's telemetry with Garage 61 CSV column names, so the existing analysis reads it unchanged.
    Only rows a..b of the file are read."""
    cols = {}
    for name in LAP_CHANNELS:
        c = t.channel(name, a, b)
        if c is not None:
            cols[name] = c
    st = t.channel("SessionTime", a, b)
    if st is not None and len(st):
        # seconds since the lap's first sample: the real sample clock (hitches included), small enough to keep
        # millisecond precision through the CSV's 6 significant digits
        cols["SessionTime"] = st - st[0]
    abs_ = t.channel("BrakeABSactive", a, b)
    if abs_ is not None:
        cols["ABSActive"] = abs_.astype(int)
    surf = t.channel("PlayerTrackSurface", a, b)
    if surf is not None:
        pos = np.zeros(len(surf), dtype=int)                  # unknown surfaces -> 0
        for k, v in SURFACE_TO_POSITION.items():
            pos[surf == k] = v
        cols["PositionType"] = pos
    for corner in ("LF", "RF", "LR", "RR"):
        for ch in CORNER_CHANNELS:
            c = t.channel(f"{corner}{ch}", a, b)
            if c is not None:
                cols[f"{corner}{ch}"] = c
    return pd.DataFrame(cols)


def summary_to_json(fl: FileLaps) -> str:
    """Compact per-file lap summary, stored in the database so a session group can be rebuilt without
    reading the (large) .ibt file again."""
    meta = dict(fl.meta)
    meta["start"] = meta["start"].isoformat() if meta.get("start") else None
    return json.dumps({"v": SUMMARY_VERSION, "session_key": fl.session_key, "meta": meta, "laps": fl.laps}, default=str)


def summary_from_json(path: str | Path, text: str | None, any_version: bool = False) -> FileLaps | None:
    """any_version: also accept an older summary (for a file that was deleted and so cannot be read again)."""
    try:
        d = json.loads(text or "")
        if d.get("v") != SUMMARY_VERSION and not any_version:
            return None
        meta = d["meta"]
        meta["start"] = datetime.fromisoformat(meta["start"]) if meta.get("start") else None
        return FileLaps(str(path), d["session_key"], meta, d["laps"])
    except (ValueError, KeyError, TypeError):
        return None


def safe(text: str) -> str:
    """Filename-safe text. Lossy (':' and '?' become '_', ' - ' becomes ' _ '), so real car and track names
    travel in the session export's Car and Track columns, never back out of a filename."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(text or "")).replace(" - ", " _ ").strip() or "unknown"


_NO_START = datetime.min.replace(tzinfo=timezone.utc)


def start_sort_key(f: FileLaps) -> tuple:
    """Run order of a session's files: by start time, files without one (zeroed header) last."""
    start = f.meta.get("start")
    return (start is None, start or _NO_START)


def _export_stamp(files: list[FileLaps]) -> str:
    """Timestamp for the export filename: the first file's start, else its file time (UTC) as stored when it
    was first read, else its file time now, so the name always parses. A file that is gone falls back to the
    epoch."""
    start = files[0].meta.get("start")
    if start is None and files[0].meta.get("export_stamp"):
        return files[0].meta["export_stamp"]
    if start is None:
        try:
            start = datetime.fromtimestamp(Path(files[0].path).stat().st_mtime, tz=timezone.utc)
        except OSError:
            start = datetime.fromtimestamp(0, tz=timezone.utc)
    return start.strftime("%Y-%m-%d-%H-%M-%S")


def lap_label(t: float) -> str:
    m, s = divmod(t, 60)
    return f"{int(m):02d}.{s:06.3f}"


def build_group(files: list[FileLaps], driver_name: str, out_dir: str | Path) -> list[Path]:
    """Write one session export and the best lap's telemetry for a group of files from one session."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(files, key=start_sort_key)
    meta = files[0].meta
    key = files[0].session_key
    tag = hashlib.sha1(key.encode()).hexdigest()[:10]
    n_sec = max((len(l["sectors"]) for f in files for l in f.laps), default=0)
    rows = []
    for run, f in enumerate(files, start=1):
        for l in f.laps:
            r = {"Car": meta["car"], "Track": meta["track"],
                 "Run": run, "Lap": 0 if l["pit_out"] else l["lap"], "Lap time": l["lap_time_s"],
                 "Started at": l["started_at"], "Driver": driver_name, "Clean": int(l["clean"]),
                 "Pit in": int(l["pit_in"]), "Pit out": int(l["pit_out"]), "Start lap": int(l.get("start_lap", False)),
                 "Track temp": l["track_temp"],
                 "Air temperature": l["air_temp"], "Fuel level": l["fuel_level"], "Fuel used": l["fuel_used"]}
            for i in range(n_sec):
                v = l["sectors"][i] if i < len(l["sectors"]) else None
                r[f"Sector {i + 1}"] = "" if v is None else v
            rows.append(r)
    written: list[Path] = []
    if not rows:
        return written
    start = _export_stamp(files)
    exp = out_dir / f"iRacing - {meta['session_type']} - Export - {start} - {tag}.csv"
    pd.DataFrame(rows).to_csv(exp, index=False)
    written.append(exp)

    # best lap: clean and not a pit lap first, otherwise best timed lap
    cands = [(f, l) for f in files for l in f.laps
             if not l["pit_in"] and not l["pit_out"] and not l.get("start_lap")]
    clean = [c for c in cands if c[1]["clean"]]
    pool = clean or cands
    best = min(pool, key=lambda c: c[1]["lap_time_s"]) if pool else None
    # The best lap's .ibt may have been deleted after it was first read: its telemetry was written then, and a
    # slower lap must not be saved in its place.
    if best and Path(best[0].path).exists():
        f, l = best
        t = ibt_mod.read(f.path)                       # only the best lap's rows are read
        try:
            df = lap_frame(t, l["start_idx"], l["end_idx"])
        finally:
            t.close()
        lap_id = f"ibt-{tag}-R{files.index(f) + 1}L{l['lap']}"
        name = (f"iRacing - {safe(driver_name)} - {safe(meta['car'])} - {safe(meta['track'])} - "
                f"{lap_label(l['lap_time_s'])} - {lap_id}.csv.gz")
        p = out_dir / name
        with gzip.open(p, "wt", newline="", encoding="utf-8") as fh:
            df.to_csv(fh, index=False, float_format="%.6g")
        written.append(p)
    return written
