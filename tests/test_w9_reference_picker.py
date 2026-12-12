"""W9: reference lap picker. Choice per combo (refs) and per session (session_ref)."""
import sqlite3
import threading
from pathlib import Path

from aar_lib import app, db, pipeline, report
from tests.test_w3_db import COMBO, lap_meta, stats

OWN = db.OWN_PB


def make_files(tmp_path, *names):
    for n in names:
        (tmp_path / f"{n}.csv").write_text("x")


def add_ref(con, tmp_path, lap_id, t, driver):
    """Add a Garage 61 lap the way the pipeline does (known lap not reset, new lap becomes the default)."""
    f = tmp_path / f"{lap_id}.csv"
    f.write_text("x")
    m = lap_meta(lap_id, t, driver)
    db.upsert_lap(con, m, is_own=False, source_file=str(f))
    db.update_reference(con, m)


def add_session(con, tmp_path, name, start, best, with_own_file=True):
    sid = db.upsert_session(con, export_file=f"{name}.csv", session_type="Practice", stats=stats(best, start),
                            laps=[{"run": 1, "lap": 1, "lap_time_s": best}], car="Car", track="Track", combo=COMBO)
    lid = f"own-{name}"
    f = tmp_path / f"{lid}.csv"
    if with_own_file:
        f.write_text("x")
    db.upsert_lap(con, lap_meta(lid, best), is_own=True, source_file=str(f))
    db.link_lap_to_session(con, lid, best)
    return sid


def test_new_lap_becomes_default_even_when_slower(tmp_path):
    con = db.connect(":memory:")
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    add_ref(con, tmp_path, "R2", 97.0, "Slower")                  # slower than R1, still the newest added
    assert db.combo_choice(con, COMBO) == "R2"
    assert db.reference_for(con, COMBO)["lap_id"] == "R2"


def test_resolve_prefers_session_choice_then_combo_default_then_own_pb(tmp_path):
    con = db.connect(":memory:")
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    s2 = add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    ref, choice = db.resolve_reference(con, db.session(con, s1))
    assert (ref["lap_id"], choice) == ("R1", "R1")                # no stored choice: the combo default
    db.set_session_choice(con, s1, OWN)
    ref, choice = db.resolve_reference(con, db.session(con, s1))
    assert choice == OWN and ref["lap_id"] == "own-b"             # your PB from the other session
    ref, choice = db.resolve_reference(con, db.session(con, s2))
    assert choice == "R1"                                          # the other session is untouched


def test_choice_for_a_lap_with_no_file_falls_back_to_own_pb(tmp_path):
    con = db.connect(":memory:")
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    (tmp_path / "R1.csv").unlink()
    ref, choice = db.resolve_reference(con, db.session(con, s1))
    assert choice == OWN and ref["lap_id"] == "own-b"


def test_own_pb_is_the_only_option_without_garage61_laps(tmp_path):
    con = db.connect(":memory:")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    opts = db.reference_options(con, db.session(con, s1))
    assert [o["choice"] for o in opts["options"]] == [OWN] and opts["current"] == OWN
    db.set_combo_choice(con, COMBO, OWN)                            # own_pb works as a combo choice too
    assert db.combo_choice(con, COMBO) == OWN
    assert db.reference_for(con, COMBO) is None
    assert db.resolve_reference(con, db.session(con, s1))[1] == OWN


