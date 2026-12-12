from aar_lib import report


def test_block_names_combo_and_has_three_steps():
    b = report.missing_ref_block("Porsche 911 GT3 R (992)", "Oulton Park International", "C:/aar/inbox")
    assert b["car"] == "Porsche 911 GT3 R (992)" and b["track"] == "Oulton Park International"
    assert len(b["steps"]) == 3
    assert "Porsche 911 GT3 R (992)" in b["steps"][0] and "Oulton Park International" in b["steps"][0]
    assert "C:/aar/inbox" in b["steps"][2]
    assert b["g61_url"] == "https://garage61.net/app"


def test_first_session_banner_without_any_comparison(tmp_path):
    b = report.missing_ref_block("Car & Co", "Autódromo José Carlos Pace", "inbox")
    html = report.render(tmp_path / "r.html", title="t", missing_ref=b).read_text(encoding="utf-8")
    assert 'id="noref"' in html and "Sector analysis needs a second lap" in html
    assert "Car &amp; Co" in html and "Autódromo José Carlos Pace" in html
    assert 'href="https://garage61.net/app"' in html and 'target="_blank"' in html
    assert "\u2014" not in html and "\u2013" not in html


def test_optional_note_sits_beside_coach_when_compared_with_own_pb(tmp_path):
    b = report.missing_ref_block("Car", "Track", "inbox", has_own_ref=True)
    html = report.render(tmp_path / "r.html", title="t", missing_ref=b,
                         ref_labels={"long": "your best lap", "title": "Your PB · Dec 10"},
                         coach={"fix": {"title": "X", "text": "y"}}).read_text(encoding="utf-8")
    assert 'id="noref"' in html and 'id="coach"' in html
    assert "Sector analysis needs a second lap" not in html
    assert "your best lap" in html


def test_no_banner_without_block(tmp_path):
    html = report.render(tmp_path / "r.html", title="t").read_text(encoding="utf-8")
    assert 'id="noref"' not in html
