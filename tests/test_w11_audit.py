"""UX audit 2026-12-10: settled laps, session insights, name repair, own-PB reference, report freshness."""
import os
import time

import pandas as pd
import pytest

from aar_lib import app, coach, db, ibt, ibt_import, ibt_sync, insights, pipeline, report
from aar_lib.session import build_session, lap_points, sector_table, session_stats, settled_flags, settled_sigma, stint_stats

from test_w9_ibt import YAML, session_rows, write_ibt

BASE = "2026-12-10T00:00:00Z"
COLS = ["Run", "Lap", "Lap time", "Started at", "Driver", "Clean", "Pit in", "Pit out", "Track temp",
        "Air temperature", "Sector 1", "Sector 2", "Sector 3"]


def export(rows):
    d = pd.DataFrame(rows, columns=COLS)
    d["Started at"] = pd.to_datetime(d["Started at"], utc=True)
    return d


def lap(n, s1, s2, s3, clean=1, run=1):
    return [run, n, round(s1 + s2 + s3, 3), BASE, "Me", clean, 0, 0, 30, 20, s1, s2, s3]


@pytest.fixture
def warm():
    """Two warm-up laps, then steady laps around 90.0. Lap 5 has an incident."""
    return export([
        lap(1, 31.5, 31.5, 31.0),     # 94.0 warm-up
        lap(2, 30.6, 30.6, 30.3),     # 91.5 warm-up (over 1% of 90.0)
        lap(3, 30.0, 30.1, 30.0),     # 90.1
        lap(4, 30.0, 30.0, 30.0),     # 90.0 best
        lap(5, 30.0, 33.0, 30.0, clean=0),
        lap(6, 30.1, 30.0, 30.1),     # 90.2
        lap(7, 30.0, 30.3, 30.0),     # 90.3
    ])


def test_settled_sigma_leaves_out_warmup(warm):
    st = session_stats(warm)
    assert st["warmup_laps"] == 2 and st["settled_laps"] == 4
    assert st["consistency_sigma_s"] > 1.0                  # all clean laps, warm-up included
    assert st["settled_sigma_s"] < 0.15
    trend = stint_stats(warm)[0]["trend_s_per_lap"]
    assert abs(trend) < 0.1                                  # warm-up no longer looks like improvement


def test_settled_sigma_from_lap_times_only():
    sig, n = settled_sigma({1: [94.0, 91.5, 90.1, 90.0, 90.2], 2: [95.0, 90.4]})
    assert n == 4                                            # 94.0, 91.5 and 95.0 are warm-up
    assert sig == pytest.approx(pd.Series([90.1, 90.0, 90.2, 90.4]).std())
    assert settled_sigma({1: [90.0]}) == (None, 1)


def test_lap_points_keep_gaps_and_statuses(warm):
    pts = lap_points(warm)["points"]
    assert [p["x"] for p in pts] == [1, 2, 3, 4, 5, 6, 7]
    assert pts[4]["status"] == "dirty" and pts[0]["status"] == "clean" and not pts[0]["settled"]
    assert pts[3]["settled"] and pts[0]["label"] == "Lap 1"


def test_sector_table_typical_loss_and_best_lap_delta(warm):
    rows = sector_table(warm)
    s2 = rows[1]
    assert s2["best"] == pytest.approx(30.0)
    assert s2["typical_loss"] == pytest.approx(s2["median"] - s2["best"])
    assert all(r["best_lap_delta"] == pytest.approx(0) for r in rows)      # lap 4 holds every best sector
    assert sum(1 for r in rows if r["biggest_loss"]) <= 1


def test_insights_name_warmup_incident_and_focus(tmp_path, warm):
    p = tmp_path / "e.csv"
    warm.to_csv(p, index=False)
    ins = insights.build(build_session(p))
    kinds = {i["kind"] for i in ins["items"]}
    assert {"pace", "incidents"} <= kinds
    assert ins["headline"].startswith("Best 1:30.000 on lap 4")
    text = " ".join(i["text"] for i in ins["items"])
    assert "lap 5" in text and "\u2014" not in text and "\u2013" not in text


