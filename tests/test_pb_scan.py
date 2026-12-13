"""Issue 48 pass 1: first-run PB scan of all history, newest first, no exports and no reports."""
import os
import time

import pytest

from aar_lib import app, db, ibt_sync
from tests.test_w11_audit import _seed_two_sessions
from tests.test_w9_ibt import session_rows, write_ibt


def _quiet(*a, **k):
    pass


def _ibt(folder, name, laps, age_s):
    p = folder / name
    write_ibt(p, session_rows(laps))
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


@pytest.fixture
def ir(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    return tmp_path / "ir", tel


def test_scan_reads_newest_first_and_stores_best_only(ir, tmp_path):
    root, tel = ir
    old = _ibt(tel, "old.ibt", (40.0, 38.0, 39.0), 400 * 86400)
    new = _ibt(tel, "new.ibt", (41.0, 39.5), 3600)
    con = db.connect(":memory:")
    assert ibt_sync.scan_pending(con, str(root)) == [new, old]
    left = ibt_sync.scan_step(con, str(root), batch=1, log=_quiet)
    assert left == 1
    assert [r["path"] for r in con.execute("SELECT path FROM ibt_scan")] == [str(new)]
    ibt_sync.scan_step(con, str(root), log=_quiet)
    assert ibt_sync.scan_progress(con, str(root)) == (2, 2)
    bests = {round(r["best_lap_s"], 1) for r in ibt_sync.scanned_bests(con)}
    assert len(bests) == 2 and min(bests) < 39.0
    # nothing written for the pipeline, and the full import still has every file to read
    assert not (tmp_path / "data").exists()
    assert len(ibt_sync.pending(con, str(root))) == 2


def test_scan_skips_files_the_full_import_read(ir):
    root, tel = ir
    _ibt(tel, "a.ibt", (40.0, 38.0, 39.0), 3600)
    con = db.connect(":memory:")
    ibt_sync.history_step(con, iracing_dir=str(root), inbox_dir=str(root / "inbox"), driver_name="Me",
                          pause_s=0, log=_quiet)
    assert ibt_sync.scan_pending(con, str(root)) == []
    assert ibt_sync.scan_progress(con, str(root)) == (1, 1)


def test_scan_rows_drop_out_once_the_file_is_fully_read(ir):
    root, tel = ir
    _ibt(tel, "a.ibt", (40.0, 38.0, 39.0), 3600)
    con = db.connect(":memory:")
    ibt_sync.scan_step(con, str(root), log=_quiet)
    assert len(ibt_sync.scanned_bests(con)) == 1
    ibt_sync.history_step(con, iracing_dir=str(root), inbox_dir=str(root / "inbox"), driver_name="Me",
                          pause_s=0, log=_quiet)
    assert ibt_sync.scanned_bests(con) == []          # the session row takes over, no double count


def test_unreadable_file_is_recorded_once_and_not_rescanned(ir):
    root, tel = ir
    bad = tel / "bad.ibt"
    bad.write_bytes(b"not an ibt file")
    t = time.time() - 3600
    os.utime(bad, (t, t))
    con = db.connect(":memory:")
    ibt_sync.scan_step(con, str(root), log=_quiet)
    assert con.execute("SELECT status FROM ibt_scan").fetchone()[0] == "error"
    assert ibt_sync.scan_pending(con, str(root)) == []
    assert ibt_sync.scanned_bests(con) == []


def test_session_best_prefers_clean_non_pit_laps():
    from aar_lib.ibt_import import FileLaps
    laps = [{"lap_time_s": 30.0, "pit_in": False, "pit_out": True, "clean": True},
            {"lap_time_s": 35.0, "pit_in": False, "pit_out": False, "clean": False},
            {"lap_time_s": 36.0, "pit_in": False, "pit_out": False, "clean": True},
            {"lap_time_s": 31.0, "pit_in": False, "pit_out": False, "clean": True, "start_lap": True}]
    assert ibt_sync.session_best(FileLaps("p", "k", {}, laps)) == 36.0
    assert ibt_sync.session_best(FileLaps("p", "k", {}, laps[:2])) == 35.0
    assert ibt_sync.session_best(FileLaps("p", "k", {}, [])) is None


def _add_scan(con, combo, best, started_at, path="old.ibt"):
    ibt_sync._con(con)
    con.execute("INSERT INTO ibt_scan VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (path, 0, 1, 1.0, combo, "Car", "Track", started_at, best, "ok", "now"))
    con.commit()


def test_scanned_history_sets_pb_and_vs_pb(tmp_path):
    dbp = tmp_path / "aar.db"
    con = db.connect(str(dbp))
    _seed_two_sessions(con, tmp_path)                  # 91.0 on Dec 1, 90.0 on Dec 2
    _add_scan(con, "car__track", 88.5, "2024-05-01T10:00:00+00:00")
    con.close()
    s = {"DB_PATH": str(dbp), "REPORTS_DIR": str(tmp_path), "IBT_RECENT_DAYS": None}
    rows = {r["best"]: r for r in app.sessions_payload(s)}
    assert not rows[90.0]["pb"] and not rows[91.0]["pb"]
    assert rows[90.0]["vs_pb"] == pytest.approx(1.5)
    assert len(rows) == 2                              # scanned history is not listed as sessions


def test_later_scanned_lap_counts_for_vs_pb_not_for_earlier_pb_flag(tmp_path):
    dbp = tmp_path / "aar.db"
    con = db.connect(str(dbp))
    _seed_two_sessions(con, tmp_path)
    _add_scan(con, "car__track", 89.0, "2026-12-03T10:00:00+00:00")
    con.close()
    s = {"DB_PATH": str(dbp), "REPORTS_DIR": str(tmp_path), "IBT_RECENT_DAYS": None}
    rows = {r["best"]: r for r in app.sessions_payload(s)}
    assert rows[90.0]["pb"]                            # it was a PB when it happened
    assert rows[90.0]["vs_pb"] == pytest.approx(1.0)


def test_combos_best_uses_scanned_history(tmp_path, monkeypatch):
    dbp = tmp_path / "aar.db"
    con = db.connect(str(dbp))
    _seed_two_sessions(con, tmp_path)
    _add_scan(con, "car__track", 88.5, "2024-05-01T10:00:00+00:00")
    _add_scan(con, "other__combo", 70.0, "2024-05-01T10:00:00+00:00", path="x.ibt")
    con.close()
    monkeypatch.setattr(app.livery, "colors_for", lambda *a, **k: None)
    s = {"DB_PATH": str(dbp), "DATA_DIR": str(tmp_path), "IRACING_DIR": str(tmp_path)}
    combos = {c["combo"]: c for c in app.combos_payload(s)}
    assert combos["car__track"]["best"] == pytest.approx(88.5)
    assert "other__combo" not in combos               # only combos with sessions are listed
