"""W7: sector views instead of corner views, label placement on the track map, coach header layout, lap chart
ticks, consistency card. Synthetic laps only (fake_lap), nothing reads an .ibt."""
import re

import numpy as np
import pytest

from aar_lib import align as al
from aar_lib import compare as cmp
from aar_lib import report
from aar_lib import sectors as sec
from aar_lib import visuals as vz
from aar_lib.session import build_session

from test_w1_compare import fake_lap
from test_w15_report_tips import _html, _result
from test_w6_accuracy import export

STARTS = [0.0, 0.2, 0.55, 0.8]               # four sectors, S1 = 0..0.2 ... S4 = 0.8..1


def _aligned(window=(0.45, 0.55), factor=0.85):
    return al.align(fake_lap(slow_window=window, slow_factor=factor), fake_lap(), 4000, track_length_m=5000.0)


# ---- sector rows

def test_sector_parts_add_up_to_the_stated_gap():
    a = _aligned()
    for gap in (1.234, -0.5, 0.0, 3.3333):
        rows = sec.sector_rows(a, STARTS, gap)
        assert len(rows) == 4
        assert round(sum(r["time_lost_s"] for r in rows), 3) == pytest.approx(round(gap, 3), abs=1e-9)
        assert [r["name"] for r in rows] == ["S1", "S2", "S3", "S4"]


def test_time_lost_lands_in_the_slow_sector():
    rows = sec.sector_rows(_aligned(), STARTS, None)
    worst = max(rows, key=lambda r: r["time_lost_s"])
    assert worst["name"] == "S2" and worst["time_lost_s"] > 0.3          # the slow window 0.45..0.55 is in S2 (0.2..0.55)
    assert worst["start_m"] == pytest.approx(1000.0) and worst["end_m"] == pytest.approx(2750.0)


def test_starts_come_from_the_track_else_equal_parts():
    assert sec.resolve_starts([0.0, 0.137196, 0.630555], 5) == ([0.0, 0.137196, 0.630555], True)
    assert sec.resolve_starts(None, 4) == ([0.0, 0.25, 0.5, 0.75], False)
    assert sec.resolve_starts([], 0)[0] == [0.0, 0.333333, 0.666667]
    assert sec.sector_of(0.9, STARTS) == 4 and sec.sector_of(0.0, STARTS) == 1 and sec.sector_of(0.2, STARTS) == 2


def test_corner_label_names_sector_and_distance_but_keeps_driver_names():
    assert sec.corner_label("C3", 0.6, STARTS, 5000.0) == "S3 (corner at 3000 m)"
    assert sec.corner_label("Corner at 3000 m", 0.6, STARTS, 5000.0) == "S3 (corner at 3000 m)"
    assert sec.corner_label("Hairpin", 0.6, STARTS, 5000.0) == "Hairpin"


# ---- compare output

def _compare(monkeypatch, tmp_path, **kw):
    me, ref = fake_lap(slow_window=(0.45, 0.55)), fake_lap()
    monkeypatch.setattr(cmp, "load_lap", lambda path, lt: me)
    monkeypatch.setattr(cmp, "load_lap_cached", lambda path, lt: ref)
    return cmp.build_compare(tmp_path / "me.csv", tmp_path / "ref.csv", tracks_dir=tmp_path, me_lap_time_s=101.234,
                             ref_lap_time_s=100.0, **kw)


def test_compare_gives_one_card_per_sector_worst_first_and_bars_that_add_up(monkeypatch, tmp_path):
    out = _compare(monkeypatch, tmp_path, sector_starts=STARTS)
    assert [s["name"] for s in out["sectors"]] == ["S1", "S2", "S3", "S4"]
    assert len(out["zooms"]) == 4 and out["zooms"][0]["name"] == "S2"
    lost = [z["time_lost_s"] for z in out["zooms"]]
    assert lost == sorted(lost, reverse=True)
    for z in out["zooms"]:                                  # the zoom covers the sector's own range
        assert min(z["x"]) >= 0 and max(z["x"]) <= z["end_m"] - z["start_m"] + 1
    assert round(sum(b["lost"] for b in out["bars"]), 3) == pytest.approx(out["summary"]["gap_s"], abs=1e-9)
    assert all("S" in r["label"] and "corner at" in r["label"] for r in out["corners"])   # text names sector and distance
    assert {r["name"] for r in out["corners"]} <= {"C1", "C2", "C3"}                      # the key is unchanged


def test_report_shows_sectors_and_no_corner_views(monkeypatch, tmp_path):
    out = _compare(monkeypatch, tmp_path, sector_starts=STARTS)
    html = report.render(tmp_path / "r.html", title="t", compare=out, ref_labels={"long": "the reference"}) \
        .read_text(encoding="utf-8")
    body = html.split("</style>")[1]
    assert 'id="sectors"' in body and "Time lost per sector" in body and "Sector timing" in body
    assert "Corner timing" not in body and "Time lost per corner" not in body and 'id="corners"' not in body
    assert not re.search(r">C\d+<", body)                     # no corner name shown anywhere
    assert re.findall(r'id="zoom\d"', body) == ['id="zoom0"', 'id="zoom1"', 'id="zoom2"']


