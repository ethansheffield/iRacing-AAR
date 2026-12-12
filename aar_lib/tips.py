"""Braking tips: candidates, ranking, confidence, wording and follow-through (braking suite task 6).

reference_conditions(...)    track temp, wetness, fuel and label of this session and its reference lap. Track temp
                             is context only: it is named in every tip and adds a plain note when far apart, but
                             never gates, skips, scores or changes confidence (Ethan, 2026-12-11)
coach_lap_flags(...)         coach.py's rules on every clean lap of the session (read from the .ibt, read-only map)
coach_candidates(...)        those flags as candidates: median seconds and repeat share per corner
braking_candidates(...)      metrics 1 to 9 from braking.session_zones as candidates
pick(...)                    one entry point: ranks everything, sets confidence, words FIX and STOP, adds the
                             follow-through lines of last session's tips. Never raises. Writes nothing.
build(...)                   the whole chain for one session (conditions, zones, coach rules, pick). Never raises.
store_tips(...)              saves the shown tips and the follow-through checks (task 7 calls it when a report
                             shows them; nothing calls it yet)

Library module: every value comes in as an argument; it never reads config. Tuning constants and every wording
template are in the block below.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from . import braking as bk
from . import coach

# ==== Tuning constants ==========================================================================================
# Ranking (brief 6.3)
MIN_SCORE_S = 0.05            # candidates scoring under this are dropped (scatter exempt)
MIN_REPEAT_SHARE = 0.6        # ... and candidates holding on fewer clean laps than this share
TIE_S = 0.02                  # scores this close tie; the zone leading onto the longer straight wins
CONF_WEIGHT = {"high": 1.0, "medium": 0.7, "low": 0.4}
NET_LOSS_CAP = True           # cap a candidate's seconds at the zone's net loss (brake on to the end of the exit), so
                              # time won back after the apex counts (confirmed by Ethan)
EXIT_AFTER_APEX_M = 200.0     # net loss runs to the own min-speed point plus this, or the next zone's brake on
# Confidence (brief 6.4). Track temp is NOT a confidence check: it is context only (see TEMP_NOTE_DIFF_C).
FUEL_GAP_L = 15.0             # fuel gap over this (or unknown): brake point tips drop one level
FAST_REF_PCT = 3.0            # reference this much faster than your settled median lap: targets set halfway
SETUP_TOP_SPEED_PCT = 3.0     # top speed on the longest straight differing this much: brake point tips drop one level
FEW_CLEAN_LAPS = (3, 4)       # this many clean laps: every tip drops one level
# Track temp, context only
TEMP_NOTE_DIFF_C = 10.0       # this session and the reference lap more than this apart: add TEMP_NOTE under the tip
# Follow-through (brief 6.5)
DONE_PROGRESS = 1.0
MOVING_PROGRESS = 0.3
LOSS_DROP_S = 0.02            # the phase loss has to drop at least this much to count as gained time
TOLERANCE = {"brake_on_m": 5.0, "overlap_m": 5.0, "brake_off_to_min_m": 5.0, "release_m": 5.0, "rise_s": 0.05,
             "abs_share": 0.05, "cliff_share": 0.2, "lockup_share": 0.2, "brake_on_sd_m": 0.0, "coach_share": 0.4}
PEAK_TOLERANCE_FRAC = 0.05    # peak: 5% of the target peak
TOLERANCE_MAX_SHARE_OF_MOVE = 0.5   # the tolerance is never more than this share of the move the tip asks for, so
                                    # staying put can never pass (Ethan, 2026-12-11)
TOLERANCE_STEP = {"m": 0.1, "bar": 0.1, "s": 0.01, "share": 0.001, "brake": 0.001}   # rounded down to this, so the
                                    # check sentence shows exactly the number follow-through uses
UPPER_BOUND_MEASURES = ("brake_on_sd_m", "cliff_share", "lockup_share", "coach_share", "abs_share")
                              # done at or under target plus tolerance
RELEASE_DEFAULT_M = 20.0      # release target when the reference has no release distance
MIN_FOLLOW_LAPS = 3           # a follow-through verdict needs this many clean laps; fewer: not judged, tip stays open

# Root cause order inside one zone: braking 1 > 3 > 2 > 4 > 7 > 6 > 5 (then scatter), then coach.PRIORITY.
BRAKING_ORDER = ("brake_point", "underbraking", "overbraking", "rise_time", "abs", "trail", "release", "lockup",
                 "scatter")
ROOT_ORDER = BRAKING_ORDER + tuple(f"coach:{f}" for f in coach.PRIORITY)
BRAKE_POINT_TIPS = ("brake_point", "coach:overdriving_entry")    # fuel and setup checks drop these one level
# metric number, kind, phase the seconds come from, measure checked next session
BRAKING = {
    "brake_point": (1, "FIX", "brake_entry", "brake_on_m"),
    "underbraking": (3, "FIX", "brake", "peak"),
    "overbraking": (3, "FIX", "brake", "peak"),
    "rise_time": (2, "FIX", "brake", "rise_s"),
    "abs": (4, "FIX", "brake", "abs_share"),
    "trail": (7, "FIX", "entry", "overlap_m"),          # or brake_off_to_min_m, whichever condition fired
    "release": (6, "STOP", "entry", "release_m"),       # or cliff_share
    "lockup": (5, "STOP", "brake", "lockup_share"),
    "scatter": (9, "STOP", "brake_entry", "brake_on_sd_m"),
}

# ==== Wording (brief 6.6 plus Ethan's change 1) =================================================================
# Every tip starts with the AGAINST sentence. "high" is the plain instruction (high confidence only), "try" the
# wording for medium and low. {ref} names the reference ("your PB", "Soren Broby"), {ref_pos} its possessive.
AGAINST = "Against {ref_label} at {temp} C."
AGAINST_NO_TEMP = "Against {ref_label}, track temp unknown."
TRY_SUFFIX = "Confidence is {level}, so treat this as something to try."          # coach rule texts, medium or low
TEMPLATES = {
    "brake_point_early": {
        "body": "{corner}: you start braking {d} m before {ref} and lose {s} s a lap.",
        "high": "Next session, start braking {t} m later with the same pressure.",
        "try": "Next session, try braking about {t} m later with the same pressure.",
        "check": "The next report checks that your brake point moves {t} m later, give or take {tol} m.",
        "short": "brake {t} m later into {corner}"},
    "brake_point_late_slow": {
        "body": "{corner}: you brake {d} m after {ref} and reach the apex {k} km/h slower.",
        "high": "Next session, brake {t} m earlier and let the car roll into the corner.",
        "try": "Next session, try braking about {t} m earlier and letting the car roll into the corner.",
        "check": "The next report checks that your brake point moves {t} m earlier, give or take {tol} m.",
        "short": "brake {t} m earlier into {corner}"},
    "brake_point_late": {
        "body": "{corner}: you brake {d} m after {ref} and lose {s} s a lap.",
        "high": "Next session, brake {t} m earlier and carry more speed to the apex.",
        "try": "Next session, try braking about {t} m earlier and carrying more speed to the apex.",
        "check": "The next report checks that your brake point moves {t} m earlier, give or take {tol} m.",
        "short": "brake {t} m earlier into {corner}"},
    "rise_time": {
        "body": "{corner}: you take {own} s to reach full pressure; {ref} takes {refv} s.",
        "high": "Next session, press firmly in one stroke at your brake point.",
        "try": "Next session, try pressing firmly in one stroke at your brake point.",
        "check": "The next report checks that your rise time comes down to {tgt} s, give or take {tol} s.",
        "short": "press firmly in one stroke at {corner}"},
    "underbraking": {
        "body": "{corner}: your peak brake is {own} against {ref_pos} {refv}, so the car slows later.",
        "high": "Next session, press harder at the start of the zone.",
        "try": "Next session, try pressing harder at the start of the zone.",
        "check": "The next report checks that your peak brake reaches {tgt}, give or take {tol}.",
        "short": "press harder at the start of {corner}"},
    "overbraking": {
        "body": "{corner}: your peak brake is {own} against {ref_pos} {refv} and you reach the apex {k} km/h slower.",
        "high": "Next session, press a little less at the start of the zone and carry more speed to the apex.",
        "try": "Next session, try pressing a little less at the start of the zone to carry more speed to the apex.",
        "check": "The next report checks that your peak brake comes down to {tgt}, give or take {tol}.",
        "short": "press a little less at the start of {corner}"},
    "abs": {
        "body": "{corner}: ABS is working for about {share}% of your braking time here.",
        "high": "Next session, ease the first hit slightly; you will stop just as fast with more steering left.",
        "try": "Next session, try easing the first hit slightly; you should stop just as fast with more steering left.",
        "check": "The next report checks that ABS is working for no more than {lim}% of your braking time here.",
        "short": "ease the first hit of the brake at {corner}"},
    "release_cliff": {
        "body": "{corner}: you drop from {p} to zero in one go at turn-in.",
        "high": "Next session, ease off over about {m} m so the nose stays loaded as you turn.",
        "try": "Next session, try easing off over about {m} m so the nose stays loaded as you turn.",
        "check": "The next report checks that you drop straight to zero on no more than {lim}% of clean laps.",
        "short": "ease off the brake over about {m} m at {corner}"},
    "release_short": {
        "body": "{corner}: you release the brake over {own} m; {ref} takes {refv} m.",
        "high": "Next session, ease off over about {m} m so the nose stays loaded as you turn.",
        "try": "Next session, try easing off over about {m} m so the nose stays loaded as you turn.",
        "check": "The next report checks that your release takes {tgt} m, give or take {tol} m.",
        "short": "ease off the brake over about {m} m at {corner}"},
    "trail_early_off": {
        "body": "{corner}: you are off the brake {d} m before {ref} and lose {s} s a lap.",
        "high": "Next session, carry a light brake until the car points at the apex.",
        "try": "Next session, try carrying a light brake until the car points at the apex.",
        "check": "The next report checks that you come off the brake {t} m later, give or take {tol} m.",
        "short": "carry a light brake about {t} m further into {corner}"},
    "trail_overlap": {
        "body": "{corner}: you brake while turning for {own} m, {ref} for {refv} m, and you lose {s} s a lap.",
        "high": "Next session, carry a light brake until the car points at the apex.",
        "try": "Next session, try carrying a light brake until the car points at the apex.",
        "check": "The next report checks that you brake while turning for {tgt} m, give or take {tol} m.",
        "short": "carry a light brake further into {corner}"},
    "scatter": {
        "body": "{corner}: your brake point moves around by {sd} m from lap to lap.",
        "high": "Next session, pick one marker and use it every lap.",
        "try": "Next session, try picking one marker and using it every lap.",
        "check": "The next report checks that the spread is {lim} m or less.",
        "short": "use one brake marker every lap at {corner}"},
    "lockup_proxy": {
        "body": "{corner}: the car stops slowing even as you hold the pedal, which usually means the fronts lock.",
        "high": "Next session, ease off a touch near the end of the zone.",
        "try": "Next session, try easing off a touch near the end of the zone.",
        "check": "The next report checks that it happens on no more than {lim}% of clean laps.",
        "short": "ease off a touch near the end of the zone at {corner}"},
    "lockup_wheel": {
        "body": "{corner}: a front wheel locks on {n} of {laps} clean laps.",
        "high": "Next session, ease off a touch near the end of the zone.",
        "try": "Next session, try easing off a touch near the end of the zone.",
        "check": "The next report checks that it happens on no more than {lim}% of clean laps.",
        "short": "ease off a touch near the end of the zone at {corner}"},
}
FOLLOW = {
    "done": "Last time: {short}. You hit the target and gained {s} s a lap. Keep doing it.",
    "moving": "Last time: {short}. This session you moved {moved} toward the target and gained {s} s a lap. "
              "Keep going.",
    "not_yet": "Last time: {short}. It hasn't moved yet, so it's still the one thing to work on.",
    "retired": "Last time: {short}. You tried it and it didn't gain time here, so that tip is retired.",
    # the reference lap changed since the tip: the stored loss was against the old one, so no seconds figure (#3)
    "done_ref": "Last time: {short}. You hit the target (reference changed, time gain not compared). "
                "Keep doing it.",
    "moving_ref": "Last time: {short}. This session you moved {moved} toward the target (reference changed, time "
                  "gain not compared). Keep going.",
    "not_judged": "Last time: {short}. This session can't judge it ({why}), so the tip stays open.",
}
# Why a follow-through check is not judged (the tip stays open and is carried to the next session)
NOT_JUDGED_LAPS = "only {n} clean lap{s}, and a verdict needs {need}"
NOT_JUDGED_COACH = "the coach rules did not run on every clean lap: {why}"
NOT_JUDGED_PEAK = "the reference lap changed, so peak brake values are not comparable"
NOT_JUDGED_COACH_REF = "the reference lap changed, and the coach rules measure against it"
NOT_JUDGED_DIRECTION = "the stored target is on the wrong side of where you were"
# Coach overbraking compares pedal travel (0..1); never against another driver's rig
COACH_PEDAL_SKIP = ("not compared: coach overbraking reads pedal travel, and the reference is not your own lap "
                    "(another rig)")
# Check sentence of a coach rule tip (the coach's own text says what to do)
COACH_CHECK = "The next report checks that this shows on no more than {lim}% of your clean laps."
NOT_ENOUGH_LAPS = "Corner tips need at least 3 clean laps; this session has {n}."
REF_SKIPPED = "No braking tips this session: {why}."
TEMP_NOTE = "Track was {d} C {warmer} than your reference lap, so treat brake point distances as a guide."
# ================================================================================================================

LEVELS = ("high", "medium", "low")
_BRACES = re.compile(r"[{}]")
_KEY = re.compile(r"S(\d+)R(\d+)L(\d+)")


# ---------------------------------------------------------------- small helpers

def _fin(x) -> bool:
    return x is not None and isinstance(x, (int, float, np.floating, np.integer)) and bool(np.isfinite(x))


def _med(vals) -> float | None:
    v = [float(x) for x in vals if _fin(x)]
    return float(np.median(v)) if v else None


def _m(x) -> str:
    return str(int(round(float(x))))


def _s2(x) -> str:
    return f"{float(x):.2f}"


def _clean_text(text: str) -> str:
    """No em or en dashes anywhere (corner names come from a file the driver edits), single spaces."""
    return re.sub(r"\s+", " ", str(text).replace("\u2014", "-").replace("\u2013", "-")).strip()


def fill(template: str, data: dict) -> str:
    return _clean_text(template.format(**data))


def tip_text(variant: str, data: dict, level: str, against: str) -> tuple[str, str]:
    """(full text, short text) of one braking tip: the against sentence, what happened, what to do (a plain
    instruction at high confidence, something to try otherwise) and how the next report checks it."""
    t = TEMPLATES[variant]
    action = t["high"] if level == "high" else t["try"]
    body = " ".join([t["body"], action, t["check"]]).format(**data)
    return _clean_text(f"{against} {body}"), fill(t["short"], data)


# ---------------------------------------------------------------- conditions of this session and the reference

def _ibt_lap(con, lap_id: str):
    """(FileLaps, lap summary dict) of an .ibt lap id ibt-<tag>-R<run>L<lap>, or (None, None)."""
    from . import pipeline
    try:
        _, tag, rl = lap_id.split("-", 2)
        run, lap = int(rl[1:].split("L")[0]), int(rl.split("L")[1])
    except (ValueError, IndexError):
        return None, None
    r = con.execute("SELECT export_file FROM sessions WHERE export_file LIKE ?", (f"% - {tag}.csv",)).fetchone()
    group = pipeline._ibt_group_for(con, r["export_file"]) if r else None
    if not group or run > len(group):
        return None, None
    fl = group[run - 1]
    return fl, next((x for x in fl.laps if x["lap"] == lap), None)


def lap_conditions(con, ref_row: dict) -> dict:
    """Track temp (C) and fuel (l) of a lap: an .ibt lap from its lap summary, any other lap from its session
    row's track temp. Garage 61 laps of other drivers carry neither (None)."""
    out = {"temp_c": None, "fuel_l": None}
    lap_id = str(ref_row.get("lap_id") or "")
    if lap_id.startswith("ibt-"):
        _fl, l = _ibt_lap(con, lap_id)
        if l:
            out["temp_c"] = l.get("track_temp")
            out["fuel_l"] = l.get("fuel_level")
    if out["temp_c"] is None:
        sid = ref_row.get("session_id")
        if sid is None and lap_id:
            r = con.execute("SELECT session_id FROM laps WHERE lap_id=?", (lap_id,)).fetchone()
            sid = r["session_id"] if r else None
        if sid is not None:
            r = con.execute("SELECT track_temp FROM sessions WHERE id=?", (sid,)).fetchone()
            out["temp_c"] = r["track_temp"] if r else None
    out["temp_c"] = float(out["temp_c"]) if _fin(out["temp_c"]) else None
    out["fuel_l"] = float(out["fuel_l"]) if _fin(out["fuel_l"]) else None
    return out


