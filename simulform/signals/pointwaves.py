"""Resolve physical clicks to transient signals without treating a net label as a waveform."""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from math import dist

import numpy as np

from ..board import DesignError, Pad, Region, Trace, Via
from ..project import is_return
from .capture import Capture
from .circuit import Analysis, Experiment
from .lab import ANTENNA, FIRMWARE, MODELS, RF, recipe, run_lab
from .schema import check_abort


@dataclass(frozen=True)
class Spot:
    number: int
    obj: Pad | Trace | Via | Region
    layer: int
    xy: tuple[float, float]

    @property
    def name(self):
        if isinstance(self.obj, Pad):
            return self.obj.name
        if isinstance(self.obj, Via):
            return self.obj.ident
        return self.obj.net

    @property
    def description(self):
        net = self.obj.net
        kind = "走线" if isinstance(self.obj, Trace) else "铜面"
        title = self.name + " · " + net if isinstance(self.obj, (Pad, Via)) else net + " · " + kind
        return f"{title}    L{self.layer + 1}    X {self.xy[0]:.3f}    Y {self.xy[1]:.3f} mm"

    def matches(self, obj, layer, xy, tolerance):
        return (
            self.obj is obj
            and self.layer == layer
            and (isinstance(obj, (Pad, Via)) or dist(self.xy, xy) <= tolerance)
        )

    @property
    def position(self):
        return self.obj, self.layer, self.xy


@dataclass(frozen=True, eq=False)
class Curve:
    name: str
    time: np.ndarray
    values: np.ndarray
    unit: str
    detail: str

    def at(self, t):
        if not self.time[0] <= t <= self.time[-1]:
            return None
        if self.unit == "code":
            return float(self.values[np.searchsorted(self.time, t, side="right") - 1])
        return float(np.interp(t, self.time, self.values))


def subtract(name, a, b):
    """Preserve every bend of both piecewise-linear traces in the common interval."""
    if a.unit != b.unit or a.unit not in ("V", "A"):
        raise DesignError("只能比较两个电压或两个电流")
    if a.time is b.time:
        t = a.time
        delta = a.values - b.values
    else:
        t = np.union1d(a.time, b.time)
        t = t[(t >= max(a.time[0], b.time[0])) & (t <= min(a.time[-1], b.time[-1]))]
        if len(t) < 2:
            raise DesignError("测点采样区间没有重叠")
        delta = np.interp(t, a.time, a.values) - np.interp(t, b.time, b.values)
    return Curve(name, t, delta, a.unit, f"{a.name} − {b.name}")


@dataclass(frozen=True, eq=False)
class Reading:
    title: str
    curves: tuple[Curve, ...] = ()
    reason: str = ""
    capture: Capture | None = None

    def selected(self, channel=None):
        if not channel:
            return self.curves[0] if self.curves else None
        return next((c for c in self.curves if c.name == channel), None)


@dataclass(frozen=True, eq=False)
class Source:
    key: str
    title: str
    data: dict
    capture: Capture | None = None


@dataclass(frozen=True)
class Settings:
    capacitance_f: float = 10e-6
    rise_s: float | None = None
    voltage: float = 1.0
    edge_s: float = 100e-12
    driver_ohm: float = 50.0
    receiver_ohm: float | None = None


def _pins(data):
    """Candidate pins only. Definitive checks use the solved capture and actual geometry."""
    routes = data.get("routes")
    if isinstance(routes, dict):
        for route in routes.values():
            if isinstance(route, dict):
                for field in ("source", "destination"):
                    if isinstance(route.get(field), str):
                        yield route[field]
    config = data.get("config")
    mapping = config.get("mapping") if isinstance(config, dict) else None
    if isinstance(mapping, dict):
        for pins in mapping.values():
            if isinstance(pins, list):
                yield from (p for p in pins if isinstance(p, str))


def named_sources(project, live=None):
    if live is not None:
        yield live
    saved = project.analysis.get("experiments")
    if not isinstance(saved, list):
        return
    for i, data in enumerate(saved, 1):
        if not isinstance(data, dict) or not isinstance(data.get("config"), dict):
            continue
        config = data["config"]
        kind = data.get("type")
        if kind == "circuit":
            analysis = config.get("analysis", {})
            if not isinstance(analysis, dict) or analysis.get("kind", "tran") != "tran":
                continue
        elif not isinstance(kind, str) or kind not in MODELS or kind in RF or kind in ANTENNA:
            continue
        name = str(config.get("name") or f"实验 {i}").strip()[:90]
        yield Source(f"saved.{i}", f"工程 {i} · {name}", data)


