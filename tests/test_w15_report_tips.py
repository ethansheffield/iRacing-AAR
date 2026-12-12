"""Report wiring of the braking tips (braking suite task 7): coach row, Braking panel, no-pick line, version.
Synthetic zone dicts and tips results only; nothing reads an .ibt."""
import re

import pytest

from markupsafe import escape

from aar_lib import report, tips
from test_w14_tips import OWN, _early, _laps, _ref, _summary

NOTE = "Track was 13 C hotter than your reference lap, so treat brake point distances as a guide."
LINE = ("Last time: brake 12 m later into Turn 1. This session you moved 6 m toward the target and gained 0.05 s a "
        "lap. Keep going.")
DASHES = (chr(0x2014), chr(0x2013))


def _in(text, html) -> bool:
    """Text as the autoescaped template writes it (apostrophes become &#39;)."""
    return str(escape(text)) in html


def _result():
    """A real tips.pick FIX on S1Z1 (brake point 10 m early, 0.18 s), a hand-made STOP on S2Z1, one
    follow-through line and the temp note on both cards."""
    s = _summary(_laps(per_lap=lambda i: [_early(i, loss_entry_s=0.08), _early(i, "S2Z1", 3000.0)]),
                 [_ref(), _ref("S2Z1", 3000.0)],
                 labels={"S1Z1": "Turn 1", "S2Z1": "S2 zone 1 (2990 m)"},
                 reconciliation={f"S9R1L{i}": {"lap_gap_s": 0.40 + 0.01 * i} for i in range(5)})
    res = tips.pick(None, None, {"lap_id": "R", "lap_time_s": 99.5}, s, [], conditions=OWN)
    assert res["fix"] and res["fix"]["metric"] == "brake_point" and res["fix"]["zone_id"] == "S1Z1"
    res["fix"]["note"] = NOTE
    res["stop"] = dict(res["fix"], role="STOP", metric="scatter", zone_id="S2Z1", label="S2 zone 1 (2990 m)",
                       text="Against your Dec 10 PB at 31 C. S2 zone 1 (2990 m): your brake point moves around by "
                            "11 m from lap to lap. Next session, pick one marker and use it every lap. The next "
                            "report checks that the spread is under 8 m.",
                       short="use one brake marker every lap at S2 zone 1 (2990 m)", confidence="medium",
                       reasons=["only 4 clean laps"], evidence=[])
    res["lines"] = [LINE]
    res["follow_through"] = [{"line": LINE}]
    res["zones_summary"] = s
    return res


def _html(tmp_path, **kw):
    return report.render(tmp_path / "r.html", title="t", **kw).read_text(encoding="utf-8")


def _panel(html):
    p = html[html.index('id="braking"'):]
    return p[:p.index("</section>")]


def test_version_is_14():
    assert report.REPORT_VERSION == 15


def test_report_renders_tips_cards_follow_through_note_and_panel(tmp_path):
    coach = {"fix": {"corner": "C9", "title": "Old coach fix", "text": "old coach text"},
             "stop": {"title": "Old coach stop", "text": "old stop text"}}
    html = _html(tmp_path, tips=_result(), coach=coach)
    # follow-through line first, then FIX and STOP, replacing the old coach cards
    assert html.index(LINE) < html.index('class="p card-fix"') < html.index('class="p card-stop"')
    assert "Old coach fix" not in html and "Old coach stop" not in html
    assert "high confidence" in html and "medium confidence" in html
    assert "Brake 10 m later into Turn 1" in html
    assert html.count(NOTE) == 2
    assert "Why this tip" in html and "only 4 clean laps" in html
    # Braking panel: one row per zone, footer with the zones total against the median clean lap gap
    panel = _panel(html)
    assert "Turn 1" in panel and "S2 zone 1 (2990 m)" in panel
    assert panel.count("<tr") == 3
    assert panel.index("Turn 1") < panel.index("S2 zone 1 (2990 m)")      # sorted by loss: 0.18 s before 0.15 s
    assert "-10 m" in panel and "100%" in panel
    assert "Zones total +0.33s against the +0.42s gap of the median clean lap vs" in panel
    assert "brakingReason" not in panel                                     # there is a pick, so no reason line
    for key in ("brake_point", "peak", "rise_time", "release", "trail_overlap", "abs_share", "braking_loss",
                "entry_loss", "repeat_share", "confidence", "follow_through"):
        assert _in(report.GLOSSARY[key], html)
    assert not any(d in html for d in DASHES)


