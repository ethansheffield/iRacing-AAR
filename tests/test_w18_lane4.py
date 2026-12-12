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


def _no_laps_message(tmp_path, monkeypatch, g61_sync):
    timeline = [True] * 5 + [False] * 2000
    states = _run(tmp_path, monkeypatch, timeline, 1500, lambda now: 0, g61_sync=g61_sync)
    errors = [i["message"] for n, i, _ in states if n == "error"]
    assert errors, "watcher never reported the no-laps case"
    return errors[0]


def test_no_new_laps_message_without_g61(tmp_path, monkeypatch):
    assert "Garage 61" not in _no_laps_message(tmp_path, monkeypatch, False)
    assert "Garage 61 agent" in _no_laps_message(tmp_path, monkeypatch, True)
