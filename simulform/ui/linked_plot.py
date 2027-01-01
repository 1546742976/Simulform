"""Plot board measurements on their actual time grids with a shared pair of cursors."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from ..signals.report import PALETTE, engineering
from .scope import Scope
from .style import btn, icon


def tint(index):
    return PALETTE[(index - 1) % len(PALETTE)] if index else "#e1edf9"


class Overlay:
    """Read-only plot adapter. Each channel owns its samples, even at unrelated rates."""

    axis = "time"
    x_unit = "s"

    def __init__(self, traces):
        # The optional difference trace is in addition to the eight physical probes.
        self.info = {"visible": list(traces)}
        self.events = ()
        self.x = np.array(
            [min(c.time[0] for _, c in traces.values()), max(c.time[-1] for _, c in traces.values())]
        )
        self.channel_times = {name: c.time for name, (_, c) in traces.items()}
        self.channel_colors = {name: tint(number) for name, (number, _) in traces.items()}
        self.data = {name: (c.values, c.unit) for name, (_, c) in traces.items()}

    def channels(self):
        return self.data


class LinkedPlot(Scope):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(236, 114)
        self.setAccessibleName("板图测点波形，左键放置 A，右键放置 B，滚轮缩放，双击复位")

    def area(self):
        return QRectF(71, 22, self.width() - 92, max(48, self.height() - 56))

    def display(self, traces, *, preserve=True, adapt=False, focus=None):
        cursors = list(self.cursors)
        active = self.active
        old = self.capture
        bounds = self.start, self.stop
        overlay = Overlay(traces) if traces else None
        if overlay and focus is not None:
            overlay.info["focus"] = focus
        self.set_capture(overlay)
        if traces and old and preserve:
            if adapt and focus and not old.info.get("focus"):
                self.fit_tracks()
                return
            automatic = old.info.get("focus") == cursors
            if adapt and old.x[-1] > old.x[0] and self.stop > self.start:
                # The span is four periods. Keep the user's zoom and cursor phases
                # on the same parts of those cycles after a frequency adjustment.
                ratio = (self.stop - self.start) / (old.x[-1] - old.x[0])
                bounds = tuple(self.start + (b - old.x[0]) * ratio for b in bounds)
                cursors = [self.start + (c - old.x[0]) * ratio for c in cursors]
            if bounds != (old.x[0], old.x[-1]) and self.start < bounds[1] and bounds[0] < self.stop:
                self.window(*bounds)
            if not (automatic and focus):
                self.cursors = [max(self.start, min(float(c), self.stop)) for c in cursors]
            self.active = active
            self.cursorMoved.emit()
        self.fit_tracks()

    def plot_groups(self):
        groups = super().plot_groups()
        if not self.separate:
            for k in self.selected:
                if k.startswith("Δ"):
                    original = self.curves[k][1]
                    groups[original].remove(k)
                    if not groups[original]:
                        del groups[original]
                    groups[k].append(k)
        return groups

    def fit_tracks(self):
        # Leave room for the shared time axis above a two-row readout on short screens.
        count = len(self.plot_groups())
        self.setMinimumHeight(124 if count == 2 else max(114, 70 * count + 34))
        self.update()


class PointTable(QTableWidget):
    """Number and colour survive removals. Numeric cells follow the plot's A/B cursors."""

    activatePoint = Signal(int)
    centerPoint = Signal(int)
    channelRequested = Signal(int)
    removePoint = Signal(int)
    togglePoint = Signal(int)

    def __init__(self):
        super().__init__(0, 7)
        self.setHorizontalHeaderLabels(("测点", "位置", "通道", "A", "B", "B − A", ""))
        self.setAccessibleName("测点对比，单击编号开关曲线，双击位置定位，单击通道切换，Delete 移除")
        self.setShowGrid(False)
        self.setFrameShape(self.Shape.NoFrame)
        self.setIconSize(QSize(13, 13))
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(29)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setFixedHeight(24)
        header.setMinimumSectionSize(20)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.ids = []
        self.contents = {}
        self._cursors = None
        self.currentCellChanged.connect(self.select_point)
        self.cellClicked.connect(self.action)
        self.cellDoubleClicked.connect(self.center_point)
        self.setMinimumWidth(0)
        self.setTextElideMode(Qt.ElideMiddle)

    def select_point(self, row, *args):
        if 0 <= row < len(self.ids):
            self.activatePoint.emit(self.ids[row])

    def center_point(self, row, column):
        if column == 1:
            self.centerPoint.emit(self.ids[row])

    def action(self, row, column):
        if column == 2:
            self.channelRequested.emit(self.ids[row])

    def keyPressEvent(self, e):
        row = self.currentRow()
        if 0 <= row < len(self.ids):
            number = self.ids[row]
            actions = {
                Qt.Key_Delete: self.removePoint,
                Qt.Key_Space: self.togglePoint,
                Qt.Key_Return: self.centerPoint,
                Qt.Key_Enter: self.centerPoint,
            }
            if e.key() in actions:
                actions[e.key()].emit(number)
                return
        super().keyPressEvent(e)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        self.setColumnHidden(5, width < 534)
        self.setColumnHidden(4, width < 378)
        narrow = width < 425
        self.setColumnWidth(0, 43 if narrow else 46)
        self.setColumnWidth(2, max(78 if narrow else 82, min(150, width // 5)))
        self.setColumnWidth(6, 27 if narrow else 31)
        for i in (3, 4, 5):
            self.setColumnWidth(i, max(82 if narrow else 92, min(121, width // 6)))
        if self.contents and self._cursors:
            self.update_values(self._cursors)
        for row in range(self.rowCount()):
            if item := self.item(row, 2):
                self._channel_icon(item)

    def _channel_icon(self, item):
        # Give the channel name priority on narrow screens.
        item.setIcon(icon("chevron") if self.columnWidth(2) >= 92 else QIcon())

    def populate(self, points, active, hidden):
        with QSignalBlocker(self):
            self.setRowCount(0)
            self.ids = list(points)
            self.setRowCount(len(points))
            self.contents = {}
            for row, (n, spot) in enumerate(points.items()):
                badge = btn(f"P{n}", fn=lambda i=n: self.togglePoint.emit(i), tip=f"显示或隐藏测点 P{n}")
                bg, color = ("#38495a", "#d5dee6") if n in hidden else (tint(n), "#102132")
                badge.setStyleSheet(
                    "QPushButton{font-size:12px;font-weight:600;padding:0px;margin:3px 4px;"
                    f"border-radius:4px;min-height:16px;background:{bg};color:{color};border:none}}"
                    "QPushButton:focus,QPushButton:hover{border:1px solid #008a80}"
                )
                self.setCellWidget(row, 0, badge)
                for col in range(1, 6):
                    item = QTableWidgetItem()
                    item.setTextAlignment((Qt.AlignRight if col >= 3 else Qt.AlignLeft) | Qt.AlignVCenter)
                    self.setItem(row, col, item)
                name = spot.name
                if name != spot.obj.net:
                    name += " · " + spot.obj.net
                else:
                    name += f" · L{spot.layer + 1}"
                self.item(row, 1).setText(name)
                self.item(row, 1).setToolTip(spot.description + "\n双击定位到此处")
                self.setCellWidget(
                    row,
                    6,
                    btn("×", fn=lambda i=n: self.removePoint.emit(i), style="mini", tip=f"移除测点 P{n}"),
                )
            if active in self.ids:
                self.setCurrentCell(self.ids.index(active), 1)
        self.setVisible(bool(points))

    def refresh(self, readings, curves, busy):
        self.contents = curves
        for row, n in enumerate(self.ids):
            reading = readings.get(n)
            curve = curves.get(n)
            text = "待计算" if not reading else "未关联"
            detail = reading.reason if reading else ""
            if curve:
                text = curve.name
                if text.endswith("局部电压估算"):
                    text = "局部电压"
                elif text.startswith("I(Rpcb_"):
                    text = "线路电流"
                elif text == "I源":
                    text = "电源总电流"
                detail = curve.detail
            if busy and not reading:
                text = "计算中"
            item = self.item(row, 2)
            self._channel_icon(item)
            item.setText(text)
            item.setToolTip(
                "\n".join(
                    filter(
                        None,
                        (
                            reading.title if reading else "",
                            curve.name if curve else "",
                            detail,
                            "点击选择通道",
                        ),
                    )
                )
            )

    def update_values(self, cursors):
        self._cursors = tuple(cursors)
        metrics = self.fontMetrics()
        for row, n in enumerate(self.ids):
            curve = self.contents.get(n)
            a, b = (curve.at(x) for x in cursors) if curve else (None, None)
            delta = b - a if a is not None and b is not None else None
            for col, value in enumerate((a, b, delta), 3):
                cell = self.item(row, col)
                text = "—"
                if curve:
                    # Table padding, Qt's text margins and a possible focus border.
                    room = self.columnWidth(col) - 16
                    for digits in range(7, 2, -1):
                        text = engineering(value, curve.unit, digits)
                        if metrics.horizontalAdvance(text) <= room:
                            break
                cell.setText(text)
                cell.setToolTip(engineering(value, curve.unit, 9) if curve else "当前没有可用波形")
