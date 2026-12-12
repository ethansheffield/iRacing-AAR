from aar_lib import db
from aar_lib.pipeline import build_trend

COMBO = "car__track"


def stats(best, start):
    return {"best_lap_s": best, "theoretical_best_s": best - 0.5, "avg5_s": best + 0.3,
            "consistency_sigma_s": 0.4, "track_temp_c": 30, "air_temp_c": 20, "started_at": start}


def lap_meta(lap_id, t, driver="Me"):
    return {"lap_id": lap_id, "driver": driver, "car": "Car", "track": "Track", "combo": COMBO, "lap_time_s": t}


def corner_row(name, lost):
    return {"name": name, "lap_pct": 0.5 if name == "C2" else 0.2, "time_lost_s": lost, "me_min_kph": 100,
            "ref_min_kph": 110, "brake_diff_m": 1, "throttle_late_m": 2, "me_peak_brake": 0.7,
            "ref_peak_brake": 0.6, "me_coast_m": 10, "ref_coast_m": 5, "ref_off_track": False}


def seed(con):
    s1 = db.upsert_session(con, export_file="a.csv", session_type="Practice", stats=stats(100.0, "2026-12-01T00:00:00+00:00"),
                           laps=[{"run": 1, "lap": 1, "lap_time_s": 100.0}, {"run": 1, "lap": 2, "lap_time_s": 100.5}])
    s2 = db.upsert_session(con, export_file="b.csv", session_type="Practice", stats=stats(99.5, "2026-12-08T00:00:00+00:00"),
                           laps=[{"run": 1, "lap": 1, "lap_time_s": 99.5}])
    db.upsert_lap(con, lap_meta("R1", 95.0, "Fast"), is_own=False, source_file="r.csv")
    db.update_reference(con, lap_meta("R1", 95.0, "Fast"))
    for lid, t in (("L1", 100.0), ("L2", 99.5)):
        db.upsert_lap(con, lap_meta(lid, t), is_own=True, source_file=f"{lid}.csv")
        sid = db.link_lap_to_session(con, lid, t)
        db.set_session_combo(con, sid, "Car", "Track", COMBO)
    db.save_corners(con, "L1", "R1", [corner_row("C1", 0.5), corner_row("C2", 1.0)])
    db.save_corners(con, "L2", "R1", [corner_row("C1", 0.4), corner_row("C2", 1.2)])
    return s1, s2


def test_idempotent():
    con = db.connect(":memory:")
    seed(con)
    first = db.counts(con)
    seed(con)
    assert db.counts(con) == first


def test_linking_by_lap_time():
    con = db.connect(":memory:")
    s1, s2 = seed(con)
    assert db.best_own_lap(con, s1)["lap_id"] == "L1"
    assert db.best_own_lap(con, s2)["lap_id"] == "L2"
    assert db.link_lap_to_session(con, "nope", 123.4) is None


def test_newest_reference_becomes_the_default():
    con = db.connect(":memory:")
    seed(con)
    assert db.update_reference(con, lap_meta("R2", 96.0))          # slower, still the newest added (W9)
    assert con.execute("SELECT lap_id FROM refs").fetchone()[0] == "R2"
    assert db.update_reference(con, lap_meta("R3", 94.0))
    assert con.execute("SELECT lap_id FROM refs").fetchone()[0] == "R3"


def test_trend_math():
    con = db.connect(":memory:")
    s1, s2 = seed(con)
    t = build_trend(con, db.session(con, s2))
    assert not t["first"]
    assert t["corners"] == []                      # the corner trend is off until a corner data source exists (W7)
    assert t["chart"]["best"] == [100.0, 99.5]
    assert build_trend(con, db.session(con, s1))["first"]