def test_no_stored_split_points_still_gives_sector_views(monkeypatch, tmp_path):
    out = _compare(monkeypatch, tmp_path, n_sectors=3)
    assert len(out["sectors"]) == 3 and out["sectors_from_track"] is False
    html = report.render(tmp_path / "r.html", title="t", compare=out).read_text(encoding="utf-8")
    assert "cut into equal parts" in html


def test_metrics_only_still_gives_corner_rows_and_sectors(monkeypatch, tmp_path):
    out = _compare(monkeypatch, tmp_path, metrics_only=True, sector_starts=STARTS)
    assert out["corners"] and len(out["sectors"]) == 4


# ---- track map labels

def _map(window=(0.45, 0.55)):
    a = _aligned(window)
    rows = sec.sector_rows(a, [0.0, 0.2, 0.4, 0.6, 0.8], 1.2)
    return a, rows, vz.track_map(a, rows, [])


def _poly(m):
    return np.array([[p[0], p[1]] for p in m["pts"]])


def test_map_has_one_badge_per_sector_at_its_midpoint_and_no_label_boxes():
    # report v14 (W10 part 6.3): numbered badges on the line replace the floating labels
    a, rows, m = _map()
    assert "labels" not in m and len(m["badges"]) == len(rows) == 5 and len(m["starts"]) == 5
    for b, r in zip(m["badges"], rows):
        assert b["name"] == r["name"] and b["lost"] == r["time_lost_s"]
        assert abs(b["dist_m"] - r["lap_pct"] * a["track_length_m"]) < a["track_length_m"] * 0.002
        p = m["pts"][vz.nearest_point(m["pts"], b["dist_m"])]
        assert np.hypot(p[0] - b["x"], p[1] - b["y"]) < 15                # on the line
    for p in m["pts"]:
        assert 0 <= p[0] <= m["w"] and 0 <= p[1] <= m["h"]


def test_map_points_carry_rising_distances_to_the_track_length():
    a, rows, m = _map()
    d = [p[3] for p in m["pts"]]
    assert all(y > x for x, y in zip(d, d[1:]))
    assert d[-1] == pytest.approx(a["track_length_m"] * 0.999, rel=0.002) and d[0] < a["track_length_m"] * 0.01
    assert m["track_length_m"] == pytest.approx(a["track_length_m"], abs=0.1)


def test_map_distance_round_trip_on_a_synthetic_payload():
    pts = [[float(i), 0.0, 0.0, i * 10.0] for i in range(50)]
    assert vz.nearest_point(pts, 123.0) == 12 and vz.nearest_point(pts, 127.0) == 13
    for i in (0, 7, 49):
        assert vz.nearest_point(pts, pts[i][3]) == i


def test_crowded_labels_are_nudged_apart():
    track = np.array([[100.0 + i, 100.0] for i in range(0, 600, 5)])
    labels = [{"x": 300.0 + i * 5, "y": 100.0, "nx": 0.0, "ny": -1.0, "text": f"S{i} +0.10", "lost": 0.1} for i in range(4)]
    out = vz.place_labels(labels, track, (0, 0, 800, 500))
    boxes = [(l["bx"], l["by"], l["bw"], l["bh"]) for l in out]
    for i, p in enumerate(boxes):
        for q in boxes[i + 1:]:
            assert not vz.rects_touch(p, q)
        assert not vz._rect_hits(track, *p, pad=15)


# ---- coach card header

def test_coach_card_header_keeps_each_item_whole_and_zone_on_its_own_row(tmp_path):
    html = _html(tmp_path, tips=_result()).split("</style>")[1]
    cards = re.findall(r'<section class="p card-(?:fix|stop)".*?</section>', html, re.S)
    assert len(cards) == 2
    for c in cards:
        top = re.search(r'<div class="ctop">(.*?)</div>', c, re.S).group(1)
        assert "confidence" in top and "zpill" not in top                    # zone label is not squeezed into this row
        assert re.search(r'<div class="zline"><span class="zpill"', c)
    css = html.split("</style>")[0] if "</style>" in html else ""
    sheet = open(report._TEMPLATES / "report.html.j2", encoding="utf-8").read()
    assert ".ctop{" in sheet and "flex-wrap:wrap" in sheet.split(".ctop{")[1].split("}")[0]
    assert ".ctop > *{white-space:nowrap}" in sheet


# ---- section titles and small text

def test_section_titles_are_bold_and_nothing_is_under_13px():
    sheet = open(report._TEMPLATES / "report.html.j2", encoding="utf-8").read()
    rule = sheet.split(".p > h2,.ph{")[1].split("}")[0]
    assert "font-weight:700" in rule and "font-size:13px" in rule
    for name in ("report.html.j2", "app.html"):
        css = open(report._TEMPLATES / name, encoding="utf-8").read()
        small = re.findall(r"font(?:-size)?:[^;}]*?\b(9|10|11|12)px", css.split("</style>")[0])
        assert small in ([], ["9"]), (name, small)                           # only the 9px glyph inside the (i) icon


