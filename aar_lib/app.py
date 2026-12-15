"""The desktop app: a local web page in its own window, plus the background work.

  window       Microsoft Edge in app mode (no tabs, no address bar), pointed at a local server.
               Closing that window stops everything. Falls back to your default browser if Edge is missing.
  server       stdlib http.server on 127.0.0.1, random port. Serves the app page, reports and a small JSON API.
  watcher      thread: notices when you leave a session, reads the new .ibt files, builds the report.
  history      thread: reads recent .ibt files (last IBT_RECENT_DAYS) a few at a time while you are not driving.
               Older files are only read when you ask for them in the session library.
  notifier     Windows toast when a report is ready.
  updater      thread: checks GitHub releases 30 s after start, then once a day. Required updates download
               right away; Update now downloads, starts the detached helper and stops the app the normal way.

Nothing here is reachable from other machines: the server binds to 127.0.0.1 only.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import db, doctor, ibt_sync, livery, pipeline, updater
from .version import VERSION
from .watch import WatchCfg, run_watch

TEMPLATES = Path(__file__).parent / "templates"
ASSETS = Path(__file__).parent / "assets" / "fonts"
CHARTJS = Path(__file__).parent / "assets" / "chart.umd.js"      # Chart.js 4.4.1 (MIT), served once for every report
ICONS = Path(__file__).parent / "assets" / "icon"
BG_PHOTO = Path(__file__).parent / "assets" / "app-bg.jpg"   # faint background photo for the app and reports
ICON_TYPES = {".ico": "image/x-icon", ".png": "image/png", ".svg": "image/svg+xml"}
APP_DIR = Path(__file__).resolve().parent.parent
HELPER_SRC = Path(__file__).parent / "update_helper.py"
UPDATE_FIRST_DELAY_S = 30
ALREADY_APPLYING = "An update is already being installed"
_VERSION_LINE = re.compile(r'^VERSION\s*=\s*["\']([^"\']+)["\']', re.M)


class Core:
    def __init__(self, s: dict, sync_fn, log_file: str, app_dir: Path | None = None, version: str = VERSION):
        self.s = s
        self.sync_fn = sync_fn
        self.log_file = log_file
        self.lines: deque = deque(maxlen=300)
        self.state = {"name": "starting", "info": {}}
        self.stop = threading.Event()
        self.sync_now = threading.Event()
        self.work_lock = threading.Lock()          # one pipeline run at a time
        self.events: deque = deque(maxlen=50)      # 'report ready' events for the page
        self.uploads: dict = {}                     # upload job id -> outcome, polled by the report page
        self.event_id = 0
        self.history = {"done": 0, "total": 0, "running": False, "older_files": 0, "older_sessions": 0}
        self.reread_requests = threading.Event()   # set by the "Update old sessions" button
        self.older_requests = threading.Event()    # set when the page asks for a batch of older files
        self.wake = threading.Event()              # wakes the history thread early
        # auto update
        self.app_dir = Path(app_dir) if app_dir else APP_DIR
        self.version = version
        self.windows = sys.platform.startswith("win")
        self.http = None                           # one requests.Session, made on first use
        self.release_key = updater.RELEASE_PUBLIC_KEY_HEX   # tests pass their own key
        self.launcher = launch_detached            # replaced in tests so no real process starts
        self.update_busy: str | None = None        # None, "checking", "downloading" or "applying"
        self._update_lock = threading.Lock()       # one check, download or apply at a time
        self._apply_guard = threading.Lock()       # makes the "already applying" test and set atomic
        self._applying = False                     # set by Update now until the attempt fails
        self.update_state: dict = {}
        self.reload_update_state()

    # ---------- logging and state ----------
    def log(self, msg: str) -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
        self.lines.append(line)
        if sys.stdout:
            print(line, flush=True)
        try:
            Path(self.log_file).parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def on_state(self, name: str, info: dict) -> None:
        self.state = {"name": name, "info": info or {}, "at": time.time()}
        if name == "ready" and info.get("report"):
            self.event_id += 1
            self.events.append({"id": self.event_id, "report": Path(info["report"]).name, "at": time.time()})
            notify("Report ready", Path(info["report"]).stem.replace("_", " ")[:90])

    @property
    def driving(self) -> bool:
        return self.state["name"] in ("driving", "waiting", "syncing")

    def cfg(self, coach: bool = True, inbox: str | None = None) -> pipeline.Cfg:
        s = self.s
        c = None
        if coach and s.get("COACH_ENABLED", True):
            c = {"ollama_enabled": s["OLLAMA_ENABLED"], "ollama_url": s["OLLAMA_URL"],
                 "ollama_model": s["OLLAMA_MODEL"], "ollama_timeout_s": s["OLLAMA_TIMEOUT_S"]}
        return pipeline.Cfg(my_driver_name=s["MY_DRIVER_NAME"], inbox_dir=inbox or s["INBOX_DIR"],
                            processed_dir=s["PROCESSED_DIR"], tracks_dir=s["TRACKS_DIR"],
                            reports_dir=s["REPORTS_DIR"], db_path=s["DB_PATH"], grid_points=s["GRID_POINTS"],
                            prominence_kph=s["CORNER_PROMINENCE_KPH"], spacing=s["CORNER_MIN_SPACING"],
                            slow_cutoff_pct=s["SLOW_LAP_CUTOFF_PCT"], coach=c, iracing_dir=s["IRACING_DIR"],
                            cars_dir=str(Path(s["DATA_DIR"]) / "cars"), recent_days=s.get("IBT_RECENT_DAYS"),
                            min_clean_laps=int(s.get("MIN_CLEAN_LAPS_FOR_STATS", 3)))

    def run_pipeline(self, coach: bool = True, inbox: str | None = None) -> list:
        with self.work_lock:
            return pipeline.run(self.cfg(coach, inbox), log=self.log)

    def upload_job(self, job: str, name: str) -> None:
        """Process one uploaded file and record what it became, so the page can say so and reload."""
        from .loaders import is_own_lap, parse_g61_filename
        try:
            meta = parse_g61_filename(name)
            out = self.run_pipeline()
            res = {"state": "done", "name": name, "kind": meta["kind"], "reports": [Path(x).name for x in out or []]}
            if meta["kind"] == "lap":
                res.update(car=meta.get("car"), track=meta.get("track"), combo=meta.get("combo"),
                           lap_time_s=meta.get("lap_time_s"), own=is_own_lap(meta, self.s["MY_DRIVER_NAME"]))
                con = db.connect(self.s["DB_PATH"])
                try:
                    row = con.execute("SELECT combo FROM laps WHERE lap_id=?", (meta["lap_id"],)).fetchone()
                    if row and row["combo"]:
                        res["combo"] = row["combo"]          # may differ from the file name (track_alias)
                    ref = db.reference_for(con, res["combo"])
                finally:
                    con.close()
                res["lap_id"] = meta["lap_id"]
                res["is_ref"] = bool(ref and ref["lap_id"] == meta["lap_id"])
                res["ref_time_s"] = ref["lap_time_s"] if ref else None
            self.uploads[job] = res
        except Exception as e:
            self.uploads[job] = {"state": "error", "name": name, "error": str(e)}

    # ---------- auto update ----------
    @property
    def update_file(self) -> Path:
        return Path(self.s["DATA_DIR"]) / "update.json"

    def reload_update_state(self) -> None:
        """Start from the cached check (same version only), so a known update shows before the first check."""
        cache = _read_json(self.update_file)
        state = {"current": self.version, "latest": None, "newer": False, "required": False, "notes": "",
                 "zipball_url": None, "html_url": None, "sig_url": None, "checked_at": None, "error": None,
                 "retry_at": None,
                 "apply_error": None}
        if cache.get("current") == self.version:
            state.update({k: cache.get(k) for k in updater.STATE_KEYS if k in cache})
        self.update_state = state

    @property
    def update(self) -> dict:
        """State for the banner. Cheap: two small file reads, polled by the page every 30 s."""
        st = dict(self.update_state)
        st.setdefault("apply_error", None)
        latest = st.get("latest")
        st["staged"] = bool(latest) and staged_version(self.app_dir) == latest
        if st["staged"] and not updater.staged_required(self.app_dir / ".update" / "staged"):
            st["required"] = False      # "[required]" in the notes only counts when the signature says so
        st["dev_copy"] = (self.app_dir / ".git").exists()
        st["busy"] = "applying" if self._applying else self.update_busy
        last = _read_json(self.update_file).get("last_result")
        st["last_result"] = last if isinstance(last, dict) else None
        st["block_reason"] = apply_block_reason(self)
        return st

    def http_session(self):
        if self.http is None:
            import requests
            self.http = requests.Session()
        return self.http

    def _update_error(self, msg: str, key: str = "error") -> None:
        """key "error" for the check and the required background download, "apply_error" for Update now."""
        self.update_state = dict(self.update_state, **{key: msg})
        self.log(f"Update: {msg}")

    def _prepare_update(self) -> None:
        """Download and stage the latest release unless that version is already staged. Raises UpdateError."""
        st = self.update_state
        latest, url = st.get("latest"), st.get("zipball_url")
        if not latest or not url:
            raise updater.UpdateError("no update to download")
        if staged_version(self.app_dir) == latest:
            return
        upd = self.app_dir / ".update"
        self.log(f"Downloading update {latest}")
        sig = updater.fetch_signature(st.get("sig_url"), self.http_session(), self.release_key)
        zip_path = updater.download(url, upd / "download.zip", self.http_session())
        updater.stage(zip_path, upd / "staged", latest, signature=sig, public_key_hex=self.release_key)
        self.log(f"Update {latest} downloaded and checked")

    def run_check(self, force: bool = False) -> None:
        """One update check (the cache skips the call within 24 h unless forced). A required update not yet
        staged is downloaded and staged right away. Skipped when another update step is running."""
        if not self._update_lock.acquire(blocking=False):
            return
        try:
            self.update_busy = "checking"
            self.update_state = dict(self.update_state, apply_error=None)
            try:
                st = updater.check(self.s.get("UPDATE_REPO") or "", self.version, self.update_file,
                                   self.http_session(), time.time(), force=force)
            except Exception as e:  # check() never raises; belt and braces
                st = dict(self.update_state, error=f"could not check for updates ({type(e).__name__})")
            self.update_state = st
            if st.get("error"):
                self.log(f"Update check: {st['error']}")
            elif st.get("newer"):
                self.log(f"Update {st.get('latest')} available" + (" (required)" if st.get("required") else ""))
            if (st.get("newer") and st.get("required") and staged_version(self.app_dir) != st.get("latest")
                    and install_impossible_reason(self) is None):
                self.update_busy = "downloading"
                try:
                    self._prepare_update()
                except updater.UpdateError as e:
                    self._update_error(str(e))
                except Exception as e:
                    self._update_error(f"download failed ({type(e).__name__}: {e})")
        finally:
            self.update_busy = None
            self._update_lock.release()

    def update_worker(self, first_delay: float = UPDATE_FIRST_DELAY_S,
                      interval: float = updater.CHECK_INTERVAL_S) -> None:
        """First check first_delay seconds after start, then every interval. No other calls."""
        if not self.s.get("UPDATE_CHECK", True):
            return
        if self.stop.wait(first_delay):
            return
        while True:
            try:
                self.run_check()
            except Exception as e:
                self.log(f"Update check failed: {e}")
            if self.stop.wait(interval):
                return

    def apply_update(self) -> str | None:
        """Update now: returns a reason when refused, else starts download, stage and helper in the background."""
        with self._apply_guard:
            if self._applying or self.stop.is_set():
                return ALREADY_APPLYING
            reason = apply_block_reason(self)
            if reason:
                return reason
            if not (self.update_state.get("newer") and self.update_state.get("latest")):
                return "No update to install"
            self._applying = True
            self.update_state = dict(self.update_state, apply_error=None)
        threading.Thread(target=self._apply_worker, daemon=True).start()
        return None

    def _apply_worker(self) -> None:
        """Download and stage if needed, then start the helper. Any failure or refusal goes to apply_error."""
        started = False
        try:
            with self._update_lock:
                self._prepare_update()
                err = start_update(self, self.app_dir)
                if err:
                    self._update_error(err, "apply_error")
                else:
                    started = True
        except updater.UpdateError as e:
            self._update_error(str(e), "apply_error")
        except Exception as e:
            self._update_error(f"update failed ({type(e).__name__}: {e})", "apply_error")
        finally:
            if not started:
                with self._apply_guard:
                    self._applying = False

    @property
    def history_inbox(self) -> str:
        # separate from the live inbox so old sessions never trigger 'report ready' notifications
        return str(Path(self.s["DATA_DIR"]) / "inbox-history")

    # ---------- threads ----------
    def watcher(self) -> None:
        s = self.s
        wcfg = WatchCfg(sync_delay_s=s["SYNC_DELAY_AFTER_SESSION_S"] if s.get("G61_SYNC_OWN_SESSIONS") else 25,
                        retry_minutes=s["SYNC_RETRY_MINUTES"], poll_minutes=s["POLL_MINUTES"], auto_open=False,
                        lock_file=s["LOCK_FILE"], stop_file=s["STOP_FILE"],
                        g61_sync=bool(s.get("G61_TOKEN") and s.get("G61_SYNC_OWN_SESSIONS")))
        try:
            run_watch(wcfg, do_sync=self.sync_fn, do_run=self.run_pipeline, inbox_dir=s["INBOX_DIR"],
                      log=self.log, stop_event=self.stop, sync_now=self.sync_now, on_state=self.on_state)
        except Exception as e:
            self.log("Watcher crashed: " + "".join(traceback.format_exception(e)))
            self.on_state("error", {"message": f"Crashed: {e}"})

    def history_worker(self) -> None:
        """Reads .ibt files from the last IBT_RECENT_DAYS in the background. Older files are read only when
        the page asks (a batch of 10 per request), so nothing old is loaded or built unless someone wants it."""
        s = self.s
        if not s.get("IBT_IMPORT"):
            return
        auto = bool(s.get("IBT_HISTORY_IMPORT"))
        days = s.get("IBT_RECENT_DAYS") or None
        cutoff_fn = lambda: db.cutoff_date(days)      # noqa: E731
        con = db.connect(s["DB_PATH"])
        time.sleep(5)
        scan_finished = not s.get("IBT_PB_SCAN", True)
        while not self.stop.is_set():
            try:
                if not scan_finished and not self.driving:
                    # PB scan (issue 48 pass 1): lap times of all history, newest first, before anything else
                    sdone, stotal = ibt_sync.scan_progress(con, s["IRACING_DIR"])
                    self.history.update(scan_done=sdone, scan_total=stotal)
                    if sdone < stotal:
                        if not self.history.get("scanning"):
                            self.log(f"Finding your personal bests in {stotal - sdone} telemetry files...")
                        self.history.update(scanning=True, running=True)
                        ibt_sync.scan_step(con, s["IRACING_DIR"], batch=25, log=self.log,
                                           should_stop=lambda: self.stop.is_set() or self.driving)
                        continue
                    if self.history.get("scanning"):
                        self.log("Personal bests found for all your telemetry files.")
                    self.history.update(scanning=False, scan_done=stotal)
                    scan_finished = True
                done, total = ibt_sync.progress(con, s["IRACING_DIR"], days)
                older = ibt_sync.older_count(con, s["IRACING_DIR"], days) if days else 0
                cut = cutoff_fn()
                older_sessions = con.execute("SELECT COUNT(*) FROM sessions WHERE hidden=0 AND substr(started_at,1,10) < ?",
                                             (cut,)).fetchone()[0] if cut else 0
                self.history.update(done=done, total=total, older_files=older, older_sessions=older_sessions)
                want_older = self.older_requests.is_set() and older > 0
                if not want_older:
                    self.older_requests.clear()
                work_recent = auto and done < total
                reread_left = ibt_sync.reimport_left(con, s["IRACING_DIR"])
                self.history["reread_left"] = reread_left
                want_reread = self.reread_requests.is_set() and reread_left > 0
                if not want_reread:
                    self.reread_requests.clear()
                if want_reread and not self.driving:
                    # one-time update, started by the button: no pause between files, never automatic
                    self.history["running"] = True
                    ibt_sync.reimport_all(con, iracing_dir=s["IRACING_DIR"], inbox_dir=self.history_inbox,
                                          driver_name=s["MY_DRIVER_NAME"], log=self.log,
                                          run_pipeline=lambda: self.run_pipeline(coach=False, inbox=self.history_inbox),
                                          should_stop=lambda: self.stop.is_set() or self.driving)
                    self.reread_requests.clear()
                    self.history["reread_left"] = ibt_sync.reimport_left(con, s["IRACING_DIR"])
                    self.log("Old telemetry files updated." if not self.history["reread_left"] else
                             f"Update paused, {self.history['reread_left']} files left. Press the button to continue.")
                    continue
                if self.driving or not (work_recent or want_older):
                    self.history["running"] = False
                    self.wake.wait(60)
                    self.wake.clear()
                    continue
                self.history["running"] = True
                stop_fn = lambda: self.stop.is_set() or self.driving      # noqa: E731
                pause = s.get("IBT_SECONDS_BETWEEN_FILES", 2)
                if work_recent:
                    wrote, _left = ibt_sync.history_step(
                        con, iracing_dir=s["IRACING_DIR"], inbox_dir=self.history_inbox, driver_name=s["MY_DRIVER_NAME"],
                        batch=5, pause_s=pause, log=self.log, should_stop=stop_fn, recent_days=days)
                else:
                    wrote = ibt_sync.load_older(
                        con, iracing_dir=s["IRACING_DIR"], inbox_dir=self.history_inbox, driver_name=s["MY_DRIVER_NAME"],
                        recent_days=days, count=10, pause_s=pause, log=self.log, should_stop=stop_fn)
                    self.older_requests.clear()                    # one click reads one batch
                if wrote:
                    self.run_pipeline(coach=False, inbox=self.history_inbox)   # no coaching blocks, no notifications
            except Exception as e:
                self.log(f"History import paused: {e}")
                self.stop.wait(60)
        con.close()


# ---------------------------------------------------------------- data for the page

def sessions_payload(s: dict, include_older: bool = False) -> list[dict]:
    """Sessions for the library. By default only the last IBT_RECENT_DAYS; personal-best flags still look at
    all sessions, so a recent session is never marked PB just because older ones are hidden."""
    from .session import settled_sigma
    con = db.connect(s["DB_PATH"])
    cutoff = None if include_older else db.cutoff_date(s.get("IBT_RECENT_DAYS"))
    rows = con.execute("""SELECT s.*, f.path AS export_path FROM sessions s
                          LEFT JOIN session_files f ON f.session_id = s.id
                          WHERE s.hidden = 0 ORDER BY s.started_at DESC""").fetchall()
    reports: dict[str, str] = {}                  # session id -> report file name (names end in _<id>.html)
    for p in Path(s["REPORTS_DIR"]).glob("*.html"):
        reports[p.stem.rsplit("_", 1)[-1]] = p.name
    laps: dict[int, dict] = {}                    # session id -> {run: [lap times in order]}
    for r in con.execute("SELECT session_id, run, lap_time_s FROM session_laps ORDER BY session_id, run, lap_no"):
        laps.setdefault(r[0], {}).setdefault(r[1], []).append(r[2])
    best_by_combo: dict = {}
    # PB scan (issue 48): best laps of history the full import has not read yet. They count towards personal
    # bests in date order, like sessions, but are not listed.
    scanned = sorted(ibt_sync.scanned_bests(con), key=lambda x: x["started_at"] or "")
    out = []

    def absorb(until: str | None) -> None:
        while scanned and (until is None or (scanned[0]["started_at"] or "") < until):
            x = scanned.pop(0)
            if x["combo"] not in best_by_combo or x["best_lap_s"] < best_by_combo[x["combo"]]:
                best_by_combo[x["combo"]] = x["best_lap_s"]

    for r in reversed(rows):                       # oldest first to mark personal bests as they happened
        r = dict(r)
        absorb(r["started_at"] or "")
        pb = False
        if r["combo"] and r["best_lap_s"]:
            prev = best_by_combo.get(r["combo"])
            pb = prev is None or r["best_lap_s"] < prev
            if pb:
                best_by_combo[r["combo"]] = r["best_lap_s"]
        if cutoff and (r["started_at"] or "")[:10] < cutoff:
            continue
        rep = reports.get(str(r["id"]))
        sig, n_settled = settled_sigma(laps.get(r["id"], {}))
        out.append({"id": r["id"], "date": (r["started_at"] or "")[:16].replace("T", " "), "started_at": r["started_at"],
                    "car": r["car"], "track": r["track"], "combo": r["combo"], "type": r["session_type"],
                    "best": r["best_lap_s"], "theo": r["theoretical_best_s"], "avg5": r["avg5_s"],
                    "sigma": sig, "laps": sum(len(v) for v in laps.get(r["id"], {}).values()),
                    "track_temp": r["track_temp"], "pb": pb and best_by_combo.get(r["combo"]) is not None,
                    "report": rep, "source": "iracing" if "iRacing - " in (r["export_file"] or "") else "garage61"})
    absorb(None)
    for o in out:                                 # vs the all-time best on the combo (known only after the loop)
        b = best_by_combo.get(o["combo"])
        o["vs_pb"] = (o["best"] - b) if (b and o["best"]) else None
    con.close()
    return list(reversed(out))


def combos_payload(s: dict) -> list[dict]:
    con = db.connect(s["DB_PATH"])
    out = []
    recent = db.cutoff_date(30)
    scan_best: dict = {}                              # PB scan (issue 48): history not fully read yet
    for x in ibt_sync.scanned_bests(con):
        if x["combo"] not in scan_best or x["best_lap_s"] < scan_best[x["combo"]]:
            scan_best[x["combo"]] = x["best_lap_s"]
    for r in con.execute("""SELECT combo, car, track, COUNT(*) n, MIN(best_lap_s) best, MAX(started_at) last
                            FROM sessions WHERE combo IS NOT NULL AND hidden = 0 GROUP BY combo ORDER BY last DESC"""):
        ref = db.reference_for(con, r["combo"])        # None when the default is your own PB (or nothing is set)
        own = con.execute("SELECT COUNT(*) n, MIN(lap_time_s) pb FROM laps WHERE combo=? AND is_own=1", (r["combo"],)).fetchone()
        best_sid = con.execute("SELECT id FROM sessions WHERE combo=? AND hidden=0 ORDER BY best_lap_s LIMIT 1",
                               (r["combo"],)).fetchone()
        car = con.execute("SELECT * FROM car_info WHERE car=?", (r["car"],)).fetchone() if _has(con, "car_info") else None
        colors = livery.colors_for(str(Path(s["DATA_DIR"]) / "cars"), s["IRACING_DIR"], car["car_path"], car["user_id"]) if car else None
        out.append({"combo": r["combo"], "car": r["car"], "track": r["track"], "sessions": r["n"],
                    "best": min(x for x in (r["best"], scan_best.get(r["combo"])) if x is not None)
                    if r["best"] is not None or r["combo"] in scan_best else None,
                    "last": (r["last"] or "")[:10], "last_at": r["last"], "recent": bool(recent and (r["last"] or "")[:10] >= recent),
                    "ref": dict(ref) if ref else None,
                    "ref_kind": "g61" if ref else ("pb" if own["n"] >= 2 else "none"),
                    "best_session": best_sid["id"] if best_sid else None, "colors": colors,
                    "track_slug": _slug(r["track"])})
    con.close()
    return out


def session_meta(s: dict, sid: int) -> dict:
    """Header data for an open report: names, local time comes from started_at, and the previous and next
    session on the same car and track."""
    con = db.connect(s["DB_PATH"])
    try:
        r = db.session(con, sid)
        if not r:
            return {}
        nav = {}
        for key, op, order in (("prev", "<", "DESC"), ("next", ">", "ASC")):
            x = con.execute(f"""SELECT id FROM sessions WHERE combo=? AND hidden=0 AND started_at {op} ?
                               ORDER BY started_at {order} LIMIT 1""", (r["combo"], r["started_at"])).fetchone()
            nav[key] = x["id"] if x else None
        return {"id": sid, "car": r["car"], "track": r["track"], "type": r["session_type"],
                "started_at": r["started_at"], **nav}
    finally:
        con.close()


def insight_payload(s: dict, sid: int) -> dict:
    """The one-line takeaway and next focus for the app's hero card."""
    from . import insights, pipeline
    from .session import build_session
    con = db.connect(s["DB_PATH"])
    try:
        p = pipeline.session_export_path(con, sid)
    finally:
        con.close()
    if not p or not Path(p).exists():
        return {}
    try:
        sess = build_session(p, s.get("SLOW_LAP_CUTOFF_PCT", 107))
    except ValueError:                                  # no valid laps at all
        return {}
    ins = insights.build(sess, min_clean_laps=int(s.get("MIN_CLEAN_LAPS_FOR_STATS", 3)))
    return {"headline": ins["headline"], "focus": (ins.get("focus") or {}).get("title")}


