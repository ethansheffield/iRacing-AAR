"""Clean laps, braking zones and loss per phase (task 4). Synthetic 1 m grids only, no real telemetry."""
import json

import numpy as np
import pandas as pd
import pytest

from aar_lib import braking as bk
from aar_lib import db

L = 5000.0


def _grid(brake_spans, v_min_at=None, v_top=50.0, v_min=20.0, half_width=200.0):
    """A 1 m grid lap at v_top m/s with a V-shaped speed dip to v_min at each v_min_at metre and Brake 0.8 over
    each (start, end) span. t_s comes from the speed, as a real lap's sample times would."""
    d = np.arange(int(L) + 1, dtype=float)
    v = np.full_like(d, v_top)
    for c in v_min_at or []:
        dip = v_top - (v_top - v_min) * np.clip(1 - np.abs(d - c) / half_width, 0, 1)
        v = np.minimum(v, dip)
    b = np.zeros_like(d)
    for a, e in brake_spans:
        b[(d >= a) & (d < e)] = 0.8
    t = np.concatenate([[0.0], np.cumsum(1.0 / v[:-1])])
    return pd.DataFrame({"dist_m": d, "Speed": v, "Brake": b, "t_s": t})


# ---------------------------------------------------------------- zones

def test_two_applications_15m_apart_merge():
    g = _grid([(1000, 1060), (1075, 1150)])
    z = bk.find_brake_zones(g["dist_m"].to_numpy(), g["Brake"].to_numpy(), g["t_s"].to_numpy())
    assert z == [(1000.0, 1150.0)]
    g = _grid([(1000, 1060), (1090, 1150)])                  # 30 m apart: two zones
    z = bk.find_brake_zones(g["dist_m"].to_numpy(), g["Brake"].to_numpy(), g["t_s"].to_numpy())
    assert z == [(1000.0, 1060.0), (1090.0, 1150.0)]


def test_short_blip_is_not_a_zone_and_short_dip_stays_inside():
    g = _grid([(500, 505), (1000, 1100), (1102, 1200)])      # 5 m blip at 50 m/s = 0.1 s; 2 m dip = 0.04 s
    z = bk.find_brake_zones(g["dist_m"].to_numpy(), g["Brake"].to_numpy(), g["t_s"].to_numpy())
    assert z == [(1000.0, 1200.0)]


def test_zone_maps_to_next_anchor_id():
    g = _grid([(1050, 1250)], v_min_at=[1300, 3000])
    zones = bk.lap_zones(g, [("S1Z1", 1300.0), ("S2Z1", 3000.0)])
    assert len(zones) == 1
    z = zones[0]
    assert z["zone_id"] == "S1Z1" and z["anchor_m"] == 1300.0 and z["tip_eligible"]
    assert abs(z["min_speed_m"] - 1300) <= 1
    assert abs(z["min_speed_kph"] - 72.0) < 0.5
    assert z["entry_m"] == z["min_speed_m"] - 1250


def test_straight_line_lift_gets_z_id_and_no_tip():
    g = _grid([(3004, 3030)], v_min_at=[1300])
    zones = bk.lap_zones(g, [("S1Z1", 1300.0)])
    assert len(zones) == 1
    z = zones[0]
    assert z["zone_id"] == "Z3000" and z["anchor_m"] is None and not z["tip_eligible"]


def test_corner_more_than_400m_away_is_not_assigned():
    g = _grid([(800, 850)], v_min_at=[1300])
    zones = bk.lap_zones(g, [("S1Z1", 1300.0)])
    assert zones[0]["zone_id"] == "Z800" and not zones[0]["tip_eligible"]


def test_still_braking_at_min_speed_gives_zero_entry():
    g = _grid([(1050, 1350)], v_min_at=[1300])
    z = bk.lap_zones(g, [("S1Z1", 1300.0)])[0]
    assert z["entry_m"] == 0
    d = g["dist_m"].to_numpy()
    bk.zone_losses(d, d / 45.0, d / 50.0, [z])
    assert z["loss_entry_s"] == 0.0 and z["loss_brake_s"] > 0


# ---------------------------------------------------------------- zone ids and labels

def _map(tmp_path, entries, slug="some-track"):
    (tmp_path / f"{slug}.json").write_text(json.dumps(entries))
    return tmp_path / f"{slug}.json"


SECTORS = [0.0, 0.3, 0.6]


