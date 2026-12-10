"""Rate-limit behaviour, budgets and watcher quietness. See https://garage61.net/developer/rate-limits."""
import pytest

from aar_lib import db, g61_api, sync, watch
from tests.test_w5_sync_watch import FakeHTTP, FakeResp


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def client(http, clock, **kw):
    return g61_api.G61("tok", session=http, log=lambda *a: None, sleep=clock.sleep, clock=clock.now, **kw)


def test_requests_are_spaced_out():
    c = Clock()
    http = FakeHTTP({"/me": FakeResp(200, {"id": "me"})})
    api = client(http, c, min_interval_s=1.5)
    api.me()
    api.me()
    assert c.slept and c.slept[0] >= 1.5


def test_pauses_when_headers_say_bucket_is_empty_even_on_success():
    c = Clock()
    ok = FakeResp(200, {"id": "me"}, headers={"X-Ratelimit-Bucket-Remaining": "0", "Retry-After": "30"})
    http = FakeHTTP({"/me": [ok, FakeResp(200, {"id": "me"})]})
    api = client(http, c, min_interval_s=0)
    api.me()
    api.me()
    assert c.slept[0] >= 30
    assert api.headroom["bucket"] == 0


def test_429_uses_body_retry_after_and_jitter():
    c = Clock()
    limited = FakeResp(429, {"code": "rate_limited", "details": {"retryAfterSeconds": 97}})
    http = FakeHTTP({"/me": [limited, FakeResp(200, {"id": "me"})]})
    api = client(http, c, min_interval_s=0)
    assert api.me()["id"] == "me"
    assert 97 <= sum(c.slept) <= 97 + 2.5


def test_gives_up_after_three_429s():
    c = Clock()
    http = FakeHTTP({"/me": [FakeResp(429, headers={"Retry-After": "5"}) for _ in range(3)]})
    with pytest.raises(g61_api.G61Error):
        client(http, c, min_interval_s=0).me()
    assert len(http.calls) == 3


def test_daily_budget_is_enforced():
    con = db.connect(":memory:")
    con.executescript(sync.SYNC_SCHEMA)
    spend = sync.make_spender(con, budget=2)
    c = Clock()
    http = FakeHTTP({"/me": FakeResp(200, {"id": "me"})})
    api = client(http, c, min_interval_s=0, spend=spend)
    api.me()
    api.me()
    with pytest.raises(g61_api.G61Error, match="Daily API budget"):
        api.me()
    assert sync.requests_today(con) == 2


def test_identity_is_cached_between_syncs(tmp_path, monkeypatch):
    monkeypatch.setattr(g61_api.time, "sleep", lambda s: None)
    http = FakeHTTP({"/me": FakeResp(200, {"id": "me", "firstName": "E", "lastName": "S"}),
                     "/events": FakeResp(200, {"items": [], "total": 0})})
    monkeypatch.setattr(sync, "G61", lambda *a, **k: g61_api.G61("tok", session=http, log=lambda *x: None,
                                                                 spend=k.get("spend")))
    con = db.connect(":memory:")
    for _ in range(2):
        sync.sync(con, token="t", inbox_dir=str(tmp_path), base_url="x", days=7, max_requests=10, log=lambda *a: None)
    assert http.calls.count("/me") == 1
    assert http.calls.count("/events") == 2


class IdleIR:
    available = True

    def driving(self):
        return False


def test_watcher_never_polls_api_while_idle_with_iracing_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(watch, "IRacingState", lambda log: IdleIR())
    t = {"now": 0.0}
    calls = []
    cfg = watch.WatchCfg(poll_minutes=1, lock_file=str(tmp_path / "l"), stop_file=str(tmp_path / "s"))
    watch.run_watch(cfg, lambda: calls.append(1) or 0, lambda: [], str(tmp_path / "in"), log=lambda *a: None,
                    sleep=lambda s: t.__setitem__("now", t["now"] + s), clock=lambda: t["now"], max_loops=7200)
    assert calls == []          # two simulated hours idle, zero API calls
