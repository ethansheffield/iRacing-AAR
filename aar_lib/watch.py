"""Background watcher: notices when you leave an iRacing session, pulls the new laps from Garage 61,
builds the report and opens it.

How it decides you left a session (Windows, iRacing running):
  - reads iRacing's live telemetry through pyirsdk once a second
  - 'driving' = IsOnTrack is true
  - when you stop driving (back to the garage, menus, or iRacing closed) for LEAVE_GRACE_S, it waits
    sync_delay_s for the Garage 61 agent to upload, then syncs. If nothing new shows up it retries every
    minute for retry_minutes.
Without pyirsdk (or on a Mac) it just syncs every poll_minutes.
Any CSV you drop into the inbox by hand is processed within about 30 seconds either way.
"""
from __future__ import annotations

import os
import sys
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path

LEAVE_GRACE_S = 20


@dataclass
class WatchCfg:
    sync_delay_s: int = 90
    retry_minutes: int = 10
    poll_minutes: int = 15
    auto_open: bool = True
    lock_file: str = "data/watch.lock"
    stop_file: str = "data/watch.stop"
    g61_sync: bool = True       # Garage 61 sync is on; only then is the Garage 61 agent worth mentioning


class IRacingState:
    """Thin wrapper so the watcher works with or without pyirsdk."""

    def __init__(self, log):
        self.log = log
        self.ir = None
        try:
            import irsdk  # pyirsdk
            self.ir = irsdk.IRSDK()
        except Exception as e:  # not installed, or not Windows
            log(f"Live iRacing detection off ({type(e).__name__}). Falling back to timed syncs.")

    @property
    def available(self) -> bool:
        return self.ir is not None

    def driving(self) -> bool:
        if not self.ir:
            return False
        try:
            if not (self.ir.is_initialized and self.ir.is_connected):
                self.ir.shutdown()
                if not self.ir.startup():
                    return False
            return bool(self.ir["IsOnTrack"])
        except Exception:
            return False


def _lock(path: Path) -> bool:
    """Single instance. A stale lock (older process gone) is taken over."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            pid = int(path.read_text().strip() or 0)
        except ValueError:
            pid = 0
        if pid and _alive(pid) and pid != os.getpid():
            return False
    path.write_text(str(os.getpid()))
    return True


def _alive(pid: int) -> bool:
    if sys.platform.startswith("win"):
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259  # STILL_ACTIVE
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def run_watch(wcfg: WatchCfg, do_sync, do_run, inbox_dir: str, log=print, sleep=time.sleep, clock=time.time,
              max_loops: int | None = None, stop_event=None, sync_now=None, on_state=None) -> None:
    """do_sync() -> int (files pulled). do_run() -> list[Path] (reports written).

    stop_event / sync_now: threading.Event-like objects (used by the status window).
    on_state(state: str, info: dict): called when the state changes. States: idle, driving, waiting, syncing,
    ready, error, stopped.
    """
    lock, stop = Path(wcfg.lock_file), Path(wcfg.stop_file)
    state = {"name": None}

    def set_state(name, **info):
        if on_state and (name != state["name"] or info):
            on_state(name, info)
        state["name"] = name

    if not _lock(lock):
        log("Already running. Close the other one first (python aar.py stop).")
        set_state("error", message="Another copy is already running")
        return
    stop.unlink(missing_ok=True)
    ir = IRacingState(log)
    log("Watching. Leave a session and the report opens on its own.")
    set_state("idle", detection=ir.available)

    was_driving = False
    left_at = None              # when you stopped driving
    pending_since = None        # when a post-session sync window started
    next_try = None
    # Timed syncs only when we cannot see iRacing. With detection on, the API is only called after a session.
    next_poll = clock() if not ir.available else float("inf")
    next_inbox = clock()
    loops = 0

    def sync_and_process(reason: str) -> int:
        set_state("syncing", reason=reason)
        got = _safe(do_sync, log)
        reports = _process(do_run, wcfg, log)
        if reports:
            set_state("ready", report=str(reports[0]))
        else:
            set_state("idle", detection=ir.available)
        return got

    try:
        while not stop.exists() and not (stop_event and stop_event.is_set()):
            loops += 1
            if max_loops and loops > max_loops:
                break
            now = clock()

            if ir.available:
                d = ir.driving()
                if d:
                    if not was_driving:
                        log("On track.")
                    if state["name"] != "driving":
                        set_state("driving")
                    was_driving, left_at = True, None
                    pending_since = next_try = None     # back on track: drop any post-session sync window
                elif was_driving:
                    left_at = left_at or now
                    if now - left_at >= LEAVE_GRACE_S:
                        was_driving = False
                        pending_since, next_try = now, now + wcfg.sync_delay_s
                        log(f"Left the session. Syncing in {wcfg.sync_delay_s}s (Garage 61 upload time).")
                        set_state("waiting", sync_at=next_try)

            if sync_now and sync_now.is_set():
                sync_now.clear()
                sync_and_process("manual")
                pending_since = next_try = None

            if pending_since and not was_driving and now >= next_try:
                set_state("syncing", reason="session")
                got = _safe(do_sync, log)
                if got:
                    reports = _process(do_run, wcfg, log)
                    set_state("ready", report=str(reports[0])) if reports else set_state("idle", detection=ir.available)
                    pending_since = next_try = None
                elif now - pending_since >= wcfg.sync_delay_s + wcfg.retry_minutes * 60:
                    if wcfg.g61_sync:
                        msg = "No new laps on Garage 61. Is the Garage 61 agent running?"
                    else:
                        msg = "No new laps found after the session. Is iRacing saving telemetry (.ibt files)?"
                    log(msg)
                    set_state("error", message=msg)
                    pending_since = next_try = None
                else:
                    next_try = now + 60
                    set_state("waiting", sync_at=next_try, retry=True)

            if now >= next_poll and not pending_since and not was_driving:
                sync_and_process("timed")
                next_poll = now + wcfg.poll_minutes * 60 if not ir.available else float("inf")

            if now >= next_inbox and not was_driving and not pending_since:
                if any(Path(inbox_dir).glob("*.csv")) or any(Path(inbox_dir).glob("*.csv.gz")):
                    reports = _process(do_run, wcfg, log)
                    if reports:
                        set_state("ready", report=str(reports[0]))
                next_inbox = now + 30

            sleep(1)
    finally:
        lock.unlink(missing_ok=True)
        stop.unlink(missing_ok=True)
        log("Watcher stopped.")
        set_state("stopped")


def _safe(fn, log):
    try:
        return fn()
    except Exception as e:
        log(f"Sync failed: {e}")
        return 0


def _process(do_run, wcfg: WatchCfg, log) -> list:
    """Runs the pipeline, opens the newest report. Returns report paths, newest first."""
    try:
        reports = do_run() or []
    except Exception as e:
        log(f"Report failed: {e}")
        return []
    reports = sorted(reports, key=lambda p: Path(p).stat().st_mtime, reverse=True)
    if reports and wcfg.auto_open:
        webbrowser.open(Path(reports[0]).resolve().as_uri())
        log(f"Opened {Path(reports[0]).name}")
    return reports
