"""Update helper: DB backup, swap, pip, smoke test, rollback, main. Offline, temp folders only."""
import json
import os
import sqlite3
from pathlib import Path

import pytest

from aar_lib import update_helper as uh
from aar_lib.update_helper import apply, backup_db, main, requirements_changed, restore, swap


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("create table t (a int)")
    con.execute("insert into t values (42)")
    con.commit()
    con.close()
    return path


@pytest.fixture
def app(tmp_path):
    a = tmp_path / "app"
    _write(a / "aar.py", "old aar")
    _write(a / "aar_lib" / "x.py", "old x")
    _write(a / "old_only.py", "old only")
    _write(a / "requirements.txt", "requests\n")
    _write(a / ".venv" / "keep", "venv")
    _write(a / "data" / "keep", "data")
    _write(a / "reports" / "r.html", "report")
    _write(a / "config.py", "SETTING = 1\n")
    _write(a / ".update" / "download.zip", "zip")
    return a


@pytest.fixture
def staged(app):
    s = app / ".update" / "staged"
    _write(s / "aar.py", "new aar")
    _write(s / "aar_lib" / "x.py", "new x")
    _write(s / "new_only.py", "new only")
    _write(s / "requirements.txt", "requests\n")
    return s


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "data"
    make_db(d / "aar.db")
    return d


class Recorder:
    """Fake run(): records argument lists, answers the smoke test with a given version."""

    def __init__(self, version="2.1.0", fail_on=None):
        self.calls = []
        self.version = version
        self.fail_on = fail_on

    def __call__(self, args):
        self.calls.append(list(args))
        if self.fail_on and self.fail_on in args:
            return 1, ""
        if "version" in args:
            return 0, self.version + "\n"
        return 0, ""


def _apply(app, data, run=None, wait_exit=lambda: True, to="2.1.0"):
    lines = []
    ok = apply(app, data, "2.0.0", to, run=run or Recorder(to), wait_exit=wait_exit, log=lines.append)
    return ok, lines


def test_swap_replaces_and_removes_deleted_files(app, staged, tmp_path):
    swap(app, staged, tmp_path / "backup")
    assert (app / "new_only.py").exists() and not (app / "old_only.py").exists()
    assert (app / ".venv" / "keep").exists() and (app / "data" / "keep").exists()
    assert (app / "aar.py").read_text() == "new aar"
    assert (app / "config.py").read_text() == "SETTING = 1\n"
    assert (app / "reports" / "r.html").exists()
    assert (tmp_path / "backup" / "old_only.py").exists()


def test_swap_clears_an_old_backup_first(app, staged, tmp_path):
    _write(tmp_path / "backup" / "stale.py")
    swap(app, staged, tmp_path / "backup")
    assert not (tmp_path / "backup" / "stale.py").exists()


def test_restore_puts_old_version_back(app, staged, tmp_path):
    swap(app, staged, tmp_path / "b"); restore(app, tmp_path / "b")
    assert (app / "old_only.py").exists() and not (app / "new_only.py").exists()
    assert (app / "aar.py").read_text() == "old aar"
    assert (app / "aar_lib" / "x.py").read_text() == "old x"
    assert (app / ".venv" / "keep").exists() and (app / "config.py").exists()


def test_restore_without_backup_deletes_nothing(app, tmp_path):
    with pytest.raises(Exception):
        restore(app, tmp_path / "missing")
    assert (app / "old_only.py").exists()


def test_backup_db_keeps_three(tmp_path):
    db = make_db(tmp_path / "aar.db")
    for v in ("2.1.0", "2.2.0", "2.3.0", "2.4.0"):
        backup_db(db, tmp_path / "backups", v)
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == [
        "aar-before-2.2.0.db", "aar-before-2.3.0.db", "aar-before-2.4.0.db"]
    con = sqlite3.connect(str(tmp_path / "backups" / "aar-before-2.4.0.db"))
    assert con.execute("select a from t").fetchone() == (42,)
    con.close()


def test_backup_db_without_db_returns_none(tmp_path):
    assert backup_db(tmp_path / "aar.db", tmp_path / "backups", "2.1.0") is None
    assert not (tmp_path / "aar.db").exists()


def test_requirements_changed(app, tmp_path):
    b = tmp_path / "b"
    assert requirements_changed(app, b) is True          # no old copy counts as changed
    _write(b / "requirements.txt", "requests\n")
    assert requirements_changed(app, b) is False
    _write(b / "requirements.txt", "requests\nnumpy\n")
    assert requirements_changed(app, b) is True


