"""Memory and speed behavior: lap-sized reads, stored lap summaries, recent-days loading, DB indexes."""
import os
import time

import numpy as np
import pandas as pd

from aar_lib import db, ibt, ibt_import, ibt_sync
from test_w9_ibt import session_rows, write_ibt


def _old(p, seconds=3600):
    t = time.time() - seconds
    os.utime(p, (t, t))


def test_channel_slice_and_chunked_channels_match_full_read(tmp_path):
    p = tmp_path / "s.ibt"
    write_ibt(p, session_rows())
    t = ibt.read(p)
    full = t.channel("LapDistPct")
    assert np.array_equal(t.channel("LapDistPct", 100, 200), full[100:200])
    many = t.channels(["LapDistPct", "Lap", "NotAChannel"])
    assert np.array_equal(many["LapDistPct"], full) and "NotAChannel" not in many
    t.close()
    assert t.channel("Lap") is None                      # closed: map released


def test_lap_summary_round_trips_through_json(tmp_path):
    p = tmp_path / "s.ibt"
    write_ibt(p, session_rows())
    f = ibt_import.laps_from_file(p)
    g = ibt_import.summary_from_json(p, ibt_import.summary_to_json(f))
    assert g.laps == f.laps and g.session_key == f.session_key and g.meta == f.meta
    assert ibt_import.summary_from_json(p, "not json") is None


def test_regrouping_uses_stored_summary_not_the_ibt_file(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p1, p2 = tel / "a.ibt", tel / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    _old(p1)
    _old(p2)
    con = db.connect(":memory:")
    calls = []
    real = ibt_import.laps_from_file
    ibt_import.laps_from_file = lambda path: (calls.append(str(path)), real(path))[1]
    try:
        kw = dict(inbox_dir=str(tmp_path / "in"), driver_name="Me", log=lambda *a: None)
        ibt_sync.import_files(con, [p1], **kw)
        ibt_sync.import_files(con, [p2], **kw)
    finally:
        ibt_import.laps_from_file = real
    assert calls == [str(p1), str(p2)]                   # p1 was not parsed again when p2 arrived
    exp = next((tmp_path / "in").glob("*Export*.csv"))
    assert set(pd.read_csv(exp).Run) == {1, 2}


def test_older_files_wait_until_asked(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    recent, older = tel / "new.ibt", tel / "old.ibt"
    write_ibt(recent, session_rows())
    write_ibt(older, session_rows((41.0, 42.0)))
    _old(recent, 3600)
    _old(older, 30 * 86400)
    con = db.connect(":memory:")
    kw = dict(iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"), driver_name="Me",
              pause_s=0, log=lambda *a: None)
    ibt_sync.history_step(con, recent_days=7, **kw)
    assert ibt_sync.progress(con, str(tmp_path / "ir"), 7) == (1, 1)
    assert ibt_sync.older_count(con, str(tmp_path / "ir"), 7) == 1
    ibt_sync.history_step(con, recent_days=7, **kw)       # nothing recent left: older stays unread
    assert ibt_sync.older_count(con, str(tmp_path / "ir"), 7) == 1
    ibt_sync.load_older(con, recent_days=7, count=10, **{k: v for k, v in kw.items()})
    assert ibt_sync.older_count(con, str(tmp_path / "ir"), 7) == 0


def test_indexes_exist_and_schema_runs_once(tmp_path):
    path = tmp_path / "a.db"
    con = db.connect(path)
    idx = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_sessions_combo_started", "idx_laps_session_own_time", "idx_laps_combo_own",
            "idx_session_laps_time"} <= idx
    con.close()
    assert str(path.resolve()) in db._READY
    db.connect(path).close()                              # second open skips schema setup and still works


def test_link_lap_to_session_matches_by_lap_time_window(tmp_path):
    con = db.connect(":memory:")
    # a session with no combo only matches its best lap (#8)
    sid = con.execute("INSERT INTO sessions (export_file, created_at, best_lap_s) VALUES ('x', 'now', 100.002)").lastrowid
    con.execute("INSERT INTO session_laps VALUES (?,?,?,?,?)", (sid, 1, 3, 100.002, None))
    con.execute("INSERT INTO laps (lap_id, is_own, created_at) VALUES ('L1', 1, 'now')")
    con.commit()
    assert db.link_lap_to_session(con, "L1", 100.0) == sid
    assert db.link_lap_to_session(con, "L1", 101.0) is None