def references_payload(s: dict, sid: int) -> dict:
    """The report dropdown: every reference lap for the session's car and track plus Your PB, and which one the
    report uses."""
    from .report import fmt_laptime, local_label
    con = db.connect(s["DB_PATH"])
    try:
        sess = db.session(con, sid)
        if not sess:
            return {"options": [], "current": None}
        res = db.reference_options(con, sess)
    finally:
        con.close()
    for o in res["options"]:
        t = fmt_laptime(o["lap_time_s"])
        if o["kind"] == "own_pb":
            o["label"] = f"Your PB {t}"
        else:
            added = local_label(o["added_at"], "%b %d")
            o["label"] = f"{o['driver']} {t}" + (f", added {added}" if added else "")
    return res


def set_reference(core: "Core", sid: int, choice: str) -> str | None:
    """Make `choice` (a Garage 61 lap_id or 'own_pb') the combo default and this session's reference, and rebuild
    only this report. Returns the report file name. Older sessions keep the reference they were built with."""
    with core.work_lock:
        con = db.connect(core.s["DB_PATH"])
        try:
            sess = db.session(con, sid)
            if not sess or not sess["combo"]:
                raise ValueError(f"No session {sid}")
            if choice != db.OWN_PB and not db.reference_lap(con, sess["combo"], choice):
                raise ValueError("That reference lap is not available for this car and track")
            db.set_combo_choice(con, sess["combo"], choice)
            db.set_session_choice(con, sid, choice)
            out = pipeline.render_session(con, core.cfg(), sid, log=core.log)
        finally:
            con.close()
    return Path(out).name if out else None


