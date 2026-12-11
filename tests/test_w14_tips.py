"""Ranking, confidence, wording and follow-through of braking tips (task 6). Synthetic zone dicts only."""
import re

import pytest

from aar_lib import braking as bk
from aar_lib import coach, db, tips

L = 5000.0
OWN = {"ref_kind": "own", "ref_id": "R", "ref_label": "your Dec 10 PB", "ref_noun": "your PB", "ref_pos": "your PB's",
       "ref_temp_c": 31.0, "own_temp_c": 30.0, "own_wetness": None, "ref_wetness": None, "ref_lap_s": 99.5,
       "skip": None}
G61 = dict(OWN, ref_kind="g61", ref_label="Soren Broby's lap", ref_noun="Soren Broby", ref_pos="Soren Broby's",
           ref_temp_c=None, own_fuel_l=60.0, ref_fuel_l=None)


def _z(zone="S1Z1", at=1000.0, **kw):
    """One lap's zone with metric values, as braking.lap_metrics and zone_losses leave it."""
    z = {"zone_id": zone, "tip_eligible": True, "brake_on_m": at, "brake_off_m": at + 150, "min_speed_m": at + 250,
         "min_speed_kph": 80.0, "loss_brake_s": 0.1, "loss_entry_s": 0.05, "rise_s": 0.3, "peak": 0.8,
         "peak_unit": "brake", "plateau_m": 100.0, "release_m": 30.0, "cliff": 0, "turn_in_m": at + 140,
         "overlap_m": 30.0, "brake_off_to_min_m": 100.0, "abs_share": None, "abs_cut_mean": None, "decel_mean": 10.0,
         "decel_bands": {"100": {"decel": 10.0, "m": 50.0}}, "decel_source": "LongAccel", "lockup_flag": 0,
         "lockup_method": "wheel_speed", "skips": {}}
    z.update(kw)
    return z


def _ref(zone="S1Z1", at=1000.0, **kw):
    return _z(zone, at, loss_brake_s=None, loss_entry_s=None, **kw)


def _summary(laps: dict, ref_zones: list, **kw) -> dict:
    s = {"metrics": bk.summarise_metrics(laps, ref_zones), "zones": laps, "ref_zones": ref_zones, "labels": {},
         "clean_count": len(laps), "clean_laps": list(laps), "laps_needed": 0, "settled_median_s": 100.0,
         "track_length_m": L, "skip_reason": None}
    s.update(kw)
    return s


def _laps(n=5, per_lap=None, **kw):
    """n clean laps; per_lap(i) returns a list of zone dicts for lap i, else one default S1Z1 zone with kw."""
    return {f"S9R1L{i}": (per_lap(i) if per_lap else [_z(**kw)]) for i in range(n)}


def _early(i, zone="S1Z1", at=1000.0, **kw):
    """Brake point 10 m before the reference (990 / 991 so the lap-to-lap SD is small)."""
    return _z(zone, at, brake_on_m=at - 10 + (i % 2), **kw)


def _pick(summary, cands=None, cond=OWN, con=None, session=None, **kw):
    return tips.pick(con, session, {"lap_id": "R", "lap_time_s": 99.5}, summary, cands or [], conditions=cond, **kw)


def _cand(res, cid, zone="S1Z1"):
    return next(c for c in res["candidates"] if c["id"] == cid and c["zone_id"] == zone)


# ---------------------------------------------------------------- ranking

def test_root_cause_priority_picks_brake_point_over_rise_time():
    s = _summary(_laps(per_lap=lambda i: [_early(i, rise_s=0.5)]), [_ref()])
    res = _pick(s)
    assert res["fix"]["metric"] == "brake_point"
    rise = _cand(res, "rise_time")
    assert not rise["kept"] and "evidence for brake_point" in rise["why"]
    assert any("rise time" in e for e in res["fix"]["evidence"])


def test_candidate_scoring_under_005_s_is_dropped():
    # brake point holds on 3 of 5 laps (repeat share 0.6) with 0.06 s a lap: score 0.036 s
    s = _summary(_laps(per_lap=lambda i: [_z(brake_on_m=990.0 if i < 3 else 1000.0, loss_brake_s=0.04,
                                               loss_entry_s=0.02)]), [_ref()])
    res = _pick(s)
    bp = _cand(res, "brake_point")
    assert not bp["kept"] and "under 0.05" in bp["why"]
    assert res["fix"] is None


def test_scores_within_002_s_tie_to_the_zone_before_the_longer_straight():
    # S1Z1 scores 0.16, S2Z1 0.15; S2Z1 leads onto the longer straight (2750 m against 1750 m)
    s = _summary(_laps(per_lap=lambda i: [_early(i, loss_entry_s=0.06), _early(i, "S2Z1", 3000.0)]),
                 [_ref(), _ref("S2Z1", 3000.0)])
    res = _pick(s)
    assert _cand(res, "brake_point")["score"] > _cand(res, "brake_point", "S2Z1")["score"]
    assert res["fix"]["zone_id"] == "S2Z1"


def test_no_candidates_gives_no_pick():
    res = _pick(_summary(_laps(), [_ref()]))
    assert res["fix"] is None and res["stop"] is None and res["reason"] == "no candidate qualifies"


def _coach_laps(flag, corner, zone, sev, n=5, text="60m with no pedal input vs 20m for the reference. Go from brake "
                                                   "straight to throttle."):
    return {f"S9R1L{i}": {"flags": [coach.Flag(flag, corner, sev, {"corner": corner}, text)],
                          "compared": {corner: zone}} for i in range(n)}


