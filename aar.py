"""iracing-aar entrypoint.

python aar.py compare --me <lap.csv> --ref <lap.csv> [--out report.html]
python aar.py session --export <export.csv> [--out report.html]
python aar.py run        process everything in INBOX_DIR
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

OLLAMA_ENABLED = False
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


def cmd_compare(a) -> None:
    comp = build_compare(a.me, a.ref, tracks_dir=TRACKS_DIR, me_lap_time_s=a.me_time, ref_lap_time_s=a.ref_time,
                         grid_points=GRID_POINTS, prominence_kph=CORNER_PROMINENCE_KPH, spacing=CORNER_MIN_SPACING)
    out = a.out or Path(REPORTS_DIR) / f"compare_{slug(comp['car'] or 'car')}_{slug(comp['track'] or 'track')}_{comp['me']['lap_id'] or 'lap'}.html"
    path = report.render(out, title=f"{comp['car']} at {comp['track']}", subtitle="Lap vs reference", compare=comp)
    print(f"Report: {path}")
    print(f"Gap {comp['summary']['gap_s']:+.3f}s, biggest loss {comp['biggest']['name']} {comp['biggest']['time_lost_s']:+.2f}s")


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

    a = p.parse_args(argv)
    a.fn(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