def _demo_pwm():
    """The SF-01 connector carries logic signals, not high-side switch voltages."""
    cards, probes, mapping = [], [], {}
    for i, key in enumerate(("PWM_A", "PWM_B", "PWM_C", "EN")):
        delay = 1 + i * 50 / 3
        pulse = f"PULSE(0 3.3 {delay:g}u 12n 12n 24.988u 50u)" if i < 3 else "3.3"
        cards.extend([f"V{i} {key} 0 {pulse}", f"R{i} {key} 0 100k"])
        probes.append(f"V({key})")
        mapping[key] = [f"U1.{9 + i}", f"J5.{i + 1}"]
    exp = Experiment(
        "SF-01 · PWM 逻辑激励",
        "\n".join(cards),
        probes,
        Analysis(duration=150e-6, step=50e-9),
        mapping=mapping,
        notes=["20 kHz、3.3 V、相移 120° 的演示激励。EN 为高，同网等电位，未计算电机绕组。"],
    )
    return {"type": "circuit", "config": exp.data()}


def demo_sources(board):
    """These bindings belong to the built-in SF-01 only, never guessed for user boards."""
    if board.source or board.key != "demo" or board.fingerprint != "simulform:demo:1":
        return {}
    sources = {}
    for key, label, nets, routes in (
        ("i2c", "I²C · 2.2 kΩ", ("SCL", "SDA"), {"SCL": ("U1.7", "J4.3"), "SDA": ("U1.8", "J4.4")}),
        ("uart", "UART 发送", ("UART_TX",), {"RX": ("U1.5", "J4.1")}),
        ("uart", "UART 接收", ("UART_RX",), {"RX": ("J4.2", "U1.6")}),
        ("adc", "ADC 采样", ("ADC",), {"PIN": ("R1.1", "U1.1")}),
    ):
        data = recipe(key)
        data["config"]["name"] = label
        if key == "i2c":
            data["config"]["params"]["pullup"] = 2200
        data["routes"] = {
            k: dict(
                source=a, destination=b, reference="GND", board_key=board.key, fingerprint=board.fingerprint
            )
            for k, (a, b) in routes.items()
        }
        source = Source("demo." + nets[0], "示例 · " + label, data)
        sources.update(dict.fromkeys(nets, source))
    pwm = Source("demo.pwm", "示例 · PWM 20 kHz", _demo_pwm())
    sources.update(dict.fromkeys(("PWM_A", "PWM_B", "PWM_C", "EN"), pwm))
    return sources


def endpoints(project, data):
    """Suggest one endpoint per route when bringing a lab result to the board."""
    seen = set()
    routes = data.get("routes")
    pins = list(_pins(data))
    if isinstance(routes, dict):
        pins = [r.get("destination") for r in routes.values() if isinstance(r, dict)] + pins
    for ident in pins:
        if not isinstance(ident, str):
            continue
        try:
            pin = project.board.pad(ident)
        except (KeyError, DesignError):
            continue
        if pin.net and pin.layers and pin.net not in seen:
            seen.add(pin.net)
            yield pin


def power_nets(project):
    return {project.board.pad(i).net for i in project.case.pins()}


def _curve(capture, key, detail):
    return Curve(key, capture.x, capture.values[key], capture.units[key], detail)


def _transient(capture):
    if capture.axis != "time" or len(capture.x) < 2:
        raise DesignError("该实验没有时域波形，请选择瞬态实验")


def _read(project, source, capture, spot, cancel):
    from .board_channels import board_channels, local_voltage
    from .line_probe import local_step

    _transient(capture)
    data = source.data
    args = project, data, capture, *spot.position
    curves = []
    if data.get("type") == "tdr" and not isinstance(spot.obj, Pad):
        line = local_step(*args, cancel=cancel)
        if line:
            times, voltage, current, detail = line
            curves.extend(
                (
                    Curve("线路电压", times, voltage, "V", detail),
                    Curve("线路电流", times, current, "A", detail),
                )
            )
    local = local_voltage(*args)
    if local:
        key, y, detail = local
        curves.append(Curve(key, capture.x, y, "V", detail))
    for key, detail in board_channels(*args):
        if key in capture.values and not any(c.name == key for c in curves):
            curves.append(_curve(capture, key, detail))
    reason = "" if curves else "此位置没有关联通道，可手动选择实验通道"
    return Reading(source.title, tuple(curves), reason, capture)


