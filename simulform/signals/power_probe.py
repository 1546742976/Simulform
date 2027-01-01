"""Board point voltages under simultaneous load ramps at the DC operating temperature.

For copper currents i and a positive load current demand u, the port voltages
are Vs - R i. One ideal shunt capacitor C per active load gives
    C R di/dt + i = u.
R includes feed, return and mutual terms. Its modes are independent first-order
systems. The separate nodal responses recover voltages relative to source minus.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import shapely as sh

from ..board import XY, DesignError, Pad, Region, Trace, Via
from ..copper import GRID
from ..dc import simulate, solve_dc
from ..network import assemble
from ..project import Project
from ..results import Run
from ..scenario import bounded
from .capture import Capture
from .schema import check_abort

Point = tuple[Pad | Trace | Via | Region, int, XY]
_MAX_RESPONSES = 8 * 1024**2  # 64 MiB for the reusable nodal transfer matrix.


@dataclass
class _Model:
    run: Run
    resistance: np.ndarray
    interpolate: Callable
    contacts: list
    walls: dict
    flats: list | None

    def locate(self, obj, layer, xy):
        """Resolve a pad face, plated wall, meshed triangle or equipotential stub."""
        site = sh.Point(xy)
        if isinstance(obj, (Pad, Via)) and obj.drill and obj.hole().covers(site):
            kind = "via" if isinstance(obj, Via) else "pth"
            wall = self.walls.get((kind, obj.ident, obj.net, obj.pos, layer))
            if wall is not None:
                return *wall, "孔壁"
            return None
        for pad, face, shape, sample in self.contacts:
            if face == layer and pad.net == obj.net and shape.covers(site):
                return *sample, "端子 " + pad.name
        hit = self.run.locate(*xy, layer)
        if hit is not None:
            i, weights = hit
            if self.run.meta["nets"][self.run.fields["net"][i]] == obj.net:
                return *self.interpolate(i, weights), "铜面插值"
        for key, shape, sample in self.flats or ():
            if key == (obj.net, layer) and shape.covers(site):
                return *sample, "等电位铜面"
        return None


def _contacts(board, electrodes):
    for ident, sample in electrodes.items():
        pad = board.by_id[ident]
        face = board.terminal_layer(pad)
        yield pad, face, pad.outer(face), sample


def _single(board, run, index):
    """With one active port, the signed bias field divided by I is dV/dI."""
    meta, fields = run.meta, run.fields
    ports = meta.get("port_resistance_ohm")
    if "supply" not in fields or not ports or not ports[index]:
        return None
    amps = meta["loads"][index]["amps"]
    source = meta["scenario"]["source"]["volts"]

    def interpolate(i, weights):
        high = bool(fields["supply"][i])
        delta = fields["volts"][i] - (source if high else 0)
        return high, np.array([weights @ delta / amps])

    contacts = list(
        _contacts(
            board,
            {
                ident: (high, np.array([delta / amps]))
                for ident, (high, delta) in meta["electrodes"].items()
            },
        )
    )
    walls = {}
    plated = (b for b in meta["branches"] if b["kind"] in ("via", "pth"))
    for b, (high, top, bottom) in zip(plated, fields["wall_delta"], strict=True):
        pos = (b["x_mm"], b["y_mm"])
        for face, delta in ((b["start"], top), (b["end"], bottom)):
            walls[b["kind"], b["id"], b["net"], pos, face - 1] = bool(high), np.array([delta / amps])
    return _Model(run, np.array([[sum(ports[index])]]), interpolate, contacts, walls, None)


def _model(project, run, active, cancel):
    case, board = project.case, project.board
    nw = assemble(board, case, lambda *_: check_abort(cancel))
    if nw.size * len(active) > _MAX_RESPONSES:
        raise DesignError("多点阶跃的增量矩阵超过 64 MiB，请增大电网格步长或减少有源负载")
    if not all(
        np.array_equal(run.fields[key], data)
        for key, data in (("xy", nw.xy), ("layers", nw.layers), ("net", nw.net_ids))
    ):
        raise DesignError("网格与直流结果不同，请重新计算当前工况")
    # An older saved run may have only the final heat map. Replay the thermal
    # iteration rather than applying that map to the preceding electrical step.
    sheet = run.fields.get("sheet_temperature")
    barrel = run.fields.get("barrel_temperature")
    if case.settings.thermal and run.meta["iterations"] > 1 and (sheet is None or barrel is None):
        e = simulate(board, case, lambda *_: check_abort(cancel), network=nw).electrical
        sheet, barrel = e.sheet_temperature, e.barrel_temperature
        del e

    def nodes(pins):
        return [nw.terminals[board.pad(pin).ident] for pin in pins]

    ports = [(nodes(load.positive), nodes(load.negative)) for load in active.values()]
    responses = np.empty((len(ports), nw.size))
    resistance = np.empty((len(ports), len(ports)))
    columns = {index: j for j, index in enumerate(active)}

    def collect(index, response):
        check_abort(cancel)
        j = columns[index]
        responses[j] = response
        for i, (pos, neg) in enumerate(ports):
            resistance[i, j] = np.mean(response[neg]) - np.mean(response[pos])

    check_abort(cancel)
    solve_dc(board, case, nw, sheet, barrel, on_step=collect)
    if not np.allclose(resistance, resistance.T, rtol=1e-6, atol=1e-10):
        raise DesignError("负载增量矩阵未通过互易性检查，请核对网格")
    rail = np.zeros(nw.size, dtype=np.int8)
    rail[nw.components == nw.components[nw.plus]] = 1
    rail[nw.components == nw.components[nw.minus]] = -1
    triangles = nw.nodes.astype(np.int32)

    def interpolate(i, weights):
        tri = triangles[i]
        return rail[tri[0]] > 0, responses[:, tri] @ weights

    def sample(node):
        return rail[node] > 0, responses[:, node]

    contacts = list(_contacts(board, {pid: sample(n) for pid, n in nw.terminals.items() if rail[n]}))
    walls = {}
    for b in nw.branches:
        if b.kind in ("via", "pth") and rail[b.a]:
            for layer, node in ((b.start, b.a), (b.end, b.b)):
                walls[b.kind, b.ident, b.net, b.pos, layer] = sample(node)
    flats = [(key, geom, sample(n)) for key, geom, n in nw.flat if rail[n]]
    return _Model(run, resistance, interpolate, contacts, walls, flats)


def _site_error(point, run):
    obj, layer, xy = point
    if not obj.net or obj.net not in run.meta["nets"]:
        return "该网络未接入当前供电回路"
    if not np.isfinite(xy).all():
        return "测点坐标无效"
    if isinstance(obj, (Via, Pad)):
        if layer not in obj.layers:
            return "所选层没有该焊盘或过孔"
        if isinstance(obj, Pad) and obj.drill and not obj.plated:
            return "非金属化孔无法测量电位"
        shape = obj.outer(layer) if isinstance(obj, Pad) else obj.shape()
        if obj.drill and obj.hole().covers(sh.Point(xy)):
            return ""
    else:
        if layer != obj.layer:
            return "所选层没有该图元"
        shape = obj.geometry if isinstance(obj, Region) else obj.shape()
    if not sh.dwithin(shape, sh.Point(xy), GRID):
        return "坐标不在所选铜面上"
    return ""


def _currents(resistance, amps, capacitance, rise, duration):
    eigen, modes = np.linalg.eigh((resistance + resistance.T) * 0.5)
    if eigen[0] < -max(1e-12, 1e-9 * eigen[-1]):
        raise DesignError("负载增量矩阵存在负电阻，请核对网格")
    tau = np.maximum(eigen, 0.0) * capacitance
    if rise is None:
        rise = max(1e-9, float(tau[-1]) * 0.1)
        if duration is not None:
            rise = min(rise, duration * 0.1)
    if duration is None:
        duration = 6 * rise + 32 * float(tau[-1])
    if rise >= duration:
        raise DesignError("阶跃上升时间应短于仿真时长")
    delay = min(duration * 0.1, (duration - rise) * 0.5)
    if delay + rise == delay:
        raise DesignError("时长与阶跃上升时间相差过大，请缩短仿真时长")
    # Include both ends of the ramp and resolve the transient even in a long window.
    x = np.unique(
        np.r_[
            np.linspace(0, duration, 1201),
            np.linspace(delay, delay + rise, 81),
            delay + rise + np.geomspace(1e-14, 1, 401, endpoint=False) * (duration - delay - rise),
        ]
    )
    t = np.maximum(x - delay, 0.0)
    ramp = np.minimum(t / rise, 1.0)
    steps = np.tile(ramp, (len(tau), 1))
    for i, constant in enumerate(tau):
        if constant == 0:
            continue
        # Exact ramp response followed by exponential settling. expm1 keeps
        # the integrated response accurate on short edges relative to tau.
        u = np.minimum(t, rise) / constant
        ratio = np.divide(np.expm1(-u), u, out=np.full_like(u, -1.0), where=u != 0)
        tail = np.minimum((rise - t) / constant, 0.0)
        steps[i] = ramp * ((1 + ratio) + ratio * np.expm1(tail))
    currents = modes @ ((modes.T @ amps)[:, None] * steps)
    params = dict(
        rise_s=rise, delay_s=delay, duration_s=duration, capacitance_f=capacitance, tau_s=tau.tolist()
    )
    return x, currents, params


def power_capture(
    project: Project,
    run: Run | None,
    points: list[Point],
    *,
    cancel=None,
    rise_s=None,
    duration_s=None,
    capacitance_f=10e-6,
    cache=None,
) -> tuple[Capture | None, list[str]]:
    """Ramp all active loads from zero to rated current. Slots retain the caller's numbering.

    The optional cache is a caller-owned dictionary for one run. Times are seconds,
    capacitance is in farads per active port. A zero capacitance disables filtering.
    """
    check_abort(cancel)
    if not points:
        return None, []
    if run is None or not run.matches(project, project.index):
        return None, ["请先计算当前直流工况"] * len(points)
    case = project.case
    active = {i: load for i, load in enumerate(case.loads) if load.amps > 0}
    if not active:
        return None, ["当前工况为空载，请设置非零电流后重新计算"] * len(points)
    if any(run.meta["loads"][i]["voltage_v"] <= 0 for i in active):
        return None, ["额定负载电压不足，请核对电源与负载"] * len(points)
    if len(active) > 64 or len(points) > 128:
        raise DesignError("多点阶跃最多支持 64 个非零负载和 128 个测点")
    capacitance_f = bounded(capacitance_f, "每支路去耦电容 F", 0, 100)
    if rise_s is not None:
        rise_s = bounded(rise_s, "上升时间 s", 1e-15, 1e6)
    if duration_s is not None:
        duration_s = bounded(duration_s, "仿真时长 s", 1e-15, 1e6)
    reasons = [_site_error(point, run) for point in points]
    if all(reasons):
        return None, reasons
    model = cache.get("power_probe") if cache is not None else None
    if model is None or model.run is not run:
        model = _single(project.board, run, next(iter(active))) if len(active) == 1 else None
    # Unmeshed, equipotential copper extensions need a topology lookup.
    # Upgrade the cache only once, including for a truly isolated island.
    hits = {}
    for index, point in enumerate(points):
        if reasons[index]:
            continue
        check_abort(cancel)
        if model is not None:
            hits[index] = model.locate(*point)
            if hits[index] is not None or model.flats is not None:
                continue
        model = _model(project, run, active, cancel)
        hits[index] = model.locate(*point)
    check_abort(cancel)
    if cache is not None:
        cache["power_probe"] = model

    amps = np.array([load.amps for load in active.values()])
    x, currents, params = _currents(model.resistance, amps, capacitance_f, rise_s, duration_s)
    values, sites = {}, {}
    for index, (obj, layer, xy) in enumerate(points):
        check_abort(cancel)
        if reasons[index]:
            continue
        hit = hits[index]
        if hit is None:
            reasons[index] = "该处没有接入电源的有效铜面"
            continue
        positive, response, source = hit
        baseline = case.source.volts if positive else 0.0
        key = f"P{index + 1}"
        values[key] = baseline + response @ currents
        reasons[index] = ("供电" if positive else "回流") + " · " + source
        sites[key] = dict(
            id=obj.ident,
            net=obj.net,
            layer=int(layer) + 1,
            xy_mm=list(map(float, xy)),
            source=reasons[index],
            rated_v=float(baseline + response @ amps),
        )
    if not values:
        return None, reasons
    units = dict.fromkeys(values, "V")
    values["I源"] = currents.sum(axis=0)
    units["I源"] = "A"
    params.update(
        reference=list(case.source.negative),
        source_v=case.source.volts,
        loads_a={load.name: load.amps for load in active.values()},
        points=sites,
    )
    notes = [
        "以电源负端 " + "、".join(case.source.negative) + " 为 0 V。非零负载同时从 0 A 升至工况电流。",
        (
            f"每个非零负载端外接 {capacitance_f * 1e6:g} µF 理想电容，"
            f"上升时间 {params['rise_s']:.6g} s，时长 {params['duration_s']:.6g} s。"
        ),
        (
            "固定额定工况铜温，供电与回流采用准静态有限元增量及耦合一阶 RC 模式。"
            "未计走线电感、传播延时、电容 ESR 和稳压器动态。"
        ),
        *run.meta.get("assumptions", []),
    ]
    info = dict(
        title="PCB 多点负载阶跃 · " + case.name,
        engine="Simulform · 准静态 RC",
        model="power_probe",
        current_reference="I源正向为电源正端流入板内，包含去耦电流。",
        power_probe=params,
        warnings=notes,
        notes=notes,
    )
    return Capture("time", x, values, units, info), reasons
