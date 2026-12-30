import json
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.reference_boards import DIR
from simulform.board import DesignError
from simulform.importer import open_design, read_board
from simulform.readers.geometry import bend

EASY = Path(".work/upstream/easyeda-viewer/samples/RA6E2-eprj3")


def record(tag, key, **fields):
    return json.dumps(dict(type=tag, id=key)) + "||" + json.dumps(fields) + "|\n"


def simple_pro(key):
    return "".join(
        [
            record("DOCHEAD", "", docType="PCB", uuid=key),
            record("META", "META", title="测试" + key),
            record("LAYER", ["LAYER", 1], layerType="TOP", layerName="Top"),
            record("LAYER", ["LAYER", 2], layerType="BOTTOM", layerName="Bot"),
            record("POLY", "o", layerId=11, path=["R", 0, 0, 1000, 500, 0, 30], width=1),
            record(
                "VIA",
                "v1",
                viaType="BLIND",
                netName="P",
                viaDiameter=20,
                holeDiameter=12,
                centerX=100,
                centerY=-60,
            ),
            record("POUR", "a", layerId=1, path=[["R", 10, -10, 980, 480, 0]], netName="P"),
        ]
    )


def test_epro_multiboard_and_missing_data(tmp_path):
    f = tmp_path / "测试.epro2"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("test.epru", simple_pro("B") + simple_pro("A"))
    orig = f.read_bytes()
    design = open_design(f)
    assert [c.key for c in design.boards] == ["A", "B"]
    with pytest.raises(DesignError, match="请指定板图"):
        design.read()
    b = design.read("B")
    assert b.size == pytest.approx((25.4, 12.7))
    assert not b.regions and not b.vias[0].layers
    assert {i.source_id for i in b.issues if i.blocking} == {"a", "v1"}
    assert f.read_bytes() == orig


def test_folder_and_standalone(tmp_path):
    name = tmp_path / "测试.eprj3"
    name.write_text(json.dumps({"profile": {"pcbs": {"x": {"uuid": "x"}}}}), encoding="utf8")
    with pytest.raises(DesignError, match="缺少 PCB"):
        read_board(tmp_path)
    source = tmp_path / "板子.epcb2"
    source.write_text(simple_pro("x"), encoding="utf8")
    assert read_board(source).title == read_board(name).title == read_board(tmp_path).title
    old = open_design(name).fingerprint
    source.write_text(simple_pro("x").replace("1000", "1100"), encoding="utf8")
    assert open_design(name).fingerprint != old


def test_ad_project_errors(tmp_path):
    p = tmp_path / "板.PrjPcb"
    p.write_text("[Document1]\nDocumentPath=missing.PcbDoc\n", encoding="utf8")
    with pytest.raises(DesignError, match="缺少引用"):
        read_board(p)
    p.write_text("DocumentPath=../secret.PcbDoc", encoding="utf8")
    with pytest.raises(DesignError, match="超出目录"):
        read_board(p)
    bad = tmp_path / "bad.PcbDoc"
    bad.write_bytes(b"not a board")
    with pytest.raises(DesignError):
        read_board(bad)


def test_quarter_arc():
    pts = bend((1.0, 0.0), (0.0, 1.0), 90)
    assert all(abs(x * x + y * y - 1) < 1e-10 for x, y in pts)
    assert min(x + y for x, y in pts) >= 0.99999


