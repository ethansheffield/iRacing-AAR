"""W8b: race start lap is left out of the stats, iRacing -1 laps are not clean, old summaries are read again."""
import json
import os
import time

import pandas as pd
import pytest

from aar_lib import braking, db, ibt_import, ibt_sync
from aar_lib.session import build_session, rejected_laps, session_stats, valid_laps
from tests.test_w9_ibt import YAML, session_rows, write_ibt

BASE = "2026-12-10T00:00:00Z"


def race_yaml(kind="Race"):
    return YAML.replace("SessionType: Practice", f"SessionType: {kind}")


def frame(rows):
    cols = ["Run", "Lap", "Lap time", "Started at", "Driver", "Clean", "Pit in", "Pit out", "Start lap",
            "Track temp", "Air temperature", "Sector 1", "Sector 2", "Sector 3"]
    d = pd.DataFrame(rows, columns=cols)
    d["Started at"] = pd.to_datetime(d["Started at"], utc=True)
    return d


def lap(n, s, clean=1, start=0, pout=0):
    return [1, 0 if pout else n, 3 * s, BASE, "Me", clean, 0, pout, start, 30, 20, s, s, s]


# ---------------------------------------------------------------- detection in the .ibt reader

def test_race_first_lap_is_start_lap(tmp_path):
    p = tmp_path / "r.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml("Race"))
    f = ibt_import.laps_from_file(p)
    assert [l["start_lap"] for l in f.laps] == [True, False, False]
    assert [l["pit_out"] for l in f.laps] == [False, False, False]


@pytest.mark.parametrize("kind", ["Qualify", "Practice", "Offline Testing"])
def test_other_sessions_keep_lap_one(tmp_path, kind):
    p = tmp_path / "q.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml(kind))
    f = ibt_import.laps_from_file(p)
    assert not any(l["start_lap"] for l in f.laps)


def test_later_file_of_a_race_has_no_start_lap(tmp_path):
    rows = session_rows()
    for r in rows:
        if "Lap" in r:
            r["Lap"] += 5                       # a second run: the lap counter is already at 6
    p = tmp_path / "r2.ibt"
    write_ibt(p, rows, yaml=race_yaml())
    assert not any(l["start_lap"] for l in ibt_import.laps_from_file(p).laps)


