import numpy as np
import pandas as pd

from aar_lib import coach, stability, techniques


def test_countersteer_event_detected_and_short_flick_ignored():
    n = 600
    d = pd.DataFrame({"SteeringWheelAngle": np.full(n, 0.2), "YawRate": np.full(n, 0.2),
                      "Speed": np.full(n, 40.0), "LapDistPct": np.linspace(0, 1, n)})
    d.loc[100:130, "YawRate"] = -0.6     # 31 samples, real moment
    d.loc[400:401, "YawRate"] = -0.6     # 2 samples, ignored
    ev = stability.countersteer_events(d)
    assert len(ev) == 1 and ev[0]["severity"] == "moment"
    stability.attach_corners(ev, [{"name": "C1", "lap_pct": 0.18}])
    assert ev[0]["corner"] == "C1"


def test_instability_flag_only_when_reference_calm():
    me = [{"corner": "C3", "severity": "moment", "lap_pct": 0.3, "peak_yaw": 0.5}]
    assert coach.stability_flags({"me": me, "ref": [{"corner": "C3"}]}) == []
    assert [f.id for f in coach.stability_flags({"me": me, "ref": []})] == ["instability"]


def test_step_targets_move_halfway_not_all_the_way():
    how = techniques.how_to("overbraking", {"me_peak_pct": 87, "ref_peak_pct": 68, "me_min_kph": 134, "ref_min_kph": 167})
    assert "75%" in how["targets"][0]       # halfway 77.5, rounded down to 5%
    assert "144 km/h" in how["targets"][1]        # capped at +10 km/h per session
    assert len(how["steps"]) >= 4


def test_every_flag_has_how_to():
    for fid in coach.PRIORITY + ["inconsistent_sector"]:
        assert fid in techniques.LIBRARY
