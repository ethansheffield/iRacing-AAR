"""Keeps track of which .ibt files have been read, so each file is read once, ever.

Two ways in:
  new_sessions()   after you leave a session: reads files changed in the last couple of days
  history_step()   while idle: reads a few older files at a time until all history is in
Both group files by session and write export + best-lap files into the inbox for the pipeline.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from . import ibt_import

SCHEMA = """
CREATE TABLE IF NOT EXISTS car_info (car TEXT PRIMARY KEY, car_path TEXT, user_id INTEGER);
CREATE TABLE IF NOT EXISTS ibt_files (
  path TEXT PRIMARY KEY, name TEXT, size INTEGER, mtime REAL,
  session_key TEXT, laps INTEGER, status TEXT, error TEXT, imported_at TEXT
);
"""
SETTLE_S = 20          # a file modified more recently than this may still be written by iRacing


def _con(con):
    con.executescript(SCHEMA)
    return con


def pending(con, iracing_dir: str, max_age_days: float | None = None, now: float | None = None) -> list[Path]:
    """Files not read yet (or changed since), oldest first, skipping ones still being written."""
    _con(con)
    folder = Path(iracing_dir) / "telemetry"
    if not folder.exists():
        return []
    now = now or time.time()
    known = {r["path"]: (r["size"], r["mtime"]) for r in con.execute("SELECT path, size, mtime FROM ibt_files")}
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
        k = known.get(str(p))
        if k and k[0] == st.st_size and abs(k[1] - st.st_mtime) < 1:
            continue
        out.append((st.st_mtime, p))
    return [p for _, p in sorted(out)]


def import_files(con, files: list[Path], *, inbox_dir: str, driver_name: str, log=print,
                 should_stop=lambda: False, pause_s: float = 0) -> int:
    """Read files, record them, rebuild the session groups they touch. Returns files written to the inbox."""
    _con(con)
    touched: dict[str, list] = {}
    fresh: dict[str, ibt_import.FileLaps] = {}
    for p in files:
        if should_stop():
            break
        st = p.stat()
        try:
            fl = ibt_import.laps_from_file(p)
            status, err, key, n = ("ok" if fl.laps else "no laps"), None, fl.session_key, len(fl.laps)
            if fl.laps:
                fresh[str(p)] = fl
                touched.setdefault(key, [])
            m = fl.meta
            if m.get("car_path"):
                con.execute("INSERT OR REPLACE INTO car_info VALUES (?,?,?)", (m["car"], m["car_path"], m.get("user_id")))
        except Exception as e:                                 # a corrupt or half-written file
            status, err, key, n = "error", f"{type(e).__name__}: {e}", None, 0
            log(f"Could not read {p.name}: {err}")
        con.execute("INSERT OR REPLACE INTO ibt_files VALUES (?,?,?,?,?,?,?,?,?)",
                    (str(p), p.name, st.st_size, st.st_mtime, key, n, status, err,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")))
        con.commit()
        if pause_s:
            time.sleep(pause_s)

    written = 0
    for key in touched:
        group = []
        for r in con.execute("SELECT path FROM ibt_files WHERE session_key=? AND laps > 0", (key,)):
            path = r["path"]
            if path in fresh:
                group.append(fresh[path])
            elif Path(path).exists():
                try:
                    group.append(ibt_import.laps_from_file(path))
                except Exception:
                    pass
        if group:
            out = ibt_import.build_group(group, driver_name, inbox_dir)
            written += len(out)
            meta = group[0].meta
            best = min((l["lap_time_s"] for f in group for l in f.laps if not l["pit_in"] and not l["pit_out"]),
                       default=None)
            log(f"Read {meta['session_type']} {meta['car']} @ {meta['track']}: "
                f"{sum(len(f.laps) for f in group)} laps" + (f", best {best:.3f}s" if best else ""))
    return written


def new_sessions(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, log=print) -> int:
    files = pending(con, iracing_dir, max_age_days=2)
    return import_files(con, files, inbox_dir=inbox_dir, driver_name=driver_name, log=log) if files else 0


def history_step(con, *, iracing_dir: str, inbox_dir: str, driver_name: str, batch: int = 5,
                 pause_s: float = 2, log=print, should_stop=lambda: False) -> tuple[int, int]:
    """Read up to `batch` not-yet-read files. Returns (files written to inbox, files still left)."""
    files = pending(con, iracing_dir)
    if not files:
        return 0, 0
    n = import_files(con, files[:batch], inbox_dir=inbox_dir, driver_name=driver_name, log=log,
                     should_stop=should_stop, pause_s=pause_s)
    return n, max(0, len(files) - batch)


def progress(con, iracing_dir: str) -> tuple[int, int]:
    """(files read, files on disk)."""
    _con(con)
    folder = Path(iracing_dir) / "telemetry"
    total = len(list(folder.glob("*.ibt"))) if folder.exists() else 0
    done = con.execute("SELECT COUNT(*) FROM ibt_files").fetchone()[0]
    return min(done, total), total
