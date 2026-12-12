"""Update helper: swaps in a staged release while the app is closed, with rollback.

Runs as a standalone script from <app>/.update/helper.py (a copy of this file, so it is never replaced
under itself):

    python helper.py --app <app folder> --data <Documents/iRacing AAR> --pid <app pid> --from X --to Y

Standard library only and no aar_lib imports, so it keeps working while aar_lib is being swapped.
Steps: wait for the app and watch.lock, back up the database, move the old app files into
.update/backup, copy the staged files in, run pip when requirements.txt changed, smoke test
`aar.py version`, then reopen the app. Any failure after the swap started puts the old files back.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

PRESERVE = {".venv", ".update", ".git", "data", "reports", "config.py"}
PID_TIMEOUT_S = 60
LOCK_TIMEOUT_S = 30
POLL_S = 0.5
RUN_TIMEOUT_S = 1800
KEEP_DB_BACKUPS = 3
RETRY_ATTEMPTS = 5
RETRY_DELAY_S = 0.25
ROLLBACK_FAILED = "ROLLBACK FAILED"
ATTEMPT_MARKER_GLOB = "attempted-*"
_VERSION_LINE = re.compile(r'^VERSION\s*=\s*["\']([^"\']+)["\']', re.M)


class SwapAborted(Exception):
    """Moving the old files aside failed. undo_failed False: undone, app folder unchanged.
    undo_failed True: some old files are still in the backup folder and must not be touched."""

    def __init__(self, msg: str, undo_failed: bool = False):
        super().__init__(msg)
        self.undo_failed = undo_failed


class RestoreIncomplete(Exception):
    """restore() moved back what it could; the listed items are still in the backup folder."""


# ---------------------------------------------------------------- file helpers

def _on_rm_error(func, path, *_):
    """Windows: clear the read only bit (git objects, pip files) and retry once."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove(path: Path) -> None:
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_on_rm_error)
        else:
            shutil.rmtree(path, onerror=_on_rm_error)
    elif path.exists() or path.is_symlink():
        try:
            path.unlink()
        except PermissionError:
            os.chmod(path, stat.S_IWRITE)
            path.unlink()


def _move(src: Path, dst: Path) -> None:
    """Atomic rename on the same volume: all or nothing, never a copy and delete fallback."""
    os.replace(str(src), str(dst))


def _retry(fn, *args) -> None:
    """Run fn(*args), retrying about 1 s in total (antivirus or OneDrive briefly holding a file)."""
    for attempt in range(RETRY_ATTEMPTS):
        try:
            fn(*args)
            return
        except Exception:
            if attempt == RETRY_ATTEMPTS - 1:
                raise
            time.sleep(RETRY_DELAY_S)


def _copy_item(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)


def _app_items(app_dir: Path) -> list[Path]:
    return sorted(p for p in Path(app_dir).iterdir() if p.name not in PRESERVE)


# ---------------------------------------------------------------- database backup

def _version_key(name: str) -> tuple[int, ...]:
    m = re.match(r"aar-before-(\d+)\.(\d+)\.(\d+)\.db$", name)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def backup_db(db_path: Path, backups_dir: Path, version: str, keep: int = KEEP_DB_BACKUPS) -> Path | None:
    """Copy aar.db to backups_dir/aar-before-<version>.db with SQLite's backup API; keep the newest `keep`.

    Returns None when there is no database yet. Raises on any failure.
    """
    db_path, backups_dir = Path(db_path), Path(backups_dir)
    if not db_path.exists():
        return None
    backups_dir.mkdir(parents=True, exist_ok=True)
    dest = backups_dir / f"aar-before-{version}.db"
    tmp = dest.with_name(dest.name + ".tmp")
    _remove(tmp)
    try:
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.replace(tmp, dest)
    except BaseException:
        try:
            _remove(tmp)
        except OSError:
            pass
        raise
    others = [p for p in backups_dir.glob("aar-before-*.db") if p.name != dest.name]
    others.sort(key=lambda p: (p.stat().st_mtime_ns, _version_key(p.name)), reverse=True)
    for old in others[max(keep - 1, 0):]:
        _remove(old)
    return dest


# ---------------------------------------------------------------- swap and restore

