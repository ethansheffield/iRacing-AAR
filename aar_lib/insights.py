"""Session-only insights: what a session says about your driving with no reference lap at all.

Built from the session export (lap and sector times). Every sentence is generated from numbers computed
here; nothing is guessed. Definitions live in docs/metrics.md (section "Session insights").
"""
from __future__ import annotations

import numpy as np

FADE_S_PER_LAP = 0.05          # settled-lap slope above this = pace fading, below minus this = still improving
MIN_LOSS_S = 0.05              # sector gaps smaller than this are not worth mentioning


def _t(s: float) -> str:
    m, sec = divmod(float(s), 60)
    return f"{int(m)}:{sec:06.3f}"


def _lap_word(p: dict) -> str:
    """'Lap 13' -> 'lap 13', 'R2 L5' -> 'run 2 lap 5'."""
    lab = p["label"]
    if lab.startswith("R") and " L" in lab:
        r, l = lab[1:].split(" L")
        return f"run {r} lap {l}"
    return lab.replace("Lap ", "lap ")


def low_laps_focus(min_clean_laps: int) -> dict:
    """The Next session card when a session has too few clean laps to say anything about spread."""
    n = int(min_clean_laps)
    return {"title": f"Drive {n} clean laps",
            "text": f"This session has fewer than {n} clean laps, so there is no average, consistency or typical lap "
                    f"yet. Drive {n} clean laps in a row for a full report.", "targets": [], "low_laps": True}


def build(session: dict, sector_corners: dict | None = None, min_clean_laps: int = 3) -> dict:
    """session: the dict from session.build_session. sector_corners: optional {"S3": ["T5", "T6"]}.
    min_clean_laps: below this many clean laps there is no consistency item, and the focus asks for clean laps.
    Returns {"headline": str, "items": [{"kind", "title", "text"}], "focus": {...} | None}."""
    st = session["stats"]
    low = int(st.get("valid_clean_laps") or 0) < int(min_clean_laps)
    pts = session["chart"]["points"]
    basis = [p for p in pts if p["status"] != "excluded" and (p["status"] == "clean" or not st["clean_basis"])]
    settled = [p for p in basis if p["settled"]]
    sectors = session["sectors"]
    items: list[dict] = []

    # 1. pace build
    best_p = min(basis, key=lambda p: p["t"]) if basis else None
    if settled and basis:
        first = settled[0]
        warm = [p for p in basis if not p["settled"]]
        if warm:
            items.append({"kind": "pace", "title": "Warm-up",
                          "text": f"{len(warm)} warm-up lap{'s' if len(warm) != 1 else ''} before you were on pace. "
                                  f"From {_lap_word(first)} every clean lap was within 1% of your best."})
        else:
            items.append({"kind": "pace", "title": "On pace early",
                          "text": f"On pace from your first clean lap ({_lap_word(first)})."})

    # 2. settled consistency
    if len(settled) >= 3 and not low:
        sig = st["settled_sigma_s"]
        verdict = "steady" if sig < 0.2 else ("a bit up and down" if sig < 0.4 else "up and down")
        text = f"Your {len(settled)} settled laps were {verdict}: spread {st['settled_spread_s']:.2f}s, σ {sig:.3f}s."
        worst = max(settled, key=lambda p: p["t"])
        if worst["t"] - st["best_lap_s"] > 1.0:
            text += f" Biggest outlier: {_lap_word(worst)} (+{worst['t'] - st['best_lap_s']:.1f}s), probably one mistake."
        items.append({"kind": "consistency", "title": "Consistency", "text": text})

    # 3. where the typical lap loses to your own best sectors
    losses = sorted([s for s in sectors if s["typical_loss"] >= MIN_LOSS_S], key=lambda s: -s["typical_loss"])
    if losses and not low:
        top = losses[:2]
        parts = [f"{s['short']} ({s['typical_loss']:.2f}s)" for s in top]
        items.append({"kind": "sectors", "title": "Where your normal lap loses time",
                      "text": "Compared with your own best sector times, a typical lap loses most in "
                              + " and ".join(parts) + "."})

    # 4. what the best lap left behind
    left = sorted([s for s in sectors if s["best_lap_delta"] >= MIN_LOSS_S], key=lambda s: -s["best_lap_delta"])
    if left and best_p:
        s = left[0]
        items.append({"kind": "best_lap", "title": "Left on your best lap",
                      "text": f"Your best lap ({_lap_word(best_p)}, {_t(st['best_lap_s'])}) was {s['best_lap_delta']:.2f}s "
                              f"off your best {s['short']} (set on {s['best_lap_no']}). All your best sectors together "
                              f"make {_t(st['theoretical_best_s'])}."})

    # 5. pace over the run (settled laps only)
    for run in session["stints"]:
        tr = run.get("trend_s_per_lap")
        if tr is None or run["laps"] - run.get("warmup", 0) < 5:
            continue
        if tr > FADE_S_PER_LAP:
            items.append({"kind": "fade", "title": "Pace faded",
                          "text": f"After warm-up you got slower by about {tr:.2f}s a lap (tyres, fuel or focus)."})
        elif tr < -FADE_S_PER_LAP:
            items.append({"kind": "improving", "title": "Still improving",
                          "text": f"Still finding about {-tr:.2f}s a lap at the end of the run. A longer run would likely pay off."})

    # 6. incidents
    dirty = [p for p in pts if p["status"] == "dirty"]
    timed = [p for p in pts if p["status"] != "excluded"]
    if dirty and st["clean_basis"]:
        names = ", ".join(_lap_word(p) for p in dirty[:6])
        items.append({"kind": "incidents", "title": "Incidents",
                      "text": f"{len(dirty)} of {len(timed)} timed laps had an off track or incident ({names}). "
                              f"They are left out of every number above."})

    # 7. best lap timing
    if best_p and settled and best_p is settled[-1] and len(settled) >= 3:
        items.append({"kind": "late_best", "title": "Best lap came last",
                      "text": "Your best lap was your last settled lap. You were still getting faster when you stopped."})

    focus = low_laps_focus(min_clean_laps) if low else _focus(sectors, sector_corners)
    return {"headline": _headline(st, best_p, [] if low else losses, settled), "items": items, "focus": focus}


