"""W10 visual fixes (report v14): the one loss colour rule, the coach row layout, the header tiles, few clean laps,
the lap list rows and the time lost tabs. Synthetic sessions only (small CSVs written to tmp_path)."""
import re

import pytest

from aar_lib import insights, report
from test_w6_accuracy import export
from test_w7_sectors import _session
from test_w15_report_tips import _html, _result

S5 = [15.3, 17.5, 11.8, 27.6, 32.6]


def _laps(n, base=0.0):
    return [([s + base + 0.05 * i for s in S5], None) for i in range(n)]


def _body(html):
    return html.split("</style>")[1]


# ---- loss colour rule

@pytest.mark.parametrize("lost,total,tone", [
    (-0.02, 1.0, "gain"), (0.004, 1.0, "neutral"), (-0.004, None, "neutral"),
    (0.05, 1.0, "small"), (0.30, 1.0, "big"), (0.09, 0.2, "small"),       # 45% of the gap but under 0.10 s
    (0.12, 0.4, "big"), (0.29, None, "small"), (0.31, None, "big")])
def test_loss_tone(lost, total, tone):
    assert report.loss_tone(lost, total) == tone


def test_one_loss_tone_feeds_every_loss_colour_class(tmp_path):
    html = _html(tmp_path, tips=_result())
    assert "t-big" in html or "t-small" in html
    assert re.search(r"\.t-gain\{[^}]*\}", html) and re.search(r"\.fl-big\{[^}]*\}", html)


# ---- coach row

def test_follow_through_sits_outside_the_coach_grid(tmp_path):
    html = _body(_html(tmp_path, tips=_result()))
    ft, row = html.index('id="followthrough"'), html.index('class="row r-coach"')
    assert ft < row and html.index('id="coach"') < row
    grid = html[row:html.index("</div>", html.index('id="summary"'))]
    assert "card-ft" not in grid


@pytest.mark.parametrize("drop_stop", [False, True])
def test_coach_row_has_one_column_per_card(tmp_path, drop_stop):
    res = _result()
    if drop_stop:
        res["stop"] = None
    html = _body(_html(tmp_path, tips=res))
    row = html[html.index('class="row r-coach"'):]
    cards = int(re.search(r'--n:(\d+)', row[:200]).group(1))
    shown = row[:row.index('id="summary"')].count('<section class="p')      # the summary card is the last one
    assert cards == shown == len(report.tips_view(res)["more"]) + 1           # no empty grid tracks


def test_no_next_session_card_and_the_coach_credit_only_names_a_model(tmp_path):
    html = _html(tmp_path, tips=_result(), coach={"source": "rules"})
    assert "card-next" not in html and "Coach: written by" not in html
    html = _html(tmp_path, tips=_result(), coach={"source": "rules, worded by qwen2.5:14b"})
    assert "Coach: written by qwen2.5:14b." in html


def test_action_only_titles_and_stop_place_list():
    assert report.action_only("brake 10 m later into Turn 1", "Turn 1") == "brake 10 m later"
    assert report.action_only("carry more speed at S2 zone 1 (2990 m)", "S2 zone 1 (2990 m)") == "carry more speed"


# ---- header

def test_header_has_two_big_numbers_and_four_tiles(tmp_path):
    sess = _session(tmp_path, _laps(6))
    html = _body(report.render(tmp_path / "r.html", title="t", session=sess).read_text(encoding="utf-8"))
    head = html[html.index('<header class="hd">'):html.index("</header>")]
    assert head.count('class="tile"') == 4
    for k in ("Theoretical", "Avg best 5", "Consistency σ", "Laps"):
        assert k in head
    assert "best lap vs" not in head.lower()
    assert "Best lap, lap " in head


# ---- few clean laps

def test_one_clean_lap_shows_dashes_and_asks_for_three(tmp_path):
    sess = _session(tmp_path, _laps(1))
    assert sess["stats"]["valid_clean_laps"] == 1
    ins = insights.build(sess, {}, min_clean_laps=3)
    assert not any(it["kind"] == "consistency" for it in ins["items"])
    assert ins["focus"]["title"] == "Drive 3 clean laps"
    html = _body(report.render(tmp_path / "r.html", title="t", session=sess, insights=ins).read_text(encoding="utf-8"))
    assert html.count("needs 3 clean laps") >= 4                             # two tiles, two KPI cards
    assert "Run 1, 1 lap<" in html or "Run 1, 1 lap," in html
    assert "1 laps" not in html
    assert "Typical sectors need 3 clean laps." in html
    assert 'id="typical"' not in html and "Gap per lap" not in html


