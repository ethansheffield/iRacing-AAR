"""Batch 1 lane 1: tips and coach fixes (#3, #10, #13, #17, #16, #18). Synthetic data only."""
from aar_lib import tips
from tests.test_w14_tips import OWN, _now  # noqa: F401  reuse the follow-through helpers


# ---------------------------------------------------------------- #3 follow-through across a reference change

def _tip(**kw):
    t = {"tip_id": 1, "role": "FIX", "source": "braking", "metric": "brake_point", "zone_id": "S1Z1",
         "label": "S1 zone 1", "measure": "brake_on_m", "unit": "m", "own_value": 100.0, "target_value": 110.0,
         "phase": "brake_entry", "phase_loss_s": 0.20, "ref_id": "ibt-OLDPB", "direction": "up",
         "short_text": "brake 10 m later into S1 zone 1", "text": "Old tip text."}
    t.update(kw)
    return t


def test_check_tip_reference_changed_judges_on_progress_only():
    cond = dict(OWN, ref_id="ibt-NEWPB")
    # the issue repro: target hit, loss now 0.25 s against a faster new PB; must not be retired
    chk = tips.check_tip(_tip(), _now(110.0, 0.25), [], cond, old_value=100.0)
    assert chk["outcome"] == "done" and chk["progress"] == 1.0
    # a slower new reference (loss dropped a lot) does not pass a tip that barely moved
    chk = tips.check_tip(_tip(), _now(101.0, 0.0), [], cond, old_value=100.0)
    assert chk["outcome"] == "not_yet"
    # same reference: the loss gate still retires a tip that moved without gaining
    chk = tips.check_tip(_tip(), _now(110.0, 0.25), [], dict(OWN, ref_id="ibt-OLDPB"), old_value=100.0)
    assert chk["outcome"] == "retired"


# ---------------------------------------------------------------- #10 no cross-rig overbraking in the old coach

from aar_lib import coach, db, report  # noqa: E402
from tests.test_w4_coach import row  # noqa: E402

OVERBRAKE = dict(me_peak_brake=0.87, ref_peak_brake=0.68, me_min_kph=134, ref_min_kph=167, time_lost_s=1.9)


def test_corner_flags_skip_overbraking_cross_rig():
    assert "overbraking" not in {f.id for f in coach.corner_flags([row(**OVERBRAKE)], same_rig=False)}
    assert "overbraking" in {f.id for f in coach.corner_flags([row(**OVERBRAKE)], same_rig=True)}


def test_block_target_skips_overbraking_cross_rig():
    fix = {"flag_id": "overbraking", "corner": "C5", "evidence": {"time_lost_s": 1.9}}
    assert coach._block_target(fix, same_rig=False) is None
    assert coach._block_target(fix, same_rig=True)[0] == "peak_brake_gap"
    con = db.connect(":memory:")
    s = {"id": 1, "combo": "x", "started_at": "2026-12-01"}
    assert coach.update_block(con, s, fix, "L1", "R", same_rig=False) is None
    assert con.execute("SELECT COUNT(*) FROM focus_blocks").fetchone()[0] == 0
    # an overbraking block stored before this fix is not judged across rigs: it ends
    coach.update_block(con, s, fix, "L1", "R", same_rig=True)
    s2 = {"id": 2, "combo": "x", "started_at": "2026-12-02"}
    assert coach.update_block(con, s2, None, "L2", "G61", same_rig=False) is None
    assert con.execute("SELECT status FROM focus_blocks").fetchone()[0] == "expired"


def test_coach_cards_never_cross_rig_when_coach_not_run():
    con = db.connect(":memory:")
    s = {"id": 1, "combo": "x", "started_at": "2026-12-01"}
    comp = {"corners": [row("C5", **OVERBRAKE)], "me": {"lap_id": "L1"}, "ref": {"lap_id": "G61"}}
    built = coach.build_coach(con, s, None, comp, None, {}, blocks=True, same_rig=False)
    assert not built["fix"] or built["fix"]["flag_id"] != "overbraking"
    assert all(f.id != "overbraking" for f in built["flags"])
    # coach rules did not run: the cards are left as they are (and they hold no cross-rig overbraking)
    res = {"fix": None, "stop": None, "coach_ran": False, "candidates": []}
    assert report.coach_cards(built, res) == (built, False)
    # own PB reference: overbraking still fires
    built = coach.build_coach(con, dict(s, id=2), None, dict(comp, ref={"lap_id": "ibt-PB"}), None, {}, blocks=False,
                              same_rig=True)
    assert built["fix"]["flag_id"] == "overbraking"


