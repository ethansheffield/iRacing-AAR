"""Builds a tiny synthetic .ibt file (same binary layout iRacing writes) and reads it back."""
import struct

import numpy as np
import pandas as pd
import pytest

from aar_lib import db, ibt, ibt_import, ibt_sync

YAML = """---
WeekendInfo:
 TrackDisplayName: Test Raceway
 TrackConfigName: Full
 TrackLength: 1.0000 km
 SessionID: 11
 SubSessionID: 22
 TrackSurfaceTemp: 30.00 C
 TrackAirTemp: 20.00 C
SessionInfo:
 Sessions:
 - SessionNum: 0
   SessionType: Practice
DriverInfo:
 DriverCarIdx: 0
 Drivers:
 - CarIdx: 0
   UserName: Test Driver
   UserID: 42
   CarScreenName: Test Car GT3
   CarPath: testcargt3
SplitTimeInfo:
 Sectors:
 - SectorNum: 0
   SectorStartPct: 0.000000
 - SectorNum: 1
   SectorStartPct: 0.500000
...
"""

# name, type (2 int, 4 float, 5 double, 1 bool)
VARS = [("SessionTime", 5), ("SessionNum", 2), ("Lap", 2), ("LapDistPct", 4), ("Speed", 4), ("Throttle", 4),
        ("Brake", 4), ("SteeringWheelAngle", 4), ("YawRate", 4), ("Gear", 2), ("Lat", 5), ("Lon", 5),
        ("PlayerTrackSurface", 2), ("PlayerCarMyIncidentCount", 2), ("OnPitRoad", 1), ("LapLastLapTime", 4)]
SIZES = {1: 1, 2: 4, 4: 4, 5: 8}
FMT = {1: "?", 2: "i", 4: "f", 5: "d"}


def write_ibt(path, rows, yaml=YAML):
    offsets, off = {}, 0
    for name, t in VARS:
        offsets[name] = off
        off += SIZES[t]
    buf_len = off
    var_hdr_off = 144
    si = yaml.encode()
    si_off = var_hdr_off + 144 * len(VARS)
    data_off = si_off + len(si)
    out = bytearray(data_off + buf_len * len(rows))
    struct.pack_into("<10i", out, 0, 2, 1, 60, 1, len(si), si_off, len(VARS), var_hdr_off, 1, buf_len)
    struct.pack_into("<4i", out, 48, 0, data_off, 0, 0)
    struct.pack_into("<qddii", out, 112, 1_765_000_000, 0.0, 0.0, 0, len(rows))
    for i, (name, t) in enumerate(VARS):
        o = var_hdr_off + 144 * i
        struct.pack_into("<3i", out, o, t, offsets[name], 1)
        out[o + 16:o + 16 + len(name)] = name.encode()
    out[si_off:si_off + len(si)] = si
    for r, row in enumerate(rows):
        base = data_off + r * buf_len
        for name, t in VARS:
            struct.pack_into("<" + FMT[t], out, base + offsets[name], row.get(name, 0))
    path.write_bytes(bytes(out))


def session_rows(lap_times=(40.0, 38.0, 39.0), off_track_lap=None):
    """Out of the pits, then full laps of a 1 km track at 60 Hz."""
    rows, t, lap = [], 100.0, 0
    last = -1.0
    # partial first lap from pct 0.6 on pit road
    for k in range(600):
        p = 0.6 + 0.4 * k / 600
        rows.append(dict(SessionTime=t, Lap=lap, LapDistPct=p, Speed=20, OnPitRoad=k < 100, PlayerTrackSurface=3,
                         LapLastLapTime=last, Lat=29.0 + p / 1000, Lon=-81.0))
        t += 1 / 60
    for n, lt in enumerate(lap_times, start=1):
        lap += 1
        samples = int(lt * 60)
        for k in range(samples):
            p = k / samples
            surf = 0 if (off_track_lap == n and 0.3 < p < 0.32) else 3
            rows.append(dict(SessionTime=t, Lap=lap, LapDistPct=p, Speed=25 + 5 * np.sin(p * 6.28), Throttle=1.0,
                             PlayerTrackSurface=surf, LapLastLapTime=last, Lat=29.0 + p / 1000, Lon=-81.0))
            t += 1 / 60
        last = lt
    rows.append(dict(SessionTime=t, Lap=lap + 1, LapDistPct=0.001, PlayerTrackSurface=3, LapLastLapTime=last))
    return rows


def test_reader_roundtrip(tmp_path):
    p = tmp_path / "testcargt3_test full 2026-01-01 10-00-00.ibt"
    write_ibt(p, session_rows())
    t = ibt.read(p)
    assert t.tick_rate == 60 and "LapDistPct" in t.vars
    assert t.channel("Lap").max() == 4
    si = t.session_info()
    assert si["WeekendInfo"]["TrackDisplayName"] == "Test Raceway"


def test_laps_times_sectors_and_clean_flag(tmp_path):
    p = tmp_path / "s.ibt"
    write_ibt(p, session_rows(off_track_lap=2))
    f = ibt_import.laps_from_file(p)
    assert f.session_key == "11-22-0"
    assert [l["lap"] for l in f.laps] == [1, 2, 3]
    assert f.laps[0]["lap_time_s"] == pytest.approx(40.0, abs=0.05)
    assert f.laps[1]["clean"] is False and f.laps[0]["clean"] is True
    assert sum(f.laps[0]["sectors"]) == pytest.approx(f.laps[0]["lap_time_s"], abs=0.05)
    assert f.meta["car"] == "Test Car GT3" and f.meta["track"] == "Test Raceway Full"


def test_group_export_and_best_lap_files(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    files = [ibt_import.laps_from_file(p1), ibt_import.laps_from_file(p2)]
    out = ibt_import.build_group(files, "Ethan Sheffield", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    lapf = next(x for x in out if x.name.endswith(".csv.gz"))
    d = pd.read_csv(exp)
    assert set(d.Run) == {1, 2}
    assert "01.37.500" in lapf.name or "01.38.000" in lapf.name or "00.37.500" in lapf.name
    tele = pd.read_csv(lapf)
    assert {"Speed", "LapDistPct", "Brake", "Throttle", "PositionType"} <= set(tele.columns)


def test_index_reads_each_file_once(tmp_path):
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "x.ibt"
    write_ibt(p, session_rows())
    import os
    import time
    old = time.time() - 3600
    os.utime(p, (old, old))
    con = db.connect(":memory:")
    n1, left = ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"),
                                     driver_name="Me", pause_s=0, log=lambda *a: None)
    assert n1 == 2 and left == 0
    n2, _ = ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(tmp_path / "in"),
                                  driver_name="Me", pause_s=0, log=lambda *a: None)
    assert n2 == 0
    assert ibt_sync.progress(con, str(tmp_path / "ir")) == (1, 1)
