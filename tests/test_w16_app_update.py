"""App wiring for the auto updater: state, daily check thread, endpoints, launch time required install.

Offline: fake http, injected launcher, tmp_path for the app and data folders. No real processes.
"""
import io
import json
import threading
import time
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from aar_lib import app
from aar_lib.app import Core, apply_block_reason, helper_command, pending_required_install, start_update
from aar_lib import signing
from tests.test_w16_updater_stage import TEST_PUB_HEX, TEST_SEED

URL_LATEST = "https://api.github.com/repos/o/r/releases/latest"


def zip_bytes(version: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("o-r-abc/aar.py", "print('hi')\n")
        z.writestr("o-r-abc/aar_lib/__init__.py", "")
        z.writestr("o-r-abc/aar_lib/version.py", f'VERSION = "{version}"\n')
        z.writestr("o-r-abc/requirements.txt", "requests\n")
    return buf.getvalue()


def sig_hex(version: str, required: bool = False) -> str:
    """Signature of zip_bytes(version)'s contents, version and required flag with the test key."""
    files = {"aar.py": b"print('hi')\n", "aar_lib/__init__.py": b"",
             "aar_lib/version.py": f'VERSION = "{version}"\n'.encode(), "requirements.txt": b"requests\n"}
    import hashlib
    lines = b"".join(k.encode() + b"\0" + hashlib.sha256(v).digest() + b"\n" for k, v in sorted(files.items()))
    return signing.sign(TEST_SEED, signing.release_message(version, required, hashlib.sha256(lines).digest())).hex()


class Resp:
    def __init__(self, status=200, body=None, data=b"", headers=None):
        self.status_code = status
        self._body = body
        self._data = data
        self.headers = headers or {}

    def json(self):
        return self._body

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i:i + chunk_size]

    def close(self):
        pass


class FakeHttp:
    """Routes by URL: releases/latest, the release list, and the zipball."""

    def __init__(self, latest="2.1.0", required=False, zip_status=200, on_call=None, signed=True, sig_for=None,
                 signed_required=None):
        self.calls = []
        self.signed_required = required if signed_required is None else signed_required
        self.signed = signed
        self.sig_for = sig_for or latest
        self.latest = latest
        self.required = required
        self.zip_status = zip_status
        self.on_call = on_call

    def release(self):
        body = ("[required]\n" if self.required else "") + "Fixes"
        return {"tag_name": f"v{self.latest}", "body": body, "zipball_url": "https://z/zip",
                "html_url": "https://h/rel", "draft": False, "prerelease": False,
                "assets": ([{"name": f"aar-{self.latest}.sig", "browser_download_url": "https://z/sig"}]
                           if self.signed else [])}

    def get(self, url, timeout=None, headers=None, stream=False):
        self.calls.append(url)
        if self.on_call:
            self.on_call(url)
        if url.endswith("/releases/latest"):
            return Resp(200, self.release())
        if "/releases?" in url:
            return Resp(200, [self.release()])
        if url == "https://z/sig":
            return Resp(200, data=(sig_hex(self.sig_for, self.signed_required) + "\n").encode())
        if url == "https://z/zip":
            return Resp(self.zip_status, data=zip_bytes(self.latest) if self.zip_status == 200 else b"")
        return Resp(404, {})


def settings(tmp_path, check=True):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return {"DATA_DIR": str(data), "UPDATE_CHECK": check, "UPDATE_REPO": "o/r",
            "LOCK_FILE": str(data / "watch.lock"), "G61_DAILY_REQUEST_BUDGET": 100, "MY_DRIVER_NAME": "x"}


def make_core(tmp_path, check=True, http=None, windows=True, version="2.0.0"):
    c = Core(settings(tmp_path, check), sync_fn=lambda: None, log_file=str(tmp_path / "data" / "aar.log"),
             app_dir=tmp_path, version=version)
    c.http = http or FakeHttp()
    c.release_key = TEST_PUB_HEX
    c.windows = windows
    c.launched = []
    c.launcher = lambda cmd, cwd: c.launched.append((cmd, cwd))
    return c


@pytest.fixture
def core(tmp_path):
    return make_core(tmp_path)


