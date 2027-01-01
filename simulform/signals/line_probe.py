"""Passive local observations of an existing PCB TDR experiment."""

from __future__ import annotations

import math

import numpy as np

from .board_channels import route_position
from .capture import Capture
from .report import engineering as eng
from .schema import check_abort
from .si_channel import from_route
from .si_step import conductors, evaluate_ramps, propagate, timeline


def _location(path, index, fraction, lines, boundaries):
    """Map an original section to the merged line, its fraction and a series V/I correction."""
    section = path["sections"][index]
    # Run the same uniform-section merge on a prefix. Inserting an artificial
    # boundary at the click would create two new lumped resistors and an echo.
    prefix = from_route({"sections": path["sections"][: index + 1]})
    i = sum(bool(p.delay) for p in prefix) - 1
    if section["kind"] == "trace":
        distance = prefix[-1].length - (1 - fraction) * section["length_mm"] * 1e-3
        return i, min(1.0, max(0.0, distance / lines[i].length)), 0.0
    # Via barrels are zero-delay series elements. The face voltage is the
    # preceding line's end voltage minus the half-line R and traversed barrels.
    traversed = prefix[-1].resistance - (1 - fraction) * section["r_ohm"]
    if i < 0:
        return 0, 0.0, boundaries[0] - traversed
    return i, 1.0, -(lines[i].resistance / 2 + traversed)


def local_step(
    project, data, capture, obj, layer, xy, *, cancel=None
) -> tuple[np.ndarray, np.ndarray, np.ndarray, str] | None:
    """Return time, volts and source-to-load amperes at a verified LINE hit."""
    if not isinstance(data, dict) or data.get("type") != "tdr":
        return None
    if not isinstance(capture, Capture) or capture.axis != "time":
        return None
    check_abort(cancel)
    position = route_position(project, data, capture, obj, layer, xy, key="LINE")
    if position is None:
        return None
    path = capture.info["routes"]["LINE"]
    sections = path["sections"]
    label = f"{path['source']} → {path['destination']}"
    index, fraction = position
    if position in ((0, 0.0), (len(sections) - 1, 1.0)):
        end = "TX" if position == (0, 0.0) else "RX"
        v, a = f"V({end})", f"I({end})"
        if capture.units.get(v) != "V" or capture.units.get(a) != "A":
            return None
        return capture.x, capture.values[v], capture.values[a], f"{label} · TDR 原始 {end} 端通道"

    m = capture.info.get("measurements", {})
    if not {"edge_s", "source_ohm", "load_ohm"} <= m.keys() or not capture.info.get("focus"):
        return None
    if any(s.get("kind") not in ("trace", "via") for s in sections):
        return None
    pieces = from_route(path)
    lines, boundaries = conductors(pieces)
    target, portion, correction = _location(path, index, fraction, lines, boundaries)
    line = lines[target]
    rise = m["edge_s"]
    start = capture.info["focus"][0] - rise / 2
    stop = float(capture.x[-1])
    horizon = stop - start
    load = math.inf if m["load_ohm"] is None else m["load_ohm"]
    arrivals = []

    def observe(t, i, direction, amplitude):
        if i != target:
            return
        when = t + (portion if direction > 0 else 1 - portion) * line.delay
        if when <= horizon:
            arrivals.append((when, amplitude, direction * amplitude / line.z))

    propagate(pieces, m["source_ohm"], load, horizon, cancel, observe=observe)
    check_abort(cancel)
    if not arrivals:
        return None
    # Opposite directions travel different distances to the probe. Their
    # crossing order need not match the launch order at the two boundaries.
    events = np.asarray(sorted(arrivals), dtype=float)
    knots = start + events[:, 0]
    t = timeline([capture.x, knots, knots + rise], stop)
    volts, amps = capture.info["parameters"]["voltage"] * evaluate_ramps(events, t, start, rise)
    distance = sum(p.length for p in lines[:target]) + portion * line.length
    delay = sum(p.delay for p in lines[:target]) + portion * line.delay
    detail = (
        f"{label} · TDR 分段行波估算，沿走线 {distance * 1000:.5g} mm，"
        f"单程延时 {eng(delay, 's')}，电流以源端到负载为正"
    )
    if sections[index]["kind"] == "via":
        detail += "，过孔仅计串联电阻"
    return t, volts + correction * amps, amps, detail
