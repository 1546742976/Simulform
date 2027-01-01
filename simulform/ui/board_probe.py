"""A pinned board reading. Electrical fields belong to one layer and one net."""

from __future__ import annotations

import math
from dataclasses import dataclass

import shapely as sh
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen

from ..board import Component, Pad, Region, Trace, Via
from ..results import display_value
from .field import TITLES


@dataclass(frozen=True)
class Probe:
    title: str
    net: str
    location: str
    geometry: str
    values: tuple[tuple[str, str], ...]
    note: str
    pins: str = ""
    source: str = ""

    @property
    def text(self):
        pairs = self.pins.split("  ·  ")
        pins = "\n".join("  ·  ".join(pairs[i : i + 3]) for i in range(0, len(pairs), 3))
        rows = [self.title, self.net, self.source, self.location, self.geometry, pins]
        rows.extend(f"{label}  {value}" for label, value in self.values)
        return "\n".join(filter(None, [*rows, self.note]))


@dataclass(frozen=True)
class Body:
    part: Component
    pins: tuple[Pad, ...]
    source: str


def component_at(board, boxes, point, layer):
    """Fallback for clear space between pins. This does not model the package outline."""
    clicked = sh.Point(point.x(), point.y())
    candidates = []
    for part in board.components:
        box = boxes.get(part.ref)
        if part.side != layer or not part.ref or box is None:
            continue
        # Only a tightly fitting closed silk contour may extend beyond the pads.
        margin = min(2.0, min(box.width(), box.height()) / 2)
        limit = box.adjusted(-margin, -margin, margin, margin)
        if not limit.contains(point):
            continue
        pins = tuple(p for p in board.pads if p.ref == part.ref and layer in p.layers)
        if not pins:
            continue
        lands = [pin.outer(layer) for pin in pins]
        hull = sh.GeometryCollection(lands).convex_hull
        # Don't bridge distant, sparse pads in an otherwise empty area.
        reach = max(min(box.width(), box.height()) / 2, max(max(p.width, p.height) for p in pins))
        if hull.covers(clicked) and any(g.distance(clicked) <= reach for g in lands):
            candidates.append(Body(part, pins, "按焊盘范围定位"))
            continue
        for trace in board.silk:
            path = trace.points
            if trace.layer != layer or len(path) != 5 or path[0] != path[-1]:
                continue
            if not all(limit.contains(QPointF(*xy)) for xy in path):
                continue
            contour = sh.Polygon(path)
            if (
                contour.is_valid
                and contour.covers(clicked)
                and all(contour.covers(sh.Point(pin.pos)) for pin in pins)
            ):
                candidates.append(Body(part, pins, "按丝印定位"))
                break
    return candidates[0] if len(candidates) == 1 else None


def describe(board, obj, layer):
    if isinstance(obj, Body):
        part = obj.part
        info = [part.value, part.footprint, f"{len(obj.pins)} 个焊盘"]
        return "元件  " + part.ref, "  ·  ".join(filter(None, info))
    if isinstance(obj, Pad):
        if obj.lands or obj.polygon is not None:
            a, b, c, d = obj.outer(layer).bounds
            size = f"外框 {c - a:.4g} × {d - b:.4g} mm"
        else:
            size = f"{obj.width:g} × {obj.height:g} mm"
        if obj.drill:
            size += f"   孔径 {obj.drill:g} mm"
        part = next((c for c in board.components if obj.ref and c.ref == obj.ref), None)
        details = [size, part.value, part.footprint] if part else [size]
        return "焊盘  " + obj.name, "  ·  ".join(s for s in details if s)
    if isinstance(obj, Via):
        return (
            "过孔  " + obj.ident,
            f"L{obj.start + 1}–L{obj.end + 1}   外径 {obj.diameter:g} mm   孔径 {obj.drill:g} mm",
        )
    if isinstance(obj, Trace):
        length = math.fsum(math.dist(a, b) for a, b in zip(obj.points, obj.points[1:]))
        return "走线  " + obj.ident, f"线宽 {obj.width:g} mm   长度 {length:.5g} mm"
    if isinstance(obj, Region):
        return "铺铜  " + obj.ident, f"图元面积 {obj.geometry.area:.6g} mm²"
    return "场图测点", ""


def terminal_voltage(board, run, obj, layer):
    if not isinstance(obj, Pad) or board.terminal_layer(obj) != layer:
        return None
    v = run.meta.get("terminal_v", {}).get(obj.ident)
    if v is not None:
        return v
    for pin in run.meta.get("probes", ()):
        if pin["id"] == obj.ident and pin["net"] == obj.net and pin["layer"] == layer + 1:
            return pin["volts"]
    return None