def test_coach_coasting_with_more_seconds_beats_a_braking_candidate():
    s = _summary(_laps(per_lap=lambda i: [_early(i)]), [_ref()])            # brake point: 0.15 s
    cands = tips.coach_candidates(_coach_laps("coasting", "C2", "S2Z1", 0.4))
    res = _pick(s, cands)
    assert res["fix"]["metric"] == "coach:coasting" and res["fix"]["seconds"] == pytest.approx(0.4)
    assert res["fix"]["text"].startswith("Against your Dec 10 PB at 31 C. S2 zone 1: ")
    assert "for your PB" in res["fix"]["text"]
    assert _cand(res, "brake_point")["kept"]


def test_coach_overbraking_is_dropped_where_metric_3_is_evaluable():
    s = _summary(_laps(), [_ref()])
    cands = tips.coach_candidates(_coach_laps("overbraking", "C1", "S1Z1", 0.3, text="Peak brake 90% vs 70%."))
    res = _pick(s, cands)
    c = _cand(res, "coach:overbraking")
    assert not c["kept"] and "metric 3" in c["why"]


def test_coach_flag_at_an_unmapped_corner_is_not_a_tip():
    cands = tips.coach_candidates(_coach_laps("coasting", "Corner at 1200 m", None, 0.4))
    res = _pick(_summary(_laps(), [_ref()]), cands)
    c = res["candidates"][0]
    assert c["zone_id"] == "Corner at 1200 m" and not c["kept"] and "no corner map id" in c["why"]


def test_net_loss_cap(monkeypatch):
    s = _summary(_laps(per_lap=lambda i: [_early(i, loss_net_s=0.08)]), [_ref()])
    res = _pick(s)
    bp = _cand(res, "brake_point")
    assert bp["phase_s"] == pytest.approx(0.15) and bp["net_s"] == pytest.approx(0.08)
    assert bp["seconds"] == pytest.approx(0.08) and bp["capped"]
    monkeypatch.setattr(tips, "NET_LOSS_CAP", False)
    bp = _cand(_pick(s), "brake_point")
    assert bp["seconds"] == pytest.approx(0.15) and not bp["capped"]
    monkeypatch.setattr(tips, "NET_LOSS_CAP", True)
    won_back = _summary(_laps(per_lap=lambda i: [_early(i, loss_net_s=-0.1)]), [_ref()])
    bp = _cand(_pick(won_back), "brake_point")
    assert bp["seconds"] == 0.0 and not bp["kept"]


def test_net_loss_from_the_sample_clocks_runs_to_the_exit():
    import numpy as np
    d = np.arange(int(L) + 1, dtype=float)
    ref_clock = d / 50.0
    own = np.where(d < 1250, d / 49.0, 1250 / 49.0 + (d - 1250) / 51.0)      # slower to the apex, faster after
    laps = {"S9R1L0": [_z()]}
    s = {"zones": laps, "_clocks": {"dist": d, "ref": ref_clock, "own": {"S9R1L0": own}}}
    net = tips.zone_losses(s)["S1Z1"]["net"]
    expect = (1250 / 49 + 200 / 51 - 1000 / 49) - 450 / 50
    assert net == pytest.approx(expect, abs=1e-6)


# ---------------------------------------------------------------- confidence

def test_a_big_track_temp_gap_never_skips_the_reference_or_changes_scores():
    s = _summary(_laps(per_lap=lambda i: [_early(i)]), [_ref()])
    near = _pick(s)
    hot = _pick(s, cond=dict(OWN, own_temp_c=44.0))                  # 13 C hotter than the 31 C reference
    assert hot["fix"] is not None and hot["reason"] is None
    assert hot["fix"]["score"] == near["fix"]["score"] and hot["fix"]["confidence"] == near["fix"]["confidence"]
    assert hot["fix"]["text"] == near["fix"]["text"]
    assert not hasattr(tips, "similar_conditions_ref") and not hasattr(tips, "TEMP_DIFF_C")


def test_temp_note_only_when_more_than_10_c_apart():
    assert tips.temp_note(dict(OWN, own_temp_c=36.1, ref_temp_c=23.3)) == (
        "Track was 13 C hotter than your reference lap, so treat brake point distances as a guide.")
    assert tips.temp_note(dict(OWN, own_temp_c=20.0, ref_temp_c=32.0)) == (
        "Track was 12 C colder than your reference lap, so treat brake point distances as a guide.")
    assert tips.temp_note(dict(OWN, own_temp_c=40.0, ref_temp_c=31.0)) is None          # 9 C: no line
    assert tips.temp_note(dict(OWN, own_temp_c=41.0, ref_temp_c=31.0)) is None          # exactly 10 C: no line
    assert tips.temp_note(G61) is None                                                   # temp unknown
    s = _summary(_laps(per_lap=lambda i: [_early(i)]), [_ref()])
    assert _pick(s, cond=dict(OWN, own_temp_c=44.0))["fix"]["note"].startswith("Track was 13 C hotter")
    assert _pick(s)["fix"]["note"] is None


def test_only_a_wetness_difference_skips_the_reference():
    assert tips.wetness_differs(0, 2) == "the track wetness was different"
    assert tips.wetness_differs(1, 1) is None and tips.wetness_differs(None, 2) is None
    s = _summary(_laps(per_lap=lambda i: [_early(i)]), [_ref()])
    res = _pick(s, cond=dict(OWN, skip="the track wetness was different"))
    assert res["fix"] is None and res["candidates"] == []
    assert res["reason"] == "No braking tips this session: the track wetness was different on your Dec 10 PB."


