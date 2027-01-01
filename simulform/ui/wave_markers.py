"""Board-space waveform anchors with screen-space leaders and numbered badges."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen, qGray


@dataclass(frozen=True)
class Marker:
    number: int | str
    anchor: QPointF
    badge: QRectF
    color: QColor
    active: bool


def _offsets():
    # Fan out adjacent pads before extending leaders farther from their anchors.
    yield from ((1, -1), (-1, 1), (-1, -1), (1, 1), (1, 0), (-1, 0), (0, -1), (0, 1))
    for radius in range(2, 5):
        for n in range(-radius + 1, radius):
            yield from ((radius, n), (-radius, n), (n, radius), (n, -radius))


def _badge(anchor, width, area, occupied):
    box = QRectF(0, 0, width, 22)

    def fits():
        return area.contains(box) and not any(box.intersects(r) for r in occupied)

    for i, j in _offsets():
        box.moveCenter(anchor + QPointF(i * 28, j * 28))
        if fits():
            return box
    # More room may only be available horizontally on a compact split view.
    best, distance = None, float("inf")
    for y in range(int(area.top()), int(area.bottom()) - 21, 27):
        for x in range(int(area.left()), int(area.right()) - width + 1, width + 5):
            box.moveTo(x, y)
            d = (box.center() - anchor).manhattanLength()
            if d < distance and fits():
                best, distance = QRectF(box), d
    return best


def layout_markers(bounds, transform, visible, markers, caption):
    """Keep labels inside the viewport and clear of all visible probe tips."""
    area = QRectF(bounds)
    points = []
    occupied = [caption]
    for number, xy, layer, color, active in markers:
        if layer not in visible:
            continue
        anchor = transform.map(QPointF(*xy))
        if not area.contains(anchor):
            continue
        points.append((number, anchor, QColor(color), active))
        occupied.append(QRectF(anchor.x() - 8, anchor.y() - 8, 16, 16))
    safe = area.adjusted(5, 5, -5, -35)
    labels = []
    for number, anchor, tint, active in points:
        width = max(22, len(str(number)) * 10 + 12)
        badge = _badge(anchor, width, safe, occupied)
        if badge is not None:
            occupied.append(badge.adjusted(-4, -4, 4, 4))
            labels.append(Marker(number, anchor, badge, tint, active))
    return labels


def paint_markers(p, bounds, transform, visible, markers, caption):
    labels = layout_markers(bounds, transform, visible, markers, caption)
    if not labels:
        return
    p.save()
    dark = QColor("#081827")
    light = QColor("#f4fbff")
    font = p.font()
    font.setPixelSize(12)
    font.setBold(True)
    p.setFont(font)
    # Leaders go under every tip and label, including coincident measurements.
    for mark in labels:
        p.setPen(QPen(dark, 4))
        p.drawLine(mark.anchor, mark.badge.center())
        p.setPen(QPen(mark.color, 2 if mark.active else 1.5))
        p.drawLine(mark.anchor, mark.badge.center())
    for mark in sorted(labels, key=lambda item: item.active):
        tip = 5 if mark.active else 4
        p.setPen(QPen(dark, 2))
        p.setBrush(mark.color)
        p.drawEllipse(mark.anchor, tip, tip)
        p.setPen(Qt.NoPen)
        p.setBrush(dark)
        p.drawEllipse(mark.anchor, 1.8, 1.8)
        p.setPen(QPen(dark, 4))
        p.setBrush(mark.color if mark.active else dark)
        p.drawRoundedRect(mark.badge, 11, 11)
        p.setPen(QPen(light if mark.active else mark.color, 1.6))
        p.drawRoundedRect(mark.badge, 11, 11)
        p.setPen(dark if mark.active and qGray(mark.color.rgb()) > 130 else light)
        p.drawText(mark.badge, Qt.AlignCenter, str(mark.number))
    p.restore()
