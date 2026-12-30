"""Layer / net navigator, operating point comparisons and jump-to-board tables."""

from collections import Counter

from PySide6.QtCore import QSize, Qt, Signal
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
from .delegates import DropRow, NavRow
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
        l = layout(self, margin=(12, 12, 12, 10), spacing=9)
        row(
            l,
            glyph("layers", "teal", 18),
            label("铜层", "heading"),
            None,
            btn("全显", fn=self.all_layers, style="mini"),
            btn("单层", fn=self.one_layer, style="mini"),
            spacing=5,
        )
        self.layers = QListWidget()
        self.layers.setAccessibleName("铜层，按空格切换可见性")
        self.layers.setMouseTracking(True)
        self.layer_delegate = NavRow(self.layers, layer=True)
        self.layers.setItemDelegate(self.layer_delegate)
        l.addWidget(self.layers)
        l.addWidget(divider())
        self.count = label("0", "count")
        row(l, glyph("wire", "teal", 18), label("网络与焊盘", "heading"), None, self.count)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("搜索网络或引脚")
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
        self.layers.setFixedHeight(min(212, 34 * len(b.layers) + 3))
        self.layers.blockSignals(False)
        self.sizes = Counter(p.net for p in b.pads)
        self.search.clear()
        self.filter("")
        self.count.setText(str(len(b.nets)))
        set_glyph(self.diagnostics_button, "warn" if b.issues else "checkring")
        self.diagnostics_button.setText("导入检查" + (f" · {len(b.issues)} 条提示" if b.issues else ""))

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
                    if net.startswith(("PWM", "UART", "SCL", "SDA", "SPI", "CAN"))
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
        l.addWidget(self.tabs)
        self.compare = table(["工况", "电流 A", "最低 V", "压降 mV", "铜损 mW", "最高 °C"])
        self.compare.setItemDelegateForColumn(3, DropRow(self.compare))
        self.compare.setAccessibleName("工况对比，选择一行切换工况")
        self.load = table(["负载", "电流 A", "供电 mV", "回流 mV", "电压 V", "压降 mV"])
        self.branch = table(["过孔 / 元件", "网络", "跨层", "电流 mA", "A/mm²", "损耗 mW"])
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

    def recolor(self):
        self.tabs.setIconSize(QSize(15, 15))
        for i, code in enumerate(["compare", "chip", "layers", "probe", "list", "heat"]):
            self.tabs.setTabIcon(i, icon(code, colors()["muted"]))

    def resizeEvent(self, event):
        self.tabs.setIconSize(QSize(15, 15) if self.width() > 650 else QSize(0, 0))
        super().resizeEvent(event)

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
                rows.append(
                    [
                        c.name,
                        f"{v['amps']:.4g}",
                        display_value(v["min_v"], 5),
                        display_value(v["drop_mv"], 3),
                        display_value(v["copper_mw"], 3),
                        display_value(v["peak_c"], 2) if v["peak_c"] is not None else "—",
                    ]
                )
            else:
                status = "待重算" if i in runs else "错误" if i in errors else "未计算"
                rows.append([c.name, f"{sum(q.amps for q in c.loads):.4g}", status, "—", "—", "—"])
        fill_table(self.compare, rows)
        drops = [float(q[3]) if q[3] != "—" else 0 for q in rows]
        largest = max(drops, default=0)
        for i, d in enumerate(drops):
            if largest > 0:
                self.compare.item(i, 3).setData(Qt.UserRole, d / largest)
        self.compare.selectRow(p.index)
        current = runs.get(p.index)
        valid = current and current.matches(p, p.index)
        m = current.meta if valid else {}
        self.hot = m.get("hotspots", [])
        fill_table(
            self.peaks,
            [
                [
                    q["nearest_pad"],
                    f"{q['x_mm']:.3f}",
                    f"{q['y_mm']:.3f}",
                    display_value(q["temperature_c"], 2),
                    display_value(q["rise_c"], 2),
                ]
                for q in self.hot
            ],
        )
        self.tabs.setTabEnabled(5, bool(self.hot))
        self.tabs.setTabToolTip(
            5, "点击定位板上的局部温度峰值" if self.hot else "启用稳态温升并计算后显示有温升的热点"
        )
        self.load_pins = [q.positive[0] for q in p.case.loads if q.positive] if valid else []
        fill_table(
            self.load,
            [
                [
                    q["name"],
                    f"{q['amps']:.4g}",
                    display_value(q["supply_drop_v"] * 1000, 4),
                    display_value(q["return_drop_v"] * 1000, 4),
                    display_value(q["voltage_v"], 6),
                    display_value(q["drop_v"] * 1000, 4),
                ]
                for q in m.get("loads", [])
            ],
        )
        self.branches = sorted(m.get("branches", []), key=lambda d: -abs(d["current_a"]))
        fill_table(
            self.branch,
            [
                [
                    b["id"],
                    b["net"],
                    f"{b['start']} → {b['end']}",
                    f"{b['current_a'] * 1000:.4g}",
                    f"{b['density_a_mm2']:.4g}" if b["density_a_mm2"] is not None else "—",
                    f"{b['loss_w'] * 1000:.4g}",
                ]
                for b in self.branches
            ],
        )
        self.probes = m.get("probes", [])
        fill_table(
            self.probe,
            [
                [
                    d["pin"],
                    d["net"],
                    f"L{d['layer']}" if d.get("layer") else "—",
                    display_value(d["volts"], 6) if d["volts"] is not None else "未求解",
                    display_value(d["temperature_c"], 2) if d["temperature_c"] is not None else "—",
                ]
                for d in self.probes
            ],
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
