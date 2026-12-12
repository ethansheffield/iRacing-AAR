"""Batch 1 seam review fixes: charts in reports opened as files, backups for .ibt table changes."""
import sqlite3
from pathlib import Path

from aar_lib import db, ibt_sync


def test_report_opened_as_file_has_a_local_chartjs_fallback(tmp_path):
    from test_w15_report_tips import _html
    html = _html(tmp_path)
    assert '<script src="/assets/chart.umd.js"></script>' in html          # the app serves it once
    assert "chart.umd.js" in html.split('<script src="/assets/chart.umd.js"></script>', 1)[1][:300]
    copies = list(tmp_path.rglob("chart.umd.js"))
    assert len(copies) == 1                                                # one shared copy beside the reports
    assert copies[0].read_bytes() == (Path(db.__file__).parent / "assets" / "chart.umd.js").read_bytes()
    assert "Chart.js v4.4.1" not in html                                   # still not inside each report


def test_ibt_table_change_gets_a_backup_and_is_applied_on_open(tmp_path):
    path = tmp_path / "aar.db"
    con = db.connect(path)
    ibt_sync._con(con)
    con.commit()
    con.execute("ALTER TABLE ibt_files DROP COLUMN last_error")           # an older build's ibt_files
    con.commit()
    con.close()
    db._READY.discard(str(path.resolve()))                                 # a later start of the app
    con = db.connect(path)
    assert "last_error" in {r[1] for r in con.execute("PRAGMA table_info(ibt_files)")}
    con.close()
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_database_without_ibt_tables_is_not_backed_up_every_start(tmp_path):
    path = tmp_path / "aar.db"
    db.connect(path).close()
    db._READY.discard(str(path.resolve()))
    db.connect(path).close()
    assert not (tmp_path / "backups").exists() or not list((tmp_path / "backups").glob("*.db"))


def test_session_files_repair_takes_the_newest_copy(tmp_path):
    import os
    from aar_lib import pipeline
    from test_w18_lane3 import _session
    con = db.connect(":memory:")
    sid = _session(con, "Export - 2026.csv", 60.0, [60.0])
    old = tmp_path / "p" / "2026-12-01" / "Export - 2026.csv"
    new = tmp_path / "p" / "2026-12-02" / "Export - 2026_123.csv"            # re-ingested, renamed on a clash
    for f, t in ((old, 1_000_000), (new, 2_000_000)):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
        os.utime(f, (t, t))
    assert pipeline._repair_session_files(con, str(tmp_path / "p")) == 1
    got = con.execute("SELECT * FROM session_files WHERE session_id=?", (sid,)).fetchone()
    assert Path(got[1]).name == new.name


def test_version_bump_keeps_runs_of_deleted_files(tmp_path, monkeypatch):
    """After a SUMMARY_VERSION bump a deleted .ibt cannot be read again; its older stored summary is still used."""
    import os
    import pandas as pd
    from aar_lib import ibt_import, pipeline
    from test_w18_lane2 import write_ibt, session_rows, _quiet
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    os.utime(p2, (p1.stat().st_mtime + 60,) * 2)
    con = db.connect(":memory:")
    inbox = tmp_path / "inbox"
    ibt_sync.import_files(con, [p1, p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    for x in inbox.iterdir():
        x.unlink()
    p1.unlink()
    monkeypatch.setattr(ibt_import, "SUMMARY_VERSION", ibt_import.SUMMARY_VERSION + 1)
    ibt_sync.import_files(con, [p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)   # re-read after the bump
    exp = next(x for x in inbox.iterdir() if "Export" in x.name)
    d = pd.read_csv(exp)
    assert sorted(set(d.Run)) == [1, 2] and len(d) == 5
    assert [len(g.laps) for g in pipeline._ibt_group_for(con, exp.name)] == [3, 2]


def test_summary_version_is_3_for_the_batch1_reread():
    from aar_lib import ibt_import
    assert ibt_import.SUMMARY_VERSION == 3
