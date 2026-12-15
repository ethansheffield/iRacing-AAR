"""`aar.py run`: inbox -> SQLite -> combined session reports."""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import db, insights, report, track_alias
from .compare import build_compare
from .loaders import is_own_lap, parse_g61_filename, slug
from .session import build_session


@dataclass
class Cfg:
    my_driver_name: str
    inbox_dir: str
    processed_dir: str
    tracks_dir: str
    reports_dir: str
    db_path: str
    grid_points: int = 4000
    prominence_kph: float = 6
    spacing: int = 40
    slow_cutoff_pct: float = 107
    coach: dict | None = None      # coaching config, used by W4
    iracing_dir: str | None = None # for livery colors
    cars_dir: str | None = None
    recent_days: float | None = None   # reports for sessions older than this are built when opened, not up front
    min_clean_laps: int = 3            # MIN_CLEAN_LAPS_FOR_STATS: below it the report shows "--" for spread stats


def _dest(path: Path, processed_dir: str) -> Path:
    """Where _move puts `path`. Known before the move so the DB can point there first."""
    dest_dir = Path(processed_dir) / date.today().isoformat()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    if dest.exists():
        dest = dest_dir / f"{path.stem}_{path.stat().st_mtime_ns}{path.suffix}"
    return dest


def _move(path: Path, processed_dir: str, dest: Path | None = None) -> Path:
    dest = dest or _dest(path, processed_dir)
    shutil.move(str(path), dest)
    return dest


def _repair_session_files(con, processed_dir: str) -> int:
    """Sessions whose export path was never committed (a kill between the move and the commit in older builds)
    get it back from processed/. Runs once per database: newer builds commit the path before the move.
    Returns rows repaired."""
    con.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT)")
    if con.execute("SELECT 1 FROM sync_state WHERE key='session_files_repaired'").fetchone():
        return 0
    missing = con.execute("""SELECT id, export_file FROM sessions WHERE export_file IS NOT NULL
                             AND id NOT IN (SELECT session_id FROM session_files)""").fetchall()
    fixed = 0
    if missing and Path(processed_dir).exists():
        found: dict[str, list[str]] = {}                # one walk of processed/: file name -> paths
        for folder, _dirs, names in os.walk(processed_dir):
            for n in names:
                found.setdefault(n, []).append(os.path.join(folder, n))
        for r in missing:
            name = Path(r["export_file"])
            hits = found.get(name.name, []) + [p for n, ps in found.items()    # plus copies renamed on a clash
                                                 if n.startswith(f"{name.stem}_") and n.endswith(name.suffix)
                                                 for p in ps]
            if hits:
                newest = max(hits, key=lambda p: (os.path.getmtime(p), p))      # the latest ingest of that export
                con.execute("INSERT OR REPLACE INTO session_files VALUES (?,?)", (r["id"], newest))
                fixed += 1
    con.execute("INSERT OR REPLACE INTO sync_state VALUES ('session_files_repaired', ?)", (db.now(),))
    con.commit()
    return fixed


def _compare_kwargs(cfg: Cfg) -> dict:
    return dict(tracks_dir=cfg.tracks_dir, grid_points=cfg.grid_points,
                prominence_kph=cfg.prominence_kph, spacing=cfg.spacing)


def _official_length_m(con, session_id: int | None) -> float | None:
    """The session's TrackLength from its .ibt probe, in metres. None (GPS fallback) when never probed,
    probe unavailable, or the value is missing or zero."""
    if not session_id:
        return None
    try:
        m = db.session_meta(con, session_id)
    except Exception:
        return None
    v = m.get("track_length_m") if m and m.get("probe_state") == db.PROBE_OK else None
    return float(v) if v and v > 0 else None


def _sector_starts(con, session_id: int | None) -> list[float] | None:
    """The track's sector starts (SplitTimeInfo, 0..1) from the session's probe. None when never probed or the
    probe found none; the sector views then use equal parts."""
    if not session_id:
        return None
    try:
        m = db.session_meta(con, session_id)
    except Exception:
        return None
    v = m.get("sector_starts") if m and m.get("probe_state") == db.PROBE_OK else None
    return list(v) if v else None


