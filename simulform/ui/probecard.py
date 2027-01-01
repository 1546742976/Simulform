"""A pointer-transparent readout shared by the scope and numerical diagrams."""

from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QWidget


class ProbeSurface(QWidget):
    def __init__(self):
        super().__init__()
        self.probe_visible = False
        self.probe_card = ProbeCard()

    def clear_probe(self):
        active = self.probe_visible
        self.probe_visible = False
        self.probe_card.clear()
        self.setAccessibleDescription("")
        if active:
            self.update()
        return active

    def draw_probe(self, painter, bounds, point, heading, name, value, color):
        self.probe_card.draw(painter, bounds, point, heading, name, value, color)
        if self.accessibleDescription() != self.probe_card.text:
            self.setAccessibleDescription(self.probe_card.text)

    def event(self, e):
        if getattr(self, "probe_visible", False):
            if e.type() == QEvent.ToolTip:
                return True
            if e.type() in (QEvent.ShortcutOverride, QEvent.KeyPress) and e.key() == Qt.Key_Escape:
                e.accept()
                if e.type() == QEvent.KeyPress:
                    self.clear_probe()
                return True
        return super().event(e)


class ProbeCard:
    """Paint with the plot so exports and the interactive view show the same reading."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.text = ""
        self.rect = QRectF()

    def draw(self, painter, bounds, point, heading, name, value, color):
        self.text = f"{heading}    {name}    {value}"
        p = painter
        p.save()
        limit = bounds.adjusted(5, 5, -5, -5)
        f = p.font()
        f.setPixelSize(12)
        p.setFont(f)
        heading_width = p.fontMetrics().horizontalAdvance(heading)
        f.setPixelSize(14)
        f.setBold(True)
        p.setFont(f)
        metrics = p.fontMetrics()
        value_width = metrics.horizontalAdvance(value) + 2
        row_width = metrics.horizontalAdvance(name) + 16 + value_width
        w = min(limit.width(), 292, max(168, max(heading_width, row_width) + 24))
        h = 57
        x = point.x() + 14 if point.x() + w + 14 <= limit.right() else point.x() - w - 14
        y = point.y() - h - 12 if point.y() - h - 12 >= limit.top() else point.y() + 12
        self.rect = QRectF(
            max(limit.left(), min(x, limit.right() - w)),
            max(limit.top(), min(y, limit.bottom() - h)),
            w,
            h,
        )
        accent = QColor(color)
        p.setBrush(accent)
        p.setPen(QPen(QColor("#101e2c"), 2))
        p.drawEllipse(point, 5.5, 5.5)
        p.setPen(QPen(QColor("#f2f8ff"), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(point, 6, 6)
        p.setPen(QPen(accent, 1.1))
        p.setBrush(QColor(18, 42, 61, 249))
        p.drawRoundedRect(self.rect, 7, 7)
        row = self.rect.adjusted(11, 25, -11, -6)
        p.setPen(accent)
        short = metrics.elidedText(name, Qt.ElideMiddle, max(0, int(row.width() - value_width - 10)))
        p.drawText(row, Qt.AlignVCenter | Qt.AlignLeft, short)
        p.setPen(QColor("#ffffff"))
        p.drawText(row, Qt.AlignVCenter | Qt.AlignRight, value)
        f.setPixelSize(12)
        f.setBold(False)
        p.setFont(f)
        p.setPen(QColor("#cadbe9"))
        p.drawText(self.rect.adjusted(11, 5, -11, -32), Qt.AlignVCenter | Qt.AlignLeft, heading)
        p.restore()
