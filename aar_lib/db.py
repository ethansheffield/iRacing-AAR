"""SQLite history. stdlib sqlite3 only."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 3
OWN_PB = "own_pb"              # the reference choice that means "your own PB" (db.own_reference)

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
CREATE INDEX IF NOT EXISTS idx_sessions_combo_started ON sessions(combo, started_at);

CREATE TABLE IF NOT EXISTS session_files (
  session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
  path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_laps (
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  run INTEGER, lap_no INTEGER, lap_time_s REAL, started_at TEXT,
  PRIMARY KEY (session_id, run, lap_no)
);
CREATE INDEX IF NOT EXISTS idx_session_laps_time ON session_laps(lap_time_s);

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
CREATE INDEX IF NOT EXISTS idx_laps_session_own_time ON laps(session_id, is_own, lap_time_s);
CREATE INDEX IF NOT EXISTS idx_laps_combo_own ON laps(combo, is_own);

CREATE TABLE IF NOT EXISTS lap_corners (
  lap_id TEXT NOT NULL, ref_lap_id TEXT NOT NULL, corner_name TEXT NOT NULL,
  lap_pct REAL, time_lost_s REAL, min_speed_kph REAL, ref_min_speed_kph REAL,
  brake_diff_m REAL, throttle_late_m REAL, peak_brake REAL, ref_peak_brake REAL,
  coast_m REAL, ref_coast_m REAL, ref_off_track INTEGER,
  apex_gear INTEGER, ref_apex_gear INTEGER,
  PRIMARY KEY (lap_id, ref_lap_id, corner_name)
);

-- refs: the CHOSEN default reference per car and track (W9; before W9 it held the fastest). lap_id is a Garage 61
-- lap_id from laps (is_own 0), or the value 'own_pb' (your own PB, found by own_reference; then lap_time_s and
-- driver are NULL). Every Garage 61 lap for the combo stays in laps and is an option in the report dropdown.
CREATE TABLE IF NOT EXISTS refs (
  combo TEXT PRIMARY KEY,
  lap_id TEXT NOT NULL, lap_time_s REAL, driver TEXT, set_at TEXT
);

-- session_ref: the reference a session's report was built with ('own_pb' or a Garage 61 lap_id). Kept across
-- report version bumps, so an older report does not move when the combo default changes.
CREATE TABLE IF NOT EXISTS session_ref (
  session_id INTEGER PRIMARY KEY,
  choice TEXT NOT NULL, set_at TEXT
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

-- channel probe (aar_lib/channels.py), one row per .ibt file; path matches ibt_files.path
CREATE TABLE IF NOT EXISTS ibt_probe (
  path TEXT PRIMARY KEY,
  car TEXT, car_path TEXT, car_id INTEGER,
  track_id INTEGER, track_name TEXT, track_config TEXT,
  tick_rate INTEGER, started_at TEXT,
  meta TEXT,                      -- JSON of channels.session_fields()
  probed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ibt_channels (
  path TEXT NOT NULL, channel TEXT NOT NULL, unit TEXT, count INTEGER,
  PRIMARY KEY (path, channel)
);

-- session facts from the .ibt YAML; probe_state 'ok' or 'probe_unavailable' (no .ibt on disk or none known)
CREATE TABLE IF NOT EXISTS session_meta (
  session_id INTEGER PRIMARY KEY,
  ibt_path TEXT, car_path TEXT, car_id INTEGER, track_name TEXT,
  track_length_m REAL, track_id INTEGER, track_config TEXT, num_turns INTEGER,
  redline_rpm REAL, sl_first_rpm REAL, sl_shift_rpm REAL, sl_last_rpm REAL, sl_blink_rpm REAL,
  gears_fwd INTEGER, est_lap_s REAL, fuel_max_l REAL, sector_starts_json TEXT, tick_rate INTEGER,
  probe_state TEXT NOT NULL, updated_at TEXT
);

-- braking zones (aar_lib/braking.py), one row per zone per clean lap, plus the reference lap's own zones.
-- lap_key: own laps S<session_id>R<run>L<lap>, a reference lap its lap_id (is_ref 1, session_id NULL).
-- ref_lap_id: the reference the row was measured against (a reference row carries its own lap_id).
-- zone_id: the zone's permanent id (S<sector>Z<n>, or Z<metres> for braking with no corner). The display label
-- is never stored here (braking.zone_label), so renaming a corner never orphans rows.
-- anchor_m: the corner map position the zone was matched to (NULL for Z zones).
-- rise_s .. metric_skips_json are the braking metrics of this one lap and zone (braking.lap_metrics); NULL when a
-- metric was skipped (metric_skips_json says why). peak_unit: 'brake' (0..1) or 'bar' (front line pressure).
-- lockup_method: 'wheel_speed' or 'proxy'. decel_bands_json: {"<band low km/h>": {"decel": m/s^2, "m": metres}}.
CREATE TABLE IF NOT EXISTS brake_zones (
  lap_key TEXT NOT NULL, ref_lap_id TEXT NOT NULL, zone_id TEXT NOT NULL,
  session_id INTEGER, run INTEGER, lap_no INTEGER, is_ref INTEGER NOT NULL DEFAULT 0,
  anchor_m REAL, tip_eligible INTEGER NOT NULL DEFAULT 0,
  brake_on_m REAL, brake_off_m REAL, min_speed_m REAL, min_speed_kph REAL,
  loss_brake_s REAL, loss_entry_s REAL,
  rise_s REAL, peak REAL, plateau_m REAL, release_m REAL, cliff INTEGER, overlap_m REAL,
  abs_cut_mean REAL, abs_share REAL, decel_mean REAL, lockup_flag INTEGER,
  peak_unit TEXT, turn_in_m REAL, brake_off_to_min_m REAL, lockup_method TEXT, decel_bands_json TEXT,
  metric_skips_json TEXT,
  updated_at TEXT,
  PRIMARY KEY (lap_key, ref_lap_id, zone_id)
);
CREATE INDEX IF NOT EXISTS idx_brake_zones_session ON brake_zones(session_id);

-- braking tips shown in a report (aar_lib/tips.py), one row per tip, so the next session can check it.
-- car, track_config: sessions.car and sessions.track (the track name includes its config).
-- metric: braking metric name (brake_point, underbraking, overbraking, rise_time, abs, trail, release, lockup,
-- scatter) or coach:<flag id>. measure: the value checked next session (brake_on_m, rise_s, ...), own_value and
-- target_value in absolute units (never deltas), so a changed reference cannot fake progress. direction: 'down' or
-- 'up', the way the tip asked the value to move; follow-through judges that move (ABS and other shares: always down).
-- phase: which loss the tip was ranked on (brake, entry, brake_entry, coach); phase_loss_s and net_loss_s at the time.
-- status: open, moving, done, retired, or withdrawn (a rebuilt report no longer shows it; never checked).
-- last_shown_session_id: the latest session whose report showed it.
CREATE TABLE IF NOT EXISTS tips (
  tip_id INTEGER PRIMARY KEY,
  car TEXT NOT NULL, track_config TEXT NOT NULL, combo TEXT,
  session_id INTEGER NOT NULL, role TEXT NOT NULL, source TEXT NOT NULL,
  metric TEXT NOT NULL, zone_id TEXT NOT NULL, label TEXT,
  measure TEXT, unit TEXT, own_value REAL, target_value REAL, tolerance REAL, direction TEXT,
  phase TEXT, phase_loss_s REAL, net_loss_s REAL,
  track_temp_c REAL, wetness INTEGER,
  ref_id TEXT, ref_label TEXT, ref_temp_c REAL,
  confidence TEXT, text TEXT, short_text TEXT,
  shown_at TEXT NOT NULL, last_shown_session_id INTEGER,
  status TEXT NOT NULL DEFAULT 'open',
  UNIQUE (session_id, role)
);
CREATE INDEX IF NOT EXISTS idx_tips_car_track_status ON tips(car, track_config, status);

-- one follow-through check of a tip in a later session. outcome: done, moving, not_yet, retired, or not_judged
-- (under 3 clean laps, coach rules not run, or the reference changed for a peak tip; the tip's status is unchanged).
CREATE TABLE IF NOT EXISTS tip_checks (
  tip_id INTEGER NOT NULL, session_id INTEGER NOT NULL,
  outcome TEXT NOT NULL, now_value REAL, progress REAL, phase_loss_s REAL, track_temp_c REAL,
  line TEXT, checked_at TEXT,
  PRIMARY KEY (tip_id, session_id)
);
"""


