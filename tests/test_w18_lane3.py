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
