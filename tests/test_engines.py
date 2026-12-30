from __future__ import annotations

import json

import pytest

from simulform import __version__, engines
from simulform.__main__ import main
from simulform.board import DesignError


def test_version_matches_package(capsys):
    import tomllib
    from pathlib import Path

    metadata = Path(__file__).resolve().parents[1] / "pyproject.toml"
    version = tomllib.loads(metadata.read_text("utf8"))["project"]["version"]
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f"Simulform {version}"
    assert __version__ == version


def test_component_list_never_executes(monkeypatch, capsys):
    def reject(*args):
        pytest.fail("inventory executed external code")

    monkeypatch.setattr(engines, "check", reject)
    assert main(["--check-engines", "list"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == set(engines.COMPONENTS)
    assert data["renode"]["optional"] and data["board"]["available"]
    assert all("passed" not in row for row in data.values())


def test_optional_absent_and_explicit_failure(monkeypatch, capsys):
    monkeypatch.setenv("SIMULFORM_OPENEMS_PYTHON", "missing")
    monkeypatch.setattr(engines, "check", lambda key: key)
    monkeypatch.setenv("SIMULFORM_NGSPICE", __file__)
    assert main(["--check-engines", "all"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["openems"]["skipped"] is True
    assert main(["--check-engines", "openems"]) == 1
    assert not json.loads(capsys.readouterr().out)["openems"]["passed"]
    monkeypatch.setenv("SIMULFORM_NGSPICE", "missing")
    assert main(["--check-engines"]) == 1
    info = json.loads(capsys.readouterr().out)
    assert info["local"]["passed"] and not info["spice"]["passed"]


@pytest.mark.parametrize("key", ["board", "signals", "local"])
def test_local_engine_functional(key):
    assert engines.check(key)
    with pytest.raises(DesignError, match="取消"):
        engines.check(key, lambda: True)
