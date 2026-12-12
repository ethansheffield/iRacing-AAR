"""Pull new sessions from the Garage 61 API into the inbox, in the same file formats as manual exports.

For each new or grown event:
  - one session export CSV per session in the event (your laps only), same columns as the website export
  - the telemetry CSV of your best lap in each session
Reference laps listed by id in config are fetched once.
Then the normal pipeline (aar.py run) processes the inbox like manual drops.
"""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db
from .g61_api import G61, G61Error, seconds

SESSION_TYPES = {1: "Practice", 2: "Qualifying", 3: "Race"}
EXPORT_COLUMNS = ["Run", "Lap", "Lap time", "Started at", "Driver", "Clean", "Pit in", "Pit out", "Track temp",
                  "Track usage", "Air temperature", "Cloud cover", "Air density", "Air pressure", "Wind velocity",
                  "Wind direction", "Relative humidity", "Fog level", "Precipitation", "Track Wetness", "Fuel level",
                  "Fuel used", "Fuel added"]

SYNC_VERSION = "2"     # bump when export building changes: forces a re-pull of the last G61_SYNC_DAYS

SYNC_SCHEMA = """
CREATE TABLE IF NOT EXISTS synced_events (event_id TEXT PRIMARY KEY, lap_count INTEGER, synced_at TEXT);
CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS api_usage (day TEXT PRIMARY KEY, requests INTEGER NOT NULL DEFAULT 0);
"""


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def requests_today(con) -> int:
    con.executescript(SYNC_SCHEMA)
    r = con.execute("SELECT requests FROM api_usage WHERE day=?", (_today(),)).fetchone()
    return r["requests"] if r else 0


def make_spender(con, budget: int):
    """Counts every API request per UTC day and refuses once the budget is used."""
    def spend() -> bool:
        if requests_today(con) >= budget:
            return False
        con.execute("INSERT INTO api_usage VALUES (?,1) ON CONFLICT(day) DO UPDATE SET requests=requests+1", (_today(),))
        con.commit()
        return True
    return spend

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe(text: str) -> str:
    """Windows-safe filename part that keeps the ' - ' separators intact."""
    return _BAD.sub("_", str(text or "")).replace(" - ", " _ ").strip() or "unknown"


def track_name(t: dict | None) -> str:
    if not t:
        return "Unknown track"
    return " ".join(x for x in (t.get("name"), t.get("variant")) if x).strip()


def driver_name(d: dict | None) -> str:
    if not d:
        return "Unknown"
    return " ".join(x for x in (d.get("firstName"), d.get("lastName")) if x).strip() or d.get("slug", "Unknown")


def _num(v):
    if isinstance(v, dict):
        return v.get("number", v.get("id"))
    return v


def lap_label(t: float) -> str:
    m, s = divmod(t, 60)
    return f"{int(m):02d}.{s:06.3f}"


def lap_filename(lap: dict, driver: str | None = None) -> str:
    t = seconds(lap.get("lapTime")) or 0
    return (f"Garage 61 - {safe(driver or driver_name(lap.get('driver')))} - {safe((lap.get('car') or {}).get('name', 'Unknown car'))}"
            f" - {safe(track_name(lap.get('track')))} - {lap_label(t)} - {lap['id']}.csv")


def export_rows(laps: list[dict], driver: str) -> list[dict]:
    n_sec = max((len(l.get("sectors") or []) for l in laps), default=0)
    rows = []
    for l in sorted(laps, key=lambda x: x.get("startTime") or ""):
        r = {
            "Run": _num(l.get("run")), "Lap": l.get("lapNumber"), "Lap time": seconds(l.get("lapTime")),
            "Started at": l.get("startTime"), "Driver": driver, "Clean": int(bool(l.get("clean"))),
            "Pit in": int(bool(l.get("pitIn"))), "Pit out": int(bool(l.get("pitOut"))),
            "Track temp": l.get("trackTemp"), "Track usage": l.get("trackUsage"), "Air temperature": l.get("airTemp"),
            "Cloud cover": l.get("clouds"), "Air density": l.get("airDensity"), "Air pressure": l.get("airPressure"),
            "Wind velocity": l.get("windVel"), "Wind direction": l.get("windDir"),
            "Relative humidity": l.get("relativeHumidity"), "Fog level": l.get("fogLevel"),
            "Precipitation": l.get("precipitation"), "Track Wetness": l.get("trackWetness"),
            "Fuel level": l.get("fuelLevel"), "Fuel used": l.get("fuelUsed"), "Fuel added": l.get("fuelAdded"),
        }
        # out laps: the website export numbers them 0; mirror that so the session filter treats them the same
        if r["Pit out"]:
            r["Lap"] = 0 if r["Lap"] is None else r["Lap"]
        secs = l.get("sectors") or []
        for i in range(n_sec):
            s = secs[i] if i < len(secs) else None
            ok = s and not s.get("incomplete") and s.get("sectorTime") is not None
            r[f"Sector {i + 1}"] = seconds(s["sectorTime"]) if ok else ""
        if l.get("incomplete"):
            r[f"Sector {n_sec}"] = ""          # forces the 'incomplete lap' rule
        # note: 'missing' means missing telemetry data, not a bad lap, so it must not reject the lap
        rows.append(r)
    return rows


def write_export(path: Path, rows: list[dict]) -> None:
    cols = EXPORT_COLUMNS + sorted({k for r in rows for k in r if k.startswith("Sector ")}, key=lambda c: int(c.split()[-1]))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})


def _best_lap(laps: list[dict]) -> dict | None:
    timed = [l for l in laps if seconds(l.get("lapTime")) and not l.get("pitIn") and not l.get("pitOut")
             and not l.get("incomplete") and l.get("canViewTelemetry", True)]
    clean = [l for l in timed if l.get("clean")]
    pool = clean or timed
    return min(pool, key=lambda l: seconds(l["lapTime"])) if pool else None