def _session_wetness(group) -> int | None:
    """Most common TrackWetness over the session's .ibt files still on disk; None when unknown."""
    from . import ibt as ibt_mod
    vals = []
    for fl in group or []:
        if not Path(fl.path).exists():
            continue
        t = ibt_mod.read(fl.path)
        try:
            w = t.channel("TrackWetness")
            if w is not None:
                vals.append(np.asarray(w).astype(int))
        finally:
            t.close()
    return bk._mode(np.concatenate(vals)) if vals else None


def _ref_names(con, ref_row: dict, own_ref: bool) -> dict:
    from .report import local_label
    if not own_ref:
        name = str(ref_row.get("driver") or "the reference driver")
        return {"ref_label": f"{name}'s lap", "ref_noun": name, "ref_pos": f"{name}'s"}
    started = ref_row.get("started_at")
    if not started and ref_row.get("session_id") is not None:
        r = con.execute("SELECT started_at FROM sessions WHERE id=?", (ref_row["session_id"],)).fetchone()
        started = r["started_at"] if r else None
    day = local_label(started, "%b %d") if started else ""
    day = f"{day} " if day else ""
    if ref_row.get("is_previous_best"):
        return {"ref_label": f"your {day}previous best", "ref_noun": "your previous best",
                "ref_pos": "your previous best's"}
    return {"ref_label": f"your {day}PB", "ref_noun": "your PB", "ref_pos": "your PB's"}


