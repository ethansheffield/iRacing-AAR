import json
from pathlib import Path

import pytest

from aar_lib import db, g61_api, sync, watch
from aar_lib.loaders import parse_g61_filename
from aar_lib.session import build_session


class FakeResp:
    def __init__(self, status=200, body=None, raw=b"", headers=None):
        self.status_code, self._body, self.content, self.headers = status, body, raw, headers or {}
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeHTTP:
    """Routes GET paths to canned responses. A list value is consumed in order."""

    def __init__(self, routes):
        self.routes, self.headers, self.calls = routes, {}, []

    def get(self, url, params=None, timeout=None):
        path = url.split("/api/v1", 1)[1]
        self.calls.append(path)
        r = self.routes[path]
        return r.pop(0) if isinstance(r, list) else r


def lap(i, t, run=1, clean=True, pit_out=False, sectors=(30.0, 30.0, 30.0), driver_id="me"):
    return {"id": f"L{i}", "driver": {"id": driver_id, "firstName": "Ethan", "lastName": "Sheffield"},
            "car": {"id": 1, "name": "Chevrolet Corvette Z06 GT3.R"},
            "track": {"id": 2, "name": "Daytona International Speedway", "variant": "Road Course"},
            "session": 0, "sessionType": 1, "run": run, "lapNumber": i, "lapTime": t,
            "startTime": f"2026-12-10T18:{20 + i:02d}:00Z", "clean": clean, "pitIn": False, "pitOut": pit_out,
            "incomplete": False, "missing": False, "trackTemp": 45, "airTemp": 24, "canViewTelemetry": True,
            "sectors": [{"sectorTime": s, "incomplete": False} for s in sectors]}


def test_429_retry_and_request_cap(monkeypatch):
    monkeypatch.setattr(g61_api.time, "sleep", lambda s: None)
    http = FakeHTTP({"/me": [FakeResp(429, headers={"Retry-After": "1"}), FakeResp(200, {"id": "me"})]})
    api = g61_api.G61("tok", session=http, log=lambda *a: None)
    assert api.me()["id"] == "me" and api.used == 2
    api.max_requests = 2
    with pytest.raises(g61_api.G61Error):
        api.me()


def test_ms_or_seconds():
    assert g61_api.seconds(106168) == pytest.approx(106.168)
    assert g61_api.seconds(106.168) == pytest.approx(106.168)


def test_sync_writes_export_and_best_lap(tmp_path, monkeypatch):
    monkeypatch.setattr(g61_api.time, "sleep", lambda s: None)
    laps = [lap(0, 131.9, clean=False, pit_out=True, sectors=(40, 40, 51.9)),
            lap(1, 90.0), lap(2, 89.5, sectors=(29.8, 29.9, 29.8)), lap(3, 90.4),
            lap(4, 88.0, sectors=(29, 29, 30), driver_id="someone-else")]
    http = FakeHTTP({
        "/me": FakeResp(200, {"id": "me", "firstName": "Ethan", "lastName": "Sheffield"}),
        "/events": FakeResp(200, {"items": [{"id": "E1", "lapCount": 5, "startedAt": "2026-12-10T18:20:00Z"}], "total": 1}),
        "/events/E1": FakeResp(200, {"id": "E1", "laps": laps, "sessions": [{"id": 0, "sessionType": 1}]}),
        "/laps/L2/csv": FakeResp(200, raw=b"Speed,LapDistPct\n1,0.1\n"),
        "/laps/R1": FakeResp(403, {"error": "nope"}),
    })
    monkeypatch.setattr(sync, "G61", lambda *a, **k: g61_api.G61("tok", session=http, log=lambda *x: None))
    con = db.connect(":memory:")
    files = sync.sync(con, token="tok", inbox_dir=str(tmp_path), base_url="x", days=7, max_requests=50,
                      reference_lap_ids=["R1"], log=lambda *a: None)
    names = sorted(p.name for p in files)
    assert any(n.startswith("Garage 61 - Practice - Export - 2026-12-10-18-20-00") for n in names)
    lapfile = next(p for p in files if "L2" in p.name)
    meta = parse_g61_filename(lapfile)
    assert meta["kind"] == "lap" and meta["driver"] == "Ethan Sheffield"
    assert meta["track"] == "Daytona International Speedway Road Course" and meta["lap_time_s"] == pytest.approx(89.5)
    exp = next(p for p in files if "Export" in p.name)
    s = build_session(exp)
    assert s["stats"]["valid_clean_laps"] == 3                      # other driver and out lap excluded
    assert s["stats"]["theoretical_best_s"] == pytest.approx(29.8 + 29.9 + 29.8)
    # second sync: event unchanged, nothing new
    http.routes["/me"] = FakeResp(200, {"id": "me"})
    again = sync.sync(con, token="tok", inbox_dir=str(tmp_path), base_url="x", days=7, max_requests=50,
                      log=lambda *a: None)
    assert again == []


