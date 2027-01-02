"""Compile verified copper networks and independent, finite-impedance port models.

No imported label, user expression or file name is inserted into a SPICE card.
All node and element names are generated locally from bounded integer indices.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import dist

from ..board import DesignError, Pad
from .pad_network import Network
from .pad_setup import Circuit
from .pad_stimulus import Drive, Load
from .report import engineering
from .waves import fmt


def ground(node):
    return f"g{node}" if node else "0"


@dataclass(frozen=True)
class Port:
    pad: Pad
    negative: Pad | None
    item: Drive | Load
    node: str
    ret: int
    index: int

    @property
    def role(self):
        return "source" if isinstance(self.item, Drive) else "load"

    @property
    def sensor(self):
        return ("out" if self.role == "source" else "load") + str(self.index)

    @property
    def amps(self):
        return f"i(v{self.sensor})"


@dataclass
class Line:
    index: int
    circuit: Circuit
    graph: Network
    ports: list[Port]

    def node(self, number):
        return f"n{self.index}x{number}"

    def wire(self, edge):
        return f"wire{self.index}x{edge}"

    def local_ground(self, number):
        """Tie each half of the pi capacitance to a real, nearby return contact."""
        xy = self.graph.positions[number][:2]
        closest = min(
            self.ports, key=lambda p: (p.node != self.node(number), dist(xy, p.pad.pos), p.pad.ident)
        )
        return ground(closest.ret)


@dataclass(frozen=True)
class Sweep:
    duration: float
    step: float
    dc: bool
    trigger: Drive
    notes: tuple[str, ...]


def sweep(drives):
    """Show four cycles of the slowest varying input, respecting the fast edges.

    Bound extreme frequency ratios instead of expanding a million PWL cycles
    or allowing undersampled sinusoids to alias into apparently slow signals.
    """
    varying = [d for d in drives if not d.constant]
    if not varying:
        d = drives[0]
        duration = 40e-6 if d.shape == "dc" else 4 / d.frequency_hz
        return Sweep(duration, 0.0, True, d, ("直流工作点，按恒定值显示，未施加上电边沿。",))
    slow = min(varying, key=lambda d: d.frequency_hz)
    fast = max(varying, key=lambda d: d.frequency_hz)
    # At most 128 cycles even for a 256-knot custom drive. Bound all PWL cards
    # together as well. Every drive retains its original frequency and phase.
    rates = [
        ((len(d.points) if d.shape == "custom" else 4), d.frequency_hz)
        for d in varying
        if d.shape != "sine"
    ]
    bound = 128 / fast.frequency_hz
    if rates:
        bound = min(bound, (160000 - sum(2 * n for n, _ in rates)) / sum(n * f for n, f in rates))
    window = 4 / slow.frequency_hz
    duration = min(window, bound)
    notes = []
    if duration < window:
        notes.append(
            "频率跨度或关键点数较大，已将共同观察时间缩短为 "
            + engineering(duration, "s")
            + "；各源频率未变。"
        )
    step = min(duration / 1600, 1 / (fast.frequency_hz * 100))
    return Sweep(duration, step, False, slow if duration == window else fast, tuple(notes))


def _return_elements(model):
    """Stamp the full terminal admittance, including common-path coupling."""
    if model is None:
        return
    y = model.conductance
    for b in range(1, len(y)):
        for a in range(b):
            gij = -float(y[a, b])
            if not gij:
                continue
            # A VCCS in parallel with its control port stamps the signed
            # conductance, including any small positive FEM off-diagonals.
            pair = f"{ground(b)} {ground(a)}"
            yield f"Gret{a}x{b} {pair} {pair} {fmt(gij)}"


def _copper(line):
    graph = line.graph
    wires = {k for k, _, _ in graph.sensors.values()}
    for i, edge in enumerate(graph.edges):
        key = f"{line.index}x{i}"
        a, b = line.node(edge.a), line.node(edge.b)
        if edge.c_f:
            half = fmt(edge.c_f / 2)
            yield f"C{key}a {a} {line.local_ground(edge.a)} {half}"
            yield f"C{key}b {b} {line.local_ground(edge.b)} {half}"
        if i in wires:
            yield f"V{line.wire(i)} {a} w{key} 0"
            a = f"w{key}"
        if edge.l_h:
            yield f"L{key} {a} m{key} {fmt(edge.l_h)}"
            a = f"m{key}"
        if edge.r_ohm < 0:
            yield f"Gsheet{key} {a} {b} {a} {b} {fmt(1 / edge.r_ohm)}"
        else:
            yield f"R{key} {a} {b} {fmt(edge.r_ohm)}"


def _source(p, duration):
    drive = p.item
    excitation = drive.spice(duration)
    i = p.index
    g = ground(p.ret)
    if drive.kind == "voltage":
        yield f"Vinput{i} raw{i} {g} {excitation}"
        yield f"Rsrc{i} raw{i} port{i} {fmt(drive.resistance_ohm)}"
    else:
        yield f"Iinput{i} {g} port{i} {excitation}"
        yield f"Rsrc{i} port{i} {g} {fmt(drive.resistance_ohm)}"
    yield f"V{p.sensor} port{i} {p.node} 0"


def _termination(p):
    load = p.item
    name = p.sensor
    g = ground(p.ret)
    yield f"V{name} {p.node} {name} 0"
    if load.kind in ("resistor", "rc", "rl"):
        tail = f"coil{p.index}" if load.kind == "rl" else g
        yield f"R{name} {name} {tail} {fmt(load.resistance_ohm)}"
    if load.kind in ("capacitor", "rc"):
        yield f"C{name} {name} {g} {fmt(load.capacitance_f)}"
    if load.kind == "rl":
        yield f"L{name} coil{p.index} {g} {fmt(load.inductance_h)}"
    if load.kind == "current":
        yield f"I{name} {name} {g} {fmt(load.current_a)}"


def compile_deck(lines, model, timing, temperature):
    body = [
        "Simulform PCB coupled pad stimulus",
        ".options method=gear maxord=2 reltol=1e-5 abstol=1e-12 vntol=1e-9",
        ".temp " + fmt(temperature),
        *_return_elements(model),
    ]
    save = {}
    for line in lines:
        for p in line.ports:
            if p.role == "source":
                body.extend(_source(p, timing.duration))
            else:
                body.extend(_termination(p))
            save[p.amps] = None
            save[f"v({p.node})"] = None
            if p.ret:
                save[f"v({ground(p.ret)})"] = None
        body.extend(_copper(line))
        for node in line.graph.probes.values():
            save[f"v({line.node(node)})"] = None
        for edge, _, _ in line.graph.sensors.values():
            save[f"i(v{line.wire(edge)})"] = None
    if len(save) > 220:
        raise DesignError("焊盘仿真通道过多，请减少端口或测点")
    vectors = list(save)
    for k in range(0, len(vectors), 10):
        body.append(".save " + " ".join(vectors[k : k + 10]))
    step = fmt(timing.step)
    body.extend((".op" if timing.dc else f".tran {step} {fmt(timing.duration)} 0 {step}", ".end", ""))
    return "\n".join(body)
