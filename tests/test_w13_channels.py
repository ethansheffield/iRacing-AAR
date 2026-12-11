"""Channel probe, session meta and the Phase 1 doctor check. Synthetic .ibt files only."""
import hashlib
import sqlite3
import struct
import time

import pytest

from aar_lib import channels, db, doctor, ibt, ibt_sync, pipeline
from test_w9_ibt import session_rows, write_ibt

YAML = """---
WeekendInfo:
 TrackName: daytona 2011 road
 TrackDisplayName: Daytona International Speedway
 TrackConfigName: Road Course
 TrackID: 192
 TrackLength: 5.6873 km
 TrackNumTurns: 12
 SessionID: 11
 SubSessionID: 22
DriverInfo:
 DriverCarIdx: 1
 DriverCarRedLine: 8000.000
 DriverCarSLFirstRPM: 7000.000
 DriverCarSLShiftRPM: 7700.000
 DriverCarSLLastRPM: 7600.000
 DriverCarSLBlinkRPM: 7950.000
 DriverCarGearNumForward: 6
 DriverCarEstLapTime: 102.5027
 DriverCarFuelMaxLtr: 104.000
 Drivers:
 - CarIdx: 0
   UserName: Someone Else
   CarScreenName: Other Car
   CarPath: othercar
   CarID: 1
 - CarIdx: 1
   UserName: Test Driver
   CarScreenName: Test Car GT3
   CarPath: testcargt3
   CarID: 184
SplitTimeInfo:
 Sectors:
 - SectorNum: 0
   SectorStartPct: 0.000000
 - SectorNum: 1
   SectorStartPct: 0.630555
 - SectorNum: 2
   SectorStartPct: 0.137196
...
"""

# name, type (1 bool, 4 float, 5 double), count, unit
VARS = [("SessionTime", 5, 1, "s"), ("Brake", 4, 1, "%"), ("LFbrakeLinePress", 4, 1, "bar"),
        ("BrakeABSactive", 1, 1, ""), ("LongAccel", 4, 1, "m/s^2"), ("SteeringWheelTorque_ST", 4, 6, "N*m")]
SIZES = {1: 1, 4: 4, 5: 8}


def write_probe_ibt(path, n_rows=10, yaml=YAML, tick_rate=60):
    """Minimal .ibt with units and array lengths in the variable headers. All samples are zero."""
    offsets, off = {}, 0
    for name, t, count, _ in VARS:
        offsets[name] = off
        off += SIZES[t] * count
    buf_len = off
    si = yaml.encode()
    vh_off = 144
    si_off = vh_off + 144 * len(VARS)
    data_off = si_off + len(si)
    out = bytearray(data_off + buf_len * n_rows)
    struct.pack_into("<10i", out, 0, 2, 1, tick_rate, 1, len(si), si_off, len(VARS), vh_off, 1, buf_len)
    struct.pack_into("<4i", out, 48, 0, data_off, 0, 0)
    struct.pack_into("<qddii", out, 112, 1_765_000_000, 0.0, 0.0, 0, n_rows)
    for i, (name, t, count, unit) in enumerate(VARS):
        o = vh_off + 144 * i
        struct.pack_into("<3i", out, o, t, offsets[name], count)
        out[o + 16:o + 16 + len(name)] = name.encode()
        out[o + 112:o + 112 + len(unit)] = unit.encode()
    out[si_off:si_off + len(si)] = si
    path.write_bytes(bytes(out))


def test_probe_lists_channels_with_units_and_counts(tmp_path):
    p = tmp_path / "x.ibt"
    write_probe_ibt(p, tick_rate=60)
    t = ibt.read(p)
    try:
        pr = channels.probe(t)
    finally:
        t.close()
    assert set(pr["channels"]) == {v[0] for v in VARS}
    assert pr["channels"]["Brake"] == {"unit": "%", "count": 1}
    assert pr["channels"]["LFbrakeLinePress"] == {"unit": "bar", "count": 1}
    assert pr["channels"]["SteeringWheelTorque_ST"] == {"unit": "N*m", "count": 6}
    assert pr["tick_rate"] == 60
    assert pr["car"] == "Test Car GT3" and pr["car_path"] == "testcargt3" and pr["car_id"] == 184
    assert pr["track_id"] == 192 and pr["track_config"] == "Road Course" and pr["track_name"] == "daytona 2011 road"


def test_session_fields_from_yaml(tmp_path):
    p = tmp_path / "x.ibt"
    write_probe_ibt(p)
    f = channels.probe_file(p)["meta"]
    assert f["track_length_m"] == pytest.approx(5687.3)
    assert f["num_turns"] == 12 and f["gears_fwd"] == 6
    assert f["redline_rpm"] == 8000.0 and f["sl_first_rpm"] == 7000.0 and f["sl_shift_rpm"] == 7700.0
    assert f["sl_last_rpm"] == 7600.0 and f["sl_blink_rpm"] == 7950.0
    assert f["est_lap_s"] == pytest.approx(102.5027) and f["fuel_max_l"] == 104.0
    assert f["sector_starts"] == [0.0, 0.137196, 0.630555]                 # sorted
    assert channels.session_fields({})["track_length_m"] is None             # empty YAML does not raise


def test_track_length_parse():
    assert channels.track_length_m("5.73 km") == 5730.0
    assert channels.track_length_m("5.6873 km") == pytest.approx(5687.3)
    assert channels.track_length_m("2.5 mi") == pytest.approx(4023.36)
    assert channels.track_length_m("812 m") == 812.0
    assert channels.track_length_m(None) is None and channels.track_length_m("unknown") is None