def test_skipped_metric_shows_a_dash_with_the_reason_on_hover(tmp_path):
    panel = _panel(_html(tmp_path, tips=_result()))
    # ABS share is not measured on these laps: a dash plus an (i) carrying the reason
    assert re.search(r'<span class="sub">--</span><span class="info"[^>]*data-tip="not measured on these laps"',
                     panel)


def test_no_pick_shows_one_line_reason_and_keeps_the_old_coach_when_the_coach_rules_did_not_run(tmp_path):
    s = _summary(_laps(), [_ref()])
    res = tips.pick(None, None, {"lap_id": "R", "lap_time_s": 99.5}, s, None, conditions=OWN)
    res["zones_summary"] = s
    assert res["fix"] is None and res["stop"] is None and not res["coach_ran"]
    coach = {"fix": {"corner": "C9", "flag_id": "coasting", "title": "Old coach fix", "text": "old coach text"}}
    html = _html(tmp_path, tips=res, coach=coach)
    assert "Old coach fix" in html                    # the 60% rule could not be checked, so the card stays
    assert report.NO_PICK_LINE in html and 'id="brakingReason"' in html


def test_gone_ibt_gives_one_line_and_no_rows(tmp_path):
    why = "the session's .ibt file is no longer on disk"
    res = tips.pick(None, None, {"lap_id": "R"}, {"skip_reason": why}, [], conditions=OWN)
    html = _html(tmp_path, tips=res)
    assert _in(f"No braking analysis this session: {why}.", html)
    assert "<table>" not in _panel(html)


def test_not_enough_laps_line(tmp_path):
    s = _summary(_laps(n=2), [_ref()], laps_needed=1)
    res = tips.pick(None, None, {"lap_id": "R"}, s, [], conditions=OWN)
    res["zones_summary"] = s
    assert "Corner tips need at least 3 clean laps; this session has 2." in _html(tmp_path, tips=res)


def test_no_tips_at_all_renders_without_panel(tmp_path):
    html = _html(tmp_path, tips=None)
    assert 'id="braking"' not in html and "card-ft" not in html.split("</style>")[1]


def test_tip_zone_maps_to_the_sector_zoom_holding_its_corner():
    s = _summary(_laps(), [_ref()])                           # no anchors: ref min-speed point 1250 m of 5000 m
    zooms = [{"name": "S3", "start_pct": 0.5, "end_pct": 1.0}, {"name": "S1", "start_pct": 0.0, "end_pct": 0.3}]
    assert report.tip_zoom_index("S1Z1", s, zooms) == 1       # 1250 / 5000 = 0.25 is in S1
    assert report.tip_zoom_index("S1Z1", s, [zooms[0]]) is None
    s["anchors"] = [{"zone_id": "S1Z1", "lap_pct": 0.59}]     # the corner map anchor wins
    assert report.tip_zoom_index("S1Z1", s, zooms) == 0


def test_a_broken_tips_result_never_stops_the_report(tmp_path):
    html = _html(tmp_path, tips={"fix": None, "stop": None, "reason": None, "zones_summary": {"metrics": 5}})
    assert "Braking tips could not be built this time" in html


def _hero(html):
    """The coach hero (report v14): the one thing to work on next session; there is no separate Next session card."""
    p = html[html.index('id="coach"'):]
    return p[:p.index("</section>")]


def test_hero_is_the_braking_fix_with_its_next_session_target(tmp_path):
    coach = {"focus": {"title": "Next session: Make your best S5 your normal S5", "text": "old focus text"}}
    html = _html(tmp_path, tips=_result(), coach=coach)
    hero = _hero(html)
    assert 'class="p card-fix"' in html[html.index('id="coach"') - 40:html.index('id="coach"')]
    assert "Brake 10 m later into Turn 1" in hero
    assert "Brake on at 1000 m from the line" in hero
    assert "Make your best S5" not in html and "old focus text" not in html
    assert 'card-next' not in html


