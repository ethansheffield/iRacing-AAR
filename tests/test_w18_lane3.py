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