def cutoff_date(recent_days: float | None) -> str | None:
    """YYYY-MM-DD of the oldest day that still counts as recent, or None when there is no limit."""
    if not recent_days:
        return None
    from datetime import timedelta
    return (datetime.now(timezone.utc) - timedelta(days=recent_days)).strftime("%Y-%m-%d")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_READY: set[str] = set()          # database files whose schema is already set up in this process
_READY_LOCK = threading.Lock()


def _add_column(con, sql: str) -> None:
    """Run one ALTER TABLE ... ADD COLUMN; another process that migrated first (duplicate column) is fine."""
    try:
        con.execute(sql)
    except sqlite3.OperationalError as e:
        if "duplicate column" not in str(e).lower():
            raise


def _init_schema(con) -> None:
    # brake_zones holds derived data only (rebuilt from the .ibt on demand). An early version keyed zones on the
    # corner name; drop it so the table is recreated with permanent zone ids. A table missing any current column
    # (an older build, before the braking metrics) is dropped and rebuilt the same way.
    old = {r[1] for r in con.execute("PRAGMA table_info(brake_zones)")}
    if old and ("corner_name" in old or not set(BRAKE_ZONE_COLS) <= old):
        con.execute("DROP TABLE brake_zones")
    fresh_session_ref = not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_ref'").fetchone()
    con.executescript(SCHEMA)
    if fresh_session_ref:
        _backfill_session_ref(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    if "hidden" not in cols:
        _add_column(con, "ALTER TABLE sessions ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    if "source" not in cols:
        _add_column(con, "ALTER TABLE sessions ADD COLUMN source TEXT")
    if "direction" not in {r[1] for r in con.execute("PRAGMA table_info(tips)")}:
        _add_column(con, "ALTER TABLE tips ADD COLUMN direction TEXT")       # tips saved before the direction was kept
    lc_cols = {r[1] for r in con.execute("PRAGMA table_info(lap_corners)")}
    for col in ("apex_gear", "ref_apex_gear"):                         # #18: rows saved before keep NULL (unknown)
        if col not in lc_cols:
            _add_column(con, f"ALTER TABLE lap_corners ADD COLUMN {col} INTEGER")
    row = con.execute("SELECT MAX(version) FROM schema_version").fetchone()
    if row[0] is None:
        con.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
    elif row[0] < 3:
        repair_names(con)                              # v3: undo names mangled by the old .ibt import
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ibt_files'").fetchone():
            # files that failed on the old ASCII session-info fallback ('UserName: ? ?') get read again
            con.execute("DELETE FROM ibt_files WHERE status='error' AND error LIKE '%Error%'")
        con.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION,))
    con.commit()


