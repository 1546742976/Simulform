"""Command-line replays must not overwrite source material in the output directory."""

import json
import subprocess
import sys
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


def snapshot(directory):
    return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


@pytest.mark.parametrize("file", ["report.html", "case-02/temperature-c.csv", "case-105/hotspots.csv"])
def test_run_refuses_orphaned_results(tmp_path, file, capsys):
    leftover = tmp_path / file
    leftover.parent.mkdir(exist_ok=True)
    leftover.write_bytes(b"last experiment")
    before = snapshot(tmp_path)
    assert main(["--run", "reference", "-o", str(tmp_path)]) == 2
    assert "-o" in capsys.readouterr().err
    assert snapshot(tmp_path) == before


def test_reducing_cases_and_turning_off_heat_keeps_old_run_separate(tmp_path):
    cfg = [reference_case(i).data() for i in (1, 2)]
    for row in cfg:
        row["settings"].update(thermal=True, precise=False)
    source = tmp_path / "input.json"
    source.write_text(json.dumps(cfg), encoding="utf8")
    folder = tmp_path / "results"
    cmd = ["--run", "reference", "--cases", str(source), "-o"]
    assert main([*cmd, str(folder)]) == 0
    before = snapshot(folder)
    assert Path("case-02/temperature-c.csv") in before
    cfg[0]["settings"]["thermal"] = False
    source.write_text(json.dumps(cfg[:1]), encoding="utf8")
    assert main([*cmd, str(folder)]) == 2
    assert snapshot(folder) == before
    new = tmp_path / "other"
    assert main([*cmd, str(new)]) == 0
    assert (new / "case-01/run.json").is_file()
    assert not (new / "case-01/temperature-c.csv").exists() and not (new / "case-02").exists()


@pytest.mark.parametrize("file", ["waveforms.csv", "network.s2p", "capture.json", "experiment-02/eye.svg"])
def test_signal_rejects_existing_measurements_and_reports(tmp_path, capsys, file):
    source = tmp_path / file
    source.parent.mkdir(exist_ok=True)
    source.write_bytes(b"original")
    before = snapshot(tmp_path)
    assert main(["--signal", "tdr", "-o", str(tmp_path)]) == 2
    assert "-o" in capsys.readouterr().err
    assert snapshot(tmp_path) == before


def test_keep_kipi_pair_and_saved_project(tmp_path):
    assert main(["--ki", "reference", "-o", str(tmp_path)]) == 0
    path = tmp_path / "keep.sform"
    assert main(["--project", "reference", "-o", str(path)]) == 0
    source = tmp_path / "load.json"
    source.write_text(json.dumps([reference_case(3).data()]), encoding="utf8")
    before = snapshot(tmp_path)
    assert main(["--ki", "reference", "--cases", str(source), "-o", str(tmp_path)]) == 2
    assert main(["--project", str(path), "--cases", str(source), "-o", str(path)]) == 2
    assert main(["--project", "demo", "-o", str(path)]) == 2
    assert snapshot(tmp_path) == before


def test_implicit_output_selects_unused_directory_and_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for suffix in ("", "-2"):
        assert main(["--project", "reference"]) == 0
        assert Path(f"output/simulform{suffix}.sform").is_file()
        assert main(["--run", "reference"]) == 0
        assert Path(f"output/simulform{suffix}/report.html").is_file()


def test_failed_export_publishes_no_incomplete_run(tmp_path, monkeypatch):
    from simulform import results

    def broken_report(folder, *_):
        Path(folder, "comparison.csv").write_bytes(b"unfinished")
        raise OSError("disk error")

    monkeypatch.setattr(results, "export_reports", broken_report)
    assert main(["--run", "reference", "-o", str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())


def test_overlap_with_another_export_cannot_replace_its_files(tmp_path):
    from simulform.board import DesignError
    from simulform.cli_output import OutputFolder

    first = OutputFolder(tmp_path, ("report.html",), numbered="case")
    with pytest.raises(DesignError, match="report.html"), first.stage() as slow:
        (slow / "report.html").write_bytes(b"slow")
        (slow / "case-01").mkdir()
        with OutputFolder(tmp_path, ("report.html",), numbered="case").stage() as quick:
            (quick / "report.html").write_bytes(b"quick")
    assert (tmp_path / "report.html").read_bytes() == b"quick"
    assert list(tmp_path.iterdir()) == [tmp_path / "report.html"]


def test_sweep_checks_occupied_path_before_solving(tmp_path, monkeypatch, capsys):
    from simulform.signals import sweep

    def unexpected_solver(*_):
        pytest.fail("ran despite a nonempty sweep directory")

    monkeypatch.setattr(sweep, "run_cases", unexpected_solver)
    (tmp_path / "raw.csv").write_bytes(b"measured")
    assert main(["--signal", "tdr", "--sweep", "length_mm=70,140", "-o", str(tmp_path)]) == 2
    assert "-o" in capsys.readouterr().err
    assert snapshot(tmp_path) == {Path("raw.csv"): b"measured"}


def test_signal_success_only_prints_real_paths(tmp_path, capsys):
    assert main(["--signal", "tdr", "-o", str(tmp_path)]) == 0
    lines = capsys.readouterr().out
    assert str(tmp_path / "signals.html") in lines and ".sf-" not in lines
    assert not list(tmp_path.glob(".sf-*"))


def test_pic_worker_requires_only_its_own_runtime(tmp_path):
    # The adapter strips parent PYTHONPATH entries, including any geometry wheels.
    stub = """
import sys
sys.path.insert(0, sys.argv[1])
from simulform.firmware import pic_worker
from simulform.__main__ import main
pic_worker.main = lambda: 17
assert main(["--pic-worker"]) == 17
"""
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", stub, str(Path(__file__).resolve().parents[1])],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