def test_three_clean_laps_show_the_numbers(tmp_path):
    sess = _session(tmp_path, _laps(3))
    html = _body(report.render(tmp_path / "r.html", title="t", session=sess).read_text(encoding="utf-8"))
    assert "needs 3 clean laps" not in html and "Gap per lap" in html


def test_a_session_with_no_valid_lap_renders_one_line_per_panel(tmp_path):
    html = report.render(tmp_path / "r.html", title="t", session=None,
                         session_empty="no valid lap").read_text(encoding="utf-8")
    assert "No valid lap this session (no valid lap)" in html
    assert "Sector times start with your first clean lap." in html


# ---- lap rows (gap per lap tab)

def test_lap_rows_give_every_lap_one_row_and_a_reason_when_left_out(tmp_path):
    laps = _laps(5)
    laps[2] = ([s + 9 for s in S5], None)                                    # far off the pace: excluded as slow
    sess = _session(tmp_path, laps)
    lr = report.lap_rows(sess, 3)
    labels = [r["label"] for r in lr["rows"]]
    assert len(labels) == len(set(labels)) == 5
    out = [r for r in lr["rows"] if r["kind"] == "excluded"]
    assert out and all(r["short"] for r in out)
    assert sum(r["kind"] == "best" for r in lr["rows"]) == 1
    assert all(r["gap"] >= 0 for r in lr["rows"] if r["gap"] is not None)


def test_short_reasons():
    assert report.short_reason("pit in lap") == "pit in"
    assert report.short_reason("start lap") == "start"
    assert report.short_reason("slower than 107% of best") == "slow"


# ---- time lost tabs

def _compare(bars, gap):
    return {"me": {"lap_time_s": 100.0 + gap}, "ref": {"lap_time_s": 100.0, "driver": "x"},
            "summary": {"gap_s": gap, "me_coast_m": 1, "ref_coast_m": 1}, "bars": bars, "zooms": [], "sectors": [],
            "corners": [], "trace": {"me_kph": [1], "ref_kph": [1]}, "map": None, "stability": None, "extras": None,
            "sectors_from_track": True, "ref_kind": "pb", "track_length_m": 3000}


def test_time_lost_tabs_are_real_tabs_and_all_add_up_to_the_gap(tmp_path):
    bars = [{"name": f"S{i + 1}", "lost": v, "start_m": 1000 * i, "end_m": 1000 * (i + 1)}
            for i, v in enumerate([0.30, -0.05, 0.25])]
    html = _body(report.render(tmp_path / "r.html", title="t", compare=_compare(bars, 0.50)).read_text(encoding="utf-8"))
    lost = html[html.index('id="lost"'):html.index("</section>", html.index('id="lost"'))]
    assert lost.count('role="tab"') == 3 and 'data-key="aar.lostTab"' in lost
    assert lost.count('role="tabpanel"') == 3
    ranked = lost[lost.index('id="pan-lr"'):lost.index('id="pan-ll"')]
    vals = [float(x) for x in re.findall(r'class="v t-\w+">([+-][\d.]+)s', ranked)]
    assert sum(vals) == pytest.approx(0.50)
    strip = lost[lost.index('id="pan-ll"'):]
    vals = [float(x) for x in re.findall(r'<span class="t-\w+">([+-][\d.]+)</span>', strip)]
    assert sum(vals) == pytest.approx(0.50)
    assert "+0.500s, the gap at the line" in lost
    assert "try{localStorage" in html


def test_lap_chart_tabs_use_their_own_storage_key(tmp_path):
    sess = _session(tmp_path, _laps(4))
    html = _body(report.render(tmp_path / "r.html", title="t", session=sess).read_text(encoding="utf-8"))
    assert 'data-key="aar.lapsTab"' in html and "By stint" in html and "Gap per lap" in html
    assert "Gap to your best" not in html or "Gap to your best lap." in html


def test_a_session_with_zero_clean_laps_renders(tmp_path):
    from aar_lib.session import build_session
    d = export(_laps(4))
    d["Clean"] = 0                                                           # every lap had an off track
    d["Started at"] = d["Started at"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    path = tmp_path / "export.csv"
    d.to_csv(path, index=False)
    sess = build_session(path)
    assert sess["stats"]["valid_clean_laps"] == 0
    ins = insights.build(sess, {}, min_clean_laps=3)
    html = _body(report.render(tmp_path / "r.html", title="t", session=sess, insights=ins).read_text(encoding="utf-8"))
    assert "needs 3 clean laps" in html and "No clean laps this session" in html