def test_sector_corners_maps_by_lap_distance():
    df = pd.DataFrame({"t": [0, 30, 60, 90], "LapDistPct": [0.0, 0.3, 0.6, 1.0]})
    m = insights.sector_corners(df, [30.0, 30.0, 30.0], [{"name": "T1", "lap_pct": 0.1}, {"name": "T2", "lap_pct": 0.5}])
    assert m == {"S1": ["T1"], "S2": ["T2"]}


# ---------- names ----------

def test_session_info_keeps_accents_and_quotes_odd_values():
    raw = "WeekendInfo:\n TrackDisplayName: Autódromo José\n CarDesignStr: ,FFF000,000000\n".encode("cp1252") + b"\0"
    t = ibt.IBT("x", 60, 0, None, ibt.decode_session_info(raw))
    si = t.session_info()
    assert si["WeekendInfo"]["TrackDisplayName"] == "Autódromo José"
    assert si["WeekendInfo"]["CarDesignStr"] == ",FFF000,000000"


def test_fixed_name_and_repair_merge_combos():
    known = {"Autódromo José Carlos Pace", "Aut dromo Jos  Carlos Pace", "Winton _ National"}
    assert db.fixed_name("Aut dromo Jos  Carlos Pace", known) == "Autódromo José Carlos Pace"
    assert db.fixed_name("Winton _ National", known) == "Winton - National"
    con = db.connect(":memory:")
    for i, tr in enumerate(["Autódromo José Carlos Pace", "Aut dromo Jos  Carlos Pace"]):
        sid = db.upsert_session(con, export_file=f"{i}.csv", session_type="Practice",
                                stats={"best_lap_s": 90 + i, "theoretical_best_s": 89, "avg5_s": 91, "consistency_sigma_s": 0.2},
                                laps=[])
        db.set_session_combo(con, sid, "Car", tr, f"car__{i}")
    db.repair_names(con)
    combos = {r[0] for r in con.execute("SELECT combo FROM sessions")}
    assert combos == {"car__autodromo-jose-carlos-pace"}


def test_ibt_names_come_from_export_not_filename(tmp_path):
    """' - ' and ':' in a track name used to be mangled on the way through the lap filename."""
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "car_pista.ibt"
    write_ibt(p, session_rows((40.0, 38.0, 39.0)),
              yaml=YAML.replace("TrackDisplayName: Test Raceway", "TrackDisplayName: 'Pista: Rápida - Sul'"))
    old = time.time() - 3600
    os.utime(p, (old, old))
    data = tmp_path / "data"
    con = db.connect(str(data / "aar.db"))
    ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(data / "inbox"), driver_name="Me",
                          pause_s=0, log=lambda *a: None)
    cfg = pipeline.Cfg(my_driver_name="Me", inbox_dir=str(data / "inbox"), processed_dir=str(data / "processed"),
                       tracks_dir=str(data / "tracks"), reports_dir=str(data / "reports"), db_path=str(data / "aar.db"))
    pipeline.run(cfg, log=lambda *a: None)
    s = con.execute("SELECT track, combo FROM sessions").fetchone()
    assert s["track"] == "Pista: Rápida - Sul Full"
    assert con.execute("SELECT track FROM laps").fetchone()[0] == "Pista: Rápida - Sul Full"


# ---------- own PB as reference ----------

def _seed_two_sessions(con, tmp_path):
    ids = []
    for i, (t, start) in enumerate([(91.0, "2026-12-01T10:00:00+00:00"), (90.0, "2026-12-02T10:00:00+00:00")]):
        sid = db.upsert_session(con, export_file=f"e{i}.csv", session_type="Practice",
                                stats={"best_lap_s": t, "theoretical_best_s": t - 0.3, "avg5_s": t + 0.2,
                                       "consistency_sigma_s": 0.2, "started_at": start},
                                laps=[{"run": 1, "lap": 1, "lap_time_s": t}])
        f = tmp_path / f"lap{i}.csv"
        f.write_text("x")
        db.upsert_lap(con, {"lap_id": f"L{i}", "driver": "Me", "car": "Car", "track": "Track", "combo": "car__track",
                            "lap_time_s": t}, is_own=True, source_file=str(f))
        db.link_lap_to_session(con, f"L{i}", t)
        db.set_session_combo(con, sid, "Car", "Track", "car__track")
        ids.append(sid)
    return ids


