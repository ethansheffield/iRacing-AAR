"""Health checks: `python aar.py doctor`, or the Checks button in the window.

Each check returns (status, name, detail) with status PASS, WARN or FAIL.
Uses at most one Garage 61 API request (GET /me), and only when online=True.
"""
from __future__ import annotations

import importlib
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

# ---------------------------------------------------------------- Phase 1 channel check (information only)
CHANNELS_CHECK_NAME = "Phase 1 channels"
CHANNELS_DEFAULT_RECENT_DAYS = 7     # used when the settings carry no IBT_RECENT_DAYS
CHANNELS_MAX_FILE_OPENS = 5          # cars with no stored probe: read at most this many .ibt headers in total
UPDATES_NO_KEY = "Updates are switched off until a release key is set (see Publishing a release in docs/releasing.md)"


def _check(name, fn):
    try:
        status, detail = fn()
    except Exception as e:
        status, detail = "FAIL", f"{type(e).__name__}: {e}"
    return status, name, detail


def run(cfg: dict, online: bool = True) -> list[tuple[str, str, str]]:
    """cfg holds the settings values (see aar.py doctor)."""
    out = []

    def python_version():
        v = sys.version_info
        ok = v >= (3, 12)
        return ("PASS" if ok else "FAIL"), f"{v.major}.{v.minor}.{v.micro}" + ("" if ok else " (need 3.12 or newer)")
    out.append(_check("Python", python_version))

    def packages():
        missing = []
        for mod in ("pandas", "numpy", "scipy", "jinja2", "requests", "yaml"):
            try:
                importlib.import_module(mod)
            except ImportError:
                missing.append(mod)
        return ("FAIL", "missing: " + ", ".join(missing) + ". Run install.bat again.") if missing else ("PASS", "all present")
    out.append(_check("Packages", packages))

    def window():
        from .app import find_edge
        if not sys.platform.startswith("win"):
            return "WARN", "not Windows: the app opens in your default browser"
        return ("PASS", "Microsoft Edge found for the app window") if find_edge() else \
            ("WARN", "Edge not found: the app opens in your default browser, use Quit to stop it")
    out.append(_check("App window", window))

    def telemetry():
        folder = Path(cfg.get("IRACING_DIR", "")) / "telemetry"
        if not folder.exists():
            return "FAIL", f"no iRacing telemetry folder at {folder}"
        n = len(list(folder.glob("*.ibt")))
        return ("PASS", f"{n} .ibt files in {folder}") if n else ("WARN", "no .ibt files yet. Set irsdkEnableDisk=1 in iRacing's app.ini")
    out.append(_check("iRacing telemetry", telemetry))

    def ibt_setting():
        ini = Path(cfg.get("IRACING_DIR", "")) / "app.ini"
        if not ini.exists():
            return "WARN", "iRacing app.ini not found"
        on = any(l.split(";")[0].strip().replace(" ", "") == "irsdkEnableDisk=1" for l in ini.read_text(errors="ignore").splitlines())
        return ("PASS", "iRacing saves telemetry automatically") if on else \
            ("WARN", "iRacing only saves telemetry when you press Alt+L. Set irsdkEnableDisk=1 in app.ini")
    out.append(_check("Telemetry recording", ibt_setting))

    def iracing():
        if not sys.platform.startswith("win"):
            return "WARN", "not Windows: timed syncs instead of session detection"
        import irsdk
        ir = irsdk.IRSDK()
        running = ir.startup()
        ir.shutdown()
        return "PASS", "iRacing running and readable" if running else "detection ready (iRacing not running right now)"
    out.append(_check("iRacing detection", iracing))

    def g61_agent():
        if not sys.platform.startswith("win"):
            return "WARN", "can only check on Windows"
        procs = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=10).stdout.lower()
        found = [p for p in ("garage61", "garage 61", "g61") if p in procs]
        return ("PASS", "Garage 61 agent process found") if found else \
            ("WARN", "no Garage 61 process seen. Laps only reach Garage 61 while its agent runs.")
    out.append(_check("Garage 61 agent", g61_agent))

    def settings():
        problems = []
        if not cfg.get("MY_DRIVER_NAME"):
            problems.append("MY_DRIVER_NAME empty")
        if not Path(cfg.get("CONFIG_FILE", "config.py")).exists():
            problems.append("settings file missing")
        tok = "Garage 61 token set" if cfg.get("G61_TOKEN") else "no Garage 61 token (optional)"
        return ("FAIL", "; ".join(problems)) if problems else ("PASS", f"driver '{cfg['MY_DRIVER_NAME']}', {tok}")
    out.append(_check("Settings", settings))

    def folders():
        bad = []
        for key in ("INBOX_DIR", "PROCESSED_DIR", "TRACKS_DIR", "REPORTS_DIR"):
            p = Path(cfg[key])
            p.mkdir(parents=True, exist_ok=True)
            try:
                with tempfile.NamedTemporaryFile(dir=p):
                    pass
            except OSError:
                bad.append(str(p))
        return ("FAIL", "not writable: " + ", ".join(bad)) if bad else ("PASS", "data and reports folders writable")
    out.append(_check("Folders", folders))

    def database():
        con = sqlite3.connect(cfg["DB_PATH"])
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        n = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone()[0]
        sessions = con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] if n else 0
        con.close()
        return ("PASS" if ok == "ok" else "FAIL"), f"integrity {ok}, {sessions} sessions stored"
    out.append(_check("Database", database))

    def stuck_files():
        inbox = list(Path(cfg["INBOX_DIR"]).glob("*.csv"))
        failed = list((Path(cfg["PROCESSED_DIR"]).parent / "failed").rglob("*.csv"))
        if failed:
            return "WARN", f"{len(failed)} file(s) in data/failed (see data/aar.log for why). {len(inbox)} waiting in inbox."
        return "PASS", f"{len(inbox)} waiting in inbox, none failed"
    out.append(_check("Inbox", stuck_files))

    def references():
        con = sqlite3.connect(cfg["DB_PATH"])
        try:
            combos = con.execute("SELECT DISTINCT combo FROM sessions WHERE combo IS NOT NULL").fetchall()
            missing = [c[0] for c in combos if not con.execute("SELECT 1 FROM refs WHERE combo=?", (c[0],)).fetchone()]
        except sqlite3.OperationalError:
            return "PASS", "no sessions yet"
        finally:
            con.close()
        return ("WARN", "no reference lap for: " + ", ".join(m.replace("__", " @ ") for m in missing)) if missing \
            else ("PASS", f"reference lap set for all {len(combos)} car/track combos")
    out.append(_check("Reference laps", references))

    out.extend(phase1_channels(cfg["DB_PATH"], cfg.get("IBT_RECENT_DAYS", CHANNELS_DEFAULT_RECENT_DAYS)))

    def api_budget():
        from .sync import requests_today
        con = sqlite3.connect(cfg["DB_PATH"])
        con.row_factory = sqlite3.Row
        used = requests_today(con)
        con.close()
        budget = cfg["G61_DAILY_REQUEST_BUDGET"]
        return ("WARN" if used > budget * 0.8 else "PASS"), f"{used} of {budget} requests used today (UTC)"
    out.append(_check("API budget", api_budget))

    if online and cfg.get("G61_TOKEN"):
        def api():
            from .g61_api import G61
            from .sync import make_spender
            con = sqlite3.connect(cfg["DB_PATH"])
            con.row_factory = sqlite3.Row
            g = G61(cfg["G61_TOKEN"], cfg["G61_BASE_URL"], max_requests=1, log=lambda *a: None,
                    spend=make_spender(con, cfg["G61_DAILY_REQUEST_BUDGET"]))
            me = g.me()
            con.close()
            perms = me.get("apiPermissions", [])
            need = [p for p in perms]  # shown for reference
            head = ", ".join(f"{k} {v}" for k, v in g.headroom.items()) or "not reported"
            return "PASS", f"token works for {me.get('firstName', '')} {me.get('lastName', '')}; headroom {head}; permissions {', '.join(need) or 'none listed'}"
        out.append(_check("Garage 61 API", api))

        def charts():
            import requests
            r = requests.head("https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js", timeout=10)
            return ("PASS", "chart library reachable") if r.ok else ("WARN", f"chart CDN returned {r.status_code}; charts may not draw")
        out.append(_check("Report charts", charts))

    from . import updater as _updater
    if cfg.get("UPDATE_CHECK", True) and not _updater.release_key_set(_updater.RELEASE_PUBLIC_KEY_HEX):
        out.append(("WARN", "Updates", UPDATES_NO_KEY))
    elif online and cfg.get("UPDATE_CHECK", True):
        def updates():
            import time
            import requests
            from . import updater
            from .version import VERSION
            current = cfg.get("VERSION") or VERSION
            st = updater.check(cfg.get("UPDATE_REPO") or "", current, Path(cfg["DATA_DIR"]) / "update.json",
                               requests.Session(), time.time(), force=True)
            err = st.get("error")
            if err == "no public release found":
                return "PASS", "no public release yet"
            if err:
                return "WARN", f"could not reach GitHub: {err}"
            if st.get("newer"):
                return "PASS", f"on {current}, latest {st.get('latest')}" + (" (required)" if st.get("required") else "")
            return "PASS", f"up to date ({current})"
        out.append(_check("Updates", updates))

    return out