def test_unknown_fuel_drops_brake_point_tips_only():
    known_temp = dict(G61, ref_temp_c=30.0)
    assert tips.confidence({"id": "brake_point"}, known_temp, 10)[0] == "medium"
    assert tips.confidence({"id": "rise_time"}, known_temp, 10)[0] == "high"
    lvl, why = tips.confidence({"id": "brake_point"}, dict(known_temp, ref_fuel_l=40.0), 10)
    assert lvl == "medium" and any("fuel loads 20 l apart" in w for w in why)
    assert tips.confidence({"id": "brake_point"}, dict(known_temp, ref_fuel_l=55.0), 10)[0] == "high"


def test_setup_check_drops_brake_point_tips():
    c = dict(G61, ref_temp_c=30.0, ref_fuel_l=60.0, top_speed_own_kph=270.0, top_speed_ref_kph=280.0)
    assert tips.confidence({"id": "brake_point"}, c, 10)[0] == "medium"
    assert tips.confidence({"id": "rise_time"}, c, 10)[0] == "high"


def test_three_clean_laps_drop_a_level_and_own_pb_skips_fuel_and_setup():
    assert tips.confidence({"id": "rise_time"}, OWN, 3)[0] == "medium"
    assert tips.confidence({"id": "rise_time"}, OWN, 5)[0] == "high"
    assert tips.confidence({"id": "brake_point"}, dict(OWN, top_speed_own_kph=250.0, top_speed_ref_kph=280.0),
                           10)[0] == "high"


def test_garage61_reference_says_temp_unknown_without_a_confidence_drop():
    lvl, why = tips.confidence({"id": "rise_time"}, G61, 10)
    assert lvl == "high" and not any("temp" in w for w in why)
    assert tips.confidence({"id": "brake_point"}, G61, 10)[0] == "medium"       # fuel unknown only
    s = _summary(_laps(per_lap=lambda i: [_early(i)]), [_ref()])
    res = _pick(s, cond=G61)
    assert res["fix"]["text"].startswith("Against Soren Broby's lap, track temp unknown. ")
    assert res["fix"]["confidence"] == "medium" and "before Soren Broby" in res["fix"]["text"]
    assert res["fix"]["note"] is None


def test_lockup_proxy_is_always_low():
    assert tips.confidence({"id": "lockup", "proxy": True}, OWN, 10)[0] == "low"
    assert tips.confidence({"id": "lockup", "proxy": False}, OWN, 10)[0] == "high"


def test_delta_inside_own_sd_is_not_a_tip():
    rises = [0.1, 0.9, 0.1, 0.9, 0.5]                    # median 0.5 against 0.3, SD 0.4
    s = _summary(_laps(per_lap=lambda i: [_z(rise_s=rises[i])]), [_ref()])
    c = _cand(_pick(s), "rise_time")
    assert not c["kept"] and "lap-to-lap SD" in c["why"]


def test_much_faster_reference_sets_the_target_halfway():
    s = _summary(_laps(per_lap=lambda i: [_z(brake_on_m=980.0 + (i % 2))]), [_ref()], settled_median_s=104.0)
    res = _pick(s)
    assert res["conditions"]["halfway"]
    assert res["fix"]["target_value"] == pytest.approx(990.0, abs=0.6)
    assert "start braking 10 m later" in res["fix"]["text"] and "20 m before your PB" in res["fix"]["text"]


# ---------------------------------------------------------------- wording

def test_high_is_an_instruction_and_medium_is_something_to_try():
    high = _pick(_summary(_laps(per_lap=lambda i: [_early(i)]), [_ref()]))["fix"]
    assert high["confidence"] == "high"
    assert "Next session, start braking 10 m later with the same pressure." in high["text"]
    med = _pick(_summary(_laps(3, per_lap=lambda i: [_early(i)]), [_ref()]))["fix"]
    assert med["confidence"] == "medium"
    assert "Next session, try braking about 10 m later" in med["text"]
    assert med["text"].startswith("Against your Dec 10 PB at 31 C. ")


def test_fewer_than_three_clean_laps_gives_the_laps_line():
    res = _pick(_summary(_laps(2, per_lap=lambda i: [_early(i)]), [_ref()], laps_needed=1))
    assert res["fix"] is None and res["reason"] == "Corner tips need at least 3 clean laps; this session has 2."


SAMPLE = {"corner": "S2 zone 1 (808 m)", "d": "12", "t": "12", "k": "6", "s": "0.31", "own": "0.40", "refv": "0.25",
          "ref": "your PB", "ref_pos": "your PB's", "share": "60", "p": "80%", "m": "20", "sd": "11", "n": "3",
          "laps": "8", "tgt": "25", "tol": "5", "lim": "30"}


def _full_sentences(text):
    assert not re.search(r"[{}]", text), text
    assert "\u2013" not in text and "\u2014" not in text, text
    assert text.endswith("."), text
    for sent in re.split(r"(?<=\.)\s+", text):
        assert sent[0].isupper(), (sent, text)


