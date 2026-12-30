"""Regression checks for EasyEDA's library anchor before placement and mirroring."""

import json
import math
from pathlib import Path

import pytest
from shapely import box

from simulform.board import Board, DesignError, Layer, Pad, Region, Trace
from simulform.copper import GRID, physical_copper, shorts
from simulform.importer import read_board
from simulform.kipi import _zone_shapes

MIL = 0.0254
CENTER = (-500, -250)
SAMPLE = Path(".work/upstream/easyeda-viewer/samples/RA6E2-eprj3")


def board_bytes(*, bottom, angle, anchor):
    rows = []

    def record(tag, key, **body):
        rows.append(json.dumps({"type": tag, "id": key}) + "||" + json.dumps(body) + "|\n")

    record("DOCHEAD", "", docType="FOOTPRINT", uuid="local")
    if anchor is not None:
        record("CANVAS", "CANVAS", originX=anchor[0], originY=anchor[1])
    x, y = (-40, 30)
    record(
        "PAD",
        "smd",
        num="1",
        layerId=1,
        centerX=x + 12,
        centerY=y + 5,
        defaultPad={"padType": "RECT", "width": 8, "height": 4},
        padAngle=20,
    )
    record(
        "PAD",
        "via-pad",
        num="2",
        layerId=12,
        centerX=x + 50,
        centerY=y - 15,
        defaultPad={"padType": "OVAL", "width": 30, "height": 20},
        hole={"holeType": "SLOT", "width": 4, "height": 8},
        padAngle=30,
        relativeAngle=25,
        padOffsetX=2,
        padOffsetY=-1,
    )
    record(
        "PAD",
        "irregular",
        num="3",
        layerId=2,
        centerX=x - 45,
        centerY=y - 22,
        defaultPad={
            "padType": "POLY",
            "path": [x - 50, y - 25, "L", x - 40, y - 25, x - 40, y - 19, x - 50, y - 19, "Z"],
        },
    )
    record(
        "VIA", "barrel", centerX=x - 20, centerY=y - 15, viaType="NORMAL", viaDiameter=10, holeDiameter=5
    )
    record("POLY", "label", layerId=3, path=[x, y, "L", x + 10, y + 15], width=1)
    record("DOCHEAD", "", docType="PCB", uuid="pcb")
    record("CANVAS", "CANVAS", originX=900, originY=-800)
    record("LAYER", ["LAYER", 1], layerType="TOP", layerName="Top")
    record("LAYER", ["LAYER", 2], layerType="BOTTOM", layerName="Bottom")
    record("POLY", "edge", layerId=11, path=["R", -750, 0, 500, 500], width=1)
    record(
        "COMPONENT",
        "part",
        layerId=2 if bottom else 1,
        x=CENTER[0],
        y=CENTER[1],
        angle=angle,
        attrs={"Footprint": "local", "Designator": "U1"},
    )
    for num, pin in (("1", "smd"), ("2", "via-pad"), ("3", "irregular"), ("barrel", "barrel")):
        record("PAD_NET", ["PAD_NET", "part", num, pin], padNet="P" + num)
    return "".join(rows).encode()


@pytest.mark.parametrize("bottom", [False, True])
@pytest.mark.parametrize("angle", [0, 90, -90, 180, 32.5])
def test_footprint_offset_applied_once_to_every_primitive(tmp_path, bottom, angle):
    file = tmp_path / "原点.epcb2"
    raw = board_bytes(bottom=bottom, angle=angle, anchor=(-40, 30))
    file.write_bytes(raw)
    board = read_board(file)
    assert not board.issues
    assert board.origin == pytest.approx((900 * MIL, -800 * MIL))
    assert board.components[0].pos == pytest.approx(tuple(v * MIL for v in CENTER))
    sign = -1 if bottom else 1

    def placed(dx, dy):
        # Independent complex rotation of an offset relative to the footprint anchor.
        rotated = complex(dx, sign * dy) * complex(
            math.cos(math.radians(angle)), math.sin(math.radians(angle))
        )
        return ((CENTER[0] + rotated.real) * MIL, (CENTER[1] + rotated.imag) * MIL)

    smd = board.pad("U1.1")
    assert smd.pos == pytest.approx(placed(12, 5))
    assert smd.layers == (int(bottom),) and smd.angle == angle + sign * 20
    assert smd.net == "P1"
    plated = board.pad("U1.2")
    assert plated.hole_center == pytest.approx(placed(50, -15))
    assert plated.layers == (0, 1)
    assert plated.slot_angle == pytest.approx(angle + sign * 55 + 90)
    offset = complex(2, -1) * complex(math.sqrt(3) / 2, 0.5)
    assert plated.pos == pytest.approx(placed(50 + offset.real, -15 + offset.imag))
    poly = board.pad("U1.3")
    assert poly.layers == (int(not bottom),)
    assert poly.outer().centroid.coords[0] == pytest.approx(placed(-45, -22))
    assert board.vias[0].pos == pytest.approx(placed(-20, -15))
    assert board.vias[0].net == "Pbarrel"
    assert board.silk[0].layer == int(bottom)
    assert board.silk[0].points[0] == pytest.approx(placed(0, 0))
    assert board.silk[0].points[1] == pytest.approx(placed(10, 15))
    assert file.read_bytes() == raw