def put_staged(app_dir: Path, version: str, signed_required: bool = True) -> None:
    """A staged release; signed_required writes the flag stage() records for a signed required release."""
    if signed_required:
        (app_dir / ".update").mkdir(parents=True, exist_ok=True)
        (app_dir / ".update" / "staged.required").write_text("1\n", encoding="utf-8")
    v = app_dir / ".update" / "staged" / "aar_lib"
    v.mkdir(parents=True, exist_ok=True)
    (v / "version.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")
    (app_dir / ".update" / "staged" / "aar.py").write_text("print(1)\n", encoding="utf-8")


def put_cache(data_dir: Path, **kw) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    base = {"current": "2.0.0", "latest": "2.1.0", "newer": True, "required": True, "notes": "",
            "zipball_url": "https://z/zip", "html_url": "https://h/rel", "checked_at": time.time(),
            "error": None, "retry_at": None}
    base.update(kw)
    (data_dir / "update.json").write_text(json.dumps(base), encoding="utf-8")


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.fixture
def client(core):
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(core, {"api_used": lambda: 0, "version": "2.0.0"}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, method="GET"):
        req = urllib.request.Request(base + path, method=method, data=b"" if method == "POST" else None)
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    yield call
    server.shutdown()


# ---------------------------------------------------------------- block reasons

def test_apply_blocked_while_driving(core):
    core.state = {"name": "driving"}
    assert apply_block_reason(core) == "You are in a session"


def test_apply_blocked_while_building(core):
    with core.work_lock:
        assert apply_block_reason(core) == "A report is being built"


def test_dev_copy_blocked(core, tmp_path):
    (tmp_path / ".git").mkdir()
    assert "git" in apply_block_reason(core)
    assert apply_block_reason(core) == "Dev copy: update with git"


def test_off_windows_blocked_and_clear_otherwise(core):
    assert apply_block_reason(core) is None
    core.windows = False
    assert apply_block_reason(core) == "Updates install on Windows only"


# ---------------------------------------------------------------- helper command

def test_helper_command_keeps_spaces_in_one_argument(tmp_path):
    app_dir = tmp_path / "iRacing AAR"
    cmd = helper_command(app_dir, tmp_path / "data", 42, "2.0.0", "2.1.0")
    assert isinstance(cmd, list) and str(app_dir) in cmd
    assert cmd[1] == str(app_dir / ".update" / "helper.py")
    assert cmd[2:] == ["--app", str(app_dir), "--data", str(tmp_path / "data"), "--pid", "42",
                       "--from", "2.0.0", "--to", "2.1.0"]
    assert all(isinstance(x, str) for x in cmd)


def test_helper_command_uses_effective_data_dir(core, tmp_path):
    put_staged(tmp_path, "2.1.0")
    put_cache(tmp_path / "data", required=False)
    core.update_state = dict(core.update_state, latest="2.1.0", newer=True)
    custom = tmp_path / "elsewhere"
    core.s["DATA_DIR"] = str(custom)
    assert start_update(core, tmp_path) is None
    cmd = core.launched[0][0]
    assert cmd[cmd.index("--data") + 1] == str(custom)


# ---------------------------------------------------------------- start_update

def test_start_update_copies_helper_launches_and_stops(core, tmp_path):
    put_staged(tmp_path, "2.1.0")
    core.update_state = dict(core.update_state, latest="2.1.0", newer=True)
    assert start_update(core, tmp_path) is None
    helper = tmp_path / ".update" / "helper.py"
    assert helper.read_text(encoding="utf-8") == (Path(app.__file__).parent / "update_helper.py").read_text(encoding="utf-8")
    (cmd, cwd), = core.launched
    assert cmd[1] == str(helper) and cmd[cmd.index("--to") + 1] == "2.1.0" and cmd[cmd.index("--from") + 1] == "2.0.0"
    assert core.stop.is_set()


def test_start_update_refused_when_blocked_or_not_staged(core, tmp_path):
    core.update_state = dict(core.update_state, latest="2.1.0", newer=True)
    assert start_update(core, tmp_path)                    # nothing staged
    put_staged(tmp_path, "2.1.0")
    core.state = {"name": "driving"}
    assert start_update(core, tmp_path) == "You are in a session"
    assert core.launched == [] and not core.stop.is_set()


