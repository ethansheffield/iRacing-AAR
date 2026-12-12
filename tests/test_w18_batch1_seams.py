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