def test_pip_runs_only_when_requirements_change(app, staged, data):
    run = Recorder()
    ok, _ = _apply(app, data, run=run)
    assert ok is True
    assert not any("pip" in c for c in run.calls)
    assert any(c[-2:] == ["aar.py", "version"] for c in run.calls)


def test_pip_runs_when_requirements_differ(app, staged, data):
    _write(staged / "requirements.txt", "requests\nnumpy\n")
    run = Recorder()
    ok, _ = _apply(app, data, run=run)
    assert ok is True
    pip = [c for c in run.calls if "pip" in c]
    assert len(pip) == 1
    assert pip[0][1:] == ["-m", "pip", "install", "-r", "requirements.txt", "--quiet"]
    assert run.calls.index(pip[0]) < next(i for i, c in enumerate(run.calls) if "version" in c)


def test_success_cleans_staging_keeps_backup(app, staged, data):
    ok, _ = _apply(app, data)
    assert ok is True
    assert (app / "new_only.py").exists() and not (app / "old_only.py").exists()
    assert not (app / ".update" / "staged").exists()
    assert not (app / ".update" / "download.zip").exists()
    assert (app / ".update" / "backup" / "old_only.py").exists()
    assert (data / "backups" / "aar-before-2.1.0.db").exists()


def test_failed_smoke_test_rolls_back(app, staged, tmp_path):
    ok = apply(app, tmp_path / "data", "2.0.0", "2.1.0", run=lambda a: (1, "") if "version" in a else (0, ""),
               wait_exit=lambda: True, log=lambda m: None)
    assert ok is False and (app / "old_only.py").exists()
    assert not (app / "new_only.py").exists()
    assert (app / "aar.py").read_text() == "old aar"


def test_smoke_test_with_wrong_version_rolls_back(app, staged, data):
    ok, _ = _apply(app, data, run=Recorder(version="2.0.0"))
    assert ok is False and (app / "old_only.py").exists() and not (app / "new_only.py").exists()


def test_failed_pip_rolls_back(app, staged, data):
    _write(staged / "requirements.txt", "requests\nnumpy\n")
    ok, _ = _apply(app, data, run=Recorder(fail_on="pip"))
    assert ok is False and (app / "old_only.py").exists() and not (app / "new_only.py").exists()


def test_run_that_raises_rolls_back(app, staged, data):
    def boom(args):
        raise OSError("python missing")
    ok, _ = _apply(app, data, run=boom)
    assert ok is False and (app / "old_only.py").exists() and not (app / "new_only.py").exists()


def test_app_that_never_exits_changes_nothing(app, staged, data):
    run = Recorder()
    ok, _ = _apply(app, data, run=run, wait_exit=lambda: False)
    assert ok is False and (app / "old_only.py").exists()
    assert not (app / "new_only.py").exists()
    assert run.calls == []
    assert not (data / "backups").exists()
    assert (app / ".update" / "staged" / "new_only.py").exists()


def test_db_backup_failure_stops_before_swap(app, staged, tmp_path):
    data = tmp_path / "data"
    (data / "aar.db").mkdir(parents=True)        # a directory where the DB should be
    run = Recorder()
    ok, lines = _apply(app, data, run=run)
    assert ok is False
    assert (app / "old_only.py").exists() and not (app / "new_only.py").exists()
    assert not (app / ".update" / "backup").exists()
    assert run.calls == []
    assert lines


def test_missing_staged_changes_nothing(app, data):
    ok, _ = _apply(app, data)
    assert ok is False and (app / "old_only.py").exists()


def test_copy_failure_rolls_back(app, staged, data, monkeypatch):
    real = uh._copy_item

    def flaky(src, dst):
        if src.name == "new_only.py":
            raise OSError("disk full")
        real(src, dst)
    monkeypatch.setattr(uh, "_copy_item", flaky)
    ok, _ = _apply(app, data)
    assert ok is False
    assert (app / "old_only.py").exists() and not (app / "new_only.py").exists()
    assert (app / "aar.py").read_text() == "old aar"


