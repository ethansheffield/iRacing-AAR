import numpy as np
import pandas as pd

from aar_lib import align as al
from aar_lib import corners as cn
from aar_lib.loaders import drop_wrap, is_own_lap, parse_g61_filename


def fake_lap(slow_window=None, slow_factor=0.85, n=6000, lap_time=100.0):
    """Synthetic lap on a 5 km circle with three slow corners. Optionally slower in one window."""
    pct = np.linspace(0, 1, n, endpoint=False)
    speed = np.full(n, 60.0)
    for c in (0.2, 0.5, 0.8):
        speed -= 35 * np.exp(-((pct - c) / 0.02) ** 2)
    if slow_window:
        lo, hi = slow_window
        m = (pct > lo) & (pct < hi)
        speed[m] *= slow_factor
    # time from speed along distance
    L = 5000.0
    dt = (L / n) / speed
    t = np.concatenate([[0], np.cumsum(dt)[:-1]])
    r = L / (2 * np.pi)
    ang = 2 * np.pi * pct
    lat = 29.0 + (r * np.sin(ang)) / 111_320
    lon = -81.0 + (r * np.cos(ang)) / (111_320 * np.cos(np.radians(29.0)))
    brake = np.clip(-np.gradient(speed) * 40, 0, 1)
    throttle = np.clip(np.gradient(speed) * 40 + 0.5, 0, 1)
    d = pd.DataFrame({"Speed": speed, "LapDistPct": pct, "Lat": lat, "Lon": lon, "Brake": brake,
                      "Throttle": throttle, "SteeringWheelAngle": 0.0, "YawRate": 0.0, "Gear": 3,
                      "PositionType": 3})
    d["t"] = t
    d["kph"] = d.Speed * 3.6
    return d


def test_time_lost_lands_in_slow_corner():
    ref = fake_lap()
    me = fake_lap(slow_window=(0.45, 0.55))
    a = al.align(me, ref, 4000)
    corners = cn.detect_corners(a, 6, 40)
    assert len(corners) == 3
    rows = cn.corner_metrics(a, corners)
    worst = max(rows, key=lambda r: r["time_lost_s"])
    assert abs(worst["lap_pct"] - 0.5) < 0.02
    assert worst["time_lost_s"] > 0.3
    others = [r for r in rows if r is not worst]
    assert all(abs(r["time_lost_s"]) < 0.05 for r in others)


def test_track_length_from_gps():
    d = fake_lap()
    assert abs(al.track_length_m(d) - 5000) < 25


def test_drop_wrap():
    d = pd.DataFrame({"LapDistPct": [0.1, 0.5, 0.9998, 0.00005], "Speed": [1, 1, 1, 1]})
    assert len(drop_wrap(d)) == 3


def test_parse_own_lap():
    m = parse_g61_filename("Garage 61 - Ethan Sheffield - Chevrolet Corvette Z06 GT3.R - "
                           "Daytona International Speedway Road Course - 01.46.168 - 01M9EVM54XK12F1XRFY2GC108V.csv")
    assert m["kind"] == "lap"
    assert m["driver"] == "Ethan Sheffield"
    assert m["car"] == "Chevrolet Corvette Z06 GT3.R"
    assert m["track"] == "Daytona International Speedway Road Course"
    assert abs(m["lap_time_s"] - 106.168) < 1e-9
    assert m["lap_id"] == "01M9EVM54XK12F1XRFY2GC108V"
    assert is_own_lap(m, "Ethan Sheffield")


def test_parse_reference_non_ascii_and_upload_prefix():
    m = parse_g61_filename("cb12777d-Garage_61_-_Søren_Broby_-_Chevrolet_Corvette_Z06_GT3.R_-_"
                           "Daytona_International_Speedway_Road_Course_-_01.42.179_-_01JXTHAG7Y8K1BJX2PYJNWGMH8.csv")
    assert m["kind"] == "lap"
    assert m["driver"] == "Søren Broby"
    assert abs(m["lap_time_s"] - 102.179) < 1e-9
    assert not is_own_lap(m, "Ethan Sheffield")


def test_parse_session_export():
    m = parse_g61_filename("Garage 61 - Practice - Export - 2026-12-10-11-31-28.csv")
    assert m["kind"] == "session_export"
    assert m["session_type"] == "Practice"
    assert m["exported_at"].hour == 11


def test_corner_map_keeps_user_names(tmp_path):
    corners = [{"index": 0, "lap_pct": 0.2}, {"index": 1, "lap_pct": 0.5}]
    cn.load_or_create_corner_map(tmp_path, "trk", corners)
    f = tmp_path / "trk.json"
    f.write_text(f.read_text().replace('"C2"', '"Bus stop"'))
    again = [{"index": 0, "lap_pct": 0.205}, {"index": 1, "lap_pct": 0.49}]
    cn.load_or_create_corner_map(tmp_path, "trk", again)
    assert again[1]["name"] == "Bus stop"
    assert again[0]["name"] == "C1"
