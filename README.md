<p align="center">
  <img src="aar_lib/assets/icon/aar-256.png" alt="iRacing AAR logo" width="128">
</p>

<h1 align="center">iRacing After Action Report</h1>

<p align="center">
  Automatic post-session debriefs for iRacing. Drive, climb out, and a report on where you lost time is waiting for you.
</p>

<p align="center">
  <a href="https://github.com/ethansheffield/iRacing-AAR/actions/workflows/tests.yml"><img src="https://github.com/ethansheffield/iRacing-AAR/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/ethansheffield/iRacing-AAR/releases/latest"><img src="https://img.shields.io/github/v/release/ethansheffield/iRacing-AAR?label=release" alt="latest release"></a>
  <img src="https://img.shields.io/badge/platform-Windows-0078D6" alt="Windows">
  <img src="https://img.shields.io/badge/python-3.12%2B-3776AB" alt="Python 3.12+">
</p>

<!-- Screenshot slot: add docs/images/report.png and uncomment
<p align="center"><img src="docs/images/report.png" alt="Session report" width="900"></p>
-->

## What it does

iRacing AAR watches your telemetry folder. When you leave a session it reads the `.ibt` file iRacing saved, stores the laps in a local database, and builds an HTML debrief you open from the app. About a minute after you get out of the car, Windows shows a notification that the report is ready.

Each report answers three questions: where did the time go, is it a pattern, and what should I change next time.

- **Lap vs reference.** Your lap against your PB or a Garage 61 reference lap, with the track map and every trace (speed, throttle, brake, steering, delta) on one shared cursor.
- **Sectors and braking zones.** Time lost per sector, plus brake point, rise time, peak pressure, release, ABS use and lock-ups for every braking zone.
- **Consistency.** Clean-lap filtering, theoretical best, average of your best five, and spread across the session.
- **Trends.** How this session compares with your previous ones in the same car at the same track.
- **Coaching tips.** Ranked by seconds gained, each with a confidence level. The top one is the single fix for your next session. A local LLM through Ollama can reword the tips if you want; the numbers are always checked against the computed data.

## Install

Windows 10 or 11, iRacing, and Python 3.12 or newer.

1. Download the latest zip from [Releases](https://github.com/ethansheffield/iRacing-AAR/releases/latest) and unzip it.
2. Double-click `install.bat`. It installs the Python packages into a local `.venv`, asks for your name and (optionally) a Garage 61 token, and adds a desktop shortcut.
3. Make sure iRacing saves telemetry: `irsdkEnableDisk=1` in `Documents\iRacing\app.ini`.
4. Open **iRacing AAR** from the desktop and keep it running while you drive.

If Windows SmartScreen says "Windows protected your PC", choose More info, then Run anyway. [INSTALL.txt](INSTALL.txt) has the full walkthrough.

## Using it

The app runs in its own small window.

| Tab | What's there |
|---|---|
| Sessions | Every session, newest first. Click one to open its report. Drop a Garage 61 lap CSV on the window to use it as the reference lap. |
| Cars and tracks | Best laps, reference laps, livery colours. |
| History import | Reads the last 7 days of telemetry in the background and pauses while you drive. Older sessions load on request. |
| Settings | File locations, settings, health checks. |

Your `.ibt` files are only ever read, never changed. Everything the app writes (settings, database, reports, backups) lives in `Documents\iRacing AAR` and survives updates and reinstalls.

## Updates

The app checks GitHub once a day and shows a banner when a new version is out. Updates are signed: the app refuses any release that wasn't signed with the project's release key. Your database is backed up before every update and the last three backups are kept. Set `UPDATE_CHECK = False` in settings to turn checks off.

## Garage 61

Optional. Your own laps come straight from iRacing, so normal use makes no Garage 61 requests. A token is only needed to fetch reference laps by ID or to pull sessions you drove on another PC. Every call respects Garage 61's [rate limits](https://garage61.net/developer/rate-limits), with hard caps of 25 requests per sync and 150 per day.

## Privacy

Nothing leaves your PC except the daily update check and any Garage 61 calls you turn on. No accounts, no telemetry upload, no analytics. Reference laps belong to other drivers, so the repo never contains lap CSVs.

## Command line

The app is the normal way in, but everything is scriptable from the app folder:

```
python aar.py ui                  # open the app window
python aar.py watch               # background watcher only
python aar.py report <session>    # re-render one report
python aar.py sync --run          # pull from Garage 61, then process
python aar.py doctor              # health checks
python aar.py version
```

## Development

```
python -m pip install -r requirements.txt
python -m pytest -q
python aar.py doctor --offline
```

Settings live as constants at the top of `config.py`, created from `config.example.py`. Metric definitions are in [docs/metrics.md](docs/metrics.md). Release steps are in [docs/releasing.md](docs/releasing.md).

```
aar.py            entry point and CLI
aar_lib/          telemetry import, alignment, sectors, braking, coaching, reports, app, updater
aar_lib/templates report and app HTML
tests/            offline pytest suite with small synthetic fixtures
tools/            release and signing scripts
docs/             metric definitions and design notes
```

Built with Python, pandas, NumPy, SciPy, Jinja2, SQLite, Chart.js and pyirsdk.

## Acknowledgements

- [Garage 61](https://garage61.net) for the reference lap data and API
- [pyirsdk](https://github.com/kutu/pyirsdk) for reading iRacing telemetry
- [IBM Plex](https://github.com/IBM/plex) (SIL Open Font License) and [Chart.js](https://www.chartjs.org) (MIT), bundled in `aar_lib/assets/`

Not affiliated with or endorsed by iRacing.com Motorsport Simulations or Garage 61.

## License

GPL-3.0. See [LICENSE](LICENSE). The bundled IBM Plex fonts and Chart.js keep their own licenses, listed above.
