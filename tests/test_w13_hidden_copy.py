"""A PB session must not be compared with the Garage 61 copy of the same drive."""
from aar_lib import db


def _session(con, export, t, start, hidden=False):
    sid = db.upsert_session(con, export_file=export, session_type="Practice",
                            stats={"best_lap_s": t, "theoretical_best_s": t - 0.3, "avg5_s": t + 0.2,
                                   "consistency_sigma_s": 0.2, "started_at": start}, laps=[])
    db.set_session_combo(con, sid, "Car", "Track", "car__track")
    if hidden:
        con.execute("UPDATE sessions SET hidden=1 WHERE id=?", (sid,))
    return sid


def _lap(con, tmp_path, lap_id, t, sid):
    f = tmp_path / f"{lap_id}.csv"
    f.write_text("x")
    db.upsert_lap(con, {"lap_id": lap_id, "driver": "Me", "car": "Car", "track": "Track", "combo": "car__track",
                        "lap_time_s": t}, is_own=True, source_file=str(f))
    con.execute("UPDATE laps SET session_id=? WHERE lap_id=?", (sid, lap_id))
    con.commit()


def test_previous_best_skips_hidden_copy_of_same_drive(tmp_path):
    con = db.connect(":memory:")
    old = _session(con, "iRacing - Practice - Export - a.csv", 106.168, "2026-12-10T00:05:00+00:00")
    _lap(con, tmp_path, "ibt-old", 106.168, old)
    pb = _session(con, "iRacing - Practice - Export - b.csv", 105.500, "2026-12-10T21:36:00+00:00")
    _lap(con, tmp_path, "ibt-pb", 105.500, pb)
    copy = _session(con, "Garage 61 - Practice - Export - c.csv", 105.500, "2026-12-10T21:36:30+00:00", hidden=True)
    _lap(con, tmp_path, "G61COPY", 105.500, copy)
    r = db.own_reference(con, "car__track", pb)
    assert r["lap_id"] == "ibt-old" and r["is_previous_best"]


def test_unlinked_copy_with_same_time_is_skipped(tmp_path):
    con = db.connect(":memory:")
    old = _session(con, "a.csv", 106.168, "2026-12-10T00:05:00+00:00")
    _lap(con, tmp_path, "ibt-old", 106.168, old)
    pb = _session(con, "b.csv", 105.500, "2026-12-10T21:36:00+00:00")
    _lap(con, tmp_path, "ibt-pb", 105.500, pb)
    _lap(con, tmp_path, "G61COPY", 105.5004, None)          # copy that never got linked to a session
    assert db.own_reference(con, "car__track", pb)["lap_id"] == "ibt-old"
