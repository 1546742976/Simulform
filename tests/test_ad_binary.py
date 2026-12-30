"""Binary PCB 6 without an installed CAD program or a checked-in vendor board."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
from struct import pack, pack_into

import pytest

from simulform.board import DesignError
from simulform.copper import physical_copper
from simulform.dc import simulate
from simulform.importer import read_board
from simulform.project import Project
from simulform.readers.altium import read_altium, stackup
from simulform.readers.altium_binary import MAGIC, layer_id
from simulform.scenario import Load, Scenario, Settings, Source


def _compound(streams):
    """A tiny version 3 compound file. All five payloads fit in the mini stream."""
    free, end, fat_sector = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD

    def table(values):
        return pack("<128I", *(values + [free] * (128 - len(values))))

    def directory(name, kind, child=free, start=end, length=0, left=free, right=free, color=1):
        buf = bytearray(128)
        label = (name + "\0").encode("utf-16le")
        buf[: len(label)] = label
        pack_into("<HBBIII", buf, 64, len(label), kind, color, left, right, child)
        pack_into("<IQ", buf, 116, start, length)
        return buf

    # Three sectors of directory, one mini FAT, the mini stream, then FAT.
    tree = [
        ("Nets6", free, free, 0),
        ("Pads6", 1, free, 1),
        ("Vias6", 3, 9, 1),
        ("Board6", free, free, 0),
        ("Tracks6", 7, free, 1),
    ]
    entries = []
    mini = bytearray()
    links = []
    for i, (name, left, right, color) in enumerate(tree):
        data = streams[name]
        first = len(links)
        count = (len(data) + 63) // 64
        links.extend([*range(first + 1, first + count), end])
        mini.extend(data.ljust(64 * count, b"\0"))
        entries.extend(
            [
                directory(name, 1, 2 + 2 * i, start=0, left=left, right=right, color=color),
                directory("Data", 2, start=first, length=len(data)),
            ]
        )
    root = directory("Root Entry", 5, 5, 4, len(mini))
    folders = (root + b"".join(entries)).ljust(1536, b"\0")
    chunks = (len(mini) + 511) // 512
    links_main = [1, 2, end, end, *range(5, 4 + chunks), end, fat_sector]
    header = bytearray(512)
    header[:8] = MAGIC
    pack_into("<HHHHH", header, 24, 62, 3, 0xFFFE, 9, 6)
    pack_into("<9I", header, 40, 0, 1, 0, 0, 4096, 3, 1, end, 0)
    pack_into("<109I", header, 76, 4 + chunks, *([free] * 108))
    return bytes(header + folders + table(links) + mini.ljust(chunks * 512, b"\0") + table(links_main))


def _block(content):
    return pack("<I", len(content)) + content


def _common(layer, net):
    return pack("<BHHHHI", layer, 0, net, 65535, 65535, 0)


HEADER = "|LAYER1NEXT=39|LAYER39NEXT=2|LAYER2NEXT=32|PLANE1NETNAME=gnd|VX0=0|VY0=0|VX1=440mil|VY1=0|VX2=440mil|VY2=200mil|VX3=0|VY3=200mil|"
NETS = ("POS", "NEG", "GND")
PADS = [(0, 40, 50), (0, 400, 50), (1, 40, 150), (1, 400, 150), (2, 250, 100)]
TRACKS = [(1, 0, 50), (1, 1, 150), (39, 2, 100)]


def _binary(drill_shape=2, before=b""):
    # Geometry is in 1/10000 mil. An extra pad on the plane tests the
    # square-looking inner layer byte and a rotated oblong drill.
    pads = bytearray(before)
    for i, (net, x, y) in enumerate(PADS):
        special = i == 4
        raw = _common(74 if special else 1, net)
        raw += pack("<9i", x * 10000, y * 10000, *([400000] * 6), 100000 if special else 0)
        raw += pack("<3BdB", 2, 2, 2, 0.0, 1)
        extra = bytearray(596)
        extra[252] = 1
        pack_into("<Bid", extra, 262, drill_shape, 250000, 90.0)
        pads += (
            b"\x02"
            + _block(bytes([1, 49 + i]))
            + _block(b"") * 3
            + _block(raw)
            + _block(extra if i in (0, 4) else b"")
        )
    tracks = b"".join(
        b"\x04" + _block(_common(layer, net) + pack("<5i", 400000, y * 10000, 4000000, y * 10000, 400000))
        for layer, net, y in TRACKS
    )
    via = _common(74, 2) + pack("<4iBB", 3000000, 1000000, 200000, 100000, 39, 32)
    return _compound(
        {
            "Board6": _block(HEADER.encode("ascii")),
            "Nets6": b"".join(_block(("|NAME=" + net + "|").encode("ascii")) for net in NETS),
            "Pads6": pads,
            "Tracks6": tracks,
            "Vias6": b"\x03" + _block(via),
        }
    )


def _ascii():
    records = ["|RECORD=Board" + HEADER]
    records.extend(f"|RECORD=Net|ID={i}|NAME={name}|" for i, name in enumerate(NETS))
    for i, (net, x, y) in enumerate(PADS):
        detail = (
            "LAYER=MULTILAYER|HOLESIZE=10mil|HOLEWIDTH=25mil|HOLETYPE=2|HOLEROTATION=90"
            if i == 4
            else "LAYER=TOP|HOLETYPE=1|HOLESIZE=0mil"
        )
        records.append(
            f"|RECORD=Pad|NET={net}|X={x}mil|Y={y}mil|XSIZE=40mil|YSIZE=40mil|SHAPE=RECTANGLE|{detail}|"
        )
    for layer, net, y in TRACKS:
        records.append(
            f"|RECORD=Track|NET={net}|LAYER={layer_id(layer)}|X1=40mil|X2=400mil|Y1={y}mil|Y2={y}mil|WIDTH=40mil|"
        )
    records.append(
        "|RECORD=Via|NET=2|STARTLAYER=PLANE1|ENDLAYER=BOTTOM|X=300mil|Y=100mil|DIAMETER=20mil|HOLESIZE=10mil|"
    )
    return "\n".join(records).encode("ascii")


def _case():
    settings = Settings(mesh_mm=0.25, precise=True, rho20=1.724e-8, copper_um=[35] * 4, gaps_mm=[0.2] * 3)
    return Scenario(
        "paired strips", Source(("P0",), ("P2",), 1), [Load("sink", ("P1",), ("P3",), 1)], settings=settings
    )


def test_binary_ascii_geometry_voltage_and_project(tmp_path):
    binary = tmp_path / "板.PcbDoc"
    binary.write_bytes(_binary())
    ascii_file = tmp_path / "副本.PcbDoc"
    ascii_file.write_bytes(_ascii())
    ref = tmp_path / "板.PrjPcb"
    ref.write_text("[Document1]\nDocumentPath=板.PcbDoc\n", "utf8")
    for p in (binary, ascii_file, ref):
        b = read_board(p)
        assert [v.name for v in b.layers] == ["TOP", "PLANE1", "MID1", "BOTTOM"]
        assert {i.net for i in b.issues if i.blocking} == {"GND"}
        assert len(b.traces) == 2 and all(t.layer == 0 for t in b.traces)
        assert b.vias[0].layers == (1, 2, 3)
        slot = b.pad("P4")
        assert slot.drill == pytest.approx(0.254)
        assert slot.slot == pytest.approx(0.635)
        x0, y0, x1, y1 = slot.hole().bounds
        assert (x1 - x0, y1 - y0) == pytest.approx((0.254, 0.635))
        app = Project(b, [_case()])
        saved = tmp_path / "实验.sform"
        app.save(saved)
        app = Project.load(saved)
        assert app.board.fingerprint == b.fingerprint
        if p != ref:
            assert b.fingerprint == sha256(p.read_bytes()).hexdigest()
        result = simulate(app.board, app.case)
        # Each rail has an 8-square gap between equipotential electrodes.
        assert result.loads[0].drop_v == pytest.approx(16 * 1.724e-8 / 35e-6, rel=0.002)
        assert result.electrical.kcl_error_a < 1e-7
        app.case.source.negative = ("P4",)
        with pytest.raises(DesignError, match="内电层"):
            simulate(app.board, app.case)
    binary.write_bytes(_binary(0))
    with pytest.raises(DesignError, match="原板图已变更"):
        Project.load(saved)


def _marker(layer, x, *, net=65535, drill=False, plated=False, inner=False, slot=False):
    dims = [0, 250000 if slot else 0] * 3 if drill else [80000] * 6
    raw = _common(layer, net) + pack("<9i", x * 10000, 500000, *dims, 100000 if drill else 0)
    raw += pack("<3BdB", 1, 1, 1, 0.0, int(plated))
    extra = bytearray(596 if inner or slot else 0)
    if inner:
        pack_into("<i", extra, 0, 100000)
        pack_into("<i", extra, 116, 100000)
    if slot:
        pack_into("<Bid", extra, 262, 2, 250000, 90.0)
    return b"\x02" + _block(b"") * 4 + _block(raw) + _block(extra)


def test_mask_markers_and_unplated_round_and_slotted_cuts():
    markers = _marker(72, 110) + _marker(38, 120)
    holes = _marker(74, 170, drill=True) + _marker(74, 250, drill=True, slot=True)
    board = read_altium(_binary(before=markers + holes), "openings")
    assert board.pads[0].ident == "P4" and len(board.pads) == 5
    assert [i.net for i in board.issues] == ["GND"]
    assert len(board.holes) == 2 and board.holes[1].area > board.holes[0].area
    for layer in (2, 3):
        board.traces.append(replace(board.traces[0], layer=layer))
    drilled = physical_copper(board)
    full = physical_copper(board, drilled=False)
    expected = sum(g.area for g in board.holes)
    for layer in (0, 2, 3):
        key = ("POS", layer)
        assert full[key].area - drilled[key].area == pytest.approx(expected, abs=1e-6)
        assert all(drilled[key].intersection(h).area < 1e-6 for h in board.holes)
    assert full["NEG", 0].area == pytest.approx(drilled["NEG", 0].area)
    a = read_altium(
        _ascii()
        + b"\n|RECORD=Pad|LAYER=MULTILAYER|X=250mil|Y=50mil|SHAPE=ROUND|XSIZE=0|YSIZE=25mil|PLATED=FALSE|HOLETYPE=2|HOLESIZE=10mil|HOLEWIDTH=25mil|HOLEROTATION=90|",
        "ascii",
    )
    assert a.holes[0].area == pytest.approx(board.holes[1].area)
    assert simulate(a, _case()).loads[0].drop_v > 16 * 1.724e-8 / 35e-6


@pytest.mark.parametrize(
    "record",
    [
        _marker(37, 140, net=0),
        _marker(72, 140, net=1),
        _marker(74, 140, drill=True, plated=True),
        _marker(74, 140, drill=True, net=0),
        _marker(74, 140, drill=True, inner=True),
        _marker(38, 140, drill=True),
    ],
    ids=["mask-net", "mechanical-net", "plated", "connected", "inner-copper", "mask-with-drill"],
)
def test_unresolved_markers_stay_blocking(record):
    b = read_altium(_binary(before=record), "resolve")
    assert b.pads[0].ident == "P0" and not b.holes
    assert any(q.source_id == "P0" and q.blocking for q in b.issues)


def test_hole_type_and_plane_sequence():
    a = read_altium(_binary(0), "round")
    assert not any("方孔" in i.message for i in a.issues)
    a = read_altium(_binary(1), "square")
    assert [i.source_id for i in a.issues if "方孔" in i.message] == ["P4"]
    a = read_altium(_binary(3), "unknown")
    assert any("孔型" in i.message for i in a.issues)
    assert layer_id(54) == "PLANE16"
    with pytest.raises(DesignError, match="实际层序"):
        read_altium(_ascii().replace(b"LAYER39NEXT=2", b"LAYER39NEXT=1"), "cyclic")
    a = read_altium(_ascii() + b"\n|RECORD=Polygon|LAYER=PLANE1|NET=1|POLYGONTYPE=Split Plane|", "split")
    assert sorted(i.net for i in a.issues) == ["GND", "NEG"]


def test_v9_layer_ids_avoid_name_collisions():
    info = {}
    for i, code in enumerate((0x01000001, 0x01010003, 0x01000009, 0x0100FFFF)):
        prefix = f"V9_STACK_LAYER{i * 2 + 1}_"
        info.update(
            {prefix + "NAME": "same", prefix + "COPTHICK": f"{i + 1}mil", prefix + "LAYERID": str(code)}
        )
    layers, ids = stackup(info, defaultdict(list))
    assert ids == {"TOP": 0, "PLANE3": 1, "MID8": 2, "BOTTOM": 3}
    assert [l.copper_um for l in layers] == pytest.approx([25.4, 50.8, 76.2, 101.6])


def _external_file(key):
    from scripts.validate_ad import FIXTURES, ROOT

    name, digest = FIXTURES[key]
    path = ROOT / ".work" / name
    if not path.is_file():
        pytest.skip(f"External PCB 6 reference {name} not found")
    assert sha256(path.read_bytes()).hexdigest() == digest
    return path


@pytest.mark.external
@pytest.mark.parametrize(
    "key,step,drop_mv",
    [
        ("card", 0.18, 15.484070),
        ("card", 0.09, 15.497698),
        ("coupon", 0.25, 70.580497),
        ("via", 0.25, 38.216319),
        ("m2", 0.3, 10.037334),
    ],
)
def test_real_binary_to_voltage(key, step, drop_mv):
    from scripts.validate_ad import load_case

    b = read_board(_external_file("coupon" if key == "via" else key))
    if key == "card":
        from_project = read_board(_external_file("project"))
        assert from_project.pads == b.pads
        assert from_project.traces == b.traces
        b = from_project
    assert b.source_format == "Altium PCB 6"
    assert not [q for q in b.issues if q.blocking]
    result = simulate(b, load_case(key, step))
    assert not result.assumptions
    assert result.loads[0].drop_v * 1000 == pytest.approx(drop_mv, abs=0.005)
    assert result.electrical.kcl_error_a < 1e-7
    assert result.electrical.power_error < 1e-6
    if key == "via":
        currents = [abs(q["current_a"]) for q in result.branches() if q["kind"] == "via"]
        assert currents == pytest.approx([1.0, 1.0], abs=1e-6)


@pytest.mark.external
def test_real_ad_vertical_drills_and_negative_layers():
    board = read_board(_external_file("slots"))
    assert not any("方孔" in issue.message for issue in board.issues)
    for name in ("ENC1.M1", "ENC1.M2"):
        pad = board.pad(name)
        assert (pad.drill, pad.slot, pad.slot_angle) == pytest.approx((1.6, 3, 90), abs=2e-6)
    assert not board.issues and len(board.pads) == 1318
    board = read_board(_external_file("planes"))
    assert len(board.layers) == 4
    assert all(v.layers == (0, 1, 2, 3) for v in board.vias)
    assert [l.dielectric_mm for l in board.layers[:-1]] == pytest.approx([0.07112, 0.32004, 0.07112])
    assert {i.net for i in board.issues if i.blocking} == {"P1V_PLANE_TEST", "GND"}
    assert all(t.layer not in {1, 2} for t in board.traces)


@pytest.mark.external
def test_bare_drills_on_real_boards():
    b = read_board(_external_file("mechanical"))
    assert not b.issues and len(b.holes) == 3
    assert {p.ident for p in b.pads}.isdisjoint({"P262", "P263", "P270"})
    assert b.pad("P264").ident == "P264"
    x0, y0, x1, y1 = b.holes[-1].bounds
    assert (x1 - x0, y1 - y0) == pytest.approx((1.6, 3.45), abs=2e-6)
    b = read_board(_external_file("markers"))
    assert b.pads[0].ident == "P7"
    assert {q.source_id for q in b.issues if q.blocking} == {"P15", "P16", "P17"}


def _stack_coupon(binary, *, top=40, mid=20, bottom=40, layer=3, mode=1, removed=False):
    """Two PTH electrodes. Both ends of the trace stop 15 mil from the drill centre."""
    header = (
        "|LAYER1NEXT=3|LAYER3NEXT=2|LAYER2NEXT=32|"
        "VX0=0|VY0=0|VX1=440mil|VY1=0|VX2=440mil|VY2=200mil|VX3=0|VY3=200mil|"
    )
    rows = ["|RECORD=Board" + header]
    rows.extend(f"|RECORD=Net|ID={i}|NAME={name}|" for i, name in enumerate(NETS))
    pads = bytearray()
    for i, (net, x, y) in enumerate(PADS[:4]):
        # Physical stack order is TOP, MID2, MID1, BOTTOM. Full-stack
        # pads store Mid1 in the main body, Mid2 in the first extra pair.
        w, m, b = (top, mid if mode == 1 else 20, bottom) if not net else (40, 40, 40)
        code, drill, flag = (74, 10, mode) if not net else (1, 0, 0)
        raw = _common(code, net) + pack("<9i", *(v * 10000 for v in (x, y, w, w, m, m, b, b, drill)))
        raw += pack("<3Bd3B", 1, 1, 1, 0.0, 1, 0, flag)
        extra = bytearray()
        if flag == 2 or (removed and not net):
            extra = bytearray(628)
            pack_into("<i", extra, 0, mid * 10000)
            pack_into("<i", extra, 116, mid * 10000)
            extra[232] = 1
            if removed:
                extra[596 + layer - 1] = 1
        pads += b"\x02" + _block(bytes([1, 49 + i])) + _block(b"") * 3 + _block(raw) + _block(extra)
        detail = f"|MIDLAYER2XSIZE={mid}mil|MIDLAYER2YSIZE={mid}mil" if flag == 2 else ""
        rows.append(
            f"|RECORD=Pad|NAME={i + 1}|NET={net}|LAYER={layer_id(code)}|X={x}mil|Y={y}mil"
            f"|PADMODE={flag}|XSIZE={w}mil|YSIZE={w}mil|SHAPE=ROUND|PLATED=TRUE|HOLESIZE={drill}mil"
            f"|XSIZEMID={m}mil|YSIZEMID={m}mil|XSIZEBOT={b}mil|YSIZEBOT={b}mil{detail}|"
        )
    tracks = bytearray()
    for net, side, x1, x2, y, width in [(0, layer, 55, 385, 50, 2), (1, 1, 40, 400, 150, 20)]:
        raw = _common(side, net) + pack("<5i", *(v * 10000 for v in (x1, y, x2, y, width)))
        tracks += b"\x04" + _block(raw)
        rows.append(
            f"|RECORD=Track|NET={net}|LAYER={layer_id(side)}|X1={x1}mil|X2={x2}mil"
            f"|Y1={y}mil|Y2={y}mil|WIDTH={width}mil|"
        )
    if not binary:
        return "\n".join(rows).encode("ascii")
    via = _common(74, 2) + pack("<4iBB", 2200000, 1000000, 200000, 100000, 1, 32)
    return _compound(
        {
            "Board6": _block(header.encode("ascii")),
            "Nets6": b"".join(_block(("|NAME=" + net + "|").encode("ascii")) for net in NETS),
            "Pads6": pads,
            "Tracks6": tracks,
            "Vias6": b"\x03" + _block(via),
        }
    )


def _stack_case():
    case = _case()
    case.settings.plating_um = 20
    case.settings.mesh_mm = 0.06
    case.loads[0].amps = 0.1
    return case


@pytest.mark.parametrize("binary", [False, True], ids=["ascii", "ole"])
@pytest.mark.parametrize("layer", [3, 32], ids=["inner", "bottom"])
def test_different_lands_disconnect_and_restore_the_correct_layer(tmp_path, binary, layer):
    from simulform.scenario import resolve
    from simulform.signals.route import connected_path

    pcb = tmp_path / "pad-stack.PcbDoc"
    ref = tmp_path / "layout.PrjPcb"
    ref.write_text("[Document1]\nDocumentPath=pad-stack.PcbDoc\n", "utf8")
    case = _stack_case()
    for size in (20, 40):
        # Opposite external width makes both false opens and false
        # connections observable. The trace is 2 mil wide, including its round ends.
        options = {"mid": size} if layer == 3 else {"bottom": size}
        pcb.write_bytes(_stack_coupon(binary, top=60 - size, layer=layer, **options))
        direct = read_board(pcb)
        assert direct.fingerprint == sha256(pcb.read_bytes()).hexdigest()
        project = Project(read_board(ref), [case])
        project.save(tmp_path / "verify.sform")
        app = Project.load(project.path)
        board = app.board
        assert board.pads == direct.pads and board.fingerprint == project.board.fingerprint
        assert not board.issues
        a, b = (board.pad(k) for k in ("P0", "P1"))
        k = 1 if layer == 3 else 3
        assert a.outer(k).distance(board.traces[0].shape()) == pytest.approx(0.1016 if size == 20 else 0)
        materials = resolve(board, case.settings, case.validate(board))
        if size == 20:
            with pytest.raises(DesignError, match="供电断路"):
                simulate(board, app.case)
            with pytest.raises(DesignError, match="未找到连续"):
                connected_path(board, a, b, materials)
        else:
            result = simulate(board, app.case)
            assert 0 < result.loads[0].drop_v < 0.02
            assert result.electrical.kcl_error_a < 1e-8
            segments, _ = connected_path(board, a, b, materials)
            assert segments[0].layer == k
            currents = [q["current_a"] for q in result.branches() if q["id"] == "P0"]
            assert currents == pytest.approx([0.1] * k + [0.0] * (3 - k), abs=1e-8)


@pytest.mark.parametrize("binary", [False, True])
def test_full_stack_uses_layer_id_not_display_order(binary):
    from simulform.board_report import layout

    b = read_altium(_stack_coupon(binary, mid=40, mode=2), "Mid2")
    p = b.pad("P0")
    assert [b.layers[k].name for k in p.layers] == ["TOP", "MID2", "MID1", "BOTTOM"]
    assert [p.outer(k).bounds[2] - p.outer(k).bounds[0] for k in p.layers] == pytest.approx(
        [1.016, 1.016, 0.508, 1.016]
    )
    assert [layers for layers, _ in layout(b)["pads"][:2]] == [[1, 2, 4], [3]]
    assert simulate(b, _stack_case()).loads[0].drop_v > 0
    other = read_altium(_stack_coupon(binary, mid=40, mode=2, layer=2), "Mid1")
    with pytest.raises(DesignError, match="供电断路"):
        simulate(other, _stack_case())
    same = read_altium(_stack_coupon(binary, mid=40), "uniform")
    assert all(not q.lands for q in same.pads)


def test_removed_inner_land_keeps_the_plated_wall():
    board = read_altium(_stack_coupon(True, mid=40, removed=True), "removed")
    p = board.pad("P0")
    assert p.layers == (0, 1, 2, 3) and p.outer(1).is_empty and not p.outer(2).is_empty
    with pytest.raises(DesignError, match="供电断路"):
        simulate(board, _stack_case())
    # A connection to the far side must still traverse the stripped layer.
    board.traces[0] = replace(board.traces[0], layer=3)
    result = simulate(board, _stack_case())
    assert [q["current_a"] for q in result.branches() if q["id"] == "P0"] == pytest.approx(
        [0.1] * 3, abs=1e-8
    )


def test_bottom_face_controls_contacts_and_exchange():
    from simulform.kipi import exchange

    def mounted(bottom):
        raw = _stack_coupon(False, top=20, mid=40, bottom=bottom)
        raw = raw.replace(b"RECORD=Pad|", b"RECORD=Pad|COMPONENT=0|")
        return read_altium(
            raw + b"\n|RECORD=Component|ID=0|SOURCEDESIGNATOR=J1|LAYER=BOTTOM|X=0mil|Y=0mil|",
            "bottom",
        )

    case = _stack_case()
    board = mounted(30)
    assert board.terminal_layer(board.pad("P0")) == 3
    result = simulate(board, case)
    assert [q["current_a"] for q in result.branches() if q["id"] == "P0"] == pytest.approx(
        [0, -0.1, -0.1], abs=1e-8
    )
    snapshot, _ = exchange(board, case)
    shapes = snapshot["pads"][0]["shapes"]
    spans = []
    for i in range(4):
        xs = [x for x, y in shapes[str(i)][0]["outline"]]
        spans.append(max(xs) - min(xs))
    assert spans == pytest.approx([0.508, 1.016, 1.016, 0.762])
    no_land = mounted(0)
    assert no_land.pad("P0").outer(3).is_empty
    for fn in (simulate, exchange):
        with pytest.raises(DesignError, match="L4 没有可接触"):
            fn(no_land, case)


def test_canvas_selects_only_the_land_on_the_active_layer(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from simulform.ui.canvas import Canvas

    app = QApplication.instance() or QApplication([])
    view = Canvas()
    board = read_altium(_stack_coupon(True, top=20, mid=40), "view")
    view.set_board(board)
    view.scale = 200
    pad = board.pad("P0")
    point = QPointF(pad.pos[0], pad.pos[1] + 0.38)
    assert view.hit(point) is None
    view.set_layer(1)
    assert view.hit(point) is pad
    assert not view.grab().isNull()
    view.close()
    app.processEvents()


def test_unknown_stack_diagnostics_are_limited_to_affected_nets():
    malformed = _stack_coupon(False, mid=40).replace(
        b"XSIZEMID=40mil", b"XSIZEMID=40mil|SHAPEMID=UNKNOWN", 1
    )
    b = read_altium(malformed, "unresolved")
    assert [(q.net, q.source_id) for q in b.issues if q.blocking] == [("POS", "P0")]
    with pytest.raises(DesignError, match="逐层焊盘"):
        simulate(b, _stack_case())
    other = _stack_coupon(False, mid=40) + (
        b"\n|RECORD=Pad|NET=2|LAYER=MULTILAYER|X=220mil|Y=100mil|PADMODE=2|"
        b"XSIZE=20mil|YSIZE=20mil|SHAPE=ROUND|HOLESIZE=10mil|"
    )
    b = read_altium(other, "other net")
    assert [(q.net, q.source_id) for q in b.issues if q.blocking] == [("GND", "P4")]
    assert simulate(b, _stack_case()).loads[0].voltage_v > 0.9


@pytest.mark.external
def test_ad_full_stack_and_removed_lands_on_real_boards():
    board = read_board(_external_file("m2"))
    pads = [p for p in board.pads if p.lands]
    assert len(pads) == 9
    for p in pads:
        assert p.name == "J1.SCREW" and p.net == "GND"
        assert [p.outer(k).bounds[2] - p.outer(k).bounds[0] for k in p.layers] == pytest.approx(
            [0.6096, 0.707898, 0.707898, 0.6096]
        )
    board = read_board(_external_file("slots"))
    p = board.pad("J12.E")
    assert [k for k in p.layers if not p.outer(k).is_empty] == [0, 5]
    assert not p.plated and p.drill > 0
    p = board.pad("J2.2")
    assert [k for k in p.layers if p.outer(k).is_empty] == [1]
    assert p.net == "GND" and p.plated and p.drill > 0