def phase1_channels(db_path: str, recent_days: float | None, now: float | None = None) -> list[tuple[str, str, str]]:
    """Information only, never FAIL or WARN: one row per car seen in the last recent_days (all files when
    recent_days is empty) listing which Phase 1 channels its .ibt files carry. Uses the stored probe rows
    (ibt_probe, ibt_channels); a car with none gets one .ibt header read, capped by CHANNELS_MAX_FILE_OPENS.
    Never writes to the database and makes no network calls."""
    import json
    import time
    from . import channels
    name = CHANNELS_CHECK_NAME
    want = channels.PHASE1_CHANNELS
    try:
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "ibt_files" not in tables:
                return [("PASS", name, "no .ibt files read yet (information only)")]
            probed = "ibt_probe" in tables and "ibt_channels" in tables
            cutoff = (now or time.time()) - recent_days * 86400 if recent_days else None
            sql = "SELECT path, summary FROM ibt_files WHERE COALESCE(status, '') <> 'error'"
            args: tuple = ()
            if cutoff is not None:
                sql += " AND mtime >= ?"
                args = (cutoff,)
            cars: dict[str, list[str]] = {}
            for r in con.execute(sql + " ORDER BY mtime DESC", args).fetchall():
                car = None
                if probed:
                    p = con.execute("SELECT car FROM ibt_probe WHERE path=?", (r["path"],)).fetchone()
                    car = p["car"] if p else None
                if not car and r["summary"]:
                    try:
                        car = json.loads(r["summary"]).get("meta", {}).get("car")
                    except (ValueError, AttributeError):
                        car = None
                if car:
                    cars.setdefault(car, []).append(r["path"])
            if not cars:
                days = f"the last {recent_days:g} days" if recent_days else "any session"
                return [("PASS", name, f"no cars in {days} (information only)")]
            out, opens = [], 0
            for car in sorted(cars):
                have = None
                if probed:
                    for path in cars[car]:
                        rows = con.execute("SELECT channel FROM ibt_channels WHERE path=?", (path,)).fetchall()
                        if rows:
                            have = {x[0] for x in rows}
                            break
                if have is None and opens < CHANNELS_MAX_FILE_OPENS:
                    path = next((x for x in cars[car] if Path(x).exists()), None)
                    if path:
                        opens += 1
                        try:
                            have = set(channels.probe_file(path)["channels"])
                        except Exception:
                            have = None
                if have is None:
                    out.append(("PASS", name, f"{car}: not probed yet; probed when a report for it rebuilds"))
                    continue
                present = [c for c in want if channels.has(c, have)]
                missing = [c for c in want if c not in present]
                detail = f"{car}: {len(present)} of {len(want)} present"
                detail += f"; missing {', '.join(missing)}" if missing else " (all)"
                out.append(("PASS", name, detail))
            return out
        finally:
            con.close()
    except Exception as e:
        return [("PASS", name, f"could not read probe data ({type(e).__name__}: {e}); information only")]


def print_report(results) -> int:
    for status, name, detail in results:
        print(f"{status:5} {name:20} {detail}")
    fails = sum(1 for r in results if r[0] == "FAIL")
    print(f"\n{sum(1 for r in results if r[0] == 'PASS')} pass, {sum(1 for r in results if r[0] == 'WARN')} warn, {fails} fail")
    return 1 if fails else 0
