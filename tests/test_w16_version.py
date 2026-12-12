def test_version_is_semver():
    from aar_lib.version import VERSION
    assert VERSION == "2.1.0"


def test_version_command_prints_version(capsys):
    import aar
    assert aar.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == "2.1.0"


def test_example_config_has_update_settings():
    cfg = {}
    exec(open("config.example.py", encoding="utf-8").read(), cfg)
    assert cfg["UPDATE_CHECK"] is True and cfg["UPDATE_REPO"] == "ethansheffield/iRacing-AAR"
