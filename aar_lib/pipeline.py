"""`aar.py run`: inbox -> SQLite -> combined session reports."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import db, report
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


def _move(path: Path, processed_dir: str) -> Path:
    dest_dir = Path(processed_dir) / date.today().isoformat()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    if dest.exists():
        dest = dest_dir / f"{path.stem}_{path.stat().st_mtime_ns}{path.suffix}"
    shutil.move(str(path), dest)
    return dest


def _compare_kwargs(cfg: Cfg) -> dict:
    return dict(tracks_dir=cfg.tracks_dir, grid_points=cfg.grid_points,
                prominence_kph=cfg.prominence_kph, spacing=cfg.spacing)


def _compare_lap(con, cfg: Cfg, lap_row: dict, ref: dict) -> dict | None:
    """Compare one stored own lap against the stored reference and save corner rows."""
    if not Path(lap_row["source_file"]).exists() or not Path(ref["source_file"]).exists():
        return None
    comp = build_compare(lap_row["source_file"], ref["source_file"], me_lap_time_s=lap_row["lap_time_s"],
                         ref_lap_time_s=ref["lap_time_s"], **_compare_kwargs(cfg))
    db.save_corners(con, lap_row["lap_id"], ref["lap_id"], comp["corners"])
    return comp


def run(cfg: Cfg, log=print) -> list[Path]:
    con = db.connect(cfg.db_path)
    inbox = Path(cfg.inbox_dir)
    files = sorted([*inbox.glob("*.csv"), *inbox.glob("*.csv.gz")]) if inbox.exists() else []
    if not files:
        log(f"Inbox empty: {inbox}")
        return []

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
        touched_sessions.add(sid)
        moved = _move(Path(m["path"]), cfg.processed_dir)
        con.execute("INSERT OR REPLACE INTO session_files VALUES (?,?)", (sid, str(moved)))
        con.commit()
        log(f"Session: {Path(m['path']).name} -> id {sid}")

    # 2. laps (references first so own laps compare against the newest reference)
    for m in sorted(laps, key=lambda m: is_own_lap(m, cfg.my_driver_name)):
        try:
            _ingest_lap(con, cfg, m, touched_sessions, combos_with_new_ref, log)
        except Exception as e:
            if Path(m["path"]).exists():
                _move(Path(m["path"]), str(Path(cfg.processed_dir).parent / "failed"))
            log(f"Skipped {Path(m['path']).name}: {e}")

    # 3. a new reference means every own lap on that combo gets recompared
    for combo in combos_with_new_ref:
        ref = db.reference_for(con, combo)
        for r in con.execute("SELECT * FROM laps WHERE combo=? AND is_own=1", (combo,)).fetchall():
            try:
                _compare_lap(con, cfg, dict(r), ref)
            except Exception as e:
                log(f"Compare failed for lap {r['lap_id']}: {e}")
            if r["session_id"]:
                touched_sessions.add(r["session_id"])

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


def _ingest_lap(con, cfg: Cfg, m: dict, touched_sessions: set, combos_with_new_ref: set, log) -> None:
    own = is_own_lap(m, cfg.my_driver_name)
    moved = _move(Path(m["path"]), cfg.processed_dir)
    db.upsert_lap(con, m, is_own=own, source_file=str(moved))
    if own:
        sid = None
        if m["lap_id"].startswith("ibt-"):          # ibt-<tag>-R<run>L<lap>: tag names its session export
            tag = m["lap_id"].split("-")[1]
            row = con.execute("SELECT id FROM sessions WHERE export_file LIKE ?", (f"% - {tag}.csv",)).fetchone()
            if row:
                sid = row["id"]
                con.execute("UPDATE laps SET session_id=? WHERE lap_id=?", (sid, m["lap_id"]))
                con.commit()
        if sid is None:
            sid = db.link_lap_to_session(con, m["lap_id"], m["lap_time_s"])
        if sid:
            db.set_session_combo(con, sid, m["car"], m["track"], m["combo"])
            touched_sessions.add(sid)
        log(f"Own lap {m['lap_time_s']:.3f}s{' linked to session ' + str(sid) if sid else ' (no session match)'}")
    else:
        if db.update_reference(con, m):
            combos_with_new_ref.add(m["combo"])
            log(f"New reference for {m['car']} @ {m['track']}: {m['driver']} {m['lap_time_s']:.3f}s")


def session_export_path(con, sid: int) -> str | None:
    r = con.execute("SELECT path FROM session_files WHERE session_id=?", (sid,)).fetchone()
    return r["path"] if r else None


def render_session(con, cfg: Cfg, sid: int, log=print) -> Path | None:
    s = db.session(con, sid)
    if not s:
        log(f"No session {sid}")
        return None
    exp = session_export_path(con, sid)
    sess = build_session(exp, cfg.slow_cutoff_pct) if exp and Path(exp).exists() else None

    comp = None
    lap = db.best_own_lap(con, sid)
    ref = db.reference_for(con, s["combo"]) if s["combo"] else None
    if lap and ref:
        comp = _compare_lap(con, cfg, lap, ref)

    if s["combo"] and s.get("source") == "ibt":
        # the same session may also have come in from Garage 61 earlier: keep the richer .ibt one
        con.execute("""UPDATE sessions SET hidden=1 WHERE source IS NOT 'ibt' AND combo=? AND id<>?
                       AND ABS(julianday(started_at) - julianday(?)) * 1440 < 20""", (s["combo"], sid, s["started_at"]))
        con.commit()
    trend_section = build_trend(con, s) if s["combo"] else None
    accent = None
    if cfg.iracing_dir and cfg.cars_dir:
        car_row = con.execute("SELECT * FROM car_info WHERE car=?", (s["car"],)).fetchone()
        if car_row:
            from . import livery
            accent = livery.colors_for(cfg.cars_dir, cfg.iracing_dir, car_row["car_path"], car_row["user_id"])

    coach = None
    if cfg.coach is not None and comp:
        from . import coach as coach_mod
        coach = coach_mod.build_coach(con, s, sess, comp, trend_section, cfg.coach)

    car = s["car"] or "Unknown car"
    track = s["track"] or "Unknown track"
    day = (s["started_at"] or "")[:10]
    name = f"{day}_{slug(car)}_{slug(track)}_{slug(s['session_type'] or 'session')}_{sid}.html"
    sub = f"{s['session_type'] or 'Session'} on {day}"
    if not comp:
        sub += ". No reference lap for this car and track yet: drop one into the inbox." if not ref else ""
    path = report.render(Path(cfg.reports_dir) / name, title=f"{car} at {track}", subtitle=sub,
                         compare=comp, session=sess, trend=trend_section, coach=coach, accent=accent)
    log(f"Report: {path}")
    return path


def build_trend(con, s: dict, n: int = 5) -> dict:
    t = db.trend(con, s["combo"], s["id"], n)
    sessions = t["sessions"]
    if len(sessions) < 2:
        return {"first": True}
    labels = [f"{(x['started_at'] or '')[:10]}" for x in sessions]
    corners = []
    for name, vals in sorted(t["corners"].items(), key=lambda kv: kv[1][0][1]):
        by_sid = {sid: lost for sid, _, lost in vals}
        this = by_sid.get(s["id"])
        if this is None:
            continue
        prev_ids = [x["id"] for x in sessions if x["id"] != s["id"] and x["id"] in by_sid]
        prev = by_sid[prev_ids[-1]] if prev_ids else None
        avg = sum(by_sid.values()) / len(by_sid)
        corners.append({"name": name, "this": this, "prev": prev, "avg": avg,
                        "change": (this - prev) if prev is not None else None})
    return {"first": False, "corners": corners,
            "chart": {"labels": labels, "best": [x["best_lap_s"] for x in sessions],
                      "avg5": [x["avg5_s"] for x in sessions]},
            "sessions": sessions}
