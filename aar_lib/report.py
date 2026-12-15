"""Render the static HTML report. One template, sections appear when their data is passed."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path

from jinja2.utils import htmlsafe_json_dumps
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

_TEMPLATES = Path(__file__).parent / "templates"
G61_APP_URL = "https://garage61.net/app"

# Bump when the template or the report's content changes. Reports with an older stamp are rebuilt the next
# time they are opened from the app (never all at once).
REPORT_VERSION = 16
_VERSION_RE = re.compile(rb'<meta name="aar-report-version" content="(\d+)"')

# Plain-language help shown behind the (i) icons in the report and the app. Keep in step with docs/metrics.md.
GLOSSARY = {
    "best": "Your fastest clean lap of the session.",
    "theoretical": "Your best sector times added together: the lap you have already driven, in pieces. "
                   "The gap to your best lap is time you have shown you can find.",
    "avg5": "Average of your five fastest clean laps. A better measure of your pace than one lucky lap.",
    "sigma": "Consistency: how much your settled lap times spread (standard deviation, in seconds). "
             "Warm-up laps are left out. Lower is steadier; under 0.2s is good.",
    "settled": "Laps after the warm-up. A run is settled from the first lap within 1% of that run's best.",
    "clean": "Clean: no off track, no incident points and a lap time iRacing counted. Valid: a full timed lap that "
             "is not an out lap, race start lap, in lap or far off the pace. Stats use clean laps.",
    "typical": "Typical lap: the median clean lap after warm-up (settled), a real lap you drove. Half of your "
               "settled clean laps were faster, half slower.",
    "typical_sector": "Typical sector: the median time in this sector over your settled laps (the same laps "
                      "the typical lap is picked from). The sectors of different laps do not add up to a lap you drove.",
    "typical_loss": "Typical sector minus best sector: how much a normal lap loses here against your best time in "
                    "this sector. The biggest number is where consistency pays most.",
    "braking_filter": "The braking panel keeps only laps that are valid, have no off-track or pit-road sample and "
                      "no incident, are settled, are within 107% of the settled median and match the reference's "
                      "track wetness.",
    "best_lap_delta": "How much your single best lap gave away in this sector against your best time there.",
    "spread": "How much this sector's time moves from lap to lap (standard deviation).",
    "pb": "Personal best: the fastest lap you have on this car and track.",
    "vs_pb": "This session's best lap minus your all-time best on this car and track.",
    "ref": "The lap you are compared with corner by corner. Your own PB unless you add a faster Garage 61 lap.",
    "trend_lap": "Fitted change in lap time per lap over settled laps. Negative means you were getting faster.",
    "temp": "Track surface temperature. Hot tracks are slower, so compare sessions at similar temperatures.",
    "brake_point": "Where you start braking: your median brake point over clean laps minus the reference's, in "
                   "metres. Negative means you brake earlier.",
    "peak": "The hardest you press the brake in the zone. Pedal % when both laps are yours, bar when both laps "
            "record line pressure. Never compared with another driver's pedal.",
    "rise_time": "How long the brake takes to go from 10% to 90% of your peak in the zone. Shorter means you reach "
                 "full pressure in one firm stroke.",
    "release": "Metres over which you come off the brake, from the last point near your peak to brake off. Too "
               "short and the nose unloads as you turn in.",
    "trail_overlap": "Metres where you are still on the brake while turning in. Some overlap keeps the front "
                     "loaded and helps the car rotate.",
    "abs_share": "Share of your braking time with ABS working. Cars with ABS only. A high share often means the "
                 "first hit is too hard.",
    "braking_loss": "Time lost from your brake point to brake off against the reference, median of your clean "
                    "laps. Positive means slower.",
    "entry_loss": "Time lost from brake off to the slowest point of the corner against the reference, median of "
                  "your clean laps. Positive means slower.",
    "repeat_share": "Share of your clean laps where this zone's main braking issue showed up. A tip needs 60% or "
                    "more, so one bad lap never becomes a tip.",
    "confidence": "How sure the tip is. It starts high and drops a level for an unknown or different fuel load, a "
                  "big top speed difference against another driver, or only 3 or 4 clean laps. Medium and low "
                  "tips are worded as something to try.",
    "follow_through": "Each report checks the tips from your last session here: done, moving toward the target, "
                      "not moved yet, retired when it moved but gained no time, or not judged (fewer than 3 clean "
                      "laps, or the check could not run) so the tip stays open.",
}

# The one line the Braking panel shows when there is no FIX and no STOP (tips.pick's reason, in plain words).
NO_PICK_LINE = "No braking change stood out this session: nothing held on enough clean laps or cost enough time."
NO_DATA_LINE = "No braking analysis this session: {why}."
FAILED_LINE = "Braking tips could not be built this time ({why}). The rest of the report is unaffected."


# One colour rule for time lost, used by every panel and the track map (docs/metrics.md, "Loss colour rule").
LOSS_ROUND_S = 0.005     # under this either way the value rounds to zero: neutral (grey)
LOSS_BIG_SHARE = 0.25    # a part holding at least this share of the total loss is big ...
LOSS_BIG_MIN_S = 0.10    # ... when it is also at least this many seconds
LOSS_BIG_ALONE_S = 0.30  # with no total to compare with (a single lap's gap), big from this many seconds
TONES = ("gain", "neutral", "small", "big")


def loss_tone(lost_s, total_s=None) -> str:
    """gain, neutral, small or big for a time loss in seconds (positive = slower). total_s: the loss the part
    belongs to (the gap at the line for sectors); None judges the value on its own. Any loss above rounding is
    small or big, never neutral, and the same value against the same total always gives the same tone."""
    if not _fin(lost_s):
        return "neutral"
    v = float(lost_s)
    if v <= -LOSS_ROUND_S:
        return "gain"
    if v < LOSS_ROUND_S:
        return "neutral"
    if _fin(total_s) and float(total_s) > 0:
        return "big" if v >= LOSS_BIG_MIN_S and v >= LOSS_BIG_SHARE * float(total_s) else "small"
    return "big" if v >= LOSS_BIG_ALONE_S else "small"


def local_time12(iso: str | None, weekday: bool = True) -> str:
    """UTC timestamp as local 12 hour time, the app's format: 'Sun, Jan 18, 2:32 PM' ('Jan 18, 2:32 PM' without
    the weekday)."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
    except ValueError:
        return str(iso)[:16].replace("T", " ")
    hour = dt.hour % 12 or 12
    out = f"{dt.strftime('%b')} {dt.day}, {hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"
    return f"{dt.strftime('%a')}, {out}" if weekday else out


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    env.globals["loss_tone"] = loss_tone
    env.filters["laptime"] = fmt_laptime
    env.filters["signed"] = lambda v, d=2: "" if v is None else (f"+{v:.{d}f}" if v > 0 else f"{v:.{d}f}")
    env.filters["tojson_safe"] = htmlsafe_json_dumps      # escapes < > & and apostrophe, like the built-in tojson
    return env


