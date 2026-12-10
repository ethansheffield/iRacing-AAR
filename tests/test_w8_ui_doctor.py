import sqlite3

from aar_lib import doctor
from aar_lib.ui import StatusModel


def test_status_headlines():
    m = StatusModel()
    m.update("idle", {"detection": True})
    assert m.headline()[0].startswith("Watching")
    m.update("waiting", {"sync_at": 1000 + 75})
    assert m.headline(now=1000)[0].endswith("1:15")
    m.update("syncing", {"reason": "session"})
    assert m.last_sync is not None
    m.update("ready", {"report": "r/x.html"})
    assert m.last_report == "r/x.html" and m.headline()[0] == "Report ready"
    m.update("error", {"message": "No new laps"})
    assert m.headline()[0] == "No new laps"


def test_doctor_offline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.py").write_text("# test")
    cfg = {"G61_TOKEN": "x", "MY_DRIVER_NAME": "Me", "INBOX_DIR": "data/inbox", "PROCESSED_DIR": "data/processed",
           "TRACKS_DIR": "data/tracks", "REPORTS_DIR": "reports", "DB_PATH": "data/aar.db",
           "G61_DAILY_REQUEST_BUDGET": 150, "G61_BASE_URL": "x"}
    (tmp_path / "data").mkdir()
    sqlite3.connect("data/aar.db").close()
    res = {name: status for status, name, _ in doctor.run(cfg, online=False)}
    assert res["Settings"] == "PASS" and res["Folders"] == "PASS" and res["Database"] == "PASS"
    assert "Garage 61 API" not in res           # offline means zero API calls
    (tmp_path / "data" / "failed").mkdir()
    (tmp_path / "data" / "failed" / "x.csv").write_text("a")
    res = {name: status for status, name, _ in doctor.run(cfg, online=False)}
    assert res["Inbox"] == "WARN"