def reference_conditions(con, session: dict, ref_row: dict, *, log=print) -> dict:
    """Conditions of this session and its reference lap.

    Returns ref_id, ref_kind ('own' or 'g61'), ref_label / ref_noun / ref_pos (wording), ref_lap_s, own_temp_c,
    ref_temp_c, own_wetness, ref_wetness, own_fuel_l, ref_fuel_l, and skip: None, or why the reference cannot be
    used (only a wetness difference; track temp never skips it). Never raises."""
    from . import pipeline
    c = {"ref_id": (ref_row or {}).get("lap_id"), "ref_kind": None, "ref_lap_s": (ref_row or {}).get("lap_time_s"),
         "own_temp_c": None, "ref_temp_c": None, "own_wetness": None, "ref_wetness": None, "own_fuel_l": None,
         "ref_fuel_l": None, "skip": None, "ref_label": "the reference",
         "ref_noun": "the reference", "ref_pos": "the reference's", "top_speed_own_kph": None,
         "top_speed_ref_kph": None}
    if not ref_row:
        c["skip"] = "no reference lap"
        return c
    try:
        own_ref = bk._same_rig(con, ref_row)
        c["ref_kind"] = "own" if own_ref else "g61"
        c.update(_ref_names(con, ref_row, own_ref))
        group = pipeline._ibt_group_for(con, (session or {}).get("export_file") or "")
        laps = [l for fl in group or [] for l in fl.laps if not l.get("pit_in") and not l.get("pit_out")]
        c["own_temp_c"] = _med(l.get("track_temp") for l in laps)
        if c["own_temp_c"] is None and _fin((session or {}).get("track_temp")):
            c["own_temp_c"] = float(session["track_temp"])
        c["own_fuel_l"] = _med(l.get("fuel_level") for l in laps)
        c["own_wetness"] = _session_wetness(group)
        if own_ref:
            lc = lap_conditions(con, ref_row)
            c["ref_temp_c"], c["ref_fuel_l"] = lc["temp_c"], lc["fuel_l"]
            c["ref_wetness"] = bk._ref_wetness(con, ref_row, log)
        c["skip"] = wetness_differs(c["own_wetness"], c["ref_wetness"])
    except Exception as e:
        log(f"Tips: conditions unknown for session {(session or {}).get('id')} ({type(e).__name__}: {e})")
    return c


def wetness_differs(wet_a, wet_b) -> str | None:
    """Why the reference cannot be used, or None: only a known TrackWetness difference. Track temp never counts."""
    if wet_a is not None and wet_b is not None and int(wet_a) != int(wet_b):
        return "the track wetness was different"
    return None


def temp_note(cond: dict) -> str | None:
    """Context line under a tip when this session's track temp and the reference lap's are more than
    TEMP_NOTE_DIFF_C apart. None when either is unknown (Garage 61 laps) or they are close. Never changes a score
    or a confidence level."""
    a, b = cond.get("own_temp_c"), cond.get("ref_temp_c")
    if not (_fin(a) and _fin(b)):
        return None
    d = float(a) - float(b)
    if abs(d) <= TEMP_NOTE_DIFF_C:
        return None
    return fill(TEMP_NOTE, {"d": _m(abs(d)), "warmer": "hotter" if d > 0 else "colder"})


# ---------------------------------------------------------------- coach rules on every clean lap

def _straight_spans(ref_zones: list[dict], length_m: float) -> list[tuple[float, float]]:
    """The longest straight on the reference lap: brake off of one zone to brake on of the next (wrapping), as
    one or two (start, end) metre spans."""
    zs = sorted(ref_zones or [], key=lambda z: z["brake_on_m"])
    if len(zs) < 1:
        return []
    best, span = -1.0, None
    for i, z in enumerate(zs):
        nxt = zs[(i + 1) % len(zs)]["brake_on_m"] + (length_m if i + 1 == len(zs) else 0.0)
        if nxt - z["brake_off_m"] > best:
            best, span = nxt - z["brake_off_m"], (z["brake_off_m"], nxt)
    a, b = span
    if a >= length_m:                         # brake off of a zone over the start/finish line
        a, b = a - length_m, b - length_m
    return [(a, b)] if b <= length_m else [(a, length_m), (0.0, b - length_m)]


def _top_in(dist, kph, spans) -> float | None:
    m = np.zeros(len(dist), dtype=bool)
    for a, b in spans:
        m |= (dist >= a) & (dist <= b)
    v = np.asarray(kph, dtype=float)[m]
    v = v[np.isfinite(v)]
    return float(v.max()) if v.size else None


def coach_lap_flags(con, session: dict, ref_row: dict, summary: dict, *, tracks_dir, track_length_m: float,
                    grid_points: int = 4000, prominence_kph: float = 6, spacing: int = 40, log=print) -> dict:
    """coach.corner_flags, wheel_flags and stability_flags on every clean lap of the session, each lap aligned on
    the official track length against the reference exactly as compare.build_compare does. Laps are read from the
    .ibt by row range. The corner map is only read: detected corners take the name and zone id of the saved entry
    within corners.MAP_MATCH_TOLERANCE; a corner with no entry gets a "Corner at <m> m" name and no zone id.

    Returns {"laps": {lap_key: {"flags": [Flag], "compared": {corner name: zone_id or None}}},
    "top_speed_own_kph", "top_speed_ref_kph" (longest straight of the reference lap), "skip_reason"}. Never raises."""
    out = {"laps": {}, "top_speed_own_kph": None, "top_speed_ref_kph": None, "skip_reason": None}
    try:
        _coach_lap_flags(con, session, ref_row, summary, out, tracks_dir=tracks_dir, track_length_m=track_length_m,
                         grid_points=grid_points, prominence_kph=prominence_kph, spacing=spacing)
    except Exception as e:
        log(f"Tips: coach rules per lap skipped for session {(session or {}).get('id')}: {type(e).__name__}: {e}")
        out["skip_reason"] = f"coach rules per lap failed: {type(e).__name__}: {e}"
    return out


def _coach_lap_flags(con, s, ref_row, summary, out, *, tracks_dir, track_length_m, grid_points, prominence_kph,
                     spacing) -> None:
    from . import align as al
    from . import corners as cn
    from . import ibt as ibt_mod
    from . import ibt_import
    from . import pipeline
    from . import stability as st
    from .compare import load_lap_cached
    from .loaders import drop_wrap, slug
    keys = list((summary or {}).get("clean_laps") or [])
    if not keys or not ref_row or not ref_row.get("source_file") or not Path(ref_row["source_file"]).exists():
        out["skip_reason"] = "no clean laps or no reference lap file"
        return
    group = pipeline._ibt_group_for(con, s.get("export_file") or "")
    if not group:
        out["skip_reason"] = "no .ibt file known for this session"
        return
    L = float(track_length_m)
    ref = load_lap_cached(ref_row["source_file"], ref_row["lap_time_s"])
    path = Path(tracks_dir) / f"{slug(s.get('track') or '')}.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    spans = _straight_spans(summary.get("ref_zones") or [], L)
    by_file: dict[str, list[tuple[str, dict]]] = {}
    for key in keys:
        m = _KEY.fullmatch(key)
        if not m or int(m[2]) > len(group):
            continue
        fl = group[int(m[2]) - 1]
        lap = next((x for x in fl.laps if x["lap"] == int(m[3])), None)
        if lap and Path(fl.path).exists():
            by_file.setdefault(fl.path, []).append((key, lap))
    ref_events, tops = None, []
    for fpath, items in by_file.items():
        t = ibt_mod.read(fpath)
        try:
            frames = [(key, lap, ibt_import.lap_frame(t, lap["start_idx"], lap["end_idx"])) for key, lap in items]
        finally:
            t.close()
        for key, lap, df in frames:
            me = drop_wrap(df)
            me["t"] = np.arange(len(me)) * float(lap["lap_time_s"]) / len(me)
            me["kph"] = me["Speed"] * 3.6
            aligned = al.align(me, ref, grid_points, track_length_m=L)
            corners = cn.detect_corners(aligned, prominence_kph, spacing)
            compared = {}
            for c in corners:
                match = min(saved, key=lambda e: abs(float(e["lap_pct"]) - c["lap_pct"]), default=None)
                if match and abs(float(match["lap_pct"]) - c["lap_pct"]) <= cn.MAP_MATCH_TOLERANCE:
                    c["name"] = str(match.get("name") or f"C{c['index'] + 1}")
                    compared[c["name"]] = match.get("zone_id")
                else:
                    c["name"] = f"Corner at {_m(c['lap_pct'] * L)} m"
                    compared[c["name"]] = None
            rows = cn.corner_metrics(aligned, corners)
            for r in rows:                      # text names the zone (sector and distance), the map name stays the key
                zid = compared.get(r["name"])
                if zid:
                    entry = next((e for e in saved if e.get("zone_id") == zid), None)
                    r["label"] = bk.zone_label(zid, user_name=bk._user_name((entry or {}).get("name")),
                                               corner_m=float((entry or {}).get("lap_pct", r["lap_pct"])) * L)
            if ref_events is None:
                ref_events = st.attach_corners(st.countersteer_events(ref), rows)
            stab = {"me": st.attach_corners(st.countersteer_events(me), rows), "ref": ref_events}
            flags = coach.corner_flags(rows, same_rig=bk._same_rig(con, ref_row)) + coach.wheel_flags(me, rows) + \
                coach.stability_flags(stab)
            out["laps"][key] = {"flags": flags, "compared": compared}
            if spans:
                tops.append(_top_in(aligned["dist_m"], aligned["me_kph"], spans))
                if out["top_speed_ref_kph"] is None:
                    out["top_speed_ref_kph"] = _top_in(aligned["dist_m"], aligned["ref_kph"], spans)
    out["top_speed_own_kph"] = _med(tops)


