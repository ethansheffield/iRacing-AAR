"""iracing-aar entrypoint.

python aar.py compare --me <lap.csv> --ref <lap.csv> [--out report.html]
python aar.py session --export <export.csv> [--out report.html]
python aar.py run        process everything in INBOX_DIR into SQLite and write session reports
python aar.py report <session_id>   re-render one session report
python aar.py sync [--run]          pull new sessions from the Garage 61 API into the inbox
python aar.py check-api             test the token and save raw API samples to data/api-samples
python aar.py watch                 background mode: report opens by itself after each session
python aar.py stop                  stop a running watcher
"""
# ===================== CONFIG =====================
MY_DRIVER_NAME = "Ethan Sheffield"

# Garage 61 API (personal access token from garage61.net/developer/applications). The installer fills this in.
G61_TOKEN = ""
G61_BASE_URL = "https://garage61.net/api/v1"
G61_SYNC_DAYS = 14                  # how far back the first sync looks
G61_MAX_REQUESTS_PER_RUN = 60
REFERENCE_LAP_IDS = [               # Garage 61 lap ids to use as references (last part of the lap's filename or URL)
    "01JXTHAG7Y8K1BJX2PYJNWGMH8",   # Soren Broby 1:42.179, Corvette Z06 GT3.R, Daytona Road Course
]

# Background watcher
AUTO_OPEN_REPORT = True
SYNC_DELAY_AFTER_SESSION_S = 90     # wait for the Garage 61 agent to upload after you leave the car
SYNC_RETRY_MINUTES = 10             # keep checking this long if the laps are not there yet
POLL_MINUTES = 15                   # timed sync when iRacing detection is not available

INBOX_DIR = "data/inbox"
SAMPLES_DIR = "data/samples"
TRACKS_DIR = "data/tracks"
PROCESSED_DIR = "data/processed"
REPORTS_DIR = "reports"
DB_PATH = "data/aar.db"

GRID_POINTS = 4000
CORNER_PROMINENCE_KPH = 6
CORNER_MIN_SPACING = 40
SLOW_LAP_CUTOFF_PCT = 107        # laps slower than this % of session best are excluded

COACH_ENABLED = True             # FIX / STOP / FOCUS card and training blocks
OLLAMA_ENABLED = False           # optional: let a local model word the coaching lines
OLLAMA_URL = "http://localhost:11434"
OLLAMA_MODEL = "qwen2.5:14b"
OLLAMA_TIMEOUT_S = 60
# ==================================================

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)   # relative paths above are relative to this file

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
                          save_raw_dir="data/api-samples" if save_raw else None, log=log)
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

    a = p.parse_args(argv)
    a.fn(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