@pytest.mark.external
@pytest.mark.skipif(
    not (DIR / "Loop0.epro2").is_file(), reason="fetch fixtures with python -m scripts.reference_boards"
)
def test_real_board_pairs():
    from scripts.audit_boards import by_position, check_ipc, drills

    design = open_design(DIR / "Loop0.epro2")
    pairs = [
        ("Main_Board", 8, 643, 669),
        ("Sensor_Board", 4, 188, 205),
        ("Charging_Coil", 2, 4, 9),
        ("Charger_Board", 4, 253, 416),
    ]
    for c, (n, l, p, v) in zip(design.boards, pairs, strict=True):
        a = design.read(c.key)
        b = read_board(DIR / f"Loop0_{n}.PcbDoc")
        data = by_position(a, b)
        assert not data["net_name_delta"]
        assert not data["pads"]["wrong_net_span_or_id"]
        assert not data["vias"]["wrong_net_span_or_id"]
        assert data["pads"]["max_position_mm"] < 3.0e-6 and data["vias"]["max_position_mm"] < 3.0e-6
        assert data["outline_delta_mm2"] < 0.0001
        for board in (a, b):
            assert (len(board.layers), len(board.pads), len(board.vias)) == (l, p, v)
            assert not [i for i in board.issues if i.blocking]
        if n == "Main_Board":
            assert data["via_spans"]["L3-L6"] == 154
            i = next(i for i, v in enumerate(a.vias) if v.start == 0 and v.end == 2)
            a.vias[i] = replace(a.vias[i], end=1)
            assert by_position(a, b)["vias"]["wrong_net_span_or_id"]
            a.vias[0] = replace(a.vias[0], end=None)
            assert not a.vias[0].layers
            assert any(i.source_id == a.vias[0].ident for i in a.finish().issues)
    assert len(a.traces) == len(b.traces) == 550
    assert len(a.regions) == len(b.regions) == 29
    assert [a.pad("R9." + k).net for k in ["1", "2"]] == ["PGND", "GND"]
    assert a.pad("J1.1").slot == pytest.approx(1.5, abs=0.0001)
    assert a.pad("SW2.1").layers == (3,)
    assert abs(sum(x.area for x in a.holes) - sum(x.area for x in b.holes)) < 0.002
    ipc = check_ipc(a)
    assert ipc["points"] == 669 and not ipc["wrong_name_or_net"] and ipc["max_position_mm"] < 0.0018
    with zipfile.ZipFile(DIR / "Loop0_Charger_Board_gerber.zip") as z:
        assert drills(a, z)["max_position_mm"] < 0.00001


@pytest.mark.external
@pytest.mark.skipif(not (DIR / "PCB_Business_Card.PrjPcb").is_file(), reason="external binary")
def test_binary_and_legacy():
    from scripts.audit_boards import drills

    a = read_board(DIR / "PCB_Business_Card.PrjPcb")
    assert a.size == pytest.approx((85.6, 54.0))
    assert len(a.traces) == 706 and len(a.pads) == 20
    assert a.vias[0].drill == pytest.approx(0.7112)
    assert a.vias[0].layers == (0, 1)
    b = read_board(next(DIR.glob("*.epro")))
    assert len(b.layers) == 8 and len(b.vias) == 1124 and len(b.pads) == 2562
    assert [i.source_id for i in b.issues] == ["e13824"]
    with zipfile.ZipFile(next(DIR.glob("Gerber_PCB1*.zip"))) as z:
        assert drills(b, z)["max_position_mm"] < 0.00001


@pytest.mark.external
@pytest.mark.skipif(not EASY.is_dir(), reason="EasyEDA Viewer fixtures")
def test_ra6e2(tmp_path):
    a = read_board(EASY / "pcb" / "PCB1.epcb2")
    d = open_design(EASY)
    b = d.read("PCB1")
    assert a.source_format == "EasyEDA Pro 2" and b.source_format == "EasyEDA Pro 3"
    zip_path = tmp_path / "多板工程.zip"
    with zipfile.ZipFile(zip_path, "w") as out:
        for path in EASY.rglob("*"):
            if path.suffix.lower() in {".eprj3", ".epcb2", ".efp2", ".epru", ".elib2", ".elibu"}:
                out.write(path, path.relative_to(EASY).as_posix())
    zipped = read_board(zip_path, "PCB1")
    assert zipped.source_format == b.source_format and len(zipped.pads) == len(b.pads)
    assert len(d.boards) == 4
    for pcb in [a, b]:
        assert len(pcb.pads) == 175 and len(pcb.vias) == 113
        assert not [i for i in pcb.issues if i.blocking]
        assert pcb.pad("H1.1").ref == "H1"


@pytest.mark.external
@pytest.mark.skipif(not (DIR / "pcb.json").is_file(), reason="external standard board")
def test_standard_zip_and_json(tmp_path):
    f = tmp_path / "标准版.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("设计/pcb.json", (DIR / "pcb.json").read_bytes())
        z.writestr("说明.txt", "hello")
    plain, packed = read_board(DIR / "pcb.json"), read_board(f)
    for board in (plain, packed):
        assert board.size == pytest.approx((64.998, 64.998))
        assert [
            len(x) for x in (board.layers, board.components, board.pads, board.vias, board.regions)
        ] == [2, 63, 207, 75, 3]
        assert len(board.nets) == 58
    assert plain.nets == packed.nets
