"""Distance base (task 3): official track length, 1 m grid, time on grid, phase loss. Synthetic only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

from aar_lib import align as al
from aar_lib import distance as ds

from test_w1_compare import fake_lap

L = 1000.0


def _wrapped_lap(n=1200):
    """A lap on a 1000 m track that starts 5 samples before the line (pct near 1), wraps, and has one
    sample that jumps 20 m backwards halfway round."""
    pct = (np.arange(n) / (n - 5) - 5 / (n - 5)) % 1.0
    speed = np.full(n, 40.0)
    gear = np.where(pct < 0.5, 3, 4)
    d = pd.DataFrame({"LapDistPct": pct, "Speed": speed, "Gear": gear,
                      "ABSActive": pct > 0.7, "Brake": pct})
    d.loc[600, "LapDistPct"] = d.loc[600, "LapDistPct"] - 0.02
    return d


def test_wrap_and_backwards_sample_resample_to_monotonic_grid():
    d = _wrapped_lap()
    g, info = ds.resample_to_grid(d, L)
    assert len(g) == int(L) + 1
    assert np.all(np.diff(g["dist_m"]) == 1.0)
    assert g["dist_m"].iloc[0] == 0 and g["dist_m"].iloc[-1] == L
    assert info["dropped"] >= 1
    assert info["confidence"] == "high"
    # Brake was LapDistPct: after unwrapping it rises with distance and never jumps back near the line.
    b = g["Brake"].to_numpy()
    assert np.all(np.diff(b[10:-10]) >= -1e-9)
    # Nearest for gears and flags: only whole values, no 3.5.
    assert set(np.unique(g["Gear"])) == {3, 4}
    assert g["ABSActive"].dtype == bool


def test_unwrap_puts_pre_line_samples_negative():
    raw = np.array([998.0, 999.5, 0.5, 2.0, 500.0, 999.0, 0.4])
    u = ds.unwrap_distance(raw, L)
    assert u[0] < 0 and u[1] < 0
    assert np.all(np.diff(u) > 0)
    assert u[-1] > L


def test_distance_only_reference_scales_to_track_length():
    n = 900
    raw = np.linspace(0, 5600.0, n)      # rig reports a 5600 m lap; official length is 5687.3 m
    ref = pd.DataFrame({"LapDist": raw, "Speed": np.full(n, 50.0)})
    dist, source, conf = ds.lap_distance_m(ref, 5687.3)
    assert source == "distance" and conf == "high"
    assert abs(dist.max() - 5687.3) < 1e-6
    g, info = ds.resample_to_grid(ref, 5687.3)
    assert info["track_length_m"] == 5687.3
    assert g["dist_m"].iloc[-1] == 5687.0


def test_gps_only_reference_is_low_confidence():
    d = fake_lap().drop(columns=["LapDistPct"])
    dist, source, conf = ds.lap_distance_m(d, 4800.0)
    assert source == "gps" and conf == "low"
    assert abs(dist[-1] - 4800.0) < 1e-6


def test_loss_integral_constant_speed():
    grid = np.arange(0, 1001, 1.0)
    own = np.full(len(grid), 49.0)
    ref = np.full(len(grid), 50.0)
    loss = ds.phase_loss_s(grid, own, ref, 0, 1000)
    assert abs(loss - (1000 / 49 - 1000 / 50)) < 0.001


def test_loss_and_time_floor_speed_at_5():
    grid = np.arange(0, 10, 1.0)
    assert ds.phase_loss_s(grid, np.zeros(10), np.full(10, 5.0), 0, 10) == 0
    t = ds.time_on_grid(np.full(11, 1.0))
    assert abs(t[-1] - 10 / 5.0) < 1e-12


def test_align_uses_official_length_and_none_keeps_gps():
    me, ref = fake_lap(slow_window=(0.45, 0.55)), fake_lap()
    old = al.align(me, ref, 4000)
    gps = (al.track_length_m(me) + al.track_length_m(ref)) / 2
    assert old["track_length_m"] == gps
    assert np.allclose(old["dist_m"], old["pct"] * gps)
    new = al.align(me, ref, 4000, track_length_m=5687.3)
    assert new["track_length_m"] == 5687.3
    assert np.allclose(new["dist_m"], new["pct"] * 5687.3)
    assert np.allclose(new["delta"], old["delta"])


def test_nan_gps_does_not_leak_into_distance():
    me, ref = fake_lap(), fake_lap()
    me.loc[100:200, ["Lat", "Lon"]] = np.nan
    ref.loc[:, ["Lat", "Lon"]] = np.nan
    a = al.align(me, ref, 4000, track_length_m=5000.0)
    assert np.isfinite(a["dist_m"]).all()
    assert a["track_length_m"] == 5000.0
    # A missing or zero official length falls back to the GPS path, as before.
    assert al.lap_length_m(fake_lap(), fake_lap(), 0) == al.lap_length_m(fake_lap(), fake_lap(), None)