def import_payload(s: dict) -> dict:
    """What the telemetry import has found: date range, files by status, recent failures."""
    con = db.connect(s["DB_PATH"])
    try:
        rng = con.execute("SELECT MIN(started_at), MAX(started_at), COUNT(*) FROM sessions WHERE hidden=0").fetchone()
        out = {"first": rng[0], "last": rng[1], "sessions": rng[2], "by_status": {}, "failed": []}
        if _has(con, "ibt_files"):
            out["by_status"] = {r[0] or "unknown": r[1] for r in con.execute("SELECT status, COUNT(*) FROM ibt_files GROUP BY status")}
            out["failed"] = [{"name": r[0], "error": r[1]} for r in con.execute(
                "SELECT name, error FROM ibt_files WHERE status='error' ORDER BY imported_at DESC LIMIT 20")]
        return out
    finally:
        con.close()


def report_is_stale(s: dict, report: Path) -> bool:
    """Older template version, or corner names saved after the report was written."""
    from . import report as report_mod
    if report_mod.report_version(report) < report_mod.REPORT_VERSION:
        return True
    try:
        mtime = report.stat().st_mtime
        tracks = Path(s["TRACKS_DIR"])
        if tracks.exists():
            return any(f.stat().st_mtime > mtime and f.stem in report.name for f in tracks.glob("*.json"))
    except OSError:
        pass
    return False


