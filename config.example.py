"""Your settings for iracing-aar. Lives in Documents/iRacing AAR/config.py, so updates never touch it.

Created from the app's config.example.py on first run. Edit the values below, then restart the app.
Settings missing here fall back to the defaults in config.example.py.
"""
# ===================== SETTINGS =====================
MY_DRIVER_NAME = ""                 # your name exactly as Garage 61 shows it. The installer asks for it.

# Garage 61 API (personal access token from garage61.net/developer/applications). The installer fills this in.
G61_TOKEN = ""
G61_BASE_URL = "https://garage61.net/api/v1"
G61_SYNC_DAYS = 7                   # how far back the first sync looks
G61_MAX_REQUESTS_PER_RUN = 25         # hard cap per sync
G61_DAILY_REQUEST_BUDGET = 150         # hard cap per day across all syncs (your own safety net)
G61_MIN_SECONDS_BETWEEN_REQUESTS = 1.5 # spacing between API calls
REFERENCE_LAP_IDS = [               # Garage 61 lap ids to use as references (last part of the lap's filename or URL)
    "01JXTHAG7Y8K1BJX2PYJNWGMH8",   # Soren Broby 1:42.179, Corvette Z06 GT3.R, Daytona Road Course
]

# Background watcher
AUTO_OPEN_REPORT = True
SYNC_DELAY_AFTER_SESSION_S = 90     # wait for the Garage 61 agent to upload after you leave the car
SYNC_RETRY_MINUTES = 10             # keep checking this long if the laps are not there yet
POLL_MINUTES = 30                   # timed sync, only used when iRacing detection is not available

# Where things live. Blank means the default: Documents/iRacing AAR and Documents/iRacing.
DATA_DIR = ""
IRACING_DIR = ""

# Your own laps come from iRacing's telemetry files (.ibt). No Garage 61 calls needed for them.
IBT_IMPORT = True
IBT_HISTORY_IMPORT = True           # read recent .ibt files in the background while you are not driving
IBT_PB_SCAN = True                  # first launch: read the lap times of all your history (newest first) so PBs are right
IBT_RECENT_DAYS = 7                 # sessions older than this are not loaded or listed until you ask for them
IBT_SECONDS_BETWEEN_FILES = 2       # keeps the background import gentle on your PC

# Garage 61 API: off by default now that your laps come from .ibt files. Turn on to also pull sessions
# you drove elsewhere, or to fetch reference laps by id. Dropping a Garage 61 CSV into the app works either way.
G61_SYNC_OWN_SESSIONS = False

GRID_POINTS = 4000
CORNER_PROMINENCE_KPH = 6
CORNER_MIN_SPACING = 40
SLOW_LAP_CUTOFF_PCT = 107        # laps slower than this % of session best are excluded
MIN_CLEAN_LAPS_FOR_STATS = 3     # below this many clean laps, Avg best 5, consistency and typical-lap numbers show "--"

COACH_ENABLED = True             # FIX / STOP / FOCUS card and training blocks
OLLAMA_ENABLED = False           # optional: let a local model word the coaching lines
OLLAMA_URL = "http://localhost:11434"
OLLAMA_MODEL = "qwen2.5:14b"
OLLAMA_TIMEOUT_S = 60

# Updates
UPDATE_CHECK = True             # look for new releases on GitHub (at most once a day)
UPDATE_REPO = "ethansheffield/iRacing-AAR"   # GitHub repo that publishes releases

# Releases (only for whoever publishes releases; friends leave this empty).
# GitHub fine-grained token used by tools/release.py: only this repository, permission Contents read and write.
# Never commit it or share it. This config.py lives outside the app folder and config.py is gitignored.
GITHUB_RELEASE_TOKEN = ""
# ==================================================
