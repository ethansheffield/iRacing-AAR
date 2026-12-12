"""iracing-aar entrypoint.

python aar.py compare --me <lap.csv> --ref <lap.csv> [--out report.html]
python aar.py session --export <export.csv> [--out report.html]
python aar.py run        process everything in INBOX_DIR into SQLite and write session reports
python aar.py reimport              one-time update of old .ibt files after a lap rule change (close the app first)
python aar.py report <session_id>   re-render one session report
python aar.py sync [--run]          pull new sessions from the Garage 61 API into the inbox
python aar.py check-api             test the token and save raw API samples to data/api-samples
python aar.py watch                 background mode: report opens by itself after each session
python aar.py stop                  stop a running watcher
python aar.py ui                    status window; the app runs while it is open
python aar.py doctor [--offline]    health checks (one API call unless --offline)
"""
# Settings live in Documents/iRacing AAR/config.py (created on first run). Updates never touch that folder.

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))

from aar_lib import paths as _paths  # noqa: E402


def _load_settings() -> dict:
    """Defaults from config.example.py, overridden by your config.py in the data folder."""
    cfg: dict = {}
    exec(compile((APP_DIR / "config.example.py").read_text(encoding="utf-8"), "config.example.py", "exec"), cfg)
    data_dir = _paths.default_data_dir()
    _paths.migrate_from_app_folder(APP_DIR, data_dir, log=lambda m: None)
    user = data_dir / "config.py"
    if not user.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        old = APP_DIR / "config.py"
        user.write_text((old if old.exists() else APP_DIR / "config.example.py").read_text(encoding="utf-8"), encoding="utf-8")
    exec(compile(user.read_text(encoding="utf-8"), str(user), "exec"), cfg)
    cfg = {k: v for k, v in cfg.items() if k.isupper()}
    root = Path(cfg.get("DATA_DIR") or data_dir)
    cfg.update(
        CONFIG_FILE=str(user), DATA_DIR=str(root),
        IRACING_DIR=str(cfg.get("IRACING_DIR") or _paths.default_iracing_dir()),
        INBOX_DIR=str(root / "inbox"), PROCESSED_DIR=str(root / "processed"), FAILED_DIR=str(root / "failed"),
        TRACKS_DIR=str(root / "tracks"), REPORTS_DIR=str(root / "reports"), DB_PATH=str(root / "aar.db"),
        LOG_FILE=str(root / "aar.log"), LOCK_FILE=str(root / "watch.lock"), STOP_FILE=str(root / "watch.stop"),
        API_SAMPLES_DIR=str(root / "api-samples"),
    )
    return cfg


globals().update(_load_settings())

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
                        spacing=CORNER_MIN_SPACING, slow_cutoff_pct=SLOW_LAP_CUTOFF_PCT, coach=coach,
                        iracing_dir=IRACING_DIR, cars_dir=str(Path(DATA_DIR) / "cars"),
                        recent_days=IBT_RECENT_DAYS, min_clean_laps=MIN_CLEAN_LAPS_FOR_STATS)


def cmd_run(a) -> None:
    cfg = _cfg()
    paths = pipeline.run(cfg, log=log)
    con = db.connect(cfg.db_path)
    print(f"{len(paths)} report(s) written. DB rows: {db.counts(con)}")


def cmd_reimport(a) -> None:
    """One-time update after a lap rule change: read the old .ibt files again, no pause, rebuild the sessions."""
    from aar_lib import ibt_sync
    con = db.connect(DB_PATH)
    left = ibt_sync.reimport_left(con, IRACING_DIR)
    if not left:
        print("Nothing to update: every telemetry file has the current lap summary.")
        return
    print(f"{left} telemetry files to read again. Close the app first so only one program writes the database.")
    hist = str(Path(DATA_DIR) / "inbox-history")
    cfg = _cfg()
    cfg.inbox_dir, cfg.coach = hist, None
    ibt_sync.reimport_all(con, iracing_dir=IRACING_DIR, inbox_dir=hist, driver_name=MY_DRIVER_NAME, log=log,
                          run_pipeline=lambda: pipeline.run(cfg, log=log))
    print(f"Done. {ibt_sync.reimport_left(con, IRACING_DIR)} files left.")


def cmd_report(a) -> None:
    cfg = _cfg()
    con = db.connect(cfg.db_path)
    pipeline.render_session(con, cfg, a.session_id)


