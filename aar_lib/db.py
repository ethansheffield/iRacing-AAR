"""SQLite history. stdlib sqlite3 only."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY,
  export_file TEXT UNIQUE NOT NULL,
  car TEXT, track TEXT, combo TEXT,
  session_type TEXT, started_at TEXT,
  best_lap_s REAL, theoretical_best_s REAL, avg5_s REAL, sigma_s REAL,
  track_temp REAL, air_temp REAL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_files (
  session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
  path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_laps (
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  run INTEGER, lap_no INTEGER, lap_time_s REAL, started_at TEXT,
  PRIMARY KEY (session_id, run, lap_no)
);

CREATE TABLE IF NOT EXISTS laps (
  id INTEGER PRIMARY KEY,
  lap_id TEXT UNIQUE NOT NULL,
  session_id INTEGER REFERENCES sessions(id),
  driver TEXT, is_own INTEGER NOT NULL,
  car TEXT, track TEXT, combo TEXT,
  lap_time_s REAL, source_file TEXT,
  run INTEGER, lap_no INTEGER,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lap_corners (
  lap_id TEXT NOT NULL, ref_lap_id TEXT NOT NULL, corner_name TEXT NOT NULL,
  lap_pct REAL, time_lost_s REAL, min_speed_kph REAL, ref_min_speed_kph REAL,
  brake_diff_m REAL, throttle_late_m REAL, peak_brake REAL, ref_peak_brake REAL,
  coast_m REAL, ref_coast_m REAL, ref_off_track INTEGER,
  PRIMARY KEY (lap_id, ref_lap_id, corner_name)
);

CREATE TABLE IF NOT EXISTS refs (
  combo TEXT PRIMARY KEY,
  lap_id TEXT NOT NULL, lap_time_s REAL, driver TEXT, set_at TEXT
);

CREATE TABLE IF NOT EXISTS car_info (
  car TEXT PRIMARY KEY, car_path TEXT, user_id INTEGER
);

CREATE TABLE IF NOT EXISTS focus_blocks (
  id INTEGER PRIMARY KEY,
  combo TEXT NOT NULL, flag_id TEXT NOT NULL, corner_name TEXT,
  label TEXT, metric TEXT, target REAL,
  started_session_id INTEGER, sessions_planned INTEGER DEFAULT 3,
  sessions_done INTEGER DEFAULT 0, hits_in_row INTEGER DEFAULT 0,
  last_session_id INTEGER,
  status TEXT DEFAULT 'active'
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str | Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        con.execute("PRAGMA journal_mode=WAL")       # the app reads while background work writes
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    if "hidden" not in cols:
        con.execute("ALTER TABLE sessions ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    if "source" not in cols:
        con.execute("ALTER TABLE sessions ADD COLUMN source TEXT")
    if con.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
        con.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
    con.commit()
    return con


# ---------- writes (all idempotent) ----------

def upsert_session(con, *, export_file: str, session_type: str, stats: dict, laps: list[dict],
                   car: str | None = None, track: str | None = None, combo: str | None = None) -> int:
    row = con.execute("SELECT id FROM sessions WHERE export_file = ?", (export_file,)).fetchone()
    vals = (car, track, combo, session_type, stats.get("started_at"), stats["best_lap_s"],
            stats["theoretical_best_s"], stats["avg5_s"], stats["consistency_sigma_s"],
            stats.get("track_temp_c"), stats.get("air_temp_c"))
    if row:
        sid = row["id"]
        con.execute("""UPDATE sessions SET car=COALESCE(?,car), track=COALESCE(?,track), combo=COALESCE(?,combo),
                       session_type=?, started_at=?, best_lap_s=?, theoretical_best_s=?, avg5_s=?, sigma_s=?,
                       track_temp=?, air_temp=? WHERE id=?""", vals + (sid,))
    else:
        sid = con.execute("""INSERT INTO sessions (car, track, combo, session_type, started_at, best_lap_s,
                             theoretical_best_s, avg5_s, sigma_s, track_temp, air_temp, export_file, created_at)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", vals + (export_file, now())).lastrowid
    for lp in laps:
        con.execute("INSERT OR REPLACE INTO session_laps VALUES (?,?,?,?,?)",
                    (sid, lp["run"], lp["lap"], lp["lap_time_s"], lp.get("started_at")))
    con.commit()
    return sid