# ---------------------------------------------------------------- #13 event durations use the real sample rate

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from aar_lib import stability  # noqa: E402


def _slide_lap(hz: float, n_event: int, n: int = 720) -> pd.DataFrame:
    """n samples at hz (t in seconds, as loaders.load_lap sets it) with one countersteer of n_event samples."""
    steer = np.full(n, 0.2)
    yaw = np.full(n, 0.3)
    yaw[100:100 + n_event] = -0.6                       # opposite sign, big yaw: a real moment if long enough
    return pd.DataFrame({"t": np.arange(n) / hz, "LapDistPct": np.linspace(0, 0.999, n), "Speed": np.full(n, 40.0),
                         "SteeringWheelAngle": steer, "YawRate": yaw})


def test_stability_event_duration_at_360hz():
    # 18 samples at 360 Hz is 0.05 s: under the 4 samples at 60 Hz minimum, so never a 0.3 s "moment"
    assert stability.countersteer_events(_slide_lap(360, 18)) == []
    ev = stability.countersteer_events(_slide_lap(360, 36))
    assert len(ev) == 1 and ev[0]["duration_s"] == 0.1
    ev = stability.countersteer_events(_slide_lap(60, 18))
    assert len(ev) == 1 and ev[0]["duration_s"] == 0.3 and ev[0]["severity"] == "moment"


def _lockup_lap(hz: float, n_event: int, n: int = 720) -> pd.DataFrame:
    v = np.full(n, 40.0)
    front = v.copy()
    front[100:100 + n_event] = 20.0
    return pd.DataFrame({"t": np.arange(n) / hz, "LapDistPct": np.linspace(0, 0.999, n), "Speed": v,
                         "LFspeed": front, "RFspeed": front, "LRspeed": v, "RRspeed": v,
                         "Brake": np.full(n, 0.8), "Throttle": np.zeros(n)})


def test_coach_event_duration_at_360hz():
    # the coach needs 0.1 s (6 samples at 60 Hz): 18 samples at 360 Hz (0.05 s) is not a lockup
    assert [f.id for f in coach.wheel_flags(_lockup_lap(360, 18), [])] == []
    assert [f.id for f in coach.wheel_flags(_lockup_lap(360, 40), [])] == ["lockup"]
    assert [f.id for f in coach.wheel_flags(_lockup_lap(60, 18), [])] == ["lockup"]


# ---------------------------------------------------------------- #17 corner lookup wraps start/finish

def test_attach_corners_wraps_start_finish():
    corners = [{"name": "T1", "lap_pct": 0.01}, {"name": "T5", "lap_pct": 0.5}]
    ev = stability.attach_corners([{"lap_pct": 0.995}, {"lap_pct": 0.2}], corners)
    assert ev[0]["corner"] == "T1" and ev[1]["corner"] is None


def test_corner_at_wraps():
    corners = [{"name": "T1", "lap_pct": 0.01}, {"name": "T9", "lap_pct": 0.9}]
    assert coach.corner_at(corners, 0.995)["name"] == "T1"
    assert coach.corner_at(corners, 0.92)["name"] == "T9"
    assert coach.corner_at(corners, 0.5) is None
    # the lockup flag itself names the corner over the line
    lap = _lockup_lap(60, 18)
    lap["LapDistPct"] = (np.arange(len(lap)) / len(lap) + 0.86) % 1.0     # the lockup starts at 99.9%
    flags = coach.wheel_flags(lap, [{"name": "T1", "lap_pct": 0.01}])
    assert [(f.id, f.corner) for f in flags] == [("lockup", "T1")]


# ---------------------------------------------------------------- #16 single-corner STOP card has no "Also at"

def _stop_card(rows):
    return coach.compose(coach.pick_focus(coach.corner_flags(rows, same_rig=True), set()))["stop"]


def test_stop_card_single_corner_no_also_at():
    big = row("C5", me_coast_m=94, ref_coast_m=34, time_lost_s=1.9)
    one = _stop_card([big, row("C3", brake_diff_m=-9, me_min_kph=73, ref_min_kph=82, throttle_late_m=14,
                                time_lost_s=0.4)])
    assert one["flag_id"] == "overdriving_entry" and one["corners"] == ["C3"]
    assert "Also at" not in one["text"] and one["text"].endswith("At: C3.")
    two = _stop_card([big, row("C3", brake_diff_m=-9, me_min_kph=73, ref_min_kph=82, throttle_late_m=14,
                                time_lost_s=0.4),
                      row("C4", brake_diff_m=-7, me_min_kph=86, ref_min_kph=97, throttle_late_m=33, time_lost_s=0.5)])
    assert two["text"].endswith("Also at: C3, C4.")