def _has(con, table) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _slug(t):
    from .loaders import slug
    return slug(t or "")


# ---------------------------------------------------------------- notifications

AUMID = "IracingAAR.App"   # registered by install.ps1 so toasts say iRacing AAR with the icon
_PS_APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"


def _aumid_registered() -> bool:
    """True when install.ps1 has registered AUMID for this user. Never raises."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\Classes\\AppUserModelId\\" + AUMID):
            return True
    except Exception:
        return False


def _toast_app_id() -> str:
    """Our own app id once the installer registered it, else PowerShell's so toasts still show."""
    return AUMID if _aumid_registered() else _PS_APP_ID


def notify(title: str, body: str) -> None:
    """Windows toast with no extra packages and no console window."""
    if not sys.platform.startswith("win"):
        return
    t = title.replace("'", "''")
    b = body.replace("'", "''")
    aid = _toast_app_id().replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          f"$x.GetElementsByTagName('text').Item(0).AppendChild($x.CreateTextNode('{t}')) > $null;"
          f"$x.GetElementsByTagName('text').Item(1).AppendChild($x.CreateTextNode('{b}')) > $null;"
          "$n = [Windows.UI.Notifications.ToastNotification]::new($x);"
          f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{aid}').Show($n)")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:
        pass


# ---------------------------------------------------------------- auto update