def _backfill_session_ref(con) -> None:
    """First start after W9: every existing session keeps what its report compared with. refs held the fastest
    Garage 61 lap per combo, so that lap is the session's choice; a combo with none was compared with your own PB."""
    con.execute("""INSERT OR IGNORE INTO session_ref (session_id, choice, set_at)
                   SELECT s.id, COALESCE((SELECT r.lap_id FROM refs r JOIN laps l ON l.lap_id = r.lap_id
                                          WHERE r.combo = s.combo), ?), ?
                   FROM sessions s WHERE s.combo IS NOT NULL""", (OWN_PB, now()))


# ---------- name repair (schema v3) ----------

def _combo(car: str | None, track: str | None) -> str | None:
    from .loaders import slug
    return f"{slug(car)}__{slug(track)}" if car and track else None


def fixed_name(bad: str, known: set[str]) -> str:
    """The old .ibt import turned non-ASCII letters into spaces ('Autódromo' -> 'Aut dromo') and ' - ' into
    ' _ '. Return the real name when a correctly spelled one exists in `known`, else the best repair."""
    cand = bad.replace(" _ ", " - ")
    for good in known:
        if good != cand and len(good) == len(cand) and \
                all(a == b or (a in " _" and ord(b) > 127) for a, b in zip(cand, good)):
            return good
    return cand


def repair_names(con) -> int:
    """Merge car/track names split by the old decoding bug. Returns rows changed. Safe to run again."""
    changed = 0
    for col in ("car", "track"):
        names = {r[0] for t in ("sessions", "laps") for r in con.execute(f"SELECT DISTINCT {col} FROM {t}") if r[0]}
        for bad in names:
            good = fixed_name(bad, names)
            if good == bad:
                continue
            for t in ("sessions", "laps"):
                changed += con.execute(f"UPDATE {t} SET {col}=? WHERE {col}=?", (good, bad)).rowcount
    remap: dict[str, str] = {}
    for t in ("sessions", "laps"):
        for r in con.execute(f"SELECT DISTINCT car, track, combo FROM {t} WHERE combo IS NOT NULL").fetchall():
            new = _combo(r[0], r[1])
            if new and new != r[2]:
                remap[r[2]] = new
    for old, new in remap.items():
        con.execute("UPDATE sessions SET combo=? WHERE combo=?", (new, old))
        con.execute("UPDATE laps SET combo=? WHERE combo=?", (new, old))
        con.execute("UPDATE focus_blocks SET combo=? WHERE combo=?", (new, old))
        a = con.execute("SELECT * FROM refs WHERE combo=?", (old,)).fetchone()
        b = con.execute("SELECT * FROM refs WHERE combo=?", (new,)).fetchone()
        inf = float("inf")                              # an own_pb choice has no lap time
        if a and (not b or (a["lap_time_s"] or inf) < (b["lap_time_s"] or inf)):
            con.execute("DELETE FROM refs WHERE combo=?", (new,))
            con.execute("UPDATE refs SET combo=? WHERE combo=?", (new, old))
        elif a:
            con.execute("DELETE FROM refs WHERE combo=?", (old,))
    con.commit()
    return changed


MIGRATION_BACKUPS_KEEP = 3       # aar-migration-*.db copies kept in <data>/backups (the updater keeps its own)


class BackupError(Exception):
    """The safety copy before a migration could not be written. The text is meant to be shown as is."""


