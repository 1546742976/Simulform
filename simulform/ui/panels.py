"""Layer / net navigator, operating point comparisons and jump-to-board tables."""

from collections import Counter

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTabWidget,
    QTextBrowser,
)

from ..project import is_return, rail_voltage
from ..results import display_value, summary_row
from .canvas import LAYER_COLORS
from .delegates import ActiveRow, DropRow, NavRow
from .style import btn, colors, divider, fill_table, glyph, icon, label, layout, row, set_glyph, table


class Navigator(QFrame):
    visibility = Signal(set)
    layer = Signal(int)
    net = Signal(str)
    pin = Signal(str)
    diagnostics = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("pane")
        self.setMinimumWidth(181)
        self.setMaximumWidth(310)
        self.board = None
        l = layout(self, margin=(10, 9, 10, 8), spacing=7)
        row(
            l,
            glyph("layers", "teal", 18),
            label("铜层", "heading"),
            None,
            btn("全显", fn=self.all_layers, style="mini", tip="显示全部铜层"),
            btn("单层", fn=self.one_layer, style="mini", tip="仅显示当前铜层"),
            spacing=5,
        )
        self.layers = QListWidget()
        self.layers.setAccessibleName("铜层，按空格切换可见性")
        self.layers.setUniformItemSizes(True)
        self.layers.setMouseTracking(True)
        self.layer_delegate = NavRow(self.layers, layer=True)
        self.layers.setItemDelegate(self.layer_delegate)
        l.addWidget(self.layers)
        l.addWidget(divider())
        self.count = label("0", "count")
        row(l, glyph("wire", "teal", 18), label("网络与焊盘", "heading"), None, self.count)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("网络、元件或引脚")
        self.search.setAccessibleName("搜索网络、元件、焊盘")
        self.search.setToolTip("查找网络、元件或引脚  Ctrl+F")
        self.find_icon = self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        l.addWidget(self.search)
        self.nets = QListWidget()
        self.nets.setItemDelegate(NavRow(self.nets))
        self.nets.setMouseTracking(True)
        self.nets.setAccessibleName("网络列表与对应焊盘数")
        self.nets.setUniformItemSizes(True)
        self.empty = label("无匹配项", "sub")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.hide()
        l.addWidget(self.empty)
        l.addWidget(self.nets, 1)
        self.diagnostics_button = btn("导入检查", "info", self.diagnostics.emit, "flat")
        l.addWidget(divider())
        l.addWidget(self.diagnostics_button)
        self.search.textChanged.connect(self.filter)
        self.layers.itemChanged.connect(self.checked)
        self.layers.itemClicked.connect(self.clicked)
        self.layers.itemActivated.connect(lambda item: self.layer.emit(self.layers.row(item)))
        self.nets.itemClicked.connect(self.locate)
        self.nets.itemActivated.connect(self.locate)
        self.search.returnPressed.connect(self.choose_first)
        self.recolor()

    def choose_first(self):
        if self.nets.count():
            self.nets.setCurrentRow(0)
            self.locate(self.nets.currentItem())

    def recolor(self):
        self.find_icon.setIcon(icon("search", colors()["quiet"]))
        self.layers.viewport().update()
        self.nets.viewport().update()

    def set_board(self, b):
        self.board = b
        self.layers.blockSignals(True)
        self.layers.clear()
        for i, k in enumerate(b.layers):
            item = QListWidgetItem(f"L{i + 1}   {k.name}")
            item.setData(Qt.UserRole, LAYER_COLORS[i % len(LAYER_COLORS)])
            item.setToolTip(f"{k.name}   " + (f"{k.copper_um:.2f} µm" if k.copper_um else "铜厚未知"))
            item.setCheckState(Qt.Checked if i == 0 else Qt.Unchecked)
            self.layers.addItem(item)
        self.layers.setCurrentRow(0)
        self.fit_layers()
        self.layers.blockSignals(False)
        self.sizes = Counter(p.net for p in b.pads)
        self.search.clear()
        self.filter("")
        self.count.setText(str(len(b.nets)))
        set_glyph(self.diagnostics_button, "warn" if b.issues else "checkring")
        self.diagnostics_button.setText("导入检查" + (f" · {len(b.issues)} 条提示" if b.issues else ""))

    def fit_layers(self):
        # Reserve the search field and at least one row of nets on short displays.
        height = self.layer_delegate.layer_height
        rows = min(self.layers.count(), 6, max(1, (self.height() - 228) // height))
        self.layers.setFixedHeight(height * rows)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_layers()

    def filter(self, text):
        if not self.board:
            return
        self.nets.clear()
        s = text.casefold()
        for net in self.board.nets:
            if s in net.casefold():
                item = QListWidgetItem(net)
                item.setData(Qt.UserRole, ("net", net))
                code, tone = (
                    ("ground", "blue")
                    if is_return(net)
                    else ("power", "orange")
                    if rail_voltage(net) or net.upper().startswith(("VBUS", "VCC", "VDD", "VIN", "VOUT"))
                    else ("scope", "teal")
                    if net.upper().startswith(("PWM", "UART", "SCL", "SDA", "SPI", "CAN"))
                    else ("wire", "quiet")
                )
                item.setData(Qt.UserRole + 1, (self.sizes[net], code, tone))
                item.setToolTip(f"{net}  ·  {self.sizes[net]} 个焊盘")
                self.nets.addItem(item)
        if s:
            for p in self.board.pads:
                if s in p.name.casefold() or s == p.net.casefold():
                    item = QListWidgetItem(f"{p.name}    {p.net}")
                    item.setData(Qt.UserRole, ("pad", p.ident))
                    item.setData(Qt.UserRole + 1, (0, "pins", "violet"))
                    item.setToolTip(item.text())
                    self.nets.addItem(item)
        self.count.setText(str(self.nets.count()))
        self.count.setToolTip(f"{self.nets.count()} 个匹配项" if s else f"{self.nets.count()} 个网络")
        self.empty.setVisible(bool(s) and not self.nets.count())

    def locate(self, item):
        kind, key = item.data(Qt.UserRole)
        (self.net if kind == "net" else self.pin).emit(key)

    def sync(self, k, visible):
        self.layers.blockSignals(True)
        self.layers.setCurrentRow(k)
        for i in range(self.layers.count()):
            self.layers.item(i).setCheckState(Qt.Checked if i in visible else Qt.Unchecked)
        self.layers.blockSignals(False)

    def checked(self, item):
        visible = {i for i in range(self.layers.count()) if self.layers.item(i).checkState() == Qt.Checked}
        if not visible:
            item.setCheckState(Qt.Checked)
            self.layers.setCurrentRow(self.layers.row(item))
            return
        self.visibility.emit(visible)

    def clicked(self, item):
        if not self.layer_delegate.eye_clicked or item.checkState() == Qt.Checked:
            self.layer.emit(self.layers.row(item))
        self.layer_delegate.eye_clicked = False

    def all_layers(self):
        self.visibility.emit(set(range(self.layers.count())))

    def one_layer(self):
        self.visibility.emit({max(0, self.layers.currentRow())})


def _readings(widget, rows, formats):
    """Right-align quantities and retain unrounded values in the cell tooltips."""

    def display(value, fmt):
        if fmt is None or isinstance(value, str):
            return value
        if value is None:
            return "—"
        return display_value(value, fmt) if isinstance(fmt, int) else format(value, fmt)

    values = [[display(v, fmt) for v, fmt in zip(row, formats, strict=True)] for row in rows]
    fill_table(widget, values)
    for j, fmt in enumerate(formats):
        header = widget.horizontalHeaderItem(j)
        alignment = Qt.AlignVCenter | (Qt.AlignRight if fmt else Qt.AlignLeft)
        header.setTextAlignment(alignment)
        unit = header.text().rsplit(" ", 1)[-1]
        for i, readings in enumerate(rows):
            item = widget.item(i, j)
            item.setTextAlignment(alignment)
            value = readings[j]
            if fmt and value is not None and not isinstance(value, str):
                item.setToolTip(f"{value} {unit}")


class ResultsPane(QFrame):
    choose = Signal(int)
    point = Signal(float, float, int, str)
    pad = Signal(str)
    hotspot = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setObjectName("pane")
        self.setMinimumHeight(139)
        l = layout(self)
        self.tabs = QTabWidget()
        self.export_button = None
        self._tab_size = None
        self.tabs.setIconSize(QSize(15, 15))
        l.addWidget(self.tabs)
        self.compare = table(["工况", "电流 A", "最低 V", "压降 mV", "铜损 mW", "最高 °C"])
        self.compare.setItemDelegateForColumn(0, ActiveRow(self.compare))
        self.compare.setItemDelegateForColumn(3, DropRow(self.compare))
        self.load = table(["负载", "电流 A", "供电 mV", "回流 mV", "电压 V", "压降 mV"])
        self.branch = table(["过孔 / 元件", "网络", "跨层", "电流 mA", "密度 A/mm²", "损耗 mW"])
        self.probe = table(["测点", "网络", "铜层", "电位 V", "温度 °C"])
        self.peaks = table(["最近焊盘", "X mm", "Y mm", "板温 °C", "温升 °C"])
        self.detail = QTextBrowser()
        self.detail.setFrameShape(QFrame.NoFrame)
        for w, title in [
            (self.compare, "工况对比"),
            (self.load, "负载"),
            (self.branch, "过孔与器件"),
            (self.probe, "测点"),
            (self.detail, "计算记录"),
            (self.peaks, "热点"),
        ]:
            self.tabs.addTab(w, title)
            w.setAccessibleName(title)
            if w is not self.detail:
                w.setStyleSheet("QHeaderView::section {padding: 2px 4px;}")
                w.verticalHeader().setDefaultSectionSize(27)
        for i, tip in enumerate(
            (
                "选择工况，比较回路压降、铜损和最高板温",
                "查看供电与回流压降，点击定位负载焊盘",
                "点击定位过孔或串联器件",
                "点击定位测点焊盘",
                "查看计算过程、假设和错误信息",
            )
        ):
            self.tabs.setTabToolTip(i, tip)
        self.compare.setAccessibleName("工况对比，选择一行切换工况")
        for j, tip in enumerate(
            ("工况名称", "电源电流 A", "最低负载电压 V", "最大回路压降 mV", "铜损 mW", "最高板温 °C")
        ):
            self.compare.horizontalHeaderItem(j).setToolTip(tip)
        self.recolor()
        self.peaks.cellClicked.connect(self.jump_peak)
        self.peaks.cellActivated.connect(self.jump_peak)
        self.compare.cellClicked.connect(lambda i, j: self.choose.emit(i))
        self.branch.cellClicked.connect(self.jump_branch)
        self.probe.cellClicked.connect(self.jump_pad)
        self.load.cellClicked.connect(self.jump_load)
        self.branches = []
        self.probes = []
        self.load_pins = []
        self.hot = []

    def jump_peak(self, i, j):
        if i < len(self.hot):
            q = self.hot[i]
            self.hotspot.emit(q["x_mm"], q["y_mm"])

    def set_export_button(self, button):
        self.export_button = button
        button.setStyleSheet("QPushButton#flat { padding: 2px 7px; }")
        self.tabs.setCornerWidget(button, Qt.TopRightCorner)
        self.fit_tabs()

    def recolor(self):
        self._tab_size = None
        self.fit_tabs()

    def fit_tabs(self):
        width = self.width()
        reserve = self.export_button.sizeHint().width() + 8 if self.export_button is not None else 0
        size = 2 if width >= 560 + reserve else 1 if width >= 340 + reserve else 0
        bar = self.tabs.tabBar()
        if self._tab_size != size:
            self._tab_size = size
            pad = (3, 7, 9)[size]
            bar.setStyleSheet(f"QTabBar::tab {{ padding: 6px {pad}px; margin: 0; }}")
            for i, code in enumerate(("compare", "chip", "layers", "probe", "list", "heat")):
                self.tabs.setTabIcon(i, icon(code, colors()["muted"]) if size == 2 else QIcon())
        if self.export_button is not None:
            self.export_button.setVisible(width >= bar.sizeHint().width() + reserve)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_tabs()

    def jump_branch(self, i, j):
        if 0 <= i < len(self.branches):
            v = self.branches[i]
            self.point.emit(v["x_mm"], v["y_mm"], v["start"] - 1, v["net"])

    def jump_pad(self, i, j):
        if 0 <= i < len(self.probes):
            self.pad.emit(self.probes[i]["id"])

    def jump_load(self, i, j):
        if 0 <= i < len(self.load_pins):
            self.pad.emit(self.load_pins[i])

    def refresh(self, p, runs, errors):
        rows = []
        for i, c in enumerate(p.cases):
            if i in runs and runs[i].matches(p, i):
                v = summary_row(runs[i])
                rows.append([c.name, v["amps"], v["min_v"], v["drop_mv"], v["copper_mw"], v["peak_c"]])
            else:
                status = "待重算" if i in runs else "错误" if i in errors else "未计算"
                rows.append([c.name, sum(q.amps for q in c.loads), status, None, None, None])
        _readings(self.compare, rows, (None, ".4g", 5, 3, 3, 2))
        drops = [q[3] or 0 for q in rows]
        largest = max(drops, default=0)
        for i, d in enumerate(drops):
            if largest > 0:
                self.compare.item(i, 3).setData(Qt.UserRole, d / largest)
        self.compare.selectRow(p.index)
        current = runs.get(p.index)
        valid = current and current.matches(p, p.index)
        m = current.meta if valid else {}
        self.hot = m.get("hotspots", [])
        _readings(
            self.peaks,
            [[q["nearest_pad"], q["x_mm"], q["y_mm"], q["temperature_c"], q["rise_c"]] for q in self.hot],
            (None, ".3f", ".3f", 2, 2),
        )
        self.tabs.setTabEnabled(5, bool(self.hot))
        self.tabs.setTabToolTip(
            5, "点击定位板上的局部温度峰值" if self.hot else "启用稳态温升并计算后显示有温升的热点"
        )
        self.load_pins = [q.positive[0] for q in p.case.loads if q.positive] if valid else []
        _readings(
            self.load,
            [
                [
                    q["name"],
                    q["amps"],
                    q["supply_drop_v"] * 1000,
                    q["return_drop_v"] * 1000,
                    q["voltage_v"],
                    q["drop_v"] * 1000,
                ]
                for q in m.get("loads", [])
            ],
            (None, ".4g", 4, 4, 6, 4),
        )
        self.branches = sorted(m.get("branches", []), key=lambda d: -abs(d["current_a"]))
        _readings(
            self.branch,
            [
                [
                    b["id"],
                    b["net"],
                    f"{b['start']} → {b['end']}",
                    b["current_a"] * 1000,
                    b["density_a_mm2"],
                    b["loss_w"] * 1000,
                ]
                for b in self.branches
            ],
            (None, None, None, ".4g", ".4g", ".4g"),
        )
        self.probes = m.get("probes", [])
        _readings(
            self.probe,
            [
                [
                    d["pin"],
                    d["net"],
                    f"L{d['layer']}" if d.get("layer") else "—",
                    d["volts"] if d["volts"] is not None else "未求解",
                    d["temperature_c"],
                ]
                for d in self.probes
            ],
            (None, None, None, 6, 2),
        )
        if valid:
            lines = [
                f"三角形单元 {m['triangles']:,}    电流残差 {m['kcl_error_a']:.3g} A    功率相对残差 {m['power_error']:.3g}",
                f"铜厚 {m['copper_um']} µm    孔铜厚 {m['plating_um']:g} µm",
            ]
            if m["mesh_change"] is not None:
                lines.append(f"网格加密前后最大压降变化 {m['mesh_change']:.3%}")
            if m["heat"]:
                lines.append(f"电热迭代 {m['iterations']} 次    热平衡偏差 {m['heat']['balance_w']:.3g} W")
            lines.extend("参考值    " + q for q in m["assumptions"])
            lines.extend(m["notes"])
            self.detail.setPlainText("\n".join(lines))
        else:
            self.detail.setPlainText(errors.get(p.index, "当前工况需要计算。"))
