"""W8: the lap boundary time must stay inside the two samples around the wrap, also on pit road."""
import numpy as np

from aar_lib import ibt_import


def test_normal_wrap_interpolates_between_samples():
    st = np.array([10.0, 10.1])
    pct = np.array([0.999, 0.001])               # crossed the line half way between the samples
    assert abs(ibt_import._wrap_time(st, pct, 1) - 10.05) < 1e-9


def test_pit_road_wrap_with_negative_pct_is_not_extrapolated():
    # Real Daytona in-lap: pct goes 0.99927 -> -0.00065, which used to give a fraction of about 9
    st = np.array([1538.4667, 1538.4833])
    pct = np.array([0.99927, -0.00065])
    t = ibt_import._wrap_time(st, pct, 1)
    assert st[0] <= t <= st[1]
