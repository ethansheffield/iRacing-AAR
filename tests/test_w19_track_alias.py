"""W19: Garage 61 names some layouts 'Track (Config)' where iRacing gives no config name ('Autodromo Nazionale
Monza (Grand Prix)' vs 'Autodromo Nazionale Monza'). Such a lap is filed with your sessions only when its GPS path
matches your own laps there, so a different layout of the same venue is never merged."""
import numpy as np
import pandas as pd

from aar_lib import db, pipeline, track_alias
from aar_lib.loaders import slug
from tests.test_w3_db import stats

CAR, TRACK = "Car", "Monza"
SESSION_COMBO = f"{slug(CAR)}__{slug(TRACK)}"
G61_TRACK = "Monza (Grand Prix)"
G61_COMBO = f"{slug(CAR)}__{slug(G61_TRACK)}"


def write_lap(path, shape="circle", n=3000, noise_m=0.0, seed=0):
    """A lap CSV on an 800 m radius circle. 'bypass' cuts 60 m inside over 4% of the lap (a chicane skipped);
    'elsewhere' is the same circle 50 km away."""
    pct = np.linspace(0, 1, n, endpoint=False)
    r = np.full(n, 800.0)
    if shape == "bypass":
        r -= 60 * np.exp(-((pct - 0.3) / 0.01) ** 2)
    ang = 2 * np.pi * pct
    x, y = r * np.cos(ang), r * np.sin(ang)
    if noise_m:
        rng = np.random.default_rng(seed)
        x, y = x + rng.normal(0, noise_m, n), y + rng.normal(0, noise_m, n)
    lat0 = 45.6 + (0.45 if shape == "elsewhere" else 0.0)
    lat = lat0 + y / 111_320
    lon = 9.3 + x / (111_320 * np.cos(np.radians(lat0)))
    pd.DataFrame({"Speed": 50.0, "LapDistPct": pct, "Lat": lat, "Lon": lon}).to_csv(path, index=False)
    return str(path)


def add_session(con, tmp_path, config="", own_shape="circle", own_file=True, combo=SESSION_COMBO, name="s1"):
    sid = db.upsert_session(con, export_file=f"{name}.csv", session_type="Practice",
                            stats=stats(100.0, "2026-12-14T00:00:00+00:00"),
                            laps=[{"run": 1, "lap": 1, "lap_time_s": 100.0}], car=CAR, track=TRACK, combo=combo)
    db.save_session_meta(con, sid, {"track_config": config, "track_name": "monza full"}, db.PROBE_OK)
    f = tmp_path / f"own-{name}.csv"
    if own_file:
        write_lap(f, own_shape, noise_m=2.0, seed=1)
    db.upsert_lap(con, {"lap_id": f"own-{name}", "driver": "Me", "car": CAR, "track": TRACK, "combo": combo,
                        "lap_time_s": 100.0}, is_own=True, source_file=str(f))
    db.link_lap_to_session(con, f"own-{name}", 100.0)
    return sid


def g61_meta(path, lap_id="G1", track=G61_TRACK):
    return {"lap_id": lap_id, "driver": "Fast Guy", "car": CAR, "track": track, "combo": f"{slug(CAR)}__{slug(track)}",
            "lap_time_s": 98.0, "path": str(path)}


# ---------- names ----------

def test_split_config():
    assert track_alias.split_config("Autodromo Nazionale Monza (Grand Prix)") == ("Autodromo Nazionale Monza",
                                                                                  "Grand Prix")
    assert track_alias.split_config("Virginia International Raceway Full Course") is None
    assert track_alias.split_config("(Grand Prix)") is None
    assert track_alias.split_config("") is None


# ---------- GPS layout check ----------

def test_same_layout_accepts_another_drivers_line(tmp_path):
    a = write_lap(tmp_path / "a.csv", noise_m=3.0, seed=1)
    b = write_lap(tmp_path / "b.csv", noise_m=3.0, seed=2, n=4500)
    assert track_alias.same_layout(a, b) is True


def test_same_layout_rejects_a_skipped_chicane(tmp_path):
    a = write_lap(tmp_path / "a.csv")
    b = write_lap(tmp_path / "b.csv", "bypass")
    assert track_alias.same_layout(a, b) is False
    assert track_alias.same_layout(b, a) is False


def test_same_layout_rejects_another_place_and_missing_gps(tmp_path):
    a = write_lap(tmp_path / "a.csv")
    assert track_alias.same_layout(a, write_lap(tmp_path / "b.csv", "elsewhere")) is False
    pd.DataFrame({"Speed": [1.0] * 50, "LapDistPct": np.linspace(0, 1, 50)}).to_csv(tmp_path / "c.csv", index=False)
    assert track_alias.same_layout(a, str(tmp_path / "c.csv")) is False
    assert track_alias.same_layout(a, str(tmp_path / "missing.csv")) is False


# ---------- picking the combo ----------