def _supply(project, run, spots, settings, cache, cancel):
    from .power_probe import power_capture

    title = "供电阶跃 · " + project.case.name
    if not run or not run.matches(project, project.index):
        return {s.number: Reading(title, reason="请按 F5 计算当前工况，再查看供电阶跃") for s in spots}
    cap, hints = power_capture(
        project,
        run,
        [s.position for s in spots],
        cancel=cancel,
        cache=cache,
        rise_s=settings.rise_s,
        capacitance_f=settings.capacitance_f,
    )
    result = {}
    for i, spot in enumerate(spots):
        key = f"P{i + 1}"
        hint = hints[i]
        if cap and key in cap.values:
            curves = [Curve("电位", cap.x, cap.values[key], "V", hint)]
            if "I源" in cap.values:
                curves.append(_curve(cap, "I源", "电源正端流入电路板的总电流，含去耦电流"))
            result[spot.number] = Reading(title, tuple(curves), capture=cap)
        else:
            result[spot.number] = Reading(title, reason=hint or "此处没有当前工况的电位数据")
    return result


def test_source(board, net, pins, settings, route=None):
    """An explicitly labelled line test. Do not imply the board supplied a stimulus."""
    if not route:
        if len(pins) != 2:
            raise DesignError("此网络没有唯一的两端路径，请选择测试的收发焊盘")
        refs = [n for n in board.nets if n and (is_return(n) or n == "地") and n != net]
        if len(refs) != 1:
            raise DesignError("请选择线路测试的参考地")
        a, b = sorted(pins, key=lambda p: (not p.ref.upper().startswith("U"), p.name))
        route = dict(source=a.ident, destination=b.ident, reference=refs[0])
    a, b = board.pad(route["source"]), board.pad(route["destination"])
    if a.net != net or b.net != net:
        raise DesignError("测试端子与当前网络不一致")
    data = recipe("tdr")
    data["routes"] = {"LINE": dict(route, board_key=board.key, fingerprint=board.fingerprint)}
    data["config"]["params"].update(
        voltage=settings.voltage,
        edge=settings.edge_s,
        rs=settings.driver_ohm,
        load="resistor" if settings.receiver_ohm is not None else "open",
        rl=settings.receiver_ohm or 100,
    )
    label = f"{settings.voltage:g} V 测试阶跃 · {a.name} → {b.name}"
    data["config"]["name"] = label
    return Source("line." + net, label, data)


