"""Live source and load controls for one PCB pad."""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import replace
from decimal import Decimal
from functools import partial

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QWidget,
)

from ..board import DesignError
from ..signals.pad_stimulus import DRIVE_KINDS, LOAD_KINDS, MAX_POINTS, SHAPES, Drive, Load
from ..signals.report import engineering
from ..signals.waves import NUMBER, fmt, notation, quantity
from .labinputs import scroll_pane
from .style import btn, colors, divider, glyph, label, layout, pane, row, state
from .workspace import ElidedLabel


def _display(value, unit):
    """Use the shortest exact editable number. E.g. 1e6 Hz becomes 1 MHz."""
    if unit in ("%", "°"):
        return fmt(value) + " " + unit
    match = NUMBER.fullmatch(notation(value))
    return f"{match[1]} {match[2].replace('meg', 'M').replace('u', 'µ')}{unit}"


class _Choice(QComboBox):
    def __init__(self):
        super().__init__()
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event):
        # Scrolling to reach another row must never change the type of source.
        event.ignore()


class _ReturnPin(_Choice):
    """An editable filter that commits only existing electrical contacts."""

    def __init__(self):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(68)
        self.lineEdit().setPlaceholderText("输入引脚名")
        self.completer().setFilterMode(Qt.MatchContains)
        self.completer().setCaseSensitivity(Qt.CaseInsensitive)
        self.completer().setCompletionMode(QCompleter.PopupCompletion)
        self.lineEdit().editingFinished.connect(self._finish)

    def _finish(self):
        # Never leave an unknown name displayed next to results for the old pin.
        text = self.currentText().strip()
        index = self.findText(text, Qt.MatchFixedString)
        if index >= 0:
            self.setCurrentIndex(index)
        self.setEditText(self.itemText(self.currentIndex()))


class _Value(QLineEdit):
    stepRequested = Signal(int)

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignRight)
        self.setMaxLength(80)
        self.setMinimumWidth(48)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._delta = 0
        self.baseline = None
        self.selectionChanged.connect(self._selection)

    def _selection(self):
        if self.hasSelectedText():
            self.baseline = None

    def begin_edit(self, current):
        # setText (including a step button) is an independent edit. For typing,
        # remember the value before the first character of the replacement.
        if not self.isModified():
            self.baseline = None
        elif self.baseline is None:
            self.baseline = current

    def set_unit(self, unit):
        self.unit = unit
        self.setPlaceholderText(unit)
        self.setToolTip(
            f"默认单位 {unit}。可输入带单位的数值。\n聚焦后用滚轮或 ↑ ↓ 调整，按住 Shift 微调。"
        )

    def value(self):
        return quantity(self.text(), self.unit)

    def select_number(self):
        self.setSelection(0, len(self.text().partition(" ")[0]))

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.stepRequested.emit(1 if event.key() == Qt.Key_Up else -1)
            event.accept()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event):
        if not self.hasFocus() or not event.angleDelta().y():
            event.ignore()
            return
        self._delta += event.angleDelta().y()
        steps = int(self._delta / 120)
        self._delta -= 120 * steps
        if steps:
            self.stepRequested.emit(steps)
        event.accept()


