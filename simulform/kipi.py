"""File exchange with KiPI. No KiPI or Triangle code is loaded into Simulform."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import shapely as sh

from .board import DesignError
from .copper import GRID, check_terminals, physical_copper
from .scenario import resolve


def _polys(geometry):
    # KiPI's snapshot uses KiCad coordinates (y down), distances in mm.
    def ring(line):
        return [(x, -y) for x, y in list(line.coords)[:-1]]

    return [
        dict(outline=ring(p.exterior), holes=[ring(h) for h in p.interiors])
        for p in sh.get_parts(geometry)
        if p.geom_type == "Polygon" and not p.is_empty
    ]


def _zone_shapes(board, involved):
    """Avoid sub-grid slivers at pad/teardrop joins in KiPI's independent mesh.

    A rotated pad can overlap the edge of a teardrop by a fraction of a
    nanometre. Only remove a narrow edge when a trace already connects both.
    Never grow a conductor, bridge a gap, or split a polygon.
    """
    pro = board.source_format.startswith("EasyEDA Pro")
    pads = [p for p in board.pads if pro and p.net in involved and not p.drill]
    tree = sh.STRtree([p.outer() for p in pads]) if pads else None
    tracks = defaultdict(list)
    indices = {}
    for t in board.traces:
        if tree is not None and t.net in involved:
            tracks[t.net, t.layer].append(t)
    for r in board.regions:
        if r.net not in involved:
            continue
        g = r.geometry
        if tree is not None and g.geom_type == "Polygon" and not g.interiors:
            key = r.net, r.layer
            for i in sorted(tree.query(g, predicate="intersects")):
                if pads[i].net != r.net or r.layer not in pads[i].layers:
                    continue
                pad = tree.geometries[i]
                touch = g.intersection(pad)
                if not 0 < 2 * touch.area < GRID * touch.length or g.minimum_clearance <= 2 * GRID:
                    continue
                cut = g.difference(pad.buffer(GRID))
                if cut.is_empty or cut.geom_type != "Polygon" or cut.interiors:
                    continue
                if key not in indices:
                    indices[key] = sh.STRtree([t.shape() for t in tracks[key]])
                lines = indices[key]
                if any(
                    line.intersection(pad).area > GRID**2 and line.intersection(cut).area > GRID**2
                    for line in lines.geometries[lines.query(pad)]
                ):
                    g = cut
        yield r, g


def exchange(board, case):
    involved = case.validate(board)
    m = resolve(board, case.settings, involved)
    if any(q.distribution != "equal" and max(len(q.positive), len(q.negative)) > 1 for q in case.loads):
        raise DesignError("KiPI 多引脚负载采用均分电流，请先切换分流方式")
    check_terminals(board, case, physical_copper(board, involved))

    def xy(p):
        return p[0], -p[1]

    def pins(names):
        pads = [board.pad(name) for name in names]
        refs = {p.ref for p in pads}
        if len(refs) > 1 or not pads[0].ref:
            raise DesignError("KiPI 每组端子需要同一个元件的引脚")
        return dict(ref=pads[0].ref, net=pads[0].net, pins=[p.number for p in pads])

    copper = []
    dielectric = []
    for i, layer in enumerate(board.layers):
        thickness = m.copper_um[i] * 0.001
        bottom = m.thickness_mm - (m.z[i] + m.copper_um[0] * 0.0005 + thickness * 0.5)
        copper.append(dict(id=i, name=layer.name, index=i, thickness_mm=thickness, z_bottom_mm=bottom))
        if i:
            dielectric.append(
                dict(
                    above_layer=i - 1,
                    below_layer=i,
                    thickness_mm=copper[i - 1]["z_bottom_mm"] - bottom - thickness,
                )
            )
    stackup = dict(
        copper=copper,
        dielectrics=dielectric,
        board_thickness_mm=m.thickness_mm,
        from_board=not m.assumptions,
    )
    pads = []
    for p in board.pads:
        if p.net not in involved:
            continue
        # KiPI represents drill before plating. Here drill is the finished hole.
        grow = 0.002 * m.plating_um if p.drill and p.plated else 0.0
        drill = (max(p.drill, p.slot) + grow, p.drill + grow)
        if p.slot and 45 < (p.slot_angle - p.angle) % 180 < 135:
            drill = drill[::-1]
        pads.append(
            dict(
                id=p.ident,
                footprint=p.ref,
                number=p.number,
                net=p.net,
                position=xy(p.pos),
                pad_type=("pth" if p.plated else "npth") if p.drill else "smd",
                drill_mm=drill,
                angle_deg=p.angle,
                shapes={str(k): _polys(p.outer(k)) for k in p.layers},
            )
        )
    tracks = [
        dict(id=f"{t.ident}-{n}", net=t.net, layer=t.layer, width_mm=t.width, start=xy(a), end=xy(b))
        for t in board.traces
        if t.net in involved
        for n, (a, b) in enumerate(zip(t.points, t.points[1:]))
    ]
    vias = [
        dict(
            id=v.ident,
            net=v.net,
            position=xy(v.pos),
            diameter_mm=v.diameter,
            drill_mm=v.drill + 0.002 * m.plating_um,
            layers=list(v.layers),
            via_type="through" if len(v.layers) == len(board.layers) else "blind_buried",
        )
        for v in board.vias
        if v.net in involved
    ]
    outline = board.outline.difference(sh.union_all(board.holes)) if board.holes else board.outline
    zones = [
        dict(id=r.ident, net=r.net, name=r.ident, priority=0, filled={str(r.layer): _polys(geometry)})
        for r, geometry in _zone_shapes(board, involved)
    ]
    parts = [
        dict(
            id=c.ref,
            reference=c.ref,
            position=xy(c.pos),
            angle_deg=c.angle,
            value=str(c.value),
            side="bottom" if c.side else "top",
            footprint=c.footprint,
            pad_ids=[p["id"] for p in pads if p["footprint"] == c.ref],
        )
        for c in board.components
    ]
    snapshot = dict(
        format_version=1,
        board_name=board.title,
        source="Simulform",
        source_format=board.source_format,
        stackup=stackup,
        nets=[dict(code=n + 1, name=net) for n, net in enumerate(sorted(involved))],
        tracks=tracks,
        vias=vias,
        pads=pads,
        footprints=parts,
        zones=zones,
        outline=_polys(outline),
    )
    setup = dict(
        vrms=[
            dict(
                name="Source",
                output=pins(case.source.positive),
                ground=pins(case.source.negative),
                voltage=case.source.volts,
                kind="source",
            )
        ],
        loads=[
            dict(name=x.name, current=x.amps, supply=pins(x.positive), ground=pins(x.negative))
            for x in case.loads
        ],
        links=[
            dict(name=q.name, side_a=pins([q.a]), side_b=pins([q.b]), resistance=q.ohms) for q in case.links
        ],
        settings=dict(
            max_edge_mm=case.settings.mesh_mm,
            simplify_mm=0.0005,
            min_edge_mm=0.005,
            via_rules=[dict(kind="any", plating_mm=m.plating_um * 0.001)],
            rho_ohm_mm=m.rho_mm(case.settings.temperature_c),
            tcr_per_c=m.tcr,
        ),
    )
    return snapshot, setup


def write_ki(board, case, folder):
    d = Path(folder)
    d.mkdir(exist_ok=True, parents=True)
    snapshot, setup = exchange(board, case)
    first = d / "board.kipi.json"
    second = d / "board.kipi-setup.yml"
    first.write_text(json.dumps(snapshot, ensure_ascii=False, allow_nan=False), encoding="utf8")
    # JSON is a YAML subset accepted by PISetup.load.
    second.write_text(json.dumps(setup, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf8")
    return first, second