def test_every_template_renders_with_no_braces_no_dashes_and_full_sentences():
    against = tips.fill(tips.AGAINST, {"ref_label": "your Dec 10 PB", "temp": "31"})
    for variant in tips.TEMPLATES:
        for level in ("high", "medium", "low"):
            text, short = tips.tip_text(variant, SAMPLE, level, against)
            _full_sentences(text)
            assert short and not re.search(r"[{}\u2013\u2014]", short)
    _full_sentences(tips.fill(tips.AGAINST_NO_TEMP, {"ref_label": "Soren Broby's lap"}))
    for key, tpl in tips.FOLLOW.items():
        _full_sentences(tips.fill(tpl, {"short": "brake 12 m later into S2 zone 1 (808 m)", "s": "0.12",
                                        "moved": "6 m", "why": "only 2 clean laps, and a verdict needs 3"}))
    _full_sentences(tips.fill(tips.COACH_CHECK, {"lim": "40"}))
    for why in (tips.fill(tips.NOT_JUDGED_LAPS, {"n": 2, "s": "s", "need": 3}),
                tips.fill(tips.NOT_JUDGED_COACH, {"why": "the track wetness was different"}),
                tips.NOT_JUDGED_PEAK, tips.NOT_JUDGED_DIRECTION, tips.COACH_PEDAL_SKIP):
        assert not re.search(r"[{}\u2013\u2014]", why), why
    _full_sentences(tips.fill(tips.NOT_ENOUGH_LAPS, {"n": 2}))
    _full_sentences(tips.fill(tips.REF_SKIPPED, {"why": "the track wetness was different"}))
    _full_sentences(tips.fill(tips.TEMP_NOTE, {"d": "13", "warmer": "hotter"}))
    _full_sentences(tips.TRY_SUFFIX.format(level="medium"))


def test_dashes_in_a_corner_name_are_replaced():
    text, _ = tips.tip_text("scatter", dict(SAMPLE, corner="Bus Stop \u2013 entry"), "high", "Against x.")
    assert "\u2013" not in text


def test_pick_never_raises():
    res = tips.pick(None, None, None, None, None, conditions=None)
    assert res["fix"] is None


# ---------------------------------------------------------------- follow-through

def _db_with_tip(**tip_kw):
    con = db.connect(":memory:")
    for sid, day in ((1, "2026-12-01T10:00:00"), (2, "2026-12-02T10:00:00")):
        con.execute("INSERT INTO sessions (id, export_file, car, track, combo, started_at, created_at) "
                    "VALUES (?,?,?,?,?,?,?)", (sid, f"e{sid}.csv", "Car", "Track Road", "c", day, "x"))
    row = {"car": "Car", "track_config": "Track Road", "combo": "c", "session_id": 1, "role": "FIX",
           "source": "braking", "metric": "brake_point", "zone_id": "S1Z1", "label": "S1 zone 1 (990 m)",
           "measure": "brake_on_m", "unit": "m", "own_value": 990.0, "target_value": 1000.0, "tolerance": 5.0,
           "phase": "brake_entry", "phase_loss_s": 0.15, "net_loss_s": 0.15, "track_temp_c": 30.0, "wetness": None,
           "ref_id": "R", "ref_label": "your Dec 1 PB", "ref_temp_c": 31.0, "confidence": "high",
           "text": "Against your Dec 1 PB at 31 C track temp. Old tip text.",
           "short_text": "brake 10 m later into S1 zone 1 (990 m)"}
    row.update(tip_kw)
    tid = db.save_tip(con, row)
    return con, db.session(con, 2), tid


def _now(brake_on, loss_be, ref_at=1000.0):
    """Session 2's summary: brake point at brake_on on every lap, braking plus entry loss loss_be."""
    return _summary(_laps(per_lap=lambda i: [_z(brake_on_m=brake_on, loss_brake_s=loss_be, loss_entry_s=0.0)]),
                    [_ref(brake_on_m=ref_at)])


def _follow(con, s, summary, cond=OWN, **kw):
    return _pick(summary, con=con, session=s, cond=cond, **kw)


def test_follow_through_done_gives_a_keep_line():
    con, s, tid = _db_with_tip()
    res = _follow(con, s, _now(998.0, 0.05))
    chk = res["follow_through"][0]
    assert chk["outcome"] == "done" and res["lines"][0] == \
        "Last time: brake 10 m later into S1 zone 1 (990 m). You hit the target and gained 0.10 s a lap. Keep doing it."
    tips.store_tips(con, s, res)
    assert db.tip(con, tid)["status"] == "done"


def test_follow_through_moving_repeats_the_tip_with_fresh_numbers():
    con, s, tid = _db_with_tip()
    res = _follow(con, s, _now(994.0, 0.10))
    chk = res["follow_through"][0]
    assert chk["outcome"] == "moving" and chk["progress"] == pytest.approx(0.4)
    assert "you moved 4 m toward the target and gained 0.05 s a lap" in res["lines"][0]
    assert res["fix"]["repeat"] and res["fix"]["tip_id"] == tid and "6 m before your PB" in res["fix"]["text"]
    tips.store_tips(con, s, res)
    t = db.tip(con, tid)
    assert t["status"] == "moving" and t["last_shown_session_id"] == 2
    assert con.execute("SELECT COUNT(*) FROM tips").fetchone()[0] == 1         # repeated, not a new row


def test_follow_through_not_yet_repeats_the_same_wording_and_replaces_a_new_fix():
    con, s, tid = _db_with_tip()
    summary = _summary(_laps(per_lap=lambda i: [_z(brake_on_m=991.0 + (i % 2), loss_brake_s=0.15, loss_entry_s=0.0),
                                                _early(i, "S2Z1", 3000.0, loss_brake_s=0.5)]),
                       [_ref(), _ref("S2Z1", 3000.0)])
    res = _follow(con, s, summary)
    assert res["follow_through"][0]["outcome"] == "not_yet"
    assert res["lines"][0] == ("Last time: brake 10 m later into S1 zone 1 (990 m). It hasn't moved yet, so it's "
                               "still the one thing to work on.")
    assert res["fix"]["repeat"] and res["fix"]["text"] == "Against your Dec 1 PB at 31 C track temp. Old tip text."
    assert any(c["kept"] and c["zone_id"] == "S2Z1" for c in res["candidates"])    # the new FIX lost its place


