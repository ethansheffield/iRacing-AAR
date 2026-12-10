"""Render the static HTML report. One template, sections appear when their data is passed."""
from __future__ import annotations

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

_TEMPLATES = Path(__file__).parent / "templates"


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


def render(out_path: str | Path, *, title: str, subtitle: str = "", compare: dict | None = None,
           session: dict | None = None, trend: dict | None = None, coach: dict | None = None,
           accent: list[str] | None = None) -> Path:
    """Write the report. Each section dict is produced by its module; None skips the section."""
    html = _env().get_template("report.html.j2").render(
        title=title, subtitle=subtitle, compare=compare, session=session, trend=trend, coach=coach,
        accent=accent or [],
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out