def _read_json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def staged_version(app_dir: Path) -> str | None:
    """VERSION in <app>/.update/staged/aar_lib/version.py, or None when nothing is staged."""
    try:
        text = (Path(app_dir) / ".update" / "staged" / "aar_lib" / "version.py").read_text(encoding="utf-8")
    except OSError:
        return None
    m = _VERSION_LINE.search(text)
    return m.group(1).strip() if m else None


def install_impossible_reason(core: Core) -> str | None:
    """Reasons this copy can never install an update (so a required release is not even downloaded)."""
    if (core.app_dir / ".git").exists():
        return "Dev copy: update with git"
    if not core.windows:
        return "Updates install on Windows only"
    return None


def apply_block_reason(core: Core) -> str | None:
    if core.driving:
        return "You are in a session"
    if core.work_lock.locked():
        return "A report is being built"
    return install_impossible_reason(core)


def helper_command(app_dir: Path, data_dir: Path, pid: int, version_from: str, version_to: str) -> list[str]:
    """Argument list for the detached helper (never a shell string, so paths with spaces stay whole)."""
    from .update_helper import venv_python
    app_dir = Path(app_dir).resolve()            # absolute: the helper runs with .update as its folder
    data_dir = Path(data_dir).resolve()
    py = venv_python(app_dir, windowed=True)
    if os.name == "nt" and py == sys.executable:
        windowless = Path(sys.executable).with_name("pythonw.exe")
        if windowless.is_file():
            py = str(windowless)
    return [py, str(app_dir / ".update" / "helper.py"), "--app", str(app_dir), "--data", str(data_dir),
            "--pid", str(pid), "--from", version_from, "--to", version_to]


