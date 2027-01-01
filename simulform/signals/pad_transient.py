"""Simulate a single driven PCB net at all selected points in one transient analysis.

Only numeric model values and locally generated node names reach ngspice. PCB
labels and user-entered descriptions are display metadata, never deck fragments.
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict, deque

import numpy as np

from ..board import DesignError, Pad, Trace, Via
from .capture import Capture
from .ngspice import solve_encoded
from .pad_network import build_network
from .pointwaves import Curve, Reading
from .report import engineering
from .schema import check_abort
from .waves import fmt

_ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError)


def _line_sensors(graph, spots):
    """Choose the series arm toward a probe, only on an unambiguous path from the driver."""
    edges = defaultdict(list)
    for i, e in enumerate(graph.edges):
        edges[e.a].append((e.b, i, -1))
        edges[e.b].append((e.a, i, 1))
    levels = {graph.source: 0}
    queue = deque([graph.source])
    while queue:
        node = queue.popleft()
        for child, _, _ in edges[node]:
            if child not in levels:
                levels[child] = levels[node] + 1
                queue.append(child)
    out = {}
    for spot in spots:
        node = graph.probes.get(spot.number)
        if node not in levels or not isinstance(spot.obj, (Trace, Via)) or len(edges[node]) > 2:
            continue
        incoming = [(i, sign) for parent, i, sign in edges[node] if levels[parent] < levels[node]]
        if len(incoming) == 1:
            out[spot.number] = incoming[0]
    return out


def _copper(graph, sensors):
    for i, e in enumerate(graph.edges):
        a, b = f"n{e.a}", f"n{e.b}"
        if e.c_f:
            half = fmt(e.c_f / 2.0)
            yield f"C{i}a {a} 0 {half}"
            yield f"C{i}b {b} 0 {half}"
        if i in sensors:
            yield f"Vwire{i} {a} w{i} 0"
            a = f"w{i}"
        if e.l_h:
            yield f"L{i} {a} m{i} {fmt(e.l_h)}"
            a = f"m{i}"
        yield f"R{i} {a} {b} {fmt(e.r_ohm)}"


def _termination(index, node, load):
    name = f"load{index}"
    yield f"V{name} n{node} {name} 0"
    if load.kind in ("resistor", "rc", "rl"):
        tail = f"coil{index}" if load.kind == "rl" else "0"
        yield f"R{name} {name} {tail} {fmt(load.resistance_ohm)}"
    if load.kind in ("capacitor", "rc"):
        yield f"C{name} {name} 0 {fmt(load.capacitance_f)}"
    if load.kind == "rl":
        yield f"L{name} coil{index} 0 {fmt(load.inductance_h)}"
    if load.kind == "current":
        yield f"I{name} {name} 0 {fmt(load.current_a)}"


def _deck(circuit, graph, sensors, duration, temperature):
    drive = circuit.drive
    body = [
        "Simulform PCB pad stimulus",
        ".options method=gear maxord=2 reltol=1e-5 abstol=1e-12 vntol=1e-8",
        ".temp " + fmt(temperature),
    ]
    excitation = drive.spice(duration)
    if drive.kind == "voltage":
        body.extend((f"Vinput raw 0 {excitation}", f"Rsrc raw port {fmt(drive.resistance_ohm)}"))
    else:
        body.extend((f"Iinput 0 port {excitation}", f"Rsrc port 0 {fmt(drive.resistance_ohm)}"))
    body.append(f"Vout port n{graph.source} 0")
    wires = sorted({i for i, _ in sensors.values()})
    body.extend(_copper(graph, wires))
    save = ["i(vout)"]
    save.extend(f"v(n{node})" for node in sorted(set(graph.probes.values())))
    save.extend(f"i(vwire{i})" for i in wires)
    for i, (pin, load) in enumerate(circuit.loads):
        body.extend(_termination(i, graph.loads[pin], load))
        save.append(f"i(vload{i})")
    for i in range(0, len(save), 10):
        body.append(".save " + " ".join(save[i : i + 10]))
    # Breakpoints from the source shape are additional to this sampling ceiling.
    step = fmt(duration / 1600)
    body.extend((".op" if drive.constant else f".tran {step} {fmt(duration)} 0 {step}", ".end", ""))
    return "\n".join(body)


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


def _measure(project, circuit, graph, spots, cancel):
    source = project.board.by_id[circuit.source]
    drive = circuit.drive
    title = f"{source.name} · {drive.summary()}"
    missing = {
        spot.number: Reading(title, reason=graph.missing.get(spot.number, "测点与信号源未连通"))
        for spot in spots
        if spot.number not in graph.probes
    }
    if not graph.probes:
        return missing
    duration = 40e-6 if drive.shape == "dc" else 4.0 / drive.frequency_hz
    sensors = _line_sensors(graph, spots)
    deck = _deck(circuit, graph, sensors, duration, project.case.settings.temperature_c)
    check_abort(cancel)
    data, engine, warnings = solve_encoded(deck, cancel=cancel, timeout=15)
    check_abort(cancel)
    if drive.constant:
        # A constant input has one operating point. Avoid turning transient
        # integration roundoff into spurious microvolt ripple or frequency.
        t = np.array([0.0, duration])
        data = {k: np.repeat(v[0], 2) for k, v in data.items()}
    else:
        t = data["time"]
    if len(t) < 2 or t[-1] < duration * (1 - 1e-8):
        raise DesignError("焊盘仿真未完成，请检查参数和连接")
    values, units = {}, {}
    channels = defaultdict(list)

    def add(n, key, x, unit, caption, note):
        values[key] = x
        units[key] = unit
        channels[n].append(Curve(caption, t, x, unit, note))

    ref = circuit.reference or "理想地"
    notes = [
        "只接入手动放置的源和负载，未模拟板上其他器件。走线采用集中 π 型网络，未模拟分布式行波。",
        *drive.notes(),
        *graph.notes,
    ]
    if drive.constant:
        notes.insert(0, "直流工作点，按恒定值显示，未施加上电边沿。")
    if drive.kind == "current":
        notes.insert(0, "理想电流源并联内阻，未设置输出限压，轻载时可能产生很高的电压。")
    response = {}
    load_indices = {pid: (i, load) for i, (pid, load) in enumerate(circuit.loads)}
    for spot in spots:
        n = spot.number
        if n not in graph.probes:
            continue
        node = graph.probes[n]
        voltage = data[f"v(n{node})"]
        pin = (
            spot.obj.ident
            if isinstance(spot.obj, Pad) and spot.layer == project.board.terminal_layer(spot.obj)
            else None
        )
        note = f"{spot.name} 对 {ref}"
        if pin in load_indices:
            note += "  ·  " + load_indices[pin][1].summary()
        add(n, f"V(P{n})", voltage, "V", "端电压", note)
        if pin == circuit.source:
            add(n, "I(source)", data["i(vout)"], "A", "源电流", f"{source.name} 流入板内的净电流")
            if drive.kind == "voltage":
                add(n, "V(input)", drive.samples(t), "V", "设定电压", "串联内阻前的理想电压源")
            else:
                add(n, "I(input)", drive.samples(t), "A", "设定电流", "未扣除并联内阻分流的理想电流源")
            response[n, "source"] = _response(t, voltage, data["i(vout)"])
        if pin in load_indices:
            i, load = load_indices[pin]
            add(n, f"I(load{i})", data[f"i(vload{i})"], "A", "负载电流", f"{spot.name} 流入负载为正")
            response[n, "load"] = _response(t, voltage, data[f"i(vload{i})"])
            if load.kind == "current" and load.current_a and np.min(voltage) < -1e-6:
                warnings.append(f"{spot.name} 的理想恒流负载使端电压为负，请检查驱动能力")
        if n in sensors:
            i, sign = sensors[n]
            add(
                n,
                f"I(P{n})",
                sign * data[f"i(vwire{i})"],
                "A",
                "走线电流",
                "测点靠近源端一侧的串联支路电流，沿源端到测点方向为正",
            )
    info = dict(
        title=title,
        engine=engine,
        model="pad_signals",
        circuit=circuit.data(),
        connections=[
            (
                f"参考 {ref}（理想回流）   "
                f"{'串联' if drive.kind == 'voltage' else '并联'}内阻 {engineering(drive.resistance_ohm, 'Ω')}"
            ),
            *(f"{project.board.by_id[pin].name}    {load.summary()}" for pin, load in circuit.loads),
        ],
        focus=_focus(drive),
        response={f"{n}.{role}": metrics for (n, role), metrics in response.items()},
        notes=list(dict.fromkeys(notes)),
        warnings=warnings,
        spice=deck,
    )
    cap = Capture("time", t, values, units, info)
    return {**missing, **{n: Reading(title, tuple(items), capture=cap) for n, items in channels.items()}}


class PadSolver:
    """One recent result per driven net. Editing a value reuses the physical network."""

    def __init__(self):
        self.cache = OrderedDict()

    def solve(self, project, circuit, spots, cancel=None):
        if not circuit.drive:
            return {s.number: Reading("焊盘负载", reason=f"请在 {circuit.net} 上添加信号源") for s in spots}
        site = tuple((s.number, id(s.obj), s.layer, s.xy) for s in spots)
        pins = tuple(pin for pin, _ in circuit.loads)
        key = (project.signature(project.index), circuit.source, circuit.reference, pins, site)
        try:
            check_abort(cancel)
            entry = self.cache.get(circuit.net)
            if entry and entry[0] == key:
                self.cache.move_to_end(circuit.net)
                if entry[2] == circuit:
                    return entry[3]
                graph = entry[1]
            else:
                board = project.board
                graph = build_network(
                    project,
                    board.by_id[circuit.source],
                    [board.by_id[k] for k in pins],
                    spots,
                    circuit.reference,
                    cancel=cancel,
                )
                check_abort(cancel)
                self.cache[circuit.net] = (key, graph, None, None)
                while len(self.cache) > 8:
                    self.cache.popitem(last=False)
            result = _measure(project, circuit, graph, spots, cancel)
            check_abort(cancel)
            self.cache[circuit.net] = (key, graph, circuit, result)
            return result
        except _ERRORS as exc:
            check_abort(cancel)
            return {
                s.number: Reading("焊盘激励", reason=str(exc) or "请检查焊盘连接和电路参数") for s in spots
            }
