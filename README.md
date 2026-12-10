# iracing-aar

Self-hosted after-action reports for iRacing, built on Garage 61 data. Single user.

Drop Garage 61 CSV exports into `data/inbox/`, run one command, get an HTML debrief per session:
where you lost time against a reference lap, per-corner braking/apex/exit numbers, consistency,
trend vs previous sessions on the same car and track, and one fix / one stop / next-session focus.

## Status

| Phase | Worker file | Status |
|---|---|---|
| 1. Lap vs reference report | `workers/W1-lap-compare-report.md` | Not started (prototype proven, see `prototype/`) |
| 2. Session stats from export | `workers/W2-session-stats.md` | Not started |
| 3. SQLite history and trends | `workers/W3-history-sqlite.md` | Not started |
| 4. Coaching layer (rules + Ollama) | `workers/W4-coaching-layer.md` | Not started |
| 5. Garage 61 API sync | `workers/W5-g61-api-sync.md` | Blocked: waiting on G61 app approval |

Run order and parallelism: see `workers/README.md`.

## Stack

- Python 3.11+, pandas, numpy, scipy, jinja2
- SQLite (single file at `data/aar.db`)
- Static HTML report per session, Chart.js from CDN
- Optional: Ollama for the written coaching lines

## Layout (target)

```
aar.py                 entrypoint, ALL user config constants at the top
aar_lib/
  loaders.py           read + classify G61 CSVs (own lap, reference lap, session export)
  align.py             distance alignment, delta trace, track length from GPS
  corners.py           corner detection, per-corner metrics, track corner maps
  session.py           session export parsing, clean-lap filter, theoretical best, consistency
  report.py            HTML rendering (jinja2 template in aar_lib/templates/)
  db.py                SQLite schema + queries (phase 3)
  coach.py             rule flags + LLM wording (phase 4)
  g61_api.py           Garage 61 API client (phase 5)
data/                  gitignored: inbox/, samples/, tracks/, aar.db
reports/               gitignored: generated HTML
docs/                  data scope, metric definitions
prototype/             the analysis that proved the approach
```

## Usage (target)

```
python aar.py run            # process everything in data/inbox/, write reports/<session>.html
python aar.py report <id>    # re-render one session
```

## Data privacy

Reference laps belong to other drivers. Never commit CSVs. `data/` and `reports/` are gitignored.
