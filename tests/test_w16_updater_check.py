import json
from pathlib import Path

from aar_lib.updater import check, parse_version, release_info

FIX = Path(__file__).parent / "fixtures" / "update"


class FakeResp:
    def __init__(self, status, body, headers):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self, latest=None, lst=None, status=200, headers=None, latest_body=None):
        self.calls = []
        self.status = status
        self.headers = headers
        self.latest = latest_body if latest_body is not None else (
            json.loads((FIX / latest).read_text()) if latest else None)
        self.lst = json.loads((FIX / lst).read_text()) if lst else []

    def get(self, url, timeout=None, headers=None, stream=False):
        self.calls.append(url)
        if self.status != 200:
            return FakeResp(self.status, {}, self.headers)
        body = self.lst if "/releases?" in url else self.latest
        return FakeResp(200, body, {})


def fake_http(latest=None, lst="list.json", **kw):
    return FakeHttp(latest=latest, lst=lst, **kw)


def test_parse_version():
    assert parse_version("v2.1.0") == (2, 1, 0)
    assert parse_version("2.1") == (2, 1, 0)
    assert parse_version("v2.1.0-beta") is None and parse_version("latest") is None


def test_required_marker_removed_from_notes():
    r = release_info({"tag_name": "v2.2.0", "body": "\n[required]\nFixes DB", "zipball_url": "z", "html_url": "h"})
    assert r["required"] is True and r["notes"] == "Fixes DB"


def test_newer_release_found(tmp_path):
    st = check("o/r", "2.0.0", tmp_path / "update.json", fake_http(latest="latest.json"), now=1000.0)
    assert st["newer"] and st["latest"] == "2.2.0" and st["error"] is None


def test_cache_within_24h_makes_no_call(tmp_path):
    http = fake_http(latest="latest.json")
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1000.0)
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1000.0 + 23 * 3600)
    assert len(http.calls) == 2


def test_force_ignores_cache(tmp_path):
    http = fake_http(latest="latest.json")
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1000.0)
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1100.0, force=True)
    assert len(http.calls) == 4


def test_cache_expires_after_24h(tmp_path):
    http = fake_http(latest="latest.json")
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1000.0)
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1000.0 + 25 * 3600)
    assert len(http.calls) == 4


def test_required_anywhere_between_makes_update_required(tmp_path):
    assert check("o/r", "2.0.0", tmp_path / "u.json", fake_http("latest.json", "list.json"), now=1.0)["required"]


def test_required_already_installed_does_not_count(tmp_path):
    assert not check("o/r", "2.1.0", tmp_path / "u.json", fake_http("latest.json", "list.json"), now=1.0)["required"]


def test_not_newer_skips_list_call(tmp_path):
    http = fake_http(latest="latest.json")
    st = check("o/r", "2.2.0", tmp_path / "u.json", http, now=1.0)
    assert st["newer"] is False and len(http.calls) == 1


def test_draft_and_prerelease_ignored_in_list(tmp_path):
    lst = [
        {"tag_name": "v2.1.0", "body": "[required]\nx", "draft": False, "prerelease": True},
        {"tag_name": "v2.0.5", "body": "[required]\nx", "draft": True, "prerelease": False},
    ]
    http = fake_http(latest="latest.json")
    http.lst = lst
    assert check("o/r", "2.0.0", tmp_path / "u.json", http, now=1.0)["required"] is False


def test_unparseable_current_is_not_newer(tmp_path):
    st = check("o/r", "dev", tmp_path / "u.json", fake_http(latest="latest.json"), now=1.0)
    assert st["newer"] is False


def test_404_is_quiet(tmp_path):
    st = check("o/r", "2.0.0", tmp_path / "u.json", fake_http(status=404), now=1.0)
    assert st["newer"] is False and st["error"] == "no public release found"


def test_rate_limited_sets_retry(tmp_path):
    st = check("o/r", "2.0.0", tmp_path / "u.json", fake_http(status=403, headers={"X-RateLimit-Reset": "5000"}), now=1.0)
    assert st["retry_at"] == 5000.0


def test_retry_after_wins_and_blocks_forced_call(tmp_path):
    p = tmp_path / "u.json"
    h = fake_http(status=429, headers={"Retry-After": "60", "X-RateLimit-Reset": "5000"})
    st = check("o/r", "2.0.0", p, h, now=100.0)
    assert st["retry_at"] == 160.0
    h2 = fake_http(latest="latest.json")
    st2 = check("o/r", "2.0.0", p, h2, now=120.0, force=True)
    assert h2.calls == [] and st2["retry_at"] == 160.0


def test_bad_tag_is_ignored(tmp_path):
    st = check("o/r", "2.0.0", tmp_path / "u.json", fake_http(latest_body={"tag_name": "latest"}), now=1.0)
    assert st["newer"] is False


def test_corrupt_cache_runs_fresh_check(tmp_path):
    (tmp_path / "u.json").write_text("{not json")
    http = fake_http(latest="latest.json")
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1.0)
    assert http.calls


def test_empty_cache_runs_fresh_check(tmp_path):
    (tmp_path / "u.json").write_text("")
    http = fake_http(latest="latest.json")
    check("o/r", "2.0.0", tmp_path / "u.json", http, now=1.0)
    assert http.calls


def test_foreign_keys_survive_rewrite(tmp_path):
    p = tmp_path / "u.json"
    p.write_text(json.dumps({"last_result": {"ok": True}, "current": "1.0.0", "latest": "1.0.0",
                             "checked_at": 0.0, "newer": False}))
    check("o/r", "2.0.0", p, fake_http(latest="latest.json"), now=1000.0 + 48 * 3600)
    data = json.loads(p.read_text())
    assert data["last_result"] == {"ok": True} and data["latest"] == "2.2.0"
