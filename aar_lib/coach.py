"""Coaching layer. Code decides, the LLM (optional) only rewords. Works fully without Ollama.

TODO (later worker): setup-symptom flags from own-lap channels (tire temp spread, ride height, bottoming).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import numpy as np

from . import stability, techniques

# ---------- thresholds (documented in docs/metrics.md) ----------
OVERDRIVE_BRAKE_LATER_M = 5        # brake_diff_m below minus this
OVERDRIVE_MIN_SPEED_KPH = 3        # min speed lower than ref by more than this
OVERDRIVE_THROTTLE_LATE_M = 8
OVERBRAKE_PEAK_DIFF = 0.10
OVERBRAKE_MIN_SPEED_KPH = 5
COAST_EXTRA_M = 30
LATE_THROTTLE_M = 20
CURB_LOSS_S = 0.3
SECTOR_SIGMA_S = 0.2
LOCKUP_RATIO = 0.85                # front wheel speed under 85% of car speed
LOCKUP_BRAKE = 0.3
WHEELSPIN_RATIO = 1.08             # rear wheel speed over 108% of car speed
WHEELSPIN_THROTTLE = 0.5
MIN_EVENT_SAMPLES = 6              # 0.1s at 60 Hz

HABIT_FLAGS = ("overdriving_entry", "overbraking", "coasting", "low_gear")
PRIORITY = ["overbraking", "overdriving_entry", "low_gear", "coasting", "late_throttle", "lockup", "wheelspin", "instability", "ref_curb_use"]


@dataclass
class Flag:
    id: str
    corner: str | None
    severity_s: float
    evidence: dict = field(default_factory=dict)
    text: str = ""
    label: str | None = None       # how text names the corner: sector and distance ("S5 (corner at 3896 m)"); corner stays the key

    @property
    def shown(self) -> str | None:
        return self.label or self.corner


# ---------- rules ----------

def corner_flags(rows: list[dict], *, same_rig: bool) -> list[Flag]:
    """same_rig: the reference is your own lap (braking._same_rig). Overbraking compares pedal travel (Brake 0..1),
    so it only fires on the same rig, never against another driver's pedal (#10)."""
    out: list[Flag] = []
    for r in rows:
        name, lost = r["name"], max(float(r["time_lost_s"]), 0.0)
        lab = r.get("label") or name
        first = len(out)
        dmin = r["ref_min_kph"] - r["me_min_kph"]
        bd, tl = r.get("brake_diff_m"), r.get("throttle_late_m")
        ev = {"corner": name, "time_lost_s": round(lost, 2), "me_min_kph": round(r["me_min_kph"]),
              "ref_min_kph": round(r["ref_min_kph"])}
        if bd is not None and tl is not None and bd < -OVERDRIVE_BRAKE_LATER_M and dmin > OVERDRIVE_MIN_SPEED_KPH \
                and tl > OVERDRIVE_THROTTLE_LATE_M:
            e = ev | {"brake_later_m": round(-bd), "throttle_late_m": round(tl)}
            out.append(Flag("overdriving_entry", name, lost, e,
                            f"You brake {e['brake_later_m']}m later than the reference but apex "
                            f"{round(dmin)} km/h slower ({e['me_min_kph']} vs {e['ref_min_kph']}) and reach full "
                            f"throttle {e['throttle_late_m']}m later. Brake a touch earlier and carry speed to the apex."))
        if same_rig and r["me_peak_brake"] - r["ref_peak_brake"] > OVERBRAKE_PEAK_DIFF \
                and dmin > OVERBRAKE_MIN_SPEED_KPH:
            e = ev | {"me_peak_pct": round(r["me_peak_brake"] * 100), "ref_peak_pct": round(r["ref_peak_brake"] * 100)}
            out.append(Flag("overbraking", name, lost, e,
                            f"Peak brake {e['me_peak_pct']}% vs {e['ref_peak_pct']}% and minimum speed "
                            f"{e['me_min_kph']} vs {e['ref_min_kph']} km/h. Squeeze to a lower peak and bleed the brake "
                            f"off into the apex instead of dropping it."))
        if r["me_coast_m"] - r["ref_coast_m"] > COAST_EXTRA_M:
            e = ev | {"me_coast_m": round(r["me_coast_m"]), "ref_coast_m": round(r["ref_coast_m"])}
            avg_ms = max((r["me_min_kph"] + r["ref_min_kph"]) / 2 / 3.6, 1)
            sev = (r["me_coast_m"] - r["ref_coast_m"]) / avg_ms * 0.1   # rough: coasting costs about 10% of that time
            out.append(Flag("coasting", name, sev, e,
                            f"{e['me_coast_m']}m with no pedal input vs {e['ref_coast_m']}m for the reference. "
                            f"Go from brake straight to throttle."))
        if tl is not None and tl > LATE_THROTTLE_M:
            e = ev | {"throttle_late_m": round(tl)}
            out.append(Flag("late_throttle", name, lost * 0.5, e,
                            f"Full throttle {e['throttle_late_m']}m later than the reference on exit."))
        mg, rg = r.get("me_apex_gear"), r.get("ref_apex_gear")
        if mg and rg and mg < rg:
            e = ev | {"me_gear": mg, "ref_gear": rg, "steer_extra_pct": r.get("steer_extra_pct")}
            out.append(Flag("low_gear", name, lost * 0.4, e,
                            f"You take {lab} in gear {mg}, the reference in gear {rg}. One gear too low drags the "
                            f"rear on entry and makes you slow the car more than needed."))
        if r.get("ref_off_track") and lost > CURB_LOSS_S:
            out.append(Flag("ref_curb_use", name, lost * 0.5, ev,
                            f"The reference goes over the curbs or past track limits here. Watch the ghost "
                            f"through {lab} before changing your braking."))
        for f in out[first:]:
            f.label = lab
    return out


