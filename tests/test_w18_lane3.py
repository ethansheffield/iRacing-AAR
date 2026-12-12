"""Issue batch 1, lane 3: pipeline and DB safety (#27, #28, #29, #8, #30)."""
import sqlite3
from pathlib import Path

import pytest

from aar_lib import db, pipeline

EXPORT_HEAD = "Run,Lap,Lap time,Started at,Driver,Clean,Pit in,Pit out,Track temp,Air temperature,Sector 1\n"
EXPORT_BODY = "1,1,90,2026-12-10T19:00:00Z,Me,1,0,0,30,20,90\n1,2,91,2026-12-10T19:02:00Z,Me,1,0,0,30,20,91\n"
REF_LAP = "Garage 61 - Fast Guy - Car - Track - 01.30.000 - abc123.csv"
EXPORT = "Garage 61 - Practice - Export - 2026-12-10-19-00-00.csv"


def make_cfg(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    return pipeline.Cfg(my_driver_name="Me", inbox_dir=str(inbox), processed_dir=str(tmp_path / "data" / "processed"),
                        tracks_dir=str(tmp_path / "t"), reports_dir=str(tmp_path / "r"), db_path=str(tmp_path / "a.db"))


def quiet(*a):
    pass


# ---------- #27 ----------

def test_ingest_lap_failure_leaves_file_in_inbox(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    lap = Path(cfg.inbox_dir) / REF_LAP
    lap.write_text("x\n")

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    real = db.upsert_lap
    monkeypatch.setattr(db, "upsert_lap", boom)
    pipeline.run(cfg, log=quiet)
    assert lap.exists()                                         # still in the inbox, not lost in processed/
    assert not any(Path(cfg.processed_dir).rglob("*.csv"))

    monkeypatch.setattr(db, "upsert_lap", real)
    pipeline.run(cfg, log=quiet)
    assert not lap.exists()
    con = db.connect(cfg.db_path)
    row = con.execute("SELECT source_file FROM laps WHERE lap_id='abc123'").fetchone()
    con.close()
    assert row and Path(row["source_file"]).exists()


# ---------- #28 ----------

class Killed(BaseException):
    """Stands in for the process being killed: nothing after it runs, no except clause catches it."""


def _export_path(cfg):
    con = db.connect(cfg.db_path)
    try:
        sid = con.execute("SELECT id FROM sessions").fetchone()["id"]
        return sid, pipeline.session_export_path(con, sid)
    finally:
        con.close()


def test_kill_between_move_and_commit_recovers(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    (Path(cfg.inbox_dir) / EXPORT).write_text(EXPORT_HEAD + EXPORT_BODY)
    real_move = pipeline._move

    def move_then_die(*a, **k):
        real_move(*a, **k)
        raise Killed()
    monkeypatch.setattr(pipeline, "_move", move_then_die)
    with pytest.raises(Killed):
        pipeline.run(cfg, log=quiet)
    monkeypatch.setattr(pipeline, "_move", real_move)

    pipeline.run(cfg, log=quiet)                                # next start, inbox now empty
    sid, exp = _export_path(cfg)
    assert exp and Path(exp).exists()
    con = db.connect(cfg.db_path)
    try:
        assert pipeline.render_session(con, cfg, sid, log=quiet)
    finally:
        con.close()


def test_missing_session_files_row_is_repaired_on_next_run(tmp_path):
    """A database already damaged by the old order (row lost, file in processed/) heals on the next run."""
    cfg = make_cfg(tmp_path)
    (Path(cfg.inbox_dir) / EXPORT).write_text(EXPORT_HEAD + EXPORT_BODY)
    pipeline.run(cfg, log=quiet)
    sid, before = _export_path(cfg)
    con = db.connect(cfg.db_path)
    con.execute("DELETE FROM session_files")
    con.execute("DELETE FROM sync_state WHERE key='session_files_repaired'")   # a database from an older build
    con.commit()
    con.close()
    pipeline.run(cfg, log=quiet)
    assert _export_path(cfg) == (sid, before)


# ---------- #29 ----------

def _spy_connect(monkeypatch):
    opened = []
    real = db.connect

    def spy(path):
        con = real(path)
        opened.append(con)
        return con
    monkeypatch.setattr(db, "connect", spy)
    return opened


def _closed(con) -> bool:
    try:
        con.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_pipeline_run_closes_connection(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    (Path(cfg.inbox_dir) / EXPORT).write_text(EXPORT_HEAD + EXPORT_BODY)
    opened = _spy_connect(monkeypatch)
    pipeline.run(cfg, log=quiet)
    assert opened and all(_closed(c) for c in opened)


def test_pipeline_run_closes_connection_on_error(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    (Path(cfg.inbox_dir) / EXPORT).write_text(EXPORT_HEAD + EXPORT_BODY)
    opened = _spy_connect(monkeypatch)

    def boom(p):
        raise RuntimeError("bad name")
    monkeypatch.setattr(pipeline, "parse_g61_filename", boom)
    with pytest.raises(RuntimeError):
        pipeline.run(cfg, log=quiet)
    assert opened and all(_closed(c) for c in opened)


# ---------- #8 ----------

def _stats(best):
    return {"best_lap_s": best, "theoretical_best_s": best, "avg5_s": best, "consistency_sigma_s": 0.1,
            "started_at": "2026-12-10T19:00:00+00:00"}


def _own_lap(lap_id, car, track, t):
    from aar_lib.loaders import slug
    return {"lap_id": lap_id, "driver": "Me", "car": car, "track": track,
            "combo": f"{slug(car)}__{slug(track)}", "lap_time_s": t}


MAZDA, LIME = "Global Mazda MX-5 Cup", "Lime Rock Park"
GR86, OKAYAMA = "Toyota GR86", "Okayama International Circuit"


def test_link_lap_requires_same_combo():
    """The issue probe: a GR86 Okayama 61.500 lap must not attach to a Mazda Lime Rock session holding 61.502."""
    con = db.connect(":memory:")
    from aar_lib.loaders import slug
    mazda = _own_lap("M1", MAZDA, LIME, 61.502)
    sid = db.upsert_session(con, export_file="mazda.csv", session_type="Practice", stats=_stats(61.502),
                            laps=[{"run": 1, "lap": 1, "lap_time_s": 61.502}],
                            car=MAZDA, track=LIME, combo=mazda["combo"])
    gr = _own_lap("G1", GR86, OKAYAMA, 61.500)
    db.upsert_lap(con, gr, is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500) is None
    s = con.execute("SELECT car, track, combo FROM sessions WHERE id=?", (sid,)).fetchone()
    assert (s["car"], s["track"], s["combo"]) == (MAZDA, LIME, f"{slug(MAZDA)}__{slug(LIME)}")

    db.upsert_lap(con, mazda | {"lap_id": "M2", "lap_time_s": 61.500}, is_own=True, source_file="m.csv")
    assert db.link_lap_to_session(con, "M2", 61.500) == sid              # same combo still links


def test_link_lap_fills_a_session_with_no_combo_yet():
    """A Garage 61 export carries no car or track; the first own lap that matches it names it (G61-only sessions)."""
    con = db.connect(":memory:")
    sid = db.upsert_session(con, export_file="g61.csv", session_type="Practice", stats=_stats(61.502),
                            laps=[{"run": 1, "lap": 1, "lap_time_s": 61.502}])
    db.upsert_lap(con, _own_lap("G1", GR86, OKAYAMA, 61.500), is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500) == sid
    s = con.execute("SELECT car, track FROM sessions WHERE id=?", (sid,)).fetchone()
    assert (s["car"], s["track"]) == (GR86, OKAYAMA)


def test_pipeline_time_match_keeps_session_combo(tmp_path):
    """Dropping an own lap CSV whose time matches another combo's session leaves that session's car and track."""
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    mazda = _own_lap("M1", MAZDA, LIME, 61.502)
    sid = db.upsert_session(con, export_file="mazda.csv", session_type="Practice", stats=_stats(61.502),
                            laps=[{"run": 1, "lap": 1, "lap_time_s": 61.502}],
                            car=MAZDA, track=LIME, combo=mazda["combo"])
    con.close()
    (Path(cfg.inbox_dir) / f"Garage 61 - Me - {GR86} - {OKAYAMA} - 01.01.500 - g1lap.csv").write_text("x\n")
    pipeline.run(cfg, log=quiet)
    con = db.connect(cfg.db_path)
    s = con.execute("SELECT car, track FROM sessions WHERE id=?", (sid,)).fetchone()
    lap = con.execute("SELECT session_id FROM laps WHERE lap_id='g1lap'").fetchone()
    con.close()
    assert (s["car"], s["track"]) == (MAZDA, LIME)
    assert lap["session_id"] is None


# ---------- #30 ----------

def _old_db(path):
    """A v2 database from before the hidden and source columns: SCHEMA as it was, one session row."""
    con = sqlite3.connect(path)
    con.executescript(db.SCHEMA)
    con.execute("INSERT INTO schema_version VALUES (2)")
    con.execute("INSERT INTO sessions (export_file, car, track, combo, created_at) "
                "VALUES ('old.csv', 'Car', 'Track', 'car__track', '2026-01-01')")
    con.commit()
    con.close()


def _backups(tmp_path):
    return sorted((tmp_path / "backups").glob("aar-migration-*.db")) if (tmp_path / "backups").exists() else []


def test_migration_backs_up_db_first(tmp_path):
    path = tmp_path / "aar.db"
    _old_db(path)
    con = db.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    assert {"hidden", "source"} <= cols                                   # migrated in place
    assert con.execute("SELECT car FROM sessions WHERE export_file='old.csv'").fetchone()["car"] == "Car"
    con.close()
    [bak] = _backups(tmp_path)
    old = sqlite3.connect(bak)
    assert old.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 2
    assert "hidden" not in {r[1] for r in old.execute("PRAGMA table_info(sessions)")}
    assert old.execute("SELECT car FROM sessions").fetchone()[0] == "Car"
    old.close()


def test_no_backup_when_nothing_migrates(tmp_path):
    path = tmp_path / "aar.db"
    db.connect(path).close()                                              # brand new database: nothing to keep
    db._READY.discard(str(path.resolve()))                                # a later start of the app
    db.connect(path).close()
    assert _backups(tmp_path) == []


def test_migration_backups_keep_newest(tmp_path):
    path = tmp_path / "aar.db"
    (tmp_path / "backups").mkdir()
    for i in range(5):
        p = tmp_path / "backups" / f"aar-migration-2026010{i}-000000.db"
        p.write_bytes(b"")
    keep_updater = tmp_path / "backups" / "aar-before-2.1.0.db"
    keep_updater.write_bytes(b"")
    _old_db(path)
    db.connect(path).close()
    left = _backups(tmp_path)
    assert len(left) == db.MIGRATION_BACKUPS_KEEP
    assert left[-1].stat().st_size > 0                                    # the new one is among them
    assert keep_updater.exists()                                          # the updater's own backups are left alone


def test_newer_database_is_not_backed_up_every_start(tmp_path):
    """After a rollback the database can hold columns this build does not know; that is not a migration."""
    path = tmp_path / "aar.db"
    db.connect(path).close()
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE sessions ADD COLUMN from_newer_build TEXT")
    con.commit()
    con.close()
    db._READY.discard(str(path.resolve()))
    db.connect(path).close()
    assert _backups(tmp_path) == []


# ---------- review follow-ups ----------

def _run_with_upsert_error(tmp_path, monkeypatch, err):
    cfg = make_cfg(tmp_path)
    lap = Path(cfg.inbox_dir) / REF_LAP
    lap.write_text("x\n")
    logs = []

    def boom(*a, **k):
        raise err
    monkeypatch.setattr(db, "upsert_lap", boom)
    pipeline.run(cfg, log=lambda m: logs.append(m))
    return cfg, lap, logs


@pytest.mark.parametrize("err", [sqlite3.DatabaseError("database disk image is malformed"),
                                 sqlite3.OperationalError("attempt to write a readonly database"),
                                 sqlite3.OperationalError("disk I/O error"),
                                 sqlite3.IntegrityError("NOT NULL constraint failed: laps.combo")])
def test_permanent_db_error_sends_lap_to_failed(tmp_path, monkeypatch, err):
    cfg, lap, logs = _run_with_upsert_error(tmp_path, monkeypatch, err)
    assert not lap.exists()
    assert any((tmp_path / "data" / "failed").rglob("*abc123.csv"))
    assert any(str(err) in m for m in logs)


@pytest.mark.parametrize("msg", ["database is locked", "database table is locked", "database is busy"])
def test_locked_db_keeps_lap_in_inbox(tmp_path, monkeypatch, msg):
    cfg, lap, logs = _run_with_upsert_error(tmp_path, monkeypatch, sqlite3.OperationalError(msg))
    assert lap.exists()
    assert not (tmp_path / "data" / "failed").exists() or not any((tmp_path / "data" / "failed").rglob("*.csv"))


def test_failed_move_back_is_logged_with_both_paths(tmp_path, monkeypatch):
    import shutil
    real_move = shutil.move

    def move(src, dst, *a, **k):
        if Path(dst).parent.name == "inbox":
            raise PermissionError("file is in use")
        return real_move(src, dst, *a, **k)
    monkeypatch.setattr(shutil, "move", move)
    cfg, lap, logs = _run_with_upsert_error(tmp_path, monkeypatch, sqlite3.OperationalError("database is locked"))
    [where] = list(Path(cfg.processed_dir).rglob("*abc123.csv"))
    line = next(m for m in logs if "could not put" in m.lower())
    assert lap.name in line and str(where) in line and "file is in use" in line and "database is locked" in line


def test_db_error_after_lap_stored_is_reported_plainly(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    lap = Path(cfg.inbox_dir) / REF_LAP
    lap.write_text("x\n")
    logs = []

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(db, "update_reference", boom)
    pipeline.run(cfg, log=lambda m: logs.append(m))
    con = db.connect(cfg.db_path)
    stored = con.execute("SELECT 1 FROM laps WHERE lap_id='abc123'").fetchone()
    con.close()
    assert stored
    line = next(m for m in logs if "abc123" in m or lap.name in m)
    assert "stored" in line and "reference" in line and "not retried" in line and "disk I/O error" in line


def _count_walks(monkeypatch):
    import os
    calls = []
    real_walk, real_rglob = os.walk, Path.rglob
    monkeypatch.setattr(os, "walk", lambda *a, **k: calls.append("walk") or real_walk(*a, **k))
    monkeypatch.setattr(Path, "rglob", lambda self, *a, **k: calls.append("rglob") or real_rglob(self, *a, **k))
    return calls


def test_session_files_repair_runs_once_per_database(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    (Path(cfg.inbox_dir) / EXPORT).write_text(EXPORT_HEAD + EXPORT_BODY)
    pipeline.run(cfg, log=quiet)
    con = db.connect(cfg.db_path)
    con.execute("DELETE FROM session_files")
    con.execute("DELETE FROM sync_state WHERE key='session_files_repaired'")
    con.commit()
    con.close()
    calls = _count_walks(monkeypatch)
    pipeline.run(cfg, log=quiet)                                    # first pass: repairs, one walk
    assert calls.count("walk") == 1 and "rglob" not in calls
    assert _export_path(cfg)[1]
    con = db.connect(cfg.db_path)
    con.execute("DELETE FROM session_files")
    con.commit()
    con.close()
    calls.clear()
    pipeline.run(cfg, log=quiet)                                    # already done for this database: no walk
    assert calls == []


def test_session_files_repair_skips_walk_when_nothing_missing(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    (Path(cfg.inbox_dir) / EXPORT).write_text(EXPORT_HEAD + EXPORT_BODY)
    pipeline.run(cfg, log=quiet)
    con = db.connect(cfg.db_path)
    con.execute("DELETE FROM sync_state WHERE key='session_files_repaired'")
    con.commit()
    con.close()
    calls = _count_walks(monkeypatch)
    pipeline.run(cfg, log=quiet)
    assert calls == []
    con = db.connect(cfg.db_path)
    assert con.execute("SELECT value FROM sync_state WHERE key='session_files_repaired'").fetchone()
    con.close()


def test_backup_prune_error_does_not_block_open(tmp_path, monkeypatch):
    path = tmp_path / "aar.db"
    (tmp_path / "backups").mkdir()
    for i in range(5):
        (tmp_path / "backups" / f"aar-migration-2026010{i}-000000.db").write_bytes(b"")
    _old_db(path)

    def locked(self, *a, **k):
        raise PermissionError("in use by another process")
    monkeypatch.setattr(Path, "unlink", locked)
    con = db.connect(path)
    assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    con.close()


def test_backup_write_failure_raises_clear_error_and_leaves_no_partial(tmp_path, monkeypatch):
    path = tmp_path / "aar.db"
    _old_db(path)

    class FailingCon:
        """Wraps the real connection so only backup() fails, after writing part of the copy."""
        def __init__(self, con):
            self._con = con

        def backup(self, dst, *a, **k):
            dst.execute("CREATE TABLE half (x)")
            dst.commit()
            raise sqlite3.OperationalError("database or disk is full")

        def __getattr__(self, name):
            return getattr(self._con, name)
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda p, *a, **k: real(p, *a, **k) if str(p) != str(path)
                        else FailingCon(real(p, *a, **k)))
    with pytest.raises(db.BackupError) as e:
        db.connect(path)
    folder = tmp_path / "backups"
    assert str(e.value) == (f"iRacing AAR needs to make a safety copy of your history before updating it, but could not "
                            f"write to {folder}. Free some disk space or check that folder, then start the app "
                            f"again. Your history has not been changed.")
    assert _backups(tmp_path) == []
    monkeypatch.setattr(sqlite3, "connect", real)
    old = real(path)
    assert old.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 2    # not migrated
    old.close()


def test_app_shows_backup_error_text_unchanged(tmp_path, monkeypatch):
    from aar_lib import app
    msg = "iRacing AAR needs to make a safety copy of your history before updating it, but could not write to X."
    shown = []
    monkeypatch.setattr(app, "second_launch", lambda *a, **k: False)
    monkeypatch.setattr(app, "notify", lambda title, body: shown.append(body))

    def fail(p):
        raise db.BackupError(msg)
    monkeypatch.setattr(db, "connect", fail)
    monkeypatch.setattr(app, "Core", lambda *a, **k: pytest.fail("app started without its database"))
    s = {"DATA_DIR": str(tmp_path), "LOG_FILE": str(tmp_path / "app.log"), "DB_PATH": str(tmp_path / "aar.db")}
    app.run_app(s, sync_fn=None, api_used=None)
    assert shown == [msg]
    assert msg in (tmp_path / "app.log").read_text(encoding="utf-8")


# ---------- #8 review: time matching without a lap date ----------

def _session(con, name, best, laps, car=None, track=None, started="2026-12-10T19:00:00+00:00"):
    from aar_lib.loaders import slug
    st = _stats(best) | {"started_at": started}
    return db.upsert_session(con, export_file=name, session_type="Practice", stats=st,
                             laps=[{"run": 1, "lap": i + 1, "lap_time_s": t} for i, t in enumerate(laps)],
                             car=car, track=track, combo=f"{slug(car)}__{slug(track)}" if car and track else None)


def test_lap_that_is_not_the_session_best_does_not_link_to_a_no_combo_session():
    con = db.connect(":memory:")
    sid = _session(con, "g61.csv", 60.900, [60.900, 61.500])
    db.upsert_lap(con, _own_lap("G1", GR86, OKAYAMA, 61.500), is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500) is None
    assert con.execute("SELECT combo FROM sessions WHERE id=?", (sid,)).fetchone()["combo"] is None


def test_lossy_track_lap_links_to_ibt_session_best_without_renaming():
    """A Garage 61 file name says 'Lime Rock Park _ Classic' and a different car label; the .ibt session keeps
    its own names."""
    con = db.connect(":memory:")
    sid = _session(con, "ibt.csv", 61.502, [61.900, 61.502], car="Mazda MX-5 Cup", track="Lime Rock Park - Classic")
    db.upsert_lap(con, _own_lap("G1", MAZDA, "Lime Rock Park _ Classic", 61.500), is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500) == sid
    s = con.execute("SELECT car, track FROM sessions WHERE id=?", (sid,)).fetchone()
    assert (s["car"], s["track"]) == ("Mazda MX-5 Cup", "Lime Rock Park - Classic")


def test_different_combo_other_track_never_links_even_on_best():
    con = db.connect(":memory:")
    _session(con, "mazda.csv", 61.502, [61.502], car=MAZDA, track=LIME)
    db.upsert_lap(con, _own_lap("G1", GR86, OKAYAMA, 61.500), is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500) is None


def test_different_combo_same_track_needs_the_session_best():
    con = db.connect(":memory:")
    _session(con, "ibt.csv", 61.000, [61.000, 61.502], car="Mazda MX-5 Cup", track=LIME)
    db.upsert_lap(con, _own_lap("G1", MAZDA, LIME, 61.500), is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500) is None


def test_same_combo_still_links_any_lap_of_the_session():
    con = db.connect(":memory:")
    sid = _session(con, "m.csv", 61.000, [61.000, 61.502], car=MAZDA, track=LIME)
    db.upsert_lap(con, _own_lap("M1", MAZDA, LIME, 61.500), is_own=True, source_file="m.csv")
    assert db.link_lap_to_session(con, "M1", 61.500) == sid


def test_lap_date_more_than_a_day_off_does_not_link():
    con = db.connect(":memory:")
    sid = _session(con, "g61.csv", 61.502, [61.502], started="2026-12-10T19:00:00+00:00")
    db.upsert_lap(con, _own_lap("G1", GR86, OKAYAMA, 61.500), is_own=True, source_file="g.csv")
    assert db.link_lap_to_session(con, "G1", 61.500, lap_date="2026-12-05") is None
    assert db.link_lap_to_session(con, "G1", 61.500, lap_date="2026-12-11") == sid