def _compare_lap(con, cfg: Cfg, lap_row: dict, ref: dict, metrics_only: bool = False,
                 n_sectors: int = 3) -> dict | None:
    """Compare one stored own lap against the stored reference and save corner rows."""
    if not Path(lap_row["source_file"]).exists() or not Path(ref["source_file"]).exists():
        return None
    comp = build_compare(lap_row["source_file"], ref["source_file"], me_lap_time_s=lap_row["lap_time_s"],
                         ref_lap_time_s=ref["lap_time_s"], metrics_only=metrics_only,
                         track_length_m=_official_length_m(con, lap_row.get("session_id")),
                         sector_starts=_sector_starts(con, lap_row.get("session_id")), n_sectors=n_sectors,
                         **_compare_kwargs(cfg))
    db.save_corners(con, lap_row["lap_id"], ref["lap_id"], comp["corners"])
    return comp


def run(cfg: Cfg, log=print) -> list[Path]:
    con = db.connect(cfg.db_path)
    try:
        return _run(con, cfg, log)
    finally:
        con.close()


def _run(con, cfg: Cfg, log) -> list[Path]:
    _repair_session_files(con, cfg.processed_dir)
    inbox = Path(cfg.inbox_dir)
    files = sorted([*inbox.glob("*.csv"), *inbox.glob("*.csv.gz")]) if inbox.exists() else []

    metas = [parse_g61_filename(p) for p in files]
    exports = [m for m in metas if m["kind"] == "session_export"]
    laps = [m for m in metas if m["kind"] == "lap"]
    for m in metas:
        if m["kind"] == "unknown":
            _move(Path(m["path"]), str(Path(cfg.processed_dir).parent / "failed"))
            log(f"Skipped (not a Garage 61 export name, moved to data/failed): {Path(m['path']).name}")

    touched_sessions: set[int] = set()
    combos_with_new_ref: set[str] = set()

    # 1. session exports
    for m in exports:
        try:
            sess = build_session(m["path"], cfg.slow_cutoff_pct)
        except Exception as e:
            bad = _move(Path(m["path"]), str(Path(cfg.processed_dir).parent / "failed"))
            log(f"Skipped {Path(m['path']).name}: {e}. Moved to {bad.parent}")
            continue
        sid = db.upsert_session(con, export_file=Path(m["path"]).name, session_type=m["session_type"],
                                stats=sess["stats"], laps=sess["laps"])
        con.execute("UPDATE sessions SET source=? WHERE id=?", (m.get("source", "garage61"), sid))
        if sess.get("car") and sess.get("track"):      # .ibt exports carry the real names (filenames are lossy)
            db.set_session_combo(con, sid, sess["car"], sess["track"], f"{slug(sess['car'])}__{slug(sess['track'])}")
        touched_sessions.add(sid)
        # the path is committed before the move: a kill in between leaves the file in the inbox, and the next
        # run ingests it again and rewrites the path
        dest = _dest(Path(m["path"]), cfg.processed_dir)
        con.execute("INSERT OR REPLACE INTO session_files VALUES (?,?)", (sid, str(dest)))
        con.commit()
        _move(Path(m["path"]), cfg.processed_dir, dest)
        log(f"Session: {Path(m['path']).name} -> id {sid}")

    # 2. laps (references first so own laps compare against the newest reference)
    for m in sorted(laps, key=lambda m: is_own_lap(m, cfg.my_driver_name)):
        try:
            _ingest_lap(con, cfg, m, touched_sessions, combos_with_new_ref, log)
        except Exception as e:
            if _transient(e) and Path(m["path"]).exists():   # busy or locked: the next run tries it again
                log(f"Skipped {Path(m['path']).name} for now: {e}. Tried again next run.")
                continue
            if Path(m["path"]).exists():
                _move(Path(m["path"]), str(Path(cfg.processed_dir).parent / "failed"))
            log(f"Skipped {Path(m['path']).name}: {e}")

    # 2b. Garage 61 laps stored under a bracketed track name ('Monza (Grand Prix)') that match your sessions by
    #     GPS move to your sessions' combo (laps from older builds, or added before you first drove there)
    try:
        combos_with_new_ref |= track_alias.reconcile(con, log=log)
    except sqlite3.Error as e:
        con.rollback()
        log(f"Track name check failed: {e}")
    if not files and not combos_with_new_ref:
        log(f"Inbox empty: {inbox}")
        return []

    # 3. a new reference means every own lap on that combo gets recompared
    #    Only sessions with no stored reference follow the new default (W9). A session whose report was built
    #    already keeps its own choice, so nothing older is compared or rebuilt here.
    #    Only the corner rows are needed here, so the light path is used. Reports of recent sessions are
    #    rebuilt below; older ones just lose their stale report and are rebuilt when opened.
    cutoff = db.cutoff_date(cfg.recent_days)
    stale: set[int] = set()
    for combo in combos_with_new_ref:
        ref = db.reference_for(con, combo)
        for r in con.execute("""SELECT * FROM laps WHERE combo=? AND is_own=1 AND (session_id IS NULL OR
                                session_id NOT IN (SELECT session_id FROM session_ref))""", (combo,)).fetchall():
            try:
                _compare_lap(con, cfg, dict(r), ref, metrics_only=True)
            except Exception as e:
                log(f"Compare failed for lap {r['lap_id']}: {e}")
            sid = r["session_id"]
            if not sid:
                continue
            if cutoff and _is_old(con, sid, cutoff):
                stale.add(sid)
            else:
                touched_sessions.add(sid)
    for sid in stale - touched_sessions:
        for old_report in Path(cfg.reports_dir).glob(f"*_{sid}.html"):
            old_report.unlink(missing_ok=True)

    # 4. reports
    out = []
    for sid in sorted(touched_sessions):
        try:
            path = render_session(con, cfg, sid, log=log)
        except Exception as e:
            log(f"Report for session {sid} failed: {e}")
            continue
        if path:
            out.append(path)
    return out