class _Preview(QWidget):
    """Preview the source or load, and edit the raw vertices of a custom cycle."""

    pointsEdited = Signal(object)

    def __init__(self):
        super().__init__()
        self.setFixedHeight(90)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.values = None
        self.item = None
        self.custom = False
        self.locked = False
        self._drag = None
        self._hover = None
        self._notice = ""

    def reset_pointer(self):
        self._drag = self._hover = None
        self._notice = ""
        self.unsetCursor()
        self.update()

    def lock_draft(self, invalid):
        if invalid != self.locked:
            self.locked = invalid
            self.reset_pointer()

    def present(self, item):
        samples = None
        if isinstance(item, Drive):
            duration = 2 / item.frequency_hz
            t = item.preview_times(duration)
            samples = t / duration, item.samples(t)
        custom = isinstance(item, Drive) and item.shape == "custom"
        if custom != self.custom:
            self.custom = custom
            self.setFixedHeight(126 if custom else 90)
            self.setMouseTracking(custom)
            self.reset_pointer()
        self.item = item
        self.values = samples
        if custom:
            self.setAccessibleName("自定义波形编辑，" + item.summary())
            self.setToolTip(
                "拖动圆点调整相对幅值和周期位置，首尾点只能上下移动。\n双击空处加点，右键单击中间点删除。也可直接编辑下方关键点。"
            )
        else:
            self.setAccessibleName(("信号源预览，" if self.values else "负载接法，") + item.summary())
            self.setToolTip(item.summary())
        self.update()

    def paintEvent(self, event):
        if self.item is None:
            return
        c = colors()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(c["edge"]), 1))
            p.setBrush(QColor(c["tint"]))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
            p.setBrush(Qt.NoBrush)
            font = p.font()
            font.setPixelSize(11)
            p.setFont(font)
            if self.custom:
                self._draw_points(p, c)
            elif self.values:
                self._wave(p, c)
            else:
                self._load(p, c)

    def _wave(self, p, c):
        time, values = self.values
        hi, lo = float(max(values)), float(min(values))
        if self.item.shape == "sine":
            hi = self.item.offset + self.item.amplitude
            lo = self.item.offset - self.item.amplitude
        unit = "V" if self.item.kind == "voltage" else "A"
        high, low = (engineering(x, unit, 3) for x in (hi, lo))
        left = max(p.fontMetrics().horizontalAdvance(x) for x in (high, low)) + 14
        right = self.width() - 11
        top, bottom = 13, 61
        p.setPen(QPen(QColor(c["edge"]), 1))
        for x in np.linspace(left, right, 9):
            p.drawLine(QPointF(x, 7), QPointF(x, bottom + 5))
        for y in (top, (top + bottom) / 2, bottom):
            p.drawLine(left, int(y), right, int(y))
        p.setPen(QColor(c["muted"]))
        p.drawText(7, top + 4 if hi != lo else 41, high)
        if hi != lo:
            p.drawText(7, bottom + 4, low)
        p.drawText(7, 81, "激励预览")
        span = (
            "直流"
            if self.item.shape == "dc"
            else "2 个周期   " + engineering(2 / self.item.frequency_hz, "s")
        )
        p.drawText(QRectF(59, 64, right - 59, 24), Qt.AlignVCenter | Qt.AlignRight, span)
        x = left + time * (right - left)
        y = bottom - (values - lo) / (hi - lo) * (bottom - top) if hi != lo else np.full(len(time), 37)
        curve = QPainterPath(QPointF(x[0], y[0]))
        for px, py in zip(x[1:], y[1:], strict=True):
            curve.lineTo(px, py)
        self._trace(p, c, curve, left, right, top, bottom)

    @staticmethod
    def _trace(p, c, curve, left, right, top, bottom):
        fill = QPainterPath(curve)
        fill.lineTo(right, bottom + 3)
        fill.lineTo(left, bottom + 3)
        fill.closeSubpath()
        gradient = QLinearGradient(0, top, 0, bottom + 3)
        color = QColor(c["teal"])
        color.setAlpha(37)
        gradient.setColorAt(0, color)
        gradient.setColorAt(1, Qt.transparent)
        p.fillPath(fill, gradient)
        p.setPen(QPen(QColor(c["teal"]), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(curve)

    def plot_rect(self):
        return QRectF(30, 30, max(1, self.width() - 51), 55)

    def point_positions(self):
        rect = self.plot_rect()
        return [
            QPointF(rect.left() + t * rect.width() / 100, rect.bottom() - v * rect.height())
            for t, v in self.item.points
        ]

    def _draw_points(self, p, c):
        rect = self.plot_rect()
        left, top, right, bottom = rect.getCoords()
        for n in range(5):
            x = left + n * rect.width() / 4
            p.setPen(QColor(c["edge"]))
            p.drawLine(QPointF(x, top), QPointF(x, bottom))
            p.setPen(QColor(c["muted"]))
            p.drawText(QRectF(x - 20, bottom + 4, 40, 16), Qt.AlignCenter, f"{n * 25}%")
        for v in (0, 0.5, 1):
            y = bottom - v * rect.height()
            p.setPen(QColor(c["edge"]))
            p.drawLine(QPointF(left, y), QPointF(right, y))
            p.setPen(QColor(c["muted"]))
            p.drawText(QRectF(0, y - 8, left - 9, 16), Qt.AlignRight | Qt.AlignVCenter, str(v))
        positions = self.point_positions()
        path = QPainterPath(positions[0])
        for pos in positions[1:]:
            path.lineTo(pos)
        self._trace(p, c, path, left, right, top, bottom)
        active = self._drag[0] if self._drag else self._hover
        tip = "不含相位和回扫"
        color = QColor(c["muted" if self.locked else "teal"])
        for i, pos in enumerate(positions):
            radius = 4.8 if i == active else 3.6
            p.setPen(QPen(color, 1.8))
            p.setBrush(color if i == active else QColor(c["tint"]))
            p.drawEllipse(pos, radius, radius)
            if i == active:
                t, v = self.item.points[i]
                tip = f"{t:.6g}%   ·   {v:.5g}"
        p.setPen(QColor(c["ink"]))
        p.drawText(9, 16, "自定义 · 单周期")
        p.setPen(color if active is not None else QColor(c["muted"]))
        p.drawText(QRectF(90, 2, self.width() - 99, 20), Qt.AlignRight | Qt.AlignVCenter, tip)
        help_text = self._notice or "拖动改点　双击加点　右键删点"
        if self.locked:
            help_text = "请先修正下方输入，再编辑波形"
        p.drawText(QRectF(4, 104, self.width() - 8, 19), Qt.AlignCenter, help_text)

    def _hit(self, pos):
        distances = [(q.x() - pos.x()) ** 2 + (q.y() - pos.y()) ** 2 for q in self.point_positions()]
        best = min(distances)
        return distances.index(best) if best <= 9**2 else None

    def _propose(self, points):
        if points == self.item.points:
            return
        self._notice = ""
        self.pointsEdited.emit(points)
        if self.custom and self.item.points != points:
            self._notice = "点间距过小，请拉开位置"
        self.update()

    def mousePressEvent(self, event):
        if not self.custom or self.locked or self._drag:
            return super().mousePressEvent(event)
        self._notice = ""
        index = self._hit(event.position())
        if index is None:
            return
        points = self.item.points
        if event.button() == Qt.RightButton:
            if 0 < index < len(points) - 1:
                self._hover = None
                self._propose(points[:index] + points[index + 1 :])
            else:
                self._notice = "首尾点需保留，可上下拖动"
        elif event.button() == Qt.LeftButton:
            self._drag = index, event.position(), points[index]
            self.setCursor(Qt.ClosedHandCursor)
        self.update()

    def mouseDoubleClickEvent(self, event):
        if not self.custom or self.locked or self._drag or event.button() != Qt.LeftButton:
            return super().mouseDoubleClickEvent(event)
        rect, pos = self.plot_rect(), event.position()
        if not rect.contains(pos) or self._hit(pos) is not None:
            return
        points = self.item.points
        t = round((pos.x() - rect.left()) * 100 / rect.width(), 2)
        v = round((rect.bottom() - pos.y()) / rect.height(), 3)
        index = bisect_left(points, (t,))
        if len(points) >= MAX_POINTS:
            self._notice = f"最多 {MAX_POINTS} 个关键点"
        elif not 0 < t < 100 or points[index][0] == t:
            self._notice = "该时刻已有点，请左右挪动"
        else:
            self._propose(points[:index] + ((t, v),) + points[index:])
        self.update()

    def _move_point(self, pos):
        index, start, (t, v) = self._drag
        rect, points = self.plot_rect(), self.item.points
        delta = pos - start
        if 0 < index < len(points) - 1 and delta.x():
            # Keep previously entered sub-pixel spacings intact on a vertical drag.
            low = min(t, points[index - 1][0] + 0.01)
            high = max(t, points[index + 1][0] - 0.01)
            t = min(high, max(low, round(t + delta.x() * 100 / rect.width(), 2)))
        if delta.y():
            v = max(0.0, min(1.0, round(v - delta.y() / rect.height(), 3)))
        self._propose(points[:index] + ((t, v),) + points[index + 1 :])

    def mouseMoveEvent(self, event):
        if not self.custom or self.locked:
            return super().mouseMoveEvent(event)
        if self._drag:
            if event.buttons() & Qt.LeftButton:
                self._move_point(event.position())
            else:
                self.reset_pointer()
            return
        self._hover = self._hit(event.position())
        if self._hover is not None:
            self.setCursor(Qt.OpenHandCursor)
        elif self.plot_rect().contains(event.position()):
            self.setCursor(Qt.CrossCursor)
        else:
            self.unsetCursor()
        self.update()

    def mouseReleaseEvent(self, event):
        if self._drag and event.button() == Qt.LeftButton:
            self._move_point(event.position())
            self.reset_pointer()
        else:
            super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self.custom and not self._drag:
            self.reset_pointer()
        super().leaveEvent(event)

    def _load(self, p, c):
        # The two dots represent the pad and its shared return.
        kind = self.item.kind
        mid = self.width() / 2
        a, b = mid - 73, mid + 73
        p.setPen(QPen(QColor(c["teal"]), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

        def branch(code, start, stop, y):
            x = (start + stop) / 2
            gap = {"r": 15, "l": 16, "c": 3, "i": 12}[code]
            p.drawLine(QPointF(start, y), QPointF(x - gap, y))
            p.drawLine(QPointF(x + gap, y), QPointF(stop, y))
            if code == "r":
                p.drawRect(QRectF(x - 15, y - 5, 30, 10))
            elif code == "c":
                for side in (x - 3, x + 3):
                    p.drawLine(QPointF(side, y - 9), QPointF(side, y + 9))
            elif code == "l":
                for i in range(4):
                    p.drawArc(QRectF(x - 16 + i * 8, y - 5, 8, 10), 0, 180 * 16)
            else:
                p.drawEllipse(QPointF(x, y), 12, 12)
                p.drawLine(QPointF(x - 7, y), QPointF(x + 7, y))
                for sign in (-1, 1):
                    p.drawLine(QPointF(x + 2, y + sign * 4), QPointF(x + 7, y))

        if kind == "rc":
            for side in (a, b):
                p.drawLine(QPointF(side, 19), QPointF(side, 47))
            branch("r", a, b, 19)
            branch("c", a, b, 47)
        elif kind == "rl":
            branch("r", a, mid, 33)
            branch("l", mid, b, 33)
        else:
            branch({"resistor": "r", "capacitor": "c", "current": "i"}[kind], a, b, 33)
        p.setBrush(QColor(c["teal"]))
        for end in (a, b):
            p.drawEllipse(QPointF(end, 33), 3.2, 3.2)
        p.setPen(QColor(c["muted"]))
        p.drawText(QRectF(0, 22, a - 9, 22), Qt.AlignCenter, "焊盘")
        p.drawText(QRectF(b + 9, 22, a - 9, 22), Qt.AlignCenter, "回流")
        summary = p.fontMetrics().elidedText(self.item.summary(), Qt.ElideRight, self.width() - 12)
        p.drawText(QRectF(0, 60, self.width(), 25), Qt.AlignCenter, summary)


_UNITS = {
    "frequency_hz": "Hz",
    "amplitude": "V",
    "offset": "V",
    "duty_pct": "%",
    "phase_deg": "°",
    "edge_s": "s",
    "resistance_ohm": "Ω",
    "capacitance_f": "F",
    "inductance_h": "H",
    "current_a": "A",
}
_DEFAULT_DRIVES = {
    "voltage": Drive(),
    "current": Drive(kind="current", amplitude=1e-3, resistance_ohm=1e6),
}
_LEVELS = ("amplitude", "offset", "resistance_ohm")
_IDEAL_GROUND = "独立理想地"


def _parse_points(text):
    points = []
    for i, line in enumerate(re.split(r"[\n;；]", text), 1):
        if not line.strip():
            continue
        if len(points) >= MAX_POINTS:
            raise DesignError(f"最多 {MAX_POINTS} 个关键点")
        pair = re.split(r"\s*[,，]\s*|\s+", line.strip())
        if len(pair) != 2:
            raise DesignError(f"第 {i} 行应为周期位置和相对幅值")
        try:
            points.append((quantity(pair[0], "%"), float(pair[1])))
        except ValueError as exc:
            raise DesignError(f"第 {i} 行需要两个数值") from exc
    return tuple(points)


class PadEditor(QWidget):
    """An immediate editor. Invalid drafts never replace the last accepted item."""

    changed = Signal(object, str)
    portRequested = Signal(str, str)
    physicalChanged = Signal(bool)
    returnChanged = Signal(str)
    pickReturnRequested = Signal()
    measureReturnRequested = Signal()
    closeRequested = Signal()
    removeRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pane")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setMinimumWidth(262)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        self.item = None
        self.pad = None
        self.reference = ""
        self._references = ()
        self._drives = {}
        self._loading = False
        self._editing = None
        self.fields = {}
        self.rows = {}
        self.labels = {}
        self.errors = {}
        self.steppers = {}
        self._routing = False
        self._physical = False
        self._pins = None

        root = layout(self, spacing=0)
        header = pane("bar")
        h = layout(header, row=True, margin=(12, 5, 7, 5), spacing=7)
        self.title = label("焊盘", "heading")
        self.address = ElidedLabel()
        self.close_button = btn("×", fn=self.closeRequested.emit, style="tool", tip="收起编辑器")
        h.addWidget(glyph("pins", "teal"))
        h.addWidget(self.title)
        h.addWidget(self.address, 1)
        port = _Choice()
        port.setAccessibleName("切换同网信号源与负载")
        port.setToolTip("切换当前网络的信号源或负载，分别调整参数")
        port.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        port.currentIndexChanged.connect(self._switch_port)
        h.addWidget(port, 1)
        self.fields["port"] = self.rows["port"] = port
        port.hide()
        h.addWidget(self.close_button)
        root.addWidget(header)
        self.preview = _Preview()
        self.preview.pointsEdited.connect(lambda points: self._changed("points", curve=points))
        peek = layout(margin=(12, 10, 12, 0))
        peek.addWidget(self.preview)
        self.parallel_warning = label("", "state", True)
        self.parallel_warning.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.parallel_warning.setToolTip(
            "各源电压不同时，电流可能流入另一信号源。可在通道里查看带正负号的源电流。"
        )
        self._show_parallel_warning()
        self.parallel_warning.hide()
        peek.addWidget(self.parallel_warning)
        root.addLayout(peek)

        self.scroll, body = scroll_pane()
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(7)
        root.addWidget(self.scroll, 1)
        for key, title in (
            ("kind", "类型"),
            ("shape", "波形"),
            ("frequency_hz", "频率"),
            ("amplitude", "幅值"),
            ("duty_pct", "占空比"),
            ("points", "关键点"),
            ("offset", "偏置"),
            ("phase_deg", "相位"),
            ("edge_s", "边沿时间"),
            ("resistance_ohm", "电阻"),
            ("capacitance_f", "电容"),
            ("inductance_h", "电感"),
            ("current_a", "吸收电流"),
        ):
            self._add_field(body, key, title)
        self._add_return_fields(body)
        self.notes = label("", "sub", True)
        self.notes.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body.addWidget(self.notes)
        self.response_box = pane()
        readings = layout(self.response_box, spacing=3)
        readings.addWidget(divider())
        self.response_title = ElidedLabel("heading")
        readings.addWidget(self.response_title)
        self.readouts = {}
        self.readout_labels = {}
        for key, title in (
            ("low_v", "最低电压"),
            ("high_v", "最高电压"),
            ("peak_a", "峰值电流"),
            ("mean_w", "平均功率"),
            ("low_return_v", "回流最低电位"),
            ("high_return_v", "回流最高电位"),
        ):
            value = label("—")
            caption = label(title, "sub")
            if "return" in key:
                caption.setToolTip("相对同一回流组中首个信号源的回流焊盘")
            elif key.endswith("_v"):
                caption.setToolTip("信号焊盘相对本地回流端的电压")
            row(readings, caption, None, value)
            self.readouts[key] = value
            self.readout_labels[key] = caption
        self.response_box.hide()
        body.addWidget(self.response_box)
        body.addStretch(1)
        root.addWidget(divider())
        self.status = ElidedLabel()
        self.remove_button = btn("移除", "trash", self.removeRequested.emit, "mini", "移除此焊盘的设置", 15)
        footer = row(root, (self.status, 1), self.remove_button)
        footer.setContentsMargins(12, 5, 8, 5)

    def sizeHint(self):
        return QSize(302, 575)

    def _show_parallel_warning(self, metrics=None):
        stats = metrics or {}
        minimum = stats.get("reverse_a", stats.get("min_a", 0))
        if minimum < -max(1e-9, stats.get("peak_a", 0) * 1e-6):
            text = "检测到倒灌 · 最低源电流 " + engineering(minimum, "A")
            state(self.parallel_warning, "status", "error")
        else:
            text = "多源并联 · 留意反向电流与内阻"
            state(self.parallel_warning, "status", "warn")
        self.parallel_warning.setText(text)

    def response(self, number=None, metrics=None, hint=""):
        self._show_parallel_warning(metrics)
        self.response_box.setVisible(bool(metrics or hint))
        caption = (f"P{number}  ·  焊盘响应" if number else "焊盘响应") if metrics else hint
        self.response_title.setText(caption)
        self.response_title.setToolTip(caption)
        for key, value in self.readouts.items():
            visible = bool(metrics and key in metrics)
            value.setVisible(visible)
            self.readout_labels[key].setVisible(visible)
            unit = key[-1].upper()
            value.setText(engineering(metrics[key], unit, 6) if visible else "—")
            value.setToolTip(engineering(metrics[key], unit, 10) if visible else "")

    def _add_return_fields(self, body):
        def add(key, title, control):
            block = pane()
            caption = label(title)
            caption.setFixedWidth(65)
            caption.setBuddy(control)
            control.setAccessibleName(title)
            self.fields[key] = control
            self.rows[key] = block
            line = layout(block, row=True, spacing=4)
            line.addWidget(caption)
            line.addWidget(control, 1)
            body.addWidget(block)
            block.hide()
            return line

        mode = _Choice()
        mode.addItem("板上回流", True)
        mode.addItem("理想地", False)
        mode.setToolTip("回流方式和回流网络由同网所有信号源与负载共用。各端口可接不同的回流焊盘。")
        mode.currentIndexChanged.connect(lambda: self.physicalChanged.emit(mode.currentData()))
        add("physical", "回流方式", mode)
        self._add_field(body, "reference", "回流网络")
        pin = _ReturnPin()
        pin.currentIndexChanged.connect(
            lambda i: self.returnChanged.emit(pin.itemData(i)) if i >= 0 else None
        )
        line = add("return_pin", "回流焊盘", pin)
        pick = btn(
            "点选", "pins", self.pickReturnRequested.emit, "mini", "在 PCB 上点选本端口的回流焊盘", 15
        )
        pick.setCheckable(True)
        line.addWidget(pick)
        self.fields["pick_return"] = pick
        self.rows["pick_return"] = self.rows["return_pin"]
        measure = btn("", "scope", self.measureReturnRequested.emit, "mini", "测量回流电压和电流", 16)
        measure.setFixedSize(27, 29)
        line.addWidget(measure)
        self.fields["measure_return"] = measure
        self.rows["measure_return"] = self.rows["return_pin"]

    def picking(self, active):
        button = self.fields["pick_return"]
        button.setChecked(active)
        button.setText("取消" if active else "点选")

    def _switch_port(self, index):
        if index >= 0:
            self.portRequested.emit(*self.fields["port"].itemData(index))

    def routing(self, ports, physical, candidates, automatic, selected):
        """Reflect the controller's accepted connections without editing waveform drafts."""
        self._routing = True
        self._physical = physical
        self.fields["reference"].setEnabled(True)
        self.fields["reference"].setToolTip("同网所有端口共用。切换网络后各端口重新自动匹配回流焊盘。")
        blank = self.fields["reference"].findData("")
        if blank >= 0:
            self.fields["reference"].setItemText(blank, "请选择网络" if physical else _IDEAL_GROUND)
        combo = self.fields["port"]
        role = "source" if isinstance(self.item, Drive) else "load"
        with QSignalBlocker(combo):
            if list(ports.items()) != [
                (combo.itemData(i), combo.itemText(i)) for i in range(combo.count())
            ]:
                combo.clear()
                for pair, name in ports.items():
                    combo.addItem(name, pair)
            combo.setCurrentIndex(list(ports).index((self.pad.ident, role)))
        combo.setToolTip(combo.currentText() + "\n切换同一网络的信号源或负载")
        combo.setVisible(len(ports) > 1)
        self.title.setVisible(len(ports) <= 1)
        self.address.setVisible(len(ports) <= 1)
        self.parallel_warning.setVisible(sum(k == "source" for _, k in ports) > 1)
        mode = self.fields["physical"]
        with QSignalBlocker(mode):
            mode.setCurrentIndex(0 if physical else 1)
        self.rows["physical"].show()
        self.rows["return_pin"].setVisible(physical)
        pin = self.fields["return_pin"]
        first = "自动 · " + automatic if automatic else "无可用焊盘"
        with QSignalBlocker(pin):
            # Switching sources on a large GND net only changes the suggested
            # contact. Keep the searchable list instead of rebuilding it.
            if self._pins != candidates:
                self._choices("return_pin", {"": first, **candidates}, selected)
                self._pins = candidates
            else:
                pin.setItemText(0, first)
                pin.setCurrentIndex(pin.findData(selected))
                pin.setEditText(pin.itemText(pin.currentIndex()))
        pin.setEnabled(bool(candidates))
        pin.setToolTip("可输入引脚名搜索，选择「自动」恢复自动匹配。\n" + pin.currentText())
        self.fields["pick_return"].setEnabled(bool(candidates))
        self.fields["measure_return"].setEnabled(bool(candidates and any(k == "source" for _, k in ports)))
        self._notes()

    def _add_field(self, body, key, title):
        block = pane()
        box = layout(block, spacing=3)
        line = layout(row=True, spacing=4)
        box.addLayout(line)
        caption = label(title)
        caption.setFixedWidth(65)
        line.addWidget(caption)
        if key == "points":
            hint = label("周期位置 %    相对幅值 0–1", "sub")
            line.addWidget(hint, 1)
            editor = QPlainTextEdit()
            editor.setTabChangesFocus(True)
            editor.setTabStopDistance(100)
            editor.setLineWrapMode(QPlainTextEdit.NoWrap)
            editor.setFixedHeight(96)
            editor.setToolTip(f"每行一对数值，用空格或逗号分隔。周期从 0 到 100，最多 {MAX_POINTS} 个点。")
            box.addWidget(editor)
            box.addWidget(label("每行两个数，首行从 0 开始，末行到 100。", "sub", True))
            editor.textChanged.connect(partial(self._changed, key))
        elif key in _UNITS:
            editor = _Value()
            editor.set_unit(_UNITS[key])
            line.addWidget(editor, 1)
            editor.textChanged.connect(partial(self._changed, key))
            editor.editingFinished.connect(partial(self._finish, key))
            editor.stepRequested.connect(partial(self._step, key))
            if key in ("frequency_hz", "amplitude", "duty_pct", "current_a"):
                for code, delta, action in (("minus", -1, "减小"), ("plus", 1, "增大")):
                    step = btn("", code, partial(self._step, key, delta), "mini", action + title, 15)
                    step.setFixedSize(25, 29)
                    step.setAutoRepeat(True)
                    self.steppers[key, delta] = step
                    line.addWidget(step)
        else:
            editor = _Choice()
            editor.currentIndexChanged.connect(partial(self._changed, key))
            line.addWidget(editor, 1)
        editor.setObjectName(key)
        editor.setAccessibleName(title)
        caption.setBuddy(editor)
        error = label("", "error", True)
        error.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        error.hide()
        box.addWidget(error)
        body.addWidget(block)
        self.fields[key] = editor
        self.rows[key] = block
        self.labels[key] = caption
        self.errors[key] = error

    def _choices(self, key, choices, value):
        control = self.fields[key]
        control.clear()
        for code, name in choices.items():
            control.addItem(name, code)
        control.setCurrentIndex(control.findData(value))

    def edit(self, pad, item, references, reference):
        """Load another association without committing any draft from the previous one."""
        choices = tuple(dict.fromkeys([*references, reference]))
        same = self.pad is pad and item == self.item and reference == self.reference
        if same and self.isVisible() and choices == self._references:
            return
        item.validate()
        self._loading = True
        try:
            if self.pad is not pad or not isinstance(item, Drive):
                self._drives.clear()
            self.pad, self.item = pad, item
            self._routing = False
            self.reference, self._references = reference, choices
            drive = isinstance(item, Drive)
            name = "信号源" if drive else "负载"
            self.title.setText(name)
            self.setAccessibleName(f"{pad.name} {name}参数")
            self.address.setText(f"{pad.name}  ·  {pad.net}")
            self.address.setToolTip(self.address.text())
            self.remove_button.setToolTip(f"移除 {pad.name} 的{name}")
            self.remove_button.setAccessibleName(self.remove_button.toolTip())
            self._choices("kind", DRIVE_KINDS if drive else LOAD_KINDS, item.kind)
            self._choices("shape", SHAPES, item.shape if drive else "")
            self._choices("reference", {s: s or _IDEAL_GROUND for s in choices}, reference)
            self.fields["reference"].setEnabled(drive)
            self.preview.reset_pointer()
            self._refresh(reset=True)
            self.preview.present(item)
            self.scroll.verticalScrollBar().setValue(0)
        finally:
            self._loading = False

    def _active(self):
        item = self.item
        active = {"kind", "reference"}
        if isinstance(item, Drive):
            active.update(("shape", "amplitude", "offset", "resistance_ohm"))
            if item.shape != "dc":
                active.update(("frequency_hz", "phase_deg"))
            if item.shape == "square":
                active.add("duty_pct")
            if item.shape == "custom":
                active.add("points")
            if item.shape in ("square", "saw") or (
                item.shape == "custom" and item.points[0][1] != item.points[-1][1]
            ):
                active.add("edge_s")
        elif isinstance(item, Load):
            active.update(
                {
                    "resistor": ("resistance_ohm",),
                    "capacitor": ("capacitance_f",),
                    "rc": ("resistance_ohm", "capacitance_f"),
                    "rl": ("resistance_ohm", "inductance_h"),
                    "current": ("current_a",),
                }[item.kind]
            )
        return active

    def _notes(self):
        item = self.item
        if isinstance(item, Drive):
            notes = list(item.notes())
            if item.shape == "dc":
                notes.insert(0, "直流输出为幅值与偏置之和。")
            elif item.shape == "sine":
                notes.insert(0, "正弦波以偏置为中心，幅值取峰值。")
            elif item.shape == "custom":
                notes.insert(0, "输出为偏置加上幅值与各点相对幅值的乘积。")
            else:
                notes.insert(0, "低电平为偏置，高电平为偏置与幅值之和。")
        else:
            notes = [
                "同网共用回流网络，回流焊盘可分别设置。" if self._physical else "理想地模式不计回流压降。"
            ]
        if self._routing and self._physical and not self.fields["return_pin"].isEnabled():
            notes.insert(0, "请选择有可用焊盘的回流网络。")
        self.notes.setText(" ".join(notes))

    def _refresh(self, *, reset=False, switched=False):
        item = self.item
        drive = isinstance(item, Drive)
        active = self._active()
        labels = {"kind": "源类型" if drive else "负载类型", "resistance_ohm": "电阻"}
        units = dict(_UNITS)
        if drive:
            current = item.kind == "current"
            units["amplitude"] = units["offset"] = "A" if current else "V"
            labels["resistance_ohm"] = "并联内阻" if current else "串联内阻"
            labels["edge_s"] = "边沿时间" if item.shape == "square" else "回扫时间"
            labels["amplitude"] = "峰值" if item.shape == "sine" else "幅值"
        self._notes()
        if not self._routing:
            self.fields["reference"].setToolTip(
                f"回流网络  {self.reference or _IDEAL_GROUND}" + ("" if drive else "，请在信号源中更改")
            )
        for key, label_text in labels.items():
            self.labels[key].setText(label_text)
        for key in self.errors:
            control = self.fields[key]
            visible = key in active
            if reset or not visible:
                self._error(key, "")
            if visible:
                title = self.labels[key].text()
                if key in units:
                    unit = units[key]
                    if reset or self.rows[key].isHidden() or (switched and key in _LEVELS):
                        control.set_unit(unit)
                        if key == "phase_deg":
                            control.setToolTip("正相位表示提前。\n" + control.toolTip())
                        self._error(key, "")
                        self._render(key)
                    title += " " + unit
                elif key == "points" and (reset or self.rows[key].isHidden()):
                    self._render(key)
                control.setAccessibleName(title)
            self.rows[key].setVisible(visible)
        self._status()

    def _render(self, key, *, previous=None):
        control = self.fields[key]
        value = getattr(self.item, key)
        with QSignalBlocker(control):
            if key == "points":
                control.setPlainText("\n".join(f"{fmt(t)}\t{fmt(v)}" for t, v in value))
                if previous is not None:
                    # Follow the edited vertex in long lists, including insertion
                    # and deletion which move the remaining rows up or down.
                    for i, (old, new) in enumerate(zip(previous, value, strict=False)):
                        if old != new:
                            cursor = control.textCursor()
                            cursor.setPosition(control.document().findBlockByNumber(i).position())
                            control.setTextCursor(cursor)
                            control.ensureCursorVisible()
                            break
            else:
                control.baseline = None
                control.setText(_display(value, control.unit))

    def _finish(self, key):
        self.fields[key].baseline = None
        if self.field_available(key) and self.errors[key].isHidden():
            self._render(key)

    def _restore_number(self, key, control):
        if control.baseline is None or control.baseline == getattr(self.item, key):
            return
        # Valid prefixes were already published for the live preview. Roll them
        # back without replacing the user's draft or touching another parameter.
        prior = replace(self.item, **{key: control.baseline})
        prior.validate()
        self.preview.present(prior)
        self.item = prior
        self._refresh()
        self.changed.emit(prior, self.reference)

    def _step(self, key, count):
        if not self.field_available(key):
            return
        value = Decimal(str(getattr(self.item, key)))
        power = 0 if key in ("duty_pct", "phase_deg") else (value.adjusted() if value else 0) - 1
        if QApplication.keyboardModifiers() & Qt.ShiftModifier:
            power -= 1
        step = Decimal(1).scaleb(power)
        value = float(value + count * step)
        if key == "duty_pct":
            value = min(100.0, max(0.0, value))
        try:
            replace(self.item, **{key: value}).validate()
        except DesignError:
            return
        editor = self.fields[key]
        editor.setText(_display(value, editor.unit))
        editor.select_number()

    def _error(self, key, message):
        error = self.errors[key]
        error.setText(re.sub(r"\S{22,}", lambda m: m[0][:18] + "…", message))
        error.setToolTip(message)
        error.setVisible(bool(message))
        self.fields[key].setAccessibleDescription(message)
        if message:
            # Word wrapping and the scroll range settle after the new row appears.
            QTimer.singleShot(0, self, partial(self._reveal, key))

    def _reveal(self, key):
        if key != "port" and self.fields[key].hasFocus():
            self.scroll.ensureWidgetVisible(self.rows[key], 2, 5)

    def _status(self):
        invalid = any(not w.isHidden() for w in self.errors.values())
        self.preview.lock_draft(invalid)
        self.status.setText("有无效输入，保留原值" if invalid else "更改即时生效")
        state(self.status, "blocked", invalid)

    def _changed(self, key, *_, curve=None):
        if self._loading or not self.field_available(key):
            return
        if curve is not None and self.preview.locked:
            return
        control = self.fields[key]
        if control is not self._editing:
            if isinstance(self._editing, _Value):
                self._editing.baseline = None
            self._editing = control
        item, reference = self.item, self.reference
        switched = key == "kind" and isinstance(item, Drive)
        try:
            if key == "reference":
                reference = control.currentData()
            else:
                if isinstance(control, _Choice):
                    value = control.currentData()
                elif key == "points":
                    if curve is None:
                        self.preview.reset_pointer()
                    value = curve if curve is not None else _parse_points(control.toPlainText())
                else:
                    control.begin_edit(getattr(item, key))
                    value = control.value()
                changes = {key: value}
                if switched:
                    # Each source type keeps its own physical levels and resistance.
                    levels = self._drives.get(value, _DEFAULT_DRIVES[value])
                    changes.update({k: getattr(levels, k) for k in _LEVELS})
                item = replace(item, **changes)
                item.validate()
                if item != self.item:
                    self.preview.present(item)
        except (ValueError, OverflowError) as exc:
            if curve is not None:
                return  # Invalid pointer positions must leave both text and data intact.
            if isinstance(control, _Choice):
                with QSignalBlocker(control):
                    control.setCurrentIndex(control.findData(getattr(self.item, key)))
            self._error(key, str(exc))
            self._status()
            if isinstance(control, _Value):
                self._restore_number(key, control)
            return
        self._error(key, "")
        self._status()
        if (item, reference) == (self.item, self.reference):
            return
        if switched:
            self._drives[self.item.kind] = self.item
        previous = self.item
        self.item, self.reference = item, reference
        if curve is not None:
            self._render("points", previous=previous.points)
        self._refresh(switched=switched)
        self.changed.emit(item, reference)

    def field_available(self, key):
        return (
            self.item is not None
            and key in self.rows
            and not self.rows[key].isHidden()
            and self.fields[key].isEnabled()
        )

    def focus_field(self, key):
        """Return True only if the requested field is currently editable."""
        if self.item is None or key not in self.fields:
            return False
        available = self.field_available(key)
        if not available and key in ("return_pin", "pick_return", "measure_return"):
            key = "reference" if self._physical else "physical"
        elif not available:
            key = (
                "shape"
                if isinstance(self.item, Drive)
                and key in ("points", "duty_pct", "edge_s", "phase_deg", "frequency_hz")
                else "kind"
            )
        editor = self.fields[key]
        editor.setFocus(Qt.ShortcutFocusReason)
        if isinstance(editor, _Value):
            editor.select_number()
        elif isinstance(editor, _ReturnPin):
            editor.lineEdit().selectAll()
        self._reveal(key)
        QTimer.singleShot(0, self, partial(self._reveal, key))
        return available