def test_windows_safe_names():
    assert ":" not in sync.safe("Car: Special/Edition")
    assert " - " not in sync.safe("Track - Variant")


class FakeIR:
    def __init__(self, timeline):
        self.timeline = timeline
        self.available = True

    def driving(self):
        return self.timeline.pop(0) if self.timeline else False


def test_watch_syncs_after_leaving(tmp_path, monkeypatch):
    t = {"now": 0.0}
    timeline = [True] * 5 + [False] * 400
    monkeypatch.setattr(watch, "IRacingState", lambda log: FakeIR(timeline))
    opened, synced = [], []
    monkeypatch.setattr(watch.webbrowser, "open", lambda u: opened.append(u))
    report = tmp_path / "r.html"
    report.write_text("x")

    def do_sync():
        synced.append(t["now"])
        return 2

    def sleep(s):
        t["now"] += s

    cfg = watch.WatchCfg(sync_delay_s=90, lock_file=str(tmp_path / "l"), stop_file=str(tmp_path / "s"))
    watch.run_watch(cfg, do_sync, lambda: [report], str(tmp_path / "inbox"), log=lambda *a: None,
                    sleep=sleep, clock=lambda: t["now"], max_loops=200)
    assert synced and 5 + watch.LEAVE_GRACE_S + 90 <= synced[0] <= 5 + watch.LEAVE_GRACE_S + 92
    assert opened and opened[0].endswith("r.html")


def test_missing_flag_does_not_reject_lap():
    l = lap(1, 90.0)
    l["missing"] = True
    row = sync.export_rows([l], "Ethan Sheffield")[0]
    assert row["Sector 3"] == 30.0


def test_bad_export_does_not_block_other_files(tmp_path):
    from aar_lib import pipeline
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "Garage 61 - Practice - Export - 2026-12-10-18-00-00.csv").write_text(
        "Run,Lap,Lap time,Started at,Driver,Clean,Pit in,Pit out,Track temp,Air temperature,Sector 1\n"
        "1,0,120,2026-12-10T18:00:00Z,Me,0,0,1,30,20,40\n")
    good = inbox / "Garage 61 - Practice - Export - 2026-12-10-19-00-00.csv"
    good.write_text(
        "Run,Lap,Lap time,Started at,Driver,Clean,Pit in,Pit out,Track temp,Air temperature,Sector 1\n"
        "1,1,90,2026-12-10T19:00:00Z,Me,1,0,0,30,20,90\n1,2,91,2026-12-10T19:02:00Z,Me,1,0,0,30,20,91\n")
    cfg = pipeline.Cfg(my_driver_name="Me", inbox_dir=str(inbox), processed_dir=str(tmp_path / "data" / "processed"),
                       tracks_dir=str(tmp_path / "t"), reports_dir=str(tmp_path / "r"), db_path=str(tmp_path / "a.db"))
    out = pipeline.run(cfg, log=lambda *a: None)
    assert len(out) == 1
    assert not any(inbox.glob("*.csv"))
    assert any((tmp_path / "data" / "failed").rglob("*18-00-00*.csv"))