def launch_detached(cmd: list[str], cwd: Path) -> None:
    """Start cmd so it outlives the app: no console, own process group (own session off Windows)."""
    kw = dict(cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              close_fds=True)
    if os.name == "nt":
        kw["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               | subprocess.CREATE_NO_WINDOW)
    else:
        kw["start_new_session"] = True
    subprocess.Popen(list(cmd), **kw)


def _launch_helper(app_dir: Path, data_dir: Path, version_from: str, version_to: str, launcher) -> None:
    upd = Path(app_dir) / ".update"
    upd.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HELPER_SRC, upd / "helper.py")   # a copy, so the swap never replaces the running helper
    launcher(helper_command(app_dir, data_dir, os.getpid(), version_from, version_to), upd)


def start_update(core: Core, app_dir: Path, launcher=None) -> str | None:
    """Copy the helper, start it detached, then stop the app the normal way. Returns an error or None."""
    app_dir = Path(app_dir)
    if core.stop.is_set():
        return ALREADY_APPLYING
    reason = apply_block_reason(core)
    if reason:
        return reason
    latest = core.update_state.get("latest")
    if not latest or staged_version(app_dir) != latest:
        return "The update is not downloaded yet"
    try:
        _launch_helper(app_dir, Path(core.s["DATA_DIR"]), core.version, latest, launcher or core.launcher)
    except Exception as e:
        return f"could not start the update ({type(e).__name__}: {e})"
    core.log(f"Updating {core.version} to {latest}: the app closes and reopens by itself.")
    core.stop.set()
    return None


def pending_required_install(app_dir: Path, data_dir: Path, current: str, driving: bool) -> str | None:
    """The version to install when update.json says a required release newer than current is out, exactly
    that version is staged, no session is active, and the helper has not already failed on it. Else None."""
    if driving:
        return None
    cache = _read_json(Path(data_dir) / "update.json")
    latest = cache.get("latest")
    if not cache.get("required") or not isinstance(latest, str):
        return None
    lv, cv = updater.parse_version(latest), updater.parse_version(current)
    if lv is None or cv is None or lv <= cv:
        return None
    if staged_version(app_dir) != latest:
        return None
    if not updater.staged_required(Path(app_dir) / ".update" / "staged"):
        return None           # not signed as required: friends are asked first
    if attempt_marker(app_dir, latest).exists():
        return None           # already launched once for this version: never loop, Update now still works
    last = cache.get("last_result")
    if isinstance(last, dict) and last.get("ok") is False and last.get("to") == latest:
        return None           # it failed and rolled back once: no relaunch loop, Update now still works
    return latest


def attempt_marker(app_dir: Path, version: str) -> Path:
    """<app>/.update/attempted-<version>: written before a launch time install starts the helper. The helper
    deletes every marker after a successful update."""
    return Path(app_dir) / ".update" / f"attempted-{version}"


def install_on_launch(app_dir: Path, data_dir: Path, current: str, driving: bool, update_check: bool = True,
                      launcher=launch_detached, alive=None) -> bool:
    """Launch time required install: start the helper for this process (it reopens the app). True if started.
    Nothing installs by itself when the friend turned update checks off (update_check False), or when another
    app instance is running (watch.lock holds a live pid that is not this process)."""
    from .update_helper import _pid_alive, lock_pid
    if not update_check:
        return False
    version_to = pending_required_install(app_dir, data_dir, current, driving)
    if version_to is None:
        return False
    holder = lock_pid(Path(data_dir) / "watch.lock")
    if holder and holder != os.getpid() and (alive or _pid_alive)(holder):
        return False
    marker = attempt_marker(app_dir, version_to)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{time.time()}\n", encoding="utf-8")
    _launch_helper(Path(app_dir), Path(data_dir), current, version_to, launcher)
    return True


# ---------------------------------------------------------------- HTTP

_LOCAL_HOSTS = ("127.0.0.1", "localhost")


def request_allowed(method: str, path: str, headers, port: int) -> bool:
    """False for requests a browser made on behalf of another site (issue 32).

    Host must be this server's own address, which stops DNS rebinding. A browser Origin, when sent, must be this
    server. For the API and every POST, Sec-Fetch-Site must not say the request came from another site (an
    <img> or form on a web page). Plain clients without browser headers, like the tests, still get through.
    """
    own = {f"{h}:{port}" for h in _LOCAL_HOSTS}
    if (headers.get("Host") or "").strip().lower() not in own:
        return False
    origin = headers.get("Origin")
    if origin is not None and origin.strip().lower() not in {f"http://{h}" for h in own}:
        return False
    if method == "POST" or path.startswith("/api/"):
        if (headers.get("Sec-Fetch-Site") or "same-origin").strip().lower() not in ("same-origin", "none"):
            return False
    return True


