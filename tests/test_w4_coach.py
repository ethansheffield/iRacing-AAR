import numpy as np
import pandas as pd

from aar_lib import coach, db


def row(name="C1", **kw):
    r = {"name": name, "lap_pct": 0.5, "time_lost_s": 0.1, "me_min_kph": 100, "ref_min_kph": 100,
         "brake_diff_m": 0, "throttle_late_m": 0, "me_peak_brake": 0.6, "ref_peak_brake": 0.6,
         "me_coast_m": 10, "ref_coast_m": 10, "ref_off_track": False}
    r.update(kw)
    return r


def ids(rows):
    return {f.id for f in coach.corner_flags(rows, same_rig=True)}


def test_clean_corner_fires_nothing():
    assert ids([row()]) == set()


def test_overdriving_entry():
    assert "overdriving_entry" in ids([row(brake_diff_m=-8, me_min_kph=90, throttle_late_m=14, time_lost_s=0.4)])
    assert "overdriving_entry" not in ids([row(brake_diff_m=-8, me_min_kph=99, throttle_late_m=14)])


def test_overbraking():
    assert "overbraking" in ids([row(me_peak_brake=0.87, ref_peak_brake=0.68, me_min_kph=134, ref_min_kph=167)])


def test_coasting_and_late_throttle():
    got = ids([row(me_coast_m=94, ref_coast_m=34, throttle_late_m=33)])
    assert {"coasting", "late_throttle"} <= got


def test_ref_curb_use_needs_loss():
    assert "ref_curb_use" in ids([row(ref_off_track=True, time_lost_s=1.9)])
    assert "ref_curb_use" not in ids([row(ref_off_track=True, time_lost_s=0.1)])


def test_sector_flag():
    secs = [{"name": "Sector 1", "sigma": 0.49, "best": 15.3, "median": 15.5},
            {"name": "Sector 2", "sigma": 0.1, "best": 17.6, "median": 17.9}]
    f = coach.sector_flags(secs)
    assert len(f) == 1 and f[0].evidence["sector"] == "Sector 1"
    assert coach.sector_flags([{"name": "S", "sigma": 0.1, "best": 1, "median": 1}]) == []


def test_lockup_detection():
    n = 600
    d = pd.DataFrame({"Speed": np.full(n, 50.0), "Brake": np.zeros(n), "Throttle": np.ones(n),
                      "LapDistPct": np.linspace(0, 1, n), "LFspeed": 50.0, "RFspeed": 50.0,
                      "LRspeed": 50.0, "RRspeed": 50.0})
    d.loc[300:310, "Brake"] = 0.8
    d.loc[300:310, "Throttle"] = 0
    d.loc[300:310, "LFspeed"] = 30.0
    f = coach.wheel_flags(d, [{"name": "C2", "lap_pct": 0.5}])
    assert [x.id for x in f] == ["lockup"] and f[0].corner == "C2"


def test_number_validation():
    ev = {"me_peak_pct": 87, "ref_peak_pct": 68, "corner": "C5"}
    assert coach.numbers_ok("Peak brake 87% vs 68% at C5, ease off.", ev)
    assert not coach.numbers_ok("Peak brake 87% vs 60%, ease off.", ev)


def test_word_it_falls_back_without_ollama():
    item = {"text": "template", "evidence": {}}
    assert coach.word_it(item, {"ollama_enabled": False}) == ("template", "rules")
    # unreachable server also falls back
    cfg = {"ollama_enabled": True, "ollama_url": "http://127.0.0.1:9", "ollama_model": "x", "ollama_timeout_s": 1}
    assert coach.word_it(item, cfg)[0] == "template"


def test_pick_focus_prefers_biggest_corner_and_habit_stop():
    rows = [row("C3", brake_diff_m=-9, me_min_kph=73, ref_min_kph=82, throttle_late_m=14, time_lost_s=0.43),
            row("C4", brake_diff_m=-7, me_min_kph=86, ref_min_kph=97, throttle_late_m=33, time_lost_s=0.52),
            row("C5", me_peak_brake=0.87, ref_peak_brake=0.68, me_min_kph=134, ref_min_kph=167, time_lost_s=1.91,
                me_coast_m=94, ref_coast_m=34, ref_off_track=True)]
    focus = coach.pick_focus(coach.corner_flags(rows, same_rig=True), set())
    assert focus["fix"]["corner"] == "C5" and focus["fix"]["flag"].id == "overbraking"
    assert focus["stop"]["flag_id"] == "overdriving_entry"
    items = coach.compose(focus)
    assert items["stop"]["text"].endswith("Also at: C3, C4.")


def test_training_block_lifecycle():
    con = db.connect(":memory:")
    s = {"id": 1, "combo": "x", "started_at": "2026-12-01"}
    fix = {"flag_id": "overbraking", "corner": "C5", "evidence": {"time_lost_s": 1.9}}
    b = coach.update_block(con, s, fix, "L1", "R", same_rig=True)
    assert b["session_no"] == 1
    # calling again for the same session does not advance it
    assert coach.update_block(con, s, fix, "L1", "R", same_rig=True)["session_no"] == 1
    for sid, lap, peak in ((2, "L2", 0.70), (3, "L3", 0.71)):
        con.execute("INSERT INTO lap_corners VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                    (lap, "R", "C5", 0.68, 0.5, 160, 167, 0, 0, peak, 0.68, 30, 30, 1))
        coach.update_block(con, {"id": sid, "combo": "x", "started_at": f"2026-12-0{sid}"}, None, lap, "R", same_rig=True)
    assert con.execute("SELECT status FROM focus_blocks").fetchone()[0] == "done"


def test_low_gear_flag():
    assert "low_gear" in ids([row(me_apex_gear=3, ref_apex_gear=4)])
    assert "low_gear" not in ids([row(me_apex_gear=4, ref_apex_gear=4)])
    assert "low_gear" not in ids([row(me_apex_gear=None, ref_apex_gear=4)])