def terminal_values(board, run, target, add):
    """Group current is never inferred from the local planar current density."""
    case = run.meta.get("scenario", {})

    def connected(item):
        pins = [board.pad(pin) for side in ("positive", "negative") for pin in item.get(side, ())]
        if isinstance(target, Body):
            return pins and all(p.ref == target.part.ref for p in pins)
        return any(p.ident == target.ident for p in pins)

    if connected(case.get("source", {})):
        add("电源总电流", run.meta.get("source_a"), "A")
    loads = [
        result for item, result in zip(case.get("loads", ()), run.meta.get("loads", ())) if connected(item)
    ]
    if len(loads) == 1:
        add("支路电流", loads[0]["amps"], "A")
        add("负载电压", loads[0]["voltage_v"], "V", 5)
        add("回路压降", loads[0]["drop_v"], "mV", factor=1000)
    else:
        for load in loads:
            add(load["name"] + " 电流", load["amps"], "A")
    if isinstance(target, Body):
        for link in case.get("links", ()):
            a, b = board.pad(link["a"]), board.pad(link["b"])
            if a.ref != target.part.ref or b.ref != a.ref:
                continue
            midpoint = ((a.pos[0] + b.pos[0]) / 2, (a.pos[1] + b.pos[1]) / 2)
            for q in run.meta.get("branches", ()):
                if (
                    q["kind"] == "link"
                    and q["id"] == link["name"]
                    and q["net"] == a.net
                    and (q["x_mm"], q["y_mm"]) == midpoint
                ):
                    segment = f"{a.number}→{b.number}"
                    add(segment + " 电流", q["current_a"], "A")
                    add(segment + " 压降", q["drop_v"], "mV", factor=1000)
                    add(segment + " 损耗", q["loss_w"], "mW", factor=1000)


def sample(board, run, point, layer, obj, kind):
    x, y = point.x(), point.y()
    location = f"L{layer + 1} {board.layers[layer].name}    X {x:.3f}   Y {y:.3f} mm"
    title, geometry = describe(board, obj, layer)
    body = isinstance(obj, Body)
    net = obj.net if obj and not body else ""
    pins = "  ·  ".join(f"{pin.name}  {pin.net or '未标网络'}" for pin in obj.pins) if body else ""
    source = obj.source if body else ""
    if not run:
        return Probe(title, net, location, geometry, (), "尚无工况结果，按 F5 计算", pins, source)
    values = []

    def add(key, value, unit, places=3, factor=1):
        if value is not None and math.isfinite(value):
            shown = display_value(value * factor, places)
            if len(shown) > 9:
                shown = f"{value * factor:.4g}"
            values.append((key, f"{shown} {unit}"))

    hit = None if body else run.probe(x, y, layer)
    if hit and (obj is None or hit["net"] == net):
        net = hit["net"]
        add("电位", hit["volts"], "V", 6)
        add("压降", hit["drop_mv"], "mV")
        add("电流密度", hit["density"], "A/mm²")
        add("损耗密度", hit["loss_mw_mm2"], "mW/mm²", 4)
    else:
        add("端子电位", terminal_voltage(board, run, obj, layer), "V", 6)
    if body or (isinstance(obj, Pad) and board.terminal_layer(obj) == layer):
        terminal_values(board, run, obj, add)
    if isinstance(obj, (Pad, Via)) and obj.drill:
        branch_type = "via" if isinstance(obj, Via) else "pth"
        for q in run.meta.get("branches", ()):
            if (
                q["kind"] == branch_type
                and q["id"] == obj.ident
                and q["net"] == net
                and (q["x_mm"], q["y_mm"]) == tuple(obj.pos)
                and layer + 1 in (q["start"], q["end"])
            ):
                segment = f"L{q['start']}→{q['end']}"
                add(segment + " 电流", q["current_a"], "mA", factor=1000)
                add(segment + " 压降", q["drop_v"], "mV", 5, 1000)
                add(segment + " 孔壁", q["density_a_mm2"], "A/mm²")
                add(segment + " 铜损", q["loss_w"], "mW", 5, 1000)
    electrical = bool(values)
    if body or isinstance(obj, Pad):
        ref = obj.part.ref if body else obj.ref
        sources = [q["watts"] for q in run.meta.get("scenario", {}).get("heat", ()) if q["ref"] == ref]
        if sources:
            add("元件热源", math.fsum(sources), "W")
    temp = run.temperature(x, y)
    if temp is not None:
        add("板面温度", temp, "°C", 2)
        add("温升", temp - run.meta["heat"]["ambient_c"], "°C", 2)
    note = ""
    if kind in ("temp", "rise") and temp is None:
        note = "此处无温度数据"
    elif body:
        if not electrical:
            note = "暂无元件支路电流"
    elif not electrical and (obj is not None or not values or kind not in ("temp", "rise")):
        note = "此处无本层电气数据"
    if kind:
        key = TITLES[kind][0]
        values.sort(key=lambda item: item[0] != key)
        if not note and not any(name == key for name, _ in values):
            note = f"此处无本层铜面{key}数据"
    return Probe(title, net, location, geometry, tuple(values), note, pins, source)


