"""Checks for the release blocker fixes: no personal defaults shipped, matching Python minimum."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _example_consts() -> dict:
    tree = ast.parse((ROOT / "config.example.py").read_text(encoding="utf-8"))
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return out


def test_example_config_ships_no_driver_name():  # issue 36
    assert _example_consts()["MY_DRIVER_NAME"] == ""


def test_installer_insists_on_a_driver_name():  # issue 36
    ps = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "while (-not $driver)" in ps


def test_python_minimum_matches_pinned_numpy():  # numpy 2.5 needs 3.12
    ps = (ROOT / "install.ps1").read_text(encoding="utf-8")
    doc = (ROOT / "aar_lib" / "doctor.py").read_text(encoding="utf-8")
    assert "sys.version_info >= (3, 12)" in ps and "(3, 11)" not in ps
    assert "v >= (3, 12)" in doc


def test_installer_cleanup():  # issue 50 (installer part)
    ps = (ROOT / "install.ps1").read_text(encoding="utf-8")
    bat = (ROOT / "install.bat").read_text(encoding="utf-8")
    assert "edit G61_TOKEN at the top of aar.py" not in ps and "edit G61_TOKEN in $cfgPath" in ps
    assert "requirements.txt --quiet" not in ps
    assert "if errorlevel 1 pause" in bat and "\npause" not in bat