def test_zone_ids_come_from_sector_and_order_and_are_written_once(tmp_path):
    p = _map(tmp_path, [{"lap_pct": 0.5, "name": "C3"}, {"lap_pct": 0.1, "name": "C1"},
                        {"lap_pct": 0.35, "name": "C2"}, {"lap_pct": 0.9, "name": "C4"}])
    a = bk.zone_anchors(tmp_path, "some-track", 1000.0, SECTORS)
    assert [(x["zone_id"], x["pos_m"]) for x in a] == [("S1Z1", 100.0), ("S2Z1", 350.0), ("S2Z2", 500.0),
                                                       ("S3Z1", 900.0)]
    saved = json.loads(p.read_text())
    assert {s["name"]: s["zone_id"] for s in saved} == {"C1": "S1Z1", "C2": "S2Z1", "C3": "S2Z2", "C4": "S3Z1"}
    # later runs never renumber, even with different split points
    assert [x["zone_id"] for x in bk.zone_anchors(tmp_path, "some-track", 1000.0, [0.0, 0.5])] == \
        ["S1Z1", "S2Z1", "S2Z2", "S3Z1"]


def test_new_anchor_takes_next_free_number_in_its_sector(tmp_path):
    p = _map(tmp_path, [{"lap_pct": 0.35, "name": "C1", "zone_id": "S2Z1"},
                        {"lap_pct": 0.5, "name": "C2", "zone_id": "S2Z2"},
                        {"lap_pct": 0.32, "name": "C3"}])            # appended by corners.py later, before C1
    a = {x["lap_pct"]: x["zone_id"] for x in bk.zone_anchors(tmp_path, "some-track", 1000.0, SECTORS)}
    assert a == {0.35: "S2Z1", 0.5: "S2Z2", 0.32: "S2Z3"}             # existing ids untouched
    assert "zone_id" in json.loads(p.read_text())[2]


def test_relabel_keeps_the_zone_id(tmp_path):
    p = _map(tmp_path, [{"lap_pct": 0.1, "name": "C1"}])
    first = bk.zone_anchors(tmp_path, "some-track", 1000.0, SECTORS)[0]
    assert first["user_name"] is None
    saved = json.loads(p.read_text())
    saved[0]["name"] = "Turn 1"                                       # the driver (or official numbers) renames it
    p.write_text(json.dumps(saved))
    again = bk.zone_anchors(tmp_path, "some-track", 1000.0, SECTORS)[0]
    assert again["zone_id"] == first["zone_id"] == "S1Z1" and again["user_name"] == "Turn 1"


def test_anchors_without_split_points_get_no_id(tmp_path):
    _map(tmp_path, [{"lap_pct": 0.1, "name": "C1"}])
    assert bk.zone_anchors(tmp_path, "some-track", 1000.0, None) == []
    assert bk.zone_anchors(tmp_path, "no-map", 1000.0, SECTORS) == []


def test_zone_labels():
    assert bk.zone_label("S5Z1", corner_m=3895.8, brake_on_m=3670.0) == "S5 zone 1 (corner at 3896 m)"
    assert bk.zone_label("S3Z2", brake_on_m=1580.4) == "S3 zone 2"         # a brake point never goes in the label
    assert bk.zone_label("S3Z2", user_name="Bus Stop", corner_m=1700) == "Bus Stop"
    assert bk.zone_label("Z3000") == "Braking on a straight at 3000 m"
    anchors = [{"zone_id": "S1Z1", "user_name": None, "pos_m": 300.0},
               {"zone_id": "S2Z1", "user_name": "Hairpin", "pos_m": 600.0}]
    zones = {"a": [{"zone_id": "S1Z1", "brake_on_m": 100.0}, {"zone_id": "Z2000", "brake_on_m": 2004.0}],
             "b": [{"zone_id": "S1Z1", "brake_on_m": 110.0}]}
    labels = bk.session_labels(anchors, zones, [{"zone_id": "S2Z1", "brake_on_m": 400.0}])
    assert labels == {"S1Z1": "S1 zone 1 (corner at 300 m)", "S2Z1": "Hairpin",
                      "Z2000": "Braking on a straight at 2004 m"}


def test_zone_labels_never_change_with_where_you_brake():
    anchors = [{"zone_id": "S5Z1", "user_name": None, "pos_m": 0.685 * 5687.3}]
    early = bk.session_labels(anchors, {"a": [{"zone_id": "S5Z1", "brake_on_m": 3661.0}]})
    late = bk.session_labels(anchors, {"a": [{"zone_id": "S5Z1", "brake_on_m": 3670.0}]})
    assert early == late == {"S5Z1": "S5 zone 1 (corner at 3896 m)"}


# ---------------------------------------------------------------- loss and reconciliation

def test_loss_per_phase_from_the_sample_clock():
    d = np.arange(1001, dtype=float)
    clock_own, clock_ref = d / 49.0, d / 50.0
    z = {"brake_on_m": 200.0, "brake_off_m": 300.0, "min_speed_m": 350.0}
    bk.zone_losses(d, clock_own, clock_ref, [z])
    step = 1 / 49 - 1 / 50
    assert abs(z["loss_brake_s"] - 100 * step) < 1e-9
    assert abs(z["loss_entry_s"] - 50 * step) < 1e-9


