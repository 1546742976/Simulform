"""A toolbar search field with an in-window popup that leaves the IME on the editor."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStyle,
    QStyledItemDelegate,
)

from .delegates import glyph
from .palette import colors
from .search import ranked
from .style import divider, icon, label, layout, row, state
from .workspace import ElidedLabel

ROW = 36


class FeatureRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(260, ROW)

    def paint(self, p, option, index):
        p.save()
        c = colors()
        r = option.rect.adjusted(1, 1, -2, -1)
        active = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        code, suffix, blocked = index.data(Qt.UserRole)
        p.setRenderHint(p.RenderHint.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c["mark" if active else "hover" if hover else "base"]))
        p.drawRoundedRect(r, 6, 6)
        tint = "quiet" if blocked else "markink" if active else "teal"
        p.drawPixmap(r.left() + 10, r.center().y() - 8, glyph(code, c[tint], 17))
        font = option.font
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QColor(c["markink" if active else "muted"]))
        p.drawText(r.adjusted(0, 0, -11, 0), Qt.AlignVCenter | Qt.AlignRight, suffix)
        box = r.adjusted(37, 0, -30 - p.fontMetrics().horizontalAdvance(suffix), 0)
        font.setPixelSize(13)
        font.setBold(active)
        p.setFont(font)
        p.setPen(QColor(c["muted" if blocked else "markink" if active else "ink"]))
        title = p.fontMetrics().elidedText(index.data(), Qt.ElideRight, box.width())
        p.drawText(box, Qt.AlignVCenter | Qt.AlignLeft, title)
        p.restore()


class QuickFind(QLineEdit):
    def __init__(self, owner, source, *, host=None, return_to=None, locations=None):
        super().__init__()
        self.owner = owner
        self.source = source
        self.return_to = return_to or (lambda: owner.view)
        self.locations = locations
        self.entries = []
        self.matches = []
        self.setObjectName("search")
        self.setAccessibleName("功能速查")
        self.setPlaceholderText("功能速查")
        self.setToolTip("模糊搜索功能、参数和实验，也可输入元件、焊盘或网络全名  Ctrl+P")
        self.setMaxLength(100)
        self.setClearButtonEnabled(True)
        self.lens = self.addAction(icon("search", colors()["quiet"]), QLineEdit.LeadingPosition)
        self.hint = label("Ctrl+P", "keyCap")
        self.hint.setParent(self)
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hint.adjustSize()
        self.popup = QFrame(host if host is not None else owner.centralWidget())
        self.popup.setObjectName("featureList")
        self.popup.hide()
        shadow = QGraphicsDropShadowEffect(self.popup)
        shadow.setOffset(0, 5)
        shadow.setBlurRadius(22)
        shadow.setColor(QColor(15, 32, 48, 52))
        self.popup.setGraphicsEffect(shadow)
        body = layout(self.popup, margin=(8, 8, 8, 7), spacing=5)
        self.count = label("", "tag")
        header = row(body, self.count, None, label("↑ ↓ 选择     Enter 打开     Esc 退出", "sub"))
        header.setContentsMargins(4, 0, 6, 0)
        self.items = QListWidget()
        self.items.setAccessibleName("功能速查结果")
        self.items.setItemDelegate(FeatureRow(self.items))
        self.items.setUniformItemSizes(True)
        self.items.setFocusPolicy(Qt.NoFocus)
        self.items.setMouseTracking(True)
        self.items.setCursor(Qt.PointingHandCursor)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body.addWidget(self.items)
        self.empty = label("没有匹配的功能，试试「压降」「串口」或「I2C」。", "sub")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setFixedHeight(57)
        body.addWidget(self.empty)
        body.addWidget(divider())
        self.detail = ElidedLabel()
        self.detail.setMargin(4)
        body.addWidget(self.detail)
        self.items.currentRowChanged.connect(self.describe)
        self.items.itemClicked.connect(self.choose)
        self.returnPressed.connect(self.choose)
        self.textChanged.connect(self.update_matches)

    def recolor(self):
        self.lens.setIcon(icon("search", colors()["quiet"]))
        self.items.viewport().update()

    def begin(self, text=None):
        self.setFocus(Qt.ShortcutFocusReason)
        if text is not None:
            self.setText(text)
        self.selectAll()
        # After leaving Help, window activation can arrive after setFocus().
        self.entries = self.source()
        self.update_matches()

    def reload(self):
        if self.hasFocus():
            self.entries = self.source()
            self.update_matches(keep_row=True)

    def update_matches(self, text=None, *, keep_row=False):
        self.update_hint()
        if not self.entries:
            return
        term = self.text().strip()
        index = self.items.currentRow()
        previous = self.matches[index] if keep_row and 0 <= index < len(self.matches) else None
        self.matches = ranked(term, self.entries)
        if term and self.locations:
            # Keep keyboard shortcuts ahead of similarly named board objects (e.g. fuse F1).
            first = int(bool(self.matches) and self.matches[0].shortcut.casefold() == term.casefold())
            self.matches[first:first] = self.locations(term)
        n = len(self.matches)
        self.count.setText(f"{n} 项匹配" if term else f"功能与实验  ·  {n}")
        self.items.clear()
        for hit in self.matches:
            item = QListWidgetItem(hit.title)
            suffix = hit.group + ("    " + hit.shortcut if hit.shortcut else "")
            if hit.blocked:
                suffix = hit.group + "    暂不可用"
            item.setData(Qt.UserRole, (hit.icon, suffix, bool(hit.blocked)))
            item.setData(Qt.AccessibleDescriptionRole, suffix + " " + (hit.blocked or hit.summary))
            self.items.addItem(item)
        self.items.setVisible(bool(n))
        self.empty.setVisible(not n)
        # Finishing a job updates availability. Do not move Enter to a different command.
        if (
            previous is None
            or index >= n
            or (previous.title, previous.group) != (self.matches[index].title, self.matches[index].group)
        ):
            index = 0 if n else -1
        self.items.setCurrentRow(index)
        if index > 0:
            self.items.scrollToItem(self.items.currentItem())
        else:
            self.items.scrollToTop()
        self.describe(self.items.currentRow())
        self.reposition()
        if not self.popup.isVisible():
            self.popup.show()
            self.popup.raise_()
            QApplication.instance().installEventFilter(self)

    def describe(self, index):
        hit = self.matches[index] if 0 <= index < len(self.matches) else None
        blocked = hit and hit.blocked
        state(self.detail, "blocked", bool(blocked))
        info = (blocked or hit.summary) if hit else "清空搜索框可浏览全部功能。"
        self.detail.setText(info)
        self.detail.setToolTip(info)
        self.setAccessibleDescription((hit.title + "，" if hit else "没有匹配项，") + info)

    def choose(self, item=None):
        index = self.items.row(item) if item is not None else self.items.currentRow()
        if not self.popup.isVisible() or not 0 <= index < len(self.matches):
            return
        hit = self.matches[index]
        if hit.blocked:
            self.describe(index)
            return
        self.dismiss()
        hit.action()

    def dismiss(self):
        self.hide_list()
        self.clear()
        self.return_to().setFocus(Qt.OtherFocusReason)

    def hide_list(self):
        QApplication.instance().removeEventFilter(self)
        self.popup.hide()
        self.entries = []
        self.matches = []
        self.setAccessibleDescription("")

    def reposition(self):
        if not self.entries:
            return
        host = self.popup.parentWidget()
        here = self.mapTo(host, QPoint(0, self.height() + 6))
        width = min(460, host.width() - 20)
        x = max(10, min(here.x(), host.width() - width - 10))
        height = host.height() - here.y() - 12
        rows = min(len(self.matches), 9, max(1, (height - 100) // ROW))
        self.items.setFixedHeight(ROW * rows)
        self.popup.layout().activate()
        self.popup.setGeometry(x, here.y(), width, self.popup.sizeHint().height())

    def update_hint(self):
        # Input methods can paint pre-edit text before textChanged is emitted.
        self.hint.setVisible(self.width() >= 160 and not self.text() and not self.hasFocus())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.hint.move(self.width() - self.hint.width() - 7, (self.height() - self.hint.height()) // 2)
        self.update_hint()
        self.reposition()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.reposition()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.hint.hide()
        if event.reason() in (Qt.MouseFocusReason, Qt.TabFocusReason, Qt.BacktabFocusReason):
            self.reload()

    def focusOutEvent(self, event):
        if event.reason() != Qt.PopupFocusReason:
            self.hide_list()
            self.clear()
        super().focusOutEvent(event)
        self.update_hint()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if not self.popup.isVisible() and event.button() == Qt.LeftButton:
            self.reload()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress:
            if isinstance(obj, QMenu) and obj.parentWidget() is self:
                return False
            p = event.globalPosition().toPoint()
            if not self.rect().contains(self.mapFromGlobal(p)) and not self.popup.rect().contains(
                self.popup.mapFromGlobal(p)
            ):
                self.dismiss()
        return super().eventFilter(obj, event)

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and event.key() == Qt.Key_Escape:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self.dismiss()
            return
        if not self.popup.isVisible():
            self.reload()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.choose()
            return
        if key in (Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp):
            if self.matches:
                step = 1 if key in (Qt.Key_Down, Qt.Key_Up) else self.items.height() // ROW
                if key in (Qt.Key_Up, Qt.Key_PageUp):
                    step = -step
                self.items.setCurrentRow((self.items.currentRow() + step) % len(self.matches))
            return
        super().keyPressEvent(event)