def coach_candidates(per_lap: dict) -> list[dict]:
    """coach.py flags over the clean laps as candidates. Only flags the old coach could surface: PRIORITY flags
    (FIX) and HABIT_FLAGS (STOP), at a corner. Per lap, a flag's seconds are its own severity_s on that lap (the
    largest when it fires more than once there, 0 when it does not fire); candidate seconds = the median over the
    clean laps where the corner was compared; repeat share = share of those laps where it fired. The text is the
    one from the fired lap whose seconds are closest to the median of the fired laps."""
    compared: dict[str, list[str]] = {}
    zone_of: dict[str, str | None] = {}
    fired: dict[tuple[str, str], dict[str, coach.Flag]] = {}
    for key, lap in (per_lap or {}).items():
        for name, zid in (lap.get("compared") or {}).items():
            compared.setdefault(name, []).append(key)
            zone_of[name] = zone_of.get(name) or zid
        for f in lap.get("flags") or []:
            if not f.corner or (f.id not in coach.PRIORITY and f.id not in coach.HABIT_FLAGS):
                continue
            cur = fired.setdefault((f.id, f.corner), {}).get(key)
            if cur is None or f.severity_s > cur.severity_s:
                fired[(f.id, f.corner)][key] = f
    out = []
    for (fid, corner), laps in fired.items():
        keys = compared.get(corner) or list(laps)
        secs = [max(float(laps[k].severity_s), 0.0) if k in laps else 0.0 for k in keys]
        fired_secs = [max(float(f.severity_s), 0.0) for f in laps.values()]
        mid = float(np.median(fired_secs))
        rep = min(laps.values(), key=lambda f: abs(max(float(f.severity_s), 0.0) - mid))
        zid = zone_of.get(corner)
        eligible = bool(zid and bk._ZONE_ID.fullmatch(str(zid)))
        kinds = [k for k, ok in (("FIX", fid in coach.PRIORITY), ("STOP", fid in coach.HABIT_FLAGS)) if ok]
        out.append({"source": "coach", "id": f"coach:{fid}", "flag": fid, "metric": None,
                    "zone_id": zid if eligible else corner, "corner": corner, "tip_eligible": eligible,
                    "kinds": kinds, "phase": "coach", "phase_s": float(np.median(secs)),
                    "repeat_share": len(laps) / len(keys), "laps": len(keys), "laps_fired": len(laps),
                    "spread_ok": True, "measure": "coach_share", "unit": "share",
                    "own_value": len(laps) / len(keys), "target_value": 0.0, "direction": "down",
                    "flag_text": rep.text, "flag_evidence": dict(rep.evidence), "map_corner": corner})
    return out


# ---------------------------------------------------------------- braking candidates

def _laps_by_zone(summary: dict) -> dict[str, dict[str, dict]]:
    by: dict[str, dict[str, dict]] = {}
    for key, zs in ((summary or {}).get("zones") or {}).items():
        for z in zs:
            by.setdefault(z["zone_id"], {})[key] = z
    return by


def _net_losses(summary: dict) -> dict[str, dict[str, float]]:
    """{zone_id: {lap_key: net loss}}: own time minus reference time from the own brake on to the end of the exit
    (own min-speed point plus EXIT_AFTER_APEX_M, or the next zone's brake on on that lap if sooner), read from the
    same sample clocks as the phase losses. A zone dict that already carries loss_net_s keeps it."""
    from . import distance as ds
    clocks = (summary or {}).get("_clocks") or {}
    dist, cref, cown = clocks.get("dist"), clocks.get("ref"), clocks.get("own") or {}
    out: dict[str, dict[str, float]] = {}
    for key, zs in ((summary or {}).get("zones") or {}).items():
        zs = sorted(zs, key=lambda z: z["brake_on_m"])
        for i, z in enumerate(zs):
            if _fin(z.get("loss_net_s")):
                out.setdefault(z["zone_id"], {})[key] = float(z["loss_net_s"])
                continue
            if dist is None or cref is None or key not in cown:
                continue
            end = z["min_speed_m"] + EXIT_AFTER_APEX_M
            if i + 1 < len(zs):
                end = min(end, zs[i + 1]["brake_on_m"])
            if max(z["brake_off_m"], z["min_speed_m"]) > float(dist[-1]):    # over the start/finish line
                end = min(end, zs[0]["brake_on_m"] + float(dist[-1] - dist[0]))
            else:
                end = min(end, float(dist[-1]))
            out.setdefault(z["zone_id"], {})[key] = ds.phase_time_loss_s(dist, cown[key], cref, z["brake_on_m"], end)
    return out


def zone_losses(summary: dict) -> dict[str, dict]:
    """Per zone, medians over the clean laps: brake, entry, brake_entry and net (seconds, positive = own slower)."""
    net = _net_losses(summary)
    out = {}
    for zid, laps in _laps_by_zone(summary).items():
        b = {k: z.get("loss_brake_s") for k, z in laps.items()}
        e = {k: z.get("loss_entry_s") for k, z in laps.items()}
        be = [(b[k] or 0.0) + (e[k] or 0.0) for k in laps if _fin(b[k])]
        out[zid] = {"brake": _med(b.values()), "entry": _med(e.values()), "brake_entry": _med(be),
                    "net": _med((net.get(zid) or {}).values())}
    return out


def straights(summary: dict, length_m: float | None = None) -> dict[str, float]:
    """{zone_id: metres from the zone's min-speed point to the next zone's brake on} on the reference lap."""
    zs = sorted((summary or {}).get("ref_zones") or [], key=lambda z: z["brake_on_m"])
    L = float(length_m or (summary or {}).get("track_length_m") or 0.0)
    out = {}
    for i, z in enumerate(zs):
        nxt = zs[(i + 1) % len(zs)]["brake_on_m"] + (L if i + 1 == len(zs) else 0.0)
        out[z["zone_id"]] = max(0.0, nxt - z["min_speed_m"])
    return out


def direction_of(measure, own, target) -> str | None:
    """Which way the tip asks the value to move: 'down' or 'up'. Upper-bound measures (ABS share, lock-up and
    cliff shares, scatter, coach shares) are always 'down', whatever the reference did. Stored with the tip, so
    follow-through judges the move the tip asked for."""
    if measure in UPPER_BOUND_MEASURES:
        return "down"
    if _fin(own) and _fin(target) and float(target) != float(own):
        return "down" if float(target) < float(own) else "up"
    return None


_MEASURE_UNIT = {"brake_on_m": "m", "overlap_m": "m", "brake_off_to_min_m": "m", "release_m": "m",
                 "brake_on_sd_m": "m", "rise_s": "s", "abs_share": "share", "cliff_share": "share",
                 "lockup_share": "share", "coach_share": "share"}


def tolerance_for(measure, unit, own, target) -> float:
    """The tolerance follow-through uses for one tip: the usual one for its measure (TOLERANCE, or 5% of the target
    for peak), but never more than half the move the tip asks for (own to target), rounded down to TOLERANCE_STEP.
    Staying at your own value is then always further from the target than the tolerance, so it never passes.
    Works the same for tips stored before this rule (it needs only the stored own and target values)."""
    if measure == "peak":
        base = PEAK_TOLERANCE_FRAC * abs(float(target)) if _fin(target) else 0.0
    else:
        base = float(TOLERANCE.get(measure, 0.0))
    if _fin(own) and _fin(target):
        base = min(base, TOLERANCE_MAX_SHARE_OF_MOVE * abs(float(own) - float(target)))
    step = TOLERANCE_STEP.get(unit or _MEASURE_UNIT.get(measure) or "m", 0.1)
    return round(np.floor(base / step + 1e-9) * step, 6)


def _num1(x: float) -> str:
    """At most one decimal, none when whole: 2.2, 5, 47.5."""
    return f"{float(x):.1f}".removesuffix(".0")


def check_data(measure, unit, target, own=None) -> dict:
    """{tgt, tol, lim} for a tip's check sentence, in the tip's units: the target, the tolerance follow-through
    uses (tolerance_for, so the sentence and the check always agree), and target plus tolerance (the most an
    upper-bound measure may be to count as done)."""
    if not _fin(target):
        return {"tgt": "", "tol": "", "lim": ""}
    target = float(target)
    tol = tolerance_for(measure, unit, own, target)
    if measure == "peak":
        if unit == "brake":
            return {"tgt": f"{_m(target * 100)}%", "tol": f"{_num1(tol * 100)} points", "lim": f"{_m(target * 100)}%"}
        return {"tgt": f"{_m(target)} bar", "tol": f"{_num1(tol)} bar", "lim": f"{_m(target)} bar"}
    if unit == "share":
        return {"tgt": _num1(target * 100), "tol": _num1(tol * 100), "lim": _num1((target + tol) * 100)}
    if unit == "s":
        return {"tgt": _s2(target), "tol": _s2(tol), "lim": _s2(target + tol)}
    return {"tgt": _m(target), "tol": _num1(tol), "lim": _num1(target + tol)}


# which template's check sentence a stored tip gets, by its measure (and direction where two read differently)
_CHECK_VARIANT = {("brake_on_m", "up"): "brake_point_early", ("brake_on_m", "down"): "brake_point_late",
                  ("peak", "up"): "underbraking", ("peak", "down"): "overbraking", "rise_s": "rise_time",
                  "abs_share": "abs", "cliff_share": "release_cliff", "release_m": "release_short",
                  "brake_off_to_min_m": "trail_early_off", "overlap_m": "trail_overlap", "brake_on_sd_m": "scatter",
                  "lockup_share": "lockup_wheel"}


def check_sentence(measure, unit, own, target, direction=None) -> str | None:
    """The check sentence for a tip from its measure, unit, own and target values, the same sentence its wording
    template gives when the tip is made. None when it cannot be built."""
    if not (_fin(own) and _fin(target)):
        return None
    direction = direction or direction_of(measure, own, target)
    data = check_data(measure, unit, target, own)
    if measure == "coach_share":
        return fill(COACH_CHECK, data)
    variant = _CHECK_VARIANT.get((measure, direction)) or _CHECK_VARIANT.get(measure)
    if not variant:
        return None
    return fill(TEMPLATES[variant]["check"], dict(data, t=_m(abs(float(own) - float(target)))))


