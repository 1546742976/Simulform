"""Extract a passive network between verified board contacts on one signal net.

The physical shapes decide connectivity. Trace centrelines are used only for
distance and parasitics, after clipping, drilling and separating copper islands.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from itertools import pairwise

import shapely as sh
from shapely.ops import substring

from ..board import DesignError, Pad, Region, Trace, Via, area_only
from ..copper import GRID, _features, circuit_shorts
from ..network import Nodes
from ..scenario import resolve
from .route import Segment, trace_mode
from .schema import check_abort

MAX_EDGES = 256
MAX_FEATURES = 30000


@dataclass(frozen=True)
class Edge:
    a: int
    b: int
    r_ohm: float  # A reduced sheet can have signed couplings, unlike a trace.
    l_h: float
    c_f: float  # Total, not the capacitance of each end of a pi section.


@dataclass(frozen=True)
class Network:
    source: int
    loads: dict[str, int]
    probes: dict[int, int]
    edges: tuple[Edge, ...]
    notes: tuple[str, ...]
    missing: dict[int, str]
    sources: dict[str, int] = field(default_factory=dict)
    # Each sensor is (edge index, multiplier for I(edge.a -> edge.b), polarity).
    sensors: dict[int, tuple[int, int, str]] = field(default_factory=dict)
    positions: dict[int, tuple[float, float, int]] = field(default_factory=dict)
    # On a distributed copper sheet, probes do not lump copper into new ports.
    # Use weighted terminal voltages to recover each local voltage and current.
    voltages: dict[int, dict[int, float]] = field(default_factory=dict)
    currents: dict[int, dict[int, float]] = field(default_factory=dict)
    directions: dict[int, str] = field(default_factory=dict)


@dataclass
class _Island:
    obj: Pad | Via | Trace | Region
    copper: sh.Geometry
    node: int
    line: sh.LineString | None
    taps: dict[float, int] = field(default_factory=dict)
    covered: list[tuple[float, float, int]] = field(default_factory=list)


@dataclass(frozen=True)
class _Link:
    a: int
    b: int
    obj: Trace | Pad | Via
    # Arc lengths in mm on a trace, or physical layer indices on a barrel.
    start: float | int
    end: float | int


@dataclass(frozen=True)
class _Arm:
    """One end of a reduced edge, retaining its physical trace/barrel orientation."""

    link: _Link
    edge: int
    sign: int

    def offset(self, node):
        return self.link.start if self.link.a == node else self.link.end

    def position(self, node):
        obj = self.link.obj
        offset = self.offset(node)
        if isinstance(obj, Trace):
            point = sh.LineString(obj.points).interpolate(offset)
            return point.x, point.y, obj.layer
        return *obj.pos, offset

    def sensor(self, node):
        link = self.link
        obj = link.obj
        if isinstance(obj, Trace):
            side = "起点" if link.b == node else "终点"
            x, y = obj.points[0]
            text = f"{obj.ident} 从 ({x:g}, {y:g}) mm 沿走线点序为正，取测点靠{side}侧的支路电流"
        else:
            text = f"{obj.ident} 孔壁支路电流，L{link.start + 1} → L{link.end + 1} 为正"
        return self.edge, self.sign, text


def _sensor(spot, node, arms, terminals):
    """Choose the clicked arm, independent of which of several drives was added first."""
    obj = spot.obj
    if isinstance(obj, Region):
        return None
    if isinstance(obj, Trace):
        curve = sh.LineString(obj.points)
        distance = curve.project(sh.Point(spot.xy))
        offsets = [distance]
        if curve.is_closed and distance < GRID:
            offsets.append(curve.length)
    else:
        offsets = [spot.layer]
    # At a branch use the immediately preceding section of *this* trace. At
    # its first vertex only the outgoing section exists. A merged pour can
    # touch the same trace in several places, so object identity alone fails.
    local = [a for a in arms if a.link.obj is obj and any(abs(a.offset(node) - d) < GRID for d in offsets)]
    for before in (True, False):
        candidates = [a for a in local if (a.link.b == node) == before]
        if candidates:
            return candidates[0].sensor(node) if len(candidates) == 1 else None
    # An unpopulated in-line test pad may be touched by two distinct
    # trace primitives. Report the identified series arm, not a pin load.
    if (
        isinstance(obj, Pad)
        and node not in terminals
        and 1 <= len(arms) <= 2
        and all(isinstance(a.link.obj, Trace) for a in arms)
    ):
        return min(arms, key=lambda a: (a.link.obj.ident, a.link.start)).sensor(node)
    return None


def _drills(board, layers, cancel):
    """Use the same mechanical cuts and barrel spans as physical_copper."""
    holes = {k: list(board.holes) for k in layers}
    for obj in (*board.pads, *board.vias):
        if not obj.drill:
            continue
        check_abort(cancel)
        if isinstance(obj, Via):
            if obj.start is None or obj.end is None:
                continue
            sides = range(obj.start, obj.end + 1)
        else:
            sides = obj.layers
        touched = layers.intersection(sides)
        if touched:
            hole = obj.hole()
            for k in touched:
                holes[k].append(hole)
    return {k: sh.STRtree(cuts) for k, cuts in holes.items() if cuts}


def _parts(shape, board, drills):
    """Clip each primitive separately. A slot can split even a single trace."""
    if not board.outline.covers(shape):
        shape = sh.intersection(shape, board.outline, grid_size=GRID)
    if drills is not None:
        hits = drills.query(shape, predicate="intersects")
        if len(hits):
            cut = sh.union_all(drills.geometries[hits], grid_size=GRID)
            shape = sh.difference(shape, cut, grid_size=GRID)
    for part in sh.get_parts(area_only(shape)):
        if part.area > GRID**2:
            yield part


def _references(board, reference, links, cancel):
    """Only the coverage directly under retained traces enters the line model.

    Clip before union so a small signal net does not require merging an entire
    ground pour with thousands of pads and drills on every board layer.
    """
    strips = defaultdict(list)
    for link in links:
        if not isinstance(link.obj, Trace):
            continue
        curve = substring(sh.LineString(link.obj.points), link.start, link.end)
        window = curve.buffer(0.001, quad_segs=2)
        for k in (link.obj.layer - 1, link.obj.layer + 1):
            if 0 <= k < len(board.layers):
                strips[k].append(window)
    if not strips or not reference:
        return {}
    windows = {k: sh.union_all(parts) for k, parts in strips.items()}
    for window in windows.values():
        sh.prepare(window)
    raw = defaultdict(list)
    for _, k, shape in _features(board, lambda name, layer: name == reference and layer in windows):
        check_abort(cancel)
        if windows[k].intersects(shape):
            raw[k].append(sh.intersection(shape, windows[k], grid_size=GRID))
    holes = _drills(board, set(raw), cancel)
    result = {}
    for k, pieces in raw.items():
        check_abort(cancel)
        copper = sh.union_all(pieces, grid_size=GRID)
        parts = list(_parts(copper, board, holes.get(k)))
        if parts:
            result[reference, k] = sh.union_all(parts)
    return result


class _Copper:
    def __init__(self, board, net, cancel, *, only=None):
        self.board = board
        self.groups = Nodes()
        self.by_object = defaultdict(list)
        self.barrels = {}
        self.vertical = []
        self.wires = []
        self.planes = []
        layers = defaultdict(list)
        if only is None:
            selected = [p for p in (*board.pads, *board.vias) if p.net == net]
            faces = [item for item in (*board.traces, *board.regions) if item.net == net]
        else:
            selected, faces = [only], []
        sides = {k for item in selected for k in item.layers} | {item.layer for item in faces}
        if len(faces) + sum(len(p.layers) for p in selected) > MAX_FEATURES:
            raise DesignError(f"所选网络超过 {MAX_FEATURES} 个铜层图元，请缩小测试范围")
        drills = _drills(board, sides, cancel)

        def add(obj, k, shape, line=None):
            for part in _parts(shape, board, drills.get(k)):
                island = _Island(obj, part, self.groups.new(), line)
                layers[k].append(island)
                self.by_object[id(obj), k].append(island)
                if line is not None:
                    self.wires.append(island)
                    if line.is_closed and sh.dwithin(part, sh.Point(line.coords[0]), GRID):
                        # A closed trace is also a parallel path across its
                        # final vertex. project() alone only finds the first.
                        island.taps[0.0] = island.taps[round(line.length, 8)] = island.node
                elif isinstance(obj, Region):
                    self.planes.append(island.node)

        for item in faces:
            check_abort(cancel)
            if isinstance(item, Trace):
                add(item, item.layer, item.shape(), sh.LineString(item.points))
            else:
                add(item, item.layer, item.geometry)
        for item in selected:
            check_abort(cancel)
            plated = item.drill and (isinstance(item, Via) or item.plated)
            wall = item.hole().boundary if plated else None
            previous = None
            for k in sorted(item.layers):
                shape = item.outer(k) if isinstance(item, Pad) else item.shape()
                if shape.is_empty:
                    continue
                add(item, k, shape)
                if not plated:
                    continue
                # A missing land cannot connect a trace on this layer. The
                # barrel still spans the distance to the next retained land.
                nodes = [
                    piece.node
                    for piece in self.by_object[id(item), k]
                    if sh.dwithin(piece.copper, wall, 2 * GRID)
                ]
                if not nodes:
                    continue
                self.barrels[id(item), k] = node = nodes[0]
                for other in nodes[1:]:
                    self.groups.unite(node, other)
                if previous is not None:
                    layer, prev = previous
                    self.vertical.append(_Link(prev, node, item, layer, k))
                previous = k, node
        if len(board.nets) > 1:
            # Use the exact drilled and clipped shapes already built above.
            # Shorting this net to a return pad must never look like a valid
            # circuit with two independent conductors.
            check_abort(cancel)
            planes = {
                (net, k): sh.union_all([part.copper for part in shapes], grid_size=GRID)
                for k, shapes in layers.items()
            }
            short = next(circuit_shorts(board, planes, {net}), None)
            if short:
                a, b, k, region = short
                pt = region.representative_point()
                raise DesignError(f"L{k + 1} {a} 与 {b} 铜面重叠，存在短路 ({pt.x:.3f}, {pt.y:.3f}) mm")
        contacts = 0
        for shapes in layers.values():
            tree = sh.STRtree([s.copper for s in shapes])
            for i, a in enumerate(shapes):
                check_abort(cancel)
                for j in tree.query(a.copper, predicate="intersects"):
                    if j > i:
                        contacts += 1
                        if contacts > 100000:
                            raise DesignError("网络重叠接触超过 100000 处，请检查重复图元或缩小测试范围")
                        self.join(a, shapes[j])

    def tap(self, wire, point):
        distance = round(wire.line.project(point), 8)
        if distance not in wire.taps:
            wire.taps[distance] = self.groups.new()
            if distance == 0 and wire.line.is_closed:
                # A plated drill can sit exactly on the closing vertex.
                wire.taps[round(wire.line.length, 8)] = wire.taps[distance]
        return wire.taps[distance]

    def join(self, a, b):
        common = a.copper.intersection(b.copper)
        if common.length <= GRID:  # A single tangent point has no conducting width.
            return
        if a.line is None:
            a, b = b, a
        if a.line is None:
            self.groups.unite(a.node, b.node)
        elif b.line is not None:
            # Repeated crossings are distinct junctions. A shoulder overlap
            # without a centreline crossing still makes electrical contact.
            points = [sh.Point(xy) for xy in sh.get_coordinates(a.line.intersection(b.line))]
            for patch in sh.get_parts(common):
                if patch.length <= GRID:
                    continue
                # At a via the coincident trace ends can sit inside the bore.
                # Use the actual bend, not a second artificial junction on its rim.
                reach = min(a.obj.width, b.obj.width) * 0.5 + GRID
                local = [p for p in points if sh.dwithin(patch, p, reach)]
                if local:
                    for p in local:
                        self.groups.unite(self.tap(a, p), self.tap(b, p))
                else:
                    p = patch.representative_point()
                    self.groups.unite(self.tap(a, p), self.tap(b, p))
        elif isinstance(b.obj, Region):
            # All taps within a contiguous pour interval share its potential,
            # including probes inserted after the copper graph was assembled.
            for patch in sh.get_parts(common):
                if patch.length <= GRID:
                    continue
                spans = a.line.intersection(patch)
                if spans.is_empty:
                    self.groups.unite(self.tap(a, patch.representative_point()), b.node)
                    continue
                for span in sh.get_parts(spans):
                    if span.is_empty:
                        continue
                    ends = [sh.Point(span.coords[j]) for j in (0, -1)]
                    for point in ends:
                        self.groups.unite(self.tap(a, point), b.node)
                    lo, hi = sorted(a.line.project(point) for point in ends)
                    a.covered.append((lo, hi, b.node))
        else:
            # Use the pad/via centre for lengths, as in route.connected_path.
            self.groups.unite(self.tap(a, sh.Point(b.obj.pos)), b.node)

    def terminal(self, pad):
        k = self.board.terminal_layer(pad)
        faces = self.by_object[id(pad), k]
        roots = {self.groups.find(part.node) for part in faces}
        if not roots:
            raise DesignError(f"{pad.name} 在 L{k + 1} 没有可接触的铜面")
        if len(roots) > 1:
            raise DesignError(f"{pad.name} 的安装面分成多块独立铜面，无法确定接触点")
        return roots.pop()

    def probe(self, spot):
        obj, k, xy = spot.position
        if not all(map(math.isfinite, xy)):
            return None
        point = sh.Point(xy)
        if isinstance(obj, (Via, Pad)) and obj.drill:
            if isinstance(obj, Pad) and not obj.plated:
                return None
            if obj.hole().covers(point):
                return self.barrels.get((id(obj), k))
        for part in self.by_object.get((id(obj), k), ()):
            if sh.dwithin(part.copper, point, GRID):
                return self.tap(part, point) if part.line is not None else part.node
        return None

    @staticmethod
    def _closed_span(wire, start, end):
        # One slot opens a ring but leaves a single copper island. Restrict
        # connectivity to this arc: the path around the *other* side of the
        # ring must not make a severed section conduct a second time.
        arc = substring(wire.line, start, end)
        if wire.copper.covers(arc):
            return True
        strip = arc.buffer(wire.obj.width * 0.5, quad_segs=8)
        parts = sh.get_parts(area_only(sh.intersection(wire.copper, strip, grid_size=GRID)))
        if len(parts) < 2:
            return bool(len(parts))
        first, last = sh.Point(arc.coords[0]), sh.Point(arc.coords[-1])
        return sh.distance(parts, first).argmin() == sh.distance(parts, last).argmin()

    def links(self):
        segments = list(self.vertical)
        for wire in self.wires:
            taps = sorted(wire.taps.items())
            for lo, hi, zone in wire.covered:
                for d, node in taps:
                    if lo - GRID <= d <= hi + GRID:
                        self.groups.unite(node, zone)
            for (start, a), (end, b) in pairwise(taps):
                if end - start < GRID:
                    self.groups.unite(a, b)
                elif not wire.line.is_closed or self._closed_span(wire, start, end):
                    segments.append(_Link(a, b, wire.obj, start, end))
        for seg in segments:
            a, b = self.groups.find(seg.a), self.groups.find(seg.b)
            if a != b:
                yield _Link(a, b, seg.obj, seg.start, seg.end)


def _adjacency(links):
    adj = defaultdict(list)
    for i, link in enumerate(links):
        adj[link.a].append((link.b, i))
        adj[link.b].append((link.a, i))
    return adj


def _backbone(links, source, terminals, cancel):
    """Keep every source-to-terminal path, including parallel paths.

    An iterative low-link traversal also discards loops attached at a single
    unobserved junction. Leaf pruning alone would keep those loops.
    """
    adj = _adjacency(links)
    needed = set(terminals)
    order = {source: 0}
    low = {source: 0}
    stack = [(source, None, iter(adj[source]))]
    pending, kept = [], []
    while stack:
        node, parent_link, neighbors = stack[-1]
        step = next(neighbors, None)
        if step is not None:
            other, edge = step
            if edge == parent_link:
                continue
            if other not in order:
                check_abort(cancel)
                order[other] = low[other] = len(order)
                stack.append((other, edge, iter(adj[other])))
                pending.append(edge)
            elif order[other] < order[node]:
                low[node] = min(low[node], order[other])
                pending.append(edge)
            continue
        stack.pop()
        if not stack:
            break
        parent = stack[-1][0]
        low[parent] = min(low[parent], low[node])
        if node in needed:
            needed.add(parent)
        if low[node] >= order[parent]:
            while True:
                edge = pending.pop()
                if node in needed:
                    kept.append(edge)
                if edge == parent_link:
                    break
    return order.keys(), [links[i] for i in sorted(kept)]


def _chains(links, terminals, source):
    """Fold serial CAD subdivisions, retaining taps, width changes and layer transitions."""
    adj = _adjacency(links)
    stops = set(terminals)
    for node, neighbors in adj.items():
        if len(neighbors) != 2:
            stops.add(node)
            continue
        a, b = (links[i].obj for _, i in neighbors)
        if a is not b and not (
            isinstance(a, Trace) and isinstance(b, Trace) and a.layer == b.layer and a.width == b.width
        ):
            stops.add(node)
    used = set()
    pending = deque([source])
    visited = {source}
    while pending:
        first = pending.popleft()
        for dest, edge in adj[first]:
            if edge in used:
                continue
            group = []
            while True:
                used.add(edge)
                group.append(links[edge])
                if dest in stops:
                    break
                dest, edge = next(pair for pair in adj[dest] if pair[1] != edge)
            if dest not in visited:
                visited.add(dest)
                pending.append(dest)
            yield first, dest, group


def _parameters(project, link, materials, planes, reference, notes):
    settings = project.case.settings
    rho = materials.rho_mm(settings.temperature_c)
    obj = link.obj
    if not isinstance(obj, Trace):
        plating = materials.plating_um * 0.001
        slot = max(0, getattr(obj, "slot", 0) - obj.drill)
        area = math.pi * plating * (obj.drill + plating) + 2 * plating * slot
        length = materials.z[link.end] - materials.z[link.start]
        notes.add("金属化孔按孔壁串联电阻处理，未计孔寄生电感和电容。")
        return float(rho * length / area), 0.0, 0.0

    k = obj.layer
    length = link.end - link.start
    resistance = float(rho * length / (materials.copper_um[k] * 0.001 * obj.width))
    if not any((reference, side) in planes for side in (k - 1, k + 1)):
        if settings.precise:
            raise DesignError(f"精确模式下 L{k + 1} 的走线需要相邻参考铜面")
        notes.add("单层或缺少相邻参考面的走线仅计铜阻，未估算电感和电容。")
        return resistance, 0.0, 0.0
    curve = substring(sh.LineString(obj.points), link.start, link.end)
    segment = Segment(obj.ident, k, length, obj.width, curve)
    mode, *_, uncovered = trace_mode(project.board, settings, materials, planes, reference, segment, notes)
    if uncovered > 0.001:
        notes.add("相邻参考面存在缺口，局部电感和电容按连续参考面估算。")
    return resistance, mode.l_h_m * length * 0.001, mode.c_f_m * length * 0.001


def _sheet_network(project, drives, loads, spots, notes, cancel):
    """A pour bypassing the entire route still has nonzero sheet resistance."""
    from .pad_return import build_return

    pads = {p.ident: p for p in (*drives, *loads)}
    sheet = build_return(project, list(pads.values()), spots, cancel=cancel, label="信号")
    # Floating multiport: row sums vanish. No positive terminal is grounded.
    # Retain signed couplings from FEM rather than clipping obtuse elements.
    matrix = sheet.conductance
    edges = tuple(
        Edge(i + 1, j + 1, -1.0 / float(matrix[i, j]), 0.0, 0.0)
        for i in range(len(matrix))
        for j in range(i + 1, len(matrix))
        if matrix[i, j] != 0.0
    )
    nodes = {pin: value + 1 for pin, value in sheet.terminals.items()}
    positions = {}
    for key in sorted(pads):
        pad = pads[key]
        positions.setdefault(nodes[key], (*pad.pos, project.board.terminal_layer(pad)))

    def weights(rows):
        return {
            n: {i + 1: float(w) for i, w in enumerate(row) if w != 0.0} or {1: 0.0}
            for n, row in rows.items()
        }

    voltage = weights(sheet.voltages)
    notes.update(sheet.notes)
    notes.add("正端采用分布铜阻网格，按测点位置还原电压与可确定的支路电流，未计面内电感和电容。")
    return Network(
        source=nodes[drives[0].ident],
        sources={p.ident: nodes[p.ident] for p in drives},
        loads={p.ident: nodes[p.ident] for p in loads},
        probes={n: max(row, key=row.get) for n, row in voltage.items()},
        voltages=voltage,
        currents=weights(sheet.currents),
        directions=sheet.directions,
        positions=positions,
        edges=edges,
        notes=tuple(sorted(notes)),
        missing=sheet.missing,
    )


def build_network(
    project, source, loads, spots, reference, *, sources=(), physical=False, cancel=None
) -> Network:
    """Keep all paths between drives (primary plus sources), loads and measurement sites."""
    check_abort(cancel)
    board = project.board
    drives, loads, spots = (source, *sources), tuple(loads), tuple(spots)
    for pad in (*drives, *loads):
        if not isinstance(pad, Pad) or board.by_id.get(pad.ident) is not pad:
            raise DesignError("信号源或负载焊盘不属于当前板图")
        if not pad.net or pad.net != source.net:
            raise DesignError("信号源和负载应位于同一已命名网络")
        if not pad.layers or (pad.drill and not pad.plated):
            raise DesignError(f"{pad.name} 不是可接线的焊盘，请检查铜层或非金属化孔")
    net = source.net
    if (physical and not reference) or reference and (reference == net or reference not in board.nets):
        raise DesignError("请选择与源网络不同的回流网络，或选择独立理想地")
    for issue in board.issues:
        if issue.blocking and (issue.net in (net, "*") or reference and issue.net == reference):
            raise DesignError("导入问题影响所选网络，请先查看导入检查\n" + str(issue))
    notes = set()
    if physical:
        notes.add(f"回流网络 {reference} 按 PCB 实际铜阻处理。")
    else:
        notes.add(
            (f"回流网络 {reference} 按理想地处理" if reference else "使用独立理想地") + "，不计回流阻抗。"
        )
    source_only = all(p is source for p in (*drives, *loads)) and all(
        spot.obj is source and spot.layer == board.terminal_layer(source) for spot in spots
    )
    # An unloaded board can still have a short between two nets, even
    # when the sole probe sits on the source itself.
    graph = _Copper(board, net, cancel, only=source if source_only and not physical else None)
    missing, probes = {}, {}
    for spot in spots:
        node = graph.probe(spot)
        if node is None:
            missing[spot.number] = "测点不在当前网络的有效铜面上，请检查图元、坐标与图层"
        else:
            probes[spot.number] = node
    links = list(graph.links())
    drivers = {p.ident: graph.terminal(p) for p in drives}
    root = drivers[source.ident]
    receivers = {p.ident: graph.terminal(p) for p in loads}
    probes = {n: graph.groups.find(node) for n, node in probes.items()}
    ports = {*drivers.values(), *receivers.values()}
    terminals = ports | set(probes.values())
    reachable, kept = _backbone(links, root, terminals, cancel)
    for kind, contacts in (("信号源", drivers), ("负载", receivers)):
        for ident, node in contacts.items():
            if node not in reachable:
                raise DesignError(
                    f"{kind} {board.pad(ident).name} 与源焊盘 {source.name} 断路，请检查走线与过孔"
                )
    planes = {graph.groups.find(node) for node in graph.planes}
    if physical and planes.intersection(reachable):
        # A voltmeter on an open stub must not turn a resistive power
        # plane into an ideal short. Classify only the port-to-port paths.
        _, paths = _backbone(links, root, ports, cancel) if terminals != ports else (reachable, kept)
        if not any(isinstance(e.obj, Trace) for e in paths):
            return _sheet_network(project, drives, loads, spots, notes, cancel)
    for number, node in tuple(probes.items()):
        if node not in reachable:
            missing[number] = f"此测点与源焊盘 {source.name} 未连通"
            del probes[number]
    notes.add("正端焊盘按等电位处理。仅保留各源、负载和测点间的通路，未计未选支路的寄生参数。")
    if planes.intersection(reachable):
        notes.add("正端每块实际连通的铺铜按等电位处理，不计面内压降和寄生参数。")
    chains = list(_chains(kept, terminals, root))
    if len(chains) > MAX_EDGES:
        raise DesignError(f"提取后超过 {MAX_EDGES} 条电路支路，请减少负载、测点或选择较小网络")
    ids, edges, arms = {root: 1}, [], defaultdict(list)
    if chains:
        check_abort(cancel)
        materials = resolve(board, project.case.settings, {net})
        notes.update(materials.assumptions)
        refs = _references(board, reference, kept, cancel) if reference and len(board.layers) > 1 else {}
        for a, b, group in chains:
            parts = []
            for link in group:
                check_abort(cancel)
                parts.append(_parameters(project, link, materials, refs, reference, notes))
            r, l, c = (math.fsum(column) for column in zip(*parts))
            # The two ends can have opposite CAD drawing directions after
            # serial reduction. Retain each end's orientation separately.
            arms[a].append(_Arm(group[0], len(edges), 1 if group[0].a == a else -1))
            arms[b].append(_Arm(group[-1], len(edges), 1 if group[-1].b == b else -1))
            edges.append(Edge(ids.setdefault(a, len(ids) + 1), ids.setdefault(b, len(ids) + 1), r, l, c))
        notes.add("走线按中心线长度和工况铜温估算。同层等宽的串联段合并，未计高频损耗和互耦。")
    sensors = {}
    contacts = drivers | receivers
    for spot in spots:
        if (
            isinstance(spot.obj, Pad)
            and spot.obj.ident in contacts
            and spot.layer == board.terminal_layer(spot.obj)
        ):
            continue  # The pin has an explicit source or load sensor.
        node = probes.get(spot.number)
        if node is not None:
            sensor = _sensor(spot, node, arms[node], ports | planes)
            if sensor is not None:
                sensors[spot.number] = sensor
    # Pick a reproducible representative location if several pads or trace
    # endpoints share an equipotential node. Prefer an actual package lead.
    positions = {}
    for ident, node in sorted(contacts.items()):
        pad = board.by_id[ident]
        positions.setdefault(ids[node], (*pad.pos, board.terminal_layer(pad)))
    for node, number in ids.items():
        if number not in positions:
            positions[number] = min(arm.position(node) for arm in arms[node])
    return Network(
        source=1,
        sources={key: ids[node] for key, node in drivers.items()},
        loads={key: ids[node] for key, node in receivers.items()},
        probes={key: ids[node] for key, node in probes.items()},
        edges=tuple(edges),
        notes=tuple(sorted(notes)),
        missing=missing,
        sensors=sensors,
        positions=positions,
    )
