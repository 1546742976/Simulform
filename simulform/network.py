"""Assemble copper electrodes, distributed sheets and vertical barrel resistances."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import pi

import numpy as np
import shapely as sh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .board import Board, DesignError
from .copper import GRID, check_terminals, circuit_shorts, physical_copper
from .mesh import MAX_VERTICES, gradients, triangulate
from .scenario import Link, Materials, Pins, Scenario, Settings, resolve


class Nodes:
    def __init__(self):
        self.parent = []

    def new(self):
        n = len(self.parent)
        self.parent.append(n)
        return n

    def find(self, x):
        while self.parent[x] != x:
            x = self.parent[x]
        return x

    def unite(self, i, j):
        a, b = self.find(i), self.find(j)
        self.parent[max(a, b)] = min(a, b)


@dataclass
class Branch:
    ident: str
    kind: str
    net: str
    pos: tuple[float, float]
    a: int
    b: int
    start: int
    end: int
    factor: float = 0.0  # length / barrel cross section (1/mm)
    area: float = 0.0
    fixed: float = 0.0  # discrete series resistance (ohm)


@dataclass
class Network:
    materials: Materials
    planes: dict
    terminals: dict[str, int]
    branches: list[Branch]
    nets: list[str]
    net_ids: np.ndarray
    layers: np.ndarray
    xy: np.ndarray
    nodes: np.ndarray
    area: np.ndarray
    gradient: np.ndarray
    components: np.ndarray
    plus: int
    minus: int
    flat: list
    notes: list[str]

    @property
    def size(self):
        return len(self.components)


@dataclass
class Contacts:
    """Each entry is one metal contact, possibly bonding several pads."""

    groups: list[Pins]
    links: list[Link] = field(default_factory=list)

    def pins(self):
        for group in self.groups:
            yield from group
        for link in self.links:
            yield link.a
            yield link.b


def _electrodes(board, ports, nets, materials):
    groups = Nodes()
    pads = {}
    for pin in ports.pins():
        p = board.pad(pin)
        if p.ident not in pads:
            pads[p.ident] = groups.new()
    for group in ports.groups:
        first = pads[board.pad(group[0]).ident]
        for pin in group[1:]:
            groups.unite(first, pads[board.pad(pin).ident])
    contacts = defaultdict(list)
    branches = []
    # Active component terminals are ideal metal across the pad face. Each
    # plated barrel contacts its own hole wall, including on inner layers.
    for ident, node in pads.items():
        p = board.by_id[ident]
        side = board.terminal_layer(p)
        contacts[p.net, side].append((p.outer(side), node, True))
    for obj in [*board.vias, *board.pads]:
        if obj.net not in nets or not obj.drill or not getattr(obj, "plated", True) or len(obj.layers) < 2:
            continue
        d = materials.plating_um / 1000
        slot = max(0, getattr(obj, "slot", 0) - obj.drill)
        area = pi * d * (obj.drill + d) + 2 * d * slot
        wall = obj.hole()
        prev = None
        for side in obj.layers:
            node = groups.new()
            contacts[obj.net, side].append((wall, node, False))
            if prev is not None:
                other, k = prev
                length = materials.z[side] - materials.z[k]
                if not length > 0:
                    raise DesignError(f"{obj.ident} 孔跨层厚度无效")
                branches.append(
                    Branch(
                        obj.ident,
                        "via" if hasattr(obj, "diameter") else "pth",
                        obj.net,
                        obj.pos,
                        other,
                        node,
                        k,
                        side,
                        length / area,
                        area,
                    )
                )
            prev = node, side
    for link in ports.links:
        a, b = board.pad(link.a), board.pad(link.b)
        xy = ((a.pos[0] + b.pos[0]) / 2, (a.pos[1] + b.pos[1]) / 2)
        branches.append(
            Branch(
                link.name,
                "link",
                a.net,
                xy,
                pads[a.ident],
                pads[b.ident],
                board.terminal_layer(a),
                board.terminal_layer(b),
                fixed=link.ohms,
            )
        )
    return groups, pads, contacts, branches


def _domains(key, copper, contacts, groups):
    if not contacts:
        return
    shapes = [c[0] for c in contacts]
    tree = sh.STRtree(shapes)
    face = []
    for i, (geometry, node, pad) in enumerate(contacts):
        if pad:
            face.append(geometry)
            for j in tree.query(geometry, predicate="intersects"):
                if i != j and geometry.intersection(shapes[j]).area > 1.0e-12:
                    groups.unite(node, contacts[j][1])
    if face:
        copper = sh.difference(copper, sh.union_all(face), grid_size=GRID)
    for part in sh.get_parts(copper):
        if part.area < 1.0e-10:
            continue
        # A floating island has no influence on a DC solution.
        touched = tree.query(part, predicate="dwithin", distance=2 * GRID)
        if not len(touched):
            continue
        ids = {groups.find(contacts[j][1]) for j in touched}
        yield part, tree, contacts, ids


def _mesh(domains, groups, h, checkpoint=None):
    bases = []
    flats = []
    next_node = len(groups.parent)
    for key, part, tree, contacts, touched in domains:
        if checkpoint:
            checkpoint()
        if len(touched) == 1:
            flats.append((key, part, next(iter(touched))))
            continue
        tri = triangulate(part, h)
        if not len(tri.triangles):
            continue
        nodes = np.full(len(tri.points), -1, dtype=np.int64)
        indexes, elements = tree.query(sh.points(tri.points), predicate="dwithin", distance=2 * GRID)
        for i, j in zip(indexes, elements):
            node = contacts[j][1]
            if nodes[i] >= 0:
                groups.unite(nodes[i], node)
            nodes[i] = node
        internal = nodes < 0
        count = int(internal.sum())
        nodes[internal] = np.arange(next_node, next_node + count)
        next_node += count
        if next_node > MAX_VERTICES:
            raise DesignError("本次电气网格超限，请增大步长或分网计算")
        bases.append((key, tri.xy, nodes[tri.triangles]))
    return bases, next_node, flats


def _connect(n, nodes, branches):
    i, j = nodes[:, [0, 1, 2]].reshape(-1), nodes[:, [1, 2, 0]].reshape(-1)
    if branches:
        i = np.r_[i, [b.a for b in branches]]
        j = np.r_[j, [b.b for b in branches]]
    graph = coo_matrix((np.ones(len(i)), (i, j)), shape=(n, n)).tocsr()
    return connected_components(graph, directed=False)[1]


def contact_planes(board, nets, ports, checkpoint=None):
    """Validate the entire conductor even when all ports share a single contact."""
    planes = physical_copper(board, nets)
    if checkpoint:
        checkpoint()
    check_terminals(board, ports, planes)
    for a, b, k, region in circuit_shorts(board, planes, nets):
        pt = region.representative_point()
        raise DesignError(f"L{k + 1} {a} 与 {b} 铜面重叠 ({pt.x:.3f}, {pt.y:.3f}) mm")
    return planes


def mesh_contacts(
    board: Board, settings: Settings, nets, ports: Contacts, notify=lambda *_: None, *, checkpoint=None
) -> Network:
    """Mesh copper connected to either of the first two contact groups."""
    mat = resolve(board, settings, nets)
    notify(8, "正在合并走线、铜皮和孔壁")
    planes = contact_planes(board, nets, ports, checkpoint)
    groups, pads, contacts, branches = _electrodes(board, ports, nets, mat)
    notify(25, "正在划分铜面网格")
    domains = [
        (key, *domain)
        for key, c in planes.items()
        for domain in _domains(key, c, contacts.get(key), groups)
    ]
    pieces, count, flat = _mesh(domains, groups, settings.mesh_mm, checkpoint)
    # Collapse equipotential contact nodes only after every touched layer was seen.
    names = sorted(nets)
    total = sum(len(p[2]) for p in pieces)
    xy = np.empty((total, 3, 2))
    nodes = np.empty((total, 3), dtype=np.int64)
    layers = np.empty(total, dtype=np.int16)
    net_ids = np.empty(total, dtype=np.int32)
    cursor = 0
    for (net, k), points, local in pieces:
        end = cursor + len(local)
        xy[cursor:end] = points
        nodes[cursor:end] = local
        layers[cursor:end] = k
        net_ids[cursor:end] = names.index(net)
        cursor = end
    remap = np.arange(count)
    for i in range(len(groups.parent)):
        remap[i] = groups.find(i)
    nodes = remap[nodes]
    for branch in branches:
        branch.a, branch.b = int(remap[branch.a]), int(remap[branch.b])
    terminals = {i: int(remap[k]) for i, k in pads.items()}
    flat = [(key, geom, int(remap[node])) for key, geom, node in flat]

    def node_of(name):
        return terminals[board.pad(name).ident]

    plus = node_of(ports.groups[0][0])
    minus = node_of(ports.groups[1][0]) if len(ports.groups) > 1 else plus
    comp = _connect(count, nodes, branches)
    active = np.isin(comp[nodes[:, 0]], [comp[plus], comp[minus]])
    xy, nodes, layers, net_ids = xy[active], nodes[active], layers[active], net_ids[active]
    area, grad = gradients(xy)
    notify(55, f"已生成 {len(area):,} 个铜面单元")
    return Network(
        mat,
        planes,
        terminals,
        branches,
        names,
        net_ids,
        layers,
        xy,
        nodes,
        area,
        grad,
        comp,
        plus,
        minus,
        flat,
        [],
    )


def assemble(board: Board, case: Scenario, notify=lambda *_: None) -> Network:
    nets = case.validate(board)
    ports = Contacts([case.source.positive, case.source.negative], case.links)
    for load in case.loads:
        for group in (load.positive, load.negative):
            if load.distribution == "equal":
                ports.groups.extend((pin,) for pin in group)
            else:
                ports.groups.append(group)
    network = mesh_contacts(board, case.settings, nets, ports, notify)
    comp = network.components
    if comp[network.plus] == comp[network.minus]:
        raise DesignError("电源正负端已被所选铜面或串联器件直接连通，请检查短路和端子")
    for load in case.loads:
        for pins, anchor, label in [
            (load.positive, network.plus, "供电"),
            (load.negative, network.minus, "回流"),
        ]:
            for pin in pins:
                p = board.pad(pin)
                if comp[network.terminals[p.ident]] != comp[anchor]:
                    raise DesignError(f"{load.name} {label}断路，{p.name} ({p.net}) 未连接到电源{label}端")
    return network