# ---------------------------------------------------------------- endpoints

def test_api_update_apply_returns_reason_when_blocked(core, client):
    core.state = {"name": "driving"}
    assert client("/api/update/apply", "POST") == {"ok": False, "error": "You are in a session"}
    assert core.launched == [] and core.http.calls == []


def test_api_update_state_shape(core, client, tmp_path):
    put_cache(tmp_path / "data", required=False, last_result={"ok": True, "from": "1.9.0", "to": "2.0.0",
                                                               "error": None, "at": 1.0})
    put_staged(tmp_path, "2.1.0")
    core.reload_update_state()
    st = client("/api/update")
    assert st["latest"] == "2.1.0" and st["newer"] is True and st["required"] is False
    assert st["staged"] is True and st["dev_copy"] is False and st["busy"] is None
    assert st["last_result"]["to"] == "2.0.0" and st["block_reason"] is None
    (tmp_path / ".git").mkdir()
    st = client("/api/update")
    assert st["dev_copy"] is True and st["block_reason"] == "Dev copy: update with git"


def test_api_update_check_forces_check_in_background(core, client, tmp_path):
    put_cache(tmp_path / "data", required=False, latest="2.0.0", newer=False)   # fresh cache, would skip
    assert client("/api/update/check", "POST") == {"ok": True}
    assert wait_for(lambda: URL_LATEST in core.http.calls and core.update_busy is None)
    assert core.update["latest"] == "2.1.0" and core.update["newer"] is True


def test_api_update_apply_downloads_stages_and_starts(core, client, tmp_path):
    core.run_check()
    assert core.update["newer"] and not core.update["staged"]      # normal update: nothing downloaded yet
    assert "https://z/zip" not in core.http.calls
    assert client("/api/update/apply", "POST") == {"ok": True}
    assert wait_for(lambda: core.stop.is_set())
    assert (tmp_path / ".update" / "staged" / "aar_lib" / "version.py").exists()
    (cmd, _), = core.launched
    assert cmd[cmd.index("--to") + 1] == "2.1.0"


def test_api_update_apply_failure_goes_to_state(tmp_path):
    c = make_core(tmp_path, http=FakeHttp(zip_status=500))
    c.run_check()
    assert c.apply_update() is None
    assert wait_for(lambda: c.update["busy"] is None and c.update["apply_error"])
    st = c.update
    assert "HTTP 500" in st["apply_error"] and not st["error"] and c.launched == [] and not c.stop.is_set()


# ---------------------------------------------------------------- check thread

def test_update_check_off_makes_no_calls(tmp_path):
    c = make_core(tmp_path, check=False)
    c.update_worker(first_delay=0, interval=0)          # returns at once, never loops
    assert c.http.calls == []
    assert not (tmp_path / "data" / "update.json").exists()


def test_update_worker_checks_after_delay_then_waits(tmp_path):
    c = make_core(tmp_path)
    c.http.on_call = lambda url: c.stop.set()           # stop after the first call: the 24 h wait ends at once
    c.update_worker(first_delay=0, interval=3600)
    assert c.http.calls[0] == URL_LATEST
    assert c.update["latest"] == "2.1.0"


def test_update_worker_stops_during_first_delay(tmp_path):
    c = make_core(tmp_path)
    c.stop.set()
    c.update_worker(first_delay=30, interval=3600)
    assert c.http.calls == []


def test_required_update_downloads_and_stages_right_away(tmp_path):
    c = make_core(tmp_path, http=FakeHttp(required=True))
    c.run_check()
    assert "https://z/zip" in c.http.calls
    st = c.update
    assert st["required"] is True and st["staged"] is True and st["busy"] is None and not st["error"]
    assert c.launched == [] and not c.stop.is_set()


def test_required_staging_failure_goes_to_state_error(tmp_path):
    c = make_core(tmp_path, http=FakeHttp(required=True, zip_status=500))
    c.run_check()
    st = c.update
    assert st["staged"] is False and "HTTP 500" in st["error"] and st["busy"] is None
    assert not (tmp_path / ".update" / "staged").exists() and c.launched == []


def test_required_already_staged_is_not_downloaded_again(tmp_path):
    put_staged(tmp_path, "2.1.0")
    c = make_core(tmp_path, http=FakeHttp(required=True))
    c.run_check()
    assert "https://z/zip" not in c.http.calls and c.update["staged"] is True


