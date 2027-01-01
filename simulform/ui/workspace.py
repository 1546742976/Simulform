"""Responsive board controls for docked and canvas-focused layouts."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QComboBox, QFrame, QLabel, QMenu, QSizePolicy, QWidget

from .style import btn, divider, layout


class ElidedLabel(QLabel):
    """Never expand a window to fit a long file name or a status message."""

    def __init__(self, name="sub"):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(name)
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def display_text(self):
        return self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width())

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(self.palette().color(QPalette.WindowText))
        p.drawText(
            self.rect(),
            Qt.AlignVCenter | Qt.AlignLeft,
            self.display_text(),
        )
        p.end()


class BoardStats(ElidedLabel):
    """Show only complete measurements. Keep all metadata in the tooltip and import check."""

    def set_parts(self, *parts):
        self.parts = parts
        self.setText("   ·   ".join(parts))
        self.setToolTip(self.text())

    def display_text(self):
        parts = getattr(self, "parts", ())
        for count in range(len(parts), 0, -1):
            text = "   ·   ".join(parts[:count])
            if self.fontMetrics().horizontalAdvance(text) <= self.width():
                return text
        return parts[1] if len(parts) > 1 else ""


class BoardTools(QFrame):
    modeChanged = Signal(str)
    dockChanged = Signal(str)
    toggleFocus = Signal()
    restoreRequested = Signal()
    layoutRequested = Signal()
    waveRequested = Signal()

    def __init__(self, view):
        super().__init__()
        self.setObjectName("strip")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(40)
        self.setMinimumWidth(332)
        self.view = view
        h = layout(self, row=True, margin=(8, 3, 8, 3), spacing=4)
        self.shortcuts = {}
        self.nav_divider = divider(True)
        self.nav_divider.setFixedHeight(18)
        self.add_panel(h, "nav", "图层与网络", "layers", "Ctrl+1")
        h.addWidget(self.nav_divider)
        self.group = QWidget()
        g = layout(self.group, row=True, spacing=2)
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
        self.zoom_group = QWidget()
        z = layout(self.zoom_group, row=True, spacing=0)
        self.minus = btn("", "minus", lambda: view.zoom(1 / 1.3), "tool", "缩小", 16)
        self.plus = btn("", "plus", lambda: view.zoom(1.3), "tool", "放大", 16)
        z.addWidget(self.minus)
        z.addWidget(self.zoom_text)
        z.addWidget(self.plus)
        h.addWidget(self.zoom_group)
        h.addWidget(self.flip)
        self.zoom_divider = line = divider(True)
        line.setFixedHeight(18)
        h.addWidget(line)
        self.waves = btn("联动波形", "scope", self.waveRequested.emit, "tool", "板图与波形同屏  Ctrl+4")
        self.waves.setCheckable(True)
        h.addWidget(self.waves)
        self.add_panel(h, "result", "计算结果", "bottom", "Ctrl+2")
        self.add_panel(h, "editor", "工况设置", "tune", "Ctrl+3")
        self.views = btn("视图", style="flat", tip="选择面板、缩放与电压标注")
        menu = QMenu(self.views)
        self.views.setMenu(menu)
        self.panels = {}
        for name, title in (
            ("nav", "图层与网络\tCtrl+1"),
            ("result", "计算结果\tCtrl+2"),
            ("editor", "工况设置\tCtrl+3"),
        ):
            action = menu.addAction(title, lambda checked=False, k=name: self.dockChanged.emit(k))
            action.setCheckable(True)
            self.panels[name] = action
        self.wave_action = menu.addAction("板图与波形同屏\tCtrl+4", self.waveRequested.emit)
        self.wave_action.setCheckable(True)
        menu.addSeparator()
        self.tags = menu.addAction("端子电压标注\tT")
        self.tags.setCheckable(True)
        self.tags.setChecked(view.tags)
        self.tags.toggled.connect(self.toggle_tags)
        menu.addAction("适应窗口\tF", view.fit)
        menu.addAction("放大", self.plus.click)
        menu.addAction("缩小", self.minus.click)
        menu.addAction("翻面\tB", view.flip)
        menu.addSeparator()
        self.focus_action = menu.addAction("专注板图\tF11", self.toggleFocus.emit)
        self.focus_action.setCheckable(True)
        self.layout_action = menu.addAction("完整布局", self.layoutRequested.emit)
        menu.addAction("恢复默认布局", self.restoreRequested.emit)
        h.addWidget(self.views)
        self.full = btn("", "expand", self.toggleFocus.emit, "tool", "专注板图  F11", 17)
        self.full.setCheckable(True)
        h.addWidget(self.full)
        view.zoomChanged.connect(lambda n: self.zoom_text.setText(f"{n}%"))

    def add_panel(self, line, key, title, icon, shortcut):
        button = btn(title, icon, lambda: self.dockChanged.emit(key), "tool", f"{title}  {shortcut}")
        button.setCheckable(True)
        line.addWidget(button)
        self.shortcuts[key] = button

    def sync_panels(self, panels, focused, compact):
        for name, action in self.panels.items():
            action.setChecked(not panels[name].isHidden())
            self.shortcuts[name].setChecked(action.isChecked())
        self.full.setChecked(focused)
        self.focus_action.setChecked(focused)
        self.layout_action.setText("完整布局" if compact else "精简布局")

    def toggle_tags(self):
        self.view.tags = self.tags.isChecked()
        self.view.update()

    def sync_wave(self, visible):
        self.waves.setChecked(visible)
        self.wave_action.setChecked(visible)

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
        for key, long, short in (
            ("nav", "图层与网络", "图层"),
            ("result", "计算结果", "结果"),
            ("editor", "工况设置", "工况"),
        ):
            button = self.shortcuts[key]
            button.setText(long if width >= 1040 else short if width >= 596 else "")
        # A panel must keep its own close button when opening it narrows the board.
        self.waves.setText("联动波形" if width >= 1040 else "波形" if width >= 596 else "")
        self.waves.setVisible(width >= 387)
        self.zoom_group.setVisible(width >= 460)
        self.zoom_divider.setVisible(width >= 460)
        self.flip.setVisible(width >= 495)
        compact = width < self.group.sizeHint().width() + (664 if width >= 1040 else 550)
        self.combo.setVisible(compact)
        self.group.setVisible(not compact)
        self.plus.setVisible(width >= 572)
        self.minus.setVisible(width >= 572)
        self.full.setVisible(width >= 425)
        super().resizeEvent(event)
