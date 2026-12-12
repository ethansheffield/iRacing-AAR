"""Local API refuses requests from other sites (issue 32); settings file opens in Notepad (issue 25)."""
import http.client
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from aar_lib import app
from aar_lib.app import open_local, request_allowed

PORT = 50123
OWN = f"127.0.0.1:{PORT}"


def h(**kw):
    return {k.replace("_", "-"): v for k, v in kw.items()}


def test_own_host_allowed():
    assert request_allowed("GET", "/api/state", h(Host=OWN), PORT)
    assert request_allowed("GET", "/", h(Host=f"localhost:{PORT}"), PORT)


def test_rebinding_host_refused():
    assert not request_allowed("GET", "/api/state", h(Host=f"evil.example:{PORT}"), PORT)
    assert not request_allowed("GET", "/api/state", h(Host="127.0.0.1:1"), PORT)
    assert not request_allowed("GET", "/", {}, PORT)


def test_foreign_origin_refused():
    assert not request_allowed("POST", "/api/quit", h(Host=OWN, Origin="https://evil.example"), PORT)
    assert not request_allowed("POST", "/api/quit", h(Host=OWN, Origin="null"), PORT)
    assert request_allowed("POST", "/api/sync", h(Host=OWN, Origin=f"http://{OWN}"), PORT)


def test_cross_site_fetch_metadata_refused():
    for site in ("cross-site", "same-site"):
        assert not request_allowed("GET", "/api/checks", h(Host=OWN, Sec_Fetch_Site=site), PORT)
        assert not request_allowed("POST", "/api/sync", h(Host=OWN, Sec_Fetch_Site=site), PORT)
    assert request_allowed("GET", "/api/checks", h(Host=OWN, Sec_Fetch_Site="same-origin"), PORT)
    assert request_allowed("GET", "/", h(Host=OWN, Sec_Fetch_Site="none"), PORT)
    assert request_allowed("GET", "/", h(Host=OWN, Sec_Fetch_Site="cross-site"), PORT)  # a link to the app page


@pytest.fixture
def server():
    core = SimpleNamespace(s={}, sync_now=threading.Event(), log=lambda *a: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(core, {"api_used": lambda: 0, "version": "0"}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield core, srv.server_address[1]
    srv.shutdown()


def _post(port, headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("POST", "/api/sync", body=b"", headers=headers)
    status = c.getresponse().status
    c.close()
    return status


def test_server_refuses_cross_site_post(server):
    core, port = server
    assert _post(port, {"Origin": "https://evil.example", "Content-Type": "text/plain"}) == 403
    assert not core.sync_now.is_set()
    assert _post(port, {"Host": f"evil.example:{port}"}) == 403
    assert not core.sync_now.is_set()


def test_server_allows_own_page(server):
    core, port = server
    assert _post(port, {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}) == 200
    assert core.sync_now.is_set()


def test_settings_file_opens_in_notepad():  # issue 25
    calls = []
    open_local("config", r"C:\cfg\config.py", platform="win32", popen=calls.append, startfile=lambda p: calls.append(("start", p)))
    assert calls == [["notepad.exe", r"C:\cfg\config.py"]]


def test_folders_still_open_with_explorer():
    calls = []
    open_local("data", r"C:\data", platform="win32", popen=calls.append, startfile=lambda p: calls.append(("start", p)))
    assert calls == [("start", r"C:\data")]


def test_open_local_does_nothing_off_windows():
    calls = []
    open_local("config", "/x/config.py", platform="linux", popen=calls.append, startfile=calls.append)
    assert calls == []
