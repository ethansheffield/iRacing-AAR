"""Where things live. Data sits outside the app folder so updates and reinstalls never touch it.

  Documents/iRacing            iRacing's own folder (telemetry .ibt files, paints). Read only.
  Documents/iRacing AAR/       everything this app keeps:
      config.py                your settings (token, name, options)
      aar.db                   history database
      inbox/ processed/ failed/  files on their way in
      tracks/                  corner names per track
      reports/                 generated reports
      aar.log                  log
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path


def documents_dir() -> Path:
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes
            from uuid import UUID

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

            u = UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")  # FOLDERID_Documents
            g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:]))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                path = Path(p.value)
                ctypes.windll.ole32.CoTaskMemFree(p)
                return path
        except Exception:
            pass
    return Path.home() / "Documents"


def default_data_dir() -> Path:
    return documents_dir() / "iRacing AAR"


def default_iracing_dir() -> Path:
    return documents_dir() / "iRacing"


def migrate_from_app_folder(app_dir: Path, data_dir: Path, log=print) -> bool:
    """One time: copy history from the old in-app data/ and reports/ folders. Originals are left in place."""
    old_db = app_dir / "data" / "aar.db"
    if not old_db.exists() or (data_dir / "aar.db").exists():
        return False
    data_dir.mkdir(parents=True, exist_ok=True)
    for name in ("aar.db", "aar.log"):
        if (app_dir / "data" / name).exists():
            shutil.copy2(app_dir / "data" / name, data_dir / name)
    for sub in ("tracks", "processed", "failed", "inbox", "api-samples"):
        src = app_dir / "data" / sub
        if src.exists():
            shutil.copytree(src, data_dir / sub, dirs_exist_ok=True)
    if (app_dir / "reports").exists():
        shutil.copytree(app_dir / "reports", data_dir / "reports", dirs_exist_ok=True)
    if (app_dir / "config.py").exists() and not (data_dir / "config.py").exists():
        shutil.copy2(app_dir / "config.py", data_dir / "config.py")
    # stored file paths in the database point at the old folder; repoint them
    import sqlite3
    con = sqlite3.connect(data_dir / "aar.db")
    old, new = str(app_dir / "data"), str(data_dir)
    for table, col in (("laps", "source_file"), ("session_files", "path")):
        try:
            con.execute(f"UPDATE {table} SET {col} = REPLACE({col}, ?, ?)", (old, new))
            con.execute(f"UPDATE {table} SET {col} = REPLACE({col}, ?, ?)", ("data/", new.replace("\\", "/") + "/"))
            con.execute(f"UPDATE {table} SET {col} = REPLACE({col}, ?, ?)", ("data\\", new + "\\"))
        except sqlite3.OperationalError:
            pass
    con.commit()
    con.close()
    log(f"Moved your history to {data_dir}. The old copy in the app folder can be deleted.")
    return True