STATUS: dict = {}
from aar_lib.version import VERSION  # noqa: E402  (shared with the status window and the updater)


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    if sys.stdout:                     # pythonw has no console
        print(line, flush=True)
    Path(LOG_FILE).parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _sync(save_raw: bool = False, logger=None) -> int:
    """New laps from .ibt files (no API), then Garage 61 only if switched on or a reference id is pending."""
    lg = logger or log
    n = 0
    con = db.connect(DB_PATH)
    if IBT_IMPORT:
        from aar_lib import ibt_sync
        n += ibt_sync.new_sessions(con, iracing_dir=IRACING_DIR, inbox_dir=INBOX_DIR, driver_name=MY_DRIVER_NAME, log=lg)
    if G61_TOKEN and (G61_SYNC_OWN_SESSIONS or save_raw or _refs_pending(con)):
        from aar_lib import sync as sync_mod
        files = sync_mod.sync(con, token=G61_TOKEN, inbox_dir=INBOX_DIR, base_url=G61_BASE_URL, days=G61_SYNC_DAYS,
                              max_requests=G61_MAX_REQUESTS_PER_RUN, reference_lap_ids=REFERENCE_LAP_IDS,
                              save_raw_dir=API_SAMPLES_DIR if save_raw else None, log=lg,
                              daily_budget=G61_DAILY_REQUEST_BUDGET, min_interval_s=G61_MIN_SECONDS_BETWEEN_REQUESTS,
                              status=STATUS, own_sessions=bool(G61_SYNC_OWN_SESSIONS or save_raw))
        n += len(files)
    return n


def _refs_pending(con) -> bool:
    have = {r["lap_id"] for r in con.execute("SELECT lap_id FROM laps")}
    return any(lid not in have for lid in REFERENCE_LAP_IDS)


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
    log(f"Sync test pulled {n} file(s). Raw API responses saved in {API_SAMPLES_DIR} for checking.")


def cmd_watch(a) -> None:
    from aar_lib.watch import WatchCfg, run_watch
    wcfg = WatchCfg(sync_delay_s=SYNC_DELAY_AFTER_SESSION_S, retry_minutes=SYNC_RETRY_MINUTES,
                    poll_minutes=POLL_MINUTES, auto_open=AUTO_OPEN_REPORT, lock_file=LOCK_FILE, stop_file=STOP_FILE,
                    g61_sync=bool(G61_TOKEN and G61_SYNC_OWN_SESSIONS))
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


def cmd_version(a) -> None:
    """Import every aar_lib module (smoke test used by the updater), then print the version."""
    import importlib
    import pkgutil
    import aar_lib
    for m in pkgutil.iter_modules(aar_lib.__path__):
        if m.name != "__init__":
            importlib.import_module(f"aar_lib.{m.name}")
    print(VERSION)


def cmd_ui(a) -> None:
    from aar_lib import app
    from aar_lib.sync import requests_today

    shared = {}                          # one connection for the 2 second status poll, not one per poll

    def api_used():
        try:
            if "con" not in shared:
                shared["con"] = db.connect(DB_PATH)
            return requests_today(shared["con"])
        except Exception:
            shared.pop("con", None)
            return 0

    settings = _settings()
    if _required_install_on_launch(settings):
        return                           # the helper installs the required update and reopens the app
    app.run_app(settings, sync_fn=lambda: _sync(), api_used=api_used, version=VERSION)


def _required_install_on_launch(s: dict) -> bool:
    """A staged required update installs before the window opens (UPDATE_CHECK on, Windows, not a dev copy,
    not in a session)."""
    from aar_lib import app
    update_check = bool(s.get("UPDATE_CHECK", True))
    if not update_check or not sys.platform.startswith("win") or (APP_DIR / ".git").exists():
        return False
    try:
        from aar_lib.watch import IRacingState
        driving = IRacingState(lambda m: None).driving()
    except Exception:
        driving = False
    try:
        return app.install_on_launch(APP_DIR, Path(s["DATA_DIR"]), VERSION, driving, update_check=update_check)
    except Exception as e:
        print(f"Could not start the required update ({type(e).__name__}: {e}). Opening the app.")
        return False


def cmd_stop(a) -> None:
    Path(STOP_FILE).parent.mkdir(parents=True, exist_ok=True)
    Path(STOP_FILE).write_text("stop")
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

    sub.add_parser("reimport", help="one-time update: read old .ibt files again after a lap rule change"
                   ).set_defaults(fn=cmd_reimport)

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
    sub.add_parser("version", help="print the version after importing every module").set_defaults(fn=cmd_version)
    dr = sub.add_parser("doctor", help="health checks")
    dr.add_argument("--offline", action="store_true", help="skip the one Garage 61 API call")
    dr.set_defaults(fn=cmd_doctor)

    a = p.parse_args(argv)
    a.fn(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
