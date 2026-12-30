"""Command-line replays must not overwrite source material in the output directory."""

import json
from pathlib import Path

import pytest

from simulform.__main__ import main
from simulform.demo import reference_case
from simulform.signals.lab import recipe


@pytest.mark.parametrize("filename", ["solver.cir", "experiment.json", "network.s2p"])
def test_signal_input_is_preserved_before_export(filename, tmp_path, capsys):
    source = tmp_path / filename
    if filename == "solver.cir":
        data = Path("examples/signals/divider.cir").read_bytes()
    elif filename.endswith(".json"):
        data = json.dumps(recipe("tdr"), indent=4).encode("utf8")
    else:
        data = b"# MHz S RI R 50\n10 0 0 1 0 1 0 0 0\n20 0 0 1 0 1 0 0 0\n"
    source.write_bytes(data)
    assert main(["--signal", str(source), "-o", str(tmp_path)]) == 2
    assert filename in capsys.readouterr().err
    assert source.read_bytes() == data and list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("operation,filename", [("--ki", "board.kipi.json"), ("--run", "case-01/run.json")])
def test_board_input_is_preserved_before_export(operation, filename, tmp_path, capsys):
    source = tmp_path / filename
    source.parent.mkdir(exist_ok=True)
    data = json.dumps([reference_case().data()]).encode("utf8")
    source.write_bytes(data)
    assert main([operation, "reference", "--cases", str(source), "-o", str(tmp_path)]) == 2
    assert source.name in capsys.readouterr().err
    assert source.read_bytes() == data
    assert not (tmp_path / "comparison.csv").exists()


def test_exchange_and_run_can_share_parent_with_unrelated_inputs(tmp_path):
    source = tmp_path / "inputs.json"
    data = json.dumps([reference_case().data()]).encode("utf8")
    source.write_bytes(data)
    for option in ["--ki", "--run"]:
        assert main([option, "reference", "--cases", str(source), "-o", str(tmp_path)]) == 0
    assert (tmp_path / "board.kipi.json").is_file()
    assert (tmp_path / "case-01/run.json").is_file()
    assert source.read_bytes() == data