def test_move_failure_undoes_itself(app, staged, data, monkeypatch):
    real = uh._move

    def flaky(src, dst):
        if src.name == "old_only.py":
            raise PermissionError("file in use")
        real(src, dst)
    monkeypatch.setattr(uh, "_move", flaky)
    ok, _ = _apply(app, data)
    assert ok is False
    for name in ("aar.py", "old_only.py", "requirements.txt"):
        assert (app / name).exists()
    assert (app / "aar_lib" / "x.py").read_text() == "old x"
    assert not (app / "new_only.py").exists()


def test_old_backup_that_cannot_be_cleared_changes_nothing(app, staged, data, monkeypatch):
    _write(app / ".update" / "backup" / "older.py")
    real = uh._remove

    def stuck(path):
        if Path(path).name == "backup":
            raise PermissionError("in use")
        real(path)
    monkeypatch.setattr(uh, "_remove", stuck)
    ok, _ = _apply(app, data)
    assert ok is False
    assert (app / "old_only.py").exists() and (app / "aar.py").read_text() == "old aar"
    assert (app / ".update" / "backup" / "older.py").exists()


def test_wait_for_exit_times_out_on_lock(tmp_path):
    lock = _write(tmp_path / "watch.lock", "456")          # held by a live watcher (pid 456)
    clock = [0.0]
    ok = uh.wait_for_exit(123, lock, alive=lambda pid: pid == 456,
                          sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
    assert ok is False and clock[0] >= 30


@pytest.mark.parametrize("content", ["456", "", "garbage"])
def test_wait_for_exit_ignores_stale_lock(tmp_path, content):
    """A lock left by a crash or a Windows shutdown (dead pid, empty or unreadable) does not block."""
    lock = _write(tmp_path / "watch.lock", content)
    clock = [0.0]
    ok = uh.wait_for_exit(123, lock, alive=lambda pid: False,
                          sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
    assert ok is True and clock[0] == 0.0


def test_lock_pid_parses_like_the_watcher(tmp_path):
    assert uh.lock_pid(tmp_path / "missing.lock") == 0
    assert uh.lock_pid(_write(tmp_path / "a.lock", " 789\n")) == 789
    assert uh.lock_pid(_write(tmp_path / "b.lock", "")) == 0
    assert uh.lock_pid(_write(tmp_path / "c.lock", "x1")) == 0


def test_wait_for_exit_times_out_on_pid(tmp_path):
    clock = [0.0]
    ok = uh.wait_for_exit(123, tmp_path / "watch.lock", alive=lambda pid: True,
                          sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
    assert ok is False and 60 <= clock[0] < 61


def test_wait_for_exit_succeeds(tmp_path):
    states = iter([True, True, False])
    ok = uh.wait_for_exit(123, tmp_path / "watch.lock", alive=lambda pid: next(states), sleep=lambda s: None,
                          clock=lambda: 0.0)
    assert ok is True


def test_venv_python_falls_back(tmp_path):
    import sys
    assert uh.venv_python(tmp_path) == sys.executable


def test_main_merges_result_and_relaunches(app, staged, data):
    (data / "update.json").write_text(json.dumps({"latest": "2.1.0", "checked_at": 5}), encoding="utf-8")
    launched = []
    rc = main(["--app", str(app), "--data", str(data), "--pid", "999", "--from", "2.0.0", "--to", "2.1.0"],
              run=Recorder(), wait_exit=lambda: True, launch=launched.append)
    assert rc == 0
    state = json.loads((data / "update.json").read_text(encoding="utf-8"))
    assert state["latest"] == "2.1.0" and state["checked_at"] == 5
    res = state["last_result"]
    assert res["ok"] is True and res["from"] == "2.0.0" and res["to"] == "2.1.0" and res["error"] is None
    assert isinstance(res["at"], (int, float))
    assert launched == [app]
    log = (data / "update.log").read_text(encoding="utf-8")
    assert "2.1.0" in log and log.splitlines()[0][:4].isdigit()


def test_main_failure_records_error_and_relaunches_old(app, staged, data):
    (data / "update.json").write_text("{half writ", encoding="utf-8")
    launched = []
    rc = main(["--app", str(app), "--data", str(data), "--pid", "999", "--from", "2.0.0", "--to", "2.1.0"],
              run=Recorder(version="9.9.9"), wait_exit=lambda: True, launch=launched.append)
    assert rc == 1
    res = json.loads((data / "update.json").read_text(encoding="utf-8"))["last_result"]
    assert res["ok"] is False and res["error"]
    assert launched == [app] and (app / "old_only.py").exists()


def test_main_never_raises(app, data):
    def bad_launch(a):
        raise OSError("no pythonw")
    def bad_wait():
        raise RuntimeError("ctypes broke")
    rc = main(["--app", str(app), "--data", str(data), "--pid", "1", "--from", "2.0.0", "--to", "2.1.0"],
              run=Recorder(), wait_exit=bad_wait, launch=bad_launch)
    assert rc == 1 and (app / "old_only.py").exists()


# ---------------------------------------------------------------- review fixes: atomic moves, fault tolerance

@pytest.fixture
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(uh, "RETRY_DELAY_S", 0)


def test_folder_move_failure_keeps_every_old_file(app, staged, data, monkeypatch, no_retry_delay):
    real = os.replace

    def flaky(src, dst):
        if Path(src).name == "aar_lib" and Path(dst).parent.name == "backup":
            raise PermissionError("a file inside is held open")
        real(src, dst)
    monkeypatch.setattr(uh.os, "replace", flaky)
    ok, lines = _apply(app, data)
    assert ok is False
    assert (app / "aar_lib" / "x.py").read_text() == "old x"
    for name, text in (("aar.py", "old aar"), ("old_only.py", "old only"), ("requirements.txt", "requests\n")):
        assert (app / name).read_text() == text
    assert not (app / "new_only.py").exists()
    assert not any(uh.ROLLBACK_FAILED in line for line in lines)


def test_swap_moves_are_renames_not_copies(app, staged, tmp_path, monkeypatch):
    def no_copy(*a, **k):
        raise AssertionError("swap must not copy the old files")
    monkeypatch.setattr(uh.shutil, "move", no_copy)
    swap(app, staged, tmp_path / "b")
    restore(app, tmp_path / "b")
    assert (app / "old_only.py").exists()


def test_undo_failure_never_calls_restore(app, staged, data, monkeypatch, no_retry_delay):
    real = os.replace

    def flaky(src, dst):
        src, dst = Path(src), Path(dst)
        if src.name == "old_only.py" and dst.parent.name == "backup":
            raise PermissionError("in use")
        if src.name == "aar.py" and src.parent.name == "backup":
            raise PermissionError("undo blocked")
        real(src, dst)
    monkeypatch.setattr(uh.os, "replace", flaky)
    called = []
    monkeypatch.setattr(uh, "restore", lambda *a: called.append(a))
    lines = []
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", Recorder(), lambda: True, lines.append)
    assert ok is False and called == []
    assert uh.ROLLBACK_FAILED in error and "backup" in error
    assert (app / ".update" / "backup" / "aar.py").read_text() == "old aar"
    assert (app / "old_only.py").exists()
    assert not (app / "new_only.py").exists()


def test_restore_continues_past_a_locked_item(app, staged, tmp_path, monkeypatch, no_retry_delay):
    b = tmp_path / "b"
    swap(app, staged, b)
    real = uh._remove

    def locked(path):
        if Path(path) == app / "aar_lib":
            raise PermissionError("antivirus has it")
        real(path)
    monkeypatch.setattr(uh, "_remove", locked)
    with pytest.raises(uh.RestoreIncomplete) as exc:
        restore(app, b)
    assert "aar_lib" in str(exc.value)
    assert (app / "aar.py").read_text() == "old aar"
    assert (app / "old_only.py").exists() and (app / "requirements.txt").exists()
    assert not (app / "new_only.py").exists()
    assert (b / "aar_lib" / "x.py").read_text() == "old x"


def test_restore_retries_a_briefly_locked_item(app, staged, tmp_path, monkeypatch, no_retry_delay):
    b = tmp_path / "b"
    swap(app, staged, b)
    real = uh._remove
    tries = []

    def briefly(path):
        if Path(path) == app / "aar_lib" and len(tries) < 2:
            tries.append(1)
            raise PermissionError("busy")
        real(path)
    monkeypatch.setattr(uh, "_remove", briefly)
    restore(app, b)
    assert (app / "aar_lib" / "x.py").read_text() == "old x" and len(tries) == 2


def test_failed_restore_reports_rollback_failed(app, staged, data, monkeypatch, no_retry_delay):
    real = uh._remove

    def locked(path):
        if Path(path) == app / "aar_lib":
            raise PermissionError("antivirus has it")
        real(path)
    monkeypatch.setattr(uh, "_remove", locked)
    lines = []
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", Recorder(version="9.9.9"), lambda: True,
                                lines.append)
    assert ok is False and uh.ROLLBACK_FAILED in error and str(app / ".update" / "backup") in error
    assert any(uh.ROLLBACK_FAILED in line for line in lines)


def test_next_update_refuses_after_failed_rollback(app, staged, data):
    _write(app / ".update" / "backup" / "aar_lib" / "x.py", "stranded old x")
    (data / "update.json").write_text(json.dumps(
        {"last_result": {"ok": False, "error": "smoke test failed; ROLLBACK FAILED (...)"}}), encoding="utf-8")
    run = Recorder()
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", run, lambda: True, lambda m: None)
    assert ok is False and uh.ROLLBACK_FAILED in error
    assert (app / ".update" / "backup" / "aar_lib" / "x.py").read_text() == "stranded old x"
    assert run.calls == [] and (app / "old_only.py").exists() and not (app / "new_only.py").exists()


def test_next_update_proceeds_once_backup_was_emptied(app, staged, data):
    (app / ".update" / "backup").mkdir(parents=True)
    (data / "update.json").write_text(json.dumps(
        {"last_result": {"ok": False, "error": "ROLLBACK FAILED (...)"}}), encoding="utf-8")
    ok, _ = _apply(app, data)
    assert ok is True and (app / "new_only.py").exists()


def test_main_bad_arguments_still_relaunches(capsys):
    launched = []
    rc = main(["--app", "only"], run=Recorder(), wait_exit=lambda: True, launch=launched.append)
    assert rc == 2
    assert launched == [Path(uh.__file__).resolve().parents[1]]
    assert "bad arguments" in capsys.readouterr().err


def _rollback_failed_state(data, version_from="2.0.0"):
    (data / "update.json").write_text(json.dumps(
        {"last_result": {"ok": False, "from": version_from, "to": "2.1.0",
                         "error": "smoke test failed; ROLLBACK FAILED (...)"}}), encoding="utf-8")


def test_rollback_failed_self_heals_when_old_version_is_back(app, staged, data):
    """The friend copied the backup back by hand but left .update/backup: the old version is in place."""
    _write(app / "aar_lib" / "version.py", 'VERSION = "2.0.0"\n')
    _write(app / ".update" / "backup" / "aar_lib" / "x.py", "old x copy")
    _write(app / ".update" / "backup" / "aar.py", "old aar copy")
    _rollback_failed_state(data)
    lines = []
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", Recorder(), lambda: True, lines.append)
    assert ok is True and error is None and (app / "new_only.py").exists()
    assert any("old version 2.0.0 is back" in line for line in lines)


def test_rollback_failed_still_refuses_when_other_version_in_place(app, staged, data):
    _write(app / "aar_lib" / "version.py", 'VERSION = "2.1.0"\n')
    _write(app / ".update" / "backup" / "aar_lib" / "x.py", "stranded old x")
    _rollback_failed_state(data)
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", Recorder(), lambda: True, lambda m: None)
    assert ok is False and uh.ROLLBACK_FAILED in error
    assert (app / ".update" / "backup" / "aar_lib" / "x.py").read_text() == "stranded old x"


def test_rollback_failed_still_refuses_when_backup_item_is_missing_from_app(app, staged, data):
    """version.py is back but an old file exists only in the backup: it is not safe to clear."""
    _write(app / "aar_lib" / "version.py", 'VERSION = "2.0.0"\n')
    _write(app / ".update" / "backup" / "only_in_backup.py", "stranded")
    _rollback_failed_state(data)
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", Recorder(), lambda: True, lambda m: None)
    assert ok is False and uh.ROLLBACK_FAILED in error
    assert (app / ".update" / "backup" / "only_in_backup.py").exists()


def test_success_removes_launch_attempt_markers(app, staged, data):
    _write(app / ".update" / "attempted-2.1.0", "")
    _write(app / ".update" / "attempted-2.0.5", "")
    ok, _ = _apply(app, data)
    assert ok is True and not list((app / ".update").glob("attempted-*"))


def test_failure_keeps_launch_attempt_marker(app, staged, data):
    _write(app / ".update" / "attempted-2.1.0", "")
    ok, _ = _apply(app, data, run=Recorder(fail_on="version"))
    assert ok is False and (app / ".update" / "attempted-2.1.0").exists()
