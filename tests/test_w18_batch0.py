"""Batch 0: pyyaml is a declared dependency and doctor checks for it (#37)."""
from pathlib import Path
import re

from aar_lib import doctor
from tests.test_w16_doctor_update import cfg  # noqa: F401  reuse the doctor fixture

ROOT = Path(__file__).resolve().parents[1]


def test_requirements_list_pyyaml():
    lines = [l.strip().lower() for l in (ROOT / "requirements.txt").read_text().splitlines()]
    assert any(re.match(r"^pyyaml\s*[>=]=", l) for l in lines)


def test_doctor_packages_check_includes_yaml(cfg, monkeypatch):
    import importlib
    real = importlib.import_module

    def fake(name, *a, **k):
        if name == "yaml":
            raise ImportError("no yaml")
        return real(name, *a, **k)

    monkeypatch.setattr(doctor.importlib, "import_module", fake)
    rows = {name: (status, detail) for status, name, detail in doctor.run(cfg, online=False)}
    status, detail = rows["Packages"]
    assert status == "FAIL" and "yaml" in detail