def test_phase_times_add_up_to_the_real_lap_gap():
    # samples at 60 Hz whose 1/v integral does NOT match the lap time (path longer than the official length)
    d = np.arange(1001, dtype=float)
    v_own = 40 + 10 * np.sin(d / 80)
    t_own = np.concatenate([[0.0], np.cumsum(1.0 / v_own[:-1])]) * 1.03 + 0.01     # offset: first sample inside the line
    t_ref = np.concatenate([[0.0], np.cumsum(1.0 / np.full_like(d, 45.0)[:-1])]) * 1.02
    own_time, ref_time = 26.0, 23.0
    c_own, c_ref = bk.ds.lap_clock(t_own, own_time), bk.ds.lap_clock(t_ref, ref_time)
    zones = bk.zone_losses(d, c_own, c_ref, [{"brake_on_m": 100.0, "brake_off_m": 250.0, "min_speed_m": 300.0},
                                             {"brake_on_m": 600.0, "brake_off_m": 700.0, "min_speed_m": 690.0}])
    res = bk.reconcile(d, c_own, c_ref, zones, own_time - ref_time, log=lambda *_: None)
    assert res["ok"] and abs(res["diff_s"]) < 1e-9
    assert abs(res["zones_s"] + res["rest_s"] - (own_time - ref_time)) < 1e-9


def test_reconciliation_warns_but_never_raises():
    d = np.arange(1001, dtype=float)
    c_own, c_ref = d / 49.0, d / 50.0
    z = bk.zone_losses(d, c_own, c_ref, [{"brake_on_m": 200.0, "brake_off_m": 300.0, "min_speed_m": 350.0}])
    total = 1000 * (1 / 49 - 1 / 50)
    logged = []
    res = bk.reconcile(d, c_own, c_ref, z, total, log=logged.append)
    assert res["ok"] and not logged
    assert abs(res["zones_s"] + res["rest_s"] - total) < 1e-9
    res = bk.reconcile(d, c_own, c_ref, z, total + 0.5, label="lap X", log=logged.append)
    assert not res["ok"] and abs(res["diff_s"] + 0.5) < 1e-9
    assert len(logged) == 1 and "lap X" in logged[0]


# ---------------------------------------------------------------- clean laps

def _lap(n, t, **kw):
    d = {"key": f"S1R1L{n}", "run": 1, "lap": n, "lap_time_s": t, "pit_in": False, "pit_out": False,
         "clean": True, "sectors": [t / 3] * 3, "surface": np.full(100, 3), "wetness": 1}
    d.update(kw)
    return d


def test_clean_lap_filter_rejects_with_reasons():
    laps = [_lap(1, 115.0, pit_out=True),
            _lap(2, 110.0),                                   # warm-up: before the run settled
            _lap(3, 100.5),
            _lap(4, 100.3, surface=np.r_[np.full(50, 3), [0], np.full(49, 3)]),
            _lap(5, 100.6, surface=np.r_[np.full(90, 3), np.full(10, 2)]),
            _lap(6, 120.0),                                   # settled but over 107% of the settled median
            _lap(7, 100.2),
            _lap(8, 100.4, clean=False, surface=None),       # no surface channel: summary flag decides
            _lap(9, 100.1, wetness=3),
            _lap(10, 100.4),
            _lap(11, 101.0, pit_in=True)]
    res = bk.clean_laps(laps, ref_wetness=1)
    assert [l["lap"] for l in res["clean"]] == [3, 7, 10]
    why = {r["lap"]: r["reason"] for r in res["rejected"]}
    assert why[1] == "pit out lap" and why[11] == "pit in lap"
    assert why[2] == "warm-up lap"
    assert why[4] == "off track" and why[5] == "on pit road"
    assert why[6].startswith("slower than 107%")
    assert why[8] == "incident or off track"
    assert why[9].startswith("track wetness")
    assert res["laps_needed"] == 0
    # no reference wetness (Garage 61 lap): the wetness check is skipped
    assert 9 in [l["lap"] for l in bk.clean_laps(laps, ref_wetness=None)["clean"]]


def test_fewer_than_three_clean_laps_says_how_many_more():
    res = bk.clean_laps([_lap(1, 100.0), _lap(2, 100.2)])
    assert len(res["clean"]) == 2 and res["laps_needed"] == 1


# ---------------------------------------------------------------- storage and the entry point