def sector_flags(sectors: list[dict] | None) -> list[Flag]:
    if not sectors:
        return []
    worst = max(sectors, key=lambda s: s["sigma"])
    if worst["sigma"] <= SECTOR_SIGMA_S:
        return []
    e = {"sector": worst["name"], "sigma_s": round(worst["sigma"], 2), "best_s": round(worst["best"], 3),
         "median_s": round(worst["median"], 3)}
    return [Flag("inconsistent_sector", None, worst["median"] - worst["best"], e,
                 f"{worst['name']} varies the most (sigma {e['sigma_s']}s). Median {e['median_s']}s vs best "
                 f"{e['best_s']}s: repeat your best line there before chasing new time.")]


def _events(mask: np.ndarray, min_len: int) -> list[int]:
    """Start indexes of runs of True at least min_len long."""
    starts, run = [], 0
    for i, v in enumerate(mask):
        run = run + 1 if v else 0
        if run == min_len:
            starts.append(i - min_len + 1)
    return starts


def lockup_mask(speed, lf_speed, rf_speed, brake) -> np.ndarray:
    """Samples where a front wheel is locking: car over 15 m/s, Brake over LOCKUP_BRAKE and the slower front
    wheel under LOCKUP_RATIO of car speed. Pure; shared by wheel_flags and braking.py (metric 5)."""
    v = np.asarray(speed)
    front = np.minimum(np.asarray(lf_speed), np.asarray(rf_speed))
    return (v > 15) & (np.asarray(brake) > LOCKUP_BRAKE) & (front < v * LOCKUP_RATIO)


def lockup_starts(speed, lf_speed, rf_speed, brake, min_len: int = MIN_EVENT_SAMPLES) -> list[int]:
    """Start indexes of front lockups: lockup_mask held for at least min_len samples."""
    return _events(lockup_mask(speed, lf_speed, rf_speed, brake), min_len)


WHEEL_CORNER_GAP = 0.05           # a lockup or wheelspin belongs to a corner within 5% of the lap


def corner_at(corners: list[dict], pct: float) -> dict | None:
    """The corner a wheel event at pct belongs to (nearest, across start/finish), else None."""
    return stability.nearest_corner(corners, pct, WHEEL_CORNER_GAP)