def restated(tip: dict, summary: dict | None, old_value=None) -> dict:
    """A stored tip as this session shows it: the zone label of this session (labels name the corner's map
    position, so an older label with a brake point in it is replaced) and its check sentence rebuilt with today's
    tolerance rule, so a repeated tip and its follow-through line say exactly what is checked. Pure."""
    t = dict(tip)
    new = ((summary or {}).get("labels") or {}).get(t.get("zone_id"))
    old = t.get("label")
    if new and old and new != old:
        t["text"] = str(t.get("text") or "").replace(old, new)
        t["short_text"] = str(t.get("short_text") or "").replace(old, new)
        t["label"] = new
    own = old_value if _fin(old_value) else t.get("own_value")
    sent = check_sentence(t.get("measure"), t.get("unit"), own, t.get("target_value"), t.get("direction"))
    text = str(t.get("text") or "")
    i = text.rfind("The next report checks")
    if sent and i >= 0:
        t["text"] = _clean_text(text[:i] + sent)
    return t


def _spread_ok(delta, sd) -> bool:
    """Brief 6.4 spread rule: a delta smaller than your own lap-to-lap SD is not a tip."""
    return not (_fin(delta) and _fin(sd) and abs(float(delta)) < float(sd))


def braking_candidates(summary: dict, *, halfway: bool = False) -> list[dict]:
    """Every braking metric whose tip condition holds, per zone, as a candidate with its seconds (brief 6.3: braking
    plus entry for 1, braking for 2 to 5, entry for 6 and 7), repeat share, spread check, the value checked next
    session (own and target, absolute) and the numbers its wording needs. halfway: the reference is much faster,
    so the target is halfway to it."""
    metrics = (summary or {}).get("metrics") or {}
    labels = (summary or {}).get("labels") or {}
    losses = zone_losses(summary)
    lap_zones = _laps_by_zone(summary)
    ref_by = {z["zone_id"]: z for z in (summary or {}).get("ref_zones") or []}
    out = []

    def target_of(own, ref):
        if not (_fin(own) and _fin(ref)):
            return ref
        return own + (ref - own) / 2.0 if halfway else ref

    for zid, m in metrics.items():
        lz = losses.get(zid, {})
        label = labels.get(zid) or bk.zone_label(zid)
        ref_z = ref_by.get(zid) or {}
        own_min = _med(z.get("min_speed_kph") for z in lap_zones.get(zid, {}).values())
        slower_kph = (ref_z.get("min_speed_kph") - own_min) if _fin(own_min) and _fin(ref_z.get("min_speed_kph")) \
            else None

        def cand(cid, repeat, spread_ok, measure, own, target, variant, data):
            metric, kind, phase, _meas = BRAKING[cid]
            c = {"source": "braking", "id": cid, "flag": None, "metric": metric, "zone_id": zid, "corner": label,
                 "tip_eligible": bool(m.get("tip_eligible")), "kinds": [kind], "phase": phase,
                 "phase_s": lz.get(phase), "net_s": lz.get("net"), "repeat_share": repeat, "laps": m.get("laps"),
                 "spread_ok": spread_ok, "measure": measure, "unit": None, "own_value": own,
                 "target_value": target, "direction": direction_of(measure, own, target), "variant": variant,
                 "data": dict(data, corner=label)}
            out.append(c)
            return c

        e = m.get("brake_point") or {}
        if e.get("holds"):
            own, ref, d = e["own_median"], e["ref"], e["delta"]
            tgt = target_of(own, ref)
            variant = "brake_point_early" if d < 0 else (
                "brake_point_late_slow" if _fin(slower_kph) and slower_kph >= 1 else "brake_point_late")
            cand("brake_point", e.get("repeat_share"), _spread_ok(d, e.get("own_sd")), "brake_on_m", own, tgt, variant,
                 {"d": _m(abs(d)), "t": _m(abs(tgt - own)), "k": _m(slower_kph or 0)})["unit"] = "m"
        e = m.get("peak") or {}
        unit = e.get("unit") or "brake"
        fmt = (lambda x: f"{_m(x * 100)}%") if unit == "brake" else (lambda x: f"{_m(x)} bar")
        for cid, sub in (("underbraking", e.get("underbraking") or {}), ("overbraking", e.get("overbraking") or {})):
            if sub.get("holds") and _fin(e.get("own_median")) and _fin(e.get("ref")):
                c = cand(cid, sub.get("repeat_share"), _spread_ok(e.get("delta"), e.get("own_sd")), "peak",
                         e["own_median"], target_of(e["own_median"], e["ref"]), cid,
                         {"own": fmt(e["own_median"]), "refv": fmt(e["ref"]), "k": _m(slower_kph or 0)})
                c["unit"] = unit
        e = m.get("rise_time") or {}
        if e.get("holds") and _fin(e.get("own_median")) and _fin(e.get("ref")):
            cand("rise_time", e.get("repeat_share"), _spread_ok(e.get("delta"), e.get("own_sd")), "rise_s",
                 e["own_median"], target_of(e["own_median"], e["ref"]), "rise_time",
                 {"own": _s2(e["own_median"]), "refv": _s2(e["ref"])})["unit"] = "s"
        e = m.get("abs") or {}
        if e.get("holds") and _fin(e.get("own_median")):
            # the tip always says ease the first hit, so the target is always under your own share: the
            # reference's share when it is lower, else just under the tip threshold (a Garage 61 driver who uses
            # more ABS than you never turns it into a "use more ABS" check)
            ref = e.get("ref") if _fin(e.get("ref")) and e["ref"] < e["own_median"] \
                else bk.ABS_SHARE_TIP - TOLERANCE["abs_share"]
            cand("abs", e.get("repeat_share"), _spread_ok(e.get("delta"), e.get("own_sd")), "abs_share",
                 e["own_median"], target_of(e["own_median"], ref), "abs",
                 {"share": _m(e["own_median"] * 100)})["unit"] = "share"
        e = m.get("trail") or {}
        if e.get("holds"):
            bo = e.get("brake_off_to_min") or {}
            mo, ro = e.get("own_median"), e.get("ref")
            low = _fin(mo) and _fin(ro) and mo < bk.TRAIL_OVERLAP_FRAC * ro and _fin(e.get("loss_s")) \
                and e["loss_s"] >= bk.TRAIL_LOSS_S
            if low:
                tgt = target_of(mo, ro)
                cand("trail", e.get("repeat_share"), _spread_ok(e.get("delta"), e.get("own_sd")), "overlap_m", mo, tgt,
                     "trail_overlap", {"own": _m(mo), "refv": _m(ro), "t": _m(abs(tgt - mo))})["unit"] = "m"
            elif _fin(bo.get("delta")):
                own, ref = bo["own_median"], bo["ref"]
                tgt = target_of(own, ref)
                cand("trail", e.get("repeat_share"), _spread_ok(bo["delta"], bo.get("own_sd")), "brake_off_to_min_m",
                     own, tgt, "trail_early_off", {"d": _m(abs(bo["delta"])), "t": _m(abs(own - tgt))})["unit"] = "m"
        e = m.get("release") or {}
        if e.get("holds"):
            rr = e.get("ref")
            mm = _m(rr if _fin(rr) else RELEASE_DEFAULT_M)
            if (e.get("cliff_share") or 0) >= bk.REPEAT_SHARE:
                pk = (m.get("peak") or {})
                p = f"{_m(pk['own_median'] * 100)}%" if pk.get("unit") == "brake" and _fin(pk.get("own_median")) \
                    else "full pressure"
                cand("release", e.get("cliff_share"), True, "cliff_share", e["cliff_share"], 0.0, "release_cliff",
                     {"p": p, "m": mm})["unit"] = "share"
            elif _fin(e.get("own_median")) and _fin(rr):
                cand("release", e.get("repeat_share"), _spread_ok(e.get("delta"), e.get("own_sd")), "release_m",
                     e["own_median"], target_of(e["own_median"], rr), "release_short",
                     {"own": _m(e["own_median"]), "refv": _m(rr), "m": mm})["unit"] = "m"
        e = m.get("lockup") or {}
        if e.get("holds"):
            proxy = "proxy" in (e.get("methods") or [])
            n_eval = sum(1 for v in (e.get("per_lap") or {}).values() if v is not None)
            c = cand("lockup", e.get("repeat_share"), True, "lockup_share", e.get("repeat_share"), 0.0,
                     "lockup_proxy" if proxy else "lockup_wheel", {"n": e.get("laps_flagged"), "laps": n_eval})
            c["unit"], c["proxy"] = "share", proxy
        e = m.get("scatter") or {}
        if e.get("holds"):
            c = cand("scatter", 1.0, True, "brake_on_sd_m", e.get("own_sd"), bk.SCATTER_SD_M, "scatter",
                     {"sd": f"{float(e.get('own_sd')):.1f}"})   # one decimal, so it never reads as the 8 m target
            c["unit"] = "m"
            if _fin(c["phase_s"]):
                c["phase_s"] = max(0.0, c["phase_s"])
    return out


# ---------------------------------------------------------------- confidence, ranking, wording

def _metric_evaluable(m: dict | None, metric: str) -> bool:
    if not m:
        return False
    if metric == "peak":
        e = m.get("peak") or {}
        return _fin(e.get("ref")) and _fin(e.get("own_median"))
    if metric == "lockup":
        return any(v is not None for v in ((m.get("lockup") or {}).get("per_lap") or {}).values())
    return False