def test_export_has_start_lap_column_and_best_lap_skips_it(tmp_path):
    p = tmp_path / "r.ibt"
    write_ibt(p, session_rows((30.0, 40.0, 41.0)), yaml=race_yaml())      # the start lap is the fastest
    f = ibt_import.laps_from_file(p)
    out = ibt_import.build_group([f], "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    d = pd.read_csv(exp)
    assert list(d["Start lap"]) == [1, 0, 0] and list(d["Lap"]) == [1, 2, 3]
    best = next(x for x in out if x.name.endswith(".csv.gz"))
    assert "R1L2" in best.name                                              # lap 2, not the 30 s start lap


# ---------------------------------------------------------------- iRacing -1 laps

def test_lap_iracing_did_not_time_is_not_clean(tmp_path):
    rows = session_rows()
    for r in rows:
        if r.get("Lap") == 3:
            r["LapLastLapTime"] = -1.0           # iRacing published -1 when lap 2 ended
    p = tmp_path / "x.ibt"
    write_ibt(p, rows, yaml=race_yaml("Practice"))
    f = ibt_import.laps_from_file(p)
    assert [l["clean"] for l in f.laps] == [True, False, True]
    assert [l["iracing_invalid"] for l in f.laps] == [False, True, False]


# ---------------------------------------------------------------- stats rules

def test_start_lap_is_left_out_of_stats_and_listed():
    d = frame([lap(1, 28.0, start=1), lap(2, 30.0), lap(3, 30.2), lap(4, 30.1), lap(5, 30.3), lap(6, 30.4)])
    st = session_stats(d)
    assert st["best_lap_s"] == pytest.approx(90.0)
    assert st["valid_clean_laps"] == 5
    rej = rejected_laps(d).set_index("Lap")["reason"]
    assert rej[1] == "start lap"
    assert 1 not in set(valid_laps(d)["Lap"])


def test_without_start_lap_flag_lap_one_counts():
    d = frame([lap(1, 28.0), lap(2, 30.0), lap(3, 30.2)])
    assert session_stats(d)["best_lap_s"] == pytest.approx(84.0)


def test_start_lap_was_the_only_clean_lap_uses_no_clean_laps_path():
    d = frame([lap(1, 30.0, start=1), lap(2, 30.2, clean=0), lap(3, 30.4, clean=0)])
    st = session_stats(d)
    assert st["clean_basis"] is False
    assert st["best_lap_s"] == pytest.approx(90.6)          # best valid (unclean) lap, not the start lap


def test_start_lap_was_the_only_lap_says_why():
    d = frame([lap(1, 30.0, start=1)])
    with pytest.raises(ValueError, match="start lap"):
        session_stats(d)


def test_build_session_keeps_start_lap_in_rejected_list(tmp_path):
    d = frame([lap(1, 30.0, start=1), lap(2, 30.2, clean=0), lap(3, 30.4, clean=0)])
    d["Started at"] = BASE
    p = tmp_path / "iRacing - Race - Export - 2026-12-10-00-00-00 - abc.csv"
    d.to_csv(p, index=False)
    s = build_session(p)
    assert s["stats"]["clean_basis"] is False and s["stats"]["best_lap_s"] == pytest.approx(90.6)
    assert [(r["lap"], r["reason"]) for r in s["rejected"]] == [(1, "start lap")]


def test_braking_clean_laps_leave_start_lap_out():
    laps = [{"key": f"k{n}", "run": 1, "lap": n, "lap_time_s": 90.0 + 0.1 * n, "pit_in": False, "pit_out": False,
             "clean": True, "sectors": [30.0, 30.0, 30.0 + 0.1 * n], "start_lap": n == 1} for n in range(1, 9)]
    out = braking.clean_laps(laps)
    assert 1 not in [l["lap"] for l in out["clean"]]
    assert next(r for r in out["rejected"] if r["lap"] == 1)["reason"] == "start lap"


# ---------------------------------------------------------------- re-import

def test_old_summary_version_is_read_again(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml())
    old = time.time() - 3600
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    kw = dict(iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"), driver_name="Me", pause_s=0,
              log=lambda *a: None)
    assert ibt_sync.history_step(con, **kw)[0] == 2
    assert ibt_sync.history_step(con, **kw)[0] == 0                       # current version: not read again
    stored = json.loads(con.execute("SELECT summary FROM ibt_files").fetchone()[0])
    assert stored["v"] == ibt_import.SUMMARY_VERSION and stored["laps"][0]["start_lap"] is True
    stored["v"] = 1                                                        # a summary written before W8b
    con.execute("UPDATE ibt_files SET summary=?", (json.dumps(stored),))
    con.commit()
    assert len(ibt_sync.pending(con, str(tmp_path / "ir"))) == 1
    assert ibt_import.summary_from_json(p, json.dumps(stored)) is None
    assert ibt_sync.history_step(con, **kw)[0] == 2                       # read again
    assert ibt_sync.pending(con, str(tmp_path / "ir")) == []


def test_files_without_a_summary_are_not_retried_forever(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows()[:50])                                      # too short: no laps
    old = time.time() - 3600
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"),
                          driver_name="Me", pause_s=0, log=lambda *a: None)
    assert ibt_sync.pending(con, str(tmp_path / "ir")) == []


def test_ok_file_with_no_stored_summary_is_read_again(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml())
    old = time.time() - 3600
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    kw = dict(iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"), driver_name="Me", pause_s=0,
              log=lambda *a: None)
    ibt_sync.history_step(con, **kw)
    con.execute("UPDATE ibt_files SET summary=NULL")                       # a database from before summaries existed
    con.commit()
    assert len(ibt_sync.pending(con, str(tmp_path / "ir"))) == 1
    assert ibt_sync.history_step(con, **kw)[0] == 2
    assert ibt_sync.pending(con, str(tmp_path / "ir")) == []


