"""Release check against GitHub for the auto updater.

Library module: every value (repo, current version, cache path, http client, clock) is an argument.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

CHECK_INTERVAL_S = 24 * 3600
TIMEOUT_S = 60
API = "https://api.github.com/repos/{repo}"
MARKER = "[required]"
QUIET_ERRORS = (None, "no public release found")
_TAG = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?$")
STATE_KEYS = ("current", "latest", "newer", "required", "notes", "zipball_url", "html_url",
              "checked_at", "error", "retry_at")


class UpdateError(Exception):
    pass


def parse_version(tag: str) -> tuple[int, int, int] | None:
    m = _TAG.match((tag or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def _split_notes(body: str | None) -> tuple[str, bool]:
    lines = (body or "").replace("\r\n", "\n").split("\n")
    for i, line in enumerate(lines):
        if line.strip():
            if line.strip() == MARKER:
                return "\n".join(lines[i + 1:]).strip(), True
            break
    return "\n".join(lines).strip(), False


def release_info(rel: dict) -> dict | None:
    if not isinstance(rel, dict):
        return None
    tag = rel.get("tag_name") or ""
    v = parse_version(tag)
    if v is None:
        return None
    notes, required = _split_notes(rel.get("body"))
    return {"version": "%d.%d.%d" % v, "tag": tag, "notes": notes, "required": required,
            "zipball_url": rel.get("zipball_url"), "html_url": rel.get("html_url")}


def _read_cache(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _state_of(cache: dict) -> dict:
    return {k: cache.get(k) for k in STATE_KEYS}


def _retry_at(headers, now: float) -> float | None:
    ra = _num(headers.get("Retry-After"))
    if ra is not None:
        return now + ra
    return _num(headers.get("X-RateLimit-Reset"))


def _empty(current: str, now: float) -> dict:
    return {"current": current, "latest": None, "newer": False, "required": False, "notes": "",
            "zipball_url": None, "html_url": None, "checked_at": now, "error": None, "retry_at": None}


def _get(http, url: str, current: str):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"iracing-aar/{current}"}
    return http.get(url, timeout=TIMEOUT_S, headers=headers, stream=False)


def check(repo: str, current: str, cache_path: Path, http, now: float, force: bool = False) -> dict:
    cache = _read_cache(cache_path)
    retry = _num(cache.get("retry_at"))
    if retry is not None and retry > now:
        return _state_of(cache)
    checked = _num(cache.get("checked_at"))
    if (not force and checked is not None and cache.get("current") == current
            and 0 <= now - checked < CHECK_INTERVAL_S and cache.get("error") in QUIET_ERRORS):
        return _state_of(cache)

    state = _empty(current, now)
    try:
        resp = _get(http, API.format(repo=repo) + "/releases/latest", current)
        status = resp.status_code
        if status == 404:
            state["error"] = "no public release found"
        elif status in (403, 429):
            state["error"] = "rate limited by GitHub"
            state["retry_at"] = _retry_at(resp.headers, now)
        elif status != 200:
            state["error"] = f"GitHub returned HTTP {status}"
        else:
            _fill(state, repo, current, resp.json(), http)
    except Exception as e:  # network, bad JSON: never crash the app
        state["error"] = f"could not check for updates ({type(e).__name__})"

    merged = dict(cache)
    merged.update(state)
    _write_cache(cache_path, merged)
    return state


def _fill(state: dict, repo: str, current: str, body, http) -> None:
    latest = release_info(body)
    cur = parse_version(current)
    if latest is None:
        return
    state["latest"] = latest["version"]
    state["notes"] = latest["notes"]
    state["zipball_url"] = latest["zipball_url"]
    state["html_url"] = latest["html_url"]
    lv = parse_version(latest["version"])
    if cur is None or lv <= cur:
        return
    state["newer"] = True
    state["required"] = latest["required"]
    if state["required"]:
        return
    resp = _get(http, API.format(repo=repo) + "/releases?per_page=20", current)
    if resp.status_code != 200:
        return
    for rel in resp.json() or []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        info = release_info(rel)
        if info is None:
            continue
        v = parse_version(info["version"])
        if info["required"] and cur < v <= lv:
            state["required"] = True
            break
