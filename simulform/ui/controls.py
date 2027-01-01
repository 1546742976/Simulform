"""Operating-condition editor with direct board picking and named pad groups."""

from PySide6.QtCore import QEvent, QLocale, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
)

from ..board import Pad
from ..scenario import Load, Scenario
from .dialogs import Options, Pins
from .inspector import Readings
from .style import btn, divider, glyph, label, layout, pane, row, set_glyph


class _QuantityText(QLineEdit):
    """Only the unfocused preview may be abbreviated, never the editable value."""

    def paintEvent(self, event):
        width = self.width() - 4
        metrics = self.fontMetrics()
        if self.hasFocus() or metrics.horizontalAdvance(self.text()) <= width:
            super().paintEvent(event)
            return
        spin = self.parentWidget()
        locale = self.locale()
        locale.setNumberOptions(locale.numberOptions() | QLocale.OmitGroupSeparator)
        for digits in range(9, 0, -1):
            value = locale.toString(spin.value(), "g", digits)
            text = "≈" + value + spin.suffix()
            if metrics.horizontalAdvance(text) <= width:
                break
        with QPainter(self) as painter:
            painter.setPen(self.palette().text().color())
            painter.drawText(self.rect().adjusted(2, 0, -2, 0), Qt.AlignRight | Qt.AlignVCenter, text)


class _Quantity(QDoubleSpinBox):
    def __init__(self, unit, minimum, initial):
        super().__init__()
        self.setLineEdit(_QuantityText())
        # QDoubleSpinBox rounds the stored number to decimals on setValue().
        # Use Qt's full range and format only the digits needed to round-trip.
        self.setDecimals(323)
        self.setRange(minimum, 1.0e5)
        self.setSingleStep(0.1)
        self.setAlignment(Qt.AlignRight)
        self.setSuffix("  " + unit)
        self.setMinimumWidth(106)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.textChanged.connect(self.lineEdit().setToolTip)
        self.setValue(initial)
        self.lineEdit().setToolTip(self.text())

    def textFromValue(self, value):
        locale = self.locale()
        locale.setNumberOptions(locale.numberOptions() | QLocale.OmitGroupSeparator)
        return locale.toString(value, "f", QLocale.FloatingPointShortest)