def paint_probe(p, bounds, pt, probe):
    """Fit the callout next to the anchor. Keep the pointer and close target in view."""
    p.save()
    font = p.font()
    font.setPixelSize(12)
    p.setFont(font)
    fm = p.fontMetrics()
    line = max(fm.height(), 17)
    width = min(bounds.width() - 12, 346)
    rows = [s for s in (probe.location, probe.geometry, probe.pins) if s]
    step = line + 3
    columns = 2
    side = max(pt.x(), bounds.width() - pt.x()) - 24
    vertical = max(pt.y(), bounds.height() - pt.y()) - 24
    # On a short, narrow canvas use one column beside the marker. The full
    # reading stays available via the tooltip and accessible description.
    if (
        width > side
        and vertical < 39 + (len(rows) + bool(probe.note)) * line + (len(probe.values) + 1) // 2 * step
    ):
        width = min(width, int(side))
        columns = 1 if width < 308 else 2
    limit = bounds.height() - 12 if width <= side else int(vertical)
    n = (len(probe.values) + columns - 1) // columns
    fixed = 39 + (len(rows) + bool(probe.note)) * line
    while fixed + n * step > limit and len(rows) > 1:
        rows.pop()
        fixed -= line
    shown = min(n, max(0, (limit - fixed) // step))
    height = fixed + shown * step
    # Prefer a horizontal leader. On a narrow canvas, use the space above or below.
    left = pt.x() - width - 18
    right = pt.x() + 18
    x = right if pt.x() < bounds.center().x() else left
    y = pt.y() - height / 2
    if x < 6 or x + width > bounds.width() - 6:
        y = pt.y() + 18 if pt.y() < bounds.center().y() else pt.y() - height - 18
    x = max(6, min(bounds.width() - width - 6, x))
    y = max(6, min(bounds.height() - height - 6, y))
    box = QRectF(round(x), round(y), width, height)
    x, y = box.x(), box.y()
    close = QRectF(box.right() - 29, y + 2, 26, 26)
    accent = QColor("#66e5c6")
    edge = QPointF(max(x + 6, min(box.right() - 6, pt.x())), max(y + 6, min(box.bottom() - 6, pt.y())))
    p.setPen(QPen(accent, 1.4))
    p.drawLine(pt, edge)
    p.setBrush(QColor("#0c2332"))
    p.drawEllipse(pt, 5, 5)
    p.setPen(Qt.NoPen)
    p.setBrush(accent)
    p.drawEllipse(pt, 2, 2)
    p.setBrush(QColor(0, 0, 0, 53))
    p.drawRoundedRect(box.translated(1, 3), 9, 9)
    p.setBrush(QColor("#142939"))
    p.setPen(QPen(QColor("#476379"), 1))
    p.drawRoundedRect(box, 8, 8)
    p.setClipRect(box.adjusted(1, 1, -1, -1))
    text = QColor("#f3fafc")
    quiet = QColor("#b3cad9")
    font.setBold(True)
    p.setFont(font)
    net = p.fontMetrics().elidedText(
        probe.net or probe.source, Qt.ElideMiddle, int(width * (0.22 if width < 200 else 0.37))
    )
    net_width = p.fontMetrics().horizontalAdvance(net)
    p.setPen(text)
    p.drawText(
        QPointF(x + 12, y + 20),
        p.fontMetrics().elidedText(probe.title, Qt.ElideMiddle, width - 58 - net_width),
    )
    p.setPen(accent)
    p.drawText(QPointF(close.left() - net_width - 5, y + 20), net)
    p.setPen(QPen(quiet, 1.6))
    c = close.center()
    p.drawLine(c + QPointF(-4, -4), c + QPointF(4, 4))
    p.drawLine(c + QPointF(-4, 4), c + QPointF(4, -4))
    font.setBold(False)
    p.setFont(font)
    cursor = y + 28
    for s in rows:
        p.setPen(quiet)
        p.drawText(QPointF(x + 12, cursor + fm.ascent()), fm.elidedText(s, Qt.ElideMiddle, width - 24))
        cursor += line
    p.setPen(QPen(QColor("#345266"), 1))
    p.drawLine(QPointF(x + 12, cursor + 3), QPointF(box.right() - 12, cursor + 3))
    cursor += 7
    cell = (width - 24 - 12 * (columns - 1)) / columns
    for i, (name, value) in enumerate(probe.values[: shown * columns]):
        top = cursor + i // columns * step
        left = x + 12 + (i % columns) * (cell + 12)
        w = fm.horizontalAdvance(value)
        p.setPen(quiet)
        p.drawText(
            QPointF(left, top + fm.ascent()), fm.elidedText(name, Qt.ElideRight, max(0, int(cell - w - 4)))
        )
        p.setPen(accent if not i else text)
        p.drawText(QPointF(left + cell - w, top + fm.ascent()), value)
    if probe.note:
        p.setPen(QColor("#ffd291"))
        p.drawText(QPointF(x + 12, box.bottom() - 7), fm.elidedText(probe.note, Qt.ElideRight, width - 24))
    p.restore()
    return box, close
