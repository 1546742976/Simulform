"""Owner-drawn native rows with keyboard operation and independent layer visibility."""

from functools import lru_cache

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QStyle, QStyledItemDelegate

from .style import colors, icon


@lru_cache(maxsize=128)
def glyph(code, tint, size):
    return icon(code, tint).pixmap(size, size)


class NavRow(QStyledItemDelegate):
    def __init__(self, parent, layer=False):
        super().__init__(parent)
        self.layer = layer
        self.eye_clicked = False

    def sizeHint(self, opt, index):
        return QSize(125, 34 if self.layer else 30)

    def editorEvent(self, event, model, opt, index):
        if self.layer and event.type() == QEvent.MouseButtonRelease:
            self.eye_clicked = event.position().x() >= opt.rect.right() - 30
            if self.eye_clicked and event.button() == Qt.LeftButton:
                old = index.data(Qt.CheckStateRole)
                state = Qt.Unchecked if old == Qt.Checked.value else Qt.Checked
                return model.setData(index, state.value, Qt.CheckStateRole)
        if self.layer and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space:
            state = Qt.Unchecked if index.data(Qt.CheckStateRole) == Qt.Checked.value else Qt.Checked
            return model.setData(index, state.value, Qt.CheckStateRole)
        return False

    def paint(self, p, opt, index):
        p.save()
        c = colors()
        r = opt.rect.adjusted(1, 1, -2, -1)
        selected = bool(opt.state & QStyle.State_Selected)
        hovered = bool(opt.state & QStyle.State_MouseOver)
        focus = bool(opt.state & QStyle.State_HasFocus)
        p.setRenderHint(p.RenderHint.Antialiasing)
        p.setPen(QColor(c["focus"]) if focus else Qt.NoPen)
        p.setBrush(QColor(c["mark" if selected else "hover" if hovered else "base"]))
        p.drawRoundedRect(r, 5, 5)
        mid = r.center().y()
        x = r.left() + 9
        font = opt.font
        font.setPixelSize(13)
        if self.layer:
            on = index.data(Qt.CheckStateRole) == Qt.Checked.value
            tint = index.data(Qt.UserRole)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(tint))
            p.drawRoundedRect(QRect(x, mid - 5, 12, 12), 3, 3)
            p.drawPixmap(
                r.right() - 24,
                mid - 7,
                glyph("eye" if on else "eyeoff", c["teal" if on else "disabled"], 16),
            )
            x += 23
            right = 32
            title = index.data(Qt.DisplayRole)
            color = "ink" if on else "muted"
        else:
            kind, _key = index.data(Qt.UserRole)
            count, code, tone = index.data(Qt.UserRole + 1)
            p.drawPixmap(x - 1, mid - 7, glyph(code, c[tone], 16))
            x += 23
            title = index.data(Qt.DisplayRole)
            right = 10
            if kind == "net":
                right = 40
                p.setPen(QColor(c["quiet"]))
                font.setPixelSize(11)
                p.setFont(font)
                p.drawText(r.adjusted(0, 0, -10, 0), Qt.AlignVCenter | Qt.AlignRight, str(count))
                font.setPixelSize(13)
            color = "ink"
        if selected:
            font.setBold(True)
            color = "markink"
        p.setFont(font)
        p.setPen(QColor(c[color]))
        text = QRect(x, r.top(), max(1, r.right() - right - x), r.height())
        p.drawText(
            text,
            Qt.AlignVCenter | Qt.AlignLeft,
            p.fontMetrics().elidedText(title, Qt.ElideRight, text.width()),
        )
        p.restore()


class DropRow(QStyledItemDelegate):
    """Chart relative loop drops without changing the sortable numeric values."""

    def paint(self, p, opt, index):
        super().paint(p, opt, index)
        ratio = index.data(Qt.UserRole)
        if ratio is None or ratio <= 0 or opt.rect.width() < 85:
            return
        p.save()
        r = opt.rect.adjusted(14, 0, -14, -3)
        r.setTop(r.bottom() - 2)
        fg = QColor(colors()["teal"])
        fg.setAlpha(168)
        r.setWidth(max(2, round(r.width() * ratio)))
        p.fillRect(r, fg)
        p.restore()
