from datetime import datetime, timedelta, timezone

import pytest

from aar_lib import db, g61_api, sync, watch
from tests.test_w5_sync_watch import FakeHTTP, FakeIR, FakeResp


def _run(tmp_path, monkeypatch, timeline, loops, do_sync, **cfgkw):
    t = {"now": 0.0}
    monkeypatch.setattr(watch, "IRacingState", lambda log: FakeIR(timeline))
    states = []

    def sleep(s):
        t["now"] += s

    cfg = watch.WatchCfg(sync_delay_s=90, lock_file=str(tmp_path / "l"), stop_file=str(tmp_path / "s"), **cfgkw)
    watch.run_watch(cfg, lambda: do_sync(t["now"]), lambda: [], str(tmp_path / "inbox"), log=lambda *a: None,
                    sleep=sleep, clock=lambda: t["now"], max_loops=loops,
                    on_state=lambda n, i: states.append((n, dict(i), t["now"])))
    return states


def test_watcher_back_on_track_after_garage(tmp_path, monkeypatch):
    synced = []
    timeline = [True] * 5 + [False] * (watch.LEAVE_GRACE_S + 5) + [True] * 300
    states = _run(tmp_path, monkeypatch, timeline, 300, lambda now: synced.append(now) or 0)
    assert synced == []
    names = [s[0] for s in states]
    assert names[-1] == "stopped"
    assert names[-2] == "driving"
    assert "error" not in names


def _no_laps_message(tmp_path, monkeypatch, g61_sync):
    timeline = [True] * 5 + [False] * 2000
    states = _run(tmp_path, monkeypatch, timeline, 1500, lambda now: 0, g61_sync=g61_sync)
    errors = [i["message"] for n, i, _ in states if n == "error"]
    assert errors, "watcher never reported the no-laps case"
    return errors[0]


def test_no_new_laps_message_without_g61(tmp_path, monkeypatch):
    assert "Garage 61" not in _no_laps_message(tmp_path, monkeypatch, False)
    assert "Garage 61 agent" in _no_laps_message(tmp_path, monkeypatch, True)


class _EventsHTTP(FakeHTTP):
    """/events honors the `after` parameter like the real API, so a narrower lookback hides events."""

    def get(self, url, params=None, timeout=None):
        if url.endswith("/events"):
            self.calls.append("/events")
            after = datetime.fromisoformat(params["after"].replace("Z", "+00:00"))
            items = [e for e in self.events if datetime.fromisoformat(e["startedAt"]) > after]
            return FakeResp(200, {"items": items, "total": len(items)})
        return super().get(url, params, timeout)


def test_partial_sync_relists_skipped_events(tmp_path, monkeypatch):
    monkeypatch.setattr(g61_api.time, "sleep", lambda s: None)
    base = datetime.now(timezone.utc) - timedelta(days=3)
    events = [{"id": f"E{i:02d}", "lapCount": 1, "startedAt": (base + timedelta(minutes=i)).isoformat()}
              for i in range(40)]
    routes = {"/me": FakeResp(200, {"id": "me", "firstName": "E", "lastName": "S"})}
    routes.update({f"/events/{e['id']}": FakeResp(200, {"id": e["id"], "laps": [], "sessions": []}) for e in events})
    http = _EventsHTTP(routes)
    http.events = events
    monkeypatch.setattr(sync, "G61", lambda *a, **k: g61_api.G61(
        "tok", session=http, log=lambda *x: None, max_requests=k.get("max_requests"), spend=k.get("spend")))
    con = db.connect(":memory:")

    def run(cap):
        return sync.sync(con, token="t", inbox_dir=str(tmp_path), base_url="x", days=7, max_requests=cap,
                         log=lambda *a: None)

    with pytest.raises(g61_api.G61Error):
        run(25)                                     # me + list + 23 events, then the cap stops it
    assert len(http.calls) - http.calls.count("/me") - http.calls.count("/events") == 23
    http.calls.clear()
    run(50)
    detail = [c for c in http.calls if c.startswith("/events/")]
    assert detail == [f"/events/E{i:02d}" for i in range(23, 40)]       # the 17 skipped events, nothing repeated
