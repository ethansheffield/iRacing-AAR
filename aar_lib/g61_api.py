"""Garage 61 API client (personal access token). Shapes from https://garage61.net/api/openapi/v1.json.

Endpoints used:
  GET /me                   who the token belongs to
  GET /events?after=...     your recent events (iRacing sessions), newest data first is not guaranteed
  GET /events/{id}          event detail: sessions, runs and every visible lap (full Lap objects)
  GET /laps/{id}            one lap (used for reference laps by id)
  GET /laps/{id}/csv        telemetry CSV, same format as the manual website export
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import requests


class G61Error(RuntimeError):
    pass


class G61:
    def __init__(self, token: str, base_url: str = "https://garage61.net/api/v1", max_requests: int = 60,
                 timeout_s: int = 30, log=print, session: requests.Session | None = None):
        if not token:
            raise G61Error("No Garage 61 token set. Put it in G61_TOKEN at the top of aar.py (the installer does this).")
        self.base = base_url.rstrip("/")
        self.max_requests = max_requests
        self.timeout = timeout_s
        self.used = 0
        self.log = log
        self.http = session or requests.Session()
        self.http.headers.update({"Authorization": f"Bearer {token}", "User-Agent": "iracing-aar/1.0"})

    # ---------- transport ----------

    def _get(self, path: str, params: dict | None = None, raw: bool = False):
        for attempt in range(4):
            if self.used >= self.max_requests:
                raise G61Error(f"Request cap reached ({self.max_requests}). Will continue next sync.")
            self.used += 1
            r = self.http.get(f"{self.base}{path}", params=params, timeout=self.timeout)
            if r.status_code == 429:
                wait = _retry_after(r.headers.get("Retry-After"), attempt)
                self.log(f"Garage 61 rate limit, waiting {wait:.0f}s")
                time.sleep(wait)
                continue
            if r.status_code in (401, 403):
                raise G61Error(f"Garage 61 refused {path}: HTTP {r.status_code} {r.text[:200]}")
            if r.status_code == 404:
                raise G61Error(f"Garage 61 has no {path} (HTTP 404)")
            r.raise_for_status()
            return r.content if raw else r.json()
        raise G61Error(f"Gave up on {path} after repeated rate limiting")

    # ---------- endpoints ----------

    def me(self) -> dict:
        return self._get("/me")

    def events_since(self, after: datetime, limit: int = 100) -> list[dict]:
        out, offset = [], 0
        while True:
            page = self._get("/events", {"after": iso(after), "limit": limit, "offset": offset})
            items = page.get("items", [])
            out.extend(items)
            offset += len(items)
            if not items or offset >= page.get("total", 0):
                return out

    def event(self, event_id: str) -> dict:
        return self._get(f"/events/{event_id}")

    def lap(self, lap_id: str) -> dict:
        return self._get(f"/laps/{lap_id}")

    def lap_csv(self, lap_id: str) -> bytes:
        return self._get(f"/laps/{lap_id}/csv", raw=True)


def _retry_after(value: str | None, attempt: int) -> float:
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        return float(min(60, 5 * 2 ** attempt))


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seconds(value) -> float | None:
    """Lap and sector times: the spec does not state the unit. Values over 1000 are treated as milliseconds."""
    if value is None:
        return None
    v = float(value)
    return v / 1000 if v > 1000 else v


def driver_name_safe(me: dict) -> str:
    return " ".join(x for x in (me.get("firstName"), me.get("lastName")) if x) or me.get("slug", "?")
