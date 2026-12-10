"""Garage 61 session export: filtering, session stats, stint stats, report section."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

SECTOR_PREFIX = "Sector "


def load_session_export(path: str | Path) -> pd.DataFrame:
    d = pd.read_csv(path)
    d.columns = [c.strip() for c in d.columns]
    for c in ["Lap time", "Track temp", "Air temperature", "Fuel level", "Fuel used"] + sector_cols(d):
        d[c] = pd.to_numeric(d[c], errors="coerce") if c in d else np.nan
    for c in ["Run", "Lap", "Clean", "Pit in", "Pit out"]:
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0).astype(int) if c in d else 0
    d["Started at"] = pd.to_datetime(d["Started at"], utc=True, errors="coerce")
    return d


def sector_cols(d: pd.DataFrame) -> list[str]:
    return sorted([c for c in d.columns if c.startswith(SECTOR_PREFIX)], key=lambda c: int(c.split()[-1]))


def _reasons(d: pd.DataFrame, cutoff_pct: float) -> pd.Series:
    """Why each lap is rejected. Empty string = valid."""
    sec = sector_cols(d)
    reason = pd.Series("", index=d.index, dtype=object)
    reason[d["Lap"] == 0] = "out lap"
    reason[(reason == "") & (d["Pit out"] == 1)] = "pit out lap"
    reason[(reason == "") & (d["Pit in"] == 1)] = "pit in lap"
    reason[(reason == "") & d[sec].isna().any(axis=1)] = "incomplete lap (missing sectors)"
    # Partial laps (reset or tow mid-lap) can still carry all 5 sectors, so reject anything far
    # faster than the median before taking the best lap.
    # A lap that ends in the pits or a reset can still log all sectors, with the last one cut short.
    # Catch it by lap time against the median AND by any single sector far under its median.
    cand = d.loc[reason == "", "Lap time"]
    if len(cand):
        med = cand.median()
        sec_med = d.loc[reason == "", sec].median()
        short_sector = (d[sec] < sec_med * 0.7).any(axis=1)
        reason[(reason == "") & ((d["Lap time"] < med * 0.9) | short_sector)] = "partial lap (too short)"
        cand = d.loc[reason == "", "Lap time"]
    if len(cand):
        best = cand.min()
        reason[(reason == "") & (d["Lap time"] > best * cutoff_pct / 100)] = f"slower than {cutoff_pct:g}% of best"
    return reason


def valid_laps(d: pd.DataFrame, cutoff_pct: float = 107) -> pd.DataFrame:
    return d[_reasons(d, cutoff_pct) == ""].copy()


def rejected_laps(d: pd.DataFrame, cutoff_pct: float = 107) -> pd.DataFrame:
    r = _reasons(d, cutoff_pct)
    out = d[r != ""].copy()
    out["reason"] = r[r != ""]
    return out


def basis_laps(d: pd.DataFrame, cutoff_pct: float = 107) -> tuple[pd.DataFrame, bool]:
    """Laps the stats are built on: valid clean laps, or all valid laps when none are clean
    (a session full of track limit flags is still worth a report)."""
    v = valid_laps(d, cutoff_pct)
    if v.empty:
        reasons = rejected_laps(d, cutoff_pct)["reason"].value_counts()
        detail = ", ".join(f"{n} {r}" for r, n in reasons.items()) or "no laps in file"
        raise ValueError(f"No usable laps in this export ({detail})")
    c = v[v["Clean"] == 1]
    return (c, True) if not c.empty else (v, False)


def session_stats(d: pd.DataFrame, cutoff_pct: float = 107) -> dict:
    v = valid_laps(d, cutoff_pct)
    c, clean_basis = basis_laps(d, cutoff_pct)
    sec = sector_cols(d)
    times = c["Lap time"].sort_values()
    best_sectors = c[sec].min()
    return {
        "valid_laps": int(len(v)),
        "valid_clean_laps": int((v["Clean"] == 1).sum()),
        "clean_basis": clean_basis,
        "best_lap_s": float(times.iloc[0]),
        "theoretical_best_s": float(best_sectors.sum()),
        "on_the_table_s": float(times.iloc[0] - best_sectors.sum()),
        "median_s": float(times.median()),
        "avg5_s": float(times.iloc[:5].mean()),
        "consistency_sigma_s": float(times.std(ddof=1)) if len(times) > 1 else 0.0,
        "track_temp_c": float(v["Track temp"].replace(0, np.nan).mean()),
        "air_temp_c": float(v["Air temperature"].replace(0, np.nan).mean()),
        "started_at": v["Started at"].min().isoformat() if v["Started at"].notna().any() else None,
    }


def sector_table(d: pd.DataFrame, cutoff_pct: float = 107) -> list[dict]:
    c, _ = basis_laps(d, cutoff_pct)
    rows = []
    for s in sector_cols(d):
        i = c[s].idxmin()
        rows.append({"name": s, "best": float(c[s].min()), "best_lap": f"{c.at[i, 'Run']}.{c.at[i, 'Lap']}",
                     "median": float(c[s].median()), "sigma": float(c[s].std(ddof=1)) if len(c) > 1 else 0.0})
    worst = max(rows, key=lambda r: r["sigma"])
    for r in rows:
        r["least_consistent"] = r is worst and r["sigma"] > 0.1
    return rows


def stint_stats(d: pd.DataFrame, cutoff_pct: float = 107) -> list[dict]:
    c, _ = basis_laps(d, cutoff_pct)
    out = []
    for run, g in c.groupby("Run"):
        g = g.sort_values("Lap")
        trend = float(np.polyfit(np.arange(len(g)), g["Lap time"].to_numpy(), 1)[0]) if len(g) >= 3 else None
        out.append({"run": int(run), "laps": int(len(g)), "best_s": float(g["Lap time"].min()),
                    "avg_s": float(g["Lap time"].mean()), "trend_s_per_lap": round(trend, 3) if trend is not None else None})
    return out


def build_session(path: str | Path, cutoff_pct: float = 107) -> dict:
    """Everything the report's session section needs."""
    d = load_session_export(path)
    c, _ = basis_laps(d, cutoff_pct)
    c = c.sort_values(["Run", "Lap"])
    stats = session_stats(d, cutoff_pct)
    rej = rejected_laps(d, cutoff_pct)
    return {
        "path": str(path),
        "stats": stats,
        "sectors": sector_table(d, cutoff_pct),
        "stints": stint_stats(d, cutoff_pct),
        "rejected": [{"run": int(r.Run), "lap": int(r.Lap), "lap_time_s": float(r["Lap time"]), "reason": r.reason}
                     for _, r in rej.iterrows()],
        "laps": [{"run": int(r.Run), "lap": int(r.Lap), "lap_time_s": float(r["Lap time"]),
                  "started_at": r["Started at"].isoformat() if pd.notna(r["Started at"]) else None}
                 for _, r in c.iterrows()],
        "chart": {"labels": [f"{int(r.Run)}.{int(r.Lap)}" for _, r in c.iterrows()],
                  "times": [round(float(x), 3) for x in c["Lap time"]],
                  "theoretical": round(stats["theoretical_best_s"], 3)},
    }
