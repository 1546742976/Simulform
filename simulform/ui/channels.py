"""Search a large S matrix without scrolling through hundreds of legend buttons."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QLineEdit, QListWidget, QListWidgetItem

from .style import btn, glyph, label, layout, row


class Channels(QDialog):
    def __init__(self, parent, scope):
        super().__init__(parent)
        self.setWindowTitle("示波器通道")
        self.resize(425, min(530, self.screen().availableGeometry().height() - 65))
        body = layout(self, margin=15, spacing=10)
        self.filter = QLineEdit()
        self.filter.setClearButtonEnabled(True)
        self.filter.setPlaceholderText("搜索通道、幅值、相位或单位")
        self.filter.setAccessibleName("过滤通道")
        self.count = label("", "tag")
        row(body, glyph("scope", "teal", 21), label("选择显示通道", "title"), None, self.count)
        body.addWidget(self.filter)
        self.list = QListWidget()
        self.list.setAccessibleName("可选通道")
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.items = {}
        for key, (_, unit) in scope.curves.items():
            item = QListWidgetItem(key + "     " + unit)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if key in scope.selected else Qt.Unchecked)
            self.items[key] = item
            self.list.addItem(item)
        self.default = set(scope.capture.info.get("visible", list(self.items)[:8]))
        self.list.itemChanged.connect(self.counter)
        self.filter.textChanged.connect(self.search)
        body.addWidget(self.list, 1)
        row(
            body,
            btn("默认", fn=lambda: self.set_checks("default"), style="mini"),
            btn("选中匹配", fn=lambda: self.set_checks("found"), style="mini"),
            btn("清空", fn=lambda: self.set_checks("none"), style="mini"),
            None,
            btn("取消", fn=self.reject, style="flat"),
            btn("应用", "check", self.accept, "primary"),
        )
        self.counter()
        self.filter.setFocus()

    def selected(self):
        return [k for k, v in self.items.items() if v.checkState() == Qt.Checked]

    def counter(self):
        self.count.setText(f"{len(self.selected())} / {len(self.items)}")

    def search(self):
        words = self.filter.text().lower().split()
        for item in self.items.values():
            item.setHidden(any(w not in item.text().lower() for w in words))

    def set_checks(self, mode):
        self.list.blockSignals(True)
        for k, v in self.items.items():
            if mode == "found" and v.isHidden():
                continue
            checked = mode == "found" or mode == "default" and k in self.default
            v.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.list.blockSignals(False)
        self.counter()