def wheel_flags(own_df, corners: list[dict]) -> list[Flag]:
    """Lockups and wheelspin from wheel speeds. Own laps only (reference CSVs lack wheel speeds)."""
    need = {"LFspeed", "RFspeed", "LRspeed", "RRspeed", "Speed", "Brake", "Throttle", "LapDistPct"}
    if own_df is None or not need.issubset(own_df.columns):
        return []
    v = own_df["Speed"].to_numpy()
    fast = v > 15
    rear = np.maximum(own_df["LRspeed"].to_numpy(), own_df["RRspeed"].to_numpy())
    lock = lockup_mask(v, own_df["LFspeed"].to_numpy(), own_df["RFspeed"].to_numpy(), own_df["Brake"].to_numpy())
    spin = fast & (own_df["Throttle"].to_numpy() > WHEELSPIN_THROTTLE) & (rear > v * WHEELSPIN_RATIO)
    pct = own_df["LapDistPct"].to_numpy()
    out = []
    for kind, mask, verb in (("lockup", lock, "Front lockup"), ("wheelspin", spin, "Rear wheelspin")):
        for s in _events(mask, stability.min_samples(MIN_EVENT_SAMPLES, stability.sample_rate_hz(own_df))):
            row = corner_at(corners, pct[s])
            name = row["name"] if row else None
            lab = (row.get("label") or name) if row else None
            e = {"lap_pct": round(float(pct[s]) * 100), "corner": name}
            out.append(Flag(kind, name, 0.1, e, f"{verb} at {e['lap_pct']}% of the lap"
                                                 f"{' (' + lab + ')' if lab else ''}.", label=lab))
    return out


def stability_flags(stab: dict | None) -> list[Flag]:
    """A real moment (big countersteer) at a corner where the reference had none."""
    if not stab:
        return []
    ref_corners = {e.get("corner") for e in stab.get("ref", [])}
    out = []
    for e in stab.get("me", []):
        if e["severity"] == "moment" and e.get("corner") and e["corner"] not in ref_corners:
            ev = {"corner": e["corner"], "lap_pct": round(e["lap_pct"] * 100), "peak_yaw": e["peak_yaw"]}
            lab = e.get("label") or e["corner"]
            out.append(Flag("instability", e["corner"], 0.2, ev,
                            f"The car stepped out at {lab} ({ev['lap_pct']}% of the lap) and you caught it. "
                            f"The reference was calm there.", label=lab))
    return out


def all_flags(compare: dict, session: dict | None, *, same_rig: bool) -> list[Flag]:
    rows = compare["corners"]
    return corner_flags(rows, same_rig=same_rig) + sector_flags(session["sectors"] if session else None) + \
        wheel_flags(compare.get("_me_df"), rows) + stability_flags(compare.get("stability"))


# ---------- choosing what to say ----------

def _prev_corner_flags(con, s: dict) -> set[tuple[str, str]]:
    """(flag_id, corner) pairs that fired in the previous session on this combo."""
    prev = con.execute("""SELECT id FROM sessions WHERE combo=? AND started_at < ? ORDER BY started_at DESC LIMIT 1""",
                       (s["combo"], s["started_at"])).fetchone()
    if not prev:
        return set()
    lap = con.execute("SELECT lap_id FROM laps WHERE session_id=? AND is_own=1 ORDER BY lap_time_s LIMIT 1",
                      (prev["id"],)).fetchone()
    # the reference the previous session's report used (its stored choice), else the combo default
    from . import db
    ref_id = db.session_choice(con, prev["id"]) or db.combo_choice(con, s["combo"])
    ref = {"lap_id": ref_id} if ref_id else None
    if not lap or not ref:
        return set()
    from .braking import _same_rig      # braking imports coach, so not at module level
    rows = []
    for c in con.execute("SELECT * FROM lap_corners WHERE lap_id=? AND ref_lap_id=?", (lap["lap_id"], ref["lap_id"])):
        rows.append({"name": c["corner_name"], "time_lost_s": c["time_lost_s"], "me_min_kph": c["min_speed_kph"],
                     "ref_min_kph": c["ref_min_speed_kph"], "brake_diff_m": c["brake_diff_m"],
                     "throttle_late_m": c["throttle_late_m"], "me_peak_brake": c["peak_brake"],
                     "ref_peak_brake": c["ref_peak_brake"], "me_coast_m": c["coast_m"], "ref_coast_m": c["ref_coast_m"],
                     "ref_off_track": bool(c["ref_off_track"]),
                     "me_apex_gear": c["apex_gear"], "ref_apex_gear": c["ref_apex_gear"]})   # NULL on old rows
    return {(f.id, f.corner) for f in corner_flags(rows, same_rig=_same_rig(con, ref))}