def _headline(st: dict, best_p: dict | None, losses: list, settled: list) -> str:
    out = f"Best {_t(st['best_lap_s'])}"
    if best_p:
        out += f" on {_lap_word(best_p)}"
    out += "."
    if losses:
        out += f" Your normal lap loses most in {losses[0]['short']}"
        out += f" and {losses[1]['short']}." if len(losses) > 1 else "."
    elif len(settled) >= 3 and st["settled_sigma_s"] < 0.2:
        out += " Very steady once on pace."
    return out


def _focus(sectors: list[dict], sector_corners: dict | None) -> dict | None:
    """No-reference coaching: make your best sector your normal sector, starting with the biggest gap."""
    if not sectors:
        return None
    s = max(sectors, key=lambda x: x["typical_loss"])
    if s["typical_loss"] < MIN_LOSS_S:
        return None
    target = s["best"] + s["typical_loss"] / 2
    where = ""
    names = (sector_corners or {}).get(s["short"])
    if names:
        where = f" {s['short']} covers {', '.join(names)}."
    return {"title": f"Make your best {s['short']} your normal {s['short']}",
            "text": f"Your best {s['short']} is {s['best']:.3f}s ({s['best_lap_no']}). A typical one is {s['median']:.3f}s. "
                    f"That {s['typical_loss']:.2f}s is the biggest gap between your normal lap and your best.{where}",
            "targets": [f"{s['short']} under {target:.3f}s on most laps", "Same line every lap before pushing"],
            "sector": s["short"]}


def sector_corners(lap_df, sector_times: list[float], corners: list[dict]) -> dict:
    """Which corners sit in which sector. Sector boundaries are found on the lap's own telemetry by the
    time each sector ended (lap_df needs columns t and LapDistPct; sector_times are that lap's sectors)."""
    if lap_df is None or not sector_times or not corners or "t" not in lap_df or "LapDistPct" not in lap_df:
        return {}
    t = lap_df["t"].to_numpy()
    pct = lap_df["LapDistPct"].to_numpy()
    edges = [0.0] + [float(np.interp(x, t, pct)) for x in np.cumsum(sector_times)[:-1]] + [1.01]
    out: dict[str, list[str]] = {}
    for c in corners:
        for k in range(len(edges) - 1):
            if edges[k] <= c["lap_pct"] < edges[k + 1]:
                out.setdefault(f"S{k + 1}", []).append(c["name"])
                break
    return out