def test_brake_zones_table_round_trip():
    con = db.connect(":memory:")
    row = {"lap_key": "S7R1L3", "ref_lap_id": "REF", "zone_id": "S1Z1", "session_id": 7, "run": 1, "lap_no": 3,
           "anchor_m": 230.0, "tip_eligible": 1, "brake_on_m": 100.0, "brake_off_m": 200.0,
           "min_speed_m": 230.0, "min_speed_kph": 90.0, "loss_brake_s": 0.1, "loss_entry_s": 0.05}
    ref = row | {"lap_key": "REF", "session_id": None, "run": None, "lap_no": None, "is_ref": 1,
                 "loss_brake_s": None, "loss_entry_s": None}
    db.replace_brake_zones(con, 7, "REF", [row, ref, row | {"zone_id": "Z3000", "tip_eligible": 0}])
    assert len(db.brake_zones(con, session_id=7)) == 2
    assert db.brake_zones(con, lap_key="REF")[0]["is_ref"] == 1
    assert db.brake_zones(con, session_id=7)[0]["rise_s"] is None          # task 5 columns exist, empty
    db.replace_brake_zones(con, 7, "REF", [row, ref])                       # rerun replaces, never duplicates
    assert len(db.brake_zones(con, ref_lap_id="REF")) == 2


