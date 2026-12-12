"""Batch 1, lane 2: .ibt import and sync fixes (#5, #11, #7, #12, #20, #6, #24, #23)."""
import os
from datetime import datetime, timezone

import pandas as pd

from aar_lib import db, ibt_import, ibt_sync, loaders, pipeline
from tests.test_w9_ibt import session_rows, write_ibt


def _quiet(*a, **k):
    pass


# ---------------------------------------------------------------- #5 files with no start time

def _two_files(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    return [ibt_import.laps_from_file(p1), ibt_import.laps_from_file(p2)]


def test_build_group_mixed_none_start(tmp_path):
    files = _two_files(tmp_path)
    files[0].meta["start"] = None
    files[1].meta["start"] = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    d = pd.read_csv(exp)
    assert set(d.Run) == {1, 2}
    # the file with a start time comes first, the one without goes last
    assert len(d[d.Run == 1]) == 2 and len(d[d.Run == 2]) == 3


def test_build_group_all_none_start_uses_mtime_name(tmp_path):
    files = _two_files(tmp_path)
    for f in files:
        f.meta["start"] = None
    when = datetime(2025, 6, 7, 8, 9, 10, tzinfo=timezone.utc).timestamp()   # names use UTC, like t.start
    os.utime(files[0].path, (when, when))
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    meta = loaders.parse_g61_filename(exp)
    assert meta["kind"] == "session_export"
    assert meta["exported_at"] == datetime(2025, 6, 7, 8, 9, 10)


def test_ibt_group_for_mixed_none_start(tmp_path):
    files = _two_files(tmp_path)
    files[0].meta["start"] = None
    con = db.connect(":memory:")
    ibt_sync._con(con)
    for f in files:
        con.execute("INSERT INTO ibt_files (path, name, session_key, laps, status, summary) VALUES (?,?,?,?,?,?)",
                    (f.path, os.path.basename(f.path), f.session_key, len(f.laps), "ok",
                     ibt_import.summary_to_json(f)))
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    group = pipeline._ibt_group_for(con, exp.name)
    assert group is not None and [len(g.laps) for g in group] == [2, 3]


# ---------------------------------------------------------------- #11 rebuild after a .ibt was deleted

def test_rebuild_keeps_runs_of_deleted_files(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    os.utime(p2, (p1.stat().st_mtime + 60,) * 2)
    con = db.connect(":memory:")
    inbox = tmp_path / "inbox"
    ibt_sync.import_files(con, [p1, p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    for x in inbox.iterdir():
        x.unlink()
    p1.unlink()                                       # pruned telemetry folder
    ibt_sync.import_files(con, [p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)   # rebuild
    exp = next(x for x in inbox.iterdir() if "Export" in x.name)
    d = pd.read_csv(exp)
    assert sorted(set(d.Run)) == [1, 2] and len(d) == 5
    lapf = next(x for x in inbox.iterdir() if x.name.endswith(".csv.gz"))
    assert lapf.name.split(" - ")[-1].split("R")[1].startswith("2L1")      # best lap still run 2, lap 1
    group = pipeline._ibt_group_for(con, exp.name)
    assert [len(g.laps) for g in group] == [3, 2]


def test_rebuild_skips_best_lap_file_when_its_ibt_is_gone(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((37.0, 38.0, 39.0)))   # best lap lives in the file that gets deleted
    write_ibt(p2, session_rows((37.5, 39.0)))
    os.utime(p2, (p1.stat().st_mtime + 60,) * 2)
    con = db.connect(":memory:")
    inbox = tmp_path / "inbox"
    ibt_sync.import_files(con, [p1, p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    for x in inbox.iterdir():
        x.unlink()
    p1.unlink()
    ibt_sync.import_files(con, [p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    names = [x.name for x in inbox.iterdir()]
    assert any("Export" in n for n in names)
    assert not any(n.endswith(".csv.gz") for n in names)     # its telemetry was already written the first time


# ---------------------------------------------------------------- #7 errored files are retried

def _tel(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    return tel


def _old(p, age=3600):
    import time
    t = time.time() - age
    os.utime(p, (t, t))


def _error_row(con, p, tries, attempted_at):
    st = p.stat()
    con.execute("INSERT OR REPLACE INTO ibt_files (path, name, size, mtime, laps, status, error, imported_at, tries) "
                "VALUES (?,?,?,?,0,'error','PermissionError: locked',?,?)",
                (str(p), p.name, st.st_size, st.st_mtime,
                 datetime.fromtimestamp(attempted_at, tz=timezone.utc).isoformat(timespec="seconds"), tries))
    con.commit()


def test_pending_requeues_error_after_backoff(tmp_path):
    import time
    tel = _tel(tmp_path)
    p = tel / "x.ibt"
    write_ibt(p, session_rows())
    _old(p)
    con = db.connect(":memory:")
    ibt_sync._con(con)
    now = time.time()
    _error_row(con, p, 1, now - 60)
    assert ibt_sync.pending(con, str(tmp_path / "ir"), now=now) == []                  # still backing off
    _error_row(con, p, 1, now - ibt_sync.ERROR_RETRY_S - 1)
    assert ibt_sync.pending(con, str(tmp_path / "ir"), now=now) == [p]
    ibt_sync.import_files(con, [p], inbox_dir=str(tmp_path / "in"), driver_name="Me", log=_quiet)
    r = con.execute("SELECT status, tries FROM ibt_files").fetchone()
    assert r["status"] == "ok" and not r["tries"]


def test_error_files_not_counted_done(tmp_path):
    import time
    tel = _tel(tmp_path)
    p = tel / "x.ibt"
    write_ibt(p, session_rows())
    _old(p)
    con = db.connect(":memory:")
    ibt_sync._con(con)
    _error_row(con, p, 1, time.time() - ibt_sync.ERROR_RETRY_S - 1)                   # due for another read
    assert ibt_sync.progress(con, str(tmp_path / "ir")) == (0, 1)
    assert ibt_sync.progress(con, str(tmp_path / "ir"), recent_days=7) == (0, 1)
    assert ibt_sync.pending(con, str(tmp_path / "ir")) == [p]                           # and the worker gets it
    _error_row(con, p, 1, time.time())                       # backing off: counted, so the worker does not spin
    assert ibt_sync.progress(con, str(tmp_path / "ir")) == (1, 1)
    _error_row(con, p, ibt_sync.ERROR_MAX_TRIES, time.time())                           # given up: nothing left to do
    assert ibt_sync.progress(con, str(tmp_path / "ir")) == (1, 1)


def test_error_gives_up_after_max_tries(tmp_path):
    import time
    tel = _tel(tmp_path)
    p = tel / "bad.ibt"
    p.write_bytes(b"not an ibt file")
    _old(p)
    con = db.connect(":memory:")
    later = time.time() + 10 * ibt_sync.ERROR_RETRY_S
    for n in range(1, ibt_sync.ERROR_MAX_TRIES + 1):
        assert ibt_sync.pending(con, str(tmp_path / "ir"), now=later) == [p]
        ibt_sync.import_files(con, [p], inbox_dir=str(tmp_path / "in"), driver_name="Me", log=_quiet)
        assert con.execute("SELECT tries FROM ibt_files").fetchone()[0] == n
    assert ibt_sync.pending(con, str(tmp_path / "ir"), now=later) == []


def test_old_ibt_files_table_migrates_and_retries_errors(tmp_path):
    import sqlite3
    import time
    tel = _tel(tmp_path)
    p = tel / "x.ibt"
    write_ibt(p, session_rows())
    _old(p)
    st = p.stat()
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE ibt_files (path TEXT PRIMARY KEY, name TEXT, size INTEGER, mtime REAL, "
                "session_key TEXT, laps INTEGER, status TEXT, error TEXT, imported_at TEXT)")      # before summary, tries
    con.execute("INSERT INTO ibt_files VALUES (?,?,?,?,NULL,0,'error','OSError: locked','2026-01-01T00:00:00+00:00')",
                (str(p), p.name, st.st_size, st.st_mtime))
    con.commit()
    assert ibt_sync.pending(con, str(tmp_path / "ir"), now=time.time()) == [p]
    rows = con.execute("SELECT path, status FROM ibt_files").fetchall()
    assert [(r["path"], r["status"]) for r in rows] == [(str(p), "error")]


# ---------------------------------------------------------------- #12 a file that spans a session change

def _practice_then_race(path):
    from tests.test_w9_ibt import YAML
    yaml = YAML.replace("   SessionType: Practice\n", "   SessionType: Practice\n - SessionNum: 1\n   SessionType: Race\n")
    rows = session_rows((40.0, 38.0, 39.0))
    race = session_rows((41.0, 39.5))
    for r in race:
        r["SessionNum"] = 1
        r["SessionTime"] += 1000.0
    write_ibt(path, rows + race, yaml=yaml)


def test_file_spanning_session_change_splits(tmp_path):
    tel = _tel(tmp_path)
    p = tel / "x.ibt"
    _practice_then_race(p)
    f = ibt_import.laps_from_file(p)
    assert f.session_key == "11-22-0" and f.meta["session_type"] == "Practice"
    assert [l["lap"] for l in f.laps] == [1, 2, 3]
    assert len(f.segments) == 1
    race = f.segments[0]
    assert race.session_key == "11-22-1" and race.meta["session_type"] == "Race" and race.path == str(p)
    assert [l["lap"] for l in race.laps] == [1, 2] and race.laps[0]["start_lap"] is True
    assert race.laps[0]["start_idx"] > f.laps[-1]["end_idx"]

    con = db.connect(":memory:")
    inbox = tmp_path / "in"
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    exports = {loaders.parse_g61_filename(x)["session_type"]: x for x in inbox.iterdir() if "Export" in x.name}
    assert set(exports) == {"iRacing - Practice", "iRacing - Race"} or set(exports) == {"Practice", "Race"}
    prac = pd.read_csv(next(v for k, v in exports.items() if k.endswith("Practice")))
    rc = pd.read_csv(next(v for k, v in exports.items() if k.endswith("Race")))
    assert len(prac) == 3 and len(rc) == 2 and list(rc["Start lap"]) == [1, 0]
    lap_ids = [x.name.rsplit(" - ", 1)[-1] for x in inbox.iterdir() if x.name.endswith(".csv.gz")]
    assert len(lap_ids) == 2 and len(set(lap_ids)) == 2
    group = pipeline._ibt_group_for(con, next(v for k, v in exports.items() if k.endswith("Race")).name)
    assert group is not None and [len(g.laps) for g in group] == [2] and group[0].meta["session_type"] == "Race"
    # a single-session file stores the same summary shape as before (no summary version change)
    row = con.execute("SELECT summary FROM ibt_files").fetchone()
    assert '"segments"' not in row["summary"]


# ---------------------------------------------------------------- #20 numeric YAML values

def test_file_meta_numeric_track_config(tmp_path):
    from tests.test_w9_ibt import YAML
    p = tmp_path / "x.ibt"
    write_ibt(p, session_rows(), yaml=YAML.replace("TrackConfigName: Full", "TrackConfigName: 2008"))
    f = ibt_import.laps_from_file(p)
    assert f.meta["track"] == "Test Raceway 2008"


# ---------------------------------------------------------------- #6 tyre temps for .ibt laps

def test_lap_extras_tyres_from_ibt_names():
    import numpy as np
    from aar_lib import visuals
    n = 200
    d = {"LatAccel": np.zeros(n), "LongAccel": np.zeros(n)}
    for pos in visuals.TYRE_POS:                        # .ibt names: carcass temp left, middle, right
        for suffix, t in zip(("CL", "CM", "CR"), (50.0, 48.0, 44.0)):
            d[f"{pos}temp{suffix}"] = np.full(n, t)
    ex = visuals.lap_extras(pd.DataFrame(d), pd.DataFrame(d))
    assert ex["tyres"] is not None
    assert ex["tyres"]["RF"] == [50.0, 48.0, 44.0]       # same order as the Garage 61 tireTemp[0..2] names
    assert ex["tyres"]["LF"] == [44.0, 48.0, 50.0]


# ---------------------------------------------------------------- #24 SessionTime clock for .ibt laps

def test_lap_frame_exports_session_time(tmp_path):
    files = _two_files(tmp_path)
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    tele = pd.read_csv(next(x for x in out if x.name.endswith(".csv.gz")))
    assert "SessionTime" in tele.columns and tele["SessionTime"].is_monotonic_increasing


def test_load_lap_uses_session_time_when_present(tmp_path):
    import numpy as np
    n = 100
    st = 500.0 + np.cumsum(np.where(np.arange(n) == 50, 0.1, 1 / 60))     # one sample hitch
    st = np.concatenate([[500.0], st[:-1]])
    d = pd.DataFrame({"Speed": np.full(n, 30.0), "LapDistPct": np.linspace(0, 0.99, n), "SessionTime": st})
    p = tmp_path / "lap.csv"
    d.to_csv(p, index=False)
    lap = loaders.load_lap(p, 2.0)
    assert np.allclose(lap["t"], st - 500.0)
    d.drop(columns="SessionTime").to_csv(p, index=False)                     # Garage 61 laps: uniform clock
    lap = loaders.load_lap(p, 2.0)
    assert np.allclose(lap["t"], np.arange(n) * 2.0 / n)


# ---------------------------------------------------------------- #23 mid-lap drive-through

def test_mid_lap_pit_road_marks_pit_lap(tmp_path):
    rows = session_rows((40.0, 38.0, 39.0))
    for r in rows:                                     # drive-through in the middle of lap 2
        if r["Lap"] == 2 and 0.4 < r["LapDistPct"] < 0.6:      # about 7.6 s on pit road
            r["OnPitRoad"] = True
    p = tmp_path / "x.ibt"
    write_ibt(p, rows)
    f = ibt_import.laps_from_file(p)
    by = {l["lap"]: l for l in f.laps}
    assert by[2]["pit_in"] is True and by[2]["pit_out"] is False
    assert not by[1]["pit_in"] and not by[3]["pit_in"] and not by[3]["pit_out"]


def test_out_lap_is_not_also_a_pit_lap(tmp_path):
    rows = session_rows((40.0, 38.0, 39.0))
    for r in rows:                                     # pit exit runs past the line: lap 1 starts on pit road
        if r["Lap"] == 1 and r["LapDistPct"] < 0.05:
            r["OnPitRoad"] = True
    p = tmp_path / "x.ibt"
    write_ibt(p, rows)
    lap1 = ibt_import.laps_from_file(p).laps[0]
    assert lap1["pit_out"] is True and lap1["pit_in"] is False


def test_ibt_paths_for_finds_file_of_later_segment(tmp_path):
    tel = _tel(tmp_path)
    p = tel / "x.ibt"
    _practice_then_race(p)
    con = db.connect(":memory:")
    inbox = tmp_path / "in"
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    race = next(x for x in inbox.iterdir() if "Export" in x.name and "Race" in x.name)
    prac = next(x for x in inbox.iterdir() if "Export" in x.name and "Practice" in x.name)
    assert pipeline._ibt_paths_for(con, race.name) == [str(p)]
    assert pipeline._ibt_paths_for(con, prac.name) == [str(p)]


# ---------------------------------------------------------------- review: a failed re-read keeps the good result

def test_failed_reread_keeps_stored_result(tmp_path, monkeypatch):
    import time
    tel = _tel(tmp_path)
    p = tel / "x.ibt"
    _practice_then_race(p)
    _old(p, 7200)
    con = db.connect(":memory:")
    inbox = tmp_path / "in"
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    race = next(x for x in inbox.iterdir() if "Export" in x.name and "Race" in x.name)
    before = dict(con.execute("SELECT session_key, laps, summary, status FROM ibt_files").fetchone())
    segs = [tuple(r) for r in con.execute("SELECT * FROM ibt_segments")]
    _old(p, 3600)                                         # touched by OneDrive, then locked while we read it
    real = ibt_import.laps_from_file

    def locked(path):
        raise PermissionError("locked")
    monkeypatch.setattr(ibt_import, "laps_from_file", locked)
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    row = con.execute("SELECT session_key, laps, summary, status, last_error, tries FROM ibt_files").fetchone()
    assert {k: row[k] for k in before} == before
    assert "locked" in row["last_error"] and row["tries"] == 1
    assert [tuple(r) for r in con.execute("SELECT * FROM ibt_segments")] == segs
    assert [len(g.laps) for g in pipeline._ibt_group_for(con, race.name)] == [2]
    later = time.time() + ibt_sync.ERROR_RETRY_S + 1
    assert ibt_sync.pending(con, str(tmp_path / "ir"), now=later) == [p]               # retried after the backoff
    assert ibt_sync.pending(con, str(tmp_path / "ir")) == []                           # not before
    monkeypatch.setattr(ibt_import, "laps_from_file", real)
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    row = con.execute("SELECT status, last_error, tries, summary FROM ibt_files").fetchone()
    assert row["status"] == "ok" and row["last_error"] is None and not row["tries"] and row["summary"]
    assert ibt_sync.pending(con, str(tmp_path / "ir"), now=later) == []


def test_rebuild_fallback_reads_the_matching_segment(tmp_path):
    from tests.test_w9_ibt import YAML
    tel = _tel(tmp_path)
    p = tel / "a.ibt"
    _practice_then_race(p)
    con = db.connect(":memory:")
    inbox = tmp_path / "in"
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    marker = '{"v": 1, "session_key": "11-22-0"}'                    # an older summary version on both rows
    con.execute("UPDATE ibt_files SET summary=?", (marker,))
    con.execute("UPDATE ibt_segments SET summary=?", (marker,))
    con.commit()
    for x in inbox.iterdir():
        x.unlink()
    q = tel / "b.ibt"                                                 # back in the car for the same race
    yaml = YAML.replace("   SessionType: Practice\n", "   SessionType: Practice\n - SessionNum: 1\n   SessionType: Race\n")
    rows = session_rows((40.5,))
    for r in rows:
        r["SessionNum"] = 1
    write_ibt(q, rows, yaml=yaml)
    ibt_sync.import_files(con, [q], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    rc = pd.read_csv(next(x for x in inbox.iterdir() if "Export" in x.name))
    assert "Race" in next(x for x in inbox.iterdir() if "Export" in x.name).name
    assert len(rc) == 3                                               # 2 race laps of a.ibt + 1 of b.ibt
    assert con.execute("SELECT summary FROM ibt_files WHERE path=?", (str(p),)).fetchone()[0] == marker


def test_race_laps_dated_after_practice_when_session_time_resets(tmp_path):
    from tests.test_w9_ibt import YAML
    yaml = YAML.replace("   SessionType: Practice\n", "   SessionType: Practice\n - SessionNum: 1\n   SessionType: Race\n")
    rows = session_rows((40.0, 38.0, 39.0))
    race = session_rows((41.0, 39.5))
    for r in race:
        r["SessionNum"] = 1
        r["SessionTime"] -= 100.0                       # iRacing starts the race clock at 0
    p = tmp_path / "x.ibt"
    write_ibt(p, rows + race, yaml=yaml)
    f = ibt_import.laps_from_file(p)
    prac_last = datetime.fromisoformat(f.laps[-1]["started_at"])
    race_first = datetime.fromisoformat(f.segments[0].laps[0]["started_at"])
    assert race_first > prac_last
    assert f.segments[0].laps[0]["lap_time_s"] > 40.9                # lap times still from SessionTime


def test_pit_road_flicker_is_not_a_pit_lap(tmp_path):
    rows = session_rows((40.0, 38.0, 39.0))
    lap2 = [r for r in rows if r["Lap"] == 2]
    for r in lap2[1000:1012]:                          # 0.2 s OnPitRoad blip on a flying lap (60 Hz)
        r["OnPitRoad"] = True
    p = tmp_path / "x.ibt"
    write_ibt(p, rows)
    by = {l["lap"]: l for l in ibt_import.laps_from_file(p).laps}
    assert by[2]["pit_in"] is False


def _no_start(path):
    import struct
    b = bytearray(path.read_bytes())
    struct.pack_into("<q", b, 112, 0)                  # zeroed disk header: no start time
    path.write_bytes(bytes(b))


def test_export_name_stable_after_file_without_start_is_deleted(tmp_path):
    tel = _tel(tmp_path)
    p, q = tel / "a.ibt", tel / "b.ibt"
    write_ibt(p, session_rows((40.0, 38.0)))
    write_ibt(q, session_rows((39.0,)))
    _no_start(p)
    _no_start(q)
    _old(p, 7200)
    con = db.connect(":memory:")
    inbox = tmp_path / "in"
    ibt_sync.import_files(con, [p], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    first = next(x.name for x in inbox.iterdir() if "Export" in x.name)
    for x in inbox.iterdir():
        x.unlink()
    p.unlink()
    ibt_sync.import_files(con, [q], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    again = next(x.name for x in inbox.iterdir() if "Export" in x.name)
    assert again == first