def pick_focus(flags: list[Flag], repeated: set[tuple[str, str]]) -> dict:
    corner_level = [f for f in flags if f.corner and f.id in PRIORITY]
    fix = None
    if corner_level:
        by_corner: dict[str, list[Flag]] = {}
        for f in corner_level:
            by_corner.setdefault(f.corner, []).append(f)
        # rank corners by time at stake, repeated problems first
        def corner_score(name):
            fs = by_corner[name]
            rep = any((f.id, f.corner) in repeated for f in fs)
            return (rep, max(f.evidence.get("time_lost_s", 0) for f in fs))
        top = max(by_corner, key=corner_score)
        fs = sorted(by_corner[top], key=lambda f: PRIORITY.index(f.id))
        fix = {"flag": fs[0], "corner": top, "extra": fs[1:]}

    stop = None
    habits = [f for f in flags if f.id in HABIT_FLAGS and not (fix and f is fix["flag"])]
    if habits:
        counts: dict[str, list[Flag]] = {}
        for f in habits:
            counts.setdefault(f.id, []).append(f)
        hid = max(counts, key=lambda k: (len(counts[k]), sum(f.severity_s for f in counts[k])))
        stop = {"flag_id": hid, "flags": counts[hid]}
    return {"fix": fix, "stop": stop}


_STOP_TITLES = {
    "overdriving_entry": "Stop braking late and over-slowing",
    "overbraking": "Stop stamping on the brake",
    "coasting": "Stop coasting between pedals",
    "low_gear": "Stop going down one gear too many",
}
_FIX_TITLES = {
    "overbraking": "Brake lighter, carry more speed",
    "overdriving_entry": "Brake earlier, apex faster",
    "coasting": "Close the gap between brake and throttle",
    "late_throttle": "Get to full throttle sooner",
    "lockup": "Stop the front locking",
    "wheelspin": "Smoother throttle on exit",
    "instability": "Settle the car on entry",
    "low_gear": "Hold one gear higher",
    "ref_curb_use": "Study the reference line",
}


def compose(focus: dict, own_ref: bool = False) -> dict:
    out = {"fix": None, "stop": None}
    if focus["fix"]:
        f = focus["fix"]["flag"]
        text = f.text
        for x in focus["fix"]["extra"]:
            if x.id == "ref_curb_use":
                text += " " + x.text.split(". ")[0] + "."
        how = techniques.how_to(f.id, f.evidence, own_ref)
        curb = next((x for x in focus["fix"]["extra"] if x.id == "ref_curb_use"), None)
        if how and curb:
            how["steps"] = [techniques.how_to("ref_curb_use", {}, own_ref)["steps"][0]] + how["steps"]
        gear = next((x for x in focus["fix"]["extra"] if x.id == "low_gear"), None)
        if how and gear:
            how["steps"] = [f"Stay in gear {gear.evidence['ref_gear']} (one fewer downshift). The car settles and needs less braking."] + how["steps"]
            how["targets"] = [f"Gear {gear.evidence['ref_gear']} at the apex"] + how["targets"]
        out["fix"] = {"title": _FIX_TITLES[f.id], "text": text, "how": how,
                      "evidence": {k: v for k, v in f.evidence.items()}, "flag_id": f.id, "corner": f.corner,
                      "label": f.shown,
                      "time_lost_s": f.evidence.get("time_lost_s")}
    if focus["stop"]:
        fs = focus["stop"]["flags"]
        places = [short_place(f.shown) for f in fs if f.corner]
        names = ", ".join(places)
        text, ev = _stop_text(focus["stop"]["flag_id"], fs)
        if len(places) > 1:
            where = f" Also at: {names}."
        elif places and fs[0].shown not in text:       # one corner (#16): name it once, never "Also at" itself
            where = f" At: {names}."
        else:
            where = ""
        top = max(fs, key=lambda f: f.severity_s)
        how = techniques.how_to(focus["stop"]["flag_id"], top.evidence, own_ref)
        if how:
            how["targets"] = [f"{top.shown}: {t}" for t in how["targets"]]
        out["stop"] = {"title": _STOP_TITLES[focus["stop"]["flag_id"]], "text": text + where, "how": how,
                       "evidence": {"corners": names} | ev, "flag_id": focus["stop"]["flag_id"],
                       "corners": [f.corner for f in fs if f.corner]}
    return out