def confidence(c: dict, cond: dict, clean_count: int | None) -> tuple[str, list[str]]:
    """Brief 6.4: start at high, drop one level per failed check. Returns (level, reasons)."""
    drop, reasons = 0, []
    own_ref = cond.get("ref_kind") == "own"
    if not own_ref:
        if c["id"] in BRAKE_POINT_TIPS:
            fo, fr = cond.get("own_fuel_l"), cond.get("ref_fuel_l")
            if not (_fin(fo) and _fin(fr)):
                drop += 1
                reasons.append("fuel load of the reference unknown")
            elif abs(fo - fr) > FUEL_GAP_L:
                drop += 1
                reasons.append(f"fuel loads {_m(abs(fo - fr))} l apart")
            to, tr = cond.get("top_speed_own_kph"), cond.get("top_speed_ref_kph")
            if _fin(to) and _fin(tr) and tr > 0 and abs(to - tr) / tr * 100 > SETUP_TOP_SPEED_PCT:
                drop += 1
                reasons.append(f"top speed on the longest straight differs by {abs(to - tr) / tr * 100:.1f}% "
                               f"(setup or tow)")
    else:
        reasons.append("reference is your own lap: fuel and setup checks skipped")
    if clean_count in FEW_CLEAN_LAPS:
        drop += 1
        reasons.append(f"only {clean_count} clean laps")
    if cond.get("halfway"):
        reasons.append(f"reference is {cond['faster_pct']:.1f}% faster than your settled median lap, so the target "
                       f"is set halfway")
    level = LEVELS[min(drop, 2)]
    if c["id"] == "lockup" and c.get("proxy"):
        level = "low"
        reasons.append("lock-up proxy is always low")
    elif c["id"] in ("lockup", "coach:lockup"):
        reasons.append("lock-up seen directly in the wheel speeds, so no extra drop")
    return level, reasons


def _against(cond: dict) -> str:
    t = cond.get("ref_temp_c")
    data = {"ref_label": cond.get("ref_label") or "the reference", "temp": _m(t) if _fin(t) else ""}
    return fill(AGAINST if _fin(t) else AGAINST_NO_TEMP, data)


def word(c: dict, cond: dict) -> tuple[str, str]:
    """(text, short text) of a candidate at its confidence level."""
    against = _against(cond)
    level = c.get("confidence") or "high"
    if c["source"] == "braking":
        data = dict(c["data"], ref=cond.get("ref_noun") or "the reference",
                    ref_pos=cond.get("ref_pos") or "the reference's", s=_s2(c.get("seconds") or 0.0),
                    **check_data(c.get("measure"), c.get("unit"), c.get("target_value"), c.get("own_value")))
        return tip_text(c["variant"], data, level, against)
    text = c.get("flag_text") or ""
    if cond.get("ref_kind") == "own":
        text = coach.relabel(text, cond.get("ref_noun") or "your PB", "PB")
    parts = [against, f"{c['corner']}: {text}"]
    if level != "high":
        parts.append(TRY_SUFFIX.format(level=level))
    parts.append(fill(COACH_CHECK, check_data(c.get("measure"), c.get("unit"), c.get("target_value"),
                                              c.get("own_value"))))
    title = coach._FIX_TITLES.get(c["flag"]) or c["flag"].replace("_", " ")
    short = f"{title[0].lower()}{title[1:]} at {c['corner']}"
    return _clean_text(" ".join(parts)), _clean_text(short)


def _evidence_line(c: dict) -> str:
    what = c["id"].split(":", 1)[-1].replace("_", " ")
    secs = f", {_s2(c['phase_s'])} s" if _fin(c.get("phase_s")) else ""
    rep = f", on {_m((c.get('repeat_share') or 0) * 100)}% of clean laps" if _fin(c.get("repeat_share")) else ""
    return f"Also seen here: {what}{secs}{rep}."


def rank(cands: list[dict], summary: dict, cond: dict) -> list[dict]:
    """Brief 6.3 ranking with both sources competing. Sets on every candidate: kept, why, root, confidence, reasons,
    seconds (phase seconds, capped at max(net, 0) when NET_LOSS_CAP), capped, score and evidence. Returns them
    ordered by score (kept first)."""
    metrics = (summary or {}).get("metrics") or {}
    losses = zone_losses(summary)
    clean = (summary or {}).get("clean_count")
    for c in cands:
        c.update(kept=False, why=None, root=False, confidence=None, reasons=[], seconds=None, capped=False,
                 score=None, evidence=[])
        if c["source"] == "coach":
            c["net_s"] = (losses.get(c["zone_id"]) or {}).get("net")
    # 1. what can be a tip at all
    live = []
    for c in cands:
        m = metrics.get(c["zone_id"])
        if c["source"] == "coach" and (c.get("repeat_share") or 0.0) < MIN_REPEAT_SHARE:
            c["why"] = (f"fired on {c.get('laps_fired')} of {c.get('laps')} clean laps (under {MIN_REPEAT_SHARE}), "
                        f"so it does not hold")
        elif not c["tip_eligible"]:
            c["why"] = "zone has no corner map id, so it is never a tip"
        elif not c["spread_ok"]:
            c["why"] = "delta is smaller than your own lap-to-lap SD"
        elif c["id"] == "coach:overbraking" and cond.get("ref_kind") == "g61":
            c["why"] = COACH_PEDAL_SKIP
        elif c["id"] == "coach:overbraking" and _metric_evaluable(m, "peak"):
            c["why"] = "covered by braking metric 3 at this zone"
        elif c["id"] == "coach:lockup" and _metric_evaluable(m, "lockup"):
            c["why"] = "covered by braking metric 5 at this zone"
        else:
            live.append(c)
    # 2. one root cause per zone; lower items there become evidence
    by_zone: dict[str, list[dict]] = {}
    for c in live:
        by_zone.setdefault(c["zone_id"], []).append(c)
    roots = []
    for zid, cs in by_zone.items():
        cs.sort(key=lambda c: ROOT_ORDER.index(c["id"]) if c["id"] in ROOT_ORDER else len(ROOT_ORDER))
        root = cs[0]
        root["root"] = True
        for x in cs[1:]:
            x["why"] = f"evidence for {root['id']} at this zone (one root cause per zone)"
            root["evidence"].append(_evidence_line(x))
        roots.append(root)
    # 3. confidence, seconds, score, drops
    for c in roots:
        c["confidence"], c["reasons"] = confidence(c, cond, clean)
        sec = c.get("phase_s")
        if NET_LOSS_CAP and _fin(sec) and _fin(c.get("net_s")) and sec > max(c["net_s"], 0.0):
            sec, c["capped"] = max(c["net_s"], 0.0), True
        c["seconds"] = sec if _fin(sec) else 0.0
        rep = c.get("repeat_share") if _fin(c.get("repeat_share")) else 0.0
        c["score"] = c["seconds"] * rep * CONF_WEIGHT[c["confidence"]]
        if rep < MIN_REPEAT_SHARE:
            c["why"] = f"repeat share {rep:.2f} is under {MIN_REPEAT_SHARE}"
        elif c["id"] != "scatter" and c["score"] < MIN_SCORE_S:
            c["why"] = f"scores {c['score']:.3f} s, under {MIN_SCORE_S} s"
        else:
            c["kept"] = True
            c["why"] = "kept"
    return sorted(cands, key=lambda c: (not c["kept"], -(c["score"] or 0.0)))


def _top(cands: list[dict], kind: str, straight: dict[str, float], exclude=None) -> dict | None:
    pool = [c for c in cands if c["kept"] and kind in c["kinds"] and c is not exclude]
    good = [c for c in pool if c["confidence"] != "low"]
    pool = good or pool                       # low confidence only when nothing else qualifies
    if not pool:
        return None
    best = max(c["score"] for c in pool)
    ties = [c for c in pool if c["score"] >= best - TIE_S]
    return max(ties, key=lambda c: (straight.get(c["zone_id"], 0.0), c["score"]))


def _pick_item(c: dict, cond: dict, role: str) -> dict:
    text, short = word(c, cond)
    return {"role": role, "text": text, "short": short, "confidence": c["confidence"], "reasons": c["reasons"],
            "evidence": c["evidence"], "zone_id": c["zone_id"], "label": c["corner"], "source": c["source"],
            "metric": c["id"], "seconds": c["seconds"], "phase_s": c.get("phase_s"), "net_s": c.get("net_s"),
            "repeat_share": c.get("repeat_share"), "score": c["score"], "measure": c.get("measure"),
            "unit": c.get("unit"), "own_value": c.get("own_value"), "target_value": c.get("target_value"),
            "direction": c.get("direction"), "phase": c.get("phase"), "repeat": False, "tip_id": None,
            "note": temp_note(cond)}


def _result(cond: dict | None) -> dict:
    return {"fix": None, "stop": None, "follow_through": [], "lines": [], "candidates": [], "notes": [],
            "reason": None, "conditions": cond or {}, "ref_id": (cond or {}).get("ref_id"), "computed": False,
            "coach_ran": False}


def pick(con, session: dict, ref_row: dict | None, zones_summary: dict | None, coach_candidates: list[dict] | None,
         *, conditions: dict, compute_old=None, log=print) -> dict:
    """FIX and STOP for one session, plus follow-through lines for last session's tips. Never raises; writes nothing.

    zones_summary: braking.session_zones output for this session against ref_row. coach_candidates: the
    coach_candidates() list (may be empty), or None when the coach rules did not run on every clean lap (then a
    stored coach tip is not judged; conditions["coach_skip"] says why). conditions: reference_conditions() output (plus top speeds). When
    conditions["skip"] is set (track wetness differs) the reference is not used for tips, but follow-through still
    runs on this session's own values. compute_old(session_id): optional, returns a session_zones summary of an older session (used only
    when a stored tip lacks its own value).

    Returns {fix, stop, follow_through (checks, lines first), lines, candidates (all, with kept and why), notes,
    reason (why there is no pick), conditions, ref_id, computed (True when FIX and STOP were really worked out
    from this session, braking and coach rules both; only then may a rebuilt report drop a stored tip row),
    coach_ran}. fix and stop carry text, short, confidence, reasons,
    evidence, zone_id, label, source, metric, seconds, phase_s, net_s, repeat_share, score, repeat, tip_id and note
    (the plain track temp line shown under the tip, or None; context only)."""
    cond = dict(conditions or {})
    out = _result(cond)
    try:
        return _pick(con, session, ref_row, zones_summary or {}, coach_candidates, cond, out, compute_old, log)
    except Exception as e:
        log(f"Tips skipped for session {(session or {}).get('id')}: {type(e).__name__}: {e}")
        out["reason"] = f"tips failed: {type(e).__name__}: {e}"
        return out


