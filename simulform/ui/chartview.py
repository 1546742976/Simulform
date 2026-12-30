"""Interactive probe over the same eye, Smith and polar diagrams used in reports."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..signals.charts import BG, GOLD, INK, MUTED, PALETTE, Chart


class ChartView(QWidget):
    probed = Signal()

    def __init__(self):
        super().__init__()
        self.chart = None
        self.renderer = QSvgRenderer(self)
        self.stale = False
        self.geom = None
        self.current = 0
        self.setMinimumSize(260, 152)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("交互分析图")
        self.setToolTip("单击或按住左键移动读数点，方向键逐点移动，双击回到初始位置。")

    def show_chart(self, c, mode):
        self.chart = Chart(c, mode)
        self.current = self.chart.sample
        self.stale = False
        self.geom = None
        self.setAccessibleName(self.chart.title)
        self.update()
        self.probed.emit()

    def clear(self):
        self.chart = None
        self.geom = None
        self.update()

    def read(self):
        if not self.chart:
            return {}
        return self.chart.read(self.current)

    def select(self, index):
        if not self.chart or self.stale:
            return
        self.current = min(len(self.chart.axis) - 1, max(0, index))
        self.probed.emit()
        self.update()

    def keyPressEvent(self, e):
        if self.chart:
            key = e.key()
            if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
                self.select(self.current + (-1 if key in (Qt.Key_Left, Qt.Key_Down) else 1))
                return
            if key in (Qt.Key_Home, Qt.Key_End):
                self.select(0 if key == Qt.Key_Home else len(self.chart.axis) - 1)
                return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if self.chart and e.button() == Qt.LeftButton:
            self.setFocus()
            self._find(e.position())
        else:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._find(e.position())

    def mouseDoubleClickEvent(self, e):
        if self.chart:
            self.select(self.chart.sample)

    def _find(self, p):
        if self.chart and self.geom and self.geom.contains(p):
            self.select(self.chart.select(p.x(), p.y()))

    def paintEvent(self, e):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor(BG))
            if not self.chart:
                return
            w, h = self.width(), self.height()
            # Round diagrams leave space beside the plot for a numerical probe.
            side = 0
            if w >= 735 and h >= 260 and self.chart.mode in ("polar", "smith", "impedance"):
                side = min(300, max(220, w // 4))
            area = QRectF(0, 0, w - side, h)
            if self.geom != area:
                self.renderer.load(self.chart.render(w - side, h).encode("utf8"))
                self.geom = area
            p.setRenderHint(QPainter.Antialiasing)
            self.renderer.render(p, area)
            i = self.current
            if self.chart.mode in ("eye", "response", "port"):
                x = float(self.chart.point_sets[0][0][i])
                p.setPen(QPen(QColor("#e8faff"), 1, Qt.DashLine))
                p.drawLine(QPointF(x, 36), QPointF(x, h - 35))
            if self.chart.mode == "polar":
                p.setPen(QPen(QColor("#dbf4ff"), 1.1, Qt.DashLine))
                p.drawLine(QPointF(self.chart.cx, self.chart.cy), QPointF(*self.chart.polar_pointer(i)))
            for j, (xs, ys) in enumerate(self.chart.point_sets):
                pt = QPointF(float(xs[i]), float(ys[i]))
                p.setBrush(QColor(PALETTE[j % len(PALETTE)]))
                p.setPen(QPen(QColor("#13232b"), 1.5))
                p.drawEllipse(pt, 5, 5)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor("#f3ffff"), 1.4))
                p.drawEllipse(pt, 5.4, 5.4)
            if side:
                self.sidebar(p, w, h, side)
            if self.hasFocus():
                p.setPen(QPen(QColor("#53a69c"), 1))
                p.drawRect(self.rect().adjusted(0, 0, -1, -1))
            if self.stale:
                p.fillRect(self.rect(), QColor(6, 19, 31, 170))
                p.setPen(QColor("#fff0c1"))
                p.drawText(self.rect(), Qt.AlignCenter, "参数已改变，重新运行以更新结果")
        finally:
            p.end()

    def sidebar(self, p, w, h, side):
        x = w - side
        gap = 16
        data = self.read()
        p.fillRect(QRectF(x, 0, side, h), QColor("#142536"))
        p.setPen(QPen(QColor("#2d4457"), 1))
        p.drawLine(x, 0, x, h)
        unit = min(51, (h - 72) // max(1, len(data) - 1))

        def txt(value, r, size, col, place=Qt.AlignLeft):
            font = p.font()
            font.setPixelSize(size)
            p.setFont(font)
            p.setPen(QColor(col))
            text = p.fontMetrics().elidedText(str(value), Qt.ElideRight, int(r.width()))
            p.drawText(r, Qt.AlignVCenter | place, text)

        for j, (key, value) in enumerate(data.items()):
            if j == 0:
                txt(
                    f"{key}     {self.current + 1} / {len(self.chart.axis)}",
                    QRectF(x + gap, 8, side - 2 * gap, 24),
                    12,
                    MUTED,
                )
                txt(value, QRectF(x + gap, 31, side - 2 * gap, 30), 19, PALETTE[0])
                continue
            y = 64 + (j - 1) * unit
            p.setPen(QPen(QColor("#2d4457"), 1))
            p.drawLine(x + gap, y, w - gap, y)
            if unit >= 38:
                txt(key, QRectF(x + gap, y + 2, side - 2 * gap, 17), 11, MUTED)
                txt(value, QRectF(x + gap, y + 18, side - 2 * gap, 20), 13, INK if j != 1 else GOLD)
            else:
                txt(key, QRectF(x + gap, y, 66, unit), 11, MUTED)
                txt(value, QRectF(x + gap + 64, y, side - 2 * gap - 64, unit), 11, INK, Qt.AlignRight)
