"""iracing-aar entrypoint.

python aar.py compare --me <lap.csv> --ref <lap.csv> [--out report.html]
python aar.py session --export <export.csv> [--out report.html]
python aar.py run        process everything in INBOX_DIR into SQLite and write session reports
python aar.py report <session_id>   re-render one session report
"""
# ===================== CONFIG =====================
MY_DRIVER_NAME = "Ethan Sheffield"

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

COACH_ENABLED = False            # FIX / STOP / FOCUS card and training blocks
OLLAMA_ENABLED = False           # optional: let a local model word the coaching lines
OLLAMA_URL = "http://localhost:11434"
OLLAMA_MODEL = "qwen2.5:14b"
OLLAMA_TIMEOUT_S = 60
# ==================================================

import argparse
import sys
from pathlib import Path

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
    paths = pipeline.run(cfg)
    con = db.connect(cfg.db_path)
    print(f"{len(paths)} report(s) written. DB rows: {db.counts(con)}")


def cmd_report(a) -> None:
    cfg = _cfg()
    con = db.connect(cfg.db_path)
    pipeline.render_session(con, cfg, a.session_id)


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

    a = p.parse_args(argv)
    a.fn(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
