"""Solve all PCB sources, loads and the shared return copper in one analysis.

Only numeric model values and locally generated node names reach ngspice. PCB
labels and user-entered descriptions are display metadata, never deck fragments.
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict

import numpy as np

from ..board import DesignError, Pad, Via
from .capture import Capture
from .ngspice import solve_encoded
from .pad_deck import Line, Port, compile_deck, ground, sweep
from .pad_network import build_network
from .pad_return import build_return
from .pad_setup import return_pad
from .pointwaves import Curve, Reading
from .report import engineering
from .schema import check_abort

_ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError)


def _focus(drive):
    """Start the two readouts on opposite portions of the settled cycles."""
    if drive.shape == "dc":
        return [8e-6, 28e-6]
    if drive.shape == "square":
        a = drive.duty_pct / 200.0
        b = a + 0.5
    elif drive.shape == "sine":
        a, b = 0.25, 0.75
    elif drive.shape == "triangle":
        a, b = 0.5, 0.0
    elif drive.shape == "custom":
        a = max(drive.points, key=lambda p: p[1])[0] * 0.01
        b = min(drive.points, key=lambda p: p[1])[0] * 0.01
    else:
        a, b = 0.8, 0.2
    phase = drive.phase_deg % 360 / 360
    return [(i + (x - phase) % 1) / drive.frequency_hz for i, x in enumerate((a, b), 1)]


def _response(times, voltage, current):
    # Exact time average of v(t)*i(t) for linearly interpolated, nonuniform samples.
    a, b = voltage[:-1], voltage[1:]
    power = ((2 * a + b) * current[:-1] + (a + 2 * b) * current[1:]) / 6
    return dict(
        low_v=float(voltage.min()),
        high_v=float(voltage.max()),
        peak_a=float(np.abs(current).max()),
        mean_w=float(np.sum(np.diff(times) * power) / (times[-1] - times[0])),
    )


def _weighted(weights, read):
    """Sample a reduced sheet using the same terminal basis as its admittance."""
    return sum(coefficient * read(node) for node, coefficient in weights.items())


def _contact_notes(lines):
    out = []
    for line in lines:
        if len(lines) > 1:
            out.append("网络 " + line.circuit.net)
        for p in line.ports:
            neg = p.negative.name if p.negative else "理想地"
            if p.role == "source":
                kind = "电压源" if p.item.kind == "voltage" else "电流源"
                resistance = engineering(p.item.resistance_ohm, "Ω")
                out.append(
                    f"{p.pad.name} ↔ {neg}   {kind} · {p.item.summary()} · {p.item.phase_deg:g}° · 内阻 {resistance}"
                )
            else:
                out.append(f"{p.pad.name} ↔ {neg}   {p.item.summary()}")
    return out


def _measure(project, lines, model, spots, cancel):
    sources = [p for line in lines for p in line.ports if p.role == "source"]
    first = sources[0]
    timing = sweep([p.item for p in sources])
    ref = first.negative.name if first.negative else "理想地"
    if len(sources) == 1:
        title = f"{first.pad.name} · {first.item.summary()}"
    else:
        name = first.pad.net if len(lines) == 1 else f"{len(lines)} 网共用 {first.negative.net}"
        loads = sum(len(line.circuit.loads) for line in lines)
        title = f"{name} · {len(sources)} 源 · {loads} 负载"
    missing = {}
    for graph in [line.graph for line in lines] + ([model] if model else []):
        missing.update({n: Reading(title, reason=note) for n, note in graph.missing.items()})
    if all(spot.number in missing for spot in spots):
        return missing
    check_abort(cancel)
    deck = compile_deck(lines, model, timing, project.case.settings.temperature_c)
    data, engine, warnings = solve_encoded(deck, cancel=cancel, timeout=20)
    check_abort(cancel)
    if timing.dc:
        t = np.array([0.0, timing.duration])
        data = {k: np.repeat(v[0], 2) for k, v in data.items()}
    else:
        t = data["time"]
    if (
        len(t) < 2
        or t[-1] < timing.duration * (1 - 1e-8)
        or not all(np.isfinite(v).all() for v in data.values())
    ):
        raise DesignError("焊盘仿真未完成，请检查参数和连接")
    values, units = {}, {}
    channels = defaultdict(list)

    def add(n, key, x, unit, caption, note):
        values[key] = x
        units[key] = unit
        channels[n].append(Curve(caption, t, x, unit, note))

    notes = list(timing.notes)
    if model:
        notes.extend([f"电压基准为首个源的回流焊盘 {ref}。端电压减去了本地回流电位。", *model.notes])
        if any(e.c_f for line in lines for e in line.graph.edges):
            notes.append("π 型线路的两端电容分别接至邻近端口的回流点，未建模分布式回流电感和互耦。")
    notes.append("只接入手动放置的源和负载。未模拟其他器件、未选支路和分布式行波。")
    for p in sources:
        notes.extend(p.item.notes())
        if p.item.kind == "current":
            notes.append("理想电流源并联内阻，未设置输出限压，轻载时可能产生很高的电压。")
    for line in lines:
        notes.extend(line.graph.notes)

    ground_v = [np.zeros_like(t)]
    if model:
        ground_v.extend(data[f"v({ground(j)})"] for j in range(1, len(model.conductance)))
    ground_samples = np.asarray(ground_v) if model and model.voltages else None
    response = {}
    port_response = {"source": {}, "load": {}}
    roles = defaultdict(list)
    for line in lines:
        for p in line.ports:
            returning = ground_v[p.ret]
            v = data[f"v({p.node})"] - returning
            i = data[p.amps]
            stats = _response(t, v, i)
            if model:
                stats.update(low_return_v=float(returning.min()), high_return_v=float(returning.max()))
            if p.role == "source":
                stats["min_a"] = float(i.min())
                # A negative half-cycle driving a resistor still delivers
                # energy. Report backfeed only for current into a positive pin.
                stats["reverse_a"] = float(i.min(where=v > 1e-9, initial=0.0))
                if len(line.circuit.sources) > 1 and stats["reverse_a"] < -max(
                    1e-9, stats["peak_a"] * 1e-6
                ):
                    warnings.append(
                        f"{p.pad.name} 存在倒灌，正电压时最低源电流 {engineering(stats['reverse_a'], 'A')}，请核对并联驱动能力。"
                    )
            elif p.item.kind == "current" and p.item.current_a and stats["low_v"] < -1e-6:
                warnings.append(f"{p.pad.name} 的理想恒流负载使端电压为负，请检查驱动能力")
            port_response[p.role][p.pad.ident] = stats
            roles[p.pad.ident].append(p)
    signal = {line.circuit.net: line for line in lines}
    for spot in spots:
        n = spot.number
        if n in missing:
            continue
        line = signal.get(spot.obj.net)
        if line is None:
            if model is None or n not in model.voltages:
                missing[n] = Reading(title, reason="此处未连到回流网络，请检查铜面和过孔")
                continue
            volts = model.voltages[n] @ ground_samples
            note = f"{spot.name} 相对 {ref} 的回流电位"
            if n not in model.currents:
                note += "，此处无唯一可测截面，不能确定支路电流"
            add(n, f"V(P{n})", volts, "V", "回流压降", note)
            if n in model.currents:
                amps = model.currents[n] @ ground_samples
                add(n, f"I(P{n})", amps, "A", "回流电流", model.directions[n])
            continue
        graph = line.graph
        if n not in graph.probes:
            missing[n] = Reading(title, reason="测点与信号源未连通")
            continue

        def node_v(index, line=line):
            return data[f"v({line.node(index)})"]

        volts = node_v(graph.probes[n])
        if n in graph.voltages:
            volts = _weighted(graph.voltages[n], node_v)
        contacts = []
        if isinstance(spot.obj, Pad) and spot.layer == project.board.terminal_layer(spot.obj):
            contacts = roles[spot.obj.ident]
        contact = contacts[0] if contacts else None
        g = ground_v[contact.ret] if contact else ground_v[0]
        datum = contact.negative.name if contact and contact.negative else ref
        detail = f"{spot.name} 对 {datum}"
        if contact and contact.role == "load":
            detail += " · " + contact.item.summary()
        if not contacts and n not in graph.sensors and n not in graph.currents:
            detail += "，此处没有唯一可测支路电流"
        add(n, f"V(P{n})", volts - g, "V", "端电压", detail)
        for p in contacts:
            response[f"{n}.{p.role}"] = port_response[p.role][p.pad.ident]
            current = data[p.amps]
            if p.role == "source":
                key = str(p.index) if p.index else ""
                add(
                    n,
                    f"I(source{key})",
                    current,
                    "A",
                    "源电流",
                    f"{p.pad.name} 流入板内为正，正端电压为正时负电流表示倒灌",
                )
                if p.item.kind == "voltage":
                    add(n, f"V(input{key})", p.item.samples(t), "V", "设定电压", "串联内阻前的理想电压源")
                else:
                    add(
                        n,
                        f"I(input{key})",
                        p.item.samples(t),
                        "A",
                        "设定电流",
                        "未扣除并联内阻分流的理想电流源",
                    )
            else:
                add(n, f"I(load{p.index})", current, "A", "负载电流", f"{p.pad.name} 流入负载为正")
                if p.ret != contact.ret:
                    add(
                        n,
                        f"V(load{p.index})",
                        volts - ground_v[p.ret],
                        "V",
                        "负载端电压",
                        f"{p.pad.name} 对 {p.negative.name}",
                    )
                    add(
                        n,
                        f"V(loadret{p.index})",
                        ground_v[p.ret],
                        "V",
                        "负载回流压降",
                        f"{p.negative.name} 对 {ref}",
                    )
        if model and contact:
            add(n, f"V(ref{n})", g, "V", "回流压降", f"{datum} 对 {ref}")
            add(n, f"V(abs{n})", volts, "V", "对基准电压", f"{spot.name} 对 {ref}，包含本地回流电位")
        if n in graph.sensors:
            i, sign, direction = graph.sensors[n]
            label = "过孔电流" if isinstance(spot.obj, Via) else "走线电流"
            add(n, f"I(P{n})", sign * data[f"i(v{line.wire(i)})"], "A", label, direction)
        elif n in graph.currents and not contacts:
            amps = _weighted(graph.currents[n], node_v)
            add(n, f"I(P{n})", amps, "A", "走线电流", graph.directions[n])
    info = dict(
        title=title,
        engine=engine,
        model="pad_signals",
        circuit=lines[0].circuit.data(),
        circuits=[line.circuit.data() for line in lines],
        connections=_contact_notes(lines),
        focus=_focus(timing.trigger) if not timing.dc else [timing.duration * 0.2, timing.duration * 0.7],
        response=response,
        port_response=port_response,
        reference=ref,
        physical=model is not None,
        notes=list(dict.fromkeys(notes)),
        warnings=warnings,
        spice=deck,
    )
    cap = Capture("time", t, values, units, info)
    return {**missing, **{n: Reading(title, tuple(items), capture=cap) for n, items in channels.items()}}


def _sites(spots):
    return tuple((s.number, id(s.obj), s.layer, s.xy) for s in spots)


def _retain(cache, key, entry, limit):
    cache[key] = entry
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)


class PadSolver:
    """Reuse forward graphs, reduced return planes and unaffected captures independently."""

    def __init__(self):
        self.forward = OrderedDict()
        self.returns = OrderedDict()
        self.cache = OrderedDict()
        self.contacts = OrderedDict()

    def _line(self, project, circuit, number, points, stamp, cancel):
        board = project.board
        pins = tuple(pin for pin, _ in circuit.sources)
        loads = tuple(pin for pin, _ in circuit.loads)
        key = (stamp, pins, loads, circuit.reference, circuit.physical, _sites(points))
        graph = self.forward.get(key)
        if graph is None:
            graph = build_network(
                project,
                board.by_id[pins[0]],
                [board.by_id[k] for k in loads],
                points,
                circuit.reference,
                sources=[board.by_id[k] for k in pins[1:]],
                physical=circuit.physical,
                cancel=cancel,
            )
            check_abort(cancel)
            _retain(self.forward, key, graph, 16)
        else:
            self.forward.move_to_end(key)
        return Line(number, circuit, graph, [])

    def _return(self, project, pads, points, stamp, cancel):
        key = (stamp, tuple(dict.fromkeys(p.ident for p in pads)))
        sites = _sites(points)
        result = None
        if entry := self.returns.get(key):
            self.returns.move_to_end(key)
            if sites == entry[0]:
                return entry[1]
            result = entry[1].resample(points, cancel=cancel)
        if result is None:
            result = build_return(project, pads, points, cancel=cancel)
        check_abort(cancel)
        _retain(self.returns, key, (sites, result), 2)
        return result

    def _connect(self, project, lines, return_spots, stamp, cancel):
        board = project.board
        negative = {}
        for line in lines:
            c = line.circuit
            for pin, role, _ in c.ports():
                if not c.physical:
                    continue
                check_abort(cancel)
                key = (id(board), pin, c.reference, c.return_id(pin, role))
                if key not in self.contacts:
                    pad = return_pad(board, c, pin, role)
                    if pad is None:
                        raise DesignError(
                            f"{board.by_id[pin].name} 未找到 {c.reference} 回流焊盘，请另选回流网络或使用理想地"
                        )
                    _retain(self.contacts, key, pad, 128)
                negative[pin, role] = self.contacts[key]
        model = self._return(project, negative.values(), return_spots, stamp, cancel) if negative else None
        indexes = defaultdict(int)
        for line in lines:
            for pin, role, item in line.circuit.ports():
                end = negative.get((pin, role))
                ret = model.terminals[end.ident] if end else 0
                lookup = line.graph.sources if role == "source" else line.graph.loads
                line.ports.append(
                    Port(board.by_id[pin], end, item, line.node(lookup[pin]), ret, indexes[role])
                )
                indexes[role] += 1
        return model

    def solve(self, project, circuits, spots, cancel=None, *, cancel_copper=None):
        """Solve all drives in a shared return group in a single ngspice time step."""
        spots = tuple(spots)
        circuits = tuple(circuits)
        stamp = (id(project.board), project.signature(project.index))
        names = tuple(c.net for c in circuits)
        key = (stamp, circuits, _sites(spots))
        if cancel_copper is None:
            cancel_copper = cancel
        try:
            check_abort(cancel)
            if (cached := self.cache.get(names)) and cached[0] == key:
                self.cache.move_to_end(names)
                return cached[1]
            for c in circuits:
                if c.physical and not c.reference:
                    raise DesignError(f"请为 {c.net} 选择回流网络和焊盘，或切换到理想地")
            lines = [
                self._line(project, c, i, [s for s in spots if s.obj.net == c.net], stamp, cancel_copper)
                for i, c in enumerate(circuits)
            ]
            returns = [s for s in spots if s.obj.net not in names]
            model = self._connect(project, lines, returns, stamp, cancel_copper)
            check_abort(cancel)
            result = _measure(project, lines, model, spots, cancel)
            check_abort(cancel)
            _retain(self.cache, names, (key, result), 8)
            return result
        except _ERRORS as exc:
            check_abort(cancel)
            return {
                s.number: Reading("焊盘激励", reason=str(exc) or "请检查焊盘连接和电路参数") for s in spots
            }
