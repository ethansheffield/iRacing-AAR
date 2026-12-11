"""Render the static HTML report. One template, sections appear when their data is passed."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

_TEMPLATES = Path(__file__).parent / "templates"
G61_APP_URL = "https://garage61.net/app"

# Bump when the template or the report's content changes. Reports with an older stamp are rebuilt the next
# time they are opened from the app (never all at once).
REPORT_VERSION = 6
_VERSION_RE = re.compile(rb'<meta name="aar-report-version" content="(\d+)"')

# Plain-language help shown behind the (i) icons in the report and the app. Keep in step with docs/metrics.md.
GLOSSARY = {
    "best": "Your fastest clean lap of the session.",
    "theoretical": "Your best sector times added together: the lap you have already driven, in pieces. "
                   "The gap to your best lap is time you have shown you can find.",
    "avg5": "Average of your five fastest clean laps. A better measure of your pace than one lucky lap.",
    "sigma": "Consistency: how much your settled lap times spread (standard deviation, in seconds). "
             "Warm-up laps are left out. Lower is steadier; under 0.2s is good.",
    "settled": "Laps after the warm-up. A run is settled from the first lap within 1% of that run's best.",
    "clean": "Clean: no off track and no incident points. Valid: a full timed lap that is not an out lap, "
             "in lap or far off the pace. Stats use clean laps.",
    "typical": "Typical: the median of your settled laps. Half your laps were faster, half slower.",
    "typical_loss": "Typical minus best: how much a normal lap loses in this sector against your best one. "
                    "The biggest number is where consistency pays most.",
    "best_lap_delta": "How much your single best lap gave away in this sector against your best time there.",
    "spread": "How much this sector's time moves from lap to lap (standard deviation).",
    "pb": "Personal best: the fastest lap you have on this car and track.",
    "vs_pb": "This session's best lap minus your all-time best on this car and track.",
    "ref": "The lap you are compared with corner by corner. Your own PB unless you add a faster Garage 61 lap.",
    "trend_lap": "Fitted change in lap time per lap over settled laps. Negative means you were getting faster.",
    "temp": "Track surface temperature. Hot tracks are slower, so compare sessions at similar temperatures.",
}


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    env.filters["laptime"] = fmt_laptime
    env.filters["signed"] = lambda v, d=2: "" if v is None else (f"+{v:.{d}f}" if v > 0 else f"{v:.{d}f}")
    env.filters["tojson_safe"] = lambda v: Markup(json.dumps(v).replace("</", "<\\/"))
    return env


def fmt_laptime(s: float | None) -> str:
    if s is None:
        return "n/a"
    m, sec = divmod(float(s), 60)
    return f"{int(m)}:{sec:06.3f}"


def local_label(iso: str | None, fmt: str = "%b %d %H:%M") -> str:
    """UTC timestamp from the database as local time on this PC, e.g. 'Dec 10 15:36'."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        out = dt.strftime(fmt)
        return re.sub(r"(?<=[A-Za-z]{3} )0(?=\d)", "", out)          # 'Dec 05' -> 'Dec 5'
    except ValueError:
        return str(iso)[:16].replace("T", " ")


def report_version(path: str | Path) -> int:
    """The version stamp of a written report, 0 when it has none."""
    try:
        with open(path, "rb") as f:
            m = _VERSION_RE.search(f.read(4096))
        return int(m.group(1)) if m else 0
    except OSError:
        return 0


def missing_ref_block(car: str, track: str, inbox_dir: str, g61_url: str = G61_APP_URL,
                      has_own_ref: bool = False) -> dict:
    """Prompt for a Garage 61 reference. has_own_ref: the report already compares against your own PB, so
    the prompt is a small optional note instead of the main message."""
    return {"car": car, "track": track, "g61_url": g61_url, "optional": has_own_ref, "steps": [
        f"In Garage 61, open Laps and filter to {car} at {track}.",
        "Open the fastest lap you trust and download its telemetry CSV.",
        f"Drop the CSV on the iRacing AAR window, or save it into {inbox_dir}. "
        "Every session on this car and track is rebuilt against it.",
    ]}


def render(out_path: str | Path, *, title: str, subtitle: str = "", compare: dict | None = None,
           session: dict | None = None, trend: dict | None = None, coach: dict | None = None,
           accent: list[str] | None = None, missing_ref: dict | None = None, insights: dict | None = None,
           typical: dict | None = None, ref_labels: dict | None = None, session_id: int | None = None,
           best_lap_s: float | None = None) -> Path:
    """Write the report. Each section dict is produced by its module; None skips the section."""
    html = _env().get_template("report.html.j2").render(
        title=title, subtitle=subtitle, compare=compare, session=session, trend=trend, coach=coach,
        accent=accent or [], missing_ref=missing_ref, insights=insights, typical=typical,
        ref_labels=ref_labels or {}, glossary=GLOSSARY, version=REPORT_VERSION, session_id=session_id,
        best_lap_s=best_lap_s,
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out