def test_old_brake_zones_table_keyed_on_corner_name_is_rebuilt(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE brake_zones (lap_key TEXT, ref_lap_id TEXT, zone_id TEXT, corner_name TEXT)")
    old.execute("INSERT INTO brake_zones VALUES ('S1R1L1', 'REF', 'C1', 'C1')")
    old.commit()
    old.close()
    con = db.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(brake_zones)")}
    assert "anchor_m" in cols and "corner_name" not in cols
    assert db.brake_zones(con) == []


def test_session_zones_never_raises(tmp_path):
    logged = []
    out = bk.session_zones(None, {"id": 1}, None, tracks_dir=tmp_path, track_length_m=5000.0, log=logged.append)
    assert out["skip_reason"] == "no reference lap"
    ref = tmp_path / "ref.csv"
    ref.write_text("Speed,LapDistPct,Brake\n50,0.1,0\n")
    s = {"id": 1, "export_file": "iRacing - Practice - Export - 2026-12-10-00-00-49 - abc.csv", "track": "X"}
    out = bk.session_zones(object(), s, {"lap_id": "R", "source_file": str(ref), "lap_time_s": 100.0},
                           tracks_dir=tmp_path, track_length_m=5000.0, log=logged.append)
    assert out["skip_reason"].startswith("braking zones failed")
    assert logged
    out = bk.session_zones(None, s, {"lap_id": "R", "source_file": str(ref)}, tracks_dir=tmp_path,
                           track_length_m=None, log=logged.append)
    assert out["skip_reason"].startswith("no official track length")


# ---------------------------------------------------------------- braking metrics 1 to 9 (task 5)

def _raw_lap(brake_fn, *, steer_fn=None, extra=None, rate=60):
    """Raw 60 Hz samples of a lap at 50 m/s with a V dip to 20 m/s at 1250 m (half width 200 m). brake_fn and
    steer_fn take the samples' metres; extra maps a column name to fn(metres, speed)."""
    d = np.arange(int(L) + 1, dtype=float)
    v = np.minimum(50.0, 50.0 - 30.0 * np.clip(1 - np.abs(d - 1250) / 200, 0, 1))
    t = np.concatenate([[0.0], np.cumsum(1.0 / v[:-1])])
    dr = np.interp(np.arange(0, t[-1], 1.0 / rate), t, d)
    vr = np.interp(dr, d, v)
    b = brake_fn(dr)
    raw = pd.DataFrame({"LapDistPct": dr / L, "Speed": vr, "Brake": b, "LongAccel": np.where(b > 0.05, -10.0, 0.0),
                        "SteeringWheelAngle": steer_fn(dr) if steer_fn else np.zeros_like(dr),
                        "YawRate": np.zeros_like(dr)})
    for k, fn in (extra or {}).items():
        raw[k] = fn(dr, vr)
    return raw


def _measure(raw, *, abs_car=False):
    g = bk.grid_lap(raw, L, 60, bk.GRID_CHANNELS)
    zones = bk.lap_zones(g, [("S1Z1", 1250.0)])
    return bk.lap_metrics(g, raw, bk.raw_dist_m(raw, L), 60, zones, have=set(raw.columns), abs_car=abs_car)[0]


def _hold(x):
    return np.where((x >= 1000) & (x < 1150), 0.8, 0.0)


def _ramp(x):                                         # 0.8 from 1000 m, released linearly to 0 over 1150..1180 m
    return np.where(x >= 1000, 0.8 * np.clip((1180 - x) / 30, 0, 1), 0.0)


def _steer(x):                                        # turns in from 1140 m, full lock 0.3 rad from 1200 m
    return 0.3 * np.clip((x - 1140) / 60, 0, 1)


def _z(**kw):
    """One lap's zone with metric values, as lap_metrics and zone_losses leave it."""
    z = {"zone_id": "S1Z1", "tip_eligible": True, "brake_on_m": 1000.0, "brake_off_m": 1150.0, "min_speed_m": 1250.0,
         "min_speed_kph": 80.0, "loss_brake_s": 0.1, "loss_entry_s": 0.05, "rise_s": 0.3, "peak": 0.8,
         "peak_unit": "brake", "plateau_m": 100.0, "release_m": 30.0, "cliff": 0, "turn_in_m": 1140.0,
         "overlap_m": 30.0, "brake_off_to_min_m": 100.0, "abs_share": None, "abs_cut_mean": None, "decel_mean": 10.0,
         "decel_bands": {"100": {"decel": 10.0, "m": 50.0}}, "decel_source": "LongAccel", "lockup_flag": 0,
         "lockup_method": "wheel_speed", "skips": {}}
    z.update(kw)
    return z


def _ref(**kw):
    return _z(loss_brake_s=None, loss_entry_s=None, **kw)


def _laps(n=5, **kw):
    return {f"S1R1L{i}": _z(**kw) for i in range(n)}


def test_brake_point_delta_sign_and_size():
    own = {f"S1R1L{i}": _z(brake_on_m=990.0 + (i % 2)) for i in range(5)}      # 10 m earlier than the reference
    bp = bk.zone_summary("S1Z1", own, _ref(brake_on_m=1000.0))["brake_point"]
    assert bp["delta"] == -10.0 and bp["own_median"] == 990.0
    assert bp["repeat_share"] == 1.0 and bp["holds"]
    later = bk.zone_summary("S1Z1", _laps(brake_on_m=1012.0), _ref(brake_on_m=1000.0))["brake_point"]
    assert later["delta"] == 12.0 and later["holds"]
    assert not bk.zone_summary("S1Z1", _laps(brake_on_m=1003.0), _ref())["brake_point"]["holds"]   # under 5 m
    wide = {f"S1R1L{i}": _z(brake_on_m=b) for i, b in enumerate([950.0, 1030.0, 990.0, 960.0, 1040.0])}
    assert not bk.zone_summary("S1Z1", wide, _ref())["brake_point"]["holds"]    # delta inside own SD


def test_rise_time_on_a_ramp_of_known_slope():
    k = np.arange(300)
    brake = np.clip((k - 60) / 30, 0, 1) * 0.8                    # 0 to 0.8 in 0.5 s at 60 Hz, then held
    i_on = int(np.flatnonzero(brake > bk.BRAKE_ON)[0])
    assert abs(bk.rise_time_s(brake, i_on, 250, 60) - 0.4) < 1e-9    # 10% to 90% of the peak = 0.4 s
    assert abs(bk.rise_time_s(brake, i_on, 250, 120) - 0.2) < 1e-9   # same samples read at 120 Hz
    r = bk.zone_summary("S1Z1", _laps(rise_s=0.45), _ref(rise_s=0.3))["rise_time"]
    assert abs(r["delta"] - 0.15) < 1e-9 and r["holds"] and r["repeat_share"] == 1.0
    assert not bk.zone_summary("S1Z1", _laps(rise_s=0.35), _ref(rise_s=0.3))["rise_time"]["holds"]


def test_underbraking_flag():
    p = bk.zone_summary("S1Z1", _laps(peak=0.6, decel_mean=9.0), _ref(peak=0.8, decel_mean=10.0))["peak"]
    assert p["underbraking"]["holds"] and p["underbraking"]["repeat_share"] == 1.0
    assert not p["overbraking"]["holds"]
    p = bk.zone_summary("S1Z1", _laps(peak=0.6, decel_mean=9.8), _ref(peak=0.8, decel_mean=10.0))["peak"]
    assert not p["underbraking"]["holds"]                                  # decel only 0.2 m/s^2 lower
    p = bk.zone_summary("S1Z1", _laps(peak=0.95, min_speed_kph=70.0), _ref(peak=0.8))["peak"]
    assert p["overbraking"]["holds"]                                       # coach.py rule on the new data
    p = bk.zone_summary("S1Z1", _laps(peak=0.6, decel_mean=9.0), _ref(peak=0.8, decel_mean=10.0),
                        peak_comparable=False)["peak"]
    assert p["ref"] is None and not p["underbraking"]["holds"] and bk.PEAK_RIG_REASON in p["skip"]


def test_abs_share_and_its_condition_and_non_abs_car_skip():
    abs_on = lambda x, v: (_hold(x) > 0.05).astype(int)
    z = _measure(_raw_lap(_hold, extra={"BrakeABSactive": abs_on, "dcABS": lambda x, v: np.full_like(x, 3.0)}),
                 abs_car=True)
    assert z["abs_share"] > 0.95 and z["abs_cut_mean"] is None and z["skips"]["abs_cut"] == bk.ABS_CUT_REASON
    a = bk.zone_summary("S1Z1", _laps(abs_share=0.6), _ref(abs_share=0.2))["abs"]
    assert a["holds"] and a["repeat_share"] == 1.0 and a["cut_skip"] == bk.ABS_CUT_REASON
    better = {"100": {"decel": 12.0, "m": 50.0}}                         # own decel better than the reference
    assert not bk.zone_summary("S1Z1", _laps(abs_share=0.6, decel_bands=better), _ref())["abs"]["holds"]
    assert not bk.zone_summary("S1Z1", _laps(abs_share=0.3), _ref())["abs"]["holds"]
    raw = _raw_lap(_hold)                                                  # no dcABS, ABS never on
    assert not bk.is_abs_car(set(raw.columns), None)
    z = _measure(raw, abs_car=False)
    assert z["abs_share"] is None and z["skips"]["abs"] == bk.NO_ABS_REASON
    s = bk.zone_summary("S1Z1", {"S1R1L1": z}, _ref())["abs"]
    assert not s["holds"] and any(bk.NO_ABS_REASON in r for r in s["skip"])


def test_cliff_versus_a_30m_ramp_release():
    step = _measure(_raw_lap(_hold, steer_fn=_steer))
    ramp = _measure(_raw_lap(_ramp, steer_fn=_steer))
    assert abs(step["turn_in_m"] - 1152) <= 1
    assert step["cliff"] == 1 and ramp["cliff"] == 0
    assert step["release_m"] <= 2 and 24 <= ramp["release_m"] <= 28
    own = {f"S1R1L{i}": _z(cliff=1) for i in range(5)}
    assert bk.zone_summary("S1Z1", own, _ref())["release"]["holds"]
    assert bk.zone_summary("S1Z1", _laps(release_m=10.0), _ref(release_m=30.0))["release"]["holds"]
    assert not bk.zone_summary("S1Z1", _laps(), _ref())["release"]["holds"]


def test_trail_overlap_and_brake_off_point():
    z = _measure(_raw_lap(_ramp, steer_fn=_steer))
    assert z["brake_off_m"] == 1179.0
    assert 30 <= z["overlap_m"] <= 34                      # Brake over 0.05 while steering over 10% of its peak
    assert z["brake_off_to_min_m"] == 1250.0 - 1179.0
    t = bk.zone_summary("S1Z1", _laps(overlap_m=10.0, loss_entry_s=0.1), _ref(overlap_m=40.0))["trail"]
    assert t["holds"] and t["repeat_share"] == 1.0
    t = bk.zone_summary("S1Z1", _laps(brake_off_to_min_m=120.0), _ref(brake_off_to_min_m=100.0))["trail"]
    assert t["brake_off_to_min"]["delta"] == 20.0 and t["holds"]           # released 20 m earlier
    assert not bk.zone_summary("S1Z1", _laps(), _ref())["trail"]["holds"]


def test_brake_point_scatter_needs_five_laps():
    ons = [980.0, 1000.0, 1020.0, 990.0, 1010.0, 1000.0]
    own = {f"S1R1L{i}": _z(brake_on_m=b) for i, b in enumerate(ons)}
    s = bk.zone_summary("S1Z1", own, _ref())["scatter"]
    assert abs(s["own_sd"] - float(np.std(ons, ddof=1))) < 1e-9 and s["own_sd"] > 8 and s["holds"]
    four = dict(list(own.items())[:4])
    s = bk.zone_summary("S1Z1", four, _ref())["scatter"]
    assert not s["holds"] and s["skip"] == ["needs 5 clean laps, has 4"]
    assert not bk.zone_summary("S1Z1", _laps(6), _ref())["scatter"]["holds"]       # SD 0


def _wheels(lock_from=None):
    def lf(x, v):
        out = v.copy()
        if lock_from is not None:
            m = (x >= lock_from) & (x < lock_from + 15)                            # 15 m at 50 m/s = 0.3 s
            out[m] = v[m] * 0.7
        return out
    same = lambda x, v: v.copy()
    return {"LFspeed": lf, "RFspeed": same, "LRspeed": same, "RRspeed": same}


def test_lockup_from_wheel_speeds_fires_on_a_locked_front_only():
    z = _measure(_raw_lap(_hold, extra=_wheels(lock_from=1050)))
    assert z["lockup_flag"] == 1 and z["lockup_method"] == "wheel_speed"
    z = _measure(_raw_lap(_hold, extra=_wheels()))
    assert z["lockup_flag"] == 0 and z["lockup_method"] == "wheel_speed"
    own = {f"S1R1L{i}": _z(lockup_flag=int(i < 2)) for i in range(5)}
    lk = bk.zone_summary("S1Z1", own, _ref())["lockup"]
    assert lk["laps_flagged"] == 2 and lk["holds"] and lk["methods"] == ["wheel_speed"]
    own["S1R1L1"]["lockup_flag"] = 0
    assert not bk.zone_summary("S1Z1", own, _ref())["lockup"]["holds"]


def test_lockup_proxy_only_without_wheel_speeds_and_without_abs():
    z = _measure(_raw_lap(_hold), abs_car=False)                           # no wheel speeds, no ABS: proxy
    assert z["lockup_method"] == "proxy" and z["lockup_flag"] == 0
    z = _measure(_raw_lap(_hold, extra={"dcABS": lambda x, v: np.full_like(x, 3.0)}), abs_car=True)
    assert z["lockup_flag"] is None and z["lockup_method"] is None
    assert z["skips"]["lockup"] == bk.ABS_NO_WHEELS_REASON
    z = _measure(_raw_lap(_hold, extra=_wheels()), abs_car=False)           # wheel speeds win over the proxy
    assert z["lockup_method"] == "wheel_speed"
    # the proxy itself: Brake held, decel falls 20% in 0.03 s and abs(YawRate) jumps 0.3 rad/s
    n = 200
    brake = np.where((np.arange(n) >= 20) & (np.arange(n) < 180), 0.8, 0.0)
    acc = np.where(np.arange(n) < 100, -10.0, -8.0)
    yaw = np.where(np.arange(n) < 102, 0.0, 0.3)
    assert bk.proxy_lockup(brake, acc, yaw, 20, 179, 60)
    assert not bk.proxy_lockup(brake, acc, np.zeros(n), 20, 179, 60)
    assert not bk.proxy_lockup(brake, np.full(n, -10.0), yaw, 20, 179, 60)


def _old_wheel_flags(own_df, corners):
    """coach.wheel_flags as it was before the lock-up detection was factored out (regression reference)."""
    from aar_lib import coach
    v = own_df["Speed"].to_numpy()
    fast = v > 15
    front = np.minimum(own_df["LFspeed"].to_numpy(), own_df["RFspeed"].to_numpy())
    rear = np.maximum(own_df["LRspeed"].to_numpy(), own_df["RRspeed"].to_numpy())
    lock = fast & (own_df["Brake"].to_numpy() > coach.LOCKUP_BRAKE) & (front < v * coach.LOCKUP_RATIO)
    spin = fast & (own_df["Throttle"].to_numpy() > coach.WHEELSPIN_THROTTLE) & (rear > v * coach.WHEELSPIN_RATIO)
    pct = own_df["LapDistPct"].to_numpy()

    def corner_at(p):
        best = min(corners, key=lambda c: abs(c["lap_pct"] - p), default=None)
        return best["name"] if best and abs(best["lap_pct"] - p) < 0.05 else None

    out = []
    for kind, mask, verb in (("lockup", lock, "Front lockup"), ("wheelspin", spin, "Rear wheelspin")):
        for s in coach._events(mask, coach.MIN_EVENT_SAMPLES):
            name = corner_at(pct[s])
            e = {"lap_pct": round(float(pct[s]) * 100), "corner": name}
            out.append((kind, name, 0.1, e, f"{verb} at {e['lap_pct']}% of the lap{' (' + name + ')' if name else ''}."))
    return out


def test_coach_wheel_flags_output_unchanged():
    from aar_lib import coach
    n = 600
    i = np.arange(n)
    v = np.full(n, 40.0)
    brake = np.where(((i >= 100) & (i < 130)) | ((i >= 200) & (i < 204)) | ((i >= 400) & (i < 420)), 0.6, 0.0)
    lf = np.where(((i >= 100) & (i < 120)) | ((i >= 200) & (i < 204)) | ((i >= 400) & (i < 410)), 25.0, v)
    rr = np.where((i >= 300) & (i < 320), 46.0, v)
    df = pd.DataFrame({"Speed": v, "Brake": brake, "Throttle": np.where((i >= 300) & (i < 320), 0.8, 0.0),
                       "LFspeed": lf, "RFspeed": v, "LRspeed": v, "RRspeed": rr, "LapDistPct": i / n})
    corners = [{"name": "C1", "lap_pct": 0.18}, {"name": "C2", "lap_pct": 0.68}]
    got = [(f.id, f.corner, f.severity_s, f.evidence, f.text) for f in coach.wheel_flags(df, corners)]
    assert got == _old_wheel_flags(df, corners)
    assert [g[0] for g in got] == ["lockup", "lockup", "wheelspin"]          # the 4-sample lock is too short
    assert coach.lockup_starts(v, lf, v, brake) == [100, 400]


def test_decel_band_comparison():
    own = {"100": {"decel": 9.0, "m": 20.0}, "120": {"decel": 9.0, "m": 20.0}, "140": {"decel": 20.0, "m": 2.0}}
    ref = {"100": {"decel": 10.0, "m": 20.0}, "120": {"decel": 10.0, "m": 30.0}, "140": {"decel": 10.0, "m": 20.0}}
    assert abs(bk.decel_ratio(own, ref) - 0.9) < 1e-9                       # the 2 m band does not count
    d = bk.zone_summary("S1Z1", _laps(decel_bands=own), _ref(decel_bands=ref))["decel"]
    assert d["holds"] and d["kind"] == "Evidence" and d["bands"]["100"]["less"] and d["bands"]["140"]["own"] is None
    assert not bk.zone_summary("S1Z1", _laps(), _ref())["decel"]["holds"]
    # derived LongAccel: v^2 = 50^2 - 2 * 8 * s gives a constant -8 m/s^2
    s = np.arange(100, dtype=float)
    a = bk.derived_long_accel(np.sqrt(50.0 ** 2 - 2 * 8.0 * s))
    assert np.allclose(a[5:-5], -8.0, atol=0.05)


def test_metric_with_a_missing_channel_is_skipped_with_a_reason():
    raw = _raw_lap(_ramp, steer_fn=_steer).drop(columns=["SteeringWheelAngle"])
    z = _measure(raw)
    assert z["overlap_m"] is None and z["cliff"] is None and z["turn_in_m"] is None
    assert z["skips"]["trail"] == "missing SteeringWheelAngle"
    assert z["skips"]["cliff"] == "missing SteeringWheelAngle"
    assert z["release_m"] is not None                                     # release distance needs only Brake
    t = bk.zone_summary("S1Z1", {"S1R1L1": z}, _ref())["trail"]
    assert "own: missing SteeringWheelAngle (1 of 1 laps)" in t["skip"] and not t["holds"]
    t = bk.zone_summary("S1Z1", _laps(), _ref(overlap_m=None, skips={"trail": "missing SteeringWheelAngle"}))["trail"]
    assert "ref: missing SteeringWheelAngle" in t["skip"]
    assert bk.NO_REF_ZONE_REASON in bk.zone_summary("S1Z1", _laps(), None)["brake_point"]["skip"]


def test_brake_zones_table_missing_a_metric_column_is_rebuilt(tmp_path):
    import sqlite3
    path = tmp_path / "task4.db"
    old = sqlite3.connect(path)
    old.execute("""CREATE TABLE brake_zones (lap_key TEXT NOT NULL, ref_lap_id TEXT NOT NULL, zone_id TEXT NOT NULL,
                   session_id INTEGER, brake_on_m REAL, rise_s REAL, lockup_flag INTEGER, updated_at TEXT,
                   PRIMARY KEY (lap_key, ref_lap_id, zone_id))""")
    old.execute("INSERT INTO brake_zones (lap_key, ref_lap_id, zone_id) VALUES ('S1R1L1', 'REF', 'S1Z1')")
    old.commit()
    old.close()
    con = db.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(brake_zones)")}
    assert {"peak_unit", "turn_in_m", "brake_off_to_min_m", "lockup_method", "decel_bands_json",
            "metric_skips_json"} <= cols
    assert db.brake_zones(con) == []


# ---------------------------------------------------------------- a zone over the start/finish line

def test_a_zone_over_the_start_finish_line_is_one_zone_with_its_stable_id():
    from aar_lib import distance as ds
    # braking from 4950 m over the line to 40 m, apex at 70 m (the speed dip wraps over the line too)
    g = _grid([(4950, 5001), (0, 40), (2800, 2950)], v_min_at=[70, 5070, 3000])
    zones = bk.lap_zones(g, [("S1Z1", 70.0), ("S2Z1", 3000.0)])
    assert [z["zone_id"] for z in zones] == ["S2Z1", "S1Z1"]
    z = zones[1]
    assert z["tip_eligible"] and z["brake_on_m"] == 4950.0 and z["brake_off_m"] == 5040.0
    assert abs(z["min_speed_m"] - 5070) <= 1 and z["entry_m"] == pytest.approx(z["min_speed_m"] - 5040)
    assert not any(x["brake_on_m"] < 100 for x in zones)               # the start-of-lap half is gone
    # time lost over the joined zone reads on into the start of the lap
    d = g["dist_m"].to_numpy()
    assert ds.phase_time_loss_s(d, d / 45.0, d / 50.0, 4950, 5040) == pytest.approx(90 / 45 - 90 / 50)
    bk.zone_losses(d, d / 45.0, d / 50.0, [z])
    assert z["loss_brake_s"] == pytest.approx(90 / 45 - 90 / 50)
    # metrics read the samples on both sides of the line
    raw = pd.DataFrame({"LapDistPct": d / L, "Speed": g["Speed"], "Brake": g["Brake"]})
    m = bk.lap_metrics(g, raw, d, 60, [z], have={"LapDistPct", "Speed", "Brake"}, abs_car=False)[0]
    assert m["peak"] == pytest.approx(0.8)
    assert m["skips"].get("peak") is None and "no samples inside this zone" not in m["skips"].values()
    assert m["release_m"] == pytest.approx(1.0)                        # last braking metre 5039, brake off 5040


def test_zones_near_the_line_with_a_gap_stay_apart():
    g = _grid([(4900, 4960), (30, 80)], v_min_at=[150, 4990])
    zones = bk.lap_zones(g, [("S1Z1", 150.0)])
    assert len(zones) == 2 and min(z["brake_on_m"] for z in zones) == 30.0
