import sqlite3

import pytest

from aar_lib import doctor, updater


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.py").write_text("# test")
    (tmp_path / "data").mkdir()
    sqlite3.connect("data/aar.db").close()
    monkeypatch.setattr(updater, "RELEASE_PUBLIC_KEY_HEX", "11" * 32)   # a key is set (lane 6, #33)
    return {"G61_TOKEN": "", "MY_DRIVER_NAME": "Me", "INBOX_DIR": "data/inbox", "PROCESSED_DIR": "data/processed",
            "TRACKS_DIR": "data/tracks", "REPORTS_DIR": "reports", "DB_PATH": "data/aar.db",
            "G61_DAILY_REQUEST_BUDGET": 150, "G61_BASE_URL": "x", "DATA_DIR": str(tmp_path / "data"),
            "UPDATE_CHECK": True, "UPDATE_REPO": "o/r", "VERSION": "2.0.0"}


def _rows(cfg, online):
    return {name: (status, detail) for status, name, detail in doctor.run(cfg, online=online)}


def _fake(monkeypatch, **state):
    calls = []

    def fake(repo, current, cache_path, http, now, force=False):
        calls.append((repo, current, force, cache_path))
        return {"current": current, "latest": None, "newer": False, "required": False, "error": None, **state}
    monkeypatch.setattr(updater, "check", fake)
    return calls


def test_offline_has_no_updates_row(cfg, monkeypatch):
    calls = _fake(monkeypatch)
    assert "Updates" not in _rows(cfg, False)
    assert not calls


def test_update_check_off_has_no_row(cfg, monkeypatch):
    cfg["UPDATE_CHECK"] = False
    calls = _fake(monkeypatch)
    assert "Updates" not in _rows(cfg, True)
    assert not calls


def test_newer_passes(cfg, monkeypatch):
    calls = _fake(monkeypatch, latest="2.2.0", newer=True)
    assert _rows(cfg, True)["Updates"] == ("PASS", "on 2.0.0, latest 2.2.0")
    repo, current, force, path = calls[0]
    assert (repo, current, force) == ("o/r", "2.0.0", True)
    assert str(path).endswith("update.json")


def test_newer_required(cfg, monkeypatch):
    _fake(monkeypatch, latest="2.2.0", newer=True, required=True)
    assert _rows(cfg, True)["Updates"] == ("PASS", "on 2.0.0, latest 2.2.0 (required)")


def test_up_to_date(cfg, monkeypatch):
    _fake(monkeypatch, latest="2.0.0")
    assert _rows(cfg, True)["Updates"] == ("PASS", "up to date (2.0.0)")


def test_error_warns(cfg, monkeypatch):
    _fake(monkeypatch, error="timed out")
    assert _rows(cfg, True)["Updates"] == ("WARN", "could not reach GitHub: timed out")


def test_no_public_release_passes(cfg, monkeypatch):
    _fake(monkeypatch, error="no public release found")
    assert _rows(cfg, True)["Updates"] == ("PASS", "no public release yet")


def test_version_falls_back(cfg, monkeypatch):
    from aar_lib.version import VERSION
    del cfg["VERSION"]
    calls = _fake(monkeypatch)
    _rows(cfg, True)
    assert calls[0][1] == VERSION
