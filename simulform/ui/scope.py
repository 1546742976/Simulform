"""Zoomable native oscilloscope and frequency plot with two draggable cursors."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy

from ..signals.report import PALETTE, engineering, limits, thin
from .probecard import ProbeSurface


def divisions(lo, hi, target):
    """Keep 1, 2, 2.5 or 5 units per division regardless of zoom."""
    if not hi > lo:
        return np.array([lo])
    rough = (hi - lo) / target
    base = 10.0 ** math.floor(math.log10(rough))
    step = min((base * n for n in (1, 2, 2.5, 5, 10)), key=lambda s: abs(math.log(s / rough)))
    first = math.ceil(lo / step - 1e-9)
    last = math.floor(hi / step + 1e-9)
    return np.arange(first, last + 1, dtype=float) * step


class Scope(ProbeSurface):
    cursorMoved = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(310, 215)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("示波器，左键移动游标 A，右键移动游标 B，滚轮缩放，双击复位")
        self.setToolTip("左键移动 A，右键移动 B，滚轮缩放，中键平移，双击复位，Esc 隐藏读数")
        self.setCursor(Qt.CrossCursor)
        self.capture = None
        self.drag = None
        self.curves = {}
        self.selected = []
        self.cursors = [0.0, 1.0]
        self.active = 0
        self.x = np.zeros(1)
        self.start = 0.0
        self.stop = 1.0
        self.stale = False
        self.pending = "运行分析后在这里查看波形"
        self.comparison = {}
        self.markers = []
        self.probe_line = None
        self.probe_y = 0.5
        self.separate = False
        self.channel_times = {}
        self.channel_colors = {}
        self.setMouseTracking(True)

    def set_capture(self, capture):
        self.capture = capture
        self.active = 0
        self.drag = None
        self.probe_line = None
        self.stale = False
        self.comparison = {}
        self.curves = capture.channels() if capture else {}
        self.channel_times = getattr(capture, "channel_times", {})
        self.channel_colors = getattr(capture, "channel_colors", {})
        self.selected = list(self.curves)[:8]
        if capture:
            self.selected = [k for k in capture.info.get("visible", self.selected) if k in self.curves]
            self.x = np.log10(capture.x) if capture.axis == "frequency" else capture.x
        else:
            self.x = np.zeros(1)
        self.fit()

    def fit(self):
        self.clear_probe()
        self.start = float(self.x[0])
        self.stop = float(self.x[-1]) if len(self.x) > 1 else self.start + 1
        span = self.stop - self.start
        focus = self.capture.info.get("focus") if self.capture else None
        self.cursors = list(focus) if focus else [self.start + span * 0.20, self.start + span * 0.7]
        self.cursorMoved.emit()
        self.update()

    def set_selected(self, keys):
        self.selected = [k for k in keys if k in self.curves]
        if not self.selected or (self.probe_line and self.probe_line[0] not in self.selected):
            self.clear_probe()
            self.probe_line = None
        self.update()
        self.cursorMoved.emit()

    def position(self, x):
        return float(10**x if self.capture and self.capture.axis == "frequency" else x)

    def readings(self):
        if not self.capture:
            return []
        out = []
        for k in self.selected:
            v, unit = self.curves[k]
            a, b = self.values_at(self.cursors, v, unit, k)
            out.append([k, engineering(a, unit, 6), engineering(b, unit, 6), engineering(b - a, unit, 6)])
        return out

    def values_at(self, positions, values, unit, channel=None):
        # ADC codes remain latched until the next sample. Never interpolate a fractional code.
        x = self.channel_times.get(channel, self.x)
        if unit == "code":
            result = values[np.maximum(0, np.searchsorted(x, positions, side="right") - 1)]
            return np.where((positions >= x[0]) & (positions <= x[-1]), result, np.nan)
        return np.interp(positions, x, values, left=np.nan, right=np.nan)

    def _band(self, x):
        return slice(
            max(0, np.searchsorted(x, self.start) - 1),
            min(len(x), np.searchsorted(x, self.stop) + 1),
        )

    def reopen_probe(self):
        if not self.capture or self.stale or not self.selected:
            return False
        if len(self.x) > 1 and not self.start <= self.cursors[self.active] <= self.stop:
            center = self.cursors[self.active]
            radius = (self.stop - self.start) / 2
            self.window(center - radius, center + radius)
        self.probe_visible = True
        self.update()
        return True

    def cursor_summary(self):
        if self.capture and self.capture.axis == "frequency" and len(self.x) == 1:
            return "单频点  " + engineering(self.capture.x[0], "Hz") + "    同单位的条形按绝对值缩放"
        if not self.capture or self.capture.axis == "point":
            return "同单位的条形按最大绝对值缩放，中心为零" if self.capture else ""
        a, b = map(self.position, self.cursors)
        u = self.capture.x_unit
        text = (
            "A  "
            + engineering(a, u)
            + "      B  "
            + engineering(b, u)
            + "      Δ  "
            + engineering(b - a, u)
        )
        if u == "s" and abs(b - a) > 1e-18:
            text += "      1 / Δt  " + engineering(1 / abs(b - a), "Hz")
        return text

    def area(self):
        return QRectF(80, 22, max(130, self.width() - 118), max(75, self.height() - 65))

    def sx(self, value):
        area = self.area()
        return area.left() + (value - self.start) * area.width() / (self.stop - self.start)

    def to_x(self, pixel):
        a = self.area()
        return self.start + (pixel - a.left()) / a.width() * (self.stop - self.start)

    def window(self, start, stop):
        if len(self.x) < 2:
            return
        span = max((self.x[-1] - self.x[0]) / 100000, min(stop - start, self.x[-1] - self.x[0]))
        self.start = max(self.x[0], min(start, self.x[-1] - span))
        self.stop = self.start + span
        if self.probe_visible and not self.start <= self.cursors[self.active] <= self.stop:
            self.clear_probe()
        self.update()

    def zoom(self, factor, px=None):
        x = self.to_x(px) if px is not None else 0.5 * (self.start + self.stop)
        self.window(x + (self.start - x) / factor, x + (self.stop - x) / factor)

    def wheelEvent(self, e):
        self.zoom(1.32 ** (e.angleDelta().y() / 120), e.position().x())
        e.accept()

    def mouseDoubleClickEvent(self, e):
        self.drag = None
        self.fit()

    def mousePressEvent(self, e):
        if not self.capture or self.stale or not self.selected:
            return
        self.setFocus(Qt.MouseFocusReason)
        if len(self.x) == 1:
            self.probe_line = None
            self.probe_y = e.position().y() / self.height()
            self.reopen_probe()
            return
        if e.button() == Qt.MiddleButton:
            self.drag = 2
            self.anchor = self.to_x(e.position().x())
            self.setCursor(Qt.ClosedHandCursor)
            return
        self.drag = 1 if e.button() == Qt.RightButton else 0
        closest = min(range(2), key=lambda i: abs(self.sx(self.cursors[i]) - e.position().x()))
        if e.button() == Qt.LeftButton and abs(self.sx(self.cursors[closest]) - e.position().x()) < 8:
            self.drag = closest
        self.active = self.drag
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e):
        if self.drag is None:
            return
        x = self.to_x(e.position().x())
        if self.drag == 2:
            self.window(self.start + self.anchor - x, self.stop + self.anchor - x)
        else:
            self.cursors[self.drag] = max(self.start, min(x, self.stop))
            self.probe_line = None
            self.probe_y = e.position().y() / self.height()
            self.probe_visible = True
            self.update()
            self.cursorMoved.emit()

    def mouseReleaseEvent(self, e):
        self.drag = None
        self.setCursor(Qt.CrossCursor)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Left, Qt.Key_Right) and len(self.x) > 1:
            step = (self.stop - self.start) / self.area().width()
            if e.modifiers() & Qt.ShiftModifier:
                step *= 10
            self.cursors[self.active] = np.clip(
                self.cursors[self.active] + (step if e.key() == Qt.Key_Right else -step),
                self.start,
                self.stop,
            )
            self.cursorMoved.emit()
            self.reopen_probe()
        elif e.key() == Qt.Key_Home:
            self.fit()
        elif e.key() in (Qt.Key_A, Qt.Key_B):
            self.active = int(e.key() == Qt.Key_B)
            self.reopen_probe()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor("#101e2c"))
            p.setRenderHint(QPainter.Antialiasing)
            font = p.font()
            font.setPixelSize(12)
            p.setFont(font)
            if not self.capture or not self.selected:
                p.setPen(QColor("#b4c9d8"))
                p.drawText(
                    self.rect(),
                    Qt.AlignCenter,
                    self.pending if not self.capture else "请在上方选择要显示的通道",
                )
                return
            if len(self.x) == 1:
                self.point(p)
            else:
                self.render_curves(p)
            if self.stale:
                p.fillRect(self.rect(), QColor(6, 19, 31, 157))
                p.setPen(QColor("#fff0c1"))
                p.drawText(self.rect(), Qt.AlignCenter, "参数已改变，重新运行以更新波形")
        finally:
            p.end()

    def point(self, p):
        rect = self.rect().adjusted(24, 12, -24, -12)
        if len(self.selected) > max(1, rect.height() // 20):
            p.setPen(QColor("#c0d9e3"))
            p.drawText(rect, Qt.AlignCenter, "通道较多，请减少显示的通道或在测量值中查看")
            return
        height = min(113, rect.height() // max(1, len(self.selected)))
        top = rect.top() + (rect.height() - height * len(self.selected)) * 0.25
        chosen = min(len(self.selected) - 1, max(0, int((self.probe_y * self.height() - top) / height)))
        pos = QPointF(rect.center().x(), top + (chosen + 0.5) * height)
        pads = self.capture.info.get("board", {}).get("mapping", {})
        for i, name in enumerate(self.selected):
            y = top + i * height
            data, unit = self.curves[name]
            value = data[0]
            color = QColor(PALETTE[list(self.curves).index(name) % len(PALETTE)])
            line = QRectF(rect.left(), y, rect.width(), height - 2)
            if i:
                p.setPen(QPen(QColor("#314353"), 1))
                p.drawLine(line.topLeft(), line.topRight())
            f = p.font()
            f.setPixelSize(max(10, min(16, height // 3)))
            p.setFont(f)
            short = name
            if name.startswith("V(") and name[2:-1] in pads:
                short += "    /    " + pads[name[2:-1]]["net"]
            text = engineering(value, unit, 7)
            row = line.adjusted(0, 0, 0, -22 if height >= 56 else 0)
            title = p.fontMetrics().elidedText(short, Qt.ElideRight, max(50, int(row.width() - 160)))
            p.setPen(color)
            p.drawText(row, Qt.AlignVCenter | Qt.AlignLeft, title)
            f.setPixelSize(max(11, min(24, height // 3)))
            p.setFont(f)
            p.setPen(QColor("#f1fbff"))
            p.drawText(row, Qt.AlignVCenter | Qt.AlignRight, text)
            if height >= 56:
                limit = max(abs(self.curves[k][0][0]) for k in self.selected if self.curves[k][1] == unit)
                length = (value / limit if limit else 0.0) * line.width() * 0.5
                mid = line.center().x()
                y_bar = line.center().y() + min(height * 0.26, 18)
                if i == chosen:
                    pos = QPointF(mid + length, y_bar)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#273c50"))
                p.drawRoundedRect(QRectF(line.left(), y_bar, line.width(), 7), 3, 3)
                p.setBrush(color)
                p.drawRoundedRect(QRectF(min(mid, mid + length), y_bar, abs(length), 7), 3, 3)
                p.setPen(QPen(QColor("#b0c5d2"), 1.5))
                p.drawLine(QPointF(mid, y_bar - 4), QPointF(mid, y_bar + 11))
        if self.probe_visible:
            name = self.selected[chosen]
            self.probe_line = name, False
            values, unit = self.curves[name]
            axis = (
                "直流工作点"
                if self.capture.axis == "point"
                else engineering(self.capture.x[0], self.capture.x_unit, 8)
            )
            self.draw_probe(
                p,
                QRectF(self.rect()),
                pos,
                axis + "   ·   采样点",
                name,
                engineering(values[0], unit, 8),
                PALETTE[list(self.curves).index(name) % len(PALETTE)],
            )

    def plot_groups(self):
        groups = defaultdict(list)
        for k in self.selected:
            groups[k if self.separate else self.curves[k][1]].append(k)
        return groups

    def render_curves(self, p):
        box = self.area()
        cap = self.capture
        cur = self.cursors[self.active]
        pointing = self.probe_visible and self.start <= cur <= self.stop
        nearest = None
        groups = self.plot_groups()
        dy = (box.height() + 22) / len(groups)
        # Board probes can be from different experiments with different time grids.
        # Draw the original samples, never extrapolate or stretch the shorter signal.
        bands = {k: self._band(self.channel_times.get(k, self.x)) for k in self.selected}
        if cap.axis == "frequency":
            powers = np.arange(math.ceil(self.start), math.floor(self.stop) + 1)
            ticks = (
                powers[:: max(1, math.ceil(len(powers) / max(2, int(box.width() / 100))))]
                if len(powers) > 1
                else np.linspace(self.start, self.stop, 4)
            )
        else:
            ticks = divisions(self.start, self.stop, max(2, min(12, round(box.width() / 98))))
        if self.stop - self.start > 0:
            for i, t in enumerate(ticks):
                px = self.sx(t)
                text = engineering(self.position(t), cap.x_unit, 5)
                p.setPen(QColor("#acc2d2"))
                p.drawText(QRectF(px - 45, box.bottom() + 9, 90, 22), Qt.AlignCenter, text)
        for n, (group, names) in enumerate(groups.items()):
            unit = self.curves[names[0]][1]
            region = QRectF(box.left(), box.top() + n * dy, box.width(), dy - 22)
            is_return = not self.separate and group == "return"
            if self.separate or is_return or (self.channel_times and names[0].startswith("Δ")):
                p.setPen(QColor(self.channel_colors[names[0]]))
                caption = names[0] if names[0].startswith("Δ") else names[0].split()[0]
                if is_return:
                    caption = "回流"
                p.drawText(QRectF(4, region.top() - 19, 70, 18), Qt.AlignLeft, caption)
            all_values = [self.curves[k][0][bands[k]] for k in names if bands[k].stop - bands[k].start >= 2]
            for k in names:
                if k in self.comparison:
                    vals = self.comparison[k][bands[k]]
                    good = vals[np.isfinite(vals)]
                    if len(good):
                        all_values.append(good)
            if not all_values:
                p.setPen(QColor("#b0c5d2"))
                p.drawText(region, Qt.AlignCenter, "当前范围无采样")
                continue
            lo, hi = limits(all_values)
            span = hi - lo
            grid = QPen(QColor("#293d50"), 1)
            for t in ticks:
                p.setPen(grid)
                p.drawLine(QPointF(self.sx(t), region.top()), QPointF(self.sx(t), region.bottom()))
            count = max(2, min(8, round(region.height() / 40)))
            for level in divisions(lo, hi, count):
                py = region.top() + (hi - level) / span * region.height()
                p.setPen(grid)
                p.drawLine(QPointF(box.left(), py), QPointF(box.right(), py))
                p.setPen(QColor("#b0c5d2"))
                text = engineering(level, unit, 6)
                p.drawText(QRectF(0, py - 10, box.left() - 10, 20), Qt.AlignRight | Qt.AlignVCenter, text)
            p.save()
            p.setClipRect(region)
            if lo < 0 < hi:
                py = region.top() + hi / span * region.height()
                p.setPen(QPen(QColor("#486074"), 1.1))
                p.drawLine(QPointF(box.left(), py), QPointF(box.right(), py))
            for channel, thresholds in cap.info.get("thresholds", {}).items():
                if channel not in names:
                    continue
                for threshold in thresholds:
                    if lo < threshold < hi:
                        py = region.top() + (hi - threshold) / span * region.height()
                        p.setPen(QPen(QColor("#857952"), 1, Qt.DashLine))
                        p.drawLine(QPointF(box.left(), py), QPointF(box.right(), py))
            for name in names:
                color = (
                    self.channel_colors.get(name) or PALETTE[list(self.curves).index(name) % len(PALETTE)]
                )
                sel = bands[name]
                x = self.channel_times.get(name, self.x)[sel]
                if len(x) < 2:
                    continue
                for alt in [False, True]:
                    if alt and name not in self.comparison:
                        continue
                    samples = self.comparison[name] if alt else self.curves[name][0]
                    y = samples[sel]
                    if pointing:
                        value = self.values_at(cur, samples, unit, name)
                        if math.isfinite(value):
                            py = region.top() + (hi - value) / span * region.height()
                            distance = abs(self.probe_y * self.height() - py)
                            if self.probe_line == (name, alt):
                                distance = -1
                            if nearest is None or distance < nearest[0]:
                                nearest = (distance, name, alt, value, unit, color, py)
                    if alt:
                        valid = np.flatnonzero(np.isfinite(y))
                        if len(valid) < 2:
                            continue
                        indices = valid[thin(x[valid], y[valid], int(region.width()))]
                    else:
                        indices = thin(x, y, int(region.width()))
                    yp = region.top() + (hi - y[indices]) / span * region.height()
                    tint = QColor(color)
                    if alt:
                        tint.setAlpha(158)
                    p.setPen(
                        QPen(
                            tint,
                            1.35 if alt else 1.85,
                            Qt.DashLine if alt else Qt.SolidLine,
                            Qt.RoundCap,
                            Qt.RoundJoin,
                        )
                    )
                    xp = box.left() + (x[indices] - self.start) / (self.stop - self.start) * box.width()
                    if unit == "code":
                        xp, yp = np.repeat(xp, 2)[1:], np.repeat(yp, 2)[:-1]
                    p.drawPolyline(QPolygonF([QPointF(px, py) for px, py in zip(xp, yp, strict=True)]))
            key = cap.info.get("marker_channel")
            if key in names and cap.events:
                events = [
                    r
                    for r in cap.events
                    if r.get("time_s") is not None
                    and self.start <= r["time_s"] <= self.stop
                    and (not r.get("action") or r.get("pin") == "C")
                ]
                events = events[:: max(1, math.ceil(len(events) / max(2, int(region.width() / 9))))]
                ts = np.array([r["time_s"] for r in events])
                samples = np.interp(ts, self.x, self.curves[key][0])
                for t, v, record in zip(ts, samples, events, strict=True):
                    center = QPointF(self.sx(t), region.top() + (hi - v) / span * region.height())
                    p.setBrush(QColor("#101e2c"))
                    p.setPen(
                        QPen(
                            QColor(
                                "#ff816a" if record.get("logic", record.get("value")) == "?" else "#e4f3f9"
                            ),
                            1.6,
                        )
                    )
                    p.drawEllipse(center, 3, 3)
            p.restore()
        for i, cur in enumerate(self.cursors):
            if not self.start <= cur <= self.stop:
                continue
            px = self.sx(cur)
            col = QColor(["#efece2", "#ffd089"][i])
            p.setPen(QPen(col, 1, Qt.DashLine))
            p.drawLine(QPointF(px, box.top() - 3), QPointF(px, box.bottom()))
            tag = QRectF(px - 9, 2, 18, 17)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(tag, 3, 3)
            p.setPen(QColor("#101e2c"))
            p.drawText(tag, Qt.AlignCenter, "AB"[i])
        if nearest:
            _, name, alt, value, unit, color, py = nearest
            self.probe_line = name, alt
            cur = self.cursors[self.active]
            times = self.channel_times.get(name, self.x)
            i = np.searchsorted(times, cur)
            exact = i < len(times) and times[i] == cur
            axis = cap.x[i] if exact and not self.channel_times else self.position(cur)
            kind = "采样点" if exact else "保持值" if unit == "code" else "插值"
            if alt:
                kind = "对比虚线"
            heading = f"{'AB'[self.active]}    {engineering(axis, cap.x_unit, 8)}   ·   {kind}"
            self.draw_probe(
                p,
                QRectF(self.rect()).adjusted(0, 17, 0, -18),
                QPointF(self.sx(cur), py),
                heading,
                name,
                engineering(value, unit, 8),
                color,
            )
