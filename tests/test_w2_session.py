import pandas as pd
import pytest

from aar_lib.session import rejected_laps, session_stats, valid_laps


def export(rows):
    cols = ["Run", "Lap", "Lap time", "Started at", "Driver", "Clean", "Pit in", "Pit out", "Track temp",
            "Air temperature", "Sector 1", "Sector 2", "Sector 3"]
    d = pd.DataFrame(rows, columns=cols)
    d["Started at"] = pd.to_datetime(d["Started at"], utc=True)
    return d


BASE = "2026-12-10T00:00:00Z"


def lap(run, n, s1, s2, s3, clean=1, pin=0, pout=0, total=None):
    return [run, n, total if total is not None else s1 + s2 + s3, BASE, "Me", clean, pin, pout, 30, 20, s1, s2, s3]


@pytest.fixture
def sample():
    return export([
        lap(1, 0, 40, 40, 40, clean=0, pout=1),        # out lap
        lap(1, 1, 30.0, 30.0, 30.0),                  # 90.0
        lap(1, 2, 29.8, 30.2, 30.1),                  # 90.1
        lap(1, 3, 30.1, 29.9, 30.3),                  # 90.3
        lap(1, 4, 35, 35, 35),                        # 105 > 107% of 90
        lap(1, 5, 30, None, None, total=30),          # incomplete
        lap(1, 6, 25, 25, 25, clean=1),               # partial lap with all sectors (75 < 0.9 * median)
        lap(1, 7, 30, 30, 30, pin=1),                 # pit in
    ])


def test_rejection_reasons(sample):
    rej = rejected_laps(sample).set_index("Lap")["reason"]
    assert rej[0] == "out lap"
    assert rej[4].startswith("slower than 107")
    assert rej[5].startswith("incomplete")
    assert rej[6].startswith("partial")
    assert rej[7] == "pit in lap"
    assert list(valid_laps(sample)["Lap"]) == [1, 2, 3]


def test_theoretical_best(sample):
    st = session_stats(sample)
    assert st["best_lap_s"] == pytest.approx(90.0)
    assert st["theoretical_best_s"] == pytest.approx(29.8 + 29.9 + 30.0)
    assert st["on_the_table_s"] == pytest.approx(90.0 - 89.7)
    assert st["valid_clean_laps"] == 3


def test_partial_lap_with_cut_short_last_sector():
    # Real case 2026-12-10 session 2: lap ended in the pits but logged all sectors (S3 big mistake, S5 cut short).
    d = export([
        lap(1, 1, 30.0, 30.0, 30.0),
        lap(1, 2, 30.1, 30.0, 30.2),
        lap(1, 3, 30.0, 30.3, 30.1),
        lap(1, 4, 30.4, 42.0, 10.0),       # 82.4 total, only 0.92 of median so the lap-time rule misses it
    ])
    rej = rejected_laps(d).set_index("Lap")["reason"]
    assert rej[4].startswith("partial")
    assert session_stats(d)["best_lap_s"] == pytest.approx(90.0)


def test_no_clean_laps_falls_back_to_valid_laps():
    d = export([lap(1, 1, 30.0, 30.0, 30.0, clean=0), lap(1, 2, 30.2, 30.0, 30.1, clean=0)])
    st = session_stats(d)
    assert st["clean_basis"] is False and st["best_lap_s"] == pytest.approx(90.0)


def test_nothing_usable_says_why():
    d = export([lap(1, 0, 40, 40, 40, clean=0, pout=1)])
    with pytest.raises(ValueError, match="out lap"):
        session_stats(d)
