from aar_lib import watch
from tests.test_w5_sync_watch import FakeIR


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