def test_follow_through_is_judged_the_same_whatever_the_track_temp():
    con, s, tid = _db_with_tip()
    same = _follow(con, s, _now(991.0, 0.15))["follow_through"][0]
    hot = _follow(con, s, _now(991.0, 0.15), cond=dict(OWN, own_temp_c=45.0))["follow_through"][0]
    assert hot["outcome"] == same["outcome"] != "not_judged"
    assert hot["line"] == same["line"] and "conditions" not in hot["line"]


def test_follow_through_retires_a_tip_that_moved_but_gained_nothing():
    con, s, tid = _db_with_tip()
    res = _follow(con, s, _now(996.0, 0.16))
    chk = res["follow_through"][0]
    assert chk["outcome"] == "retired" and "You tried it and it didn't gain time here" in chk["line"]
    assert not (res["fix"] or {}).get("repeat")
    tips.store_tips(con, s, res)
    assert db.tip(con, tid)["status"] == "retired"


def test_a_changed_reference_does_not_change_progress():
    con, s, _ = _db_with_tip()
    a = _follow(con, s, _now(994.0, 0.10))["follow_through"][0]
    b = _follow(con, s, _now(994.0, 0.10, ref_at=1020.0))["follow_through"][0]
    assert a["progress"] == b["progress"] == pytest.approx(0.4)


def test_missing_old_ibt_skips_the_line():
    con, s, _ = _db_with_tip(own_value=None)
    gone = lambda sid: {"skip_reason": "the session's .ibt file is no longer on disk"}
    res = _follow(con, s, _now(994.0, 0.10), compute_old=gone)
    assert res["follow_through"] == [] and res["lines"] == []
    res = _follow(con, s, _now(994.0, 0.10), compute_old=lambda sid: _now(990.0, 0.15))   # computed on demand
    assert res["follow_through"][0]["outcome"] == "moving"


def test_store_tips_saves_new_tips_and_the_table_has_its_index():
    con, s, _ = _db_with_tip()
    con.execute("UPDATE tips SET status='done'")
    res = _follow(con, s, _summary(_laps(per_lap=lambda i: [_early(i, "S2Z1", 3000.0)]), [_ref("S2Z1", 3000.0)]))
    assert res["follow_through"] == []
    ids = tips.store_tips(con, s, res)
    t = db.tip(con, ids[0])
    assert t["zone_id"] == "S2Z1" and t["metric"] == "brake_point" and t["status"] == "open"
    assert t["own_value"] == 2990.0 and t["target_value"] == 3000.0 and t["tolerance"] == 5.0
    assert t["ref_label"] == "your Dec 10 PB" and t["track_temp_c"] == 30.0 and t["phase_loss_s"] == pytest.approx(0.15)
    assert tips.store_tips(con, s, res) == ids                                 # shown again: same row
    idx = {r[1] for r in con.execute("PRAGMA index_list(tips)")}
    assert "idx_tips_car_track_status" in idx


def test_scatter_spread_shows_one_decimal():
    s = _summary(_laps(per_lap=lambda i: [_z(brake_on_m=1000.0 + (-9.4, 9.4, -9.4, 9.4, 0.0)[i])]), [_ref()])
    c = _cand(_pick(s), "scatter")
    assert re.fullmatch(r"\d+\.\d", c["data"]["sd"]), c["data"]["sd"]
    text, _ = tips.tip_text("scatter", dict(c["data"], **tips.check_data(c["measure"], c["unit"], c["target_value"])),
                            "high", "Against x.")
    assert f"moves around by {c['data']['sd']} m from lap to lap" in text
    assert "checks that the spread is 8 m or less" in text


def test_a_rebuild_that_drops_a_fix_deletes_that_tip_row():
    con, s, tid = _db_with_tip()
    con.execute("UPDATE tips SET session_id=2, last_shown_session_id=2 WHERE tip_id=?", (tid,))
    s1 = db.session(con, 2)
    tips.store_tips(con, s1, {"fix": None, "stop": None, "follow_through": [], "conditions": {}, "computed": True})
    assert db.tip(con, tid) is None


def test_a_dropped_tip_that_was_already_checked_is_withdrawn_and_never_checked_again():
    con, s, tid = _db_with_tip()
    res = _follow(con, s, _now(991.0, 0.15))
    tips.store_tips(con, s, res)                                     # session 2 checks session 1's FIX
    assert db.tip_checks(con, tid)
    tips.store_tips(con, db.session(con, 1), {"fix": None, "stop": None, "follow_through": [], "conditions": {},
                                              "computed": True})
    assert db.tip(con, tid)["status"] == "withdrawn"
    assert db.tips_to_check(con, "Car", "Track Road", 2) == []


# ---------------------------------------------------------------- task 8 review fixes

def _coach_tip_db():
    return _db_with_tip(source="coach", metric="coach:coasting", measure="coach_share", unit="share", own_value=1.0,
                        target_value=0.0, tolerance=0.4, phase="coach", phase_loss_s=0.3, net_loss_s=0.3,
                        short_text="close the gap between brake and throttle at S1 zone 1 (990 m)")


