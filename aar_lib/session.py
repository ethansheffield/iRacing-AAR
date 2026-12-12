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
    for c in ["Run", "Lap", "Clean", "Pit in", "Pit out", "Start lap"]:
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
    if "Start lap" in d:                       # Race rolling or standing start lap: not a flying lap
        reason[(reason == "") & (d["Start lap"] == 1)] = "start lap"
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


SETTLE_PCT = 1.0      # a run is "settled" from the first lap within this % of the run's best lap


def settled_flags(d: pd.DataFrame, pct: float = SETTLE_PCT) -> pd.Series:
    """True for laps after the warm-up. Per run, leading laps are warm-up until a lap is within pct% of
    that run's best; everything from that lap on counts as settled (later slow laps stay settled)."""
    out = pd.Series(False, index=d.index)
    for _run, g in d.sort_values(["Run", "Lap"]).groupby("Run"):
        best = g["Lap time"].min()
        on = False
        for i, t in zip(g.index, g["Lap time"]):
            on = on or t <= best * (1 + pct / 100)
            out[i] = on
    return out


def settled_sigma(times_by_run: dict, pct: float = SETTLE_PCT) -> tuple[float | None, int]:
    """(sigma of settled laps, settled lap count) from {run: [lap times in lap order]}. Used by the session
    library, which only has lap times."""
    keep = []
    for times in times_by_run.values():
        if not times:
            continue
        best, on = min(times), False
        for t in times:
            on = on or t <= best * (1 + pct / 100)
            if on:
                keep.append(t)
    if len(keep) < 2:
        return None, len(keep)
    return float(np.std(keep, ddof=1)), len(keep)


def session_stats(d: pd.DataFrame, cutoff_pct: float = 107) -> dict:
    v = valid_laps(d, cutoff_pct)
    c, clean_basis = basis_laps(d, cutoff_pct)
    sec = sector_cols(d)
    times = c["Lap time"].sort_values()
    best_sectors = c[sec].min().round(3)            # the values the Sectors table shows
    settled = c[settled_flags(c)]
    st_times = settled["Lap time"]
    all_sigma = float(times.std(ddof=1)) if len(times) > 1 else 0.0
    best = float(times.iloc[0])
    # Sum of the best sectors as shown (3 dp), never slower than the best lap itself (export rounding).
    theo = min(round(float(best_sectors.sum()), 3), best)
    return {
        "valid_laps": int(len(v)),
        "valid_clean_laps": int((v["Clean"] == 1).sum()),
        "clean_basis": clean_basis,
        "best_lap_s": float(times.iloc[0]),
        "theoretical_best_s": theo,
        "on_the_table_s": round(best - theo, 3),
        "median_s": float(times.median()),
        "avg5_s": float(times.iloc[:5].mean()),
        "consistency_sigma_s": all_sigma,
        "settled_sigma_s": float(st_times.std(ddof=1)) if len(st_times) > 1 else all_sigma,
        "settled_laps": int(len(st_times)),
        "settled_spread_s": float(st_times.max() - st_times.min()) if len(st_times) else 0.0,
        "warmup_laps": int(len(c) - len(st_times)),
        "track_temp_c": float(v["Track temp"].replace(0, np.nan).mean()),
        "air_temp_c": float(v["Air temperature"].replace(0, np.nan).mean()),
        "started_at": v["Started at"].min().isoformat() if v["Started at"].notna().any() else None,
    }


def sector_table(d: pd.DataFrame, cutoff_pct: float = 107) -> list[dict]:
    """Per sector: best (any basis lap), the lap it came from, typical (median of settled laps), typical
    loss = typical minus best, spread (sigma), and what the session's best lap gave away there."""
    c, _ = basis_laps(d, cutoff_pct)
    settled = c[settled_flags(c)]
    typ_src = settled if len(settled) >= 2 else c
    best_row = c.loc[c["Lap time"].idxmin()]
    rows = []
    for k, s in enumerate(sector_cols(d), start=1):
        i = c[s].idxmin()
        best = round(float(c[s].min()), 3)
        median = round(float(typ_src[s].median()), 3)
        rows.append({"name": s, "short": f"S{k}", "best": best, "best_lap": f"{c.at[i, 'Run']}.{c.at[i, 'Lap']}",
                     "best_lap_no": _lap_label(c, i), "median": median, "typical_loss": median - best,
                     "best_lap_delta": float(best_row[s]) - best,
                     "sigma": float(typ_src[s].std(ddof=1)) if len(typ_src) > 1 else 0.0})
    worst = max(rows, key=lambda r: r["sigma"])
    big = max(rows, key=lambda r: r["typical_loss"])
    for r in rows:
        r["least_consistent"] = r is worst and r["sigma"] > 0.1
        r["biggest_loss"] = r is big and r["typical_loss"] > 0.05
    return rows


def _lap_label(d: pd.DataFrame, i) -> str:
    """'lap 13', or 'run 2 lap 5' when the session has more than one run."""
    multi = d["Run"].nunique() > 1
    return f"run {d.at[i, 'Run']} lap {d.at[i, 'Lap']}" if multi else f"lap {d.at[i, 'Lap']}"


def stint_stats(d: pd.DataFrame, cutoff_pct: float = 107) -> list[dict]:
    """Per run. Trend is the slope of settled laps only, so warm-up laps do not look like improvement."""
    c, _ = basis_laps(d, cutoff_pct)
    flags = settled_flags(c)
    out = []
    for run, g in c.groupby("Run"):
        g = g.sort_values("Lap")
        s = g[flags[g.index]]
        trend = float(np.polyfit(s["Lap"].to_numpy(float), s["Lap time"].to_numpy(), 1)[0]) if len(s) >= 3 else None
        out.append({"run": int(run), "laps": int(len(g)), "warmup": int(len(g) - len(s)),
                    "best_s": float(g["Lap time"].min()), "avg_s": float(s["Lap time"].mean() if len(s) else g["Lap time"].mean()),
                    "trend_s_per_lap": round(trend, 3) if trend is not None else None})
    return out


