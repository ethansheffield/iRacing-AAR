"""Replays real Garage 61 responses saved by `python aar.py check-api` (data/api-samples/*.json).

Run on your PC after check-api:  .venv\\Scripts\\python.exe -m pytest tests/test_api_replay.py -v
Skipped automatically when no samples exist (for example in a fresh checkout).
"""
import json
from pathlib import Path

import pytest

from aar_lib import sync
from aar_lib.g61_api import seconds
from aar_lib.session import build_session

SAMPLES = sorted(Path("data/api-samples").glob("event_*.json"))
pytestmark = pytest.mark.skipif(not SAMPLES, reason="no saved API samples; run: python aar.py check-api")


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_real_event_builds_a_session(path, tmp_path):
    ev = json.loads(path.read_text(encoding="utf-8"))
    me = json.loads(Path("data/api-samples/me.json").read_text(encoding="utf-8"))
    laps = [l for l in ev.get("laps", []) if (l.get("driver") or {}).get("id") in (me.get("id"), None)]
    if not laps:
        pytest.skip("no laps of yours in this event")
    times = [seconds(l["lapTime"]) for l in laps if l.get("lapTime")]
    assert all(20 < t < 3600 for t in times), f"lap time units look wrong: {times[:5]}"
    out = tmp_path / "Garage 61 - Practice - Export - 2026-01-01-00-00-00.csv"
    sync.write_export(out, sync.export_rows(laps, "Me"))
    s = build_session(out)
    assert s["stats"]["best_lap_s"] == pytest.approx(min(t for t in times if t > 20), rel=0.2)
