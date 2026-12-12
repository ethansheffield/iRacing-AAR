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


def chk_line_no_gain(chk, outcome):
    assert chk["outcome"] == outcome, chk
    assert "gained" not in chk["line"] and " s a lap" not in chk["line"], chk["line"]
    assert "reference changed, time gain not compared" in chk["line"], chk["line"]
    return True


def test_check_tip_reference_changed_judges_on_progress_only():
    cond = dict(OWN, ref_id="ibt-NEWPB")
    # the issue repro: target hit, loss now 0.25 s against a faster new PB; must not be retired
    chk = tips.check_tip(_tip(), _now(110.0, 0.25), [], cond, old_value=100.0)
    assert chk["outcome"] == "done" and chk["progress"] == 1.0
    # a slower new reference (loss dropped a lot) does not pass a tip that barely moved
    chk = tips.check_tip(_tip(), _now(101.0, 0.0), [], cond, old_value=100.0)
    assert chk["outcome"] == "not_yet"
    # no seconds figure from a loss measured against the old reference
    assert chk_line_no_gain(tips.check_tip(_tip(), _now(110.0, 0.0), [], cond, old_value=100.0), "done")
    assert chk_line_no_gain(tips.check_tip(_tip(), _now(104.0, 0.0), [], cond, old_value=100.0), "moving")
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


# ---------------------------------------------------------------- #18 low_gear can repeat across sessions

import sqlite3  # noqa: E402

OLD_LAP_CORNERS = """CREATE TABLE lap_corners (
  lap_id TEXT NOT NULL, ref_lap_id TEXT NOT NULL, corner_name TEXT NOT NULL,
  lap_pct REAL, time_lost_s REAL, min_speed_kph REAL, ref_min_speed_kph REAL,
  brake_diff_m REAL, throttle_late_m REAL, peak_brake REAL, ref_peak_brake REAL,
  coast_m REAL, ref_coast_m REAL, ref_off_track INTEGER,
  PRIMARY KEY (lap_id, ref_lap_id, corner_name))"""


def test_lap_corners_has_gear_and_low_gear_repeats(tmp_path):
    # an old-schema DB migrates in place and keeps its rows (gear unknown for them)
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute(OLD_LAP_CORNERS)
    old.execute("INSERT INTO lap_corners VALUES ('L0','R','C1',0.1,0.2,100,101,0,0,0.6,0.6,10,10,0)")
    old.commit()
    old.close()
    con = db.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(lap_corners)")}
    assert {"apex_gear", "ref_apex_gear"} <= cols
    r = con.execute("SELECT * FROM lap_corners").fetchone()
    assert r["lap_id"] == "L0" and r["time_lost_s"] == 0.2 and r["apex_gear"] is None
    con.close()

    # a new DB stores the apex gears, and low_gear from last session counts as repeated
    con = db.connect(":memory:")
    for sid, day in ((1, "2026-12-01T10:00:00"), (2, "2026-12-02T10:00:00")):
        con.execute("INSERT INTO sessions (id, export_file, car, track, combo, started_at, created_at) "
                    "VALUES (?,?,?,?,?,?,?)", (sid, f"e{sid}.csv", "Car", "Track", "c", day, "x"))
        con.execute("INSERT INTO laps (lap_id, session_id, is_own, combo, lap_time_s, created_at) "
                    "VALUES (?,?,1,'c',100,'x')", (f"L{sid}", sid))
    db.set_session_choice(con, 1, "R")
    low = row("C2", me_apex_gear=3, ref_apex_gear=4, time_lost_s=0.5)
    db.save_corners(con, "L1", "R", [low])
    got = con.execute("SELECT apex_gear, ref_apex_gear FROM lap_corners WHERE lap_id='L1'").fetchone()
    assert tuple(got) == (3, 4)
    assert ("low_gear", "C2") in coach._prev_corner_flags(con, db.session(con, 2))


# ---------------------------------------------------------------- review follow-ups

from tests.test_w14_tips import G61, _coach_laps, _laps, _pick, _ref, _summary  # noqa: E402