def test_coach_tip_is_not_judged_when_the_coach_rules_did_not_run():
    con, s, tid = _coach_tip_db()
    cond = dict(OWN, coach_skip="coach rules per lap failed: ValueError: x")
    res = tips.pick(con, s, {"lap_id": "R", "lap_time_s": 99.5}, _summary(_laps(), [_ref()]), None, conditions=cond)
    chk = res["follow_through"][0]
    assert chk["outcome"] == "not_judged" and chk["status"] is None
    assert "can't judge it (the coach rules did not run on every clean lap" in chk["line"]
    assert "stays open" in chk["line"] and "hit the target" not in chk["line"]
    assert not res["computed"]
    tips.store_tips(con, s, res)
    t = db.tip(con, tid)
    assert t["status"] == "open" and t["last_shown_session_id"] == 2          # carried to the next session
    # the same session with the coach rules run and the flag gone is judged as before
    res = tips.pick(con, s, {"lap_id": "R", "lap_time_s": 99.5}, _summary(_laps(), [_ref()]), [], conditions=OWN)
    assert res["follow_through"][0]["outcome"] != "not_judged"


def test_a_rebuild_that_could_not_work_tips_out_keeps_the_stored_rows():
    con, _s, tid = _db_with_tip()
    con.execute("UPDATE tips SET session_id=2, last_shown_session_id=2 WHERE tip_id=?", (tid,))
    s2 = db.session(con, 2)
    ref = {"lap_id": "R", "lap_time_s": 99.5}
    gone = tips.pick(None, None, ref, {"skip_reason": "the session's .ibt file is no longer on disk"}, None,
                     conditions=OWN)
    few = tips.pick(None, None, ref, _summary(_laps(2), [_ref()], laps_needed=1), None, conditions=OWN)
    wet = tips.pick(None, None, ref, _summary(_laps(), [_ref()]), None,
                    conditions=dict(OWN, skip="the track wetness was different"))
    no_coach = tips.pick(None, None, ref, _summary(_laps(), [_ref()]), None, conditions=OWN)
    for res in (gone, few, wet, no_coach):
        assert not res["computed"]
        tips.store_tips(con, s2, res)
        assert db.tip(con, tid) is not None
    tips.store_tips(con, s2, {"fix": None, "stop": None, "follow_through": [], "conditions": {}})   # a crash
    assert db.tip(con, tid) is not None
    done = tips.pick(None, None, ref, _summary(_laps(), [_ref()]), [], conditions=OWN)
    assert done["computed"]
    tips.store_tips(con, s2, done)                                  # worked out, and no FIX any more: dropped
    assert db.tip(con, tid) is None


def _abs_summary(own_share, ref_share, loss=0.1):
    return _summary(_laps(per_lap=lambda i: [_z(abs_share=own_share, loss_brake_s=loss, loss_entry_s=0.0)]),
                    [_ref(abs_share=ref_share)], abs_car=True)


def test_abs_tip_against_a_garage61_lap_using_more_abs_asks_and_checks_for_less():
    res = _pick(_abs_summary(0.55, 0.70), cond=G61)
    fix = res["fix"]
    assert fix["metric"] == "abs" and fix["direction"] == "down"
    assert fix["own_value"] == pytest.approx(0.55) and fix["target_value"] == pytest.approx(0.45)
    assert "ease the first hit" in fix["text"]
    assert "checks that ABS is working for no more than 50% of your braking time" in fix["text"]
    # stored with its direction, then judged the same way next session
    con, s, tid = _db_with_tip()
    tips.store_tips(con, db.session(con, 1), dict(res, follow_through=[]))
    t = db.tip(con, tid)
    assert t["metric"] == "abs" and t["direction"] == "down" and t["target_value"] == pytest.approx(0.45)
    less = _follow(con, s, _abs_summary(0.40, 0.70, loss=0.05), cond=G61)["follow_through"][0]
    assert less["outcome"] == "done" and less["progress"] == pytest.approx(1.5)
    more = _follow(con, s, _abs_summary(0.70, 0.70), cond=G61)["follow_through"][0]
    assert more["outcome"] == "not_yet" and more["progress"] < 0


def test_an_old_abs_tip_with_its_target_above_your_share_is_not_judged():
    con, s, _ = _db_with_tip(metric="abs", measure="abs_share", unit="share", own_value=0.55, target_value=0.70,
                             tolerance=0.05, phase="brake")
    chk = _follow(con, s, _abs_summary(0.70, 0.70), cond=G61)["follow_through"][0]
    assert chk["outcome"] == "not_judged" and tips.NOT_JUDGED_DIRECTION in chk["line"]


def test_coach_overbraking_is_never_compared_against_a_garage61_lap():
    cands = tips.coach_candidates(_coach_laps("overbraking", "C1", "S1Z1", 0.3, text="Peak brake 90% vs 70%."))
    c = _cand(_pick(_summary(_laps(), [_ref()]), cands, cond=G61), "coach:overbraking")
    assert not c["kept"] and c["why"] == tips.COACH_PEDAL_SKIP


def test_follow_through_needs_three_clean_laps():
    con, s, tid = _db_with_tip()
    few = _summary(_laps(2, per_lap=lambda i: [_z(brake_on_m=1000.0, loss_brake_s=0.05, loss_entry_s=0.0)]),
                   [_ref()], laps_needed=1)
    res = _follow(con, s, few)
    chk = res["follow_through"][0]
    assert chk["outcome"] == "not_judged" and "only 2 clean laps, and a verdict needs 3" in chk["line"]
    tips.store_tips(con, s, res)
    assert db.tip(con, tid)["status"] == "open"
    assert db.tip_checks(con, tid)[0]["outcome"] == "not_judged"
    assert _follow(con, s, _now(1000.0, 0.05))["follow_through"][0]["outcome"] == "done"    # 5 laps: judged