def test_absent_origin_is_zero(tmp_path):
    file = tmp_path / "zero.epcb2"
    results = []
    for anchor in (None, (0, 0)):
        file.write_bytes(board_bytes(angle=30, bottom=True, anchor=anchor))
        board = read_board(file)
        results.append(([p.pos for p in board.pads], board.vias[0].pos, board.silk[0].points))
    assert results[0] == results[1]


def test_invalid_origin_is_reported(tmp_path):
    file = tmp_path / "bad.epcb2"
    file.write_bytes(board_bytes(angle=0, bottom=False, anchor=("NaN", 10)))
    with pytest.raises(DesignError, match="原点"):
        read_board(file)


@pytest.mark.external
@pytest.mark.skipif(not SAMPLE.is_dir(), reason="EasyEDA Viewer fixtures")
def test_ra6e2_fine_mesh_return_balance():
    from scripts.validate_easyeda import solution, test_case

    board = read_board(SAMPLE, "PCB1")
    result = solution(board, test_case(board, standard=False, h=0.08))
    # The reference solver uses a different clearance and slot barrel model.
    drop = result["load"]["drop_v"]
    assert drop == pytest.approx(0.483475e-3, abs=2e-9)
    assert drop == pytest.approx(0.48675146e-3, rel=0.01)
    assert result["kcl_error_a"] < 1e-8
    assert result["power_error"] < 1e-7


@pytest.mark.external
@pytest.mark.skipif(not SAMPLE.is_dir(), reason="EasyEDA Viewer fixtures")
def test_ra6e2_decoupling_pads_do_not_short_other_nets():
    b = read_board(SAMPLE, "PCB1")
    assert not list(shorts(physical_copper(b)))
    c10 = b.pad("C10.1")
    assert c10.pos == pytest.approx((5435.3245 * MIL, (-2602.58 - 16.7323) * MIL), abs=1e-8)
    assert b.pad("C10.2").net == "P213" and b.pad("C11.2").net == "P212"
    assert b.pad("C10.2").outer().distance(b.pad("C11.2").outer()) > 0.5
    changed = [(r, g) for r, g in _zone_shapes(b, {"GND", "+5V"}) if g is not r.geometry]
    assert {"e219", "e221", "e222"} <= {r.ident for r, _ in changed}
    assert sum(g.difference(r.geometry).area for r, g in changed) < 1e-12
    assert sum(r.geometry.area - g.area for r, g in changed) < 1e-5


def sample_joint(gap, *, trace_net="P", trace_layer=0, fmt="EasyEDA Pro 2", bridge=True, drill=0):
    b = Board("anchor", fmt, [Layer("Top"), Layer("Bottom")])
    b.pads.append(Pad("p", "U1", "1", "P", (-0.5, 0), (0,), 1, 1, drill=drill))
    b.regions.append(Region("r", "P", 0, box(gap, -0.4, 1, 0.4)))
    if bridge:
        b.traces.append(Trace("track", trace_net, trace_layer, ((-0.35, 0), (0.5, 0)), 0.12))
    return b


def test_foreign_mesh_sliver_cleanup_is_local_and_does_not_change_the_board():
    b = sample_joint(-GRID / 4)
    original = b.regions[0].geometry
    [(r, g)] = _zone_shapes(b, {"P"})
    assert r.geometry is original and r.geometry.bounds[0] == -GRID / 4
    assert original.covers(g)
    assert g.area < original.area and original.area - g.area < 2 * GRID
    assert b.pads[0].outer().distance(g) == pytest.approx(GRID, abs=1e-15)
    line = b.traces[0].shape()
    assert line.intersection(b.pads[0].outer()).area > 0.01
    assert line.intersection(g).area > 0.01


@pytest.mark.parametrize(
    "gap,options",
    [
        (GRID / 4, {"bridge": False}),  # even a sub-grid open clearance is never filled
        (0.04, {"bridge": False}),
        (-GRID / 4, {"bridge": False}),  # no independent conductor
        (-GRID / 4, {"trace_layer": 1}),  # line on opposite side
        (-GRID / 4, {"trace_net": "other"}),  # unrelated line
        (-GRID / 4, {"fmt": "EasyEDA Std"}),
        (-GRID / 4, {"drill": 0.4}),
        (-0.1, {}),  # real positive-area joint
    ],
)
def test_no_gap_bridge_or_loss_of_intended_contact(gap, options):
    b = sample_joint(gap, **options)
    [(r, g)] = _zone_shapes(b, {"P", "other"})
    assert g is r.geometry
    assert g.intersects(b.pads[0].outer()) == (gap <= 0)
    if gap > 0:
        assert g.distance(b.pads[0].outer()) == pytest.approx(gap)