class Editor(QFrame):
    changed = Signal()
    selected = Signal(int)
    reordered = Signal()
    hint = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("pane")
        self.setMinimumWidth(298)
        self.setMaximumWidth(420)
        self.project = None
        self.active = False
        self.picking = None
        self.pin_widgets = {}
        main = layout(self, spacing=0)
        title = layout(margin=(16, 10, 16, 10), spacing=7)
        main.addLayout(title)
        self.status = label("就绪", "state")
        self.status.setAccessibleName("当前计算状态")
        row(title, glyph("tune", "teal", 18), label("工况设置", "title"), None, self.status)
        self.cases = QComboBox()
        self.cases.setMinimumContentsLength(5)
        self.cases.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cases.setAccessibleName("选择工况")
        self.cases.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.cases.currentIndexChanged.connect(self.switch_case)
        self.cases.currentTextChanged.connect(self.cases.setToolTip)
        self.case_more = self.more("工况", self.rename, self.remove_case)
        row(
            title,
            (self.cases, 1),
            btn("复制", fn=self.duplicate, style="tool", tip="复制当前工况"),
            self.case_more,
            spacing=4,
        )
        self.scroll = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = pane()
        self.body_layout = l = layout(body, margin=(16, 0, 16, 8), spacing=8)
        scroll.setWidget(body)
        main.addWidget(scroll, 1)
        self.readings = Readings()
        l.addWidget(self.readings)
        l.addSpacing(2)
        self.loads = QComboBox()
        self.loads.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.loads.setMinimumContentsLength(4)
        self.loads.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.loads.setAccessibleName("选择负载")
        self.loads.currentTextChanged.connect(self.loads.setToolTip)
        self.load_more = self.more("负载", self.rename_load, self.remove_load)
        row(
            l,
            label("负载", "heading"),
            (self.loads, 1),
            btn("新增", fn=self.add_load, style="tool", tip="增加负载"),
            self.load_more,
            spacing=4,
        )
        self.volt = _Quantity("V", 0.0001, 5.0)
        self.volt.setAccessibleName("电源电压，伏")
        self.amps = _Quantity("A", 0.0, 0.0)
        self.amps.setToolTip("所选支路的恒流负载")
        self.amps.setAccessibleName("负载电流，安")
        inputs = layout(row=True, spacing=10)
        for name, box in (("电源电压", self.volt), ("负载电流", self.amps)):
            field = layout(spacing=3)
            caption = label(name, "sub")
            caption.setBuddy(box)
            field.addWidget(caption)
            field.addWidget(box)
            inputs.addLayout(field, 1)
        l.addLayout(inputs)
        l.addWidget(divider())
        self.wiring = pane()
        self.wiring_toggle = btn("端子连接", "chevron", style="fold", tip="展开或收起电源与负载焊盘")
        self.wiring_toggle.setCheckable(True)
        self.wiring_toggle.setChecked(True)
        self.wiring_toggle.toggled.connect(self.show_wiring)
        self.wiring_preference = None
        self.wiring_toggle.clicked.connect(self.remember_wiring)
        self.method = QComboBox()
        self.method.addItems(["同组等电位", "按引脚均分"])
        self.method.setAccessibleName("多脚分流方式")
        self.method.setToolTip("同一负载连接多个焊盘时的电流分配方式")
        row(l, self.wiring_toggle, None, label("分流", "sub"), self.method)
        pins = layout(self.wiring, spacing=5)
        self.pin_row(pins, "source", "positive", "正端")
        self.pin_row(pins, "source", "negative", "回流")
        self.pin_row(pins, "load", "positive", "正端")
        self.pin_row(pins, "load", "negative", "回流")
        self.note = label("", "sub", True)
        pins.addWidget(self.note)
        l.addWidget(self.wiring)
        l.addWidget(divider())
        self.precision = QComboBox()
        self.precision.setAccessibleName("仿真精度")
        self.precision.addItems(["快速估算", "精确仿真"])
        self.thermal = QCheckBox("稳态温升")
        row(l, self.precision, None, self.thermal)
        self.details = btn(
            "层叠、散热、串联器件与测点", "gear", self.options, "", "编辑层叠和散热参数、串联器件与测点"
        )
        l.addWidget(self.details)
        l.addStretch()
        foot = layout(margin=(16, 8, 16, 9))
        main.addLayout(foot)
        main.insertWidget(main.count() - 1, divider())
        self.run = btn("运行当前工况    F5", "play", style="secondary", tip="只运行选中的工况  F5")
        foot.addWidget(self.run)
        # Shortcuts and close events can read the scenario before focus leaves
        # the spin box. Keep each valid edit attached to its current case.
        self.volt.setKeyboardTracking(True)
        self.amps.setKeyboardTracking(True)
        self.volt.valueChanged.connect(self.update_values)
        self.amps.valueChanged.connect(self.update_values)
        self.loads.currentIndexChanged.connect(self.switch_load)
        self.method.currentIndexChanged.connect(self.update_values)
        self.precision.currentIndexChanged.connect(self.update_values)
        self.thermal.toggled.connect(self.update_values)

    def more(self, name, rename, remove):
        button = btn("更多", style="tool", tip=f"更多{name}操作")
        menu = QMenu(button)
        menu.addAction(f"重命名{name}…", rename)
        menu.addSeparator()
        menu.addAction(f"删除当前{name}", remove)
        button.setMenu(menu)
        return button

    def show_wiring(self, visible):
        if not visible and self.picking:
            self.cancel_pick()
        self.wiring.setVisible(visible)
        set_glyph(self.wiring_toggle, "chevron" if visible else "disclosure")
        self.wiring_toggle.setAccessibleName("收起端子连接" if visible else "展开端子连接")

    def remember_wiring(self, visible):
        self.wiring_preference = visible

    def wiring_complete(self):
        return all(getattr(self.target(mode), side) for mode, side in self.pin_widgets)

    def fit_wiring(self):
        # Collapse only pre-wired examples on short displays. Imported boards need a visible pin check.
        if not self.project or self.picking or self.wiring_preference is not None:
            return
        preset = not self.project.board.source and self.wiring_complete()
        self.wiring_toggle.setChecked(self.height() >= 610 or not preset)

    def resizeEvent(self, event):
        height = event.size().height()
        compact = height < 658
        self.fit_wiring()
        self.readings.adapt(compact)
        self.body_layout.setSpacing(4 if compact else 6 if height < 736 else 10)
        self.note.setVisible(not compact or bool(self.picking))
        super().resizeEvent(event)

    def pin_row(self, l, mode, side, title):
        key = (mode, side)
        b = btn("选择焊盘", fn=lambda: self.choose(key), style="select")
        b.setMinimumWidth(55)
        b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        b.installEventFilter(self)
        aim = btn("", "pins", lambda: self.aim(key), "tool", "从板图点选" + title)
        aim.setCheckable(True)
        self.pin_widgets[key] = (b, aim)
        prefix = "电源" if mode == "source" else "负载"
        b.setAccessibleName("选择" + prefix + title + "焊盘")
        aim.setAccessibleName("在图上选取" + prefix + title)
        name = label(prefix + title, "sub")
        row(l, name, (b, 1), aim, spacing=6)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and obj.property("terminalText"):
            self.fit_pin(obj)
        return super().eventFilter(obj, event)

    @staticmethod
    def fit_pin(button):
        text = button.fontMetrics().elidedText(
            button.property("terminalText"), Qt.ElideRight, button.width() - 18
        )
        button.setText(text.replace("&", "&&"))

    def target(self, mode):
        return (
            self.project.case.source
            if mode == "source"
            else self.project.case.loads[self.loads.currentIndex()]
        )

    def choose(self, key):
        self.cancel_pick()
        mode, side = key
        obj = self.target(mode)
        name = ("电源" if mode == "source" else "负载") + ("正端" if side == "positive" else "回流")
        dialog = Pins(self, self.project.board, getattr(obj, side), name)
        try:
            if dialog.exec() == QDialog.Accepted:
                setattr(obj, side, tuple(sorted(dialog.selected)))
                self.update_pins()
                self.changed.emit()
        finally:
            dialog.deleteLater()

    def cancel_pick(self):
        self.picking = None
        for b, aim in self.pin_widgets.values():
            aim.setChecked(False)
        self.note.setText("点击端子多选，或用准星在板上取点。")
        self.note.setVisible(not self.readings.compact)

    def aim(self, key):
        enabled = self.pin_widgets[key][1].isChecked()
        self.cancel_pick()
        if enabled:
            self.picking = key
            self.note.show()
            self.pin_widgets[key][1].setChecked(True)
            self.note.setText("请在板图上单击一个焊盘。按 Esc 取消。")
            self.hint.emit(self.note.text())

    def pick(self, p):
        if not self.picking:
            return
        if not isinstance(p, Pad) or not p.net:
            self.hint.emit("请选择带网络的焊盘")
            return
        mode, side = self.picking
        setattr(self.target(mode), side, (p.ident,))
        self.cancel_pick()
        self.update_pins()
        self.changed.emit()

    def update_pins(self):
        b = self.project.board
        for (mode, side), (w, _) in self.pin_widgets.items():
            pins = getattr(self.target(mode), side)
            pads = [b.pad(i) for i in pins]
            txt = "选择焊盘"
            if pads:
                txt = (
                    pads[0].name
                    + (" +" + str(len(pads) - 1) if len(pads) > 1 else "")
                    + "  ·  "
                    + pads[0].net
                )
            w.setProperty("terminalText", txt)
            self.fit_pin(w)
            w.setToolTip("、".join(p.name + " / " + p.net for p in pads) or "选择一个或多个焊盘")

    def load(self, project):
        self.active = False
        if self.project is not project:
            self.wiring_preference = None
        self.project = project
        self.cases.clear()
        self.cases.addItems([c.name for c in project.cases])
        self.cases.setCurrentIndex(project.index)
        self.active = True
        self.switch_case(project.index)
        self.fit_wiring()

    def switch_case(self, index):
        if not self.active or index < 0:
            return
        self.active = False
        self.project.index = index
        c = self.project.case
        self.volt.setValue(c.source.volts)
        self.precision.setCurrentIndex(int(c.settings.precise))
        self.thermal.setChecked(c.settings.thermal)
        self.loads.clear()
        self.loads.addItems([q.name for q in c.loads])
        self.active = True
        self.switch_load(0)
        self.selected.emit(index)

    def switch_load(self, index):
        if not self.active or index < 0:
            return
        self.active = False
        self.cancel_pick()
        with QSignalBlocker(self.loads):
            self.loads.setCurrentIndex(index)
        q = self.project.case.loads[index]
        self.amps.setValue(q.amps)
        if not self.wiring_complete():
            self.wiring_toggle.setChecked(True)
        self.method.setCurrentIndex(int(q.distribution == "equal"))
        self.update_pins()
        self.active = True

    def update_values(self, value):
        if not self.active:
            return
        c = self.project.case
        # Editing one setting must never rewrite other values loaded from a file.
        widget = self.sender()
        if widget is self.volt:
            c.source.volts = value
        elif widget is self.amps:
            self.target("load").amps = value
        elif widget is self.precision:
            c.settings.precise = value == 1
        elif widget is self.thermal:
            c.settings.thermal = value
        elif widget is self.method:
            self.target("load").distribution = ["bonded", "equal"][value]
        self.changed.emit()

    def duplicate(self):
        p = self.project
        if len(p.cases) >= 100:
            self.hint.emit("每个工程最多保存 100 个工况")
            return
        c = Scenario.from_dict(p.case.data())
        c.name = c.name + " · 副本"
        while c.name in {q.name for q in p.cases}:
            c.name += " 2"
        p.index = len(p.cases)
        p.cases.append(c)
        self.load(p)
        self.changed.emit()

    def rename(self):
        text, ok = QInputDialog.getText(self, "工况名称", "名称", text=self.project.case.name)
        if ok and text.strip() and text.strip() != self.project.case.name:
            if text.strip() in {c.name for c in self.project.cases}:
                QMessageBox.warning(self, "名称重复", "请使用不同的工况名")
                return
            self.project.case.name = text.strip()
            self.cases.setItemText(self.project.index, text.strip())
            self.changed.emit()

    def remove_case(self):
        p = self.project
        if len(p.cases) < 2:
            self.hint.emit("请保留至少一个工况")
            return
        p.cases.pop(p.index)
        p.index = min(len(p.cases) - 1, p.index)
        self.reordered.emit()
        self.load(p)
        self.changed.emit()

    def add_load(self):
        c = self.project.case
        name, ok = QInputDialog.getText(self, "增加负载", "负载名称", text=f"支路 {len(c.loads) + 1}")
        if ok and name.strip() and name.strip() not in {q.name for q in c.loads}:
            c.loads.append(Load(name.strip(), (), (), 0.0))
            self.loads.addItem(name.strip())
            self.loads.setCurrentIndex(len(c.loads) - 1)
            self.changed.emit()

    def rename_load(self):
        q = self.target("load")
        text, ok = QInputDialog.getText(self, "负载名称", "名称", text=q.name)
        if ok and text.strip() and text.strip() != q.name:
            if text.strip() in {v.name for v in self.project.case.loads}:
                QMessageBox.warning(self, "名称重复", "请使用不同的负载名")
                return
            q.name = text.strip()
            self.loads.setItemText(self.loads.currentIndex(), q.name)
            self.changed.emit()

    def remove_load(self):
        c = self.project.case
        if len(c.loads) == 1:
            self.hint.emit("请保留至少一个负载，空载可设为 0 A")
            return
        i = self.loads.currentIndex()
        c.loads.pop(i)
        self.loads.removeItem(i)
        self.switch_load(self.loads.currentIndex())
        self.changed.emit()

    def options(self, page=0, field=None):
        d = Options(self, self.project.board, self.project.case)
        d.tabs.setCurrentIndex(page)
        if field is not None:
            view = getattr(self.window(), "view", None)
            d.locate(field, getattr(view, "layer", 0))
        try:
            if d.exec() == QDialog.Accepted and d.case != self.project.case:
                self.project.cases[self.project.index] = d.case
                self.changed.emit()
        finally:
            d.deleteLater()
