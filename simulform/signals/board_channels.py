"""Relate an actual board hit to a recorded signal channel, never by net name alone."""

from __future__ import annotations

import math
import re

import numpy as np
from shapely import LineString, Point

from ..board import Pad, Trace, Via
from ..scenario import resolve
from .bridge import validate_mapping
from .capture import Capture
from .circuit import Experiment, lines
from .lab import MODELS, PORTS
from .route import connected_path
from .si import NETWORK_MODELS as EYE_MODELS

_PI = {"adc", "uart", "spi", "i2c"}
_PROBE = re.compile(r"([iv])\(\s*([^,\s()]+)\s*(?:,\s*([^\s(),]+)\s*)?\)", re.IGNORECASE)
_EPS = 1e-7  # mm, larger than the centreline projection rounding in connected_path


def _hit(board, obj, layer, xy):
    """A hole centre may select a plated pad or via. Removed lands are never hits."""
    if not 0 <= layer < len(board.layers) or not obj.net or not all(map(math.isfinite, xy)):
        return False
    point = Point(xy)
    if isinstance(obj, Pad):
        return (
            board.by_id.get(obj.ident) is obj
            and (not obj.drill or obj.plated)
            and obj.outer(layer).covers(point)
        )
    if isinstance(obj, Via):
        return (
            layer in obj.layers
            and math.dist(obj.pos, xy) <= obj.diameter / 2 + _EPS
            and any(v is obj for v in board.vias)
        )
    return (
        isinstance(obj, Trace)
        and layer == obj.layer
        and any(t is obj for t in board.traces)
        and LineString(obj.points).distance(point) <= obj.width / 2 + _EPS
    )


def _same_route(board, signature, path, spec):
    a, b = (board.pad(spec[side]) for side in ("source", "destination"))
    return not (
        path["fingerprint"] != board.fingerprint
        or path["board_key"] != board.key
        or spec.get("fingerprint", board.fingerprint) != board.fingerprint
        or spec.get("board_key", board.key) != board.key
        or path["condition_signature"] != signature
        or path["er_override"] != spec.get("er")
        or path["field_requested"] != bool(spec.get("field"))
        or (path["source_id"], path["destination_id"]) != (a.ident, b.ident)
        or (path["source"], path["destination"]) != (a.name, b.name)
        or path["net"] != a.net
        or a.net != b.net
        or path["reference"] != spec.get("reference", "GND")
        or not path["sections"]
    )


def _trace_fraction(trace, span, xy):
    # Project on the *whole* board trace before checking the used span.
    # A click just beyond an interior destination is not on this path.
    full = LineString(trace.points)
    projected = full.interpolate(full.project(Point(xy)))
    if span.distance(projected) <= _EPS and span.length > 0:
        return float(span.project(projected, normalized=True))
    return None


def _position(path, obj, layer, xy):
    pieces = path["sections"]
    if isinstance(obj, Pad):
        if obj.ident == path["source_id"]:
            return 0, 0.0
        if obj.ident == path["destination_id"]:
            return len(pieces) - 1, 1.0
        if not obj.drill:
            return None
    for i, piece in enumerate(pieces):
        if piece["ident"] != obj.ident:
            continue
        if piece["kind"] == "via" and isinstance(obj, (Via, Pad)):
            if layer + 1 == piece["layer"]:
                return i, 0.0
            if layer + 1 == piece["to_layer"]:
                return i, 1.0
        if (
            piece["kind"] == "trace"
            and isinstance(obj, Trace)
            and layer + 1 == piece["layer"]
            and piece["width_mm"] == obj.width
        ):
            fraction = _trace_fraction(obj, LineString(piece["centerline_mm"]), xy)
            if fraction is not None:
                return i, fraction
    return None


def _hits(project, data, capture, obj, layer, xy):
    """Validate the entire experiment once, including the other line of a pair."""
    try:
        model = data["type"]
        info = capture.info
        routes = info.get("routes")
        specs = data.get("routes", {})
        board = project.board
        if (
            not routes
            or model != info.get("model")
            or not routes.keys() <= PORTS.get(model, {}).keys()
            or routes.keys() != specs.keys()
            or not _hit(board, obj, layer, xy)
            or MODELS[model].values(data.get("config", {}).get("params")) != info["parameters"]
        ):
            return []
        signature = project.signature(project.index)
        hits = []
        for key, path in routes.items():
            if not _same_route(board, signature, path, specs[key]):
                return []
            if obj.net == path["net"]:
                position = _position(path, obj, layer, xy)
                if position is not None:
                    hits.append((key, path, position))
        return hits
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        # A saved recipe or an old capture may lack reliable geometry or identity.
        return []