def test_without_a_braking_tip_the_old_next_session_pick_becomes_the_hero(tmp_path):
    res = _result()
    res["fix"] = res["stop"] = None
    res["coach_ran"] = False
    coach = {"focus": {"title": "Next session: Make your best S5 your normal S5", "text": "old focus text"}}
    assert "Make your best S5 your normal S5" in _hero(_html(tmp_path, tips=res, coach=coach))


def test_the_cards_under_the_hero_never_repeat_it(tmp_path):
    html = _html(tmp_path, tips=_result())
    row = html[html.index('class="row r-coach"'):html.index('id="summary"')]
    hero = _hero(html)
    assert "Turn 1" in hero and "Turn 1" not in row                      # the FIX zone shows once
    assert "S2 zone 1 (2990 m)" in row                                  # the STOP comes next
    titles = re.findall(r"<h3[^>]*>(.*?)</h3>", html)
    assert len(titles) == len(set(titles))


def test_no_pick_hides_old_coach_cards_that_fail_the_60_percent_rule(tmp_path):
    from test_w14_tips import _coach_laps
    s = _summary(_laps(), [_ref()])
    held = tips.coach_candidates(_coach_laps("coasting", "C2", "S2Z1", 0.01))          # every lap, tiny loss
    once = tips.coach_candidates({f"S9R1L{i}": {"flags": [], "compared": {"C9": "S1Z1"}} for i in range(4)}
                                 | _coach_laps("overbraking", "C9", "S1Z1", 0.3, n=1))   # 1 of 4 laps
    res = tips.pick(None, None, {"lap_id": "R", "lap_time_s": 99.5}, s, held + once, conditions=OWN)
    res["zones_summary"] = s
    assert res["fix"] is None and res["stop"] is None and res["coach_ran"]
    fails = {"fix": {"corner": "C9", "flag_id": "overbraking", "title": "Old coach fix", "text": "old coach text"},
             "stop": {"flag_id": "overbraking", "corners": ["C9"], "title": "Old coach stop", "text": "old stop"},
             "focus": {"title": "Next session: old focus", "text": "old focus text"}}
    html = _html(tmp_path, tips=res, coach=fails)
    assert "Old coach fix" not in html and "Old coach stop" not in html and "old focus text" not in html
    coach_row = html[html.index('class="row r-coach"'):html.index('id="summary"')]
    assert report.NO_PICK_LINE in coach_row
    passes = dict(fails, fix={"corner": "C2", "flag_id": "coasting", "title": "Old coach fix", "text": "old"})
    html = _html(tmp_path, tips=res, coach=passes)
    assert "Old coach fix" in html and "Old coach stop" not in html


def _with_straight(lap_has_it):
    from test_w14_tips import _z
    laps = _laps(per_lap=lambda i: [_early(i)] + ([_z("Z1340", 1344.0, tip_eligible=False, loss_brake_s=0.08,
                                                       loss_entry_s=0.04)] if lap_has_it(i) else []))
    s = _summary(laps, [_ref()], labels={"S1Z1": "Turn 1", "Z1340": "Braking on a straight at 1344 m"})
    res = tips.pick(None, None, {"lap_id": "R", "lap_time_s": 99.5}, s, [], conditions=OWN)
    res["zones_summary"] = s
    return res


def test_a_one_lap_straight_zone_is_not_shown_or_counted():
    v = report.tips_view(_with_straight(lambda i: i == 3))            # 1 of 5 clean laps
    assert [r["zone_id"] for r in v["rows"]] == ["S1Z1"]
    assert v["zones_s"] == pytest.approx(0.15)                          # the straight's 0.12 s is not added
    assert report.straight_zone_shown("Z1340", 1, 5) is False
    assert report.straight_zone_shown("S1Z1", 1, 5) is True             # corner zones always show


def test_a_straight_zone_on_most_laps_is_shown_and_counted():
    v = report.tips_view(_with_straight(lambda i: i != 0))            # 4 of 5 clean laps
    assert {r["zone_id"] for r in v["rows"]} == {"S1Z1", "Z1340"}
    assert v["zones_s"] == pytest.approx(0.15 + 0.12)
