"""Resistive PCB return paths for simultaneous transient drive and load ports.

The copper FEM is linear at the selected operating temperature. Eliminating its
interior nodes preserves both the driving-point and mutual conductances. The
transient solver needs just these port equations, never a resistor per triangle.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np
import shapely as sh
from scipy.sparse.linalg import splu

from ..board import Board, DesignError, Pad, Trace, Via
from ..copper import GRID
from ..dc import conductance
from ..network import Contacts, Network, contact_planes, mesh_contacts
from ..results import Run
from ..scenario import resolve
from .pad_setup import MAX_PORTS
from .power_probe import _site_error
from .schema import check_abort

_CACHE_BYTES = 24 * 1024**2


def _site(obj, layer, xy):
    return id(obj), layer, tuple(xy)


def _port_direction(label):
    return f"从该{label}端口流入 PCB 铜面为正，合并同一接触面的所有支路"


@dataclass
class ReturnModel:
    """Multiply each row by the vector of terminal voltages (including node 0)."""

    terminals: dict[str, int]
    conductance: np.ndarray
    notes: tuple[str, ...]
    voltages: dict[int, np.ndarray] = field(default_factory=dict)
    currents: dict[int, np.ndarray] = field(default_factory=dict)
    directions: dict[int, str] = field(default_factory=dict)
    missing: dict[int, str] = field(default_factory=dict)
    _field: _Field | None = field(default=None, repr=False)
    _known: dict = field(default_factory=dict, repr=False)

    def remember(self, board, planes, spots, label):
        """Electrode rows fit in memory even when the full nodal field cannot."""
        basis = np.eye(len(self.conductance))
        for key, index in self.terminals.items():
            pad = board.by_id[key]
            layer = board.terminal_layer(pad)
            point = sh.Point(pad.pos)
            if (pad.drill and pad.hole().covers(point)) or (
                pad.outer(layer).covers(point) and sh.dwithin(planes[pad.net, layer], point, 2 * GRID)
            ):
                self._known[_site(pad, layer, pad.pos)] = (
                    basis[index],
                    self.conductance[index],
                    _port_direction(label),
                )
        for s in spots:
            n = s.number
            if n in self.voltages:
                self._known[_site(*s.position)] = (
                    self.voltages[n],
                    self.currents.get(n),
                    self.directions.get(n),
                )

    def resample(self, spots, *, cancel=None) -> ReturnModel | None:
        """Reuse a bounded nodal response cache. None requests a full rebuild."""
        check_abort(cancel)
        other = replace(self, voltages={}, currents={}, directions={}, missing={})
        if self._field is None:
            for s in spots:
                entry = self._known.get(_site(*s.position))
                if entry is None:
                    return None
                voltage, current, direction = entry
                other.voltages[s.number] = voltage
                if current is not None:
                    other.currents[s.number] = current
                    other.directions[s.number] = direction
            return other
        observables = self._field.observe(other, spots, cancel)
        for j, response in enumerate(self._field.responses, 1):
            check_abort(cancel)
            for row, nodes, weights in observables:
                row[j] = weights @ response[nodes]
        other._complete_observations()
        return other

    def _complete_observations(self):
        # Uniform potential over the conductor gives no branch current. Recover
        # the first basis from that exact solution even on a one-port board.
        for row in self.voltages.values():
            row[0] = 1.0 - row[1:].sum()
        for row in self.currents.values():
            if not np.shares_memory(row, self.conductance):
                row[0] = -row[1:].sum()


def _trace_section(nw, spot, sheet_r):
    """Sum FEM edge currents crossing a complete, isolated strip cross-section.

    Each triangle contributes to the conductance of its three edges. Counting
    the oriented edges that cross the cut gives the *integrated* branch current
    and obeys nodal KCL even if the transverse current density is nonuniform.
    """
    obj, layer, xy = spot.position
    line = sh.LineString(obj.points)
    s = line.project(sh.Point(xy))
    half = 0.5 * obj.width
    step = min(half, s, line.length - s)
    if step <= GRID:
        return None
    center = np.array(line.interpolate(s).coords[0])
    along = np.diff(sh.get_coordinates(sh.line_interpolate_point(line, [s - step, s + step])), axis=0)[0]
    length = np.linalg.norm(along)
    if length < 2 * step - GRID:
        return None  # At a bend there is no unique tangent.
    along /= length
    normal = np.array([-along[1], along[0]])
    sides = center + np.array([[-1], [1]]) * normal * (half + 4 * GRID)
    sheet = nw.planes[obj.net, layer]
    if sh.intersects(sheet, sh.points(sides)).any():
        return None  # An intersecting trace, pour or pad continues past the strip.
    segment = sh.LineString(sides)
    section = sheet.intersection(segment)
    if section.geom_type != "LineString" or abs(section.length - obj.width) > 4 * GRID:
        return None  # A slot or a via interrupts this cross-section.

    low, high = sides.min(axis=0), sides.max(axis=0)
    # Restrict to the strip before allocating per-edge arrays. On large
    # planes temporary arrays covering the entire mesh can exceed the cache.
    candidates = []
    for start in range(0, len(nw.nodes), 32768):
        block = slice(start, start + 32768)
        tri = nw.xy[block]
        keep = nw.layers[block] == layer
        if keep.any():
            keep &= (tri.min(axis=1) <= high + GRID).all(axis=1)
            keep &= (tri.max(axis=1) >= low - GRID).all(axis=1)
            candidates.append(np.flatnonzero(keep) + start)
    if not candidates:
        return None
    cells = np.concatenate(candidates)
    delta = nw.xy[cells] - center
    depth, across = delta @ along, delta @ normal
    i, a = np.nonzero((depth < 0) != (depth[:, [1, 2, 0]] < 0))
    b = (a + 1) % 3
    t = depth[i, a] / (depth[i, a] - depth[i, b])
    hit = abs((1 - t) * across[i, a] + t * across[i, b]) <= half + 2 * GRID
    if not hit.any():
        return None
    ids = cells[i[hit]]
    sign = np.where(depth[i[hit], a[hit]] < 0, 1.0, -1.0)
    a, b = a[hit], b[hit]
    g = -np.einsum("ij,ij->i", nw.gradient[ids, a], nw.gradient[ids, b]) * nw.area[ids] / sheet_r
    nodes = np.r_[nw.nodes[ids, a], nw.nodes[ids, b]]
    weights = np.r_[g * sign, -g * sign]
    direction = f"{obj.ident} 截面电流，沿走线起点至终点为正"
    return nodes, weights, direction


@dataclass
class _Field:
    board: Board
    nw: Network
    rho: float
    label: str
    responses: np.ndarray | None = None

    def cacheable(self, count):
        nw = self.nw
        # Include a reserve for the geometric lookup tree and bound dense storage.
        size = sum(a.nbytes for a in (nw.nodes, nw.xy, nw.gradient, nw.area, nw.layers, nw.components))
        return size + 64 * len(nw.nodes) + count * nw.size * 8 <= _CACHE_BYTES

    def observe(self, model, spots, cancel):
        """Represent each requested measurement as a sparse linear functional."""
        nw = self.nw
        probe = Run({"nets": nw.nets}, {"xy": nw.xy, "layers": nw.layers})
        shape = model.conductance.shape[0]
        found = []
        for spot in spots:
            check_abort(cancel)
            n = spot.number
            obj = spot.obj
            if isinstance(obj, Pad):
                present = self.board.by_id.get(obj.ident) is obj
            else:
                collection = (
                    self.board.vias
                    if isinstance(obj, Via)
                    else self.board.traces
                    if isinstance(obj, Trace)
                    else self.board.regions
                )
                present = any(item is obj for item in collection)
            if not present:
                model.missing[n] = "测点不属于当前板图"
                continue
            detail = _site_error(spot.position, probe)
            if detail:
                model.missing[n] = detail
                continue
            hit = self._locate(spot, probe)
            if hit is None:
                model.missing[n] = f"测点与{self.label}焊盘未连通，请检查铜面和过孔"
                continue
            nodes, weights, current = hit
            row = model.voltages[n] = np.zeros(shape)
            found.append((row, nodes, weights))
            if (
                isinstance(obj, Pad)
                and obj.ident in model.terminals
                and spot.layer == self.board.terminal_layer(obj)
            ):
                model.currents[n] = model.conductance[model.terminals[obj.ident]]
                model.directions[n] = _port_direction(self.label)
            elif current is not None:
                idx, coefficients, direction = current
                row = model.currents[n] = np.zeros(shape)
                found.append((row, idx, coefficients))
                model.directions[n] = direction
        return found

    def _locate(self, spot, probe):
        obj, layer, xy = spot.position
        nw = self.nw
        point = sh.Point(xy)
        if isinstance(obj, (Via, Pad)) and obj.drill and obj.hole().covers(point):
            # At inner junctions prefer the section going down to the next layer.
            candidates = [
                b
                for b in nw.branches
                if b.kind == ("via" if isinstance(obj, Via) else "pth")
                and b.ident == obj.ident
                and b.pos == obj.pos
                and layer in (b.start, b.end)
                and nw.components[b.a] == nw.components[nw.plus]
            ]
            if candidates:
                b = min(candidates, key=lambda q: q.start != layer)
                k = b.a if b.start == layer else b.b
                coefficients = np.array([1.0, -1.0]) / (self.rho * b.factor)
                current = (
                    [b.a, b.b],
                    coefficients,
                    f"{b.ident} 孔壁电流，L{b.start + 1} 向 L{b.end + 1} 为正",
                )
                return [k], [1.0], current
            if not isinstance(obj, Pad) or layer != self.board.terminal_layer(obj):
                return None
        elif not sh.dwithin(nw.planes.get((obj.net, layer)), point, 2 * GRID):
            return None
        for ident, node in nw.terminals.items():
            p = self.board.by_id[ident]
            if layer == self.board.terminal_layer(p) and p.outer(layer).covers(point):
                return [node], [1.0], None
        hit = probe.locate(*xy, layer)
        if hit:
            i, weights = hit
            current = None
            if isinstance(obj, Trace):
                sheet_r = self.rho / (0.001 * nw.materials.copper_um[layer])
                current = _trace_section(nw, spot, sheet_r)
            return nw.nodes[i], weights, current
        for key, part, node in nw.flat:
            if (
                key == (obj.net, layer)
                and nw.components[node] == nw.components[nw.plus]
                and part.covers(point)
            ):
                if isinstance(obj, Trace):
                    return [node], [1.0], ([node], [0.0], "此段铜面只接一个等电位端，无支路电流")
                return [node], [1.0], None
        return None


def _reduce(field, model, ports, spots, cancel):
    """Apply one unit voltage at a time; factor once, never invert the full grid."""
    nw = field.nw
    n = len(ports)
    y = model.conductance
    measurements = field.observe(model, spots, cancel)
    if field.cacheable(n - 1):
        field.responses = np.empty((n - 1, nw.size))
        model._field = field
    free = nw.components == nw.components[nw.plus]
    free[ports] = False
    if n > 1:
        rho = field.rho
        sheet_r = rho / (nw.materials.copper_um[nw.layers] * 0.001)
        barrel_r = rho * np.array([b.factor for b in nw.branches])
        g = conductance(nw, sheet_r, barrel_r)
        check_abort(cancel)
        try:
            solver = splu(g[free][:, free].tocsc()) if free.any() else None
        except RuntimeError as e:
            raise DesignError(f"{field.label}铜面网格未收敛，请检查焊盘、过孔和网格步长") from e
        rhs = -g[ports][:, free]
        for j in range(1, n):
            check_abort(cancel)
            u = np.zeros(nw.size)
            u[ports[j]] = 1.0
            if solver is not None:
                u[free] = solver.solve(rhs.getrow(j).toarray().ravel())
            if not np.isfinite(u).all():
                raise DesignError(f"{field.label}网格电位异常，请检查连接和材料")
            injection = g @ u
            y[:, j] = injection[ports]
            tolerance = max(1e-9, abs(y[j, j]) * 1e-6)
            if np.abs(injection[free]).max(initial=0.0) > tolerance or abs(y[:, j].sum()) > tolerance:
                raise DesignError(f"{field.label}网格未通过电流守恒检查，请核对端口和网格步长")
            if field.responses is not None:
                field.responses[j - 1] = u
            for row, nodes, coefficients in measurements:
                row[j] = coefficients @ u[nodes]
        y[:, 0] = -y[:, 1:].sum(axis=1)
        if not np.isfinite(y).all() or not np.allclose(
            y, y.T, rtol=1e-6, atol=max(1e-12, 1e-9 * np.abs(y).max())
        ):
            raise DesignError(f"{field.label}端口未通过互易性检查，请调整网格步长")
        y[:] = 0.5 * (y + y.T)
        np.fill_diagonal(y, 0.0)
        np.fill_diagonal(y, -y.sum(axis=1))
        if np.linalg.eigvalsh(y[1:, 1:])[0] <= 0:
            raise DesignError(f"{field.label}端口的等效电阻异常，请核对铜面及接触点")
    model._complete_observations()


def build_return(project, pads, spots=(), *, cancel=None, label="回流") -> ReturnModel:
    """Reduce one real return net. Port 0 is the first pad; repeated contacts share nodes."""
    check_abort(cancel)
    board = project.board
    pads, spots = tuple(pads), tuple(spots)
    if not pads:
        raise DesignError(f"请选择{label}焊盘")
    for pad in pads:
        if not isinstance(pad, Pad) or board.by_id.get(pad.ident) is not pad:
            raise DesignError(f"{label}焊盘不属于当前板图")
        if not pad.net or pad.net != pads[0].net or not pad.layers or (pad.drill and not pad.plated):
            raise DesignError(f"{label}焊盘须位于同一有铜面的网络")
    net = pads[0].net
    for issue in board.issues:
        if issue.blocking and issue.net in (net, "*"):
            raise DesignError(f"{label}网络有未解决的导入问题\n" + str(issue))
    ids = list(dict.fromkeys(p.ident for p in pads))
    if len(ids) > MAX_PORTS:
        raise DesignError(f"每个工程最多设置 {MAX_PORTS} 个{label}端口")
    settings = project.case.settings
    contacts = Contacts([(ident,) for ident in ids])
    if len(ids) == 1 and not spots:
        resolve(board, settings, {net})
        planes = contact_planes(board, {net}, contacts, lambda: check_abort(cancel))
        model = ReturnModel(
            {ids[0]: 0}, np.zeros((1, 1)), (f"{label}端共用 {pads[0].name}，无端口间压降。",)
        )
        model.remember(board, planes, spots, label)
        return model
    nw = mesh_contacts(board, settings, {net}, contacts, checkpoint=lambda: check_abort(cancel))
    check_abort(cancel)
    ports = list(dict.fromkeys(nw.terminals.values()))
    terminals = {}
    for ident, node in nw.terminals.items():
        pad = board.by_id[ident]
        layer = board.terminal_layer(pad)
        face = sh.intersection(nw.planes[net, layer], pad.outer(layer), grid_size=GRID)
        if sum(part.area > GRID**2 for part in sh.get_parts(face)) > 1:
            raise DesignError(f"{label}焊盘 {pad.name} 的安装面分成多块铜面，无法确定接触点")
        if nw.components[node] != nw.components[nw.plus]:
            raise DesignError(f"{label}断路，{pad.name} 未连接至 {pads[0].name}，请检查焊盘与铜面")
        terminals[ident] = ports.index(node)
    notes = (
        f"{net} {label}按 {len(nw.area):,} 个铜面单元和孔壁电阻计算，参考 {pads[0].name}。",
        f"铜温 {settings.temperature_c:g} °C，网格步长 {settings.mesh_mm:g} mm。未计{label}路径的电感及高频损耗。",
        *nw.materials.assumptions,
    )
    model = ReturnModel(terminals, np.zeros((len(ports), len(ports))), notes)
    field = _Field(board, nw, nw.materials.rho_mm(settings.temperature_c), label)
    _reduce(field, model, ports, spots, cancel)
    if model._field is None:
        model.remember(board, nw.planes, spots, label)
    check_abort(cancel)
    return model