def _pick(con, session, ref_row, summary, coach_cands, cond, out, compute_old, log) -> dict:
    settled, ref_s = summary.get("settled_median_s"), cond.get("ref_lap_s") or (ref_row or {}).get("lap_time_s")
    cond["faster_pct"] = (settled - ref_s) / settled * 100 if _fin(settled) and _fin(ref_s) and settled > 0 else None
    cond["halfway"] = bool(_fin(cond["faster_pct"]) and cond["faster_pct"] > FAST_REF_PCT)
    out["conditions"] = cond
    picks_allowed = True
    if cond.get("skip"):
        out["reason"] = fill(REF_SKIPPED, {"why": cond["skip"] + f" on {cond.get('ref_label') or 'the reference'}"})
        out["notes"].append(out["reason"])
        picks_allowed = False
    elif summary.get("skip_reason"):
        out["reason"] = f"no braking data: {summary['skip_reason']}"
        picks_allowed = False
    elif summary.get("laps_needed"):
        out["reason"] = fill(NOT_ENOUGH_LAPS, {"n": summary.get("clean_count") or 0})
        out["notes"].append(out["reason"])
        picks_allowed = False
    cands = []
    out["coach_ran"] = coach_cands is not None
    if picks_allowed:
        labels = summary.get("labels") or {}
        coach_own = [dict(c) for c in coach_cands or []]
        for c in coach_own:                    # mapped corners use the zone's label, never the map's C<n> name
            if c["tip_eligible"]:
                c["corner"] = labels.get(c["zone_id"]) or bk.zone_label(c["zone_id"])
        cands = braking_candidates(summary, halfway=cond["halfway"]) + coach_own
        cands = rank(cands, summary, cond)
        out["candidates"] = cands
        straight = straights(summary)
        fix = _top(cands, "FIX", straight)
        stop = _top(cands, "STOP", straight, exclude=fix)
        out["fix"] = _pick_item(fix, cond, "FIX") if fix else None
        out["stop"] = _pick_item(stop, cond, "STOP") if stop else None
        if not fix and not stop:
            out["reason"] = "no candidate qualifies"
        out["computed"] = coach_cands is not None
    # follow-through: lines first, a repeated tip replaces the new one in its role (brief 6.3 step 8)
    if con is not None and session:
        checks = follow_through(con, session, summary, coach_cands, cond, compute_old=compute_old, log=log)
        out["follow_through"] = checks
        out["lines"] = [c["line"] for c in checks]
        for chk in checks:
            if not chk.get("repeat"):
                continue
            role = "fix" if chk["role"] == "FIX" else "stop"
            if chk["outcome"] == "not_judged" and out[role] and not out[role].get("repeat"):
                continue                      # carried to the next session, but never hides a fresh pick
            fresh = next((c for c in cands if c.get("kept") and c["zone_id"] == chk["zone_id"]
                          and c["id"] == chk["metric"]), None) if chk["outcome"] == "moving" else None
            item = _pick_item(fresh, cond, chk["role"]) if fresh else {
                "role": chk["role"], "text": chk["tip_text"], "short": chk["short"], "confidence": chk["confidence"],
                "reasons": ["repeated from last session"], "evidence": [], "zone_id": chk["zone_id"],
                "label": chk["label"], "source": chk["source"], "metric": chk["metric"], "seconds": None,
                "phase_s": None, "net_s": None, "repeat_share": None, "score": None, "measure": chk["measure"],
                "unit": chk["unit"], "own_value": None, "target_value": None, "direction": chk.get("direction"),
                "phase": chk["phase"], "note": temp_note(cond)}
            item.update(repeat=True, tip_id=chk["tip_id"])
            other = "stop" if role == "fix" else "fix"
            if out[other] and out[other].get("zone_id") == item["zone_id"] and not out[other].get("repeat"):
                out[other] = None             # never the same zone twice
            out[role] = item
    return out


# ---------------------------------------------------------------- follow-through (brief 6.5 plus Ethan's changes)

def _now_value(tip: dict, summary: dict, coach_cands: list[dict]) -> float | None:
    """This session's own value of the tip's measure at its zone (absolute, so the reference does not matter)."""
    zid, meas = tip["zone_id"], tip.get("measure")
    if meas == "coach_share":
        flag = str(tip["metric"]).split(":", 1)[-1]
        hit = next((c for c in coach_cands or [] if c["zone_id"] == zid and c.get("flag") == flag), None)
        if hit:
            return float(hit["repeat_share"])
        return 0.0 if zid in ((summary or {}).get("metrics") or {}) else None
    m = ((summary or {}).get("metrics") or {}).get(zid)
    if not m:
        return None
    pick_ = {"brake_on_m": ("brake_point", "own_median"), "rise_s": ("rise_time", "own_median"),
             "peak": ("peak", "own_median"), "abs_share": ("abs", "own_median"), "overlap_m": ("trail", "own_median"),
             "release_m": ("release", "own_median"), "cliff_share": ("release", "cliff_share"),
             "lockup_share": ("lockup", "repeat_share"), "brake_on_sd_m": ("brake_point", "own_sd")}
    if meas == "brake_off_to_min_m":
        v = ((m.get("trail") or {}).get("brake_off_to_min") or {}).get("own_median")
    elif meas in pick_:
        a, b = pick_[meas]
        v = (m.get(a) or {}).get(b)
    else:
        v = None
    return float(v) if _fin(v) else None


def _now_loss(tip: dict, summary: dict, coach_cands: list[dict]) -> float | None:
    if tip.get("phase") == "coach":
        flag = str(tip["metric"]).split(":", 1)[-1]
        hit = next((c for c in coach_cands or [] if c["zone_id"] == tip["zone_id"] and c.get("flag") == flag), None)
        return float(hit["phase_s"]) if hit else 0.0
    return (zone_losses(summary).get(tip["zone_id"]) or {}).get(tip.get("phase") or "brake")


def _old_value(con, tip: dict, compute_old) -> float | None:
    """The tip's own value when it was shown: the stored value, else the old session's stored brake_zones rows,
    else computed on demand from its .ibt (compute_old). None when none of these work (the .ibt is gone)."""
    if _fin(tip.get("own_value")):
        return float(tip["own_value"])
    from . import db
    field = tip.get("measure")
    if field in ("brake_on_m", "rise_s", "peak", "abs_share", "overlap_m", "release_m", "brake_off_to_min_m"):
        rows = [r for r in db.brake_zones(con, session_id=tip["session_id"], ref_lap_id=tip.get("ref_id"))
                if r["zone_id"] == tip["zone_id"]]
        v = _med(r.get(field) for r in rows)
        if v is not None:
            return v
    if compute_old is None:
        return None
    old = compute_old(tip["session_id"]) or {}
    if old.get("skip_reason"):
        return None
    return _now_value(tip, old, [])


def _moved_text(tip: dict, delta: float) -> str:
    unit = tip.get("unit")
    if unit == "s":
        return f"{_s2(abs(delta))} s"
    if unit in ("share", "brake"):
        return f"{_m(abs(delta) * 100)} points"
    if unit == "bar":
        return f"{_m(abs(delta))} bar"
    return f"{_m(abs(delta))} m"


def _not_judged_why(tip: dict, summary: dict, coach_cands: list[dict] | None, cond: dict) -> str | None:
    """Why this session cannot judge a stored tip, or None. Fewer than MIN_FOLLOW_LAPS clean laps; a coach tip when
    the coach rules did not run on every clean lap or the reference lap changed; a peak tip when the reference lap
    changed (pedal travel and bar are never compared with each other)."""
    n = (summary or {}).get("clean_count")
    if n is not None and int(n) < MIN_FOLLOW_LAPS:
        return fill(NOT_JUDGED_LAPS, {"n": int(n), "s": "" if int(n) == 1 else "s", "need": MIN_FOLLOW_LAPS})
    if tip.get("measure") == "coach_share" and coach_cands is None:
        return fill(NOT_JUDGED_COACH, {"why": cond.get("coach_skip") or "not run"})
    ref_changed = tip.get("ref_id") and cond.get("ref_id") and tip["ref_id"] != cond["ref_id"]
    if tip.get("measure") == "coach_share" and ref_changed:
        return NOT_JUDGED_COACH_REF          # coach shares are fired against the reference, so not comparable (#3)
    if tip.get("measure") == "peak":
        unit = ((((summary or {}).get("metrics") or {}).get(tip["zone_id"]) or {}).get("peak") or {}).get("unit")
        if ref_changed or (unit and tip.get("unit") and unit != tip["unit"]):
            return NOT_JUDGED_PEAK
    return None


