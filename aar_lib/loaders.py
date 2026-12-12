"""Read and classify Garage 61 CSV exports."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

_PREFIXES = {"Garage 61 - ": "garage61", "iRacing - ": "ibt"}
_LAP_TIME_RE = re.compile(r"^(\d{1,2})\.(\d{2})\.(\d{3})$")
_EXPORT_RE = re.compile(r"^(?P<type>.+?) - Export - (?P<ts>\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})(?: - (?P<tag>[0-9a-f]+))?$")


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def lap_time_from_label(label: str) -> float | None:
    m = _LAP_TIME_RE.match(label.strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2)) + int(m.group(3)) / 1000


def parse_g61_filename(path: str | Path) -> dict:
    """Classify a Garage 61 export by its filename.

    Lap: 'Garage 61 - <Driver> - <Car> - <Track> - <MM.SS.mmm> - <LapId>.csv'
    Session export: 'Garage 61 - <SessionType> - Export - <YYYY-MM-DD-HH-MM-SS>.csv'
    Returns {'kind': 'lap' | 'session_export' | 'unknown', ...}.
    Upload tools sometimes prefix the name with '<id>-' and swap spaces for underscores; both are handled.
    """
    p = Path(path)
    stem = p.name
    for ext in (".csv.gz", ".csv"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    name = unicodedata.normalize("NFC", stem)
    name = re.sub(r"^[0-9a-f]{8}-", "", name)  # upload id prefix
    if "_-_" in name:
        name = name.replace("_-_", " - ").replace("_", " ")
    prefix = next((pre for pre in _PREFIXES if name.startswith(pre)), None)
    if not prefix:
        return {"kind": "unknown", "path": str(p)}
    source = _PREFIXES[prefix]
    body = name[len(prefix):]

    m = _EXPORT_RE.match(body)
    if m:
        return {
            "kind": "session_export",
            "path": str(p),
            "source": source,
            "tag": m.group("tag"),
            "session_type": m.group("type"),
            "exported_at": datetime.strptime(m.group("ts"), "%Y-%m-%d-%H-%M-%S"),
        }

    parts = body.split(" - ")
    if len(parts) >= 5:
        lap_id = parts[-1]
        lap_time = lap_time_from_label(parts[-2])
        if lap_time is not None:
            driver, car = parts[0], parts[1]
            track = " - ".join(parts[2:-2])
            return {
                "kind": "lap",
                "path": str(p),
                "source": source,
                "driver": driver,
                "car": car,
                "track": track,
                "lap_time_s": lap_time,
                "lap_id": lap_id,
                "combo": f"{slug(car)}__{slug(track)}",
            }
    return {"kind": "unknown", "path": str(p)}


def is_own_lap(meta: dict, my_driver_name: str) -> bool:
    if meta.get("source") == "ibt":
        return True                      # .ibt files only ever contain your own driving
    return slug(meta.get("driver", "")) == slug(my_driver_name)


def load_lap(path: str | Path, lap_time_s: float) -> pd.DataFrame:
    """Load a lap telemetry CSV. Drops the wrapped tail rows and adds t (s) and kph."""
    d = pd.read_csv(path)
    if "LapDistPct" not in d or "Speed" not in d:
        raise ValueError(f"{path} is not a Garage 61 lap telemetry CSV")
    d = drop_wrap(d)
    st = pd.to_numeric(d["SessionTime"], errors="coerce").to_numpy(float) if "SessionTime" in d else None
    if st is not None and len(st) and np.isfinite(st).all() and np.all(np.diff(st) > 0):
        d["t"] = st - st[0]                          # .ibt laps: the real sample clock
    else:
        d["t"] = np.arange(len(d)) * lap_time_s / len(d)     # Garage 61 laps: rows at a uniform rate
    d["kph"] = d["Speed"] * 3.6
    return d


def drop_wrap(d: pd.DataFrame) -> pd.DataFrame:
    """The last row(s) of a G61 lap CSV belong to the next lap (LapDistPct resets near 0)."""
    end = int(d["LapDistPct"].values.argmax())
    return d.iloc[: end + 1].reset_index(drop=True).copy()
