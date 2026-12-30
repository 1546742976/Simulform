"""Manufactured conductor geometry shared by rendering, FEM and export."""

from collections import defaultdict

import shapely as sh
from shapely import Geometry, Point

from .board import Board, DesignError, area_only

GRID = 0.000001  # millimetres, far below the input precision


def _features(board, wanted):
    """Copper before drilling, clipped to the requested net/layer pairs."""
    for t in board.traces:
        if wanted(t.net, t.layer) and len(t.points) >= 2:
            yield t.net, t.layer, t.shape()
    for r in board.regions:
        if wanted(r.net, r.layer):
            yield r.net, r.layer, r.geometry
    for p in board.pads:
        layers = [k for k in p.layers if wanted(p.net, k)]
        if p.lands:
            for k in layers:
                shape = p.outer(k)
                if not shape.is_empty:
                    yield p.net, k, shape
        elif layers:
            shape = p.outer()
            for k in layers:
                yield p.net, k, shape
    for via in board.vias:
        layers = [k for k in via.layers if wanted(via.net, k)]
        if layers:
            shape = Point(via.pos).buffer(via.diameter * 0.5, quad_segs=12)
            for k in layers:
                yield via.net, k, shape


def physical_copper(board: Board, nets=None, *, drilled=True) -> dict[tuple[str, int], Geometry]:
    """Union copper separately per electrical net and layer. Never bridge a clearance."""
    pieces = defaultdict(list)
    cuts = defaultdict(list)

    def wanted(net, layer):
        return nets is None or net in nets

    for net, k, shape in _features(board, wanted):
        pieces[net, k].append(shape)
    if drilled:
        for p in board.pads:
            if p.drill:
                hole = p.hole()
                for k in p.layers:
                    cuts[k].append(hole)
        for v in board.vias:
            if v.start is not None and v.end is not None:
                hole = v.hole()
                for k in range(v.start, v.end + 1):
                    cuts[k].append(hole)
    result = {}
    holes = {k: sh.STRtree(ps + board.holes) for k, ps in cuts.items()} if drilled else {}
    for (net, k), shapes in pieces.items():
        g = sh.union_all(shapes, grid_size=GRID)
        if drilled:
            tree = holes.get(k)
            remove = (
                tree.geometries[tree.query(g, predicate="intersects")] if tree is not None else board.holes
            )
            if len(remove):
                g = sh.difference(g, sh.union_all(remove, grid_size=GRID), grid_size=GRID)
            if not sh.covers(board.outline, g):
                g = sh.intersection(g, board.outline, grid_size=GRID)
        if not g.is_empty:
            result[net, k] = area_only(g)
    return result


def _substantial(overlap, tolerance):
    # Long one-grid slivers can exceed the area threshold after coordinate
    # rounding. Test the overlap only; never erode the manufactured copper.
    return overlap.area > tolerance and not overlap.buffer(-GRID).is_empty


def check_terminals(board, case, planes):
    """Before joining ideal electrodes, require physical copper on each contact face.

    A pad entirely inside a larger drill can overlap the *hole* polygon. It
    must never become an ideal short to the barrel or another bonded pad.
    """
    unique = {board.pad(pin).ident for pin in case.pins()}
    for ident in sorted(unique):
        pad = board.by_id[ident]
        side = board.terminal_layer(pad)
        sheet = planes.get((pad.net, side))
        if sheet is None or not _substantial(
            sh.intersection(sheet, pad.outer(side), grid_size=GRID), GRID**2
        ):
            raise DesignError(
                f"{pad.name} ({pad.net}) 在 L{side + 1} 没有可接触的铜面。"
                "请核对钻孔、开槽、板框和焊盘，或改选有铜的端子。"
            )


def shorts(planes, tolerance=0.00001):
    """Return positive-area cross-net overlaps; mere numerical edge noise is ignored."""
    keys = list(planes)
    if not keys:
        return
    geoms = list(planes.values())
    tree = sh.STRtree(geoms)
    for i, j in tree.query(geoms).T:
        a, k = keys[i]
        b, l = keys[j]
        if i >= j or k != l or not a or not b or a == b:
            continue
        overlap = geoms[i].intersection(geoms[j])
        if _substantial(overlap, tolerance):
            yield a, b, k, overlap


def circuit_shorts(board, planes, nets, tolerance=0.00001):
    """Also find shorts to named nets *outside* the electrical solve.

    Each selected plane already excludes all drills, cutouts and off-board
    copper. Its intersection with a foreign feature therefore needs no full
    union of that other net. Skip unrelated layers and unrelated net pairs.
    """
    yield from shorts(planes, tolerance)
    selected = defaultdict(list)
    for (net, k), shape in planes.items():
        selected[k].append((net, shape))
    foreign = defaultdict(list)

    def other(net, k):
        return net and net not in nets and k in selected

    for net, k, shape in _features(board, other):
        foreign[k].append((net, shape))
    for k, features in foreign.items():
        tree = sh.STRtree([shape for _, shape in features])
        for net, copper in selected[k]:
            for index in tree.query(copper, predicate="intersects"):
                other_net, part = features[index]
                overlap = sh.intersection(copper, part, grid_size=GRID)
                if _substantial(overlap, tolerance):
                    yield net, other_net, k, overlap