def _rng(vals: list[float]) -> str:
    lo, hi = round(min(vals)), round(max(vals))
    return f"{lo}" if lo == hi else f"{lo} to {hi}"


def short_place(label: str) -> str:
    """'S2 (corner at 1156 m)' -> 'S2 1156 m' for lists; a name the driver typed stays as it is."""
    m = re.fullmatch(r"(S\d+) \(corner at (\d+) m\)", str(label or "").strip())
    return f"{m.group(1)} {m.group(2)} m" if m else str(label or "")


def _stop_text(fid: str, fs: list[Flag]) -> tuple[str, dict]:
    """One sentence covering every corner where the habit showed up."""
    if len(fs) == 1:
        return fs[0].text, fs[0].evidence
    E = [f.evidence for f in fs]
    if fid == "overdriving_entry":
        ev = {"brake_later_m": _rng([e["brake_later_m"] for e in E]),
              "slower_kph": _rng([e["ref_min_kph"] - e["me_min_kph"] for e in E]),
              "throttle_late_m": _rng([e["throttle_late_m"] for e in E])}
        return (f"You brake {ev['brake_later_m']}m later than the reference, then apex {ev['slower_kph']} km/h slower "
                f"and reach full throttle {ev['throttle_late_m']}m later. Brake a touch earlier and carry speed to the apex."), ev
    if fid == "overbraking":
        ev = {"extra_peak_pct": _rng([e["me_peak_pct"] - e["ref_peak_pct"] for e in E]),
              "slower_kph": _rng([e["ref_min_kph"] - e["me_min_kph"] for e in E])}
        return (f"Your peak brake is {ev['extra_peak_pct']} points above the reference and you apex "
                f"{ev['slower_kph']} km/h slower. Lower peak, then bleed the brake off into the apex."), ev
    if fid == "low_gear":
        ev = {"me_gear": _rng([e["me_gear"] for e in E]), "ref_gear": _rng([e["ref_gear"] for e in E])}
        return ("You are one gear lower than the reference at the apex. Stop one downshift earlier and let the "
                "higher gear carry speed through the corner."), ev
    ev = {"extra_coast_m": _rng([e["me_coast_m"] - e["ref_coast_m"] for e in E])}
    return f"{ev['extra_coast_m']}m more coasting than the reference per corner. Go from brake straight to throttle.", ev


# ---------- optional LLM wording ----------

_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def numbers_ok(reply: str, evidence: dict) -> bool:
    """Every number in the reply must appear in the evidence (as written there)."""
    allowed = set()
    for v in evidence.values():
        allowed.update(_NUM.findall(str(v)))
    return all(n in allowed for n in _NUM.findall(reply))


def word_it(item: dict, cfg: dict) -> tuple[str, str]:
    """Return (text, source). Falls back to the template text on any problem."""
    if not item or not cfg.get("ollama_enabled"):
        return (item or {}).get("text", ""), "rules"
    try:
        import requests
        prompt = ("You are a concise sim racing coach. Rewrite the advice below for the driver in at most 25 words. "
                  "Use only numbers that appear in the evidence. No new numbers, no hedging.\n"
                  f"Evidence: {json.dumps(item['evidence'])}\nAdvice: {item['text']}\nRewrite:")
        r = requests.post(f"{cfg['ollama_url'].rstrip('/')}/api/generate",
                          json={"model": cfg["ollama_model"], "prompt": prompt, "stream": False,
                                "options": {"temperature": 0.2}},
                          timeout=cfg.get("ollama_timeout_s", 60))
        r.raise_for_status()
        reply = r.json().get("response", "").strip()
        if reply and len(reply.split()) <= 40 and numbers_ok(reply, item["evidence"]):
            return reply, f"rules, worded by {cfg['ollama_model']}"
    except Exception:
        pass
    return item["text"], "rules"


