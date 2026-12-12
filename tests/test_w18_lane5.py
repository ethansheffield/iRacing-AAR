"""Lane 5 (report text and small fixes) of issue batch 1: #14 #19 #15 #35 #34 #21 #22."""
import re

import numpy as np
import pandas as pd
import pytest

from test_w16_app_update import core  # noqa: F401  app fixture
from aar_lib import insights, report, techniques
from test_w7_sectors import _session
from test_w10_visual_fixes import S5


# ---- #14

def test_peak_target_rounds_down():
    assert techniques._peak_target(88, 70) == 75      # halfway is 79, rounded down to 75
    assert techniques._peak_target(80, 70) == 75      # exact halfway 75 stays
    assert techniques._peak_target(90, 90) == 90



# ---- #19

def _curb_text():
    item = techniques.LIBRARY["ref_curb_use"]
    return " ".join([item["why"], *item["steps"]])


def _curb_focus():
    from aar_lib import coach
    from test_w4_coach import row
    rows = [row("C5", me_peak_brake=0.87, ref_peak_brake=0.68, me_min_kph=134, ref_min_kph=167, time_lost_s=1.91,
                me_coast_m=94, ref_coast_m=34, ref_off_track=True)]
    focus = coach.pick_focus(coach.corner_flags(rows, same_rig=True), set())
    assert any(x.id == "ref_curb_use" for x in focus["fix"]["extra"])
    return focus


def test_technique_text_own_pb_reference():
    from aar_lib import coach
    how = techniques.how_to("ref_curb_use", {}, own_ref=True)
    text = " ".join([how["steps"][0]] + how["steps"][1:])
    assert "Garage 61" not in text and "ghost" not in text
    assert "Watch your PB lap's line through this corner in the replay, or follow your own best line." in text
    assert not re.search(r"\b(his|he|him)\b", text, re.I)
    fix = coach.compose(_curb_focus(), own_ref=True)["fix"]          # the curb step is prepended to the fix steps
    assert "Garage 61" not in " ".join(fix["how"]["steps"])


def test_technique_text_g61_reference_neutral():
    from aar_lib import coach
    text = _curb_text()
    assert not re.search(r"\b(his|he|him|she|her)\b", text, re.I)
    assert "Load the reference lap's ghost in Garage 61" in text
    fix = coach.compose(_curb_focus())["fix"]
    assert "Load the reference lap's ghost in Garage 61" in " ".join(fix["how"]["steps"])


# ---- #15

def test_insights_no_typical_lap_below_min_clean():
    laps = [([s + (0.6 if i == 1 else 0.0) * (k == 0) for k, s in enumerate(S5)], None) for i in range(2)]
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as d:
        sess = _session(pathlib.Path(d), laps)
        assert sess["stats"]["valid_clean_laps"] < 3
        ins = insights.build(sess, {}, min_clean_laps=3)
    texts = [ins["headline"]] + [it["text"] for it in ins["items"]]
    assert not any("typical lap" in t.lower() or "normal lap" in t.lower() for t in texts), texts
    assert ins["focus"].get("low_laps")


# ---- #35

def test_tojson_safe_escapes_html_comment_and_script():
    out = str(report._env().filters["tojson_safe"]({"n": "<!--<script>&'x"}))
    assert "<!--" not in out and "<script" not in out.lower() and "<" not in out and "&" not in out
    import json
    assert json.loads(out.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&")
                      .replace("\\u0027", "'")) == {"n": "<!--<script>&'x"}


# ---- #34

def test_report_has_no_external_scripts(tmp_path):
    from test_w15_report_tips import _html
    html = _html(tmp_path)
    assert not re.search(r"<script[^>]+src=[\"']?https?:", html, re.I)
    assert "cdnjs" not in html
    assert '<script src="/assets/chart.umd.js"></script>' in html
    assert "Chart.js v4.4.1" not in html                  # served once by the app, not copied into every report


@pytest.fixture
def raw(core):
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


def test_app_serves_chartjs_and_refuses_traversal(raw):
    status, ctype, body = raw("/assets/chart.umd.js")
    assert status == 200 and ctype.startswith("application/javascript")
    assert body.startswith(b"/*!\n * Chart.js v4.4.1")
    assert raw("/assets/..%2f..%2fapp.py")[0] == 404
    assert raw("/assets/../app.py")[0] == 404
    assert raw("/assets/plex-condensed-400.woff2")[1] == "font/woff2"


# ---- #21

def test_align_gps_fallback_ignores_nan():
    from aar_lib import align
    lat = np.linspace(33.0, 33.01, 50)
    lon = np.linspace(-86.0, -85.99, 50)
    clean = pd.DataFrame({"Lat": lat, "Lon": lon})
    bad = clean.copy()
    bad.loc[10, "Lat"] = np.nan
    assert np.isfinite(align.track_length_m(bad))
    assert align.track_length_m(bad) == pytest.approx(align.track_length_m(clean), rel=0.05)
    assert np.isfinite(align.lap_length_m(bad, clean))


# ---- #22

def test_ibt_channels_after_close_raises(tmp_path):
    from test_w9_ibt import write_ibt, session_rows
    from aar_lib import ibt
    p = tmp_path / "testcargt3_test full 2026-01-01 10-00-00.ibt"
    write_ibt(p, session_rows())
    t = ibt.read(p)
    assert t.channels(["Lap"])["Lap"].max() == 4
    t.close()
    with pytest.raises(ValueError, match="closed"):
        t.channels(["Lap"])