def lap_points(d: pd.DataFrame, cutoff_pct: float = 107) -> dict:
    """Every lap for the lap chart, with x positions that keep gaps (runs are spaced apart). A lap with no usable
    time (none recorded, or iRacing's -1) is a point too, with t None, status "excluded" and its reason, so every
    lap number has a tick and a marker. Works on a session with no valid laps (all points excluded)."""
    try:
        c, _ = basis_laps(d, cutoff_pct)
        flags = settled_flags(c)
    except ValueError:
        flags = pd.Series(dtype=bool)
    reasons = _reasons(d, cutoff_pct)
    multi = d["Run"].nunique() > 1
    pts, offset = [], 0
    for run, g in d.sort_values(["Run", "Lap"]).groupby("Run"):
        for i, r in g.iterrows():
            t = r["Lap time"]
            timed = not (pd.isna(t) or t <= 0)
            status = "excluded" if (reasons[i] or not timed) else ("clean" if r["Clean"] == 1 else "dirty")
            lap_no = int(r["Lap"])
            why = reasons[i] if timed else ("no lap time" if reasons[i].startswith("partial") or not reasons[i]
                                            else reasons[i])
            pts.append({"x": offset + lap_no, "t": round(float(t), 3) if timed else None, "status": status,
                        "reason": why or ("" if status == "clean" else "incident or off track"),
                        "settled": bool(flags.get(i, False)),
                        "label": (f"R{int(run)} L{lap_no}" if multi else f"Lap {lap_no}")})
        offset += int(g["Lap"].max()) + 2
    return {"points": pts, "multi_run": multi}


def typical_label(label: str) -> str:
    """'Lap 5' -> 'lap 5', 'R2 L5' -> 'run 2 lap 5'."""
    return label.replace("Lap ", "lap ").replace("R", "run ").replace(" L", " lap ")


def typical_lap_pick(points: list[dict], best_s: float) -> dict | None:
    """THE typical lap: the median clean lap after warm-up (settled), a real lap that was driven. The best lap
    itself is left out. Takes the chart points of lap_points(); None when no such lap exists. Every 'typical lap'
    in the report (Avg best 5 card, Best lap vs your typical lap) comes from here."""
    pts = [p for p in points if p["status"] == "clean" and p["settled"] and abs(p["t"] - best_s) > 0.002]
    if not pts:
        return None
    return sorted(pts, key=lambda p: p["t"])[len(pts) // 2]


def lap_grid(d: pd.DataFrame, cutoff_pct: float = 107) -> dict:
    """Every basis lap by sector, each cell as the gap to the best time in that sector this session."""
    c, _ = basis_laps(d, cutoff_pct)
    c = c.sort_values(["Run", "Lap"])
    cols = sector_cols(d)
    best = [float(c[s].min()) for s in cols]
    best_lap = float(c["Lap time"].min()) if len(c) else None
    rows = []
    for i, r in c.iterrows():
        secs = [float(r[s]) if pd.notna(r[s]) else None for s in cols]
        rows.append({"label": _lap_label(c, i), "lap_time_s": float(r["Lap time"]),
                     "best_lap": best_lap is not None and float(r["Lap time"]) == best_lap,
                     "gaps": [None if v is None else round(v - b, 3) for v, b in zip(secs, best)]})
    return {"sectors": [f"S{k}" for k in range(1, len(cols) + 1)], "best": [round(b, 3) for b in best], "laps": rows}


def build_session(path: str | Path, cutoff_pct: float = 107) -> dict:
    """Everything the report's session section needs."""
    d = load_session_export(path)
    c, _ = basis_laps(d, cutoff_pct)
    c = c.sort_values(["Run", "Lap"])
    stats = session_stats(d, cutoff_pct)
    rej = rejected_laps(d, cutoff_pct)
    chart = lap_points(d, cutoff_pct)
    typ = typical_lap_pick(chart["points"], stats["best_lap_s"])
    names ={k.lower(): str(d[k].dropna().iloc[0]) for k in ("Car", "Track") if k in d and d[k].notna().any()}
    return {
        "path": str(path),
        "car": names.get("car"),
        "track": names.get("track"),
        "stats": stats,
        "sectors": sector_table(d, cutoff_pct),
        "stints": stint_stats(d, cutoff_pct),
        "grid": lap_grid(d, cutoff_pct),
        "rejected": [{"run": int(r.Run), "lap": int(r.Lap), "lap_time_s": float(r["Lap time"]), "reason": r.reason}
                     for _, r in rej.iterrows()],
        "dirty": [{"run": int(r.Run), "lap": int(r.Lap), "lap_time_s": float(r["Lap time"])}
                  for _, r in valid_laps(d, cutoff_pct).iterrows() if r["Clean"] != 1] if stats["clean_basis"] else [],
        "laps": [{"run": int(r.Run), "lap": int(r.Lap), "lap_time_s": float(r["Lap time"]),
                  "started_at": r["Started at"].isoformat() if pd.notna(r["Started at"]) else None}
                 for _, r in c.iterrows()],
        "typical_lap": ({"lap_time_s": typ["t"], "label": typical_label(typ["label"])} if typ else None),
        "chart": chart | {"theoretical": round(stats["theoretical_best_s"], 3),
                                              "best": round(stats["best_lap_s"], 3)},
    }