def _coach_tip(flag, **kw):
    return _tip(source="coach", metric=f"coach:{flag}", zone_id="S1Z1", measure="coach_share", unit="share",
                own_value=0.8, target_value=0.2, phase="coach", phase_loss_s=0.3, ref_id="ibt-OLDPB", direction="down",
                short_text=f"stop {flag} at S2 zone 1", **kw)


def test_coach_share_tip_not_judged_when_reference_changed():
    now = _summary(_laps(), [_ref()])
    # the reviewer's repro: coach:overbraking stored against an own PB, now a Garage 61 reference, coach ran
    chk = tips.check_tip(_coach_tip("overbraking"), now, [], dict(G61, ref_id="g61-lap"), old_value=0.8)
    assert chk["outcome"] == "not_judged" and chk["status"] is None and chk["repeat"]
    # coasting against a slower new own reference (it fires less) is not passed as done
    cands = tips.coach_candidates(_coach_laps("coasting", "C2", "S1Z1", 0.1, n=1)
                                  | {f"S9R1L{i}": {"flags": [], "compared": {"C2": "S1Z1"}} for i in range(1, 5)})
    chk = tips.check_tip(_coach_tip("coasting"), now, cands, dict(OWN, ref_id="ibt-NEWPB"), old_value=0.8)
    assert chk["outcome"] == "not_judged"
    # same reference: judged as before
    chk = tips.check_tip(_coach_tip("coasting"), now, cands, dict(OWN, ref_id="ibt-OLDPB"), old_value=0.8)
    assert chk["outcome"] != "not_judged"


def test_coach_overbraking_kept_for_own_garage61_lap():
    con = db.connect(":memory:")
    con.execute("INSERT INTO laps (lap_id, is_own, lap_time_s, created_at) VALUES ('g61-mine', 1, 99.5, 'x')")
    con.execute("INSERT INTO laps (lap_id, is_own, lap_time_s, created_at) VALUES ('g61-other', 0, 99.5, 'x')")
    mine = tips.reference_conditions(con, {}, {"lap_id": "g61-mine", "lap_time_s": 99.5}, log=lambda *_: None)
    other = tips.reference_conditions(con, {}, {"lap_id": "g61-other", "lap_time_s": 99.5}, log=lambda *_: None)
    assert mine["ref_kind"] == "own" and other["ref_kind"] == "g61"
    s = _summary(_laps(), [_ref()])
    cands = tips.coach_candidates(_coach_laps("overbraking", "C2", "S2Z1", 0.4))
    why = {c["id"]: c.get("why") for c in _pick(s, cands, cond=dict(OWN, ref_kind=mine["ref_kind"]))["candidates"]}
    assert why.get("coach:overbraking") != tips.COACH_PEDAL_SKIP
    why = {c["id"]: c.get("why") for c in _pick(s, cands, cond=dict(G61, ref_kind=other["ref_kind"]))["candidates"]}
    assert why.get("coach:overbraking") == tips.COACH_PEDAL_SKIP



def test_migration_ignores_a_column_another_connection_added(tmp_path):
    path = tmp_path / "race.db"
    old = sqlite3.connect(path)
    old.execute(OLD_LAP_CORNERS)
    old.commit()
    con = db.connect(path)
    # another connection read the old columns, then this one added them: the ALTERs must not raise
    stale = sqlite3.connect(path)
    stale.row_factory = sqlite3.Row

    class Stale:
        """A connection whose PRAGMA table_info still shows the columns from before the other process migrated."""
        def __init__(self, c):
            self.c = c

        def execute(self, sql, *a):
            if sql.startswith("PRAGMA table_info(lap_corners)"):
                return iter([(0, n) for n in ("lap_id", "ref_lap_id", "corner_name")])
            if sql.startswith("PRAGMA table_info(sessions)"):
                return iter([(0, "id")])
            if sql.startswith("PRAGMA table_info(tips)"):
                return iter([(0, "id")])
            return self.c.execute(sql, *a)

        def __getattr__(self, n):
            return getattr(self.c, n)

    db._init_schema(Stale(stale))                         # would raise "duplicate column name" before the fix
    db._init_schema(Stale(stale))
    assert {"apex_gear", "ref_apex_gear"} <= {r[1] for r in stale.execute("PRAGMA table_info(lap_corners)")}
    con.close()
    stale.close()