class Session:
    """Single-worker cache tied to one board, case, run, experiment list and test settings."""

    def __init__(self):
        self.power = {}
        self.captures = OrderedDict()
        self.pins = None
        self.pad_solver = None

    def _driven(self, project, spots, selected, cancel, cancel_copper):
        """A physically connected user stimulus takes priority over inferred demos."""
        if selected not in ("auto", "pads"):
            return {}
        from .pad_setup import circuits

        setup = circuits(project)
        # Physical nets connected to the same return share a single FEM plane
        # and time basis. An ideal reference never couples unrelated nets.
        jobs = defaultdict(list)
        routes = {}
        conflicts = {}
        inactive_returns = {}
        for circuit in setup.values():
            if not circuit.sources:
                if circuit.physical and circuit.reference:
                    inactive_returns.setdefault(circuit.reference, circuit.net)
                continue
            shared = circuit.physical and circuit.reference
            key = ("return", circuit.reference) if shared else ("signal", circuit.net)
            jobs[key].append(circuit)
            routes[circuit.net] = key
            if shared:
                routes.setdefault(circuit.reference, key)
        # Do not split a net into two unrelated positive and negative
        # conductors with inconsistent voltages in independent SPICE decks.
        for kind, reference in jobs:
            if kind == "return" and reference in setup and setup[reference].sources:
                reason = f"{reference} 同时用作信号和实际回流，请改用独立回流网络或移除该网上的源"
                conflicts[kind, reference] = conflicts[routes[reference]] = reason
        groups = defaultdict(list)
        results = {}
        for spot in spots:
            net = spot.obj.net
            if net in routes and (net not in setup or setup[net].sources):
                groups[routes[net]].append(spot)
            elif net in setup or net in inactive_returns or selected == "pads":
                drive = net if net in setup else inactive_returns.get(net, net)
                results[spot.number] = Reading("焊盘激励", reason=f"请在 {drive} 上添加信号源")
        if groups and self.pad_solver is None:
            from .pad_transient import PadSolver

            self.pad_solver = PadSolver()
        for key, points in groups.items():
            if key in conflicts:
                results.update({s.number: Reading("焊盘激励", reason=conflicts[key]) for s in points})
                continue
            results.update(
                self.pad_solver.solve(project, jobs[key], points, cancel, cancel_copper=cancel_copper)
            )
        return results

    def _capture(self, project, source, cancel):
        if source.capture is not None:
            return source.capture
        if source.key not in self.captures:
            cap = run_lab(source.data, project, cancel)
            check_abort(cancel)
            _transient(cap)
            self.captures[source.key] = cap
            while len(self.captures) > 8:
                self.captures.popitem(last=False)
        self.captures.move_to_end(source.key)
        return self.captures[source.key]

    def solve(
        self,
        project,
        run,
        spots,
        *,
        live=None,
        selected="auto",
        settings=Settings(),
        routes=None,
        cancel=None,
        cancel_copper=None,
    ):
        spots = tuple(spots)
        readings = self._driven(project, spots, selected, cancel, cancel_copper)
        if len(readings) == len(spots):
            return readings
        sources = list(named_sources(project, live))
        demo = demo_sources(project.board)
        choices = {s.key: s for s in [*sources, *demo.values()]}
        power = power_nets(project)
        if self.pins is None:
            self.pins = defaultdict(list)
            for p in project.board.pads:
                if p.net and p.layers and (not p.drill or p.plated):
                    self.pins[p.net].append(p)
        by_net = defaultdict(list)
        if selected == "auto":
            for source in sources:
                # Firmware and imported external models are run explicitly in the lab.
                if source.capture is None and (
                    source.data.get("firmware")
                    or source.data.get("network")
                    or source.data["type"] in FIRMWARE
                    or source.data["type"] == "pair"
                ):
                    continue
                for pin in endpoints(project, source.data):
                    by_net[pin.net].append(source)

        supplies, failed = [], {}
        for spot in spots:
            check_abort(cancel)
            if spot.number in readings:
                continue
            net = spot.obj.net
            auto = selected == "auto"
            try:
                candidates = by_net[net] if auto else [choices[selected]] if selected in choices else []
                unmatched = None
                for source in candidates:
                    if source.key in failed:
                        unmatched = Reading(source.title, reason=failed[source.key])
                        continue
                    try:
                        capture = self._capture(project, source, cancel)
                    except (OSError, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError) as e:
                        check_abort(cancel)
                        failed[source.key] = str(e) or "请检查实验设置"
                        unmatched = Reading(source.title, reason=failed[source.key])
                        continue
                    reading = _read(project, source, capture, spot, cancel)
                    if reading.curves or not auto:
                        readings[spot.number] = reading
                        break
                    unmatched = reading
                if spot.number in readings:
                    continue
                if selected == "power" or auto and net in power:
                    supplies.append(spot)
                    continue
                if unmatched is not None:
                    readings[spot.number] = unmatched
                    continue
                if auto and net in demo:
                    source = demo[net]
                elif selected in ("auto", "line"):
                    source = test_source(
                        project.board, net, self.pins[net], settings, (routes or {}).get(net)
                    )
                else:
                    raise DesignError("请重新选择信号来源")
                capture = self._capture(project, source, cancel)
                readings[spot.number] = _read(project, source, capture, spot, cancel)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError) as e:
                check_abort(cancel)
                readings[spot.number] = Reading("无可用波形", reason=str(e) or "检查信号实验和测点")
        if supplies:
            try:
                readings.update(_supply(project, run, supplies, settings, self.power, cancel))
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError) as e:
                check_abort(cancel)
                readings.update({s.number: Reading("供电阶跃", reason=str(e)) for s in supplies})
        return readings
