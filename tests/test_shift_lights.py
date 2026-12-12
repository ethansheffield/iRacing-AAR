"""Shift lights logo: icon files, Windows wiring, app lights and report title row."""
from pathlib import Path

import pytest

from test_w16_app_update import core  # noqa: F401  app fixture

ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = ROOT / "aar_lib" / "assets" / "icon"


@pytest.fixture
def raw(core):  # noqa: F811
    import threading, urllib.error, urllib.request
    from http.server import ThreadingHTTPServer
    from aar_lib import app
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(core, {"api_used": lambda: 0, "version": "2.0.0"}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=5) as r:
                return r.status, r.headers.get("Content-Type"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()
    yield get
    server.shutdown()


# ---------------------------------------------------------------- Task 1: icon files and /assets/

def test_icon_files_present():
    for name in ("aar.ico", "aar-full.svg", "aar-256.png", "aar-32.png"):
        assert (ICON_DIR / name).is_file(), name


def test_icon_assets_served_and_traversal_refused(raw):
    status, ctype, body = raw("/assets/aar.ico")
    assert status == 200 and ctype == "image/x-icon" and body[:4] == b"\x00\x00\x01\x00"
    assert raw("/assets/aar-full.svg")[:2] == (200, "image/svg+xml")
    assert raw("/assets/aar-32.png")[:2] == (200, "image/png")
    assert raw("/assets/aar-256.png")[:2] == (200, "image/png")
    assert raw("/assets/../config.py")[0] == 404
    assert raw("/assets/..%2fconfig.py")[0] == 404
    assert raw("/assets/..%2f..%2fapp.py")[0] == 404
    assert raw("/assets/aar.exe")[0] == 404
    assert raw("/assets/plex-condensed-400.woff2")[1] == "font/woff2"


# ---------------------------------------------------------------- Task 2: Windows wiring

PS_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
TEMPLATES = ROOT / "aar_lib" / "templates"


@pytest.mark.parametrize("name", ["app.html", "report.html.j2"])
def test_favicon_links(name):
    html = (TEMPLATES / name).read_text(encoding="utf-8")
    head = html.split("</head>", 1)[0]
    assert '<link rel="icon" href="/assets/aar.ico" sizes="any">' in head
    assert '<link rel="icon" href="/assets/aar-full.svg" type="image/svg+xml">' in head


def test_toast_uses_aumid_when_registered(monkeypatch):
    from aar_lib import app
    assert app.AUMID == "IracingAAR.App"
    monkeypatch.setattr(app, "_aumid_registered", lambda: True)
    assert app._toast_app_id() == "IracingAAR.App"
    monkeypatch.setattr(app, "_aumid_registered", lambda: False)
    assert app._toast_app_id() == PS_ID


def test_aumid_check_never_raises(monkeypatch):
    import sys
    from aar_lib import app
    monkeypatch.setitem(sys.modules, "winreg", None)
    assert app._aumid_registered() is False


def test_notify_passes_the_app_id(monkeypatch):
    from aar_lib import app
    seen = []
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setattr(app, "_aumid_registered", lambda: True)
    monkeypatch.setattr(app.subprocess, "Popen", lambda args, **kw: seen.append(args[-1]))
    app.notify("Report ready", "Daytona")
    assert "CreateToastNotifier('IracingAAR.App')" in seen[0]


def test_installer_registers_app_id_and_icons():
    ps = (ROOT / "install.ps1").read_text(encoding="utf-8")
    for s in ("AppUserModelId\\IracingAAR.App", "DisplayName", "iRacing AAR", "IconUri", "aar-256.png",
              "FF1F2A36", "IconLocation", "aar_lib\\assets\\icon\\aar.ico"):
        assert s in ps, s
    un = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    key = un.index("AppUserModelId\\IracingAAR.App")
    assert key < un.index("Shortcuts removed")


# ---------------------------------------------------------------- Task 3: lights in the app

LIGHTS4 = "<i></i><i></i><i></i><i></i>"


def _app_html():
    return (TEMPLATES / "app.html").read_text(encoding="utf-8")


def test_app_header_lockup():
    html = _app_html()
    assert ('<div class="brand"><span class="mk on" aria-hidden="true">' + LIGHTS4 +
            '</span><span><span class="bsub">iRacing</span> <b>AAR</b></span></div>') in html


def test_status_lights_replace_the_dot():
    html = _app_html()
    assert 'id="dot"' not in html and "$('dot')" not in html
    assert '<span class="mk" id="lights" aria-hidden="true">' + LIGHTS4 + "</span>" in html


def test_state_to_lights_mapping():
    html = _app_html()
    for pair in ("starting:['Starting','sweep']", "idle:['Watching','pulse']", "driving:['On track','pulse']",
                 "waiting:['Session over','sweep']", "syncing:['Reading your session','sweep']",
                 "ready:['Report ready','pulse']", "error:['Needs attention','bad']", "stopped:['Stopped','']"):
        assert pair in html, pair
    assert "STATES[st.name]||[st.name,'']" in html            # unknown state: its name, lights unlit
    assert "setLights($('lights'),'')" in html                 # app stopped: lights unlit


def test_lights_css_and_reduced_motion():
    html = _app_html()
    for s in (".mk{", "@keyframes sw", "@keyframes pulse", "#3DF5A0", "#FFAE00", "#FF4A1C", "#1A2029"):
        assert s in html, s
    rm = html.split("@media (prefers-reduced-motion:reduce)", 1)[1][:300]
    assert ".mk i{animation:none" in rm


def test_busy_rows_and_sync_button_sweep():
    html = _app_html()
    assert '<span class="mk sm sweep" aria-hidden="true">' + LIGHTS4 + '</span>Loading...' in html
    assert "Building..." in html and "BUSY_SM+'Building...'" in html
    assert 'id="syncBtn"' in html and "syncNow()" in html
    assert "function syncNow()" in html


def test_toast_has_icon():
    html = _app_html()
    assert ('<div class="toast" id="toast"><img src="/assets/aar-32.png" width="32" height="32" alt="">'
            '<span id="toastMsg"></span></div>') in html
    assert "$('toastMsg').innerHTML=msg" in html


# ---------------------------------------------------------------- Task 4: report title row

def test_report_title_has_lights(tmp_path):
    from aar_lib import report
    assert report.REPORT_VERSION == 16
    html = report.render(tmp_path / "r.html", title="t").read_text(encoding="utf-8")
    assert '<span class="brand"><span class="mk sm on" aria-hidden="true">' + LIGHTS4 + "</span>AAR</span>" in html
    assert ".mk{" in html and "#FFAE00" in html
    assert "@keyframes" not in html.split("</style>", 1)[0].split(".mk{", 1)[1]   # reports stay still


def test_failed_build_does_not_leave_a_row_sweeping():
    html = _app_html()
    fn = html[html.index("async function rebuild(id)"):]
    fn = fn[:fn.index("\n")]
    assert "else{toast(r.error||'Could not build that report',false);loadSessions()}" in fn
    assert "catch(e){toast('Could not build that report',false);loadSessions();return}" in fn
