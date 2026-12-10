"""The desktop app: a local web page in its own window, plus the background work.

  window       Microsoft Edge in app mode (no tabs, no address bar), pointed at a local server.
               Closing that window stops everything. Falls back to your default browser if Edge is missing.
  server       stdlib http.server on 127.0.0.1, random port. Serves the app page, reports and a small JSON API.
  watcher      thread: notices when you leave a session, reads the new .ibt files, builds the report.
  history      thread: reads older .ibt files a few at a time while you are not driving.
  notifier     Windows toast when a report is ready.

Nothing here is reachable from other machines: the server binds to 127.0.0.1 only.
"""
from __future__ import annotations

import json
import os
import queue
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

from . import db, doctor, ibt_sync, livery, pipeline
from .watch import WatchCfg, run_watch

TEMPLATES = Path(__file__).parent / "templates"


class Core:
    def __init__(self, s: dict, sync_fn, log_file: str):
        self.s = s
        self.sync_fn = sync_fn
        self.log_file = log_file
        self.lines: deque = deque(maxlen=300)
        self.state = {"name": "starting", "info": {}}
        self.stop = threading.Event()
        self.sync_now = threading.Event()
        self.work_lock = threading.Lock()          # one pipeline run at a time
        self.events: deque = deque(maxlen=50)      # 'report ready' events for the page
        self.event_id = 0
        self.history = {"done": 0, "total": 0, "running": False}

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
                            cars_dir=str(Path(s["DATA_DIR"]) / "cars"))

    def run_pipeline(self, coach: bool = True, inbox: str | None = None) -> list:
        with self.work_lock:
            return pipeline.run(self.cfg(coach, inbox), log=self.log)

    @property
    def history_inbox(self) -> str:
        # separate from the live inbox so old sessions never trigger 'report ready' notifications
        return str(Path(self.s["DATA_DIR"]) / "inbox-history")

    # ---------- threads ----------
    def watcher(self) -> None:
        s = self.s
        wcfg = WatchCfg(sync_delay_s=s["SYNC_DELAY_AFTER_SESSION_S"] if s.get("G61_SYNC_OWN_SESSIONS") else 25,
                        retry_minutes=s["SYNC_RETRY_MINUTES"], poll_minutes=s["POLL_MINUTES"], auto_open=False,
                        lock_file=s["LOCK_FILE"], stop_file=s["STOP_FILE"])
        try:
            run_watch(wcfg, do_sync=self.sync_fn, do_run=self.run_pipeline, inbox_dir=s["INBOX_DIR"],
                      log=self.log, stop_event=self.stop, sync_now=self.sync_now, on_state=self.on_state)
        except Exception as e:
            self.log("Watcher crashed: " + "".join(traceback.format_exception(e)))
            self.on_state("error", {"message": f"Crashed: {e}"})

    def history_worker(self) -> None:
        s = self.s
        if not (s.get("IBT_IMPORT") and s.get("IBT_HISTORY_IMPORT")):
            return
        con = db.connect(s["DB_PATH"])
        time.sleep(5)
        while not self.stop.is_set():
            done, total = ibt_sync.progress(con, s["IRACING_DIR"])
            self.history.update(done=done, total=total)
            if done >= total or self.driving:
                self.history["running"] = False
                self.stop.wait(30)
                continue
            self.history["running"] = True
            try:
                wrote, _left = ibt_sync.history_step(
                    con, iracing_dir=s["IRACING_DIR"], inbox_dir=self.history_inbox, driver_name=s["MY_DRIVER_NAME"],
                    batch=5, pause_s=s.get("IBT_SECONDS_BETWEEN_FILES", 2), log=self.log,
                    should_stop=lambda: self.stop.is_set() or self.driving)
                if wrote:
                    self.run_pipeline(coach=False, inbox=self.history_inbox)   # no coaching blocks, no notifications
            except Exception as e:
                self.log(f"History import paused: {e}")
                self.stop.wait(60)
        con.close()


# ---------------------------------------------------------------- data for the page

def sessions_payload(s: dict) -> list[dict]:
    con = db.connect(s["DB_PATH"])
    rows = con.execute("""SELECT s.*, f.path AS export_path FROM sessions s
                          LEFT JOIN session_files f ON f.session_id = s.id
                          WHERE s.hidden = 0 ORDER BY s.started_at DESC""").fetchall()
    reports = {p.name: p for p in Path(s["REPORTS_DIR"]).glob("*.html")}
    best_by_combo: dict = {}
    out = []
    for r in reversed(rows):                       # oldest first to mark personal bests as they happened
        r = dict(r)
        pb = False
        if r["combo"] and r["best_lap_s"]:
            prev = best_by_combo.get(r["combo"])
            pb = prev is None or r["best_lap_s"] < prev
            if pb:
                best_by_combo[r["combo"]] = r["best_lap_s"]
        rep = next((n for n in reports if n.endswith(f"_{r['id']}.html")), None)
        out.append({"id": r["id"], "date": (r["started_at"] or "")[:16].replace("T", " "), "car": r["car"],
                    "track": r["track"], "type": r["session_type"], "best": r["best_lap_s"],
                    "theo": r["theoretical_best_s"], "avg5": r["avg5_s"], "sigma": r["sigma_s"],
                    "track_temp": r["track_temp"], "pb": pb and best_by_combo.get(r["combo"]) is not None,
                    "report": rep, "source": "iracing" if "iRacing - " in (r["export_file"] or "") else "garage61"})
    con.close()
    return list(reversed(out))