def swap(app_dir: Path, staged_dir: Path, backup_dir: Path) -> None:
    """Move every top level app item (except PRESERVE) into backup_dir, then copy staged_dir in.

    If moving the old files aside fails, the items already moved are put back and SwapAborted is
    raised (the app folder is unchanged). If putting them back fails too, SwapAborted has
    undo_failed=True and the backup folder holds old files: never call restore() then.
    A failure while copying raises as is; call restore().
    """
    app_dir, staged_dir, backup_dir = Path(app_dir), Path(staged_dir), Path(backup_dir)
    try:
        if backup_dir.exists():
            _remove(backup_dir)
        backup_dir.mkdir(parents=True)
    except Exception as e:
        raise SwapAborted(f"could not clear the old backup {type(e).__name__}: {e}") from e
    moved: list[Path] = []
    try:
        for item in _app_items(app_dir):
            _move(item, backup_dir / item.name)
            moved.append(item)
    except Exception as e:
        stuck = []
        for item in reversed(moved):
            try:
                _retry(_move, backup_dir / item.name, item)
            except Exception:
                stuck.append(item.name)
        if stuck:
            raise SwapAborted(f"could not move the old files aside ({type(e).__name__}: {e}) and could not "
                              f"put back {', '.join(sorted(stuck))}; the old files are in {backup_dir}",
                              undo_failed=True) from e
        raise SwapAborted(f"could not move the old files aside ({type(e).__name__}: {e})") from e
    for item in sorted(staged_dir.iterdir()):
        _copy_item(item, app_dir / item.name)


def restore(app_dir: Path, backup_dir: Path) -> None:
    """Delete the new version's top level items (except PRESERVE) and move the backup back.

    Best effort: every step is retried for about 1 s, failures are skipped and collected, and every
    backup item that can go back does. Raises RestoreIncomplete listing what is left in backup_dir.
    """
    app_dir, backup_dir = Path(app_dir), Path(backup_dir)
    if not backup_dir.is_dir():
        raise FileNotFoundError(f"no app backup at {backup_dir}, nothing restored")
    errors: list[str] = []
    for item in _app_items(app_dir):
        try:
            _retry(_remove, item)
        except Exception as e:
            errors.append(f"could not delete new {item.name} ({type(e).__name__}: {e})")
    for item in sorted(backup_dir.iterdir()):
        dst = app_dir / item.name
        if dst.exists() or dst.is_symlink():
            errors.append(f"{item.name} not put back (new copy still in the way)")
            continue
        try:
            _retry(_move, item, dst)
        except Exception as e:
            errors.append(f"could not put back {item.name} ({type(e).__name__}: {e})")
    if errors:
        raise RestoreIncomplete("; ".join(errors))


def installed_version(app_dir: Path) -> str | None:
    """VERSION in <app>/aar_lib/version.py, or None when missing or unreadable."""
    try:
        text = (Path(app_dir) / "aar_lib" / "version.py").read_text(encoding="utf-8")
    except OSError:
        return None
    m = _VERSION_LINE.search(text)
    return m.group(1).strip() if m else None


def previous_rollback_failed(data_dir: Path, backup_dir: Path, app_dir: Path | None = None,
                             log=lambda msg: None) -> bool:
    """True when update.json says the last rollback failed and backup_dir still holds files.

    Self heal: False (logged) when the old version is back in place by hand, meaning
    <app>/aar_lib/version.py holds last_result["from"] and every item in backup_dir also exists in the
    app folder. The stale backup is then cleared by the next swap.
    """
    try:
        last = json.loads((Path(data_dir) / "update.json").read_text(encoding="utf-8")).get("last_result")
        error = last.get("error") if isinstance(last, dict) else None
    except (OSError, ValueError, AttributeError):
        return False
    if not (isinstance(error, str) and ROLLBACK_FAILED in error):
        return False
    try:
        leftovers = list(Path(backup_dir).iterdir())
    except OSError:
        return False
    if not leftovers:
        return False
    old = last.get("from")
    if app_dir is not None and isinstance(old, str) and old and installed_version(app_dir) == old:
        if all((Path(app_dir) / item.name).exists() for item in leftovers):
            log(f"earlier {ROLLBACK_FAILED}: the old version {old} is back in place, "
                f"clearing the stale backup in {backup_dir}")
            return False
    return True


def requirements_changed(app_dir: Path, backup_dir: Path) -> bool:
    """True when <app>/requirements.txt (new) differs from the backup's copy (old), or the old one is missing."""
    old = Path(backup_dir) / "requirements.txt"
    new = Path(app_dir) / "requirements.txt"
    try:
        return old.read_bytes() != new.read_bytes()
    except OSError:
        return True


# ---------------------------------------------------------------- processes