# every tip's check sentence, the measure follow-through reads and the threshold it uses
CHECKS = {
    "brake_point_early": ("brake_on_m", "moves 10 m later, give or take 5 m"),
    "brake_point_late_slow": ("brake_on_m", "moves 10 m earlier, give or take 5 m"),
    "brake_point_late": ("brake_on_m", "moves 10 m earlier, give or take 5 m"),
    "rise_time": ("rise_s", "rise time comes down to 0.30 s, give or take 0.05 s"),
    "underbraking": ("peak", "peak brake reaches 80%, give or take 4 points"),
    "overbraking": ("peak", "peak brake comes down to 80%, give or take 4 points"),
    "abs": ("abs_share", "no more than 50% of your braking time"),
    "release_cliff": ("cliff_share", "drop straight to zero on no more than 20% of clean laps"),
    "release_short": ("release_m", "release takes 30 m, give or take 5 m"),
    "trail_early_off": ("brake_off_to_min_m", "come off the brake 10 m later, give or take 5 m"),
    "trail_overlap": ("overlap_m", "brake while turning for 30 m, give or take 5 m"),
    "scatter": ("brake_on_sd_m", "spread is 8 m or less"),
    "lockup_proxy": ("lockup_share", "no more than 20% of clean laps"),
    "lockup_wheel": ("lockup_share", "no more than 20% of clean laps"),
}
TARGETS = {"brake_on_m": (1000.0, "m"), "rise_s": (0.30, "s"), "peak": (0.80, "brake"), "abs_share": (0.45, "share"),
           "cliff_share": (0.0, "share"), "release_m": (30.0, "m"), "brake_off_to_min_m": (90.0, "m"),
           "overlap_m": (30.0, "m"), "brake_on_sd_m": (8.0, "m"), "lockup_share": (0.0, "share")}


def test_every_check_sentence_names_the_threshold_follow_through_uses():
    assert set(CHECKS) == set(tips.TEMPLATES)
    for variant, (measure, phrase) in CHECKS.items():
        target, unit = TARGETS[measure]
        data = dict(SAMPLE, t="10", **tips.check_data(measure, unit, target))
        text, _ = tips.tip_text(variant, data, "high", "Against x.")
        assert phrase in text, (variant, text)
    # the thresholds those sentences name are the ones check_tip uses
    assert tips.TOLERANCE["brake_on_m"] == tips.TOLERANCE["release_m"] == tips.TOLERANCE["overlap_m"] == 5.0
    assert tips.TOLERANCE["brake_off_to_min_m"] == 5.0 and tips.TOLERANCE["rise_s"] == 0.05
    assert tips.PEAK_TOLERANCE_FRAC == 0.05 and tips.TOLERANCE["abs_share"] == 0.05
    assert tips.TOLERANCE["cliff_share"] == tips.TOLERANCE["lockup_share"] == 0.2
    assert {"abs_share", "cliff_share", "lockup_share", "brake_on_sd_m", "coach_share"} <= set(
        tips.UPPER_BOUND_MEASURES)
    # every braking candidate's variant checks the measure it is stored with
    s = _summary(_laps(per_lap=lambda i: [_early(i, rise_s=0.5)]), [_ref()])
    for c in _pick(s)["candidates"]:
        if c["source"] == "braking":
            assert CHECKS[c["variant"]][0] == c["measure"], c["variant"]
    # coach rule tips: the check sentence names the 40% share follow-through uses
    res = _pick(_summary(_laps(), [_ref()]), tips.coach_candidates(_coach_laps("coasting", "C2", "S2Z1", 0.4)))
    assert "checks that this shows on no more than 40% of your clean laps" in res["fix"]["text"]
    assert tips.TOLERANCE["coach_share"] == 0.4


def test_a_peak_tip_is_not_judged_when_the_reference_changed():
    con, s, _ = _db_with_tip(metric="underbraking", measure="peak", unit="brake", own_value=0.6, target_value=0.8,
                             tolerance=0.04, phase="brake", ref_id="OLD")
    now = _summary(_laps(per_lap=lambda i: [_z(peak=0.75)]), [_ref()])
    chk = _follow(con, s, now)["follow_through"][0]
    assert chk["outcome"] == "not_judged" and tips.NOT_JUDGED_PEAK in chk["line"]
    con.execute("UPDATE tips SET ref_id='R'")
    assert _follow(con, s, now)["follow_through"][0]["outcome"] != "not_judged"


def test_a_stored_tip_with_no_target_skips_only_that_tip():
    con, s, _ = _db_with_tip(target_value=None)
    db.save_tip(con, {"car": "Car", "track_config": "Track Road", "combo": "c", "session_id": 1, "role": "STOP",
                      "source": "braking", "metric": "scatter", "zone_id": "S1Z1", "label": "S1 zone 1",
                      "measure": "brake_on_sd_m", "unit": "m", "own_value": 11.0, "target_value": 8.0,
                      "tolerance": 0.0, "direction": "down", "phase": "brake_entry", "phase_loss_s": 0.15,
                      "text": "Old scatter tip.", "short_text": "use one brake marker every lap at S1 zone 1"})
    logged = []
    res = _follow(con, s, _now(1000.0, 0.05), log=logged.append)
    assert [c["role"] for c in res["follow_through"]] == ["STOP"]
    assert res["follow_through"][0]["outcome"] == "done"
    assert any("no stored target" in x for x in logged)


def test_a_session_with_its_ibt_gone_gives_no_follow_through_line_and_changes_nothing():
    con, s, tid = _db_with_tip()
    gone = {"skip_reason": "the session's .ibt file is no longer on disk", "clean_count": 0, "laps_needed": 3}
    res = tips.pick(con, s, {"lap_id": "R"}, gone, None, conditions=OWN)
    assert res["follow_through"] == [] and not res["computed"]
    tips.store_tips(con, s, res)
    assert db.tip(con, tid)["status"] == "open" and db.tip_checks(con, tid) == []


