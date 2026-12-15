# Development notes

Working notes for building iracing-aar: build status, stack, layout and the command line. The user facing overview is the main README.md. Releases: docs/releasing.md.

## Status

| Phase | Worker file | Status |
|---|---|---|
| 1. Lap vs reference report | `workers/W1-lap-compare-report.md` | Done |
| 2. Session stats from export | `workers/W2-session-stats.md` | Done |
| 3. SQLite history and trends | `workers/W3-history-sqlite.md` | Done |
| 4. Coaching layer (rules + Ollama) | `workers/W4-coaching-layer.md` | Done |
| 6. How-to drills, corner zooms, track map, instability | (done inline, see docs/metrics.md) | Done |
| 5. Garage 61 API sync | `workers/W5-g61-api-sync.md` | Done (events based, plus background watcher) |
| 7. Missing reference prompt | `docs/superpowers/plans/2026-12-10-missing-reference-prompt.md` | Done (needs your pytest run and visual check) |
| 8. UX audit fixes (items 1 to 19) | `docs/ux-audit-2026-12-10.md` | Done (needs your pytest run and visual check of the charts) |
| 9. Dense telemetry restyle (report and app, branch `ui-update`) | iRacing AAR design direction doc | Done (needs your pytest run and a visual check in the app) |
| 10. Report fixes: PB no longer compared with its own G61 copy, reference upload inside the report, 13px minimum text, chart line order | `tests/test_w13_hidden_copy.py` | Done (needs your pytest run and a visual check in the app) |
| 11. Braking suite, Phase 0: channel probe, session meta, official track length distance base (tasks 2 and 3) | `docs/superpowers/specs/2026-12-11-braking-suite-design.md` | Done (needs your pytest run, doctor run and a visual check of the track map) |
| 12. Braking suite: clean laps and braking zones (task 4) | `tests/test_w14_braking.py` | Done and wired into the report (task 7) |
| 13. Braking suite: braking metrics 1 to 9 per zone (task 5) | `tests/test_w14_braking.py` | Done and wired into the report (task 7) |
| 14. Braking suite: ranking (coach rules compete by seconds), confidence, follow-through (task 6) | `tests/test_w14_tips.py` | Done and wired into the report (task 7) |
| 15. Braking suite: report wiring, coach row tips, Braking panel, report v7, now v8 (task 7) | `tests/test_w15_report_tips.py` | Done (needs your pytest run and a visual check in the app) |
| 16. Braking suite: final review (task 8) and its fixes | `tests/test_w14_tips.py`, `tests/test_w14_braking.py`, `tests/test_w15_report_tips.py` | Review findings fixed (not judged follow-through, rows kept on a partial rebuild, ABS direction, no cross-rig coach overbraking, check sentences, start/finish zones, old coach cards by the 60% rule, report v8). Daytona race review: tolerance never more than half the asked move, one-off straight-line zones hidden, labels by corner map position (report v9); needs your pytest run |
| 17. App audit harness (`Desktop\aar-audit`, separate folder) | `docs/superpowers/plans/2026-12-11-app-audit.md` | Done. First audit run 2026-12-11_1853 (12 sessions): findings in `aar-audit\runs\2026-12-11_1853\findings.md`. No memory leaks; coach code checks pass. Idle check not run yet |
| 18. Accuracy fixes and one meaning of "typical lap" (Ethan chose option A) | `workers/W6-accuracy-and-typical-lap.md` | Done (report v10; needs your pytest run, doctor run, a visual check of two reports and the audit rerun) |
| 19. Corners to sectors, clashing UI elements, bold section titles | `workers/W7-sectors-and-layout.md` | Done (report v11; needs your pytest run, doctor run, a visual check of reports 488 and 449, then the audit rerun) |
| 20. First-lap time investigation | `workers/W8-lap1-investigation.md`, `docs/lap1-investigation.md` | Done. Cause found for all six laps; one-line pit-lane fix in `ibt_import._wrap_time` with `tests/test_w8_wrap_time.py` (pytest 225 passed, doctor 0 fail). Rolling-start lap 1 not changed, proposal in the doc for your decision |
| 20b. Race start lap out of the stats, iRacing-untimed laps not clean, re-import for the W8 pit-lane fix | `workers/W8b-race-start-lap.md` | Done and applied to the real data (2026-12-11). Race start lap flagged and left out of the stats; laps iRacing timed as -1 are not clean; old .ibt files re-read once by the "Update old sessions" button or `python aar.py reimport` (summary v2, never automatic). Opening a report no longer stores a summary (that made the re-import skip session 101). 11 races that were only a start lap are hidden. pytest 255 passed, doctor 0 fail |
| 21. Reference lap picker (keep last used per car and track, dropdown of every reference plus your PB, upload; only the open report rebuilds) | `workers/W9-reference-picker.md` | Done, awaiting your check. `refs` now means "chosen default", new `session_ref` table keeps each report's reference, header dropdown + `GET /api/references` and `POST /api/reference`, upload adds to the list and becomes the default, report v13. pytest 250 passed (10 new), doctor 0 fail. Check Daytona (488) in the app as described in the worker file |
| 22. Visual fixes and redesigns (header, coach hero, track map with badges, time lost and lap chart tabs, friction circle, shared cursor, sessions page) | `workers/W10-visual-fixes.md`, `tests/test_w10_visual_fixes.py` | Done, awaiting your check. Report v14, one loss colour rule (`report.loss_tone`), `MIN_CLEAN_LAPS_FOR_STATS` (default 3), map badges replace label boxes, 12-hour times. pytest 284 passed (24 new), doctor 0 fail. Two deviations: friction circle edge capped at 1.6x your grip limit (kerb spikes drawn on the edge as "N off scale"); map badges sit on the line by design, so audit `visual.label_on_marks` will flag them. Audit F-P1-01 checked: not a real overlap (the harness measures text inside a closed details). Session 101's 50% brake bias was a flat default and is now hidden. Open: lap 12 on 488 is missing from the export, so no "pit out" line; gap per lap tab colours most race laps as big loss (0.30 s cutoff), cutoff can change on request. Next: check 488, 490 and 101 plus the sessions page at 1366x768, 1920x1080 and your wide window, then the audit rerun |
| 23. Home page flash every 30s (background refresh rebuilt the hero card even with no new sessions) | `aar_lib/templates/app.html` | Done. Background refresh now skips the redraw when `/api/sessions` is unchanged; the hero headline is kept while the insight reloads. Needs your pytest run and a check that the page stays still for a few minutes |
| 24. Auto updater (GitHub release check, banner, one click update with database and app backup, rollback, required releases) | `docs/superpowers/plans/2026-12-12-auto-update.md` | Built, awaiting your check. `aar_lib/updater.py`, `aar_lib/update_helper.py`, banner in `app.html`, doctor check `Updates`, settings `UPDATE_CHECK` and `UPDATE_REPO`. Whole branch review fixes done (stale watch.lock no longer blocks an install, second instance skips the launch install, one launch install attempt per version, rollback recovery self heals, required releases not downloaded on dev copies or off Windows, absolute helper paths). pytest 420 passed, 1 skipped. Needs a check on Windows: the update helper's process wait and locked-file handling, and the banner by eye |
| 25. Second launch while the app runs opened a dead window ("127.0.0.1 refused to connect") | `tests/test_w17_second_launch.py` | Done. The running copy writes its address to `app.url` in the data folder; opening the shortcut again shows that copy's window instead of starting a second app. If the running copy is older and wrote no address, a Windows notification says it is already running. pytest 430 passed, 1 skipped (10 new). Needs a check on Windows: open the shortcut twice |
| 26. Issue backlog Batch 1: 33 audit issues in six lanes (tips and coach #3 #10 #13 #16 #17 #18; .ibt import #5 #6 #7 #11 #12 #20 #23 #24; pipeline and DB safety #8 #27 #28 #29 #30; watcher and sync #4 #9 #26; report text and small fixes #14 #15 #19 #21 #22 #34 #35; signed updates #31 #33) plus #37 | `docs/superpowers/plans/2026-12-12-issue-batch-1.md`, `tests/test_w18_*.py` | Done, merged. Each fix has a test that failed first; every lane had its own review and fixes. Report v15. Database backed up to `data/backups` before any schema change. Updates now need a signed release: until you make a key and paste it into `RELEASE_PUBLIC_KEY_HEX` (see Publishing a release) every update is refused and doctor warns. Requirements pinned with ==. Summary version 3: .ibt files are read again so the pit, split session and SessionTime fixes reach old sessions (recent days on their own, older ones with Update old sessions or `aar.py reimport`); deleted .ibt files keep their older summary. Merged to main 2026-12-12. pytest 574 passed, 1 skipped. Checked on Windows 2026-12-12: pytest passes, doctor 12 pass, 3 warn, 0 fail (Updates WARN expected until a release key is set); re-read of old .ibt files in progress |
| 27. One command release (`tools/release.py X.Y.Z`: checks, tests, notes, commit, tag, push, signed draft, publish on y, resumes after a failure) and GitHub Actions tests | `tools/release.py`, `tests/test_release.py`, `.github/workflows/tests.yml` | Built, awaiting your check. New setting `GITHUB_RELEASE_TOKEN` in config.example.py; see Publishing a release for the one time setup. Every git and GitHub call is faked in the tests; the command has not run against GitHub yet. Actions run pytest on Linux (Python 3.13) for every push and pull request, plus Windows for `v*` tags |
| 28. Shift lights logo: app header, status lights (sweep while working, slow green pulse while watching, lone red when it needs you), busy sweeps, toast icon, report title row (report v16), favicon, shortcut icons and named Windows toasts (re-run install.bat) | `tests/test_shift_lights.py` | Done. Not yet checked on Windows: whether the Edge app window gets its own taskbar icon |
| 29. Public README (logo, features, install, privacy); dev notes moved to `docs/development.md`, release steps to `docs/releasing.md`; `workers/` and `docs/superpowers/` untracked | `README.md`, `docs/development.md`, `docs/releasing.md` | Done (pytest 645 passed, doctor offline baseline only) |
| 30. Release blockers: no driver name shipped (#36), Python 3.12 minimum in installer and doctor, local API refuses other sites by Host, Origin and Sec-Fetch-Site (#32), Edit settings file opens Notepad (#25) | `tests/test_release_blockers.py`, `tests/test_local_api_guard.py` | Done (pytest 657 passed, doctor offline baseline only). Needs a check on Windows: the app window and reports still load and post, and Edit settings file opens Notepad. #32 has no per-launch token; Host, Origin and Sec-Fetch-Site cover the audit's probes |
| 31. First-run PB scan (#48 pass 1): on launch the history worker reads the lap times of every .ibt not read yet, newest first, no pause, no exports or reports, into `ibt_scan`; the library PB flags, vs PB and combo bests count them until the full import of that file takes over. Setting `IBT_PB_SCAN`. Home line shows "Finding your PBs n/N". Installer cleanup (#50 part): token hint points to config.py, pip shows progress, install.bat pauses only on failure | `tests/test_pb_scan.py`, `tests/test_release_blockers.py` | Built, not committed. pytest 666 passed, doctor offline baseline only. Needs a check on Windows with your full telemetry folder: scan time, the home line, PBs on the sessions page. Your PB as a report reference still needs the full import (the scan keeps times, not telemetry). Passes 2 and 3 open |
| 32. Faint background photo on every screen (app and reports): `aar_lib/assets/app-bg.jpg` drawn as a lighten overlay at 2.5% (`--photo` at the top of each template's styles) so it shows through every box while text, numbers and chart lines stay untouched; the app's copy hides while a report is open, hidden when printing; copied beside reports like Chart.js for reports opened as files | `aar_lib/templates/app.html`, `aar_lib/templates/report.html.j2` | Done, not committed. pytest 666 passed (ignoring the untracked `test_w19_track_alias.py`, which has no module yet), doctor offline baseline only. Needs a look in the app window on Windows |
| 33. Reference upload failed with 400 "not available for this car and track" when Garage 61 names a layout 'Track (Config)' and iRacing gives no config name (Monza GP, Imola, Laguna Seca, Summit Point, Thompson); lap chart tooltip error 'reading raw' | `aar_lib/track_alias.py`, `tests/test_w19_track_alias.py` | Done, not committed. A Garage 61 lap is filed with your sessions only when no session uses its bracketed name, iRacing gave your sessions there no config name, and its GPS path lies within 25 m of one of your own laps everywhere, both ways (same layout measured 15 m at worst on real data, different layouts of one venue 45 m and up). Checked at upload, and on every pipeline run for laps already stored (moves Julian Biesterfeld's Monza lap on your next run; it becomes the Monza default only if that had none or used your PB). A lap found to be another layout is remembered in `sync_state` and not read again. Own Garage 61 laps already stored under a bracketed name are not moved. Tooltip fix in the report template, no report version bump (old reports keep the harmless console error until rebuilt). pytest 683 passed, 1 skipped (17 new), doctor offline baseline only. Dry run on a copy of your database moved the Monza lap and refused a Navarra Medium lap posing as Navarra Long |

Run order and parallelism: see `workers/README.md`.

## Stack

- Python 3.12+ (numpy 2.5 needs it), pandas, numpy, scipy, jinja2
- SQLite (single file at `data/aar.db`)
- Static HTML report per session, Chart.js from CDN
- Optional: Ollama for the written coaching lines

## Layout

```
aar.py                 entrypoint, ALL user config constants at the top
aar_lib/
  loaders.py           read + classify G61 CSVs (own lap, reference lap, session export)
  align.py             distance alignment, delta trace, track length from GPS
  corners.py           corner detection, per-corner metrics, track corner maps
  session.py           session export parsing, clean-lap filter, theoretical best, consistency
  report.py            HTML rendering (jinja2 template in aar_lib/templates/)
  compare.py           builds the lap vs reference section
  pipeline.py          inbox -> SQLite -> reports
  techniques.py        how-to drills and step targets per flag
  stability.py         countersteer / instability detection
  visuals.py           sector zoom, track map (with per point distance for the shared cursor), friction circle payloads
  db.py                SQLite schema + queries (phase 3)
  coach.py             rule flags + LLM wording (phase 4)
  insights.py          session-only insights and next-session focus (no reference needed)
  g61_api.py           Garage 61 API client (phase 5)
data/                  gitignored: inbox/, samples/, tracks/, aar.db
reports/               gitignored: generated HTML
docs/                  data scope, metric definitions
prototype/             the analysis that proved the approach
```

## Install on Windows

See INSTALL.txt. Short version: unzip, double-click install.bat, then double-click the 'iRacing AAR'
desktop shortcut. It runs in the background and opens the report about 2 minutes after you leave a session.

## Usage

```
pip install -r requirements.txt
python aar.py run                         # process data/inbox/, store in data/aar.db, write reports/<session>.html
python aar.py report <session_id>         # re-render one session from the DB
python aar.py compare --me A.csv --ref B.csv
python aar.py session --export E.csv
python aar.py sync --run                  # pull from the Garage 61 API, then process
python aar.py check-api                   # test the token, save raw API responses to data/api-samples
python aar.py watch                       # background mode
python aar.py stop
python aar.py ui                          # status window, closing it stops the app
python aar.py doctor [--offline]          # health checks
python aar.py version                     # print the app version
python -m pytest -q
```

After a session: export from Garage 61 (session export + your best lap + a reference lap for the
car and track, only needed once per combo) into `data/inbox/`, then `python aar.py run`.
Processed files move to `data/processed/<date>/`. Nothing is deleted.

Corner based views are off since W7 (sectors from the track's own splits are shown instead), so corner names in
`data/tracks/<track>.json` are not shown until a reliable corner data source exists.
Settings live in `config.py` (created from `config.example.py`). `MIN_CLEAN_LAPS_FOR_STATS` (default 3) sets how many
clean laps a session needs before Avg best 5, consistency and the typical lap views appear. Set `OLLAMA_ENABLED = True` to let a local model reword the
coaching lines (numbers are validated against the computed evidence; it falls back to the rule text).
`UPDATE_CHECK` (default True) turns the once a day check for new GitHub releases on or off, and `UPDATE_REPO` (default `ethansheffield/iRacing-AAR`) is the repository it looks at.

## Data privacy

Reference laps belong to other drivers. Never commit CSVs. `data/` and `reports/` are gitignored.
