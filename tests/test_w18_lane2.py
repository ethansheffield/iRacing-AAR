"""Batch 1, lane 2: .ibt import and sync fixes (#5, #11, #7, #12, #20, #6, #24, #23)."""
import os
from datetime import datetime, timezone

import pandas as pd

from aar_lib import db, ibt_import, ibt_sync, loaders, pipeline
from tests.test_w9_ibt import session_rows, write_ibt


def _quiet(*a, **k):
    pass


# ---------------------------------------------------------------- #5 files with no start time

def _two_files(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    return [ibt_import.laps_from_file(p1), ibt_import.laps_from_file(p2)]


def test_build_group_mixed_none_start(tmp_path):
    files = _two_files(tmp_path)
    files[0].meta["start"] = None
    files[1].meta["start"] = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    d = pd.read_csv(exp)
    assert set(d.Run) == {1, 2}
    # the file with a start time comes first, the one without goes last
    assert len(d[d.Run == 1]) == 2 and len(d[d.Run == 2]) == 3


def test_build_group_all_none_start_uses_mtime_name(tmp_path):
    files = _two_files(tmp_path)
    for f in files:
        f.meta["start"] = None
    when = datetime(2025, 6, 7, 8, 9, 10, tzinfo=timezone.utc).timestamp()   # names use UTC, like t.start
    os.utime(files[0].path, (when, when))
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    meta = loaders.parse_g61_filename(exp)
    assert meta["kind"] == "session_export"
    assert meta["exported_at"] == datetime(2025, 6, 7, 8, 9, 10)


def test_ibt_group_for_mixed_none_start(tmp_path):
    files = _two_files(tmp_path)
    files[0].meta["start"] = None
    con = db.connect(":memory:")
    ibt_sync._con(con)
    for f in files:
        con.execute("INSERT INTO ibt_files (path, name, session_key, laps, status, summary) VALUES (?,?,?,?,?,?)",
                    (f.path, os.path.basename(f.path), f.session_key, len(f.laps), "ok",
                     ibt_import.summary_to_json(f)))
    out = ibt_import.build_group(files, "Me", tmp_path / "inbox")
    exp = next(x for x in out if "Export" in x.name)
    group = pipeline._ibt_group_for(con, exp.name)
    assert group is not None and [len(g.laps) for g in group] == [2, 3]


# ---------------------------------------------------------------- #11 rebuild after a .ibt was deleted

def test_rebuild_keeps_runs_of_deleted_files(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((40.0, 38.0, 39.0)))
    write_ibt(p2, session_rows((37.5, 39.0)))
    os.utime(p2, (p1.stat().st_mtime + 60,) * 2)
    con = db.connect(":memory:")
    inbox = tmp_path / "inbox"
    ibt_sync.import_files(con, [p1, p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    for x in inbox.iterdir():
        x.unlink()
    p1.unlink()                                       # pruned telemetry folder
    ibt_sync.import_files(con, [p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)   # rebuild
    exp = next(x for x in inbox.iterdir() if "Export" in x.name)
    d = pd.read_csv(exp)
    assert sorted(set(d.Run)) == [1, 2] and len(d) == 5
    lapf = next(x for x in inbox.iterdir() if x.name.endswith(".csv.gz"))
    assert lapf.name.split(" - ")[-1].split("R")[1].startswith("2L1")      # best lap still run 2, lap 1
    group = pipeline._ibt_group_for(con, exp.name)
    assert [len(g.laps) for g in group] == [3, 2]


def test_rebuild_skips_best_lap_file_when_its_ibt_is_gone(tmp_path):
    p1, p2 = tmp_path / "a.ibt", tmp_path / "b.ibt"
    write_ibt(p1, session_rows((37.0, 38.0, 39.0)))   # best lap lives in the file that gets deleted
    write_ibt(p2, session_rows((37.5, 39.0)))
    os.utime(p2, (p1.stat().st_mtime + 60,) * 2)
    con = db.connect(":memory:")
    inbox = tmp_path / "inbox"
    ibt_sync.import_files(con, [p1, p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    for x in inbox.iterdir():
        x.unlink()
    p1.unlink()
    ibt_sync.import_files(con, [p2], inbox_dir=str(inbox), driver_name="Me", log=_quiet)
    names = [x.name for x in inbox.iterdir()]
    assert any("Export" in n for n in names)
    assert not any(n.endswith(".csv.gz") for n in names)     # its telemetry was already written the first time
