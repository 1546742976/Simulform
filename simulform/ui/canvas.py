"""Interactive board viewport. The original model remains in Cartesian coordinates."""

from __future__ import annotations

import math
from collections import defaultdict

import shapely as sh
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import QToolTip, QWidget

from ..board import Pad, Via
from ..results import display_value
from .board_probe import Body, component_at, paint_probe, sample, terminal_voltage
from .field import STOPS, TITLES, field_image
from .wave_markers import paint_markers

LAYER_COLORS = ["#3dc2a1", "#9c83e8", "#56acff", "#e28c57", "#ec6c87", "#80b9c3", "#b1c96a", "#4391cc"]


def path(geom):
    p = QPainterPath()
    for poly in sh.get_parts(geom):
        if poly.geom_type != "Polygon":
            continue
        for ring in [poly.exterior, *poly.interiors]:
            p.addPolygon(QPolygonF([QPointF(float(x), float(y)) for x, y in ring.coords]))
            p.closeSubpath()
    return p


def rect(g):
    a, b, c, d = g.bounds
    return QRectF(a, b, c - a, d - b)


def pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def linestring(points):
    q = QPainterPath()
    if points:
        q.moveTo(*points[0])
        for pt in points[1:]:
            q.lineTo(*pt)
    return q


class Canvas(QWidget):
    picked = Signal(object)
    wavePicked = Signal(object, int, object)
    portRequested = Signal(object, int, str, object)
    info = Signal(str)
    zoomChanged = Signal(int)
    viewChanged = Signal()

    def __init__(self):
        super().__init__()
        self.board = None
        self.scale = 1.0
        self.center = QPointF(0.0, 0.0)
        self.flipped = False
        self.fit_mode = True
        self.tags = True
        self.peak = None
        self.selected = None
        self.highlight = ""
        self.visible = set()
        self.layer = 0
        self.run = None
        self.kind = ""
        self.overlay = None
        self.drag = None
        self.dragged = False
        self.probe_enabled = True
        self.wave_mode = False
        self.wave_markers = []
        self.port_markers = []
        self.port_mode = ""
        self._probe_anchor = None
        self.probe = None
        self.probe_rect = QRectF()
        self.probe_close = QRectF()
        self.setMinimumSize(320, 245)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.CrossCursor)

    def set_board(self, board):
        self.clear_probe(forget=True)
        self.set_wave_markers([])
        self.port_mode = ""
        self.board = board
        self.run = None
        self.kind = ""
        self.overlay = None
        self.highlight = ""
        self.selected = None
        self.flipped = False
        self.layer = 0
        self.visible = {0}
        self.edge = path(board.outline)
        self.cutouts = path(sh.union_all(board.holes))
        self.regions = defaultdict(list)
        self.tracks = defaultdict(list)
        self.silk = defaultdict(list)
        self.pads = []
        self.holes = []
        self.net_names = defaultdict(list)
        self.objects = []
        self.hit_layers = {}
        hit = []
        bounds = defaultdict(list)
        for t in board.traces:
            self.tracks[t.layer].append((t, linestring(t.points)))
            if len(t.points) > 1:
                self.objects.append(t)
                hit.append(sh.LineString(t.points).buffer(t.width / 2, quad_segs=3))
        for r in board.regions:
            self.regions[r.layer].append((r, path(r.geometry)))
            hit.append(r.geometry)
            self.objects.append(r)
        for s in board.silk:
            self.silk[s.layer].append((s.width, linestring(s.points)))
        for obj in [*board.pads, *board.vias]:
            groups = (
                obj.land_groups()
                if isinstance(obj, Pad)
                else [(obj.layers, sh.Point(obj.pos).buffer(obj.diameter / 2, quad_segs=10))]
            )
            for layers, outer in groups:
                if outer.is_empty:
                    continue
                self.pads.append((obj, layers, path(outer)))
                if isinstance(obj, Pad):
                    bounds[obj.ref].append(outer)
                    if obj.lands:
                        self.hit_layers[len(hit)] = layers
                self.objects.append(obj)
                hit.append(outer)
            if obj.drill:
                self.holes.append((obj, path(obj.hole())))
        self.boxes = {ref: rect(sh.union_all(shapes)) for ref, shapes in bounds.items() if ref}
        self.tree = sh.STRtree(hit)
        self.ref_order = sorted(
            board.components, key=lambda c: not c.ref.upper().startswith(("U", "J", "P", "IC"))
        )
        self.dense = len(self.ref_order) > 30
        self.fit()

    def set_run(self, run):
        if self.run is not run:
            self.peak = None
        self.run = run
        self.set_field(self.kind if run else "")

    def set_field(self, kind):
        self.kind = kind if self.run else ""
        self.overlay = field_image(self.board, self.run, self.kind, self.layer) if self.kind else None
        if self.probe is not None:
            self._refresh_probe()
        self.update()

    def set_layer(self, k, solitary=True):
        if k != self.layer:
            self.clear_probe()
        self.layer = k
        if solitary:
            self.visible = {k}
        self.visible.add(k)
        self.set_field(self.kind)

    def flip(self):
        self.flipped = not self.flipped
        self.set_layer(len(self.board.layers) - 1 - self.layer)
        self.viewChanged.emit()

    def _layer_caption(self, k):
        face = "背面" if self.flipped else "正面"
        return f"{face}   ·   L{k + 1}  {self.board.layers[k].name}"

    def _fit_geometry(self):
        w, h = self.board.size
        width, height = self.width(), self.height()
        # The bottom 40 px include the board shadow, scale and field legend.
        # A wide viewport can use the top strip too. Reserve the widest caption
        # so the board stays centred and the scale does not jump between layers.
        fm = self.fontMetrics()
        margin = 43 + max(
            fm.horizontalAdvance(self._layer_caption(k)) for k in range(len(self.board.layers))
        )
        below_caption = min((width - 66) / w, (height - 72) / h)
        beside_caption = min((width - 2 * margin) / w, (height - 52) / h)
        if beside_caption > max(below_caption, 0.001):
            return beside_caption, -14
        return max(0.001, below_caption), -4

    def fit_scale(self):
        return self._fit_geometry()[0]

    def fit(self):
        if not self.board:
            return
        self.center = rect(self.board.outline).center()
        self.scale, offset = self._fit_geometry()
        self.center.setY(self.center.y() + offset / self.scale)
        self.fit_mode = True
        self.peak = None
        self.zoomChanged.emit(100)
        self.update()

    def resizeEvent(self, event):
        if self.fit_mode:
            self.fit()
        elif self.board:
            self.zoomChanged.emit(round(100 * self.scale / self.fit_scale()))
            self.reveal_wave_marker()
        super().resizeEvent(event)

    def reveal_wave_marker(self):
        """Keep a zoomed-in hit visible when the plot takes space from the board."""
        if self.fit_mode or not self.wave_mode:
            return
        for _, xy, layer, _, active in self.wave_markers:
            if active and layer in self.visible:
                tip = QPointF(*xy)
                pixel = self.transform().map(tip)
                if not self.rect().adjusted(12, 12, -12, -35).contains(pixel.toPoint()):
                    self.center = tip
                    self.update()
                break

    def transform(self):
        t = QTransform()
        t.translate(self.width() / 2, self.height() / 2)
        t.scale(-self.scale if self.flipped else self.scale, -self.scale)
        t.translate(-self.center.x(), -self.center.y())
        return t

    def xy(self, screen):
        return self.transform().inverted()[0].map(screen)

    def zoom(self, factor, anchor=None):
        if not self.board:
            return
        if self.drag is not None:
            self.dragged = True
        if anchor is None:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        p = self.xy(anchor)
        base = self.fit_scale()
        self.scale = max(base * 0.2, min(base * 200, self.scale * factor))
        self.center += p - self.xy(anchor)
        self.fit_mode = False
        self.zoomChanged.emit(round(100 * self.scale / base))
        self.update()

    def focus_at(self, pos, layer=None, net="", zoom=3.0):
        self.clear_probe(forget=True)
        if layer is not None:
            self.set_layer(layer)
        self.highlight = net
        self.center = QPointF(*pos)
        if (
            self._can_probe()
            and isinstance(self.selected, Pad)
            and self.selected.pos == pos
            and not self.selected.outer(self.layer).is_empty
        ):
            self._probe_anchor = (QPointF(*pos), self.layer, self.selected)
        self.scale = max(self.scale, self.fit_scale() * zoom)
        self.fit_mode = False
        self.zoomChanged.emit(round(self.scale / self.fit_scale() * 100))
        self.viewChanged.emit()
        self.update()

    def focus_part(self, part):
        pins = tuple(p for p in self.board.pads if p.ref == part.ref and part.side in p.layers)
        self.selected = None
        anchor = self.boxes[part.ref].center() if part.ref in self.boxes else QPointF(*part.pos)
        self.focus_at((anchor.x(), anchor.y()), part.side, zoom=2.0)
        self._probe_anchor = (anchor, part.side, Body(part, pins, "按位号定位"))
        self._refresh_probe()

    def hit(self, point):
        return self._locate(point)[0]

    def _locate(self, point):
        p = sh.Point(point.x(), point.y())
        matches = []
        for i in self.tree.query(p, predicate="dwithin", distance=3 / self.scale):
            obj = self.objects[i]
            layers = self.hit_layers.get(i, obj.layers) if isinstance(obj, (Pad, Via)) else (obj.layer,)
            if not self.visible.intersection(layers):
                continue
            priority = (
                0
                if isinstance(obj, Pad)
                else 1
                if isinstance(obj, Via)
                else 2
                if hasattr(obj, "width")
                else 3
            )
            d = self.tree.geometries[i].distance(p)
            layer = self.layer if self.layer in layers else max(self.visible.intersection(layers))
            matches.append((int(d > 0), int(self.layer not in layers), priority, d, int(i), layer))
        if not matches:
            return None, self.layer, False
        # Terminal picking keeps the active layer's original 3 px tolerance.
        # In inspection mode an exact copper hit wins over a nearby object.
        if self._can_probe():
            outside, _, _, _, index, layer = min(matches)
        else:
            outside, _, _, _, index, layer = min(matches, key=lambda match: (match[1], *match))
        return self.objects[index], layer, not outside

    def _can_probe(self):
        return self.probe_enabled() if callable(self.probe_enabled) else self.probe_enabled

    def set_wave_mode(self, enabled: bool):
        self.wave_mode = enabled
        if not enabled:
            self.wave_markers.clear()
            self.port_markers.clear()
            self.port_mode = ""
        elif self.has_probe and self._probe_anchor[2] and not isinstance(self._probe_anchor[2], Body):
            self.clear_probe()
        self.update()

    def set_wave_markers(self, markers, port_markers=()):
        """Replace all numbered markers. Positions are board coordinates in mm."""
        self.wave_markers = list(markers)
        self.port_markers = list(port_markers)
        self.update()

    def _port_request(self, event, role):
        if not self._can_probe():
            return False
        point = self.xy(event.position())
        pad, layer, exact = self._locate(point)
        if (
            exact
            and isinstance(pad, Pad)
            and (not pad.drill or pad.plated)
            and (not self.kind or layer == self.layer)
            and self.edge.contains(point)
            and not self.cutouts.contains(point)
            and self._wave_target(point, layer, pad)
        ):
            self.clear_probe(forget=True)
            if role != "return":
                self.selected = pad
                self.highlight = pad.net
                self.picked.emit(pad)
            self.portRequested.emit(pad, layer, role, event.globalPosition().toPoint())
            self.update()
            return True
        if role != "menu":
            self.info.emit(
                "请点击回流网络上的焊盘，按 Esc 取消"
                if role == "return"
                else "请点击有网络的焊盘，按 Esc 取消放置"
            )
            return True
        return False

    def _wave_target(self, point, layer, obj):
        # A via or plated through hole can be selected at its centre. An
        # unplated bore, or an ambiguous short between nets, has no signal.
        if not obj.net:
            return False
        p = sh.Point(point.x(), point.y())
        if isinstance(obj, Pad) and obj.drill and not obj.plated and obj.hole().covers(p):
            return False
        for i in self.tree.query(p, predicate="intersects"):
            other = self.objects[i]
            if other.net == obj.net:
                continue
            layers = (
                self.hit_layers.get(i, other.layers) if isinstance(other, (Pad, Via)) else (other.layer,)
            )
            if layer in layers:
                return False
        return True

    @property
    def has_probe(self):
        return self._probe_anchor is not None

    @property
    def probe_visible(self):
        return bool(self.probe and self._can_probe() and self._probe_anchor[1] in self.visible)

    def clear_probe(self, *, forget=False):
        if forget:
            self._probe_anchor = None
        self.probe = None
        self.probe_rect = QRectF()
        self.probe_close = QRectF()
        self.setAccessibleDescription("")
        self.update()

    def _refresh_probe(self):
        point, layer, obj = self._probe_anchor
        self.probe = sample(self.board, self.run, point, layer, obj, self.kind)
        self.setAccessibleDescription(self.probe.text)
        self.update()

    def reopen_probe(self):
        if not self.has_probe or not self._can_probe():
            return False
        point, layer, obj = self._probe_anchor
        if layer not in self.visible or layer != self.layer:
            self.set_layer(layer, False)
            self.viewChanged.emit()
        if not self.rect().contains(self.transform().map(point).toPoint()):
            self.center = QPointF(point)
            self.fit_mode = False
        self.selected = None if isinstance(obj, Body) else obj
        self.highlight = self.selected.net if self.selected else ""
        self._refresh_probe()
        return True

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.probe_visible:
            self.clear_probe()
            event.accept()
            return
        super().keyPressEvent(event)

    def event(self, event):
        if event.type() == QEvent.ToolTip and self.probe_visible and self.probe_rect.contains(event.pos()):
            QToolTip.showText(event.globalPos(), self.probe.text, self)
            return True
        return super().event(event)

    def wheelEvent(self, event):
        self.zoom(1.23 ** (event.angleDelta().y() / 120), event.position())
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clear_probe()
            self.fit()

    def mousePressEvent(self, event):
        if not self.board:
            return
        if (
            event.button() == Qt.LeftButton
            and self.probe_visible
            and self.probe_close.contains(event.position())
        ):
            self.clear_probe()
            self.drag = None
            return
        if event.button() in (Qt.LeftButton, Qt.MiddleButton):
            self.drag = event.position()
            self.drag_button = event.button()
            self.dragged = False
        elif event.button() == Qt.RightButton:
            if self._port_request(event, "menu"):
                return
            self.clear_probe(forget=True)
            self.highlight = ""
            self.selected = None
            self.picked.emit(None)
            self.update()

    def mouseReleaseEvent(self, event):
        if (
            self.drag is not None
            and not self.dragged
            and self.drag_button == event.button() == Qt.LeftButton
            and (event.position() - self.drag).manhattanLength() <= 3
        ):
            request = self.port_mode or {
                Qt.ShiftModifier: "source",
                Qt.ControlModifier: "load",
            }.get(event.modifiers())
            if request and self._port_request(event, request):
                self.drag = None
                self.setCursor(Qt.CrossCursor)
                return
            point = self.xy(event.position())
            obj, layer, exact = self._locate(point)
            self.clear_probe(forget=True)
            wave = False
            if self._can_probe() and self.edge.contains(point) and not self.cutouts.contains(point):
                # The forgiving 3 px hit area is for selection only, never for sampling.
                if exact and (not self.kind or layer == self.layer):
                    self._probe_anchor = (point, layer, obj)
                    wave = self._wave_target(point, layer, obj)
                else:
                    body = component_at(self.board, self.boxes, point, self.layer)
                    if body:
                        obj = None
                    if body or self.kind:
                        self._probe_anchor = (point, self.layer, body)
                if self.has_probe and not (self.wave_mode and wave):
                    self._refresh_probe()
            self.selected = obj
            self.highlight = obj.net if obj else ""
            self.picked.emit(obj)
            if wave:
                self.wavePicked.emit(obj, layer, (point.x(), point.y()))
            self.update()
        self.drag = None
        self.setCursor(Qt.CrossCursor)

    def mouseMoveEvent(self, event):
        if not self.board:
            return
        pt = self.xy(event.position())
        if self.drag is not None and (self.dragged or (event.position() - self.drag).manhattanLength() > 3):
            self.dragged = True
            self.setCursor(Qt.ClosedHandCursor)
            self.center += self.xy(self.drag) - pt
            self.drag = event.position()
            self.fit_mode = False
            self.update()
            return
        x, y = pt.x(), pt.y()
        obj, layer, exact = self._locate(pt)
        text = f"X  {x:.3f}     Y  {y:.3f} mm"
        if obj:
            text += "    " + (obj.name if isinstance(obj, Pad) else obj.ident) + "  " + obj.net
        if self.run:
            q = self.run.probe(x, y, self.layer)
            if q and (not obj or (exact and layer == self.layer and q["net"] == obj.net)):
                text += f"    {display_value(q['volts'], 6)} V    {display_value(q['drop_mv'], 3)} mV"
                if self.kind == "loss":
                    text += f"    {display_value(q['loss_mw_mm2'], 3)} mW/mm²"
                else:
                    text += f"    {display_value(q['density'], 2)} A/mm²"
            elif exact and layer == self.layer and isinstance(obj, Pad):
                val = terminal_voltage(self.board, self.run, obj, self.layer)
                if val is not None:
                    text += f"    {display_value(val, 6)} V"
            temp = self.run.temperature(x, y)
            if temp is not None:
                if self.kind == "rise":
                    text += f"    温升 {display_value(temp - self.run.meta['heat']['ambient_c'], 2)} °C"
                else:
                    text += f"    {display_value(temp, 2)} °C"
        self.info.emit(text)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor("#101d2a"))
            if not self.board:
                return
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.TextAntialiasing)
            t = self.transform()
            # Grid is screen-sized but remains anchored to the board origin.
            center = t.map(QPointF(*self.board.origin))
            step = 10 ** math.floor(math.log10(42 / self.scale))
            if step * self.scale < 12:
                step *= 5
            if step * self.scale < 20:
                step *= 2
            pitch = max(12, step * self.scale)
            x, y = center.x() % pitch, center.y() % pitch
            p.setPen(pen("#304155", 1.7))
            p.drawPoints(
                [
                    QPointF(x + i * pitch, y + j * pitch)
                    for i in range(math.ceil(self.width() / pitch))
                    for j in range(math.ceil(self.height() / pitch))
                ]
            )
            p.save()
            p.setWorldTransform(t)
            self.draw_board(p)
            p.restore()
            p.save()
            self.draw_labels(p, t)
            p.restore()
            if not (self.wave_mode and (self.wave_markers or self.port_markers)):
                self.annotations(p, t)
            legend = self._layer_caption(self.layer)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(LAYER_COLORS[self.layer % len(LAYER_COLORS)]))
            p.drawRoundedRect(QRectF(17, 13, 10, 10), 3, 3)
            p.setPen(QColor("#c5d7e1"))
            p.drawText(35, 23, p.fontMetrics().elidedText(legend, Qt.ElideRight, self.width() - 52))
            width = int(pitch * 2)
            y = self.height() - 19
            if self.width() > 590 or not self.overlay:
                p.setPen(pen("#98b0be", 1.2))
                p.drawLine(17, y, 17 + width, y)
                p.drawLine(17, y - 3, 17, y + 3)
                p.drawLine(17 + width, y - 3, 17 + width, y + 3)
                p.drawText(24 + width, y + 4, f"{2 * step:g} mm")
            if self.overlay:
                self.draw_legend(p)
            elif self.kind:
                p.setPen(QColor("#f4d08b"))
                p.drawText(self.width() - 198, y + 4, "当前层没有此项求解数据")
            elif self.highlight:
                p.drawText(
                    QRectF(145, y - 10, self.width() - 160, 20),
                    Qt.AlignRight | Qt.AlignVCenter,
                    self.highlight,
                )
            if self.wave_mode and (self.wave_markers or self.port_markers):
                caption = QRectF(8, 4, p.fontMetrics().horizontalAdvance(legend) + 35, 26)
                marks = self.port_markers or self.wave_markers
                paint_markers(p, self.rect(), t, self.visible, marks, caption)
            self.probe_rect = self.probe_close = QRectF()
            if self.probe_visible:
                point = t.map(self._probe_anchor[0])
                if self.rect().contains(point.toPoint()):
                    self.probe_rect, self.probe_close = paint_probe(p, self.rect(), point, self.probe)
        finally:
            p.end()

    def annotations(self, p, t):
        """Place readable terminal-to-terminal voltages with a leader at the positive pin."""
        if not self.run or self.kind or not self.tags or not self.fit_mode or self.highlight:
            return
        meta = self.run.meta
        d = meta["scenario"]
        items = [(d["source"], d["source"]["volts"], True)]
        items.extend((q, r["voltage_v"], False) for q, r in zip(d["loads"], meta["loads"]))
        if self.width() < 488 or self.height() < 302:
            return
        bounds = t.mapRect(rect(self.board.outline))
        p.save()
        f = p.font()
        f.setPixelSize(12)
        f.setBold(True)
        p.setFont(f)
        fm = p.fontMetrics()
        avoid = []
        for q, val, supply in items[:10]:
            pads = [self.board.pad(pid) for pid in q["positive"]]
            anchor = next((a for a in pads if self.layer == self.board.terminal_layer(a)), None)
            if anchor is None:
                continue
            pt = t.map(QPointF(*anchor.pos))
            if not self.rect().contains(pt.toPoint()):
                continue
            left = pt.x() < bounds.center().x()
            name = (anchor.ref or anchor.name) if supply else anchor.ref or q["name"]
            if sum(self.board.pad(j["positive"][0]).ref == anchor.ref for j, *_ in items) > 1:
                name = anchor.name
            name = fm.elidedText(name, Qt.ElideRight, 64)
            reading = f"{display_value(val, 3)} V" if abs(val) < 100 else f"{val:.4g} V"
            w = fm.horizontalAdvance(name) + fm.horizontalAdvance(reading) + 32
            h = 28
            xpos = bounds.left() - w - 15 if left else bounds.right() + 15
            xpos = max(13, min(self.width() - 13 - w, xpos))
            if (left and xpos + w > pt.x() - 18) or (not left and xpos < pt.x() + 18):
                # Reserve space for the connector and silk underneath it.
                if self.width() < 610 or self.height() < 352:
                    continue
                y0 = pt.y() - min(104, max(54, self.scale * 6.4))
                if y0 < 46:
                    y0 = pt.y() + self.scale * 9 + 24
            else:
                y0 = pt.y() - 31
            for offset in [0, -38, 38, -76, 76, -114, 114]:
                box = QRectF(xpos, y0 + offset - h / 2, w, h)
                if (
                    box.top() < 36
                    or box.bottom() > self.height() - 38
                    or any(box.intersects(b) for b in avoid)
                ):
                    continue
                break
            else:
                continue
            avoid.append(box.adjusted(-3, -3, 3, 3))
            color = "#62eac8" if supply else "#93c5fc"
            p.setPen(pen(color, 1.3))
            p.setBrush(Qt.NoBrush)
            dot = QPointF(max(box.left() + 8, min(box.right() - 8, pt.x())), box.center().y())
            line = QPainterPath(pt)
            if box.left() < pt.x() < box.right():
                line.lineTo(pt.x(), box.center().y())
            else:
                line.lineTo(pt.x() + (-12 if left else 12), pt.y())
            line.lineTo(dot)
            p.drawPath(line)
            p.setBrush(QColor("#152b3c"))
            p.drawEllipse(pt, 4.5, 4.5)
            p.setBrush(QColor(color))
            p.setPen(Qt.NoPen)
            p.drawEllipse(pt, 2, 2)
            p.setPen(pen("#436275", 1))
            p.setBrush(QColor("#112536"))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor(color))
            p.drawText(box.adjusted(10, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, name)
            p.setPen(QColor("#f5fafa"))
            p.drawText(box.adjusted(8, 0, -10, 0), Qt.AlignVCenter | Qt.AlignRight, reading)
        p.restore()

    def draw_board(self, p):
        alpha = bool(self.overlay)
        hot = self.kind in ("temp", "rise") and alpha
        focus = self.highlight
        p.save()
        p.translate(0, -5 / self.scale)
        p.setPen(pen("#07131e", 3 / self.scale))
        p.setBrush(QColor("#07131e"))
        p.drawPath(self.edge)
        p.restore()
        surface = QLinearGradient(
            rect(self.board.outline).topLeft(), rect(self.board.outline).bottomRight()
        )
        surface.setColorAt(0, QColor("#0c3e36"))
        surface.setColorAt(0.65, QColor("#154f44"))
        surface.setColorAt(1, QColor("#10423c"))
        p.setBrush(QColor("#16303a") if alpha else surface)
        p.setPen(pen("#5c9184", 1.6 / self.scale))
        p.drawPath(self.edge)
        p.save()
        p.setClipPath(self.edge)
        for k in sorted(self.visible, key=lambda k: k == self.layer):
            color = QColor(LAYER_COLORS[k % len(LAYER_COLORS)])
            fade = 1 if k == self.layer else 0.52
            for r, shape in self.regions[k]:
                selected = focus and r.net == focus
                p.setOpacity((0.18 if alpha else 0.25 if not selected else 0.8) * fade)
                p.fillPath(shape, QColor("#a7f9bb") if selected else color)
            for trace, line in self.tracks[k]:
                selected = focus and trace.net == focus
                p.setOpacity((0.24 if alpha else 0.29 if focus and not selected else 0.9) * fade)
                p.setPen(pen("#aaffb6" if selected else color, max(trace.width, 0.75 / self.scale)))
                p.drawPath(line)
        p.setOpacity(1.0)
        if alpha:
            p.setRenderHint(QPainter.SmoothPixmapTransform, hot)
            p.drawImage(rect(self.board.outline), self.overlay[0])
        p.setPen(Qt.NoPen)
        gold = QLinearGradient(0, 0, 1, 1)
        gold.setCoordinateMode(gold.CoordinateMode.ObjectBoundingMode)
        for stop, tint in [(0, "#d5a05e"), (0.37, "#f9cf85"), (0.68, "#ffdf9c"), (1, "#e2ad65")]:
            gold.setColorAt(stop, QColor(tint))
        for obj, layers, shape in self.pads:
            if not self.visible.intersection(layers):
                continue
            isvia = isinstance(obj, Via)
            selected = focus and obj.net == focus
            if alpha and not selected:
                p.setOpacity(0.38 if hot else 0.62 if not isvia else 0.22)
            else:
                p.setOpacity(0.26 if focus and not selected else 1.0)
            p.setBrush(QColor("#fff7ae") if selected else QColor("#accabd") if isvia else gold)
            p.drawPath(shape)
        p.setOpacity(1.0)
        p.setBrush(QColor("#0b1a25"))
        for obj, hole in self.holes:
            if self.visible.intersection(obj.layers):
                p.drawPath(hole)
        if not alpha:
            p.setBrush(Qt.NoBrush)
            for sw, curve in self.silk[self.layer]:
                p.setPen(pen("#b9dcd1", max(sw, 0.68 / self.scale)))
                p.drawPath(curve)
        if self.selected and hasattr(self.selected, "pos"):
            p.setBrush(Qt.NoBrush)
            p.setPen(pen("#fff9c6", 2 / self.scale))
            obj = self.selected
            size = max(obj.width, obj.height) if isinstance(obj, Pad) else obj.diameter
            if isinstance(obj, Pad) and obj.lands:
                land = obj.outer(self.layer)
                if not land.is_empty:
                    x0, y0, x1, y1 = land.bounds
                    size = max(x1 - x0, y1 - y0)
            radius = 0.55 * size + 5 / self.scale
            p.drawEllipse(QPointF(*obj.pos), radius, radius)
        p.restore()
        p.fillPath(self.cutouts, QColor("#0e1a27"))
        if self.run and self.kind == "density":
            self.arrows(p)

    def arrows(self, p):
        import numpy as np

        f = self.run.fields
        take = (f["layers"] == self.layer) & (f["density"] > self.run.meta["max_density"] * 0.02)
        indices = np.flatnonzero(take)
        if not len(indices):
            return
        xy = f["xy"][indices].mean(axis=1)
        _, idx = np.unique(np.floor(xy * self.scale / 37), axis=0, return_index=True)
        p.setPen(pen("#f5fffb", 1.2 / self.scale))
        for j in idx[:1200]:
            i = indices[j]
            x, y = xy[j]
            u, v = f["jxy"][i] / f["density"][i] * 6 / self.scale
            p.drawLine(QPointF(x - u, y - v), QPointF(x + u, y + v))
            for sign in (-1, 1):
                p.drawLine(
                    QPointF(x + u, y + v),
                    QPointF(x + u * 0.35 + sign * v * 0.45, y + v * 0.35 - sign * u * 0.45),
                )

    def draw_labels(self, p, t):
        font = p.font()
        font.setPixelSize(max(10, min(14, int(self.scale * 1.2))))
        font.setWeight(font.Weight.Medium)
        p.setFont(font)
        drawn = []
        if self.board.key == "demo" and self.layer == 0 and not self.kind:
            a = t.map(QPointF(9.5, 38.2))
            p.setPen(QColor("#dfefe3"))
            title = p.font()
            title.setBold(True)
            title.setPixelSize(max(12, min(34, int(self.scale * 1.6))))
            p.setFont(title)
            s = "SF-01    /    POWER DISTRIBUTION" if self.scale > 5.8 else "SF-01"
            if self.scale >= 5:
                s += "    /    ThomasYx"
            p.drawText(a, s)
            p.setFont(font)
        p.setPen(QColor("#d3ebe3" if not self.kind else "#f8fcff"))
        for c in self.ref_order:
            if self.kind or c.side != self.layer or c.ref not in self.boxes:
                continue
            box = t.mapRect(self.boxes[c.ref])
            threshold = 24 if self.dense else 11
            if max(box.width(), box.height()) < threshold or not box.intersects(QRectF(self.rect())):
                continue
            w = p.fontMetrics().horizontalAdvance(c.ref) + 6
            target = QRectF(box.center().x() - w / 2, box.top() - max(18, min(31, 2.6 * self.scale)), w, 17)
            if any(target.intersects(a) for a in drawn):
                continue
            if self.dense:
                world = t.inverted()[0].mapRect(target.adjusted(-1, -1, 1, 1))
                hits = self.tree.query(sh.box(world.left(), world.top(), world.right(), world.bottom()))
                if any(isinstance(self.objects[i], (Pad, Via)) for i in hits):
                    continue
                if not self.rect().contains(target.toRect()):
                    continue
                p.fillRect(target, QColor(18, 50, 52, 202))
            p.drawText(target, Qt.AlignCenter, c.ref)
            drawn.append(target)
        if self.run and self.kind in ("temp", "rise") and self.run.meta["heat"]:
            x, y, temp = self.run.meta["heat"]["peak"]
            if self.peak:
                x, y = self.peak
                temp = self.run.temperature(x, y)
            if temp is None:
                return
            if self.kind == "rise":
                temp -= self.run.meta["heat"]["ambient_c"]
            pt = t.map(QPointF(x, y))
            p.setBrush(Qt.NoBrush)
            p.setPen(pen("#ffffff", 1.4))
            p.drawEllipse(pt, 6, 6)
            p.drawLine(pt + QPointF(4, -4), pt + QPointF(23, -23))
            label = f"{display_value(temp, 2)} °C"
            width = max(78, p.fontMetrics().horizontalAdvance(label) + 10)
            box = QRectF(pt.x() + 21, pt.y() - 43, width, 22)
            p.fillRect(box, QColor("#122d42"))
            p.drawText(box, Qt.AlignCenter, label)

    def draw_legend(self, p):
        _, lo, hi, clipped = self.overlay
        f = p.font()
        f.setPixelSize(12)
        p.setFont(f)
        fm = p.fontMetrics()
        first = f"{lo or 0.0:.4g}"
        last = ("≥" if clipped else "") + f"{hi or 0.0:.4g}"
        title = "  ".join(TITLES[self.kind])
        w = min(174, max(62, self.width() * 0.28 - 30))
        width = (
            w + fm.horizontalAdvance(title) + fm.horizontalAdvance(first) + fm.horizontalAdvance(last) + 48
        )
        if width > self.width() - 14:
            w -= width - self.width() + 14
            width = self.width() - 14
        start = self.width() - width - 7
        bottom = self.height() - 5
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 30, 44, 228))
        p.drawRoundedRect(QRectF(start, bottom - 28, width, 28), 6, 6)
        x = start + 10
        p.setPen(QColor("#c2d6e5"))
        p.drawText(QPointF(x, bottom - 10), title)
        x += fm.horizontalAdvance(title) + 16
        p.setPen(QColor("#f4fbff"))
        p.drawText(QPointF(x, bottom - 10), first)
        x += fm.horizontalAdvance(first) + 6
        gradient = QLinearGradient(x, 0, x + w, 0)
        for i, color in enumerate(STOPS):
            gradient.setColorAt(i / (len(STOPS) - 1), QColor(color if lo != hi else STOPS[0]))
        p.fillRect(QRectF(x, bottom - 18, w, 8), gradient)
        p.drawText(QPointF(x + w + 6, bottom - 10), last)
