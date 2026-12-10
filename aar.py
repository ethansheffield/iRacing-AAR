"""iracing-aar entrypoint.

python aar.py compare --me <lap.csv> --ref <lap.csv> [--out report.html]
python aar.py session --export <export.csv> [--out report.html]
python aar.py run        process everything in INBOX_DIR into SQLite and write session reports
python aar.py report <session_id>   re-render one session report
python aar.py sync [--run]          pull new sessions from the Garage 61 API into the inbox
python aar.py check-api             test the token and save raw API samples to data/api-samples
python aar.py watch                 background mode: report opens by itself after each session
python aar.py stop                  stop a running watcher
python aar.py ui                    status window; the app runs while it is open
python aar.py doctor [--offline]    health checks (one API call unless --offline)
"""
# Settings live in config.py (created from config.example.py on first run). Updates never overwrite config.py.


import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)   # relative paths in config.py are relative to this folder

if not Path("config.py").exists():
    import shutil
    shutil.copy("config.example.py", "config.py")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import *  # noqa: E402,F401,F403  all settings constants
import config as _config  # noqa: E402

# Settings added in newer versions fall back to the example defaults if your config.py predates them.
import importlib.util as _ilu  # noqa: E402
_spec = _ilu.spec_from_file_location("_cfg_defaults", "config.example.py")
_defaults = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_defaults)
for _k in dir(_defaults):
    if _k.isupper() and not hasattr(_config, _k):
        globals()[_k] = getattr(_defaults, _k)

from aar_lib import report
from aar_lib.compare import build_compare
from aar_lib.loaders import slug
from aar_lib.session import build_session
from aar_lib import db, pipeline


def cmd_compare(a) -> None:
    comp = build_compare(a.me, a.ref, tracks_dir=TRACKS_DIR, me_lap_time_s=a.me_time, ref_lap_time_s=a.ref_time,
                         grid_points=GRID_POINTS, prominence_kph=CORNER_PROMINENCE_KPH, spacing=CORNER_MIN_SPACING)
    out = a.out or Path(REPORTS_DIR) / f"compare_{slug(comp['car'] or 'car')}_{slug(comp['track'] or 'track')}_{comp['me']['lap_id'] or 'lap'}.html"
    path = report.render(out, title=f"{comp['car']} at {comp['track']}", subtitle="Lap vs reference", compare=comp)
    print(f"Report: {path}")
    print(f"Gap {comp['summary']['gap_s']:+.3f}s, biggest loss {comp['biggest']['name']} {comp['biggest']['time_lost_s']:+.2f}s")


def cmd_session(a) -> None:
    sess = build_session(a.export, SLOW_LAP_CUTOFF_PCT)
    st = sess["stats"]
    out = a.out or Path(REPORTS_DIR) / f"session_{Path(a.export).stem[:60]}.html"
    path = report.render(out, title="Session report", subtitle=Path(a.export).name, session=sess)
    print(f"Report: {path}")
    print(f"Best {report.fmt_laptime(st['best_lap_s'])}, theoretical {report.fmt_laptime(st['theoretical_best_s'])}, "
          f"{st['valid_clean_laps']} clean laps, sigma {st['consistency_sigma_s']:.2f}s")


def _cfg() -> pipeline.Cfg:
    coach = None
    if COACH_ENABLED:
        coach = {"ollama_enabled": OLLAMA_ENABLED, "ollama_url": OLLAMA_URL,
                 "ollama_model": OLLAMA_MODEL, "ollama_timeout_s": OLLAMA_TIMEOUT_S}
    return pipeline.Cfg(my_driver_name=MY_DRIVER_NAME, inbox_dir=INBOX_DIR, processed_dir=PROCESSED_DIR,
                        tracks_dir=TRACKS_DIR, reports_dir=REPORTS_DIR, db_path=DB_PATH,
                        grid_points=GRID_POINTS, prominence_kph=CORNER_PROMINENCE_KPH,
                        spacing=CORNER_MIN_SPACING, slow_cutoff_pct=SLOW_LAP_CUTOFF_PCT, coach=coach)


def cmd_run(a) -> None:
    cfg = _cfg()
    paths = pipeline.run(cfg, log=log)
    con = db.connect(cfg.db_path)
    print(f"{len(paths)} report(s) written. DB rows: {db.counts(con)}")


def cmd_report(a) -> None:
    cfg = _cfg()
    con = db.connect(cfg.db_path)
    pipeline.render_session(con, cfg, a.session_id)


LOG_FILE = "data/aar.log"
STATUS: dict = {}          # shared with the status window: live API client, etc.


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    if sys.stdout:                     # pythonw has no console
        print(line, flush=True)
    Path(LOG_FILE).parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _sync(save_raw: bool = False) -> int:
    from aar_lib import sync as sync_mod
    con = db.connect(DB_PATH)
    files = sync_mod.sync(con, token=G61_TOKEN, inbox_dir=INBOX_DIR, base_url=G61_BASE_URL, days=G61_SYNC_DAYS,
                          max_requests=G61_MAX_REQUESTS_PER_RUN, reference_lap_ids=REFERENCE_LAP_IDS,
                          save_raw_dir="data/api-samples" if save_raw else None, log=log,
                          daily_budget=G61_DAILY_REQUEST_BUDGET, min_interval_s=G61_MIN_SECONDS_BETWEEN_REQUESTS,
                          status=STATUS)
    return len(files)


