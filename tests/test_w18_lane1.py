"""Batch 1 lane 1: tips and coach fixes (#3, #10, #13, #17, #16, #18). Synthetic data only."""
from aar_lib import tips
from tests.test_w14_tips import OWN, _now  # noqa: F401  reuse the follow-through helpers


# ---------------------------------------------------------------- #3 follow-through across a reference change

def _tip(**kw):
    t = {"tip_id": 1, "role": "FIX", "source": "braking", "metric": "brake_point", "zone_id": "S1Z1",
         "label": "S1 zone 1", "measure": "brake_on_m", "unit": "m", "own_value": 100.0, "target_value": 110.0,
         "phase": "brake_entry", "phase_loss_s": 0.20, "ref_id": "ibt-OLDPB", "direction": "up",
         "short_text": "brake 10 m later into S1 zone 1", "text": "Old tip text."}
    t.update(kw)
    return t


def test_check_tip_reference_changed_judges_on_progress_only():
    cond = dict(OWN, ref_id="ibt-NEWPB")
    # the issue repro: target hit, loss now 0.25 s against a faster new PB; must not be retired
    chk = tips.check_tip(_tip(), _now(110.0, 0.25), [], cond, old_value=100.0)
    assert chk["outcome"] == "done" and chk["progress"] == 1.0
    # a slower new reference (loss dropped a lot) does not pass a tip that barely moved
    chk = tips.check_tip(_tip(), _now(101.0, 0.0), [], cond, old_value=100.0)
    assert chk["outcome"] == "not_yet"
    # same reference: the loss gate still retires a tip that moved without gaining
    chk = tips.check_tip(_tip(), _now(110.0, 0.25), [], dict(OWN, ref_id="ibt-OLDPB"), old_value=100.0)
    assert chk["outcome"] == "retired"
