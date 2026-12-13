"""Keeps track of which .ibt files have been read, so each file is read once, ever.

Two ways in:
  new_sessions()   after you leave a session: reads files changed in the last couple of days
  history_step()   while idle: reads a few older files at a time until all history is in
Both group files by session and write export + best-lap files into the inbox for the pipeline.

The PB scan (scan_step, issue 48 pass 1) is a third, lighter way: on first launch it reads the lap times of every
file not read yet, newest first, and keeps only each session's best lap per car and track in ibt_scan. No exports,
no reports. The library uses those times for personal bests until the full import of that history arrives.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from . import ibt_import

SCHEMA = """
CREATE TABLE IF NOT EXISTS car_info (car TEXT PRIMARY KEY, car_path TEXT, user_id INTEGER);
CREATE TABLE IF NOT EXISTS ibt_files (
  path TEXT PRIMARY KEY, name TEXT, size INTEGER, mtime REAL,
  session_key TEXT, laps INTEGER, status TEXT, error TEXT, imported_at TEXT, summary TEXT, tries INTEGER,
  last_error TEXT
);
-- later sessions of a file that runs on across a session change (ibt_files holds the first one)
CREATE TABLE IF NOT EXISTS ibt_segments (
  path TEXT, seg INTEGER, session_key TEXT, laps INTEGER, summary TEXT, PRIMARY KEY (path, seg)
);
-- PB scan (scan_step): one row per session part of a file (seg 0 is the first), best lap only. status 'ok' or
-- 'error' (unreadable; left for the full import, which retries). size and mtime tell a changed file.
CREATE TABLE IF NOT EXISTS ibt_scan (
  path TEXT, seg INTEGER, size INTEGER, mtime REAL, combo TEXT, car TEXT, track TEXT, started_at TEXT,
  best_lap_s REAL, status TEXT, scanned_at TEXT, PRIMARY KEY (path, seg)
);
"""
SETTLE_S = 20          # a file modified more recently than this may still be written by iRacing
ERROR_RETRY_S = 15 * 60   # a file that failed to read (locked by antivirus, OneDrive, iRacing) is tried again after this
ERROR_MAX_TRIES = 3       # ... up to this many reads in all; after that it is left alone until it changes


def _con(con):
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(ibt_files)")}
    # older databases; NULL tries counts as one try. last_error: a re-read of a file whose good result is kept
    for name, kind in (("summary", "TEXT"), ("tries", "INTEGER"), ("last_error", "TEXT")):
        if name not in cols:
            try:
                con.execute(f"ALTER TABLE ibt_files ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError as e:      # another connection added it first
                if "duplicate column" not in str(e).lower():
                    raise
    return con


def _attempted(text) -> float:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _retry_due(con, now: float) -> set[str]:
    """Files that failed to read, fewer than ERROR_MAX_TRIES times, whose backoff has passed: read them again."""
    rows = con.execute("SELECT path, imported_at FROM ibt_files WHERE (status='error' OR last_error IS NOT NULL) "
                       "AND COALESCE(tries, 1) < ?",
                       (ERROR_MAX_TRIES,)).fetchall()
    return {r["path"] for r in rows if now - _attempted(r["imported_at"]) >= ERROR_RETRY_S}


def _stale(con) -> set[str]:
    """Files that read fine (status 'ok') but have no stored summary (older databases) or one of an older
    version. They are read again (start lap flag, pit lane fix, iRacing -1 laps). Files with no laps or with
    errors have no summary by design and are not retried."""
    cur = f'{{"v": {ibt_import.SUMMARY_VERSION},'
    return {r["path"] for r in con.execute(
        "SELECT path FROM ibt_files WHERE status='ok' AND (summary IS NULL OR substr(summary, 1, ?) != ?)",
        (len(cur), cur))}


def pending(con, iracing_dir: str, max_age_days: float | None = None, now: float | None = None,
            min_age_days: float | None = None) -> list[Path]:
    """Files not read yet (or changed since), oldest first, skipping ones still being written.
    max_age_days keeps only recent files, min_age_days keeps only files older than that."""
    _con(con)
    folder = Path(iracing_dir) / "telemetry"
    if not folder.exists():
        return []
    now = now or time.time()
    known = {r["path"]: (r["size"], r["mtime"]) for r in con.execute("SELECT path, size, mtime FROM ibt_files")}
    # Files read with an older lap summary version are read again (start lap flag, pit lane fix, iRacing -1 laps).
    stale = _stale(con)
    # Files that failed to read are tried again once the backoff has passed, a few times at most.
    stale |= _retry_due(con, now)
    out = []
    for p in folder.glob("*.ibt"):
        try:
            st = p.stat()
        except OSError:
            continue
        if now - st.st_mtime < SETTLE_S:
            continue
        if max_age_days is not None and now - st.st_mtime > max_age_days * 86400:
            continue
        if min_age_days is not None and now - st.st_mtime <= min_age_days * 86400:
            continue
        k = known.get(str(p))
        if k and str(p) not in stale and k[0] == st.st_size and abs(k[1] - st.st_mtime) < 1:
            continue
        out.append((st.st_mtime, p))
    return [p for _, p in sorted(out)]


def import_files(con, files: list[Path], *, inbox_dir: str, driver_name: str, log=print,
                 should_stop=lambda: False, pause_s: float = 0) -> int:
    """Read files, record them, rebuild the session groups they touch. Returns files written to the inbox."""
    _con(con)
    touched: dict[str, list] = {}
    fresh: dict[str, ibt_import.FileLaps] = {}       # lap summaries only; no telemetry is kept in memory
    for p in files:
        if should_stop():
            break
        st = p.stat()
        summary = None
        segments: list = []
        prev = con.execute("SELECT status, size, mtime, tries, last_error, summary FROM ibt_files WHERE path=?",
                           (str(p),)).fetchone()
        try:
            fl = ibt_import.laps_from_file(p)
            segments = [g for g in fl.segments if g.laps]
            any_laps = bool(fl.laps or segments)
            status, err, key, n = ("ok" if any_laps else "no laps"), None, fl.session_key, len(fl.laps)
            if any_laps:
                summary = ibt_import.summary_to_json(fl)
            for g in ([fl] if fl.laps else []) + segments:
                fresh[(str(p), g.session_key)] = g
                touched.setdefault(g.session_key, [])
            m = fl.meta
            if m.get("car_path"):
                con.execute("INSERT OR REPLACE INTO car_info VALUES (?,?,?)", (m["car"], m["car_path"], m.get("user_id")))
            if getattr(fl, "probe", None):
                try:                                           # channel probe (channels.py); never stops the import
                    from . import db
                    db.save_probe(con, str(p), fl.probe)
                except Exception as e:
                    log(f"Channel probe not stored for {p.name}: {type(e).__name__}: {e}")
        except Exception as e:                                 # a corrupt or half-written file
            status, err, key, n = "error", f"{type(e).__name__}: {e}", None, 0
            segments = []
            log(f"Could not read {p.name}: {err}")
        tries = None
        if status == "error":                                  # failed reads of the same unchanged file, counted
            failed_before = prev is not None and (prev["status"] == "error" or prev["last_error"] is not None)
            same = failed_before and prev["size"] == st.st_size and abs((prev["mtime"] or 0) - st.st_mtime) < 1
            tries = (prev["tries"] or 1) + 1 if same else 1
            if prev is not None and prev["status"] == "ok" and \
                    ibt_import.summary_from_json(str(p), prev["summary"]) is not None:
                # A re-read of a file that read fine before failed (locked, half synced): keep its stored result
                # and segments, record the error, and try again after the backoff.
                con.execute("UPDATE ibt_files SET size=?, mtime=?, last_error=?, tries=?, imported_at=? WHERE path=?",
                            (st.st_size, st.st_mtime, err, tries,
                             datetime.now(timezone.utc).isoformat(timespec="seconds"), str(p)))
                con.commit()
                if pause_s:
                    time.sleep(pause_s)
                continue
        con.execute("""INSERT OR REPLACE INTO ibt_files
                       (path, name, size, mtime, session_key, laps, status, error, imported_at, summary, tries,
                        last_error)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)""",
                    (str(p), p.name, st.st_size, st.st_mtime, key, n, status, err,
                     datetime.now(timezone.utc).isoformat(timespec="seconds"), summary, tries))
        con.execute("DELETE FROM ibt_segments WHERE path=?", (str(p),))
        for i, g in enumerate(segments, start=1):
            con.execute("INSERT OR REPLACE INTO ibt_segments VALUES (?,?,?,?,?)",
                        (str(p), i, g.session_key, len(g.laps),
                         ibt_import.summary_to_json(g)))
        con.commit()
        if pause_s:
            time.sleep(pause_s)

    written = 0
    for key in touched:
        group = []
        rows = con.execute("SELECT path, summary, 'file' AS source FROM ibt_files WHERE session_key=? AND laps > 0 "
                           "UNION ALL SELECT path, summary, 'segment' FROM ibt_segments WHERE session_key=? AND laps > 0",
                           (key, key)).fetchall()
        for r in rows:
            path = r["path"]
            if (path, key) in fresh:
                group.append(fresh[(path, key)])
            else:
                # earlier files of the same session come from the stored summary, not from the .ibt itself, so a
                # run stays in the session (and keeps its run number) after its .ibt was deleted
                fl = ibt_import.summary_from_json(path, r["summary"])
                if fl is None and not Path(path).exists():      # deleted: an older summary beats losing the run
                    fl = ibt_import.summary_from_json(path, r["summary"], any_version=True)
                if fl is None and Path(path).exists():
                    try:
                        whole = ibt_import.laps_from_file(path)
                        # the part of the file that belongs to this session (a later segment, or the first part)
                        fl = next((g for g in [whole] + whole.segments if g.session_key == key), None)
                        if r["source"] == "file" and fl is whole:
                            con.execute("UPDATE ibt_files SET summary=? WHERE path=?",
                                        (ibt_import.summary_to_json(whole), path))
                            con.commit()
                    except Exception:
                        fl = None
                if fl is not None:
                    group.append(fl)
        if group:
            out = ibt_import.build_group(group, driver_name, inbox_dir)
            written += len(out)
            meta = group[0].meta
            best = min((l["lap_time_s"] for f in group for l in f.laps
                           if not l["pit_in"] and not l["pit_out"] and not l.get("start_lap")),
                       default=None)
            log(f"Read {meta['session_type']} {meta['car']} @ {meta['track']}: "
                f"{sum(len(f.laps) for f in group)} laps" + (f", best {best:.3f}s" if best else ""))
    return written


def new_sessions(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, log=print) -> int:
    files = pending(con, iracing_dir, max_age_days=2)
    return import_files(con, files, inbox_dir=inbox_dir, driver_name=driver_name, log=log) if files else 0


def history_step(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, batch: int = 5,
                 pause_s: float = 2, log=print, should_stop=lambda: False,
                 recent_days: float | None = None) -> tuple[int, int]:
    """Read up to `batch` not-yet-read files (only files from the last `recent_days` when given).
    Returns (files written to inbox, files still left)."""
    files = pending(con, iracing_dir, max_age_days=recent_days)
    if not files:
        return 0, 0
    n = import_files(con, files[:batch], inbox_dir=inbox_dir, driver_name=driver_name, log=log,
                     should_stop=should_stop, pause_s=pause_s)
    return n, max(0, len(files) - batch)


def reimport_step(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, batch: int = 5, pause_s: float = 2,
                  log=print, should_stop=lambda: False) -> tuple[int, int]:
    """Read up to `batch` files whose stored lap summary is missing or older than SUMMARY_VERSION, whatever
    their age. Returns (files written to inbox, files still left)."""
    _con(con)
    stale = _stale(con)
    files = [p for p in pending(con, iracing_dir) if str(p) in stale]
    if not files:
        return 0, 0
    n = import_files(con, files[:batch], inbox_dir=inbox_dir, driver_name=driver_name, log=log,
                     should_stop=should_stop, pause_s=pause_s)
    return n, max(0, len(files) - batch)


def reimport_all(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, run_pipeline, batch: int = 25,
                 log=print, should_stop=lambda: False) -> int:
    """One-time update: read every file with a missing or older lap summary, no pause between files, and
    rebuild the sessions after each batch. Only ever started by the user (button or `aar.py reimport`).
    Returns the number of files read."""
    read = 0
    while not should_stop():
        left = reimport_left(con, iracing_dir)
        if not left:
            break
        n = min(batch, left)
        log(f"Updating old telemetry files: {left} left")
        wrote, _ = reimport_step(con, iracing_dir=iracing_dir, inbox_dir=inbox_dir, driver_name=driver_name,
                                 batch=n, pause_s=0, log=log, should_stop=should_stop)
        read += n
        if wrote:
            run_pipeline()
        if reimport_left(con, iracing_dir) >= left:       # nothing moved (files busy or unreadable): stop
            break
    return read


def reimport_left(con, iracing_dir: str) -> int:
    """Files still waiting for a re-read (see reimport_step)."""
    _con(con)
    stale = _stale(con)
    return sum(1 for p in pending(con, iracing_dir) if str(p) in stale)


def older_count(con, iracing_dir: str, recent_days: float) -> int:
    """Files older than the recent window that have not been read yet."""
    return len(pending(con, iracing_dir, min_age_days=recent_days))


def load_older(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, recent_days: float, count: int = 10,
               pause_s: float = 2, log=print, should_stop=lambda: False) -> int:
    """On request: read the `count` newest files that are older than the recent window."""
    files = list(reversed(pending(con, iracing_dir, min_age_days=recent_days)))[:count]
    if not files:
        return 0
    return import_files(con, files, inbox_dir=inbox_dir, driver_name=driver_name, log=log,
                        should_stop=should_stop, pause_s=pause_s)


def progress(con, iracing_dir: str, recent_days: float | None = None) -> tuple[int, int]:
    """(files read, files on disk). With recent_days, only files from that window are counted.
    A file that failed to read and is due for another try is not counted as read. During its backoff it is,
    so the background worker (which works while read < on disk) does not spin with nothing to read."""
    _con(con)
    retry = _retry_due(con, time.time())
    folder = Path(iracing_dir) / "telemetry"
    if not folder.exists():
        return 0, 0
    if recent_days is None:
        total = len(list(folder.glob("*.ibt")))
        done = con.execute("SELECT COUNT(*) FROM ibt_files").fetchone()[0] - len(_stale(con) | retry)
        return max(0, min(done, total)), total
    cutoff = time.time() - recent_days * 86400
    recent = []
    for p in folder.glob("*.ibt"):
        try:
            if p.stat().st_mtime >= cutoff:
                recent.append(str(p))
        except OSError:
            continue
    known = {r["path"] for r in con.execute("SELECT path FROM ibt_files")} - _stale(con) - retry
    return sum(1 for x in recent if x in known), len(recent)


# ---------------------------------------------------------------- PB scan (issue 48, pass 1)

def session_best(fl: ibt_import.FileLaps) -> float | None:
    """The best lap of one session part, by the rule build_group uses for the saved best lap: clean laps that
    are not pit or race start laps first, otherwise the best timed lap of those."""
    cands = [l for l in fl.laps if not l["pit_in"] and not l["pit_out"] and not l.get("start_lap")
             and (l.get("lap_time_s") or 0) > 0]
    pool = [l for l in cands if l.get("clean")] or cands
    return min(l["lap_time_s"] for l in pool) if pool else None


def scan_pending(con, iracing_dir: str, now: float | None = None) -> list[Path]:
    """Files the PB scan still has to read, newest first: not read by the full import and not scanned at this
    size and mtime. Files still being written are skipped."""
    _con(con)
    folder = Path(iracing_dir) / "telemetry"
    if not folder.exists():
        return []
    now = now or time.time()
    full = {r["path"]: (r["size"], r["mtime"]) for r in
            con.execute("SELECT path, size, mtime FROM ibt_files WHERE status != 'error'")}
    scanned = {r["path"]: (r["size"], r["mtime"]) for r in
               con.execute("SELECT path, size, mtime FROM ibt_scan WHERE seg = 0")}
    out = []
    for p in folder.glob("*.ibt"):
        try:
            st = p.stat()
        except OSError:
            continue
        if now - st.st_mtime < SETTLE_S:
            continue
        k = full.get(str(p)) or scanned.get(str(p))
        if k and k[0] == st.st_size and abs((k[1] or 0) - st.st_mtime) < 1:
            continue
        out.append((st.st_mtime, p))
    return [p for _, p in sorted(out, reverse=True)]


def scan_step(con, iracing_dir: str, batch: int = 25, log=print, should_stop=lambda: False) -> int:
    """Read the lap times of up to `batch` files from scan_pending and store each session part's best lap.
    No pause between files: the friend is waiting for their PBs. Returns files still left."""
    from .loaders import slug
    files = scan_pending(con, iracing_dir)
    for p in files[:batch]:
        if should_stop():
            break
        try:
            st = p.stat()
        except OSError:
            continue
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        con.execute("DELETE FROM ibt_scan WHERE path=?", (str(p),))
        try:
            fl = ibt_import.laps_from_file(p)
            parts = [fl] + [g for g in fl.segments if g.laps]
            for seg, g in enumerate(parts):
                m = g.meta
                start = m.get("start")
                car, track = m.get("car") or "", m.get("track") or ""
                con.execute("INSERT INTO ibt_scan VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (str(p), seg, st.st_size, st.st_mtime, f"{slug(car)}__{slug(track)}", car, track,
                             start.isoformat() if start else None, session_best(g), "ok", stamp))
        except Exception as e:                                  # corrupt or half-written: the full import retries
            con.execute("INSERT INTO ibt_scan VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (str(p), 0, st.st_size, st.st_mtime, None, None, None, None, None, "error", stamp))
            log(f"PB scan could not read {p.name}: {type(e).__name__}: {e}")
        con.commit()
    return max(0, len(files) - batch)


def scan_progress(con, iracing_dir: str) -> tuple[int, int]:
    """(files read by the scan or the full import, files on disk)."""
    folder = Path(iracing_dir) / "telemetry"
    if not folder.exists():
        return 0, 0
    total = len(list(folder.glob("*.ibt")))
    return max(0, total - len(scan_pending(con, iracing_dir))), total


def scanned_bests(con) -> list[dict]:
    """Best lap per scanned session part: combo, best_lap_s, started_at. Empty before the first scan."""
    _con(con)
    # a file the full import has read has its sessions in the sessions table: leave its scan rows out
    return [dict(r) for r in con.execute(
        "SELECT combo, best_lap_s, started_at FROM ibt_scan WHERE status='ok' AND best_lap_s IS NOT NULL "
        "AND combo IS NOT NULL AND path NOT IN (SELECT path FROM ibt_files WHERE status != 'error')")]