def _is_old(con, sid: int, cutoff: str) -> bool:
    r = con.execute("SELECT substr(started_at, 1, 10) AS d FROM sessions WHERE id=?", (sid,)).fetchone()
    return bool(r and r["d"] and r["d"] < cutoff)


def _session_for_tag(con, lap_id: str):
    """ibt-<tag>-R<run>L<lap>: the tag names its session export."""
    if not lap_id.startswith("ibt-"):
        return None
    tag = lap_id.split("-")[1]
    return con.execute("SELECT id, car, track FROM sessions WHERE export_file LIKE ?", (f"% - {tag}.csv",)).fetchone()


def _transient(e: Exception) -> bool:
    """A database that is only busy or locked right now. Any other database error is permanent for this file."""
    msg = str(e).lower()
    return isinstance(e, sqlite3.OperationalError) and ("locked" in msg or "busy" in msg)


def _ingest_lap(con, cfg: Cfg, m: dict, touched_sessions: set, combos_with_new_ref: set, log) -> None:
    own = is_own_lap(m, cfg.my_driver_name)
    tagged = _session_for_tag(con, m["lap_id"]) if own else None
    if tagged and tagged["car"] and tagged["track"]:
        m = m | {"car": tagged["car"], "track": tagged["track"],
                 "combo": f"{slug(tagged['car'])}__{slug(tagged['track'])}"}
    else:
        alias = track_alias.alias_combo(con, m, m["path"])      # 'Track (Config)' vs iRacing's 'Track'
        if alias:
            log(f"Garage 61 calls the track {m['track']}; it matches your sessions there by GPS, filed with them.")
            m = m | {"combo": alias}
    was_known = db.lap_known(con, m["lap_id"])
    src = Path(m["path"])
    moved = _move(src, cfg.processed_dir)
    try:
        db.upsert_lap(con, m, is_own=own, source_file=str(moved))
    except Exception as e:
        con.rollback()
        try:
            shutil.move(str(moved), str(src))  # no DB row: the file goes back to the inbox, never lost in processed/
        except OSError as back:
            log(f"Could not put {src.name} back in the inbox, it is at {moved}: {back} (after: {e})")
        raise
    try:
        _link_or_reference(con, m, own, tagged, was_known, touched_sessions, combos_with_new_ref, log)
    except sqlite3.Error as e:
        con.rollback()
        step = "session link" if own else "reference"
        log(f"Lap {src.name} was stored, but its {step} step failed: {e}. This is not retried automatically; "
            f"the file is at {moved}.")