# ---------- training blocks ----------

def _block_target(fix: dict, *, same_rig: bool) -> tuple[str, float, str] | None:
    """None when the fix cannot be a block: overbraking against another rig (pedal travel is not comparable)."""
    ev, fid = fix["evidence"], fix["flag_id"]
    if fid == "overbraking" and not same_rig:
        return None
    if fid == "overbraking":
        return "peak_brake_gap", 0.05, f"peak brake within 5 points of the reference at {fix.get('label') or fix['corner']}"
    if fid == "coasting":
        return "coast_gap_m", 15, f"coasting within 15m of the reference at {fix.get('label') or fix['corner']}"
    if fid == "overdriving_entry":
        return "min_speed_gap_kph", 3, f"minimum speed within 3 km/h of the reference at {fix.get('label') or fix['corner']}"
    if fid == "late_throttle":
        return "throttle_late_m", 10, f"full throttle within 10m of the reference at {fix.get('label') or fix['corner']}"
    half = round(ev.get("time_lost_s", 0.5) / 2, 2)
    return "time_lost_s", half, f"lose under {half}s at {fix.get('label') or fix['corner']}"


def _metric_value(con, metric: str, corner: str, lap_id: str, ref_lap_id: str):
    c = con.execute("SELECT * FROM lap_corners WHERE lap_id=? AND ref_lap_id=? AND corner_name=?",
                    (lap_id, ref_lap_id, corner)).fetchone()
    if not c:
        return None
    return {"peak_brake_gap": c["peak_brake"] - c["ref_peak_brake"],
            "coast_gap_m": c["coast_m"] - c["ref_coast_m"],
            "min_speed_gap_kph": c["ref_min_speed_kph"] - c["min_speed_kph"],
            "throttle_late_m": c["throttle_late_m"] if c["throttle_late_m"] is not None else 999,
            "time_lost_s": c["time_lost_s"]}[metric]


def update_block(con, s: dict, fix: dict | None, lap_id: str, ref_lap_id: str, *, same_rig: bool) -> dict | None:
    """Advance or start the training block for this combo. Safe to call repeatedly for one session.
    same_rig False: an active overbraking block (stored before #10) ends as expired, since its peak brake gap would
    be judged against another driver's pedal, and no new overbraking block starts."""
    blk = con.execute("SELECT * FROM focus_blocks WHERE combo=? AND status='active' ORDER BY id DESC LIMIT 1",
                      (s["combo"],)).fetchone()
    if blk and not same_rig and blk["metric"] == "peak_brake_gap":
        con.execute("UPDATE focus_blocks SET status='expired' WHERE id=?", (blk["id"],))
        con.commit()
        blk = None
    if blk and blk["last_session_id"] != s["id"] and blk["started_session_id"] != s["id"]:
        val = _metric_value(con, blk["metric"], blk["corner_name"], lap_id, ref_lap_id)
        hit = val is not None and val <= blk["target"]
        hits = blk["hits_in_row"] + 1 if hit else 0
        done = blk["sessions_done"] + 1
        status = "done" if hits >= 2 else ("expired" if done >= blk["sessions_planned"] + 2 else "active")
        con.execute("UPDATE focus_blocks SET hits_in_row=?, sessions_done=?, last_session_id=?, status=? WHERE id=?",
                    (hits, done, s["id"], status, blk["id"]))
        con.commit()
        blk = con.execute("SELECT * FROM focus_blocks WHERE id=?", (blk["id"],)).fetchone()
        if blk["status"] != "active":
            blk = None
    target_ = _block_target(fix, same_rig=same_rig) if (not blk and fix) else None
    if target_:
        metric, target, text = target_
        bid = con.execute("""INSERT INTO focus_blocks (combo, flag_id, corner_name, label, metric, target,
                             started_session_id, sessions_planned, sessions_done, hits_in_row, last_session_id)
                             VALUES (?,?,?,?,?,?,?,3,1,0,?)""",
                          (s["combo"], fix["flag_id"], fix["corner"], text, metric, target, s["id"], s["id"])).lastrowid
        con.commit()
        blk = con.execute("SELECT * FROM focus_blocks WHERE id=?", (bid,)).fetchone()
    if not blk:
        return None
    return {"session_no": min(blk["sessions_done"], blk["sessions_planned"]), "sessions_planned": blk["sessions_planned"],
            "label": f"{blk['corner_name']}", "target_text": blk["label"], "flag_id": blk["flag_id"]}


