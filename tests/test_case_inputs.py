"""Project drafts, CLI case lists, and required inputs for precise PCB analysis."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from simulform.__main__ import main
from simulform.board import DesignError
from simulform.demo import reference_case
from simulform.importer import read_board
from simulform.project import Project, read_cases
from simulform.scenario import Settings, resolve


@pytest.mark.parametrize(
    "field,invalid,label",
    [
        ("mesh_mm", "0.5", "电网格"),
        ("board_mm", "1.6", "板厚"),
        ("tcr", "x", "温度系数"),
        ("h_top", True, "顶面换热"),
        ("rho20", float("nan"), "铜电阻率"),
        ("temperature_c", float("inf"), "工作温度"),
        ("thermal_mm", 10**400, "热网格"),
        ("thermal", "false", "温升"),
        ("precise", 1, "温升"),
        ("max_iterations", 2.5, "整数"),
        ("airflow", {}, "散热"),
        ("gaps_mm", [True], "介质"),
        ("copper_um", [35, 18, 18, 35, 35], "铜厚"),
    ],
)
def test_invalid_settings_never_reach_editor(field, invalid, label):
    data = Project.create().data()
    data["cases"][1]["settings"][field] = invalid
    with pytest.raises(DesignError, match="第 2 个工况.*" + label):
        Project.from_data(data)


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("links", [dict(name="R", a="J1.1", b="J2.1", ohms="0.01")]),
        ("heat", [dict(ref="J2", watts="0.1")]),
        ("probes", "J1.1"),
        ("probes", [[]]),
        ("loads", {}),
    ],
)
def test_invalid_electrical_records_are_rejected(field, invalid):
    data = Project.create().data()
    data["cases"][0][field] = invalid
    with pytest.raises(DesignError, match="第 1 个工况"):
        Project.from_data(data)


def test_missing_materials_and_empty_terminals_remain_editable(tmp_path):
    p = Project.create()
    p.case.settings = Settings(precise=True, thermal=True)
    p.case.source.positive = ()
    p.case.loads[0].negative = ()
    path = tmp_path / "draft.sform"
    p.save(path)
    restored = Project.load(path)
    assert restored.case.data() == p.case.data()
    with pytest.raises(DesignError, match="正端"):
        restored.case.validate(restored.board)


def test_precise_mode_lists_missing_inputs_without_substituting_a_stack():
    p = Project.create()
    b = p.board
    b.layers[1] = replace(b.layers[1], copper_um=None)
    b.layers[0] = replace(b.layers[0], dielectric_mm=None)
    b.layers[2] = replace(b.layers[2], dielectric_mm=None)
    nets = p.case.validate(b)
    cfg = Settings(precise=True, thermal=True)
    with pytest.raises(DesignError) as exc:
        resolve(b, cfg, nets)
    message = str(exc.value)
    for label in (
        "L2 铜厚",
        "孔铜厚",
        "L1–L2",
        "L3–L4",
        "板厚",
        "铜电阻率",
        "温度系数",
        "顶面换热",
        "底面换热",
        "基板导热",
        "铜导热",
    ):
        assert label in message
    assert "等厚" not in message and "L2–L3" not in message
    cfg.precise = False
    assert any("等厚" in q for q in resolve(b, cfg, nets).assumptions)


@pytest.mark.parametrize("value", [[], {}, [None], [reference_case().data()] * 2])
def test_invalid_case_list_returns_cli_input_error(tmp_path, capsys, value):
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps(value), encoding="utf8")
    output = tmp_path / "result"
    assert main(["--run", "reference", "--cases", str(cases), "-o", str(output)]) == 2
    assert "工况" in capsys.readouterr().err
    assert not output.exists()


def test_cli_bad_number_preserves_target(tmp_path, capsys):
    data = reference_case().data()
    data["settings"]["tcr"] = "0.004"
    source = tmp_path / "cases.json"
    source.write_text(json.dumps([data]), encoding="utf8")
    target = tmp_path / "keep.sform"
    target.write_bytes(b"old")
    assert main(["--project", "reference", "--cases", str(source), "-o", str(target)]) == 2
    assert "温度系数" in capsys.readouterr().err
    assert target.read_bytes() == b"old"


def test_cli_conversion_and_independent_physical_failure(tmp_path, capsys):
    rows = [reference_case(i).data() for i in (0, 1, 2)]
    rows[1]["settings"]["rho20"] = None
    source = tmp_path / "cases.json"
    source.write_text(json.dumps(rows), encoding="utf8")
    target = tmp_path / "new.sform"
    assert main(["--project", "reference", "--cases", str(source), "-o", str(target)]) == 0
    assert len(Project.load(target).cases) == 3
    out = tmp_path / "reports"
    assert main(["--run", str(target), "-o", str(out)]) == 1
    assert "铜电阻率" in capsys.readouterr().err
    cases = [json.loads((out / f"case-0{i}" / "run.json").read_text("utf8")) for i in (1, 2)]
    assert [v["source_a"] for v in cases] == pytest.approx([0, 2])
    assert not (out / "case-03").exists()


@pytest.mark.external
@pytest.mark.parametrize(
    "name,key", [("Loop0_Charger_Board.PcbDoc", None), ("Loop0.epro2", "4 Charger pack")]
)
def test_loop0_needs_two_known_gaps_when_total_thickness_is_known(name, key):
    path = Path(".work/boards") / name
    if not path.is_file():
        pytest.skip("requires the original Loop0 fixture")
    b = read_board(path, key)
    rows = json.loads(Path("examples/loop0-cases.json").read_text("utf-8-sig"))
    c = read_cases(rows, b)[2]
    nets = c.validate(b)
    cfg = c.settings
    cfg.precise = True
    with pytest.raises(DesignError, match="L1–L2、L2–L3、L3–L4"):
        resolve(b, cfg, nets)
    cfg.gaps_mm = [0.18, None, 0.18]
    mat = resolve(b, cfg, nets)
    assert mat.thickness_mm == pytest.approx(1.0)
    assert not mat.assumptions
    assert mat.z[2] - mat.z[1] == pytest.approx(0.535)
    cfg.gaps_mm[1] = 0.0
    with pytest.raises(DesignError, match="L2–L3 介质厚度"):
        resolve(b, cfg, nets)