def _link_or_reference(con, m: dict, own: bool, tagged, was_known: bool, touched_sessions: set,
                       combos_with_new_ref: set, log) -> None:
    if own:
        sid = None
        if tagged:
            sid = tagged["id"]
            con.execute("UPDATE laps SET session_id=? WHERE lap_id=?", (sid, m["lap_id"]))
            con.commit()
            db.set_session_combo(con, sid, m["car"], m["track"], m["combo"])
        if sid is None:
            sid = db.link_lap_to_session(con, m["lap_id"], m["lap_time_s"])   # a session with a car and track is never renamed (rules in db.link_lap_to_session)
        if sid:
            touched_sessions.add(sid)
        log(f"Own lap {m['lap_time_s']:.3f}s{' linked to session ' + str(sid) if sid else ' (no session match)'}")
    else:
        # a lap added now becomes the default; one that was already known keeps whatever the driver chose since
        if not was_known or not db.combo_choice(con, m["combo"]):
            db.update_reference(con, m)
            combos_with_new_ref.add(m["combo"])
            log(f"New reference for {m['car']} @ {m['track']}: {m['driver']} {m['lap_time_s']:.3f}s")


def session_export_path(con, sid: int) -> str | None:
    r = con.execute("SELECT path FROM session_files WHERE session_id=?", (sid,)).fetchone()
    return r["path"] if r else None


def _ref_labels(ref: dict, g61: bool) -> dict:
    """How the reference is named in the report and in coaching text."""
    if g61:
        return {"kind": "g61", "title": f"Reference · {ref['driver']}", "short": ref["driver"],
                "long": "the reference", "word": "reference"}
    day = report.local_label(ref.get("started_at"), "%b %d")
    if ref.get("is_previous_best"):
        return {"kind": "prev_best", "title": f"Your previous best · {day}", "short": "previous best",
                "long": "your previous best lap", "word": "previous best"}
    return {"kind": "pb", "title": f"Your PB · {day}", "short": "your PB", "long": "your best lap", "word": "PB"}