def open_local(what: str, target: str, platform: str = sys.platform, popen=subprocess.Popen, startfile=None) -> None:
    """Open a settings file, folder or log for the friend (Windows only). The settings file goes to Notepad:
    the default action for a .py file can run it with Python instead of opening it (issue 25)."""
    if not platform.startswith("win"):
        return
    if what == "config":
        popen(["notepad.exe", target])
    else:
        (startfile or os.startfile)(target)  # noqa: S606

def make_handler(core: Core, extra: dict):
    s = core.s

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code=200, body=b"", ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, default=str).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _blocked(self, method: str, path: str) -> bool:
            if request_allowed(method, path, self.headers, self.server.server_address[1]):
                return False
            self._send(403, {"error": "forbidden"})
            return True

        def do_GET(self):
            u = urlparse(self.path)
            p = u.path
            if self._blocked("GET", p):
                return
            try:
                if p == "/":
                    return self._send(200, (TEMPLATES / "app.html").read_text(encoding="utf-8"), "text/html; charset=utf-8")
                if p.startswith("/api/upload/"):
                    return self._send(200, core.uploads.get(p.rsplit("/", 1)[-1], {"state": "unknown"}))
                if p == "/api/state":
                    since = int(parse_qs(u.query).get("since", ["0"])[0])
                    used = extra["api_used"]()
                    return self._send(200, {
                        "state": core.state, "log": list(core.lines)[-60:], "history": core.history,
                        "events": [e for e in core.events if e["id"] > since], "api_used": used,
                        "api_budget": s["G61_DAILY_REQUEST_BUDGET"], "driver": s["MY_DRIVER_NAME"],
                        "settings": {k: s[k] for k in ("DATA_DIR", "IRACING_DIR", "CONFIG_FILE", "IBT_IMPORT",
                                                       "IBT_HISTORY_IMPORT", "G61_SYNC_OWN_SESSIONS",
                                                       "G61_DAILY_REQUEST_BUDGET", "OLLAMA_ENABLED",
                                                       "IBT_RECENT_DAYS")},
                        "token_set": bool(s.get("G61_TOKEN")), "version": extra.get("version")})
                if p == "/api/update":
                    return self._send(200, core.update)
                if p == "/api/sessions":
                    return self._send(200, sessions_payload(s, include_older=parse_qs(u.query).get("all") == ["1"]))
                if p == "/api/combos":
                    return self._send(200, combos_payload(s))
                if p.startswith("/api/session/"):
                    return self._send(200, session_meta(s, int(p.rsplit("/", 1)[-1])))
                if p.startswith("/api/insight/"):
                    return self._send(200, insight_payload(s, int(p.rsplit("/", 1)[-1])))
                if p == "/api/references":
                    return self._send(200, references_payload(s, int(parse_qs(u.query).get("session", ["0"])[0])))
                if p == "/api/glossary":
                    from .report import GLOSSARY
                    return self._send(200, GLOSSARY)
                if p == "/api/import":
                    return self._send(200, import_payload(s))
                if p.startswith("/api/track/"):
                    f = Path(s["TRACKS_DIR"]) / (Path(unquote(p[len("/api/track/"):])).name + ".json")
                    return self._send(200, json.loads(f.read_text()) if f.exists() else [])
                if p == "/api/checks":
                    return self._send(200, [list(r) for r in doctor.run(s, online=bool(s.get("G61_TOKEN")))])
                if p.startswith("/assets/"):
                    name = Path(unquote(p[len("/assets/"):])).name
                    f = ASSETS / name
                    if f.suffix == ".woff2" and f.exists():
                        return self._send(200, f.read_bytes(), "font/woff2")
                    if name == BG_PHOTO.name and BG_PHOTO.exists():
                        return self._send(200, BG_PHOTO.read_bytes(), "image/jpeg")
                    if name == CHARTJS.name and CHARTJS.exists():
                        return self._send(200, CHARTJS.read_bytes(), "application/javascript")
                    icon = ICONS / name
                    if icon.suffix in ICON_TYPES and icon.is_file():
                        return self._send(200, icon.read_bytes(), ICON_TYPES[icon.suffix])
                    return self._send(404, {"error": "not found"})
                if p.startswith("/reports/"):
                    f = Path(s["REPORTS_DIR"]) / Path(unquote(p[len("/reports/"):])).name
                    if f.exists() and report_is_stale(s, f):
                        # rebuilt only when opened, so old sessions cost nothing until someone looks at them
                        try:
                            sid = int(f.stem.rsplit("_", 1)[-1])
                            with core.work_lock:
                                con = db.connect(s["DB_PATH"])
                                try:
                                    new = pipeline.render_session(con, core.cfg(), sid, log=core.log)
                                finally:
                                    con.close()
                            if new and Path(new).exists():
                                f = Path(new)
                        except Exception as e:
                            core.log(f"Could not refresh {f.name}, showing the saved one: {e}")
                    if f.exists():
                        return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
                return self._send(404, {"error": "not found"})
            except Exception as e:
                core.log(f"Page error on {p}: {e}")
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            p = urlparse(self.path).path
            if self._blocked("POST", p):
                return
            n = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(n) if n else b""
            try:
                if p == "/api/sync":
                    core.sync_now.set()
                    return self._send(200, {"ok": True})
                if p == "/api/load-older":
                    core.older_requests.set()
                    core.wake.set()
                    return self._send(200, {"ok": True})
                if p == "/api/reread":
                    core.reread_requests.set()
                    core.wake.set()
                    return self._send(200, {"ok": True})
                if p == "/api/update/check":
                    threading.Thread(target=core.run_check, kwargs={"force": True}, daemon=True).start()
                    return self._send(200, {"ok": True})
                if p == "/api/update/apply":
                    err = core.apply_update()
                    return self._send(200, {"ok": False, "error": err} if err else {"ok": True})
                if p == "/api/quit":
                    core.stop.set()
                    return self._send(200, {"ok": True})
                if p == "/api/upload":
                    name = Path(unquote(self.headers.get("X-Filename", "upload.csv"))).name
                    if not name.lower().endswith((".csv", ".csv.gz")):
                        return self._send(400, {"error": "Drop a Garage 61 lap CSV (.csv)"})
                    Path(s["INBOX_DIR"]).mkdir(parents=True, exist_ok=True)
                    (Path(s["INBOX_DIR"]) / name).write_bytes(data)
                    core.log(f"Received {name}")
                    import uuid
                    job = uuid.uuid4().hex[:10]
                    core.uploads[job] = {"state": "running", "name": name}
                    threading.Thread(target=core.upload_job, args=(job, name), daemon=True).start()
                    return self._send(200, {"ok": True, "name": name, "job": job})
                if p == "/api/track":
                    body = json.loads(data or b"{}")
                    f = Path(s["TRACKS_DIR"]) / (Path(body["slug"]).name + ".json")
                    corners = json.loads(f.read_text()) if f.exists() else []
                    for c, new in zip(corners, body["names"]):
                        if new and new.strip():
                            c["name"] = new.strip()[:24]
                    f.write_text(json.dumps(corners, indent=2))
                    core.log(f"Corner names saved for {body['slug']}. New reports use them.")
                    return self._send(200, {"ok": True})
                if p == "/api/open":
                    what = json.loads(data or b"{}").get("what")
                    if what == "garage61":
                        import webbrowser
                        from .report import G61_APP_URL
                        webbrowser.open(G61_APP_URL)
                        return self._send(200, {"ok": True})
                    target = {"config": s["CONFIG_FILE"], "data": s["DATA_DIR"], "reports": s["REPORTS_DIR"],
                              "log": core.log_file}.get(what)
                    if target:
                        open_local(what, target)
                    return self._send(200, {"ok": bool(target)})
                if p == "/api/reference":
                    body = json.loads(data or b"{}")
                    try:
                        name = set_reference(core, int(body.get("session")), str(body.get("choice")))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(200, {"ok": True, "report": name})
                if p == "/api/rerender":
                    sid = int(json.loads(data or b"{}").get("id"))
                    with core.work_lock:
                        con = db.connect(s["DB_PATH"])
                        try:
                            out = pipeline.render_session(con, core.cfg(), sid, log=core.log)
                        finally:
                            con.close()
                    return self._send(200, {"ok": True, "report": Path(out).name if out else None})
                return self._send(404, {"error": "not found"})
            except Exception as e:
                core.log(f"Request failed on {p}: {e}")
                return self._send(500, {"error": str(e)})

    return H


