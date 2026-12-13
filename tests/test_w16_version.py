import re


def test_version_is_semver():
    # never a fixed number here: tools/release.py sets VERSION and runs these tests before it commits
    from aar_lib.version import VERSION
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)


def test_version_command_prints_version(capsys):
    import aar
    from aar_lib.version import VERSION
    assert aar.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == VERSION


def test_example_config_has_update_settings():
    cfg = {}
    exec(open("config.example.py", encoding="utf-8").read(), cfg)
    assert cfg["UPDATE_CHECK"] is True and cfg["UPDATE_REPO"] == "ethansheffield/iRacing-AAR"