def _shape(con) -> dict[str, set[str]]:
    return {t: {c[1] for c in con.execute(f"PRAGMA table_info('{t}')")}
            for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _needs_migration(con) -> bool:
    """An existing database missing a table or column _init_schema makes, or at an older schema version."""
    have = _shape(con)
    if "sessions" not in have:
        return False                                   # new or empty file: nothing to keep
    ref = sqlite3.connect(":memory:")
    try:
        ref.row_factory = sqlite3.Row
        _init_schema(ref)
        if "ibt_files" in have:                        # the .ibt tables live in ibt_sync; count their changes too
            from . import ibt_sync
            ibt_sync._con(ref)
        want = _shape(ref)
    finally:
        ref.close()
    if any(not cols <= have.get(t, set()) for t, cols in want.items()):
        return True                                    # extra columns (a newer build's database) change nothing
    row = con.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return row[0] is None or row[0] < SCHEMA_VERSION


def backup_before_migration(con, path: str | Path, keep: int = MIGRATION_BACKUPS_KEEP) -> Path | None:
    """Copy the database to <its folder>/backups/aar-migration-<time>.db when the schema is about to change.
    Keeps the newest `keep`. Returns the copy, or None when nothing migrates. Raises BackupError if the copy
    fails, so a migration never runs without one; a backup that cannot be pruned never blocks opening."""
    if not _needs_migration(con):
        return None
    path = Path(path)
    folder = path.parent / "backups"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = folder / f"{path.stem}-migration-{stamp}.db"
    n = 2
    while dest.exists():
        dest = folder / f"{path.stem}-migration-{stamp}-{n}.db"
        n += 1
    try:
        folder.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(dest)
        try:
            con.backup(dst)
        finally:
            dst.close()
    except (OSError, sqlite3.Error) as e:
        try:
            dest.unlink(missing_ok=True)              # never leave a half written copy that looks like a backup
        except OSError:
            pass
        raise BackupError(f"iRacing AAR needs to make a safety copy of your history before updating it, but could "
                          f"not write to {folder}. Free some disk space or check that folder, then start the app "
                          f"again. Your history has not been changed.") from e
    old = sorted(folder.glob(f"{path.stem}-migration-*.db"), key=lambda p: p.name)
    for p in old[:-keep] if keep > 0 else old:
        if p != dest:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass                                   # locked or read only: tried again at the next migration
    return dest


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the database. Schema setup and migrations run once per file per process, not on every call
    (the app opens connections often)."""
    memory = str(path) == ":memory:"
    if not memory:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    key = str(Path(path).resolve()) if not memory else ""
    if memory or key not in _READY or not Path(path).exists():
        with _READY_LOCK:
            if not memory:
                con.execute("PRAGMA journal_mode=WAL")       # the app reads while background work writes
                backup_before_migration(con, path)          # #30: a copy before any schema change
            _init_schema(con)
            if not memory and con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ibt_files'").fetchone():
                from . import ibt_sync
                ibt_sync._con(con)                       # .ibt table changes right after the copy, not later
                con.commit()
            if not memory:
                _READY.add(key)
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


def _track_key(name: str | None) -> str:
    """Track names compared across sources: accents dropped, lowercase, letters and digits only."""
    import unicodedata
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return "".join(c for c in text if c.isalnum())


def link_lap_to_session(con, lap_id: str, lap_time_s: float, tolerance_s: float = 0.005,
                        lap_date: str | None = None) -> int | None:
    """Match an own telemetry lap to a session export row by lap time.
    - same combo: any lap of the session within the tolerance;
    - session with no combo yet (a Garage 61 export names no car or track): only the session's best lap, and the
      session takes the lap's car and track;
    - different combo: only the session's best lap on the same track (names compared by _track_key); the
      session keeps its names.
    A time match never renames a session that has a combo. With lap_date (YYYY-MM-DD) the session must also
    have started within one day of it."""
    lap = con.execute("SELECT car, track, combo FROM laps WHERE lap_id=?", (lap_id,)).fetchone()
    combo = lap["combo"] if lap else None
    rows = con.execute("""SELECT sl.session_id, sl.run, sl.lap_no, sl.lap_time_s, s.combo, s.track, s.best_lap_s
                          FROM session_laps sl JOIN sessions s ON s.id = sl.session_id
                          WHERE sl.lap_time_s > ? AND sl.lap_time_s < ?
                          AND (? IS NULL OR s.started_at IS NULL
                               OR ABS(julianday(substr(s.started_at, 1, 10)) - julianday(?)) <= 1)""",
                       (lap_time_s - tolerance_s, lap_time_s + tolerance_s, lap_date, lap_date)).fetchall()

    def rank(r) -> int | None:
        is_best = r["best_lap_s"] is not None and abs(r["best_lap_s"] - lap_time_s) <= tolerance_s
        if combo and r["combo"] == combo:
            return 0
        if r["combo"] is None:
            return 1 if is_best else None
        if lap and is_best and _track_key(r["track"]) and _track_key(r["track"]) == _track_key(lap["track"]):
            return 2
        return None

    ranked = [(rank(r), abs(r["lap_time_s"] - lap_time_s), r) for r in rows]
    ranked = sorted((x for x in ranked if x[0] is not None), key=lambda x: x[:2])
    if not ranked:
        return None
    row = ranked[0][2]
    con.execute("UPDATE laps SET session_id=?, run=?, lap_no=? WHERE lap_id=?",
                (row["session_id"], row["run"], row["lap_no"], lap_id))
    if row["combo"] is None and combo and lap["car"] and lap["track"]:
        con.execute("UPDATE sessions SET car=?, track=?, combo=? WHERE id=? AND combo IS NULL",
                    (lap["car"], lap["track"], combo, row["session_id"]))
    con.commit()
    return row["session_id"]


def update_reference(con, meta: dict) -> bool:
    """A newly added Garage 61 lap becomes the combo default, even when it is slower than the current one
    (the newest added is the default; the report dropdown switches). Returns True (the default changed)."""
    set_combo_choice(con, meta["combo"], meta["lap_id"], meta["lap_time_s"], meta["driver"])
    return True


def lap_known(con, lap_id: str) -> bool:
    return con.execute("SELECT 1 FROM laps WHERE lap_id=?", (lap_id,)).fetchone() is not None


def set_combo_choice(con, combo: str, choice: str, lap_time_s: float | None = None, driver: str | None = None) -> None:
    """Make `choice` (a Garage 61 lap_id or OWN_PB) the default reference for the combo."""
    if choice != OWN_PB and lap_time_s is None:
        r = con.execute("SELECT lap_time_s, driver FROM laps WHERE lap_id=? AND is_own=0", (choice,)).fetchone()
        if not r:
            raise ValueError(f"No reference lap {choice}")
        lap_time_s, driver = r["lap_time_s"], r["driver"]
    con.execute("INSERT OR REPLACE INTO refs VALUES (?,?,?,?,?)",
                (combo, choice, None if choice == OWN_PB else lap_time_s, None if choice == OWN_PB else driver, now()))
    con.commit()


def combo_choice(con, combo: str) -> str | None:
    r = con.execute("SELECT lap_id FROM refs WHERE combo=?", (combo,)).fetchone()
    return r["lap_id"] if r else None


def session_choice(con, session_id: int) -> str | None:
    r = con.execute("SELECT choice FROM session_ref WHERE session_id=?", (session_id,)).fetchone()
    return r["choice"] if r else None


def set_session_choice(con, session_id: int, choice: str) -> None:
    con.execute("INSERT OR REPLACE INTO session_ref VALUES (?,?,?)", (session_id, choice, now()))
    con.commit()


def reference_lap(con, combo: str, lap_id: str):
    """A Garage 61 lap of this combo with its telemetry file still on disk, else None."""
    r = con.execute("SELECT * FROM laps WHERE lap_id=? AND combo=? AND is_own=0", (lap_id, combo)).fetchone()
    if r and r["source_file"] and Path(r["source_file"]).exists():
        return dict(r)
    return None


def resolve_reference(con, session: dict) -> tuple[dict | None, str | None]:
    """The reference a session's report uses: (lap row, stored choice string) or (None, None).
    Order: this session's stored choice, else the combo default, else your own PB. A Garage 61 choice whose lap file
    is gone falls back to your own PB. The returned choice is what to store for the session ('own_pb' or a lap_id)."""
    combo, sid = session.get("combo"), session["id"]
    if not combo:
        return None, None
    choice = session_choice(con, sid) or combo_choice(con, combo)
    if choice and choice != OWN_PB:
        lap = reference_lap(con, combo, choice)
        if lap:
            return lap, choice
    own = own_reference(con, combo, sid)
    return (own, OWN_PB) if own else (None, None)


def reference_options(con, session: dict) -> dict:
    """What the report dropdown lists for the session's combo: Garage 61 laps, newest added first, then
    'Your PB' (when one exists), and which one this report uses."""
    combo, sid = session.get("combo"), session["id"]
    if not combo:
        return {"options": [], "current": None}
    options = []
    for r in con.execute("SELECT * FROM laps WHERE combo=? AND is_own=0 ORDER BY created_at DESC, id DESC", (combo,)):
        if r["source_file"] and Path(r["source_file"]).exists():
            options.append({"choice": r["lap_id"], "kind": "g61", "driver": r["driver"], "lap_time_s": r["lap_time_s"],
                            "added_at": r["created_at"]})
    own = own_reference(con, combo, sid)
    if own:
        options.append({"choice": OWN_PB, "kind": "own_pb", "driver": None, "lap_time_s": own["lap_time_s"],
                        "added_at": None, "started_at": own.get("started_at")})
    _lap, current = resolve_reference(con, session)
    return {"options": options, "current": current}


def save_corners(con, lap_id: str, ref_lap_id: str, rows: list[dict]) -> None:
    for r in rows:
        con.execute("""INSERT OR REPLACE INTO lap_corners (lap_id, ref_lap_id, corner_name, lap_pct, time_lost_s,
                       min_speed_kph, ref_min_speed_kph, brake_diff_m, throttle_late_m, peak_brake, ref_peak_brake,
                       coast_m, ref_coast_m, ref_off_track, apex_gear, ref_apex_gear)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (lap_id, ref_lap_id, r["name"], r["lap_pct"], r["time_lost_s"], r["me_min_kph"],
                     r["ref_min_kph"], r["brake_diff_m"], r["throttle_late_m"], r["me_peak_brake"],
                     r["ref_peak_brake"], r["me_coast_m"], r["ref_coast_m"], int(r["ref_off_track"]),
                     r.get("me_apex_gear"), r.get("ref_apex_gear")))
    con.commit()


