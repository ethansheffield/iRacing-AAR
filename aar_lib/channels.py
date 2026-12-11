"""Channel probe and session facts for an .ibt file, and the channel check every Phase 1 metric runs first.

probe(t)            what an open ibt.IBT carries: channel name, unit and array length (1, or 6 for _ST
                    channels), the tick rate, the car and track ids, plus the session YAML fields below.
                    Reads only the variable table and the session YAML, never the sample block.
session_fields(si)  the YAML fields Phase 1 needs (brief section 5.1), as plain numbers.
track_length_m(s)   "5.6873 km" -> 5687.3, "3.56 mi" -> 5729.3.
check(...)          (ok, missing) for a metric's REQUIRES set against a lap and its reference.

A channel set can be an .ibt probe (names from IBT.vars or the ibt_channels table) or a plain set of CSV
column names (a Garage 61 reference lap or the saved best-lap CSV). CSV names that differ from the .ibt
names are matched through ALIASES.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

# ---------------------------------------------------------------- constants
# Channels the doctor check lists per car (brief 5.1).
PHASE1_CHANNELS = ["Brake", "BrakeRaw", "LFbrakeLinePress", "RFbrakeLinePress", "BrakeABSactive",
                   "BrakeABSCutPct", "LongAccel", "SteeringWheelAngle", "YawRate", "Lat", "Lon", "dcABS"]

# .ibt channel name -> other names the same data goes by in CSV files (Garage 61 and our own lap CSVs).
ALIASES = {"BrakeABSactive": ("ABSActive",)}

# Prefix used in `missing` for channels the reference lacks (own-lap names carry no prefix).
REF_PREFIX = "ref:"

KM_M = 1000.0
MI_M = 1609.344

_LENGTH_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*([a-zA-Z]*)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


# ---------------------------------------------------------------- parsing helpers

def track_length_m(text) -> float | None:
    """WeekendInfo.TrackLength in metres. iRacing writes "5.6873 km"; "mi" and "m" are handled too, and a bare
    number is taken as km. None when there is no number."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return round(float(text) * KM_M, 3)
    m = _LENGTH_RE.search(str(text))
    if not m:
        return None
    value, unit = float(m.group(1)), m.group(2).lower()
    if unit in ("mi", "mile", "miles"):
        factor = MI_M
    elif unit in ("m", "meter", "meters", "metre", "metres"):
        factor = 1.0
    else:
        factor = KM_M
    return round(value * factor, 3)


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = _NUM_RE.search(str(v))
    return float(m.group()) if m else None


def _int(v) -> int | None:
    x = _num(v)
    return int(x) if x is not None else None


def _player(si: dict) -> dict:
    d = si.get("DriverInfo") or {}
    drivers = d.get("Drivers") or []
    idx = d.get("DriverCarIdx", 0)
    return next((x for x in drivers if x.get("CarIdx") == idx),
                drivers[idx] if isinstance(idx, int) and 0 <= idx < len(drivers) else {})


# ---------------------------------------------------------------- YAML fields

def session_fields(si: dict) -> dict:
    """The session YAML fields stored in session_meta, keyed by column name. Missing ones are None."""
    si = si or {}
    w = si.get("WeekendInfo") or {}
    d = si.get("DriverInfo") or {}
    me = _player(si)
    sectors = [_num(s.get("SectorStartPct")) for s in (si.get("SplitTimeInfo") or {}).get("Sectors") or []]
    return {
        "track_length_m": track_length_m(w.get("TrackLength")),
        "track_id": _int(w.get("TrackID")),
        "track_name": w.get("TrackName"),
        "track_config": w.get("TrackConfigName"),
        "num_turns": _int(w.get("TrackNumTurns")),
        "redline_rpm": _num(d.get("DriverCarRedLine")),
        "sl_first_rpm": _num(d.get("DriverCarSLFirstRPM")),
        "sl_shift_rpm": _num(d.get("DriverCarSLShiftRPM")),
        "sl_last_rpm": _num(d.get("DriverCarSLLastRPM")),
        "sl_blink_rpm": _num(d.get("DriverCarSLBlinkRPM")),
        "gears_fwd": _int(d.get("DriverCarGearNumForward")),
        "est_lap_s": _num(d.get("DriverCarEstLapTime")),
        "fuel_max_l": _num(d.get("DriverCarFuelMaxLtr")),
        "sector_starts": sorted(x for x in sectors if x is not None),
        "car_id": _int(me.get("CarID")),
        "car_path": me.get("CarPath"),
    }


# ---------------------------------------------------------------- probe

def probe(t) -> dict:
    """What an open ibt.IBT carries. Touches only the variable table and the session YAML."""
    si = t.session_info()
    me = _player(si)
    fields = session_fields(si)
    return {
        "channels": {name: {"unit": v[3], "count": int(v[2])} for name, v in t.vars.items()},
        "tick_rate": int(t.tick_rate) if t.tick_rate else None,
        "car": me.get("CarScreenName"),
        "car_path": fields["car_path"],
        "car_id": fields["car_id"],
        "track_id": fields["track_id"],
        "track_name": fields["track_name"],
        "track_config": fields["track_config"],
        "started_at": t.start.isoformat() if t.start else None,
        "meta": fields,
    }


def probe_file(path) -> dict:
    """Open an .ibt, probe it and release it. The sample block is memory-mapped by ibt.read but never read."""
    from . import ibt as ibt_mod
    t = ibt_mod.read(path)
    try:
        return probe(t)
    finally:
        t.close()


# ---------------------------------------------------------------- channel check

def _names(have) -> set[str]:
    """Channel names from a probe dict, a {name: ...} dict, or any iterable of names (CSV columns)."""
    if have is None:
        return set()
    if isinstance(have, dict) and "channels" in have and isinstance(have["channels"], dict):
        have = have["channels"]
    return {str(x) for x in have}


def has(name: str, have) -> bool:
    """True when the channel, or one of its CSV aliases, is in `have`."""
    names = _names(have)
    return name in names or any(a in names for a in ALIASES.get(name, ()))


def _missing(wanted: Iterable[str], have, ref_have, with_ref: bool) -> list[str]:
    out = sorted(n for n in set(wanted) if not has(n, have))
    if with_ref:
        out += sorted(REF_PREFIX + n for n in set(wanted) if not has(n, ref_have))
    return out


def check(requires: Iterable[str], have, ref_have=None, *, needs_ref: bool | None = None) -> tuple[bool, list[str]]:
    """A metric's REQUIRES set against the own lap's channels and, when given, the reference's.

    Returns (ok, missing). Own-lap names come bare, reference names carry REF_PREFIX ("ref:Brake").
    needs_ref defaults to True when ref_have is given, so pass ref_have=None for own-only metrics."""
    with_ref = (ref_have is not None) if needs_ref is None else needs_ref
    missing = _missing(requires, have, ref_have, with_ref)
    return not missing, missing


def missing_preferred(prefers: Iterable[str], have, ref_have=None) -> list[str]:
    """PREFERS channels that are absent, in the same format as check(). Never blocks a metric."""
    return _missing(prefers, have, ref_have, ref_have is not None)
