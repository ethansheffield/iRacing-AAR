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