def test_options_list_newest_first_then_your_pb(tmp_path):
    con = db.connect(":memory:")
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    con.execute("UPDATE laps SET created_at='2026-01-01T00:00:00+00:00' WHERE lap_id='R1'")
    add_ref(con, tmp_path, "R2", 97.0, "Slower")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    opts = db.reference_options(con, db.session(con, s1))
    assert [o["choice"] for o in opts["options"]] == ["R2", "R1", OWN]
    assert opts["current"] == "R2"
    payload = None
    s = {"DB_PATH": str(tmp_path / "x.db")}
    c2 = db.connect(s["DB_PATH"])
    add_ref(c2, tmp_path, "R1", 95.0, "Fast")
    sid = add_session(c2, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    c2.close()
    payload = app.references_payload(s, sid)
    assert payload["options"][0]["label"].startswith("Fast 1:35.000")
    assert "—" not in str(payload) and "–" not in str(payload)


class FakeCore:
    def __init__(self, db_path):
        self.s = {"DB_PATH": db_path}
        self.work_lock = threading.Lock()
        self.rendered = []

    def cfg(self):
        return None

    def log(self, *_a):
        pass


def test_choosing_sets_default_and_session_choice_and_rebuilds_only_that_session(tmp_path, monkeypatch):
    path = str(tmp_path / "a.db")
    con = db.connect(path)
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    add_ref(con, tmp_path, "R2", 97.0, "Other")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    s2 = add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    db.set_session_choice(con, s2, "R2")
    con.close()
    core = FakeCore(path)
    monkeypatch.setattr(pipeline, "render_session", lambda con, cfg, sid, log=print: core.rendered.append(sid) or Path(f"r_{sid}.html"))
    assert app.set_reference(core, s1, "R1") == f"r_{s1}.html"
    assert core.rendered == [s1]
    con = db.connect(path)
    assert db.combo_choice(con, COMBO) == "R1"
    assert db.session_choice(con, s1) == "R1" and db.session_choice(con, s2) == "R2"
    assert app.set_reference(core, s1, OWN) and db.combo_choice(db.connect(path), COMBO) == OWN
    try:
        app.set_reference(core, s1, "nope")
        assert False
    except ValueError:
        pass


def render_cfg(tmp_path):
    return pipeline.Cfg(my_driver_name="Me", inbox_dir=str(tmp_path / "inbox"), processed_dir=str(tmp_path / "proc"),
                        tracks_dir=str(tmp_path / "tracks"), reports_dir=str(tmp_path / "reports"),
                        db_path=":memory:")


def test_later_session_uses_new_default_and_older_keeps_its_choice_after_version_bump(tmp_path, monkeypatch):
    con = db.connect(":memory:")
    monkeypatch.setattr(pipeline, "ensure_session_meta", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "session_tips", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "_compare_lap", lambda *a, **k: None)
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    cfg = render_cfg(tmp_path)
    pipeline.render_session(con, cfg, s1)
    assert db.session_choice(con, s1) == "R1"
    add_ref(con, tmp_path, "R2", 97.0, "Newer")                      # new default, slower than R1
    s2 = add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    pipeline.render_session(con, cfg, s2)
    assert db.session_choice(con, s2) == "R2"
    monkeypatch.setattr(report, "REPORT_VERSION", report.REPORT_VERSION + 1)       # a version bump rebuilds both
    pipeline.render_session(con, cfg, s1)
    pipeline.render_session(con, cfg, s2)
    assert db.session_choice(con, s1) == "R1" and db.session_choice(con, s2) == "R2"


def test_combo_default_change_does_not_recompare_sessions_with_a_stored_choice(tmp_path, monkeypatch):
    con = db.connect(":memory:")
    s1 = add_session(con, tmp_path, "a", "2026-12-01T00:00:00+00:00", 100.0)
    s2 = add_session(con, tmp_path, "b", "2026-12-08T00:00:00+00:00", 99.5)
    db.set_session_choice(con, s1, OWN)                              # s1 was built; s2 never was
    left = {r["session_id"] for r in con.execute(
        """SELECT * FROM laps WHERE combo=? AND is_own=1 AND (session_id IS NULL OR
           session_id NOT IN (SELECT session_id FROM session_ref))""", (COMBO,))}
    assert left == {s2}


def test_ingest_keeps_a_chosen_reference_when_the_same_lap_comes_in_again(tmp_path):
    con = db.connect(":memory:")
    cfg = render_cfg(tmp_path)
    cfg.processed_dir = str(tmp_path / "proc")
    add_ref(con, tmp_path, "R1", 95.0, "Fast")
    add_ref(con, tmp_path, "R2", 97.0, "Other")
    db.set_combo_choice(con, COMBO, "R1")
    f = tmp_path / "R2.csv"
    f.write_text("x")
    m = lap_meta("R2", 97.0, "Other") | {"path": str(f)}
    new = set()
    pipeline._ingest_lap(con, cfg, m, set(), new, lambda *_: None)
    assert db.combo_choice(con, COMBO) == "R1" and not new          # known lap: the driver's choice stays
    f.write_text("x")
    pipeline._ingest_lap(con, cfg, lap_meta("R3", 99.0, "Third") | {"path": str(f)}, set(), new, lambda *_: None)
    assert db.combo_choice(con, COMBO) == "R3" and new == {COMBO}   # a new lap, slower than all, is the default


def test_existing_database_migrates_without_changing_references(tmp_path):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(db.SCHEMA)
    con.execute("DROP TABLE session_ref")                            # the database as it was before W9
    con.execute("INSERT INTO schema_version VALUES (3)")
    con.commit()
    db.upsert_session(con, export_file="a.csv", session_type="P", stats=stats(100.0, "2026-12-01T00:00:00+00:00"),
                      laps=[], car="Car", track="Track", combo=COMBO)
    db.upsert_session(con, export_file="b.csv", session_type="P", stats=stats(99.0, "2026-12-02T00:00:00+00:00"),
                      laps=[], car="C2", track="T2", combo="c2__t2")
    f = tmp_path / "R1.csv"
    f.write_text("x")
    db.upsert_lap(con, lap_meta("R1", 95.0, "Fast"), is_own=False, source_file=str(f))
    con.execute("INSERT INTO refs VALUES (?,?,?,?,?)", (COMBO, "R1", 95.0, "Fast", "2026-12-01"))
    con.commit()
    con.close()
    new = db.connect(path)
    got = {r["id"]: r["choice"] for r in new.execute("SELECT s.id, r.choice FROM sessions s JOIN session_ref r ON r.session_id = s.id")}
    assert sorted(got.values()) == ["R1", OWN]                      # fastest G61 lap kept, no-G61 combo = your PB
    sid = new.execute("SELECT id FROM sessions WHERE combo=?", (COMBO,)).fetchone()[0]
    assert db.resolve_reference(new, db.session(new, sid))[0]["lap_id"] == "R1"
    assert new.execute("SELECT lap_id FROM refs WHERE combo=?", (COMBO,)).fetchone()[0] == "R1"