def fmt_laptime(s: float | None) -> str:
    if s is None:
        return "n/a"
    m, sec = divmod(float(s), 60)
    return f"{int(m)}:{sec:06.3f}"


def local_label(iso: str | None, fmt: str = "%b %d %H:%M") -> str:
    """UTC timestamp from the database as local time on this PC, e.g. 'Dec 10 15:36'."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        out = dt.strftime(fmt)
        return re.sub(r"(?<=[A-Za-z]{3} )0(?=\d)", "", out)          # 'Dec 05' -> 'Dec 5'
    except ValueError:
        return str(iso)[:16].replace("T", " ")


def report_version(path: str | Path) -> int:
    """The version stamp of a written report, 0 when it has none."""
    try:
        with open(path, "rb") as f:
            m = _VERSION_RE.search(f.read(4096))
        return int(m.group(1)) if m else 0
    except OSError:
        return 0


def missing_ref_block(car: str, track: str, inbox_dir: str, g61_url: str = G61_APP_URL,
                      has_own_ref: bool = False) -> dict:
    """Prompt for a Garage 61 reference. has_own_ref: the report already compares against your own PB, so
    the prompt is a small optional note instead of the main message."""
    return {"car": car, "track": track, "g61_url": g61_url, "optional": has_own_ref, "steps": [
        f"In Garage 61, open Laps and filter to {car} at {track}.",
        "Open the fastest lap you trust and download its telemetry CSV.",
        f"Drop the CSV on the iRacing AAR window, or save it into {inbox_dir}. "
        "Every session on this car and track is rebuilt against it.",
    ]}


def _fin(x) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _plain(text) -> str:
    """No em or en dashes in report text (corner names come from a file the driver edits)."""
    return str(text or "").replace(chr(0x2014), "-").replace(chr(0x2013), "-")


def tips_reason(result: dict | None) -> str | None:
    """The one line shown when tips.build gave no FIX and no STOP, in plain words. None when there is a pick."""
    if not result or result.get("fix") or result.get("stop"):
        return None
    r = _plain(result.get("reason")).strip()
    if not r:
        return None
    if r == "no candidate qualifies":
        return NO_PICK_LINE
    for prefix, line in (("no braking data: ", NO_DATA_LINE), ("tips failed: ", FAILED_LINE)):
        if r.startswith(prefix):
            return line.format(why=r[len(prefix):].rstrip("."))
    return r


def zoom_index_at(pct, zooms: list[dict] | None) -> int | None:
    """Index into compare.zooms (one per sector, each with start_pct and end_pct) of the sector holding the lap
    position pct (0..1). None when pct is unknown or no zoom holds it."""
    if not zooms or not _fin(pct):
        return None
    p = float(pct) % 1.0
    for i, z in enumerate(zooms):
        if _fin(z.get("start_pct")) and _fin(z.get("end_pct")) and float(z["start_pct"]) <= p < float(z["end_pct"]):
            return i
    return None


def tip_zoom_index(zone_id, summary: dict | None, zooms: list[dict] | None) -> int | None:
    """Index into compare.zooms of the sector zoom holding a tip's zone: the zone's corner (its corner map anchor,
    else the reference lap's min-speed point) decides the sector. None when the position is unknown (no mini
    trace then)."""
    if not zooms or not zone_id:
        return None
    summary = summary or {}
    pct = None
    a = next((a for a in summary.get("anchors") or [] if a.get("zone_id") == zone_id), None)
    if a and _fin(a.get("lap_pct")):
        pct = float(a["lap_pct"])
    else:
        L = summary.get("track_length_m")
        rz = next((z for z in summary.get("ref_zones") or [] if z.get("zone_id") == zone_id), None)
        if rz and _fin(L) and float(L) > 0 and _fin(rz.get("min_speed_m")):
            pct = (float(rz["min_speed_m"]) / float(L)) % 1.0
    return zoom_index_at(pct, zooms)


def _cap(t: str) -> str:
    return t[:1].upper() + t[1:]


def action_only(short: str, label: str) -> str:
    """'brake 4 m earlier into S5 zone 1' -> 'brake 4 m earlier': the zone is in the pill and the body already."""
    s, lab = str(short or "").strip(), str(label or "").strip()
    for joint in (" into ", " at ", " in "):
        if lab and s.endswith(joint + lab):
            return s[: -len(joint + lab)].strip()
    return s


def _median(vals) -> float | None:
    v = sorted(float(x) for x in vals if _fin(x))
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def tip_stats(item: dict, summary: dict | None) -> list[dict]:
    """Up to three small stat boxes for the hero tip, from the tip's own zone: brake point against the reference,
    apex (minimum) speed against the reference, and what the tip is worth. Only values that exist."""
    summary = summary or {}
    zid = item.get("zone_id")
    out = []
    d = (((summary.get("metrics") or {}).get(zid) or {}).get("brake_point") or {}).get("delta")
    if _fin(d) and abs(float(d)) >= 0.5:
        out.append({"k": "Brake point vs ref", "v": f"{abs(float(d)):.0f} m {'later' if float(d) > 0 else 'earlier'}"})
    per_lap = (summary.get("zones") or {}).values()                 # lap key -> that lap's zones (a list)
    own = _median(z.get("min_speed_kph") for zs in per_lap if isinstance(zs, (list, tuple))
                  for z in zs if isinstance(z, dict) and z.get("zone_id") == zid)
    ref = next((z.get("min_speed_kph") for z in summary.get("ref_zones") or [] if z.get("zone_id") == zid), None)
    if _fin(own) and _fin(ref) and abs(own - float(ref)) >= 0.5:
        dv = own - float(ref)
        out.append({"k": "Apex speed", "v": f"{abs(dv):.0f} km/h {'faster' if dv > 0 else 'slower'}"})
    if _fin(item.get("seconds")) and float(item["seconds"]) > 0:
        out.append({"k": "Worth", "v": f"+{float(item['seconds']):.2f}s a lap"})
    return out[:3]


def _tip_item(item: dict | None, summary: dict, zooms) -> dict | None:
    if not item:
        return None
    v = dict(item)
    short = _plain(item.get("short") or item.get("label") or "")
    v["title"] = _cap(short)                                    # hero: action and zone
    v["action"] = _cap(action_only(short, _plain(item.get("label"))))   # small cards: the action only
    v["stats"] = tip_stats(item, summary)
    v["label"] = _plain(item.get("label"))
    v["zoom"] = tip_zoom_index(item.get("zone_id"), summary, zooms)
    v["details"] = [_plain(x) for x in [*(item.get("reasons") or []), *(item.get("evidence") or [])]]
    return v


def _cell(own=None, ref=None, why=None) -> dict:
    """One Braking panel value: own (and ref) as display strings, None shows a dash; why is the hover reason."""
    return {"own": own, "ref": ref, "why": _plain(why) if why else None}


def _skips(e: dict) -> str | None:
    return "; ".join(e.get("skip") or []) or None


def _pair(e: dict, fmt, field: str = "own_median") -> dict:
    own, ref = e.get(field), e.get("ref")
    why = None
    if not (_fin(own) and _fin(ref)):
        why = _skips(e) or ("not measured on these laps" if not _fin(own) else "no reference value at this zone")
    return _cell(fmt(own) if _fin(own) else None, fmt(ref) if _fin(ref) else None, why)


def ranked_after(result: dict, hero: dict | None, stop: dict | None, summary: dict, zooms, n: int = 2) -> list[dict]:
    """The tips under the hero, in the existing ranking (tips.rank order of kept root candidates): the STOP pick
    first when there is one (and it is not the hero), then the next kept candidates by score. Never the hero's
    zone, never one zone twice. Wording comes from tips.word; the ranking is not changed."""
    from . import tips as tips_mod
    out, zones = [], {hero.get("zone_id")} if hero else set()
    if stop and stop.get("zone_id") not in zones:
        out.append(stop)
        zones.add(stop.get("zone_id"))
    cond = result.get("conditions") or {}
    for c in result.get("candidates") or []:
        if len(out) >= n:
            break
        if not (c.get("kept") and c.get("root")) or c.get("zone_id") in zones:
            continue
        try:
            item = tips_mod._pick_item(c, cond, "NEXT")
        except Exception:
            continue
        out.append(_tip_item(item, summary, zooms))
        zones.add(c.get("zone_id"))
    return out[:n]


def _empty_view() -> dict:
    return {"lines": [], "fix": None, "stop": None, "next": None, "hero": None, "more": [], "reason": None, "rows": [], "zones_s": None,
            "gap_s": None, "ref_label": None, "clean_count": None, "coach_hidden": False,
            "session_clean": None, "left_out": []}


# Reasons that already explain why a lap is not one of the session's clean laps; only the braking filter's own
# reasons are listed under "stricter braking filter".
_VALIDITY_REASONS = ("out lap", "start lap", "pit out lap", "pit in lap", "incomplete lap", "partial lap")


def left_out_reasons(rejected: list[dict] | None) -> list[str]:
    """'2 warm-up lap', '1 on pit road', ... for the laps the braking filter left out, most common first.
    Out, in and partial laps are not counted (they are not clean laps of the session either)."""
    counts: dict[str, int] = {}
    for r in rejected or []:
        why = _plain(r.get("reason")).strip()
        if why and not why.startswith(_VALIDITY_REASONS):
            counts[why] = counts.get(why, 0) + 1
    return [f"{n} {why}" for why, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


# Target chip on the "Next session" card when it follows a braking FIX, per measure checked next session
NEXT_CHIPS = {
    "brake_on_m": lambda t: f"Brake on at {t:.0f} m from the line",
    "brake_off_to_min_m": lambda t: f"Brake off within {t:.0f} m of the apex",
    "overlap_m": lambda t: f"Trail the brake {t:.0f} m past turn-in",
    "release_m": lambda t: f"Release over about {t:.0f} m",
    "rise_s": lambda t: f"Full pressure in {t:.2f} s",
    "abs_share": lambda t: f"ABS on {t * 100:.0f}% of the zone or less",
}
NEXT_TEXT = "The one change for next session is at {label}{cost}."


def _next_from_fix(fix: dict | None) -> dict | None:
    """The "Next session" card when a braking FIX exists: it follows the FIX's zone, not the old coach's pick."""
    if not fix:
        return None
    secs = fix.get("seconds")
    cost = f", where you lose {float(secs):.2f} s a lap" if _fin(secs) else ""
    text = _plain(NEXT_TEXT.format(label=fix.get("label") or "this zone", cost=cost))
    tgt, chip = fix.get("target_value"), NEXT_CHIPS.get(str(fix.get("measure") or ""))
    return {"title": f"Next session: {fix.get('title') or ''}", "text": text,
            "targets": [chip(float(tgt))] if chip and _fin(tgt) else []}


def straight_zone_shown(zone_id, laps, clean_count) -> bool:
    """Corner zones always show in the Braking panel. A straight-line zone (id Z<metres>) shows, and counts in the
    zones total, only when it appears on at least braking.REPEAT_SHARE (60%) of clean laps; a zone seen on one lap
    in traffic would otherwise count as if it happened every lap."""
    from . import braking as bk
    if bk._ZONE_ID.fullmatch(str(zone_id)):
        return True
    if not (_fin(laps) and _fin(clean_count) and float(clean_count) > 0):
        return False
    return float(laps) / float(clean_count) >= bk.REPEAT_SHARE


def tips_view(result: dict | None, compare: dict | None = None) -> dict | None:
    """What the report shows from a tips.build result: follow-through lines, the FIX and STOP items (each with the
    index of its corner zoom for the mini trace, or None), the no-pick line, and the Braking panel rows (one per
    zone, sorted by braking plus entry loss) with the zones' total loss and the median clean lap gap. Pure."""
    if not result:
        return None
    from . import tips as tips_mod
    summary = result.get("zones_summary") or {}
    zooms = (compare or {}).get("zooms") or []
    v = _empty_view()
    v["lines"] = [_plain(x) for x in result.get("lines") or []]
    v["fix"] = _tip_item(result.get("fix"), summary, zooms)
    v["stop"] = _tip_item(result.get("stop"), summary, zooms)
    v["next"] = _next_from_fix(v["fix"])
    v["hero"] = v["fix"] or v["stop"]
    v["more"] = ranked_after(result, v["hero"], v["stop"] if v["fix"] else None, summary, zooms)
    v["reason"] = tips_reason(result)
    v["ref_label"] = _plain((result.get("conditions") or {}).get("ref_label")) or None
    v["clean_count"] = summary.get("clean_count")
    v["left_out"] = left_out_reasons(summary.get("rejected"))
    metrics = summary.get("metrics") or {}
    if not metrics:
        return v
    labels = summary.get("labels") or {}
    losses = tips_mod.zone_losses(summary)
    cands = result.get("candidates") or []
    roots = {c["zone_id"]: c for c in cands if c.get("root")}
    pct = lambda x: f"{round(float(x) * 100)}%"
    m_ = lambda x: f"{float(x):.0f} m"
    s_ = lambda x: f"{float(x):.2f} s"
    rows = []
    clean = summary.get("clean_count")
    for zid, m in metrics.items():
        if not straight_zone_shown(zid, m.get("laps"), clean):
            continue                          # a one-off lift or brake on a straight (traffic): no row, not in the total
        bp = m.get("brake_point") or {}
        d = bp.get("delta")
        bp_cell = _cell(f"{float(d):+.0f} m" if _fin(d) else None, None,
                        None if _fin(d) else (_skips(bp) or "no reference value at this zone"))
        pk = m.get("peak") or {}
        pfmt = pct if pk.get("unit") != "bar" else (lambda x: f"{float(x):.0f} bar")
        ab = m.get("abs") or {}
        abs_cell = _pair(ab, pct)
        if summary.get("abs_car") is False and abs_cell["own"] is None:
            abs_cell["why"] = _plain(_skips(ab) or "car has no ABS")
        root = roots.get(zid)
        if root and _fin(root.get("repeat_share")):
            rep = _cell(pct(root["repeat_share"]))
        else:
            rep = _cell(None, None, "no braking issue held at this zone" if cands else None)
        lz = losses.get(zid) or {}
        b, e = lz.get("brake"), lz.get("entry")
        total = (float(b) if _fin(b) else 0.0) + (float(e) if _fin(e) else 0.0) if (_fin(b) or _fin(e)) else None
        rows.append({"zone_id": zid, "label": _plain(labels.get(zid) or zid), "brake_point": bp_cell,
                     "peak": _pair(pk, pfmt), "rise": _pair(m.get("rise_time") or {}, s_),
                     "release": _pair(m.get("release") or {}, m_), "trail": _pair(m.get("trail") or {}, m_),
                     "abs": abs_cell, "brake_s": float(b) if _fin(b) else None,
                     "entry_s": float(e) if _fin(e) else None, "total_s": total, "repeat": rep,
                     "tip": bool((v["fix"] and v["fix"].get("zone_id") == zid)
                                 or (v["stop"] and v["stop"].get("zone_id") == zid))})
    rows.sort(key=lambda r: (r["total_s"] is None, -(r["total_s"] or 0.0)))
    v["rows"] = rows
    tot = [r["total_s"] for r in rows if r["total_s"] is not None]
    v["zones_s"] = sum(tot) if tot else None
    gaps = sorted(float(x["lap_gap_s"]) for x in (summary.get("reconciliation") or {}).values()
                  if isinstance(x, dict) and _fin(x.get("lap_gap_s")))
    if gaps:
        n = len(gaps)
        v["gap_s"] = gaps[n // 2] if n % 2 else (gaps[n // 2 - 1] + gaps[n // 2]) / 2
    return v


def coach_cards(coach: dict | None, result: dict | None) -> tuple[dict | None, bool]:
    """The old coach cards when the braking tips have no FIX and no STOP (Ethan, 2026-12-11): a coach FIX or STOP
    card shows only when its flag held on at least tips.MIN_REPEAT_SHARE of clean laps at that corner (the same
    60% rule the tips use; never a cross-rig pedal comparison). Applies only when the coach rules ran on every
    clean lap (result["coach_ran"]); otherwise the cards are left as they are. Returns (coach, nothing_passed):
    nothing_passed means the report shows the no-pick line in their place and no Next session card."""
    if not coach or not result or not result.get("coach_ran") or result.get("fix") or result.get("stop"):
        return coach, False
    from . import tips as tips_mod
    ok = {(c.get("flag"), c.get("map_corner")) for c in result.get("candidates") or []
          if c.get("source") == "coach" and _fin(c.get("repeat_share"))
          and float(c["repeat_share"]) >= tips_mod.MIN_REPEAT_SHARE and c.get("why") != tips_mod.COACH_PEDAL_SKIP}
    out = dict(coach)
    fix, stop = coach.get("fix"), coach.get("stop")
    if fix and (fix.get("flag_id"), fix.get("corner")) not in ok:
        out["fix"], out["focus"] = None, None
    if stop and not any((stop.get("flag_id"), c) in ok for c in stop.get("corners") or []):
        out["stop"] = None
    return out, not (out.get("fix") or out.get("stop"))


def coach_writer(source: str | None) -> str | None:
    """'qwen2.5:14b' when a model worded the coach lines ('rules, worded by qwen2.5:14b'); None for the rules."""
    m = re.search(r"worded by ([^,]+)", str(source or ""))
    return m.group(1).strip() if m else None


_SHORT_REASON = (("start lap", "start"), ("pit in", "pit in"), ("pit out", "pit out"), ("out lap", "out lap"),
                 ("incomplete", "incomplete"), ("partial", "partial"), ("slower than", "slow"),
                 ("no lap time", "no time"))


def short_reason(reason: str) -> str:
    r = str(reason or "")
    return next((s for k, s in _SHORT_REASON if r.startswith(k)), r)


def lap_rows(session: dict, min_clean_laps: int = 3) -> dict:
    """The lap chart's two tabs from session.chart: every lap (the out lap at lap 0 aside) with its status, its gap
    to the best basis lap and the reason it was left out. kind: best, clean, dirty (grey "off"), excluded (text)."""
    ch = session.get("chart") or {}
    pts = [p for p in ch.get("points") or [] if p.get("reason") != "out lap"]
    has_clean = any(p["status"] == "clean" for p in pts)
    basis = [p for p in pts if p["status"] == "clean" or (p["status"] == "dirty" and not has_clean)]
    best = min((p["t"] for p in basis), default=None)
    rows = []
    for p in pts:
        r = {"label": p["label"].replace("Lap ", "L"), "x": p["x"], "t": p["t"], "status": p["status"],
             "reason": p.get("reason") or "", "short": short_reason(p.get("reason")), "gap": None, "kind": None,
             "word": p["label"].replace("Lap ", "lap ").replace("Run ", "run ")}
        if p["status"] == "excluded" or p["t"] is None or best is None:
            r["kind"] = "excluded"
        else:
            r["gap"] = round(p["t"] - best, 3)
            r["kind"] = "best" if r["gap"] < 0.0005 and p in basis else ("dirty" if p["status"] == "dirty" else "clean")
        rows.append(r)
    clean_n = int(((session.get("stats") or {}).get("valid_clean_laps")) or 0)
    return {"rows": rows, "low": clean_n < int(min_clean_laps)}


def coach_zoom_index(coach: dict | None, compare: dict | None) -> int | None:
    """The sector zoom for the old coach FIX card's mini trace: the sector holding its corner."""
    fix = (coach or {}).get("fix") or {}
    if not compare or not fix.get("corner"):
        return None
    row = next((r for r in compare.get("corners") or [] if r.get("name") == fix["corner"]), None)
    return zoom_index_at((row or {}).get("lap_pct"), compare.get("zooms"))


def render(out_path: str | Path, *, title: str, subtitle: str = "", compare: dict | None = None,
           session: dict | None = None, trend: dict | None = None, coach: dict | None = None,
           accent: list[str] | None = None, missing_ref: dict | None = None, insights: dict | None = None,
           typical: dict | None = None, ref_labels: dict | None = None, session_id: int | None = None,
           best_lap_s: float | None = None, tips: dict | None = None, min_clean_laps: int = 3,
           session_empty: str | None = None) -> Path:
    """Write the report. Each section dict is produced by its module; None skips the section. tips: the
    tips.build result (FIX and STOP cards, follow-through lines, Braking panel); a problem turning it into the
    view shows as one line in the Braking panel and never stops the report. min_clean_laps: below this many clean
    laps Avg5, sigma and typical-lap numbers show '--' (MIN_CLEAN_LAPS_FOR_STATS). session_empty: why a session
    export gave no valid lap at all (the report then shows one empty-state line per session panel)."""
    brk = None
    if tips:
        try:
            brk = tips_view(tips, compare)
        except Exception as e:
            brk = _empty_view()
            brk["reason"] = FAILED_LINE.format(why=f"{type(e).__name__}: {e}")
        coach, brk["coach_hidden"] = coach_cards(coach, tips)
        if session:
            brk["session_clean"] = (session.get("stats") or {}).get("valid_clean_laps")
    html = _env().get_template("report.html.j2").render(
        title=title, subtitle=subtitle, compare=compare, session=session, trend=trend, coach=coach,
        accent=accent or [], missing_ref=missing_ref, insights=insights, typical=typical,
        ref_labels=ref_labels or {}, glossary=GLOSSARY, version=REPORT_VERSION, session_id=session_id,
        best_lap_s=best_lap_s, brk=brk, coach_zi=coach_zoom_index(coach, compare), min_clean=int(min_clean_laps),
        session_empty=session_empty, lap_rows=lap_rows(session, min_clean_laps) if session else None,
        coach_by=coach_writer((coach or {}).get("source")),
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    _share_chartjs(out.parent)
    _share_photo(out.parent)
    return out


CHARTJS = Path(__file__).parent / "assets" / "chart.umd.js"


def _share_chartjs(folder: Path) -> None:
    """One copy of Chart.js beside the reports, for a report opened as a file (the app serves /assets instead)."""
    dest = folder / CHARTJS.name
    try:
        if CHARTJS.exists() and (not dest.exists() or dest.stat().st_size != CHARTJS.stat().st_size):
            dest.write_bytes(CHARTJS.read_bytes())
    except OSError:
        pass                                           # charts then need the app; the report itself is written


BG_PHOTO = Path(__file__).parent / "assets" / "app-bg.jpg"


def _share_photo(folder: Path) -> None:
    """The background photo beside the reports, for a report opened as a file."""
    dest = folder / BG_PHOTO.name
    try:
        if BG_PHOTO.exists() and (not dest.exists() or dest.stat().st_size != BG_PHOTO.stat().st_size):
            dest.write_bytes(BG_PHOTO.read_bytes())
    except OSError:
        pass                                           # the report just has no photo when opened as a file
