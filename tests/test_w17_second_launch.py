"""A second launch while the app runs opens the running copy's window instead of a dead one."""
import os
from pathlib import Path

from aar_lib import app


def _setup(tmp_path, pid=None, url=None):
    if pid is not None:
        (tmp_path / "watch.lock").write_text(str(pid))
    if url is not None:
        (tmp_path / app.URL_FILE).write_text(url)
    return tmp_path


def test_no_lock_means_no_running_copy(tmp_path):
    assert app.running_copy_url(_setup(tmp_path), alive=lambda p: True) is None


def test_dead_lock_means_no_running_copy(tmp_path):
    d = _setup(tmp_path, pid=4242, url="http://127.0.0.1:5000/")
    assert app.running_copy_url(d, alive=lambda p: False) is None


def test_own_pid_is_not_another_copy(tmp_path):
    d = _setup(tmp_path, pid=os.getpid(), url="http://127.0.0.1:5000/")
    assert app.running_copy_url(d, alive=lambda p: True) is None


def test_live_copy_returns_its_url(tmp_path):
    d = _setup(tmp_path, pid=4242, url="http://127.0.0.1:5000/\n")
    assert app.running_copy_url(d, alive=lambda p: True) == "http://127.0.0.1:5000/"


def test_live_copy_without_url_returns_empty(tmp_path):
    # an older version that never wrote app.url, or `aar.py watch` without a window
    d = _setup(tmp_path, pid=4242)
    assert app.running_copy_url(d, alive=lambda p: True) == ""


def test_url_file_must_be_local(tmp_path):
    d = _setup(tmp_path, pid=4242, url="http://evil.example/")
    assert app.running_copy_url(d, alive=lambda p: True) == ""


def test_second_launch_opens_running_window(tmp_path):
    d = _setup(tmp_path, pid=4242, url="http://127.0.0.1:5000/")
    opened, notes = [], []
    handled = app.second_launch(d, open_window=opened.append, note=lambda t, b: notes.append(t),
                                alive=lambda p: True, log=lambda m: None)
    assert handled is True and opened == ["http://127.0.0.1:5000/"] and notes == []


def test_second_launch_without_url_notifies(tmp_path):
    d = _setup(tmp_path, pid=4242)
    opened, notes = [], []
    handled = app.second_launch(d, open_window=opened.append, note=lambda t, b: notes.append(t),
                                alive=lambda p: True, log=lambda m: None)
    assert handled is True and opened == [] and notes == ["iRacing AAR is already running"]


def test_first_launch_is_not_handled(tmp_path):
    handled = app.second_launch(_setup(tmp_path), open_window=lambda u: None, note=lambda t, b: None,
                                alive=lambda p: True, log=lambda m: None)
    assert handled is False


def test_url_file_written_and_removed_only_if_ours(tmp_path):
    app.write_url_file(tmp_path, "http://127.0.0.1:5000/")
    assert (tmp_path / app.URL_FILE).read_text() == "http://127.0.0.1:5000/"
    app.remove_url_file(tmp_path, "http://127.0.0.1:6000/")          # another copy's address: keep
    assert (tmp_path / app.URL_FILE).exists()
    app.remove_url_file(tmp_path, "http://127.0.0.1:5000/")
    assert not (tmp_path / app.URL_FILE).exists()