def venv_python(app_dir: Path, windowed: bool = False) -> str:
    """The app's venv interpreter (pythonw.exe when windowed on Windows), else sys.executable."""
    venv = Path(app_dir) / ".venv"
    if os.name == "nt":
        exe = venv / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
    else:
        exe = venv / "bin" / "python"
    return str(exe) if exe.is_file() else sys.executable


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        synchronize, wait_timeout, access_denied = 0x00100000, 0x00000102, 5
        handle = k32.OpenProcess(synchronize, False, pid)
        if not handle:
            return ctypes.get_last_error() == access_denied
        try:
            return k32.WaitForSingleObject(handle, 0) == wait_timeout
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def lock_pid(lock_path: Path) -> int:
    """The pid written in watch.lock (as watch._lock writes it). 0 when missing, empty or unreadable."""
    try:
        return int(Path(lock_path).read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError, UnicodeDecodeError):
        return 0


def lock_held(lock_path: Path, alive=_pid_alive) -> bool:
    """True while watch.lock exists and the pid inside it is alive. A lock left by a crash or a Windows
    shutdown (dead, empty or unreadable pid) counts as gone."""
    if not Path(lock_path).exists():
        return False
    pid = lock_pid(lock_path)
    return bool(pid) and alive(pid)


def wait_for_exit(pid: int, lock_path: Path, pid_timeout: float = PID_TIMEOUT_S,
                  lock_timeout: float = LOCK_TIMEOUT_S, interval: float = POLL_S,
                  alive=_pid_alive, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Wait for the app process to exit, then for watch.lock to go away (or go stale). False on timeout."""
    start = clock()
    while alive(pid):
        if clock() - start >= pid_timeout:
            return False
        sleep(interval)
    start = clock()
    while lock_held(lock_path, alive):
        if clock() - start >= lock_timeout:
            return False
        sleep(interval)
    return True


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def make_runner(app_dir: Path, log):
    """run(args) -> (returncode, stdout), executed in app_dir without a console window."""
    def run(args: list[str]) -> tuple[int, str]:
        p = subprocess.run(list(args), cwd=str(app_dir), capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=RUN_TIMEOUT_S, creationflags=_no_window())
        if p.returncode != 0 and p.stderr:
            for line in p.stderr.strip().splitlines()[-15:]:
                log(f"  stderr: {line}")
        return p.returncode, p.stdout or ""
    return run


def launch_app(app_dir: Path) -> None:
    """Start `pythonw aar.py ui` in app_dir, detached from the helper."""
    args = [venv_python(app_dir, windowed=True), "aar.py", "ui"]
    kw = dict(cwd=str(app_dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == "nt":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen(args, **kw)


# ---------------------------------------------------------------- apply

def apply_detail(app_dir: Path, data_dir: Path, version_from: str, version_to: str,
                 run, wait_exit, log) -> tuple[bool, str | None]:
    """Run the update. Returns (ok, error). Never raises."""
    app_dir, data_dir = Path(app_dir), Path(data_dir)
    staged = app_dir / ".update" / "staged"
    backup = app_dir / ".update" / "backup"
    download = app_dir / ".update" / "download.zip"

    def fail(msg: str) -> tuple[bool, str]:
        log(f"FAILED: {msg}")
        return False, msg

    log(f"update {version_from} -> {version_to}: waiting for the app to close")
    try:
        if not wait_exit():
            return fail("the app did not close in time; nothing changed")
    except Exception as e:
        return fail(f"waiting for the app failed ({type(e).__name__}: {e}); nothing changed")

    if previous_rollback_failed(data_dir, backup, app_dir, log):
        return fail(f"{ROLLBACK_FAILED} on an earlier update: the old files are still in {backup}. "
                    f"Put them back in the app folder by hand and delete that folder, then update again; "
                    f"nothing changed")

    if not (staged / "aar.py").is_file():
        return fail(f"no staged update at {staged}; nothing changed")

    try:
        db_copy = backup_db(data_dir / "aar.db", data_dir / "backups", version_to)
    except Exception as e:
        return fail(f"database backup failed ({type(e).__name__}: {e}); nothing changed")
    log(f"database backup: {db_copy}" if db_copy else "no database yet, database backup skipped")

    started = False
    pip_ran = False
    try:
        log(f"moving the old version to {backup} and copying the new files in")
        started = True
        try:
            swap(app_dir, staged, backup)
        except SwapAborted as e:
            if e.undo_failed:
                return fail(f"{ROLLBACK_FAILED}: {e}")
            started = False
            raise
        py = venv_python(app_dir)
        if requirements_changed(app_dir, backup):
            log("requirements.txt changed: running pip install")
            pip_ran = True              # even a failed pip may have changed packages
            rc, _ = run([py, "-m", "pip", "install", "-r", "requirements.txt", "--quiet"])
            if rc != 0:
                raise RuntimeError(f"pip install exited with {rc}")
        else:
            log("requirements.txt unchanged: pip skipped")
        log("smoke test: aar.py version")
        rc, out = run([py, "aar.py", "version"])
        got = (out or "").strip()
        if rc != 0 or got != version_to:
            raise RuntimeError(f"smoke test failed (exit {rc}, printed {got[:80]!r}, expected {version_to!r})")
    except Exception as e:
        msg = f"{type(e).__name__}: {e}" if not isinstance(e, RuntimeError) else str(e)
        if not started:
            return fail(f"{msg}; nothing changed")
        log(f"error: {msg}; rolling back")
        try:
            restore(app_dir, backup)
            log(f"rolled back to {version_from}")
        except Exception as re_err:
            return fail(f"{msg}; {ROLLBACK_FAILED} ({type(re_err).__name__}: {re_err}), "
                        f"the old files are in {backup}")
        return fail(f"{msg}; still on {version_from}" + (_reinstall_old_packages(run, py, log) if pip_ran else ""))

    for leftover in (staged, app_dir / ".update" / "staged.required", download, *sorted((app_dir / ".update").glob(ATTEMPT_MARKER_GLOB))):
        try:
            _remove(leftover)
        except OSError as e:
            log(f"could not delete {leftover} ({type(e).__name__}: {e})")
    log(f"updated to {version_to}")
    return True, None


def _reinstall_old_packages(run, py: str, log) -> str:
    """After a rollback, put back the packages the restored requirements.txt asks for (#31).
    Returns "" on success, else a note for the error message. Never raises."""
    log("reinstalling the old packages from the restored requirements.txt")
    try:
        rc, _ = run([py, "-m", "pip", "install", "-r", "requirements.txt", "--quiet"])
    except Exception as e:
        rc = f"{type(e).__name__}: {e}"
    if rc == 0:
        log("old packages reinstalled")
        return ""
    log(f"could not reinstall the old packages ({rc})")
    return f"; the old packages could not be reinstalled (pip exit {rc}), run install.bat again"


def apply(app_dir: Path, data_dir: Path, version_from: str, version_to: str, run, wait_exit, log) -> bool:
    """run(args) -> (returncode, stdout); wait_exit() -> bool; log(message). True on success."""
    return apply_detail(app_dir, data_dir, version_from, version_to, run, wait_exit, log)[0]


# ---------------------------------------------------------------- main

def _make_logger(data_dir: Path):
    path = Path(data_dir) / "update.log"

    def log(msg: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except OSError:
            pass
    return log


def write_result(state_path: Path, result: dict) -> None:
    """Merge {"last_result": result} into update.json (corrupt file treated as {}), atomically."""
    state_path = Path(state_path)
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["last_result"] = result
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_name(state_path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, state_path)


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="helper.py", description="Apply a staged iRacing AAR update.")
    p.add_argument("--app", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--pid", required=True, type=int)
    p.add_argument("--from", dest="version_from", required=True)
    p.add_argument("--to", dest="version_to", required=True)
    return p.parse_args(argv)


def main(argv: list[str], run=None, wait_exit=None, launch=launch_app) -> int:
    """Apply the update, record last_result in update.json, reopen the app. 0 on success."""
    try:
        a = _parse(argv)
    except SystemExit as e:
        # Bad arguments: still reopen the app. This file runs as <app>/.update/helper.py.
        code = e.code if isinstance(e.code, int) else 2
        app_guess = Path(__file__).resolve().parents[1]
        print(f"update helper: bad arguments {argv!r} (exit {code}); reopening the app in {app_guess}",
              file=sys.stderr)
        try:
            launch(app_guess)
        except Exception as le:
            print(f"update helper: could not start the app ({type(le).__name__}: {le})", file=sys.stderr)
        return code or 2
    app_dir, data_dir = Path(a.app), Path(a.data)
    log = _make_logger(data_dir)
    if run is None:
        run = make_runner(app_dir, log)
    if wait_exit is None:
        def wait_exit() -> bool:
            return wait_for_exit(a.pid, data_dir / "watch.lock")
    try:
        ok, error = apply_detail(app_dir, data_dir, a.version_from, a.version_to, run, wait_exit, log)
    except Exception as e:  # apply_detail does not raise; belt and braces
        ok, error = False, f"{type(e).__name__}: {e}"
        log(f"FAILED: {error}")
    try:
        write_result(data_dir / "update.json", {"ok": ok, "from": a.version_from, "to": a.version_to,
                                                "error": error, "at": time.time()})
    except Exception as e:
        log(f"could not write update.json ({type(e).__name__}: {e})")
    try:
        log("starting the app")
        launch(app_dir)
    except Exception as e:
        log(f"could not start the app ({type(e).__name__}: {e})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