# ---------- reads ----------

def reference_for(con, combo: str):
    r = con.execute("SELECT r.*, l.source_file FROM refs r JOIN laps l ON l.lap_id = r.lap_id WHERE r.combo=?",
                    (combo,)).fetchone()
    return dict(r) if r else None


SAME_DRIVE_S = 0.002          # two own laps this close in time are the same drive seen twice (.ibt and Garage 61)


def own_reference(con, combo: str, session_id: int | None = None):
    """Automatic reference when no Garage 61 lap exists: your fastest own lap on this car and track whose
    telemetry file still exists. If that lap is this session's own best, the next fastest from another
    session is used, so a PB session is compared with your previous best. None when there is nothing to use."""
    rows = con.execute("""SELECT l.*, s.started_at FROM laps l LEFT JOIN sessions s ON s.id = l.session_id
                          WHERE l.combo=? AND l.is_own=1 AND COALESCE(s.hidden, 0) = 0
                          ORDER BY l.lap_time_s""", (combo,)).fetchall()
    this = best_own_lap(con, session_id) if session_id else None
    for r in rows:
        r = dict(r)
        if this and (r["lap_id"] == this["lap_id"] or r["session_id"] == session_id):
            continue
        if this and abs(r["lap_time_s"] - this["lap_time_s"]) < SAME_DRIVE_S:
            continue                  # the Garage 61 copy of this same lap (not linked or not hidden yet)
        if r["source_file"] and Path(r["source_file"]).exists():
            r["auto"] = True
            r["is_previous_best"] = bool(this and this["lap_time_s"] <= r["lap_time_s"])
            return r
    return None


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


