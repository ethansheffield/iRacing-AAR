"""Clean laps, braking zones and loss per phase (task 4). Synthetic 1 m grids only, no real telemetry."""
import json

import numpy as np
import pandas as pd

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
    assert bk.zone_label("S3Z2", brake_on_m=1580.4) == "S3 zone 2 (1580 m)"
    assert bk.zone_label("S3Z2") == "S3 zone 2"
    assert bk.zone_label("S3Z2", user_name="Bus Stop", brake_on_m=1580) == "Bus Stop"
    assert bk.zone_label("Z3000") == "Braking on a straight at 3000 m"
    anchors = [{"zone_id": "S1Z1", "user_name": None}, {"zone_id": "S2Z1", "user_name": "Hairpin"}]
    zones = {"a": [{"zone_id": "S1Z1", "brake_on_m": 100.0}], "b": [{"zone_id": "S1Z1", "brake_on_m": 110.0}]}
    labels = bk.session_labels(anchors, zones, [{"zone_id": "S2Z1", "brake_on_m": 400.0}])
    assert labels == {"S1Z1": "S1 zone 1 (105 m)", "S2Z1": "Hairpin"}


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
