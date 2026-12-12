"""W6: one gap at the line, theoretical best that adds up, one meaning of 'typical lap', report file date."""
import pandas as pd
import pytest

from aar_lib import compare as cmp
from aar_lib import report
from aar_lib.pipeline import report_day
from aar_lib.session import (build_session, sector_table, session_stats, typical_lap_pick, typical_label)

from test_w1_compare import fake_lap


# ---- 1. the gap at the line is lap time minus lap time

def test_gap_is_lap_time_difference_not_trace_end(monkeypatch, tmp_path):
    me, ref = fake_lap(slow_window=(0.45, 0.55)), fake_lap()
    monkeypatch.setattr(cmp, "load_lap", lambda path, lt: me)
    monkeypatch.setattr(cmp, "load_lap_cached", lambda path, lt: ref)
    out = cmp.build_compare(tmp_path / "me.csv", tmp_path / "ref.csv", tracks_dir=tmp_path,
                            me_lap_time_s=101.234, ref_lap_time_s=100.0)
    s = out["summary"]
    assert s["gap_s"] == pytest.approx(1.234)
    assert s["trace_end_s"] != s["gap_s"]          # the trace end is a different number and is not shown as the gap
    ahead = cmp.build_compare(tmp_path / "me.csv", tmp_path / "ref.csv", tracks_dir=tmp_path,
                              me_lap_time_s=99.5, ref_lap_time_s=100.0)
    assert ahead["summary"]["gap_s"] == pytest.approx(-0.5)


# ---- 2 and 3. theoretical best

COLS = ["Run", "Lap", "Lap time", "Started at", "Driver", "Clean", "Pit in", "Pit out", "Track temp",
        "Air temperature", "Sector 1", "Sector 2", "Sector 3", "Sector 4", "Sector 5"]


def export(laps):
    rows = [[1, i, sum(s) if t is None else t, "2026-12-10T00:00:00Z", "Me", 1, 0, 0, 30, 20, *s]
            for i, (s, t) in enumerate(laps, start=1)]
    d = pd.DataFrame(rows, columns=COLS)
    d["Started at"] = pd.to_datetime(d["Started at"], utc=True)
    return d


def test_theoretical_matches_displayed_sectors():
    # best sectors 15.214 + 17.473 + 11.733 + 27.525 + 32.567 = 104.512; best lap 104.644
    d = export([([15.214, 17.800, 11.900, 27.700, 32.700], 105.314),
                ([15.400, 17.473, 11.733, 27.525, 32.700], 104.831),
                ([15.300, 17.600, 11.800, 27.800, 32.567], 105.067),
                ([15.300, 17.473, 11.779, 27.525, 32.567], 104.644)])
    st = session_stats(d)
    assert st["theoretical_best_s"] == pytest.approx(104.512, abs=1e-9)
    assert st["on_the_table_s"] == pytest.approx(0.132, abs=1e-9)
    shown = round(sum(r["best"] for r in sector_table(d)), 3)
    assert shown == pytest.approx(st["theoretical_best_s"], abs=1e-9)
    assert st["best_lap_s"] - st["theoretical_best_s"] == pytest.approx(st["on_the_table_s"], abs=1e-9)


def test_theoretical_never_slower_than_best_lap():
    # the lap time is a hair under the sum of its own rounded sectors (export rounding)
    d = export([([20.0004, 20.0004, 20.0004, 20.0004, 20.0004], 100.001),
                ([21.0, 21.0, 21.0, 21.0, 21.0], 105.0)])
    st = session_stats(d)
    assert st["theoretical_best_s"] <= st["best_lap_s"]
    assert st["on_the_table_s"] >= 0


# ---- 4. one typical lap

def pts(*times, settled=True, status="clean"):
    return [{"x": i + 1, "t": t, "status": status, "settled": settled, "reason": "", "label": f"Lap {i + 1}"}
            for i, t in enumerate(times)]


def test_typical_lap_is_median_settled_clean_lap_without_best():
    points = pts(100.0, 101.0, 102.0, 103.0, 104.0)
    typ = typical_lap_pick(points, 100.0)
    assert typ["t"] == 103.0                        # median of 101, 102, 103, 104 at index 2 (a real lap)
    warm = pts(100.0, 101.0, 102.0, 109.0)
    warm[3]["settled"] = False
    assert typical_lap_pick(warm, 100.0)["t"] == 102.0   # warm-up laps are not typical
    assert typical_lap_pick(pts(100.0), 100.0) is None
    assert typical_label("R2 L5") == "run 2 lap 5"
    assert typical_label("Lap 5") == "lap 5"


def test_session_card_and_compare_use_the_same_typical_lap(tmp_path):
    laps = [([20.0, 20.0, 20.0, 20.0, 20.0], 100.0 + 0.5 * i) for i in range(8)]
    path = tmp_path / "export.csv"
    d = export(laps)
    d["Started at"] = d["Started at"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    d.to_csv(path, index=False)
    sess = build_session(path)
    card = sess["typical_lap"]
    pick = typical_lap_pick(sess["chart"]["points"], sess["stats"]["best_lap_s"])
    assert card["lap_time_s"] == pick["t"]
    assert card["label"] == typical_label(pick["label"])


def test_glossary_typical_says_lap_and_sector():
    assert "median clean lap" in report.GLOSSARY["typical"]
    assert "typical_sector" in report.GLOSSARY


# ---- 6. braking filter reasons

def test_left_out_reasons_skip_validity_reasons():
    rej = [{"reason": "out lap"}, {"reason": "warm-up lap"}, {"reason": "warm-up lap"},
           {"reason": "off track"}, {"reason": "pit in lap"}]
    assert report.left_out_reasons(rej) == ["2 warm-up lap", "1 off track"]


# ---- 7. report file name always starts with a date

def test_report_day_falls_back_to_created_at():
    assert report_day({"started_at": "2026-12-10T10:00:00+00:00", "created_at": "2026-12-11 01:00"}) == "2026-12-10"
    assert report_day({"started_at": "", "created_at": "2026-12-11 01:00:00"}) == "2026-12-11"
    assert report_day({"started_at": None, "created_at": None})[:2] == "20"