def trend(con, combo: str, upto_session_id: int, n: int = 5, ref_lap_id: str | None = None) -> dict:
    """Last n sessions on this combo up to and including upto_session_id, oldest first,
    plus per-corner time lost for each session's best own lap against the CURRENT reference."""
    this = session(con, upto_session_id)
    rows = con.execute("""SELECT * FROM sessions WHERE combo=? AND started_at <= ? AND hidden = 0
                          ORDER BY started_at DESC LIMIT ?""", (combo, this["started_at"], n)).fetchall()
    sess = [dict(r) for r in reversed(rows)]
    if ref_lap_id is None:
        ref = reference_for(con, combo)
        ref_lap_id = ref["lap_id"] if ref else None
    corners: dict[str, list] = {}
    for s in sess:
        lap = best_own_lap(con, s["id"])
        if not lap or not ref_lap_id:
            continue
        for c in con.execute("SELECT corner_name, lap_pct, time_lost_s FROM lap_corners WHERE lap_id=? AND ref_lap_id=?",
                             (lap["lap_id"], ref_lap_id)):
            corners.setdefault(c["corner_name"], []).append((s["id"], c["lap_pct"], c["time_lost_s"]))
    return {"sessions": sess, "corners": corners}


# ---------- channel probe and session meta (aar_lib/channels.py) ----------

PROBE_OK = "ok"
PROBE_UNAVAILABLE = "probe_unavailable"

SESSION_META_FIELDS = ("track_length_m", "track_id", "track_config", "track_name", "num_turns", "redline_rpm",
                       "sl_first_rpm", "sl_shift_rpm", "sl_last_rpm", "sl_blink_rpm", "gears_fwd", "est_lap_s",
                       "fuel_max_l", "car_id", "car_path")