def test_requires_returns_missing_names():
    have = {"Brake", "Speed", "LongAccel", "BrakeABSactive"}
    ref_csv = {"Brake", "Speed", "LapDistPct", "ABSActive"}                   # Garage 61 column names
    ok, missing = channels.check({"Brake", "Speed"}, have, ref_csv)
    assert ok and missing == []
    ok, missing = channels.check({"Brake", "LongAccel", "BrakeRaw"}, have, ref_csv)
    assert not ok and missing == ["BrakeRaw", "ref:BrakeRaw", "ref:LongAccel"]
    ok, _ = channels.check({"BrakeABSactive"}, have, ref_csv)                # ABSActive is the CSV alias
    assert ok
    ok, missing = channels.check({"BrakeRaw"}, have)                         # own-only metric
    assert not ok and missing == ["BrakeRaw"]
    assert channels.missing_preferred({"BrakeABSCutPct", "Brake"}, have, ref_csv) == \
        ["BrakeABSCutPct", "ref:BrakeABSCutPct"]


def _ibt_session(con, key, path, export_tag=None):
    ibt_sync._con(con)
    tag = export_tag or hashlib.sha1(key.encode()).hexdigest()[:10]
    exp = f"iRacing - Practice - Export - 2026-01-01-10-00-00 - {tag}.csv"
    sid = con.execute("INSERT INTO sessions (export_file, created_at) VALUES (?, 'now')", (exp,)).lastrowid
    con.execute("INSERT INTO ibt_files (path, name, session_key, laps, status) VALUES (?,?,?,?,?)",
                (str(path), path.name, key, 3, "ok"))
    con.commit()
    return db.session(con, sid)


def test_session_without_ibt_is_probe_unavailable(tmp_path):
    con = db.connect(":memory:")
    s = _ibt_session(con, "11-22-0", tmp_path / "gone.ibt")                  # known file, deleted from disk
    m = pipeline.ensure_session_meta(con, s, log=lambda *a: None)
    assert m["probe_state"] == "probe_unavailable" and m["track_length_m"] is None
    sid = con.execute("INSERT INTO sessions (export_file, created_at) VALUES "
                      "('Garage 61 - Practice - Export - x.csv', 'now')").lastrowid
    m = pipeline.ensure_session_meta(con, db.session(con, sid), log=lambda *a: None)
    assert m["probe_state"] == "probe_unavailable"                           # Garage 61 session: no .ibt at all


def test_session_meta_backfill_from_ibt_on_disk(tmp_path):
    p = tmp_path / "x.ibt"
    write_probe_ibt(p)
    con = db.connect(":memory:")
    s = _ibt_session(con, "11-22-0", p)
    m = pipeline.ensure_session_meta(con, s, log=lambda *a: None)
    assert m["probe_state"] == "ok" and m["track_length_m"] == pytest.approx(5687.3)
    assert m["tick_rate"] == 60 and m["track_id"] == 192 and m["sector_starts"] == [0.0, 0.137196, 0.630555]
    assert db.ibt_channels(con, str(p))["LFbrakeLinePress"] == ("bar", 1)
    p.unlink()                                                               # stored row is reused, file not needed
    assert pipeline.ensure_session_meta(con, s, log=lambda *a: None)["probe_state"] == "ok"


def test_backfill_never_raises(tmp_path):
    con = db.connect(":memory:")
    logs = []
    assert pipeline.ensure_session_meta(con, {"id": 1, "export_file": None, "broken": True},
                                        log=logs.append)["probe_state"] == "probe_unavailable"
    con.close()
    assert pipeline.ensure_session_meta(con, {"id": 2}, log=logs.append) is None    # closed database
    assert logs and "Channel probe skipped" in logs[-1]


def test_import_records_probe(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "a.ibt"
    write_ibt(p, session_rows())
    con = db.connect(":memory:")
    ibt_sync.import_files(con, [p], inbox_dir=str(tmp_path / "in"), driver_name="Me", log=lambda *a: None)
    chans = db.ibt_channels(con, str(p))
    assert {"Brake", "LapDistPct", "Speed"} <= set(chans)
    row = db.ibt_probe(con, str(p))
    assert row["car"] == "Test Car GT3" and row["tick_rate"] == 60
    assert row["meta"]["track_length_m"] == pytest.approx(1000.0)


def test_doctor_channel_check_is_info_only(tmp_path):
    p = tmp_path / "x.ibt"
    write_probe_ibt(p)
    dbp = tmp_path / "aar.db"
    con = db.connect(str(dbp))
    ibt_sync._con(con)
    con.execute("INSERT INTO ibt_files (path, name, mtime, session_key, laps, status) VALUES (?,?,?,?,?,?)",
                (str(p), p.name, time.time(), "11-22-0", 3, "ok"))
    con.commit()
    db.save_probe(con, str(p), channels.probe_file(p))
    con.close()
    rows = doctor.phase1_channels(str(dbp), 7)
    assert len(rows) == 1
    status, name, detail = rows[0]
    assert status == "PASS" and name == doctor.CHANNELS_CHECK_NAME
    assert detail.startswith("Test Car GT3: 4 of 12 present")
    assert "BrakeRaw" in detail and "Lat" in detail and "LongAccel" not in detail.split("missing")[1]
    # old files fall outside the window; an empty database is still not a failure
    assert "no cars" in doctor.phase1_channels(str(dbp), 7, now=time.time() + 30 * 86400)[0][2]
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    assert [r[0] for r in doctor.phase1_channels(str(empty), 7)] == ["PASS"]
    assert all(r[0] == "PASS" for r in doctor.phase1_channels(str(tmp_path / "nope" / "x.db"), 7))