def test_progress_counts_files_waiting_for_a_re_read_as_not_done(tmp_path):
    """The background worker only runs while done < total, so stale files must not count as done."""
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml())
    old = time.time() - 3600
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"),
                          driver_name="Me", pause_s=0, log=lambda *a: None)
    assert ibt_sync.progress(con, str(tmp_path / "ir")) == (1, 1)
    assert ibt_sync.progress(con, str(tmp_path / "ir"), 30) == (1, 1)
    con.execute("UPDATE ibt_files SET summary=NULL")
    con.commit()
    assert ibt_sync.progress(con, str(tmp_path / "ir")) == (0, 1)
    assert ibt_sync.progress(con, str(tmp_path / "ir"), 30) == (0, 1)


def test_reimport_step_reads_old_files_whatever_their_age(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml())
    old = time.time() - 400 * 86400                                          # far outside the recent window
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    kw = dict(iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"), driver_name="Me", pause_s=0,
              log=lambda *a: None)
    assert ibt_sync.history_step(con, **kw)[0] == 2
    assert ibt_sync.reimport_left(con, str(tmp_path / "ir")) == 0
    assert ibt_sync.reimport_step(con, **kw) == (0, 0)
    con.execute("UPDATE ibt_files SET summary=NULL")
    con.commit()
    assert ibt_sync.reimport_left(con, str(tmp_path / "ir")) == 1
    assert ibt_sync.reimport_step(con, **kw) == (2, 0)
    assert ibt_sync.reimport_left(con, str(tmp_path / "ir")) == 0


def test_reimport_all_is_one_shot_with_no_pause(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    for i in range(3):
        p = tel / f"x{i}.ibt"
        write_ibt(p, session_rows(), yaml=race_yaml().replace("SubSessionID: 22", f"SubSessionID: {30 + i}"))
        old = time.time() - 3600
        os.utime(p, (old, old))
    con = db.connect(":memory:")
    kw = dict(iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"), driver_name="Me")
    ibt_sync.import_files(con, ibt_sync.pending(con, kw["iracing_dir"]), inbox_dir=kw["inbox_dir"], driver_name="Me",
                          log=lambda *a: None)
    assert ibt_sync.reimport_left(con, kw["iracing_dir"]) == 0
    con.execute("UPDATE ibt_files SET summary=NULL")
    con.commit()
    runs = []
    n = ibt_sync.reimport_all(con, **kw, run_pipeline=lambda: runs.append(1), batch=2, log=lambda *a: None)
    assert n == 3 + 1 or n >= 3                      # batches of 2 then 1
    assert ibt_sync.reimport_left(con, kw["iracing_dir"]) == 0 and len(runs) == 2


def test_opening_a_report_does_not_mark_a_file_as_re_read(tmp_path):
    """A report reading an old summary must not store a new one, or the re-import skips the file and its
    session keeps the old numbers (session 101 bug)."""
    import hashlib
    from aar_lib import pipeline
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows(), yaml=race_yaml())
    old = time.time() - 3600
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"), driver_name="Me",
                          pause_s=0, log=lambda *a: None)
    con.execute("UPDATE ibt_files SET summary=NULL")
    con.commit()
    key = con.execute("SELECT session_key FROM ibt_files").fetchone()[0]
    tag = hashlib.sha1(key.encode()).hexdigest()[:10]
    group = pipeline._ibt_group_for(con, f"iRacing - Race - Export - 2026-01-01-00-00-00 - {tag}.csv")
    assert group and group[0].laps[0]["start_lap"] is True
    assert con.execute("SELECT summary FROM ibt_files").fetchone()[0] is None
    assert ibt_sync.reimport_left(con, str(tmp_path / "ir")) == 1