def render_session(con, cfg: Cfg, sid: int, log=print) -> Path | None:
    s = db.session(con, sid)
    if not s:
        log(f"No session {sid}")
        return None
    ensure_session_meta(con, s, log=log)            # channel probe backfill; cheap, never raises
    exp = session_export_path(con, sid)
    sess, sess_empty = None, None
    if exp and Path(exp).exists():
        try:
            sess = build_session(exp, cfg.slow_cutoff_pct)
        except ValueError as e:                     # no valid lap at all (a race that was only its start lap)
            sess_empty = str(e)
            log(f"Session {sid}: {e}")

    comp = None
    lap = db.best_own_lap(con, sid)
    # this session's stored choice, else the combo default, else your own PB (db.resolve_reference)
    ref, choice = db.resolve_reference(con, s)
    g61 = choice is not None and choice != db.OWN_PB
    labels = _ref_labels(ref, g61) if ref else None
    if lap and ref:
        try:
            comp = _compare_lap(con, cfg, lap, ref, n_sectors=len(sess["sectors"]) if sess else 3)
        except Exception as e:                      # a bad or missing lap file must not stop the report
            log(f"Lap compare failed for session {sid}: {e}")
            comp = None
    if comp:
        comp["ref"]["driver"] = labels["title"]
        comp["ref_kind"] = labels["kind"]
    if ref and choice and db.session_choice(con, sid) != choice:
        db.set_session_choice(con, sid, choice)     # the report keeps this reference from now on

    if s["combo"] and s.get("source") == "ibt":
        # the same session may also have come in from Garage 61 earlier: keep the richer .ibt one
        con.execute("""UPDATE sessions SET hidden=1 WHERE source IS NOT 'ibt' AND combo=? AND id<>?
                       AND ABS(julianday(started_at) - julianday(?)) * 1440 < 20""", (s["combo"], sid, s["started_at"]))
        con.commit()
    trend_section = None
    if s["combo"]:
        try:
            trend_section = build_trend(con, s, ref_lap_id=ref["lap_id"] if (ref and comp) else None, cfg=cfg)
        except Exception as e:
            log(f"Trend failed for session {sid}: {e}")
    accent = None
    if cfg.iracing_dir and cfg.cars_dir:
        car_row = con.execute("SELECT * FROM car_info WHERE car=?", (s["car"],)).fetchone()
        if car_row:
            from . import livery
            accent = livery.colors_for(cfg.cars_dir, cfg.iracing_dir, car_row["car_path"], car_row["user_id"])

    # session-only insights (work with or without any reference)
    ins = None
    if sess:
        ins = insights.build(sess, {}, min_clean_laps=cfg.min_clean_laps)   # corner views are off

    coach = None
    if cfg.coach is not None and comp and labels["kind"] != "prev_best":
        from . import braking as bk
        from . import coach as coach_mod
        coach = coach_mod.build_coach(con, s, sess, comp, trend_section, cfg.coach,
                                      ref_label=None if labels["kind"] == "g61" else labels,
                                      blocks=labels["kind"] == "g61", min_clean_laps=cfg.min_clean_laps,
                                      same_rig=bk._same_rig(con, ref))
        if labels["kind"] != "g61" and ins and ins.get("focus") and not (coach.get("focus") or {}).get("targets"):
            coach["focus"] = ins["focus"] | {"title": "Next session: " + ins["focus"]["title"]}

    # braking tips against the same reference (Garage 61 lap, own PB or previous best); never stops the report
    tips_res = session_tips(con, cfg, s, ref, log=log) if ref else None

    typical = None
    if sess and lap:
        try:
            typical = typical_lap_compare(con, cfg, s, sess, lap, log=log)
        except Exception as e:
            log(f"Typical lap compare skipped for session {sid}: {e}")

    car = s["car"] or "Unknown car"
    track = s["track"] or "Unknown track"
    day = report_day(s)
    name =f"{day}_{slug(car)}_{slug(track)}_{slug(s['session_type'] or 'session')}_{sid}.html"
    sub = f"{s['session_type'] or 'Session'}, {report.local_time12(s['started_at'])}"
    # the upload panel stays available with a Garage 61 reference too (add another lap to the dropdown)
    missing_ref = report.missing_ref_block(car, track, str(Path(cfg.inbox_dir).resolve()),
                                           has_own_ref=bool(comp))
    path = report.render(Path(cfg.reports_dir) / name, title=f"{car} at {track}", subtitle=sub,
                         compare=comp, session=sess, trend=trend_section, coach=coach, accent=accent,
                         missing_ref=missing_ref, insights=ins, typical=typical, ref_labels=labels, session_id=sid,
                         best_lap_s=s.get("best_lap_s"), tips=tips_res, min_clean_laps=cfg.min_clean_laps,
                         session_empty=sess_empty)
    log(f"Report: {path}")
    return path