def save_probe(con, path: str, probe: dict) -> None:
    """Store a channels.probe() result for one .ibt file (replaces any earlier probe of that path)."""
    import json
    path = str(path)
    con.execute("""INSERT OR REPLACE INTO ibt_probe (path, car, car_path, car_id, track_id, track_name, track_config,
                   tick_rate, started_at, meta, probed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (path, probe.get("car"), probe.get("car_path"), probe.get("car_id"), probe.get("track_id"),
                 probe.get("track_name"), probe.get("track_config"), probe.get("tick_rate"), probe.get("started_at"),
                 json.dumps(probe.get("meta") or {}), now()))
    con.execute("DELETE FROM ibt_channels WHERE path=?", (path,))
    con.executemany("INSERT INTO ibt_channels VALUES (?,?,?,?)",
                    [(path, n, c.get("unit"), c.get("count")) for n, c in (probe.get("channels") or {}).items()])
    con.commit()


def ibt_probe(con, path: str) -> dict | None:
    """Stored probe of one .ibt file, with `meta` parsed back to a dict. None when it was never probed."""
    import json
    r = con.execute("SELECT * FROM ibt_probe WHERE path=?", (str(path),)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["meta"] = json.loads(d["meta"] or "{}")
    except ValueError:
        d["meta"] = {}
    return d


def ibt_channels(con, path: str) -> dict[str, tuple[str, int]]:
    """{channel: (unit, count)} for one probed .ibt file. Empty when it was never probed."""
    return {r["channel"]: (r["unit"], r["count"])
            for r in con.execute("SELECT channel, unit, count FROM ibt_channels WHERE path=?", (str(path),))}


def save_session_meta(con, session_id: int, fields: dict | None, probe_state: str,
                      ibt_path: str | None = None, tick_rate: int | None = None) -> None:
    """Write the session_meta row. fields is channels.session_fields() output (or {} when unavailable)."""
    import json
    f = fields or {}
    starts = f.get("sector_starts")
    con.execute(f"""INSERT OR REPLACE INTO session_meta
                    (session_id, ibt_path, {", ".join(SESSION_META_FIELDS)}, sector_starts_json, tick_rate,
                     probe_state, updated_at)
                    VALUES ({", ".join("?" * (len(SESSION_META_FIELDS) + 6))})""",
                (session_id, ibt_path, *[f.get(k) for k in SESSION_META_FIELDS],
                 json.dumps(starts) if starts is not None else None, tick_rate, probe_state, now()))
    con.commit()


def session_meta(con, session_id: int) -> dict | None:
    """The session_meta row with `sector_starts` parsed to a list. None when the session was never probed."""
    import json
    r = con.execute("SELECT * FROM session_meta WHERE session_id=?", (session_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["sector_starts"] = json.loads(d["sector_starts_json"]) if d["sector_starts_json"] else None
    except ValueError:
        d["sector_starts"] = None
    return d


# ---------- braking zones (aar_lib/braking.py) ----------

BRAKE_ZONE_COLS = ("lap_key", "ref_lap_id", "zone_id", "session_id", "run", "lap_no", "is_ref", "anchor_m",
                   "tip_eligible", "brake_on_m", "brake_off_m", "min_speed_m", "min_speed_kph", "loss_brake_s",
                   "loss_entry_s", "rise_s", "peak", "plateau_m", "release_m", "cliff", "overlap_m", "abs_cut_mean",
                   "abs_share", "decel_mean", "lockup_flag", "peak_unit", "turn_in_m", "brake_off_to_min_m",
                   "lockup_method", "decel_bands_json", "metric_skips_json")


def replace_brake_zones(con, session_id: int, ref_lap_id: str, rows: list[dict]) -> None:
    """Replace a session's zone rows measured against ref_lap_id, and the reference's own rows, with `rows`
    (dicts keyed by BRAKE_ZONE_COLS; missing keys are stored as NULL). One transaction."""
    con.execute("DELETE FROM brake_zones WHERE session_id=? AND ref_lap_id=?", (session_id, ref_lap_id))
    con.execute("DELETE FROM brake_zones WHERE is_ref=1 AND lap_key=? AND ref_lap_id=?", (ref_lap_id, ref_lap_id))
    stamp = now()
    defaults = {"is_ref": 0, "tip_eligible": 0}
    con.executemany(f"""INSERT OR REPLACE INTO brake_zones ({", ".join(BRAKE_ZONE_COLS)}, updated_at)
                        VALUES ({", ".join("?" * (len(BRAKE_ZONE_COLS) + 1))})""",
                    [tuple(r.get(c) if r.get(c) is not None else defaults.get(c) for c in BRAKE_ZONE_COLS)
                     + (stamp,) for r in rows])
    con.commit()


def brake_zones(con, *, session_id: int | None = None, lap_key: str | None = None,
                ref_lap_id: str | None = None) -> list[dict]:
    """Stored zone rows, filtered by any of session_id, lap_key and ref_lap_id, ordered by lap and brake point.
    The reference's own rows: lap_key=<ref lap_id>, ref_lap_id=<ref lap_id>."""
    where, args = [], []
    for col, val in (("session_id", session_id), ("lap_key", lap_key), ("ref_lap_id", ref_lap_id)):
        if val is not None:
            where.append(f"{col}=?")
            args.append(val)
    sql = "SELECT * FROM brake_zones" + (" WHERE " + " AND ".join(where) if where else "")
    return [dict(r) for r in con.execute(sql + " ORDER BY run, lap_no, lap_key, brake_on_m", args)]


# ---------- braking tips and their follow-through (aar_lib/tips.py) ----------

TIP_COLS = ("car", "track_config", "combo", "session_id", "role", "source", "metric", "zone_id", "label", "measure",
            "unit", "own_value", "target_value", "tolerance", "direction", "phase", "phase_loss_s", "net_loss_s",
            "track_temp_c", "wetness", "ref_id", "ref_label", "ref_temp_c", "confidence", "text", "short_text")
TIP_STATUSES = ("open", "moving", "done", "retired")


def save_tip(con, row: dict) -> int:
    """Insert a tip (status open), or replace the content of this session's tip in the same role (a report shown
    again). Returns its tip_id; the id of an existing row never changes, so its follow-through checks stay linked."""
    vals = [row.get(c) for c in TIP_COLS]
    upd = ", ".join(f"{c}=excluded.{c}" for c in TIP_COLS if c not in ("session_id", "role"))
    con.execute(f"""INSERT INTO tips ({", ".join(TIP_COLS)}, shown_at, last_shown_session_id, status)
                    VALUES ({", ".join("?" * (len(TIP_COLS) + 3))})
                    ON CONFLICT(session_id, role) DO UPDATE SET {upd}, shown_at=excluded.shown_at,
                    status=CASE WHEN tips.status='withdrawn' THEN 'open' ELSE tips.status END""",
                (*vals, now(), row.get("session_id"), "open"))
    con.commit()
    r = con.execute("SELECT tip_id FROM tips WHERE session_id=? AND role=?",
                    (row.get("session_id"), row.get("role"))).fetchone()
    return int(r["tip_id"])


def tip(con, tip_id: int) -> dict | None:
    r = con.execute("SELECT * FROM tips WHERE tip_id=?", (tip_id,)).fetchone()
    return dict(r) if r else None


def tips_to_check(con, car: str, track_config: str, session_id: int) -> list[dict]:
    """Tips a session checks: those last shown in the most recent earlier session (by start time) on this car and
    track config that are still open or moving, plus any already checked by this session (a report rebuilt)."""
    this = session(con, session_id)
    if not this:
        return []
    checked = [dict(r) for r in con.execute("""SELECT t.* FROM tips t JOIN tip_checks c ON c.tip_id = t.tip_id
                                               WHERE c.session_id=? AND t.car=? AND t.track_config=?
                                                 AND t.status <> 'withdrawn'""",
                                            (session_id, car, track_config))]
    if checked:
        return checked
    prev = con.execute("""SELECT t.last_shown_session_id AS sid FROM tips t
                          JOIN sessions s ON s.id = t.last_shown_session_id
                          WHERE t.car=? AND t.track_config=? AND t.last_shown_session_id<>?
                            AND COALESCE(s.started_at, '') < COALESCE(?, '')
                          ORDER BY s.started_at DESC LIMIT 1""",
                       (car, track_config, session_id, this.get("started_at"))).fetchone()
    if not prev:
        return []
    return [dict(r) for r in con.execute("""SELECT * FROM tips WHERE car=? AND track_config=? AND
                                            last_shown_session_id=? AND status IN ('open', 'moving')
                                            ORDER BY role""", (car, track_config, prev["sid"]))]


def drop_session_tip(con, session_id: int, role: str) -> None:
    """A rebuilt report of session_id no longer shows its own tip in this role (FIX or STOP): delete the row, or,
    when a later session already checked it, mark it withdrawn so follow-through never checks it again."""
    r = con.execute("SELECT tip_id FROM tips WHERE session_id=? AND role=?", (session_id, role)).fetchone()
    if not r:
        return
    if con.execute("SELECT 1 FROM tip_checks WHERE tip_id=? LIMIT 1", (r["tip_id"],)).fetchone():
        con.execute("UPDATE tips SET status='withdrawn' WHERE tip_id=?", (r["tip_id"],))
    else:
        con.execute("DELETE FROM tips WHERE tip_id=?", (r["tip_id"],))
    con.commit()


def save_tip_check(con, tip_id: int, session_id: int, check: dict, status: str | None) -> None:
    """Store one follow-through check; status (open, moving, done, retired) updates the tip, None (a not judged
    check) leaves it unchanged. A repeated or not judged tip is marked as shown in this session, so the next
    session checks it again."""
    con.execute("""INSERT OR REPLACE INTO tip_checks (tip_id, session_id, outcome, now_value, progress, phase_loss_s,
                   track_temp_c, line, checked_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (tip_id, session_id, check.get("outcome"), check.get("now_value"), check.get("progress"),
                 check.get("phase_loss_s"), check.get("track_temp_c"), check.get("line"), now()))
    if status in TIP_STATUSES:
        con.execute("UPDATE tips SET status=? WHERE tip_id=?", (status, tip_id))
    if check.get("repeat"):
        con.execute("UPDATE tips SET last_shown_session_id=? WHERE tip_id=?", (session_id, tip_id))
    con.commit()


def tip_checks(con, tip_id: int) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM tip_checks WHERE tip_id=? ORDER BY checked_at", (tip_id,))]