def sync(con, *, token: str, inbox_dir: str, base_url: str, days: int, max_requests: int,
         reference_lap_ids: list[str] | None = None, save_raw_dir: str | None = None, log=print,
         daily_budget: int = 150, min_interval_s: float = 1.5, status: dict | None = None,
         own_sessions: bool = True) -> list[Path]:
    con.executescript(SYNC_SCHEMA)
    api = G61(token, base_url, max_requests=max_requests, log=log, min_interval_s=min_interval_s,
              spend=make_spender(con, daily_budget))
    if status is not None:
        status["api"] = api
    inbox = Path(inbox_dir)
    inbox.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    cached = con.execute("SELECT value FROM sync_state WHERE key='me'").fetchone()
    if cached and not save_raw_dir:
        me = json.loads(cached["value"])          # who you are does not change: one request saved per sync
    else:
        me = api.me()
        con.execute("INSERT OR REPLACE INTO sync_state VALUES ('me', ?)",
                    (json.dumps({k: me.get(k) for k in ("id", "slug", "firstName", "lastName")}),))
        con.commit()
    my_id, my_name = me.get("id"), driver_name(me)
    _save(save_raw_dir, "me.json", me)

    ver = con.execute("SELECT value FROM sync_state WHERE key='version'").fetchone()
    if not ver or ver["value"] != SYNC_VERSION:
        con.execute("DELETE FROM synced_events")
        con.execute("DELETE FROM sync_state WHERE key='last_sync'")
        con.execute("INSERT OR REPLACE INTO sync_state VALUES ('version', ?)", (SYNC_VERSION,))
        con.commit()
        log(f"Sync format updated, re-pulling the last {days} days.")
    row = con.execute("SELECT value FROM sync_state WHERE key='last_sync'").fetchone()
    since = datetime.fromisoformat(row["value"]) - timedelta(hours=6) if row else \
        datetime.now(timezone.utc) - timedelta(days=days)
    started = datetime.now(timezone.utc)
    clean = False

    try:
        events = api.events_since(since) if own_sessions else []
        for ev in sorted(events, key=lambda e: e.get("startedAt") or ""):
            known = con.execute("SELECT lap_count FROM synced_events WHERE event_id=?", (ev["id"],)).fetchone()
            if known and known["lap_count"] == ev.get("lapCount"):
                continue
            detail = api.event(ev["id"])
            _save(save_raw_dir, f"event_{ev['id']}.json", detail)
            mine = [l for l in detail.get("laps", [])
                    if (l.get("driver") or {}).get("id") in (my_id, None)]
            sessions = detail.get("sessions") or []
            by_session: dict = {}
            for l in mine:
                by_session.setdefault(_num(l.get("session")), []).append(l)
            for sess_key, laps in by_session.items():
                stype = _session_type(laps, sessions, sess_key)
                started_at = min((l.get("startTime") or "") for l in laps) or ev.get("startedAt") or ""
                ts = _ts(started_at)
                exp = inbox / f"Garage 61 - {stype} - Export - {ts}.csv"
                write_export(exp, export_rows(laps, my_name))
                written.append(exp)
                best = _best_lap(laps)
                if best and not con.execute("SELECT 1 FROM laps WHERE lap_id=?", (best["id"],)).fetchone():
                    try:
                        data = api.lap_csv(best["id"])
                        p = inbox / lap_filename(best, my_name)
                        p.write_bytes(data)
                        written.append(p)
                    except G61Error as e:
                        log(f"Telemetry for lap {best['id']} not available: {e}")
                log(f"Synced {stype} on {started_at[:16]}: {len(laps)} laps"
                    + (f", best {seconds(best['lapTime']):.3f}s" if best else ""))
            con.execute("INSERT OR REPLACE INTO synced_events VALUES (?,?,?)",
                        (ev["id"], ev.get("lapCount"), db.now()))
            con.commit()

        for lap_id in reference_lap_ids or []:
            if con.execute("SELECT 1 FROM laps WHERE lap_id=?", (lap_id,)).fetchone():
                continue
            if any(p.name.endswith(f"{lap_id}.csv") for p in inbox.glob("*.csv")):
                continue
            try:
                meta = api.lap(lap_id)
                p = inbox / lap_filename(meta)
                p.write_bytes(api.lap_csv(lap_id))
                written.append(p)
                log(f"Reference lap fetched: {driver_name(meta.get('driver'))} {seconds(meta.get('lapTime')):.3f}s")
            except G61Error as e:
                log(f"Reference lap {lap_id} not reachable through the API ({e}). Download it from the website "
                    f"into the inbox instead.")
        clean = True
    finally:
        # Only a clean finish advances last_sync. After a cap, budget or network stop the old value stays, so the
        # next sync lists the events not reached. Events already done are skipped through synced_events.
        if own_sessions and clean:
            con.execute("INSERT OR REPLACE INTO sync_state VALUES ('last_sync', ?)", (started.isoformat(),))
            con.commit()
    return written


def _session_type(laps: list[dict], sessions: list[dict], key) -> str:
    st = laps[0].get("sessionType")
    if st is None and isinstance(key, int) and 0 <= key < len(sessions):
        st = sessions[key].get("sessionType")
    return SESSION_TYPES.get(st, "Session")


def _ts(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except ValueError:
        dt = datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%d-%H-%M-%S")


def _save(folder: str | None, name: str, obj) -> None:
    if not folder:
        return
    p = Path(folder)
    p.mkdir(parents=True, exist_ok=True)
    (p / name).write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