# ---------------------------------------------------------------- launch time install

def test_required_staged_installs_on_launch(tmp_path):
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) == "2.1.0"
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=True) is None


def test_launch_install_needs_required_newer_and_matching_stage(tmp_path):
    data = tmp_path / "data"
    assert pending_required_install(tmp_path, data, "2.0.0", driving=False) is None   # no update.json
    put_cache(data)
    assert pending_required_install(tmp_path, data, "2.0.0", driving=False) is None   # nothing staged
    put_staged(tmp_path, "2.0.5")
    assert pending_required_install(tmp_path, data, "2.0.0", driving=False) is None   # other version
    put_staged(tmp_path, "2.1.0")
    assert pending_required_install(tmp_path, data, "2.1.0", driving=False) is None   # not newer
    put_cache(data, required=False)
    assert pending_required_install(tmp_path, data, "2.0.0", driving=False) is None   # not required
    (data / "update.json").write_text("{half", encoding="utf-8")
    assert pending_required_install(tmp_path, data, "2.0.0", driving=False) is None   # corrupt file


def test_launch_install_not_retried_after_failed_attempt(tmp_path):
    put_staged(tmp_path, "2.1.0")
    put_cache(tmp_path / "data", last_result={"ok": False, "from": "2.0.0", "to": "2.1.0",
                                               "error": "smoke test failed", "at": 1.0})
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) is None


def test_install_on_launch_starts_helper_for_this_process(tmp_path):
    import os
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    launched = []
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", False,
                                 launcher=lambda cmd, cwd: launched.append(cmd)) is True
    cmd, = launched
    assert cmd[cmd.index("--pid") + 1] == str(os.getpid()) and cmd[cmd.index("--to") + 1] == "2.1.0"
    assert (tmp_path / ".update" / "helper.py").is_file()
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", True,
                                 launcher=lambda cmd, cwd: launched.append(cmd)) is False
    assert len(launched) == 1


def test_install_on_launch_respects_update_check_off(tmp_path):
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    launched = []
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", False, update_check=False,
                                 launcher=lambda cmd, cwd: launched.append(cmd)) is False
    assert launched == [] and not (tmp_path / ".update" / "helper.py").exists()


def test_install_on_launch_skips_when_another_instance_holds_the_lock(tmp_path):
    """A second app instance (live watcher pid in watch.lock that is not this process) never starts the
    helper: it would wait 30 s for the lock and record a failure."""
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    (tmp_path / "data" / "watch.lock").write_text("99999", encoding="utf-8")
    launched = []
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", False,
                                 launcher=lambda cmd, cwd: launched.append(cmd), alive=lambda pid: True) is False
    assert launched == [] and not (tmp_path / ".update" / "helper.py").exists()
    assert not list((tmp_path / ".update").glob("attempted-*"))


@pytest.mark.parametrize("content", ["99999", "", "junk", "own"])
def test_install_on_launch_ignores_stale_or_own_lock(tmp_path, content):
    """A lock left by a crash or a Windows shutdown (dead or unreadable pid), or one holding this process,
    does not stop the launch install."""
    import os
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    text = str(os.getpid()) if content == "own" else content
    (tmp_path / "data" / "watch.lock").write_text(text, encoding="utf-8")
    launched = []
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", False,
                                 launcher=lambda cmd, cwd: launched.append(cmd),
                                 alive=lambda pid: pid == os.getpid()) is True
    assert len(launched) == 1


def test_install_on_launch_writes_attempt_marker_and_does_not_loop(tmp_path):
    """If the helper fails and cannot write update.json, the next start must not launch it again."""
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    launched = []
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", False,
                                 launcher=lambda cmd, cwd: launched.append(cmd)) is True
    assert (tmp_path / ".update" / "attempted-2.1.0").is_file()
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) is None
    assert app.install_on_launch(tmp_path, tmp_path / "data", "2.0.0", False,
                                 launcher=lambda cmd, cwd: launched.append(cmd)) is False
    assert len(launched) == 1


