"""Data added for the dense report layout: per-lap sector grid, friction circle, tyre temps, brake bias,
gear in the full-lap trace, and the bundled font route. Small synthetic data only."""
import numpy as np
import pandas as pd

from aar_lib import align, session, visuals


def _export():
    rows = []
    for lap, secs in [(1, [30.5, 40.6]), (2, [30.0, 40.2]), (3, [30.3, 40.0]), (4, [30.1, 40.4])]:
        rows.append({"Run": 1, "Lap": lap, "Lap time": sum(secs), "Clean": 1, "Pit in": 0, "Pit out": 0,
                     "Sector 1": secs[0], "Sector 2": secs[1]})
    return pd.DataFrame(rows)


def test_lap_grid_gaps_are_to_best_sector():
    g = session.lap_grid(_export(), cutoff_pct=107)
    assert g["sectors"] == ["S1", "S2"] and g["best"] == [30.0, 40.0]
    by = {r["label"]: r for r in g["laps"]}
    assert len(g["laps"]) == 4
    gaps = [r["gaps"] for r in g["laps"]]
    assert [0.0, 0.2] in gaps and [0.3, 0.0] in gaps
    assert sum(r["best_lap"] for r in g["laps"]) == 1
    assert all(r["gaps"][0] >= 0 and r["gaps"][1] >= 0 for r in by.values())


def _lap(n=500, bias=56.0, tyres=True):
    d = {"LatAccel": np.sin(np.linspace(0, 6, n)) * 15.0, "LongAccel": np.cos(np.linspace(0, 6, n)) * 12.0,
         "dcBrakeBias": np.full(n, bias)}
    if tyres:
        for pos in visuals.TYRE_POS:
            for i, t in enumerate((50.0, 48.0, 44.0)):
                d[f"{pos}tireTemp[{i}]"] = np.full(n, t)
    return pd.DataFrame(d)


def test_lap_extras_friction_circle_tyres_and_bias():
    ex = visuals.lap_extras(_lap(), _lap(bias=57.0))
    assert len(ex["gg"]["lat"]) == len(ex["gg"]["lon"]) == len(ex["gg"]["flag"]) <= visuals.GG_POINTS + visuals.GG_FLAG_POINTS
    assert 1.0 < ex["gg"]["peak_brake_g"] < 1.3 and 1.3 < ex["gg"]["peak_lat_g"] < 1.6
    assert ex["tyres"]["RF"] == [50.0, 48.0, 44.0]        # right tyres: index 0 is the inside
    assert ex["tyres"]["LF"] == [44.0, 48.0, 50.0]        # left tyres reversed to inside, middle, outside
    assert ex["bias"] == {"me": 56.0, "ref": 57.0}


def test_lap_extras_missing_channels_are_none():
    ex = visuals.lap_extras(pd.DataFrame({"Speed": [1.0, 2.0]}), pd.DataFrame({"Speed": [1.0]}))
    assert ex == {"gg": None, "tyres": None, "bias": None}


def test_downsample_carries_gear():
    n = 50
    a = {"pct": np.linspace(0, 1, n), "delta": np.zeros(n)}
    for side in ("me", "ref"):
        a[f"{side}_kph"] = np.full(n, 100.0)
        a[f"{side}_Throttle"] = np.ones(n)
        a[f"{side}_Brake"] = np.zeros(n)
        a[f"{side}_Gear"] = np.full(n, 3.0)
    t = align.downsample(a, points=10)
    assert t["me_gear"] == [3] * 10 and t["ref_gear"] == [3] * 10


def test_bundled_fonts_exist():
    from aar_lib.app import ASSETS
    for w in (400, 500, 700):
        assert (ASSETS / f"plex-condensed-{w}.woff2").stat().st_size > 10_000