def test_alias_combo_matches_your_sessions(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    m = g61_meta(write_lap(tmp_path / "g.csv", noise_m=3.0, seed=5))
    assert track_alias.alias_combo(con, m, m["path"]) == SESSION_COMBO


def test_alias_combo_none_when_names_already_match(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    m = g61_meta(write_lap(tmp_path / "g.csv"), track=TRACK)
    assert track_alias.alias_combo(con, m, m["path"]) is None


def test_alias_combo_none_when_bracketed_combo_has_its_own_sessions(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    add_session(con, tmp_path, combo=G61_COMBO, name="s2")
    m = g61_meta(write_lap(tmp_path / "g.csv"))
    assert track_alias.alias_combo(con, m, m["path"]) is None


def test_alias_combo_none_for_a_different_layout(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    m = g61_meta(write_lap(tmp_path / "g.csv", "bypass"))
    assert track_alias.alias_combo(con, m, m["path"]) is None


def test_alias_combo_none_when_iracing_named_a_config(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path, config="Junior")
    m = g61_meta(write_lap(tmp_path / "g.csv"))
    assert track_alias.alias_combo(con, m, m["path"]) is None


def test_alias_combo_none_without_an_own_lap_file(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path, own_file=False)
    m = g61_meta(write_lap(tmp_path / "g.csv"))
    assert track_alias.alias_combo(con, m, m["path"]) is None


# ---------- repairing laps already stored under the bracketed name ----------

def _store_orphan(con, tmp_path, shape="circle", lap_id="G1"):
    f = write_lap(tmp_path / f"{lap_id}.csv", shape, noise_m=3.0, seed=7)
    m = g61_meta(f, lap_id=lap_id)
    db.upsert_lap(con, m, is_own=False, source_file=f)
    db.update_reference(con, m)
    return m


def test_reconcile_moves_lap_and_its_default(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    _store_orphan(con, tmp_path)
    assert db.reference_lap(con, SESSION_COMBO, "G1") is None               # the bug
    moved = track_alias.reconcile(con, log=lambda *a: None)
    assert moved == {SESSION_COMBO}
    assert db.reference_lap(con, SESSION_COMBO, "G1") is not None
    assert db.combo_choice(con, SESSION_COMBO) == "G1"                       # had no default: takes this one
    assert db.combo_choice(con, G61_COMBO) is None                          # the empty name keeps no default


def test_reconcile_keeps_a_garage61_default_you_already_have(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    f = write_lap(tmp_path / "R0.csv")
    db.upsert_lap(con, {"lap_id": "R0", "driver": "Other", "car": CAR, "track": TRACK, "combo": SESSION_COMBO,
                        "lap_time_s": 99.0}, is_own=False, source_file=f)
    db.set_combo_choice(con, SESSION_COMBO, "R0")
    _store_orphan(con, tmp_path)
    track_alias.reconcile(con, log=lambda *a: None)
    assert db.reference_lap(con, SESSION_COMBO, "G1") is not None            # now in the dropdown
    assert db.combo_choice(con, SESSION_COMBO) == "R0"                       # your choice stays


def test_reconcile_takes_over_an_own_pb_default(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    db.set_combo_choice(con, SESSION_COMBO, db.OWN_PB)
    _store_orphan(con, tmp_path)
    track_alias.reconcile(con, log=lambda *a: None)
    assert db.combo_choice(con, SESSION_COMBO) == "G1"


def test_reconcile_leaves_a_different_layout_and_does_not_check_it_twice(tmp_path, monkeypatch):
    con = db.connect(":memory:")
    add_session(con, tmp_path)
    _store_orphan(con, tmp_path, "bypass")
    calls = []
    real = track_alias.layout_deviation_m
    monkeypatch.setattr(track_alias, "layout_deviation_m", lambda a, b: calls.append(1) or real(a, b))
    assert track_alias.reconcile(con, log=lambda *a: None) == set()
    assert track_alias.reconcile(con, log=lambda *a: None) == set()
    assert len(calls) == 1
    assert con.execute("SELECT combo FROM laps WHERE lap_id='G1'").fetchone()[0] == G61_COMBO


def test_reconcile_retries_when_you_had_no_lap_file_yet(tmp_path):
    con = db.connect(":memory:")
    add_session(con, tmp_path, own_file=False)
    _store_orphan(con, tmp_path)
    assert track_alias.reconcile(con, log=lambda *a: None) == set()
    write_lap(tmp_path / "own-s1.csv", noise_m=2.0, seed=1)                  # your lap file arrives later
    assert track_alias.reconcile(con, log=lambda *a: None) == {SESSION_COMBO}


# ---------- end to end through the pipeline ----------

def _cfg(tmp_path):
    d = tmp_path / "data"
    return pipeline.Cfg(my_driver_name="Me", inbox_dir=str(d / "inbox"), processed_dir=str(d / "processed"),
                        tracks_dir=str(d / "tracks"), reports_dir=str(d / "reports"), db_path=str(d / "aar.db"))


def test_pipeline_files_an_uploaded_lap_with_your_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "render_session", lambda *a, **k: None)
    cfg = _cfg(tmp_path)
    con = db.connect(cfg.db_path)
    add_session(con, tmp_path)
    (tmp_path / "data" / "inbox").mkdir(parents=True)
    write_lap(tmp_path / "data" / "inbox" / f"Garage 61 - Fast Guy - {CAR} - {G61_TRACK} - 01.38.000 - G9.csv",
              noise_m=3.0, seed=3)
    pipeline.run(cfg, log=lambda *a: None)
    assert con.execute("SELECT combo FROM laps WHERE lap_id='G9'").fetchone()[0] == SESSION_COMBO
    assert db.reference_lap(con, SESSION_COMBO, "G9") is not None
    assert db.combo_choice(con, SESSION_COMBO) == "G9"


def test_pipeline_repairs_a_lap_that_came_before_your_session(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "render_session", lambda *a, **k: None)
    cfg = _cfg(tmp_path)
    con = db.connect(cfg.db_path)
    _store_orphan(con, tmp_path)                                             # reference first, no session yet
    add_session(con, tmp_path)                                               # then you drive there
    pipeline.run(cfg, log=lambda *a: None)                                   # empty inbox still repairs
    assert db.reference_lap(con, SESSION_COMBO, "G1") is not None