def set_session_combo(con, session_id: int, car: str, track: str, combo: str) -> None:
    con.execute("UPDATE sessions SET car=?, track=?, combo=? WHERE id=?", (car, track, combo, session_id))
    con.commit()


def upsert_lap(con, meta: dict, *, is_own: bool, source_file: str) -> None:
    con.execute("""INSERT INTO laps (lap_id, driver, is_own, car, track, combo, lap_time_s, source_file, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(lap_id) DO UPDATE SET source_file=excluded.source_file""",
                (meta["lap_id"], meta["driver"], int(is_own), meta["car"], meta["track"], meta["combo"],
                 meta["lap_time_s"], source_file, now()))
    con.commit()


def link_lap_to_session(con, lap_id: str, lap_time_s: float, tolerance_s: float = 0.005) -> int | None:
    """Match an own telemetry lap to a session export row by lap time."""
    row = con.execute("""SELECT session_id, run, lap_no FROM session_laps
                         WHERE ABS(lap_time_s - ?) < ? ORDER BY ABS(lap_time_s - ?) LIMIT 1""",
                      (lap_time_s, tolerance_s, lap_time_s)).fetchone()
    if not row:
        return None
    con.execute("UPDATE laps SET session_id=?, run=?, lap_no=? WHERE lap_id=?",
                (row["session_id"], row["run"], row["lap_no"], lap_id))
    con.commit()
    return row["session_id"]


def update_reference(con, meta: dict) -> bool:
    """Keep the fastest reference lap per combo. Returns True if this lap became the reference."""
    cur = con.execute("SELECT lap_time_s FROM refs WHERE combo=?", (meta["combo"],)).fetchone()
    if cur and cur["lap_time_s"] <= meta["lap_time_s"]:
        return False
    con.execute("INSERT OR REPLACE INTO refs VALUES (?,?,?,?,?)",
                (meta["combo"], meta["lap_id"], meta["lap_time_s"], meta["driver"], now()))
    con.commit()
    return True


def save_corners(con, lap_id: str, ref_lap_id: str, rows: list[dict]) -> None:
    for r in rows:
        con.execute("INSERT OR REPLACE INTO lap_corners VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (lap_id, ref_lap_id, r["name"], r["lap_pct"], r["time_lost_s"], r["me_min_kph"],
                     r["ref_min_kph"], r["brake_diff_m"], r["throttle_late_m"], r["me_peak_brake"],
                     r["ref_peak_brake"], r["me_coast_m"], r["ref_coast_m"], int(r["ref_off_track"])))
    con.commit()


# ---------- reads ----------

def reference_for(con, combo: str):
    r = con.execute("SELECT r.*, l.source_file FROM refs r JOIN laps l ON l.lap_id = r.lap_id WHERE r.combo=?",
                    (combo,)).fetchone()
    return dict(r) if r else None


def best_own_lap(con, session_id: int):
    r = con.execute("""SELECT * FROM laps WHERE session_id=? AND is_own=1 ORDER BY lap_time_s LIMIT 1""",
                    (session_id,)).fetchone()
    return dict(r) if r else None


def session(con, session_id: int):
    r = con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    return dict(r) if r else None


def counts(con) -> dict:
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("sessions", "session_laps", "laps", "lap_corners", "refs", "focus_blocks")}


def trend(con, combo: str, upto_session_id: int, n: int = 5) -> dict:
    """Last n sessions on this combo up to and including upto_session_id, oldest first,
    plus per-corner time lost for each session's best own lap against the CURRENT reference."""
    this = session(con, upto_session_id)
    rows = con.execute("""SELECT * FROM sessions WHERE combo=? AND started_at <= ? AND hidden = 0
                          ORDER BY started_at DESC LIMIT ?""", (combo, this["started_at"], n)).fetchall()
    sess = [dict(r) for r in reversed(rows)]
    ref = reference_for(con, combo)
    corners: dict[str, list] = {}
    for s in sess:
        lap = best_own_lap(con, s["id"])
        if not lap or not ref:
            continue
        for c in con.execute("SELECT corner_name, lap_pct, time_lost_s FROM lap_corners WHERE lap_id=? AND ref_lap_id=?",
                             (lap["lap_id"], ref["lap_id"])):
            corners.setdefault(c["corner_name"], []).append((s["id"], c["lap_pct"], c["time_lost_s"]))
    return {"sessions": sess, "corners": corners}