def test_attempt_marker_for_another_version_does_not_block(tmp_path):
    put_cache(tmp_path / "data")
    put_staged(tmp_path, "2.1.0")
    (tmp_path / ".update" / "attempted-2.0.5").write_text("", encoding="utf-8")
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) == "2.1.0"


@pytest.mark.parametrize("dev_copy,windows", [(True, True), (False, False)])
def test_required_release_not_staged_where_it_can_never_install(tmp_path, dev_copy, windows):
    if dev_copy:
        (tmp_path / ".git").mkdir()
    c = make_core(tmp_path, http=FakeHttp(required=True), windows=windows)
    c.run_check()
    st = c.update
    assert "https://z/zip" not in c.http.calls and not (tmp_path / ".update" / "staged").exists()
    assert st["required"] is True and st["newer"] is True and not st["error"] and st["busy"] is None


def test_helper_command_resolves_relative_paths(tmp_path, monkeypatch):
    """A relative DATA_DIR resolves against the app's working folder, not against .update in the helper."""
    monkeypatch.chdir(tmp_path)
    cmd = helper_command(Path("app"), Path("data"), 42, "2.0.0", "2.1.0")
    app_abs, data_abs = (tmp_path / "app").resolve(), (tmp_path / "data").resolve()
    assert cmd[cmd.index("--app") + 1] == str(app_abs)
    assert cmd[cmd.index("--data") + 1] == str(data_abs)
    assert cmd[1] == str(app_abs / ".update" / "helper.py")


# ---------------------------------------------------------------- one apply at a time

def test_double_apply_starts_one_helper(tmp_path):
    put_staged(tmp_path, "2.1.0")
    c = make_core(tmp_path)
    c.run_check()
    gate = threading.Event()
    calls = []

    def slow_launcher(cmd, cwd):
        gate.wait(5)
        calls.append(cmd)
    c.launcher = slow_launcher
    assert c.apply_update() is None
    assert c.update["busy"] == "applying"
    assert c.apply_update() == "An update is already being installed"     # double click
    gate.set()
    assert wait_for(lambda: c.stop.is_set())
    assert c.apply_update() == "An update is already being installed"     # after the helper started
    time.sleep(0.1)
    assert len(calls) == 1


def test_start_update_refused_after_stop(core, tmp_path):
    put_staged(tmp_path, "2.1.0")
    core.update_state = dict(core.update_state, latest="2.1.0", newer=True)
    core.stop.set()
    assert start_update(core, tmp_path) == "An update is already being installed"
    assert core.launched == []


def test_refusal_in_apply_thread_goes_to_apply_error_and_clears(tmp_path):
    c = make_core(tmp_path)
    c.run_check()

    def start_driving(url):
        if url == "https://z/zip":
            c.state = {"name": "driving"}                 # a session starts during the download
    c.http.on_call = start_driving
    assert c.apply_update() is None
    assert wait_for(lambda: c.update["busy"] is None and c.update["apply_error"])
    st = c.update
    assert st["apply_error"] == "You are in a session" and st["error"] is None and c.launched == []
    c.http.on_call = None
    c.state = {"name": "idle"}
    c.run_check(force=True)
    assert c.update["apply_error"] is None
    c.update_state = dict(c.update_state, apply_error="old")
    assert c.apply_update() is None
    assert c.update_state["apply_error"] is None or c.stop.is_set()
    assert wait_for(lambda: c.stop.is_set()) and c.update["apply_error"] is None


def test_api_update_exposes_apply_error(core, client):
    core.update_state = dict(core.update_state, apply_error="You are in a session")
    assert client("/api/update")["apply_error"] == "You are in a session"


def test_banner_markup_present():
    html = (Path(app.__file__).parent / "templates" / "app.html").read_text(encoding="utf-8")
    for s in ('id="updateBanner"', "/api/update/apply", "/api/update/check", "Later", "It installs next time you open the app.",
              "Dev copy: update with git", "Open release page", "ROLLBACK FAILED", "pre-wrap"):
        assert s in html
    assert "—" not in html and "–" not in html


def test_banner_applying_state_can_clear():
    html = (Path(app.__file__).parent / "templates" / "app.html").read_text(encoding="utf-8")
    assert "u.busy!=='applying'&&(u.apply_error||" in html
    assert "updInFlight" in html and "updFrom.current" in html