def route_position(project, data, capture, obj, layer, xy, key="LINE") -> tuple[int, float] | None:
    """Return the zero-based section and source-directed fraction, or no correspondence."""
    hits = _hits(project, data, capture, obj, layer, xy)
    return next((pos for k, _, pos in hits if k == key), None)


def _unique_route(project, data, capture, obj, layer, xy):
    # Do not guess between independent drivers mapped onto a shared point.
    hits = _hits(project, data, capture, obj, layer, xy)
    return hits[0] if len(hits) == 1 else None


def local_voltage(project, data, capture, obj, layer, xy) -> tuple[str, np.ndarray, str] | None:
    """Estimate volts on capture.x within one extracted lumped pi branch.

    R and L share a single current in that model. Allocate each recorded drop
    independently, using the length fraction only *within* a uniform section.
    A via contributes resistance but no inductance in the extraction model.
    """
    if (
        not isinstance(data, dict)
        or data.get("type") not in _PI
        or not isinstance(capture, Capture)
        or capture.axis != "time"
        or not isinstance(obj, (Trace, Via, Pad))
    ):
        return None
    hit = _unique_route(project, data, capture, obj, layer, xy)
    if hit is None:
        return None
    key, path, (index, frac) = hit
    if isinstance(obj, Pad) and obj.ident in (path["source_id"], path["destination_id"]):
        return None
    names = f"V({key}_PCB)", f"V({key}_SERIES)", f"V({key})"
    if any(capture.units.get(name) != "V" for name in names):
        return None
    start, middle, end = (capture.values[name] for name in names)
    parts = path["sections"]

    def share(attr):
        previous = sum(piece.get(attr, 0) for piece in parts[:index])
        return (previous + frac * parts[index].get(attr, 0)) / path[attr]

    if not path.get("r_ohm") or not path.get("l_h"):
        return None
    r, l = share("r_ohm"), share("l_h")
    estimate = start + r * (middle - start) + l * (end - middle)
    note = (
        f"{path['source']} → {path['destination']} · 集中 π 型估算，"
        f"按累计电阻 {r:.1%}、电感 {l:.1%} 分配压降，未计行波传播"
    )
    return f"{path['net']} · 局部电压估算", estimate, note


def _route_channels(model, key, path, position):
    """Only endpoints of a distributed line are directly observed."""
    index, fraction = position
    source = index == 0 and fraction <= 1e-8
    dest = index == len(path["sections"]) - 1 and fraction >= 1 - 1e-8
    end = path["source"] if source else path["destination"]
    side = "发送端" if source else "接收端"
    if model in _PI:
        if source:
            yield f"V({key}_PCB)", f"{end} · π 型线路输入电压"
        elif dest:
            yield f"V({key})", f"{end} · π 型线路接收电压"
        yield f"I(Rpcb_{key})", f"{path['source']} → {path['destination']} · π 型串联支路电流"
        if source:
            if model == "i2c":
                yield f"I(R{key})", f"{end} · 上拉电阻支路电流"
            else:
                yield "I(Rd)" if model == "adc" else f"I(R{key})", f"{end} · 驱动电阻支路电流"
    elif key in ("RC", "AB", "BA"):
        pair = key != "RC"
        if source:
            yield f"V({key[0]}_OUT)" if pair else "V(OUT)", f"{end} · 驱动器逻辑输出"
        elif dest:
            yield f"V(C_{key})" if pair else "V(C)", f"{end} · 集中 RC 电容节点"
            yield f"V({key[1]}_IN)" if pair else "V(IN)", f"{end} · 逻辑输入判定电平"
        yield f"I(R_{key})" if pair else "I(R)", f"{key} · 集中 RC 串联支路电流"
    elif not source and not dest:
        return
    elif model == "rfline":
        port = 1 if source else 2
        yield f"S{port}{port}", f"{end} · 端口 {port} 反射系数"
        yield f"S{port}{3 - port}", f"{end} · 到端口 {port} 的传输系数"
    elif model == "skew":
        yield f"V({key}_TX)" if source else f"V({key})", f"{end} · {key} 线{side}电压"
        if dest:
            yield "V(DIFF)", "接收端差模电压 P−N"
            yield "V(CM)", "接收端共模电压变化量"
            yield f"I({key})", f"{end} · {key} 线负载电流"
    elif model == "xtalk":
        if key == "P":
            yield "V(TX)" if source else "V(RX)", f"{end} · 激励线{side}电压"
        else:
            label = "近端" if source else "远端"
            yield "V(NEXT)" if source else "V(FEXT)", f"{end} · 受扰线{label}串扰"
            yield "I(NEAR)" if source else "I(FAR)", f"{end} · 受扰线{label}终端电流"
    elif model == "tdr" or model in EYE_MODELS:
        # TDR, single-ended and differential eye diagrams use port quantities.
        pair = key in ("P", "N")
        label = f"{end} · {side}" + ("差模 P−N " if pair else "")
        if dest:
            yield "V(LINE)", label + "线路电压（加噪前）"
        yield "V(TX)" if source else "V(RX)", label + "电压"
        if pair and dest:
            yield "V(CM)", "接收端共模电压"
        yield "I(TX)" if source else "I(RX)", label + "端口电流"
        if model == "tdr" and source:
            yield "V(BACK)", f"{end} · 返回源端的反射电压分量"