def combos_payload(s: dict) -> list[dict]:
    con = db.connect(s["DB_PATH"])
    out = []
    for r in con.execute("""SELECT combo, car, track, COUNT(*) n, MIN(best_lap_s) best, MAX(started_at) last
                            FROM sessions WHERE combo IS NOT NULL AND hidden = 0 GROUP BY combo ORDER BY last DESC"""):
        ref = con.execute("SELECT * FROM refs WHERE combo=?", (r["combo"],)).fetchone()
        car = con.execute("SELECT * FROM car_info WHERE car=?", (r["car"],)).fetchone() if _has(con, "car_info") else None
        colors = livery.colors_for(str(Path(s["DATA_DIR"]) / "cars"), s["IRACING_DIR"], car["car_path"], car["user_id"]) if car else None
        out.append({"combo": r["combo"], "car": r["car"], "track": r["track"], "sessions": r["n"], "best": r["best"],
                    "last": (r["last"] or "")[:10], "ref": dict(ref) if ref else None, "colors": colors,
                    "track_slug": _slug(r["track"])})
    con.close()
    return out


def _has(con, table) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _slug(t):
    from .loaders import slug
    return slug(t or "")


# ---------------------------------------------------------------- notifications

def notify(title: str, body: str) -> None:
    """Windows toast through PowerShell's own app id: no extra packages, no console window."""
    if not sys.platform.startswith("win"):
        return
    t = title.replace("'", "''")
    b = body.replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          f"$x.GetElementsByTagName('text').Item(0).AppendChild($x.CreateTextNode('{t}')) > $null;"
          f"$x.GetElementsByTagName('text').Item(1).AppendChild($x.CreateTextNode('{b}')) > $null;"
          "$n = [Windows.UI.Notifications.ToastNotification]::new($x);"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($n)")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:
        pass


# ---------------------------------------------------------------- HTTP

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

        def do_GET(self):
            u = urlparse(self.path)
            p = u.path
            try:
                if p == "/":
                    return self._send(200, (TEMPLATES / "app.html").read_text(encoding="utf-8"), "text/html; charset=utf-8")
                if p == "/api/state":
                    since = int(parse_qs(u.query).get("since", ["0"])[0])
                    used = extra["api_used"]()
                    return self._send(200, {
                        "state": core.state, "log": list(core.lines)[-60:], "history": core.history,
                        "events": [e for e in core.events if e["id"] > since], "api_used": used,
                        "api_budget": s["G61_DAILY_REQUEST_BUDGET"], "driver": s["MY_DRIVER_NAME"],
                        "settings": {k: s[k] for k in ("DATA_DIR", "IRACING_DIR", "CONFIG_FILE", "IBT_IMPORT",
                                                       "IBT_HISTORY_IMPORT", "G61_SYNC_OWN_SESSIONS",
                                                       "G61_DAILY_REQUEST_BUDGET", "OLLAMA_ENABLED")},
                        "token_set": bool(s.get("G61_TOKEN")), "version": extra.get("version")})
                if p == "/api/sessions":
                    return self._send(200, sessions_payload(s))
                if p == "/api/combos":
                    return self._send(200, combos_payload(s))
                if p.startswith("/api/track/"):
                    f = Path(s["TRACKS_DIR"]) / (Path(unquote(p[len("/api/track/"):])).name + ".json")
                    return self._send(200, json.loads(f.read_text()) if f.exists() else [])
                if p == "/api/checks":
                    return self._send(200, [list(r) for r in doctor.run(s, online=bool(s.get("G61_TOKEN")))])
                if p.startswith("/reports/"):
                    f = Path(s["REPORTS_DIR"]) / Path(unquote(p[len("/reports/"):])).name
                    if f.exists():
                        return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
                return self._send(404, {"error": "not found"})
            except Exception as e:
                core.log(f"Page error on {p}: {e}")
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            p = urlparse(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(n) if n else b""
            try:
                if p == "/api/sync":
                    core.sync_now.set()
                    return self._send(200, {"ok": True})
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
                    threading.Thread(target=core.run_pipeline, daemon=True).start()
                    return self._send(200, {"ok": True, "name": name})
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
                    target = {"config": s["CONFIG_FILE"], "data": s["DATA_DIR"], "reports": s["REPORTS_DIR"],
                              "log": core.log_file}.get(what)
                    if target and sys.platform.startswith("win"):
                        os.startfile(target)  # noqa: S606
                    return self._send(200, {"ok": bool(target)})
                if p == "/api/rerender":
                    sid = int(json.loads(data or b"{}").get("id"))
                    with core.work_lock:
                        con = db.connect(s["DB_PATH"])
                        out = pipeline.render_session(con, core.cfg(), sid, log=core.log)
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


def run_app(s: dict, sync_fn, api_used, version: str = "") -> None:
    core = Core(s, sync_fn, s["LOG_FILE"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(core, {"api_used": api_used, "version": version}))
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=core.watcher, daemon=True).start()
    threading.Thread(target=core.history_worker, daemon=True).start()
    core.log(f"App running at {url}")

    edge = find_edge()
    proc = None
    if edge:
        profile = Path(s["DATA_DIR"]) / "window"
        proc = subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1240,860",
                                 "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])
    else:
        import webbrowser
        webbrowser.open(url)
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
        if proc is not None and proc.poll() is None:
            proc.terminate()
        time.sleep(1.5)                     # let the watcher release its lock