# ---- consistency card and lap chart

def _session(tmp_path, laps):
    path = tmp_path / "export.csv"
    d = export(laps)
    d["Started at"] = d["Started at"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    d.to_csv(path, index=False)
    return build_session(path)


def _card(html):
    return re.search(r'<div class="k">Consistency.*?</div></div>', html.split("</style>")[1], re.S).group(0)


def test_consistency_card_shows_all_laps_only_when_it_differs(tmp_path):
    same = _session(tmp_path, [([20.0] * 5, 100.0 + 0.1 * i) for i in range(6)])
    assert same["stats"]["settled_sigma_s"] == pytest.approx(same["stats"]["consistency_sigma_s"])
    assert "all laps" not in _card(_html(tmp_path, session=same))
    warm = _session(tmp_path, [([21.0] * 5, 105.0)] + [([20.0] * 5, 100.0 + 0.1 * i) for i in range(6)])
    assert warm["stats"]["settled_sigma_s"] != pytest.approx(warm["stats"]["consistency_sigma_s"], abs=0.0005)
    assert "all laps" in _card(_html(tmp_path, session=warm))


def test_lap_chart_uses_round_ticks_and_starts_at_the_first_lap_shown():
    js = open(report._TEMPLATES / "report.html.j2", encoding="utf-8").read()
    assert "const step=(rawMax-rawMin)>5?1:0.5" in js and "ticks:{stepSize:step,callback:fmt}" in js
    assert "p.reason!=='out lap'" in js and "min:x0,max:x1" in js


def _gg_compare(ex):
    return {"me": {"lap_time_s": 100.0}, "ref": {"lap_time_s": 99.0, "driver": "x"}, "summary": {"gap_s": 1.0,
            "me_coast_m": 1, "ref_coast_m": 1}, "bars": [], "zooms": [], "sectors": [], "corners": [],
            "trace": {"me_kph": [1], "ref_kph": [1]}, "map": None, "stability": None, "extras": ex,
            "sectors_from_track": True, "ref_kind": "pb"}


def test_friction_circle_panel_shows_the_limit_ring_key_and_bias_from_one_payload(tmp_path):
    import numpy as np
    t = np.linspace(0, 2 * np.pi, 600)
    lat, lon = 2.0 * np.sin(t) * 9.81, 2.0 * np.cos(t) * 9.81
    gg = vz.friction(lat, lon, [(10, 20)])
    ex = {"gg": gg, "tyres": None, "bias": {"me": 57.0, "ref": 56.0}}
    html = report.render(tmp_path / "r.html", title="t", compare=_gg_compare(ex),
                         ref_labels={"short": "Alex"}).read_text(encoding="utf-8")
    panel = html[html.index('id="friction"'):]
    panel = panel[:panel.index("</section>")]
    assert "your limit" in html and "past the limit" in html                 # drawn by the page script
    assert "you 57.0%" in panel and "Alex 56.0%" in panel
    assert f"{gg['peak_brake_g']:.2f} g" in panel


def test_friction_payload_edge_covers_every_point_and_flags_slides():
    import numpy as np
    t = np.linspace(0, 2 * np.pi, 900)
    r = np.full_like(t, 2.4)
    lat, lon = r * np.sin(t) * 9.81, r * np.cos(t) * 9.81
    gg = vz.friction(lat, lon, [(100, 120)])
    pts = np.hypot(gg["lat"], gg["lon"])
    assert gg["edge_g"] >= pts.max() - 1e-9 and gg["edge_g"] % 0.5 == 0
    assert abs(gg["limit_g"] - 2.4) < 0.05
    assert gg["slide_n"] >= 1 and 2 in gg["flag"]
    assert gg["peak_lat_g"] <= gg["limit_g"] + 0.05                            # peaks from the same smoothed signal
    assert len(gg["lat"]) == len(gg["lon"]) == len(gg["flag"])


def test_a_kerb_spike_does_not_set_the_friction_circle_scale():
    import numpy as np
    t = np.linspace(0, 2 * np.pi, 3000)
    lat, lon = 2.0 * np.sin(t) * 9.81, 2.0 * np.cos(t) * 9.81
    lat[1500:1503] = 11.5 * 9.81                                               # one kerb strike, 3 samples
    gg = vz.friction(lat, lon, [])
    assert gg["limit_g"] < 2.2 and gg["edge_g"] <= 3.5 and gg["pinned_n"] >= 1


def test_a_flat_50_percent_brake_bias_is_a_default_and_hidden():
    assert vz.brake_bias([49.98] * 50) is None
    assert vz.brake_bias([56.95] * 50) == 57.0
    assert vz.brake_bias([]) is None
