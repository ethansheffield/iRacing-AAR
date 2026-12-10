"""Prototype that proved the lap-vs-reference approach. Reference only; W1 turns this into aar_lib.

Run: python prototype/analyze_prototype.py
"""
# ===== CONFIG =====
ME_CSV = "data/samples/me_best.csv"          # your lap CSV
REF_CSV = "data/samples/ref.csv"             # reference lap CSV
ME_LAP_TIME = 106.168                        # seconds
REF_LAP_TIME = 102.179                       # seconds
TRACK_LENGTH_M = 5729.0                      # replaced by GPS calc in W1
# ==================

import numpy as np
import pandas as pd
from scipy.signal import find_peaks


def load(path, lap_time):
    d = pd.read_csv(path)
    d = d.iloc[: d.LapDistPct.values.argmax() + 1].copy()  # drop wrapped tail row
    d["t"] = np.arange(len(d)) * lap_time / len(d)
    d["kph"] = d.Speed * 3.6
    return d


def main():
    me, ref = load(ME_CSV, ME_LAP_TIME), load(REF_CSV, REF_LAP_TIME)
    L = TRACK_LENGTH_M
    grid = np.linspace(0.001, 0.999, 4000)
    at = lambda d, c: np.interp(grid, d.LapDistPct, d[c])
    dt = at(me, "t") - at(ref, "t")
    sm, sr = at(me, "kph"), at(ref, "kph")
    bm, br, tm, tr = at(me, "Brake"), at(ref, "Brake"), at(me, "Throttle"), at(ref, "Throttle")
    step_m = (grid[1] - grid[0]) * L

    pk, _ = find_peaks(-sr, prominence=6, distance=40)
    rows = []
    for i, p in enumerate(pk):
        lo = pk[i - 1] if i > 0 else 0
        hi = pk[i + 1] if i + 1 < len(pk) else len(grid) - 1
        a, b = (lo + p) // 2, (p + hi) // 2

        def brake_pt(x):
            idx = np.where(x[a:p] > 0.1)[0]
            return grid[a + idx[0]] * L if len(idx) else np.nan

        def full_thr(x):
            idx = np.where(x[p:b] > 0.98)[0]
            return grid[p + idx[0]] * L if len(idx) else np.nan

        coast = lambda t_, b_: ((t_[a:b] < 0.05) & (b_[a:b] < 0.05)).sum() * step_m
        rows.append(dict(
            corner=i + 1, lap_pct=round(grid[p], 3), time_lost_s=round(dt[b] - dt[a], 3),
            min_me=round(sm[a:b].min()), min_ref=round(sr[a:b].min()),
            brake_diff_m=round(brake_pt(br) - brake_pt(bm)),
            throttle_late_m=round(full_thr(tm) - full_thr(tr)),
            peak_brake_me=round(bm[a:p].max(), 2), peak_brake_ref=round(br[a:p].max(), 2),
            coast_me=round(coast(tm, bm)), coast_ref=round(coast(tr, br)),
        ))
    print(pd.DataFrame(rows).to_string(index=False))
    print("gap", round(dt[-1], 3))


if __name__ == "__main__":
    main()