def check_tip(tip: dict, summary: dict, coach_cands: list[dict] | None, cond: dict, *,
              old_value: float | None) -> dict | None:
    """One follow-through check (pure). None when the line is skipped (old or new value unknown, or the stored tip
    has no target).

    Not judged first (_not_judged_why, or a stored target on the wrong side of the old value for the tip's
    direction): the status is left as it is and the tip is carried to the next session. Else progress =
    (old - now) / (old - target) on absolute values, in the direction stored with the tip. Track temp never holds a
    check back (Ethan, 2026-12-11). Moved (progress >= MOVING_PROGRESS or within tolerance) but the phase loss did
    not drop by LOSS_DROP_S: retired (Ethan change 3), unless the reference lap changed (the stored loss was against
    the old one), in which case only progress counts (#3). Else done (progress >= 1 or within tolerance_for, never
    more than half the asked move), moving, or not yet. The stored text is restated first (this session's zone
    label, the check sentence with the tolerance used here)."""
    tip = restated(tip, summary, old_value)
    short = tip.get("short_text") or "the last tip"
    base = {"tip_id": tip.get("tip_id"), "role": tip.get("role"), "zone_id": tip["zone_id"], "label": tip.get("label"),
            "metric": tip.get("metric"), "source": tip.get("source"), "measure": tip.get("measure"),
            "unit": tip.get("unit"), "phase": tip.get("phase"), "confidence": tip.get("confidence"),
            "direction": tip.get("direction"), "tip_text": tip.get("text"), "short": short, "now_value": None,
            "progress": None, "phase_loss_s": None, "track_temp_c": cond.get("own_temp_c"), "repeat": False,
            "status": None}
    if not _fin(tip.get("target_value")):
        return None
    skip = (summary or {}).get("skip_reason")
    if skip and skip != "no clean laps":
        return None          # nothing measured this session (the .ibt gone, no reference file, ...): no line

    def not_judged(why):
        return dict(base, outcome="not_judged", status=None, repeat=True,
                    line=fill(FOLLOW["not_judged"], {"short": short, "why": why}))

    why = _not_judged_why(tip, summary, coach_cands, cond)
    if why:
        return not_judged(why)
    now = _now_value(tip, summary, coach_cands or [])
    if old_value is None or now is None:
        return None
    target = float(tip["target_value"])
    direction = tip.get("direction") or direction_of(tip.get("measure"), old_value, target)
    span = old_value - target
    if (direction == "down" and span < -1e-9) or (direction == "up" and span > 1e-9):
        return not_judged(NOT_JUDGED_DIRECTION)
    tol = tolerance_for(tip.get("measure"), tip.get("unit"), old_value, target)
    if tip.get("measure") in UPPER_BOUND_MEASURES:
        within = now <= target + tol
    else:
        within = abs(now - target) <= tol
    progress = (old_value - now) / span if abs(span) > 1e-9 else (1.0 if within else 0.0)
    loss_now = _now_loss(tip, summary, coach_cands or [])
    old_loss = tip.get("phase_loss_s")
    gained = (old_loss - loss_now) if _fin(old_loss) and _fin(loss_now) else None
    base.update(now_value=now, progress=progress, phase_loss_s=loss_now)
    moved = progress >= MOVING_PROGRESS or within
    data = {"short": short, "s": _s2(max(gained or 0.0, 0.0)), "moved": _moved_text(tip, old_value - now)}
    # the stored loss was measured against the old reference: when the reference changed, judge on progress only
    ref_changed = bool(tip.get("ref_id") and cond.get("ref_id") and tip["ref_id"] != cond["ref_id"])
    if moved and not ref_changed and gained is not None and gained < LOSS_DROP_S:
        return dict(base, outcome="retired", status="retired", line=fill(FOLLOW["retired"], data))
    if within or progress >= DONE_PROGRESS:
        return dict(base, outcome="done", status="done",
                    line=fill(FOLLOW["done_ref" if ref_changed else "done"], data))
    if progress >= MOVING_PROGRESS:
        return dict(base, outcome="moving", status="moving", repeat=True,
                    line=fill(FOLLOW["moving_ref" if ref_changed else "moving"], data))
    return dict(base, outcome="not_yet", status="open", repeat=True, line=fill(FOLLOW["not_yet"], data))


def follow_through(con, session: dict, summary: dict, coach_cands: list[dict] | None, cond: dict, *,
                   compute_old=None, log=print) -> list[dict]:
    """Checks of the tips shown in the most recent earlier session on this car and track config (brief 6.5, with
    Ethan's changes 2 and 3). Reads only. coach_cands None: the coach rules did not run, so coach tips are not
    judged. A tip whose old value cannot be found (old .ibt gone), whose zone has no value this session, or that
    has no stored target gets no line; a problem with one tip never stops the others."""
    from . import db
    out = []
    try:
        for tip in db.tips_to_check(con, session.get("car") or "", session.get("track") or "", session["id"]):
            try:
                if not _fin(tip.get("target_value")):
                    log(f"Tips: tip {tip.get('tip_id')} has no stored target, so it is not checked")
                    continue
                try:
                    old = _old_value(con, tip, compute_old)
                except Exception as e:
                    log(f"Tips: old value of tip {tip.get('tip_id')} unknown ({type(e).__name__}: {e})")
                    old = None
                chk = check_tip(tip, summary, coach_cands, cond, old_value=old)
            except Exception as e:
                log(f"Tips: tip {tip.get('tip_id')} not checked ({type(e).__name__}: {e})")
                continue
            if chk:
                out.append(chk)
    except Exception as e:
        log(f"Tips: follow-through skipped for session {session.get('id')}: {type(e).__name__}: {e}")
    return sorted(out, key=lambda c: c.get("role") != "FIX")


def store_tips(con, session: dict, result: dict) -> list[int]:
    """Save what a report showed: each new FIX and STOP as a tips row (status open), and every follow-through check
    (status updated; a not judged check leaves the status as it is). A role this report no longer shows a new tip
    in (none, or a repeated older tip) drops this session's own row for it (db.drop_session_tip), but only when
    the build really worked tips out (result["computed"]): a rebuild with the .ibt gone, no reference, too few
    clean laps, a wetness skip or the coach rules not running keeps the stored rows. The report pipeline calls
    this on every build of the newest session. Returns the tip ids of the tips shown."""
    from . import db
    cond = result.get("conditions") or {}
    ids = []
    for chk in result.get("follow_through") or []:
        db.save_tip_check(con, chk["tip_id"], session["id"], chk, chk.get("status"))
    for role in ("fix", "stop"):
        item = result.get(role)
        if not item or (item.get("repeat") and item.get("tip_id")):
            if result.get("computed"):          # this report worked tips out and shows no new tip of its own here
                db.drop_session_tip(con, session["id"], role.upper())
            if item:
                ids.append(item["tip_id"])
            continue
        ids.append(db.save_tip(con, {
            "car": session.get("car") or "", "track_config": session.get("track") or "", "combo": session.get("combo"),
            "session_id": session["id"], "role": item["role"], "source": item["source"], "metric": item["metric"],
            "zone_id": item["zone_id"], "label": item["label"], "measure": item["measure"], "unit": item["unit"],
            "own_value": item["own_value"], "target_value": item["target_value"],
            "direction": item.get("direction"),
            "tolerance": tolerance_for(item["measure"], item["unit"], item["own_value"], item["target_value"]),
            "phase": item["phase"], "phase_loss_s": item["phase_s"],
            "net_loss_s": item["net_s"], "track_temp_c": cond.get("own_temp_c"), "wetness": cond.get("own_wetness"),
            "ref_id": result.get("ref_id"), "ref_label": cond.get("ref_label"), "ref_temp_c": cond.get("ref_temp_c"),
            "confidence": item["confidence"], "text": item["text"], "short_text": item["short"]}))
    return ids


# ---------------------------------------------------------------- the whole chain

def build(con, session: dict, ref_row: dict | None, *, tracks_dir, track_length_m: float | None,
          sector_starts: list[float] | None = None, grid_points: int = 4000, prominence_kph: float = 6,
          spacing: int = 40, compute_old=None, log=print) -> dict:
    """Conditions (labels, temps as context, wetness), braking zones, coach rules on every clean lap, then pick().
    When the reference is skipped (wetness differs), zones are still computed against it so follow-through can read
    this session's own values. Never raises. Writes the brake_zones rows (braking.session_zones) and, the first
    time a corner is used, its zone id into the corner map (braking.zone_anchors); nothing else."""
    cond = reference_conditions(con, session, ref_row, log=log)
    try:
        used = ref_row
        summary = bk.session_zones(con, session, used, tracks_dir=tracks_dir, track_length_m=track_length_m,
                                   sector_starts=sector_starts, log=log)
        cands = None                          # None: the coach rules did not run, so coach tips are not judged
        if cond.get("skip"):
            cond["coach_skip"] = cond["skip"]
        elif summary.get("skip_reason"):
            cond["coach_skip"] = summary["skip_reason"]
        elif summary.get("laps_needed"):
            cond["coach_skip"] = "too few clean laps"
        else:
            laps = coach_lap_flags(con, session, used, summary, tracks_dir=tracks_dir, track_length_m=track_length_m,
                                   grid_points=grid_points, prominence_kph=prominence_kph, spacing=spacing, log=log)
            cond["top_speed_own_kph"], cond["top_speed_ref_kph"] = laps["top_speed_own_kph"], laps["top_speed_ref_kph"]
            if laps.get("skip_reason"):
                cond["coach_skip"] = laps["skip_reason"]
            else:
                cands = coach_candidates(laps["laps"])
        out = pick(con, session, used, summary, cands, conditions=cond, compute_old=compute_old, log=log)
        out["zones_summary"] = summary
        return out
    except Exception as e:
        log(f"Tips skipped for session {(session or {}).get('id')}: {type(e).__name__}: {e}")
        out = _result(cond)
        out["reason"] = f"tips failed: {type(e).__name__}: {e}"
        return out