def _node(name):
    return "0" if name.lower() == "gnd" else name.lower()


def _ideal_wire(project, mapped, obj, layer, xy):
    """Exactly two pads explicitly joined as one node, on a verified physical path."""
    candidates = [(node, pads) for node, pads in mapped.items() if pads[0].net == obj.net]
    if len(candidates) != 1 or len(candidates[0][1]) != 2:
        return None
    node, (source, dest) = candidates[0]
    materials = resolve(project.board, project.case.settings, {obj.net})
    segments, _ = connected_path(project.board, source, dest, materials)
    for seg in segments:
        if seg.ident != obj.ident:
            continue
        if isinstance(obj, Via) and seg.curve is None and layer in (seg.layer, seg.next_layer):
            return node
        if (
            isinstance(obj, Trace)
            and seg.curve is not None
            and seg.layer == layer
            and _trace_fraction(obj, seg.curve, xy) is not None
        ):
            return node
    return None


def _circuit_channels(project, data, capture, obj, layer, xy):
    if not _hit(project.board, obj, layer, xy):
        return
    exp = Experiment.from_data(data["config"])
    if (
        not exp.mapping
        or exp.data() != capture.info.get("experiment")
        or validate_mapping(exp, project) != capture.info.get("board")
    ):
        return
    mapped = {node: [project.board.pad(pin) for pin in pins] for node, pins in exp.mapping.items()}
    if isinstance(obj, Pad):
        nodes = {_node(node) for node, pads in mapped.items() if obj in pads}
        if len(nodes) != 1:
            return
        point = nodes.pop()
        location = obj.name
    else:
        node = _ideal_wire(project, mapped, obj, layer, xy)
        if node is None:
            return
        point = _node(node)
        source, dest = mapped[node]
        location = f"{source.name} → {dest.name} · 网表等电位"
    # The circuit compiler defines branch current from pin one to pin two.
    parts = {}
    for _, text in lines(exp.circuit):
        parts_line = text.split()
        if len(parts_line) >= 3 and not text.startswith("."):
            parts[parts_line[0].lower()] = parts_line[1:3]
    refs = {pad.ref.lower() for pads in mapped.values() for pad in pads}
    for probe in exp.probes:
        match = _PROBE.fullmatch(probe.strip())
        if not match:
            continue
        kind, first, second = match.groups()
        if kind.lower() == "v":
            if second and point in (_node(first), _node(second)):
                yield probe, f"{location} · 节点差分 {first}−{second}"
            elif point == _node(first):
                yield probe, f"{location} · 映射节点 {first} 对参考地"
        elif isinstance(obj, Pad) and first.lower() in parts:
            if first.lower() in refs and first.lower() != obj.ref.lower():
                continue
            a, b = parts[first.lower()]
            if point in (_node(a), _node(b)):
                yield probe, f"{obj.name} · {first} 支路 {a} → {b}"


def board_channels(project, data, capture, obj, layer, xy) -> list[tuple[str, str]]:
    """Return real capture channel names and explanations. No physical match gives [].

    Neither a region nor a separate pad on the same net identifies a circuit node.
    Local voltage estimates are returned separately by local_voltage.
    """
    if not isinstance(capture, Capture) or not isinstance(data, dict):
        return []
    try:
        if data.get("type") == "circuit":
            probes = _circuit_channels(project, data, capture, obj, layer, xy)
        else:
            hit = _unique_route(project, data, capture, obj, layer, xy)
            if hit is None:
                return []
            probes = _route_channels(data["type"], *hit)
        records = {name: note for name, note in probes if name in capture.values}
        if not records:
            return []
        names = capture.channels()
        results = []
        for key in sorted(records, key=lambda k: capture.units[k] == "A"):
            for suffix in (" 幅值", " 相位") if capture.axis == "frequency" else ("",):
                if key + suffix in names:
                    results.append((key + suffix, records[key]))
        return results
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return []