# ---------------------------------------------------------------- staying put never passes (Daytona 488 review)

STORED_488 = dict(
    zone_id="S1Z1", label="S5 zone 1 (3670 m)", own_value=3670.0, target_value=3665.5, tolerance=5.0,
    direction="down", ref_id="G", ref_label="Soren Broby's lap", ref_temp_c=None,
    text="Against Soren Broby's lap, track temp unknown. S5 zone 1 (3670 m): you brake 9 m after Soren Broby and "
         "reach the apex 32 km/h slower. Next session, try braking about 4 m earlier and letting the car roll into "
         "the corner. The next report checks that your brake point moves 4 m earlier, give or take 5 m.",
    short_text="brake 4 m earlier into S5 zone 1 (3670 m)")


def test_tolerance_is_never_more_than_half_the_asked_move():
    assert tips.tolerance_for("brake_on_m", "m", 3670.0, 3665.5) == pytest.approx(2.2)       # half 2.25, rounded down
    assert tips.tolerance_for("brake_on_m", "m", 990.0, 1000.0) == 5.0                       # usual 5 m is smaller
    assert tips.tolerance_for("abs_share", "share", 0.50, 0.45) == pytest.approx(0.025)
    assert tips.tolerance_for("lockup_share", "share", 0.2, 0.0) == pytest.approx(0.1)
    assert tips.tolerance_for("peak", "brake", 0.6, 0.8) == pytest.approx(0.04)
    for measure in list(tips.TOLERANCE) + ["peak"]:
        for own, target in ((100.0, 99.0), (0.5, 0.45), (0.2, 0.0), (8.3, 8.0), (3670.0, 3665.5), (0.3, 0.42)):
            tol = tips.tolerance_for(measure, None, own, target)
            assert abs(own - target) > tol, (measure, own, target, tol)                    # staying put is outside


def test_staying_put_never_passes_a_brake_point_tip_and_the_stored_488_text_is_restated():
    con, s, tid = _db_with_tip(**STORED_488)
    now = _summary(_laps(per_lap=lambda i: [_z(brake_on_m=3670.0, loss_brake_s=0.15, loss_entry_s=0.0)]),
                   [_ref(brake_on_m=3661.0)], labels={"S1Z1": "S5 zone 1 (corner at 3896 m)"})
    res = _follow(con, s, now, cond=G61)
    chk = res["follow_through"][0]
    assert chk["outcome"] == "not_yet" and chk["progress"] == pytest.approx(0.0)
    assert res["lines"][0] == ("Last time: brake 4 m earlier into S5 zone 1 (corner at 3896 m). It hasn't moved yet, "
                               "so it's still the one thing to work on.")
    text = res["fix"]["text"]
    assert res["fix"]["repeat"] and res["fix"]["label"] == "S5 zone 1 (corner at 3896 m)"
    assert "S5 zone 1 (corner at 3896 m): you brake 9 m after Soren Broby" in text
    assert text.endswith("The next report checks that your brake point moves 4 m earlier, give or take 2.2 m.")
    assert "(3670 m)" not in text and "give or take 5 m" not in text
    # moving 4 m earlier is within 2.2 m of the target: done
    moved = _summary(_laps(per_lap=lambda i: [_z(brake_on_m=3666.0, loss_brake_s=0.05, loss_entry_s=0.0)]),
                     [_ref(brake_on_m=3661.0)])
    assert _follow(con, s, moved, cond=G61)["follow_through"][0]["outcome"] == "done"


def test_staying_put_never_passes_an_abs_tip():
    res = _pick(_abs_summary(0.50, 0.70), cond=G61)
    assert res["fix"]["target_value"] == pytest.approx(0.45)
    assert "no more than 47.5% of your braking time" in res["fix"]["text"]       # 45% plus 2.5 points
    con, s, _ = _db_with_tip(metric="abs", measure="abs_share", unit="share", own_value=0.50, target_value=0.45,
                             direction="down", phase="brake", phase_loss_s=0.1)
    same = _follow(con, s, _abs_summary(0.50, 0.70), cond=G61)["follow_through"][0]
    assert same["outcome"] == "not_yet"
    less = _follow(con, s, _abs_summary(0.47, 0.70, loss=0.05), cond=G61)["follow_through"][0]
    assert less["outcome"] == "done"


def _lockups(n_flagged, n=10, loss=0.1):
    return _summary(_laps(n, per_lap=lambda i: [_z(lockup_flag=int(i < n_flagged), loss_brake_s=loss)]), [_ref()])


def test_staying_put_never_passes_a_lockup_tip():
    res = _pick(_lockups(7))                                   # locks on 7 of 10 clean laps (a tip needs 60%)
    stop = res["stop"]
    assert stop["metric"] == "lockup" and stop["own_value"] == pytest.approx(0.7)
    assert "checks that it happens on no more than 20% of clean laps" in stop["text"]
    con, s, _ = _db_with_tip(role="STOP", metric="lockup", measure="lockup_share", unit="share", own_value=0.7,
                             target_value=0.0, direction="down", phase="brake", phase_loss_s=0.1)
    assert _follow(con, s, _lockups(7))["follow_through"][0]["outcome"] == "not_yet"
    assert _follow(con, s, _lockups(2, loss=0.05))["follow_through"][0]["outcome"] == "done"
    # a tip asking for a small move gets a tolerance under half of it
    assert tips.check_sentence("lockup_share", "share", 0.25, 0.0) == (
        "The next report checks that it happens on no more than 12.5% of clean laps.")