def _block_targets(block: dict, flags: list[Flag]) -> list[str]:
    """Step targets for the active block, computed from THIS session's numbers at the block's corner."""
    f = next((x for x in flags if x.id == block["flag_id"] and x.corner == block["label"]), None)
    if not f:
        return [f"{block['label']}: the problem did not show up this session. Repeat the drill to confirm."]
    how = techniques.how_to(f.id, f.evidence)
    return how["targets"] if how else []


# ---------- wording when the reference is your own lap ----------

_REF_WORD = re.compile(r"\breference\b")


def relabel(text: str, long: str, word: str) -> str:
    """Rule texts say 'the reference'. When the reference is your own PB, say so instead."""
    if not isinstance(text, str):
        return text
    text = text.replace("The reference's", long[0].upper() + long[1:] + "'s").replace("the reference's", long + "'s")
    text = text.replace("The reference", long[0].upper() + long[1:]).replace("the reference", long)
    return _REF_WORD.sub(word, text)


def _relabel_all(obj, long: str, word: str):
    if isinstance(obj, str):
        return relabel(obj, long, word)
    if isinstance(obj, list):
        return [_relabel_all(x, long, word) for x in obj]
    if isinstance(obj, dict):
        return {k: (_relabel_all(v, long, word) if k not in ("evidence", "flag_id", "corner", "corners") else v) for k, v in obj.items()}
    return obj


# ---------- entry point used by the pipeline ----------

def build_coach(con, s: dict, session: dict | None, compare: dict, trend: dict | None, cfg: dict,
                ref_label: dict | None = None, blocks: bool = True, min_clean_laps: int = 3, *,
                same_rig: bool) -> dict:
    """ref_label: set when the reference is your own lap ({"long": "your best lap", "word": "PB"}).
    blocks: training blocks need a fixed reference, so they only run against a Garage 61 reference.
    same_rig: the reference is your own lap (braking._same_rig); overbraking only compares on the same rig."""
    flags = all_flags(compare, session, same_rig=same_rig)
    shown = {r["name"]: r.get("label") or r["name"] for r in compare.get("corners") or []}
    focus = pick_focus(flags, _prev_corner_flags(con, s))
    items = compose(focus, own_ref=ref_label is not None)
    if ref_label:
        items = {k: _relabel_all(v, ref_label["long"], ref_label["word"]) for k, v in items.items()}
    block = update_block(con, s, items["fix"], compare["me"]["lap_id"], compare["ref"]["lap_id"],
                         same_rig=same_rig) if blocks else None

    sources = set()
    for k in ("fix", "stop"):
        if items[k]:
            items[k]["text"], src = word_it(items[k], cfg)
            sources.add(src)
    focus_item = None
    if block:
        focus_item = {"title": f"Block {block['session_no']} of {block['sessions_planned']}: {shown.get(block['label'], block['label'])}",
                      "text": f"Goal: {block['target_text']}.",
                      "targets": _block_targets(block, flags),
                      "plan": techniques.SESSION_PLAN}
    elif session and int(session["stats"].get("valid_clean_laps") or 0) >= int(min_clean_laps):
        st = session["stats"]
        focus_item = {"title": "Consistency", "text": f"Average of best 5 is {st['avg5_s'] - st['best_lap_s']:.2f}s off your best."}
    if ref_label and focus_item:
        focus_item = _relabel_all(focus_item, ref_label["long"], ref_label["word"])
    return {"fix": items["fix"], "stop": items["stop"], "focus": focus_item, "block": None,
            "source": ", ".join(sorted(sources)) if sources else None, "flags": flags}