def cmd_sync(a) -> None:
    n = _sync()
    log(f"{n} file(s) pulled into {INBOX_DIR}")
    if a.run:
        cmd_run(a)


def cmd_check_api(a) -> None:
    from aar_lib.g61_api import G61, driver_name_safe
    api = G61(G61_TOKEN, G61_BASE_URL, max_requests=5, log=log)
    me = api.me()
    log(f"Token OK: {driver_name_safe(me)} ({me.get('subscriptionPlan')}), permissions: {', '.join(me.get('apiPermissions', []))}")
    n = _sync(save_raw=True)
    log(f"Sync test pulled {n} file(s). Raw API responses saved in data/api-samples for checking.")


def cmd_watch(a) -> None:
    from aar_lib.watch import WatchCfg, run_watch
    wcfg = WatchCfg(sync_delay_s=SYNC_DELAY_AFTER_SESSION_S, retry_minutes=SYNC_RETRY_MINUTES,
                    poll_minutes=POLL_MINUTES, auto_open=AUTO_OPEN_REPORT)
    try:
        run_watch(wcfg, do_sync=_sync if G61_TOKEN else (lambda: 0),
                  do_run=lambda: pipeline.run(_cfg(), log=log), inbox_dir=INBOX_DIR, log=log)
    except Exception as e:          # pythonw has no console, so make sure crashes land in the log
        import traceback
        log("Watcher crashed: " + "".join(traceback.format_exception(e)))
        raise


def _settings() -> dict:
    return {k: v for k, v in globals().items() if k.isupper()}


def cmd_doctor(a) -> None:
    from aar_lib import doctor
    sys.exit(doctor.print_report(doctor.run(_settings(), online=not a.offline)))


def cmd_ui(a) -> None:
    import threading
    from aar_lib import doctor
    from aar_lib.sync import requests_today
    from aar_lib.ui import App
    from aar_lib.watch import WatchCfg, run_watch

    stop_event, sync_now = threading.Event(), threading.Event()
    wcfg = WatchCfg(sync_delay_s=SYNC_DELAY_AFTER_SESSION_S, retry_minutes=SYNC_RETRY_MINUTES,
                    poll_minutes=POLL_MINUTES, auto_open=AUTO_OPEN_REPORT)
    ui_log = {"fn": None}
    file_log = log

    def both(msg):
        file_log(msg)
        if ui_log["fn"]:
            ui_log["fn"](f"{datetime.now():%H:%M:%S}  {msg}")

    def start_watch(on_log, on_state):
        ui_log["fn"] = on_log
        try:
            run_watch(wcfg, do_sync=lambda: _sync_logged(both) if G61_TOKEN else 0,
                      do_run=lambda: pipeline.run(_cfg(), log=both), inbox_dir=INBOX_DIR, log=both,
                      stop_event=stop_event, sync_now=sync_now, on_state=on_state)
        except Exception as e:
            import traceback
            both("Watcher crashed: " + "".join(traceback.format_exception(e)))
            on_state("error", {"message": f"Crashed: {e}. See data/aar.log"})

    def api_status():
        try:
            used = requests_today(db.connect(DB_PATH))
        except Exception:
            used = 0
        api = STATUS.get("api")
        return used, dict(api.headroom) if api else {}

    App(start_watch=start_watch, request_sync=sync_now.set, stop=stop_event.set,
        run_checks=lambda: doctor.run(_settings(), online=True), reports_dir=REPORTS_DIR, log_file=LOG_FILE,
        api_status=api_status, budget=G61_DAILY_REQUEST_BUDGET).run()


def _sync_logged(logger) -> int:
    global log
    old, log = log, logger
    try:
        return _sync()
    finally:
        log = old


def cmd_stop(a) -> None:
    Path("data").mkdir(exist_ok=True)
    Path("data/watch.stop").write_text("stop")
    print("Stop requested. The watcher exits within a few seconds.")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="aar")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compare", help="one own lap vs one reference lap")
    c.add_argument("--me", required=True)
    c.add_argument("--ref", required=True)
    c.add_argument("--me-time", type=float, help="lap time in seconds if the filename was renamed")
    c.add_argument("--ref-time", type=float)
    c.add_argument("--out")
    c.set_defaults(fn=cmd_compare)

    s = sub.add_parser("session", help="session stats from a Garage 61 session export")
    s.add_argument("--export", required=True)
    s.add_argument("--out")
    s.set_defaults(fn=cmd_session)

    r = sub.add_parser("run", help="process the inbox")
    r.set_defaults(fn=cmd_run)

    rp = sub.add_parser("report", help="re-render one session report from the DB")
    rp.add_argument("session_id", type=int)
    rp.set_defaults(fn=cmd_report)

    sy = sub.add_parser("sync", help="pull new sessions from the Garage 61 API")
    sy.add_argument("--run", action="store_true", help="process the inbox afterwards")
    sy.set_defaults(fn=cmd_sync)
    sub.add_parser("check-api", help="test the token").set_defaults(fn=cmd_check_api)
    sub.add_parser("watch", help="background mode").set_defaults(fn=cmd_watch)
    sub.add_parser("stop", help="stop the watcher").set_defaults(fn=cmd_stop)
    sub.add_parser("ui", help="status window (closing it stops the app)").set_defaults(fn=cmd_ui)
    dr = sub.add_parser("doctor", help="health checks")
    dr.add_argument("--offline", action="store_true", help="skip the one Garage 61 API call")
    dr.set_defaults(fn=cmd_doctor)

    a = p.parse_args(argv)
    a.fn(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
