"""Responsive board controls for docked and canvas-focused layouts."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QComboBox, QFrame, QLabel, QSizePolicy, QWidget

from .style import btn, divider, layout, pane


class ElidedLabel(QLabel):
    """Never expand a window to fit a long file name or a status message."""

    def __init__(self, name="sub"):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(name)
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(self.palette().color(QPalette.WindowText))
        p.drawText(
            self.rect(),
            Qt.AlignVCenter | Qt.AlignLeft,
            self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width()),
        )
        p.end()


class BoardTools(QFrame):
    modeChanged = Signal(str)
    dockChanged = Signal(str)
    toggleFocus = Signal()

    def __init__(self, view):
        super().__init__()
        self.setObjectName("strip")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(49)
        self.setMinimumWidth(332)
        self.view = view
        h = layout(self, row=True, margin=(8, 6, 8, 6), spacing=4)
        self.left = btn(
            "", "left", lambda: self.dockChanged.emit("nav"), "tool", "显示或收起图层与网络  Ctrl+1", 18
        )
        h.addWidget(self.left)
        self.group = pane("segment")
        g = layout(self.group, row=True, margin=3, spacing=2)
        h.addWidget(self.group)
        self.combo = QComboBox()
        self.combo.setAccessibleName("板图显示模式")
        self.combo.setMinimumWidth(100)
        self.combo.hide()
        h.addWidget(self.combo)
        self.modes = {}
        for key, name, tip in [
            ("", "板图", "查看板图与元件"),
            ("volts", "电位", "相对电源回流端的电位"),
            ("drop", "压降", "至供电或回流端的电位变化幅值"),
            ("density", "电流密度", "电流方向与电流密度"),
            ("loss", "损耗", "单位面积的铜损"),
            ("temp", "温度", "等效稳态板温"),
            ("rise", "温升", "相对于环境的温升"),
        ]:
            w = btn(name, fn=lambda k=key: self.modeChanged.emit(k), style="mode", tip=tip)
            w.setCheckable(True)
            self.modes[key] = w
            g.addWidget(w)
            self.combo.addItem(name, key)
        self.combo.currentIndexChanged.connect(lambda i: self.modeChanged.emit(self.combo.itemData(i)))
        h.addStretch()
        self.zoom_text = btn("100%", fn=view.fit, style="mini", tip="重置为整板大小")
        self.zoom_text.setMinimumWidth(49)
        self.zoom_text.setFocusPolicy(Qt.TabFocus)
        self.flip = btn("", "flip", view.flip, "tool", "翻面  B", 17)
        self.flip.setCheckable(True)
        self.tags = btn("", "tag", self.toggle_tags, "tool", "端子电压标注  T", 17)
        self.tags.setCheckable(True)
        self.tags.setChecked(True)
        self.zoom_group = QWidget()
        z = layout(self.zoom_group, row=True, spacing=0)
        z.addWidget(btn("", "minus", lambda: view.zoom(1 / 1.3), "tool", "缩小", 16))
        z.addWidget(self.zoom_text)
        z.addWidget(btn("", "plus", lambda: view.zoom(1.3), "tool", "放大", 16))
        h.addWidget(self.zoom_group)
        h.addWidget(btn("", "fit", view.fit, "tool", "适应窗口  F", 17))
        h.addWidget(self.flip)
        h.addWidget(self.tags)
        h.addWidget(divider(True))
        self.bottom = btn(
            "", "bottom", lambda: self.dockChanged.emit("result"), "tool", "显示或收起结果  Ctrl+2", 17
        )
        self.right = btn(
            "", "right", lambda: self.dockChanged.emit("editor"), "tool", "显示或收起工况  Ctrl+3", 17
        )
        self.full = btn("", "expand", self.toggleFocus.emit, "tool", "专注板图  F11", 17)
        self.full.setCheckable(True)
        for b in (self.bottom, self.right, self.full):
            h.addWidget(b)
        view.zoomChanged.connect(lambda n: self.zoom_text.setText(f"{n}%"))

    def toggle_tags(self):
        self.view.tags = self.tags.isChecked()
        self.view.update()

    def sync(self, kind, run):
        with QSignalBlocker(self.combo):
            for i, (key, w) in enumerate(self.modes.items()):
                enabled = not key or bool(run and (key not in ("temp", "rise") or run.meta["heat"]))
                w.setChecked(key == kind)
                w.setEnabled(enabled)
                self.combo.model().item(i).setEnabled(enabled)
                if kind == key:
                    self.combo.setCurrentIndex(i)
        self.tags.setEnabled(bool(run))

    def resizeEvent(self, event):
        width = event.size().width()
        compact = width < self.group.sizeHint().width() + 345
        self.combo.setVisible(compact)
        self.group.setVisible(not compact)
        self.zoom_group.setVisible(width >= 518)
        self.full.setVisible(width >= 390)
        super().resizeEvent(event)