def find_edge() -> str | None:
    if not sys.platform.startswith("win"):
        return None
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return shutil.which("msedge")


# ---------------------------------------------------------------- one window per app

URL_FILE = "app.url"     # in the data folder: address of the running copy, so a second launch can show its window


def running_copy_url(data_dir: Path, alive=None) -> str | None:
    """None when no other copy runs. The running copy's local address when it wrote one, else ""."""
    from .watch import _alive
    alive = alive or _alive
    try:
        pid = int((Path(data_dir) / "watch.lock").read_text().strip() or 0)
    except (OSError, ValueError):
        return None
    if not pid or pid == os.getpid() or not alive(pid):
        return None
    try:
        url = (Path(data_dir) / URL_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return url if url.startswith("http://127.0.0.1:") else ""


def second_launch(data_dir: Path, open_window, note, log, alive=None) -> bool:
    """True when another copy already runs: show its window (or say so) instead of starting a second app."""
    url = running_copy_url(data_dir, alive=alive)
    if url is None:
        return False
    if url:
        log(f"Already running at {url}: opened its window.")
        open_window(url)
    else:
        log("Already running. Close the other window first.")
        note("iRacing AAR is already running", "Close the other window first, then open it again.")
    return True


def _append_log(log_file: str, msg: str) -> None:
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except OSError:
        pass


def write_url_file(data_dir: Path, url: str) -> None:
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        (Path(data_dir) / URL_FILE).write_text(url, encoding="utf-8")
    except OSError:
        pass


def remove_url_file(data_dir: Path, url: str) -> None:
    f = Path(data_dir) / URL_FILE
    try:
        if f.read_text(encoding="utf-8").strip() == url:
            f.unlink()
    except OSError:
        pass


def open_window(s: dict, url: str):
    """Edge app window on the app's own profile; the default browser when Edge is missing. Returns the Edge process."""
    edge = find_edge()
    if edge:
        profile = Path(s["DATA_DIR"]) / "window"
        return subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1240,860",
                                 "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])
    import webbrowser
    webbrowser.open(url)
    return None


def run_app(s: dict, sync_fn, api_used, version: str = "") -> None:
    data_dir = Path(s["DATA_DIR"])
    if second_launch(data_dir, open_window=lambda u: open_window(s, u), note=notify,
                     log=lambda m: _append_log(s["LOG_FILE"], m)):
        return
    try:
        db.connect(s["DB_PATH"]).close()              # any schema migration and its safety copy happen here, first
    except db.BackupError as e:
        _append_log(s["LOG_FILE"], str(e))
        notify("iRacing AAR", str(e))
        return
    except Exception:
        pass                                          # any other database error shows where it is used, as before
    core = Core(s, sync_fn, s["LOG_FILE"], version=version or VERSION)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(core, {"api_used": api_used, "version": version}))
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=core.watcher, daemon=True).start()
    threading.Thread(target=core.history_worker, daemon=True).start()
    threading.Thread(target=core.update_worker, daemon=True).start()
    core.log(f"App running at {url}")
    write_url_file(data_dir, url)

    proc = open_window(s, url)
    if proc is None:
        core.log("Edge not found: opened in your browser. Use the Quit button to stop the app.")

    try:
        while not core.stop.is_set():
            if proc is not None and proc.poll() is not None:
                core.log("Window closed. Stopping.")
                core.stop.set()
            time.sleep(0.5)
    except KeyboardInterrupt:
        core.stop.set()
    finally:
        server.shutdown()
        remove_url_file(data_dir, url)
        if proc is not None and proc.poll() is None:
            proc.terminate()
        time.sleep(1.5)                     # let the watcher release its lock