def report_day(s: dict) -> str:
    """The date a report file name starts with: the session start, else its created_at date, so the name never
    starts with '_'. The last resort is today (created_at is NOT NULL in the database, so it is rarely reached)."""
    for key in ("started_at", "created_at"):
        v = str(s.get(key) or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            return v
    return date.today().isoformat()


def _old_zones_fn(con, cfg: Cfg, log=print):
    """compute_old for tips.build: braking.session_zones of an older session against the reference its stored tips
    were made with (tips.ref_id). Only called when a stored tip lacks its own value and the old session's
    brake_zones rows are gone. One result per session per report build, so FIX and STOP share one .ibt pass."""
    cache: dict[int, dict] = {}

    def compute(old_sid: int) -> dict:
        if old_sid in cache:
            return cache[old_sid]
        from . import braking
        out = {"skip_reason": "old session or its reference lap not found"}
        try:
            old = db.session(con, old_sid)
            r = con.execute("SELECT ref_id FROM tips WHERE session_id=? AND ref_id IS NOT NULL LIMIT 1",
                            (old_sid,)).fetchone()
            ref = con.execute("SELECT * FROM laps WHERE lap_id=?", (r["ref_id"],)).fetchone() if r else None
            if old and ref:
                out = braking.session_zones(con, old, dict(ref), tracks_dir=cfg.tracks_dir,
                                            track_length_m=_official_length_m(con, old_sid), log=log)
        except Exception as e:
            log(f"Tips: old session {old_sid} zones skipped: {type(e).__name__}: {e}")
            out = {"skip_reason": f"{type(e).__name__}: {e}"}
        cache[old_sid] = out
        return out

    return compute


def _later_session_exists(con, s: dict) -> bool:
    """True when a newer, not hidden session exists on the same car and track. An older report opened again (for
    example after a report version bump) still shows its tips but does not save them, so a later session is never
    checked against a tip made after the fact, possibly against that later session's own lap."""
    r = con.execute("""SELECT 1 FROM sessions WHERE car=? AND track=? AND id<>? AND COALESCE(hidden, 0) = 0
                       AND COALESCE(started_at, '') > COALESCE(?, '') LIMIT 1""",
                    (s.get("car"), s.get("track"), s["id"], s.get("started_at"))).fetchone()
    return r is not None


def session_tips(con, cfg: Cfg, s: dict, ref: dict, log=print) -> dict | None:
    """Braking tips (tips.build) for one session against the reference the report uses, saved with
    tips.store_tips whenever this is the newest session on its car and track (a rebuild that no longer shows a
    FIX or STOP drops that row). Saving again on a rebuilt report updates the same rows. Any failure is
    logged and gives None, so the report still builds."""
    from . import tips
    try:
        res = tips.build(con, s, ref, tracks_dir=cfg.tracks_dir, track_length_m=_official_length_m(con, s["id"]),
                         grid_points=cfg.grid_points, prominence_kph=cfg.prominence_kph, spacing=cfg.spacing,
                         compute_old=_old_zones_fn(con, cfg, log), log=log)
    except Exception as e:
        log(f"Braking tips skipped for session {s.get('id')}: {type(e).__name__}: {e}")
        return None
    failed = str(res.get("reason") or "").startswith("tips failed")    # a crash never drops stored tips
    if not failed and not _later_session_exists(con, s):    # also when nothing shows: a dropped FIX or STOP row goes
        try:
            tips.store_tips(con, s, res)
        except Exception as e:
            log(f"Saving braking tips failed for session {s.get('id')}: {type(e).__name__}: {e}")
    return res


def _best_lap_sectors(sess: dict) -> list[float]:
    import pandas as pd
    from .session import load_session_export, sector_cols
    d = load_session_export(sess["path"])
    best = d.loc[(d["Lap time"] - sess["stats"]["best_lap_s"]).abs().idxmin()]
    return [float(best[c]) for c in sector_cols(d) if pd.notna(best[c])]


def build_trend(con, s: dict, n: int = 5, ref_lap_id: str | None = None, cfg: Cfg | None = None) -> dict:
    """Last n sessions on this car and track. Sector rows need no reference: best and typical per sector per
    session, read from each session's export. ref_lap_id and cfg are kept for callers; the corner trend is off."""
    t = db.trend(con, s["combo"], s["id"], n, ref_lap_id=ref_lap_id)
    sessions = t["sessions"]
    if len(sessions) < 2:
        return {"first": True}
    labels = [report.local_time12(x["started_at"], weekday=False) for x in sessions]
    return {"first": False, "corners": [],          # corner trend is off until a corner data source exists
            "chart": {"labels": labels, "best": [x["best_lap_s"] for x in sessions],
                      "avg5": [x["avg5_s"] for x in sessions],
                      "types": [x["session_type"] or "Session" for x in sessions],
                      "temps": [round(x["track_temp"]) if x.get("track_temp") else None for x in sessions],
                      "this": [x["id"] == s["id"] for x in sessions]},
            "sectors": _sector_trend(con, sessions, s["id"]),
            "sessions": sessions}


def _sector_trend(con, sessions: list[dict], this_id: int) -> list[dict]:
    """Per sector: this session's best and typical vs the previous session's (no reference needed)."""
    from .session import build_session
    per = []
    for x in sessions:
        p = session_export_path(con, x["id"])
        try:
            per.append((x["id"], build_session(p)["sectors"] if p and Path(p).exists() else None))
        except Exception:
            per.append((x["id"], None))
    this = next((sec for sid, sec in per if sid == this_id), None)
    prev = next((sec for sid, sec in reversed(per) if sid != this_id and sec), None)
    if not this:
        return []
    rows = []
    for k, sec in enumerate(this):
        p = prev[k] if prev and len(prev) == len(this) else None
        rows.append({"name": sec["short"], "best": sec["best"], "typical": sec["median"],
                     "prev_best": p["best"] if p else None, "prev_typical": p["median"] if p else None,
                     "change": (sec["median"] - p["median"]) if p else None})
    return rows


# ---------------------------------------------------------------- channel probe and session meta

def _ibt_paths_for(con, export_file: str) -> list[str]:
    """Paths of the .ibt files behind a session, found by the tag in its export filename. Reads no file and
    no lap summary. Empty for Garage 61 sessions and when nothing is known."""
    import hashlib
    if not export_file or not export_file.startswith("iRacing - "):
        return []
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ibt_files'").fetchone():
        return []
    tag = Path(export_file).stem.rsplit(" - ", 1)[-1]
    sql = "SELECT path, session_key, laps, name FROM ibt_files WHERE session_key IS NOT NULL"
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ibt_segments'").fetchone():
        # later sessions of a file that ran on across a session change
        sql += (" UNION ALL SELECT s.path, s.session_key, s.laps, f.name FROM ibt_segments s "
                "LEFT JOIN ibt_files f ON f.path = s.path")
    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY (COALESCE(laps, 0) > 0) DESC, name").fetchall()
    out: list[str] = []
    for r in rows:
        if hashlib.sha1(r["session_key"].encode()).hexdigest()[:10] == tag and r["path"] not in out:
            out.append(r["path"])
    return out


def ensure_session_meta(con, s: dict, log=print) -> dict | None:
    """The session's session_meta row, created on first use. Uses a stored probe of one of its .ibt files, else
    probes a file still on disk (variable table and YAML only, never the sample block), else stores
    'probe_unavailable'. Any error is logged and None returned, so a report never fails here."""
    try:
        have = db.session_meta(con, s["id"])
        if have:
            return have
        from . import channels
        paths = _ibt_paths_for(con, s.get("export_file") or "")
        row = next((r for r in (db.ibt_probe(con, p) for p in paths) if r), None)
        if row is None:
            for p in paths:
                if not Path(p).exists():
                    continue
                try:
                    db.save_probe(con, p, channels.probe_file(p))
                except Exception as e:                  # a corrupt file: try the next one of the session
                    log(f"Channel probe failed for {Path(p).name}: {type(e).__name__}: {e}")
                    continue
                row = db.ibt_probe(con, p)
                break
        if row:
            db.save_session_meta(con, s["id"], row["meta"], db.PROBE_OK, ibt_path=row["path"],
                                 tick_rate=row["tick_rate"])
        else:
            db.save_session_meta(con, s["id"], {}, db.PROBE_UNAVAILABLE)
        return db.session_meta(con, s["id"])
    except Exception as e:
        log(f"Channel probe skipped for session {s.get('id')}: {type(e).__name__}: {e}")
        return None


# ---------------------------------------------------------------- best lap vs typical lap (from the .ibt)

def _ibt_group_for(con, export_file: str) -> list | None:
    """The .ibt lap summaries of a session, in run order, found by the tag in its export filename."""
    import hashlib
    from . import ibt_import
    if not export_file or not export_file.startswith("iRacing - "):
        return None
    tag = Path(export_file).stem.rsplit(" - ", 1)[-1]
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ibt_files'").fetchone():
        return None
    from . import ibt_sync
    ibt_sync._con(con)                                  # older databases lack the summary column
    files = []
    # ibt_segments: later sessions of a file that ran on across a session change
    for r in con.execute("SELECT path, session_key, summary FROM ibt_files WHERE laps > 0 AND session_key IS NOT NULL "
                         "UNION ALL SELECT path, session_key, summary FROM ibt_segments WHERE laps > 0"):
        if hashlib.sha1(r["session_key"].encode()).hexdigest()[:10] != tag:
            continue
        fl = ibt_import.summary_from_json(r["path"], r["summary"])
        if fl is None and not Path(r["path"]).exists():         # deleted: an older summary beats losing the run
            fl = ibt_import.summary_from_json(r["path"], r["summary"], any_version=True)
        if fl is None and Path(r["path"]).exists():
            # No stored summary, or one of an older version: read the file for this report only. It is not saved:
            # a summary is stored only by ibt_sync.import_files, which also rebuilds the session export. Saving it
            # here made the one-time re-import skip the file while its session kept the old numbers.
            try:
                whole = ibt_import.laps_from_file(r["path"])
                fl = next((g for g in [whole] + whole.segments if g.session_key == r["session_key"]), None)
            except Exception:
                fl = None
        if fl is not None:
            files.append(fl)
    return sorted(files, key=ibt_import.start_sort_key) or None


def typical_lap_compare(con, cfg: Cfg, s: dict, sess: dict, best_lap: dict, log=print) -> dict | None:
    """Your best lap against your typical (median settled clean) lap of the same session, corner by corner.
    Needs the session's .ibt; only that one lap's rows are read, and the result is cached next to the
    processed files so opening the report again does not touch the .ibt."""
    from . import ibt as ibt_mod
    from . import ibt_import
    from .session import typical_label, typical_lap_pick
    pts = [p for p in sess["chart"]["points"] if p["status"] == "clean" and p["settled"]
           and abs(p["t"] - best_lap["lap_time_s"]) > 0.002]
    if len(pts) < 3 or not best_lap.get("source_file") or not Path(best_lap["source_file"]).exists():
        return None
    typ = typical_lap_pick(sess["chart"]["points"], best_lap["lap_time_s"])     # the one typical lap
    if typ["t"] - best_lap["lap_time_s"] < 0.1:
        return None
    group = _ibt_group_for(con, s["export_file"])
    if not group:
        return None
    # x = offset + lap number; recover run and lap from the label
    lab = typ["label"]
    run, lap_no = (int(lab[1:].split(" L")[0]), int(lab.split(" L")[1])) if lab.startswith("R") else (1, int(lab.split()[1]))
    if run > len(group):
        return None
    fl = group[run - 1]
    l = next((x for x in fl.laps if x["lap"] == lap_no and not x["pit_out"]), None)
    if not l or not Path(fl.path).exists():
        return None
    tag = Path(s["export_file"]).stem.rsplit(" - ", 1)[-1]
    cache_dir = Path(cfg.processed_dir).parent / "typical"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / (f"iRacing - Typical - {ibt_import.safe(s['car'])} - {ibt_import.safe(s['track'])} - "
                       f"{ibt_import.lap_label(l['lap_time_s'])} - ibt-{tag}-R{run}L{lap_no}.csv.gz")
    if not out.exists():
        import gzip
        t = ibt_mod.read(fl.path)
        try:
            df = ibt_import.lap_frame(t, l["start_idx"], l["end_idx"])
        finally:
            t.close()
        with gzip.open(out, "wt", newline="", encoding="utf-8") as fh:
            df.to_csv(fh, index=False, float_format="%.6g")
    comp = build_compare(out, best_lap["source_file"], me_lap_time_s=l["lap_time_s"],
                         ref_lap_time_s=best_lap["lap_time_s"], metrics_only=True,
                         track_length_m=_official_length_m(con, s["id"]),
                         sector_starts=_sector_starts(con, s["id"]), n_sectors=len(sess["sectors"]),
                         **_compare_kwargs(cfg))
    from . import coach as coach_mod
    rows = comp["sectors"]
    flags = sorted(coach_mod.corner_flags(comp["corners"], same_rig=True), key=lambda f: -f.severity_s)  # own laps
    notes, seen = [], set()
    for f in flags:
        if f.corner in seen or f.severity_s < 0.05:
            continue
        seen.add(f.corner)
        notes.append({"corner": f.shown, "lost": f.evidence.get("time_lost_s"),
                      "text": coach_mod.relabel(f.text, "your best lap", "best")})
        if len(notes) == 3:
            break
    gap = l["lap_time_s"] - best_lap["lap_time_s"]
    bars = sorted([r for r in rows if r["time_lost_s"] > 0.03], key=lambda r: -r["time_lost_s"])[:5]
    mx = max([b["time_lost_s"] for b in bars] + [0.01])
    return {"label": typical_label(typ["label"]),
            "lap_time_s": l["lap_time_s"], "gap_s": gap,
            "bars": [{"name": b["name"], "lost": b["time_lost_s"], "width": round(b["time_lost_s"] / mx * 100),
                      "lap_pct": b["lap_pct"]} for b in bars],
            "notes": notes}