def test_own_reference_is_pb_or_previous_best(tmp_path):
    con = db.connect(":memory:")
    slow, fast = _seed_two_sessions(con, tmp_path)
    r = db.own_reference(con, "car__track", slow)
    assert r["lap_id"] == "L1" and r["auto"] and not r["is_previous_best"]
    r = db.own_reference(con, "car__track", fast)               # the PB session compares with the previous best
    assert r["lap_id"] == "L0" and r["is_previous_best"]


def test_relabel_rule_text_for_own_pb():
    t = coach.relabel("You brake 7m later than the reference. The reference goes wide (now 80, reference 90).",
                      "your best lap", "PB")
    assert t == "You brake 7m later than your best lap. Your best lap goes wide (now 80, PB 90)."


# ---------- app and report plumbing ----------

def test_report_version_stamp_and_staleness(tmp_path):
    p = report.render(tmp_path / "r_7.html", title="t", session_id=7)
    assert report.report_version(p) == report.REPORT_VERSION
    s = {"TRACKS_DIR": str(tmp_path / "tracks")}
    assert not app.report_is_stale(s, p)
    old = tmp_path / "old_8.html"
    old.write_text("<html>no stamp</html>")
    assert app.report_is_stale(s, old)


def test_local_label_formats_and_drops_leading_zero():
    out = report.local_label("2026-12-05T10:00:00+00:00", "%b %d")
    assert out.startswith("Dec ") and not out.startswith("Dec 0")
    assert report.local_label(None) == ""


def test_sessions_payload_settled_sigma_and_vs_pb(tmp_path):
    dbp = tmp_path / "aar.db"
    con = db.connect(str(dbp))
    _seed_two_sessions(con, tmp_path)
    con.close()
    rows = app.sessions_payload({"DB_PATH": str(dbp), "REPORTS_DIR": str(tmp_path), "IBT_RECENT_DAYS": None})
    by_best = {r["best"]: r for r in rows}
    assert by_best[90.0]["vs_pb"] == pytest.approx(0) and by_best[91.0]["vs_pb"] == pytest.approx(1.0)
    assert by_best[90.0]["laps"] == 1 and by_best[90.0]["sigma"] is None


def test_typical_lap_compare_from_session_ibt(tmp_path):
    """Best lap vs the median settled lap, read from the session's own .ibt."""
    tel = tmp_path / "ir" / "telemetry"
    tel.mkdir(parents=True)
    p = tel / "car_track.ibt"
    write_ibt(p, session_rows((40.0, 38.0, 38.6, 38.3, 39.0, 38.8, 38.4)))
    old = time.time() - 3600
    os.utime(p, (old, old))
    data = tmp_path / "data"
    con = db.connect(str(data / "aar.db"))
    ibt_sync.history_step(con, iracing_dir=str(tmp_path / "ir"), inbox_dir=str(data / "inbox"), driver_name="Me",
                          pause_s=0, log=lambda *a: None)
    cfg = pipeline.Cfg(my_driver_name="Me", inbox_dir=str(data / "inbox"), processed_dir=str(data / "processed"),
                       tracks_dir=str(data / "tracks"), reports_dir=str(data / "reports"), db_path=str(data / "aar.db"))
    pipeline.run(cfg, log=lambda *a: None)
    sid = con.execute("SELECT id FROM sessions").fetchone()[0]
    s = db.session(con, sid)
    sess = build_session(pipeline.session_export_path(con, sid))
    typ = pipeline.typical_lap_compare(con, cfg, s, sess, db.best_own_lap(con, sid), log=lambda *a: None)
    assert typ is not None and typ["gap_s"] > 0.1
    assert list((data / "typical").glob("*.csv.gz"))           # cached, so the .ibt is not read again
