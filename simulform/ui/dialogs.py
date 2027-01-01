"""Pin groups and editable per-case material, series and thermal parameters."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QGridLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QTableWidgetItem,
    QTabWidget,
)

from ..board import DesignError
from ..scenario import Heat, Link, Scenario, bounded
from .style import btn, fill_table, label, layout, pane, row, table

# The search catalogue and the dialog use the same keys, field captions and pages.
MATERIAL = (
    ("mesh_mm", "电网格步长 mm", "0.45", ("网格", "电气网格", "网格步长", "mesh")),
    ("board_mm", "板厚 mm", "缺少层叠时 1.6", ("板厚", "PCB 厚度", "基板厚度")),
    ("plating_um", "孔铜厚 µm", "参考 20", ("孔铜厚", "孔壁铜厚", "过孔镀层", "plating")),
    ("rho20", "20 °C 铜电阻率 Ω·m", "1.724e-8", ("铜电阻率", "电阻率", "resistivity")),
    ("tcr", "温度系数 1/°C", "0.00393", ("温度系数", "电阻温度系数", "铜温度系数")),
    ("temperature_c", "温度 °C", "20", ("环境温度", "铜温", "初始温度", "ambient")),
)
THERMAL = (
    ("thermal_mm", "热网格步长 mm", "1", ("热网格步长", "热网格", "thermal mesh")),
    ("tolerance_c", "收敛温差 °C", "0.02", ("收敛温差", "热收敛", "tolerance")),
    ("h_top", "顶面换热 W/(m²·K)", "10", ("顶面换热", "顶面换热系数", "顶部换热")),
    ("h_bottom", "底面换热 W/(m²·K)", "10", ("底面换热", "底面换热系数", "底部换热")),
    ("k_board", "基板导热 W/(m·K)", "0.3", ("基板导热", "基板导热系数")),
    ("k_copper", "铜导热 W/(m·K)", "390", ("铜导热", "铜导热系数")),
)


def board_fields():
    for page, entries in enumerate((MATERIAL, THERMAL)):
        for key, title, _, words in entries:
            yield key, page, "环境温度" if key == "temperature_c" else title, (*words, key, title)
    yield "copper_um", 0, "铜厚", ("铜层厚度", "铜箔厚度", "层铜厚", "copper thickness")
    yield "gaps_mm", 0, "介质厚度", ("层间距", "叠层间距", "介质层", "dielectric")
    yield "air", 1, "散热条件", ("风冷", "自然对流", "强制风冷", "airflow")
    yield "air_preset", 1, "填入参考换热系数", ("参考散热系数", "换热系数")
    yield "heat", 1, "器件功耗", ("额外发热", "热源功率", "发热功率")
    yield "add_heat", 1, "添加热源", ("添加器件发热", "新增热源")
    yield "remove_heat", 1, "删除热源", ("移除热源",)
    yield "links", 2, "串联电阻", ("首端焊盘", "末端焊盘", "阻值", "分流电阻")
    yield "add_link", 2, "添加串联器件", ("新增串联器件", "添加串联电阻")
    yield "remove_link", 2, "删除串联器件", ("删除串联电阻", "移除串联器件")
    yield "search", 3, "搜索测点焊盘", ("搜索焊盘或网络", "测点搜索")
    yield "probe_list", 3, "选择测点", ("添加测点", "删除测点", "设置探针")


def footer(l, dialog, ok="确定"):
    row(l, None, btn("取消", fn=dialog.reject), btn(ok, fn=dialog.accept, style="primary"))


class Pins(QDialog):
    def __init__(self, parent, board, current, name):
        super().__init__(parent)
        self.setWindowTitle(name + " · 选择焊盘")
        self.board = board
        self.resize(500, min(560, self.screen().availableGeometry().height() - 40))
        self.selected = {board.pad(i).ident for i in current}
        l = layout(self, margin=16, spacing=10)
        l.addWidget(label(name, "title"))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("搜索元件、引脚或网络")
        self.count = label("", "sub")
        row(l, (self.filter, 1), btn("清空", fn=self.clear))
        self.list = QListWidget()
        l.addWidget(self.list, 1)
        l.addWidget(self.count)
        self.items = []
        for p in sorted(board.pads, key=lambda p: (p.ref.casefold(), p.number)):
            if not p.net or not p.layers:
                continue
            k = "通孔" if len(p.layers) > 1 else f"L{p.layers[0] + 1}"
            item = QListWidgetItem(f"{p.name}    ·    {p.net}    ·    {k}")
            item.setData(Qt.UserRole, p.ident)
            item.setCheckState(Qt.Checked if p.ident in self.selected else Qt.Unchecked)
            item.setToolTip(f"{p.ident}   ({p.pos[0]:.3f}, {p.pos[1]:.3f}) mm")
            self.list.addItem(item)
            self.items.append(item)
        self.filter.textChanged.connect(self.filter_items)
        self.list.itemChanged.connect(self.changed)
        self.list.itemDoubleClicked.connect(self.only)
        self.refresh()
        footer(l, self, "使用所选焊盘")

    def filter_items(self, text):
        for item in self.items:
            item.setHidden(text.casefold() not in item.text().casefold())

    def clear(self):
        for i in self.items:
            i.setCheckState(Qt.Unchecked)
        self.selected.clear()
        self.refresh()

    def changed(self, item):
        key = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.selected.add(key)
        else:
            self.selected.discard(key)
        self.refresh()

    def refresh(self):
        names = [self.board.by_id[s].name for s in sorted(self.selected)]
        self.count.setText(
            f"已选 {len(names)} 个  ·  "
            + ("、".join(names[:5]) if names else "双击单选，勾选可组合多个引脚")
        )

    def only(self, item):
        self.selected = {item.data(Qt.UserRole)}
        self.accept()

    def accept(self):
        if len({self.board.by_id[i].net for i in self.selected}) > 1:
            QMessageBox.warning(self, "端子冲突", "同一组端子只能包含一个网络。跨网络连接请设置串联器件。")
            return
        super().accept()


def edit_table(headers, values):
    t = table(headers)
    t.setEditTriggers(QAbstractItemView.AllEditTriggers)
    fill_table(t, values)
    return t


def table_controls(l, t, defaults):
    def add():
        n = t.rowCount()
        t.insertRow(n)
        for j, value in enumerate(defaults):
            t.setItem(n, j, QTableWidgetItem(value))
        t.setCurrentCell(n, 0)
        t.editItem(t.item(n, 0))

    def remove():
        if t.currentRow() >= 0:
            t.removeRow(t.currentRow())

    buttons = btn("添加", "plus", add), btn("删除所选", "trash", remove)
    row(l, *buttons, None)
    return buttons


def optional_number(x):
    return "" if x is None else str(x).removesuffix(".0")


def numeric(text):
    return float(text.strip()) if text.strip() else None


def apply_overrides(values, entries):
    """Keep an omitted layer override distinct from an extra empty slot."""
    for i, text in enumerate(entries):
        value = numeric(text)
        if i < len(values):
            if values[i] != value:
                values[i] = value
        elif value is not None:
            values.extend([None] * (i - len(values)))
            values.append(value)


def contents(t):
    return [
        [t.item(i, j).text().strip() if t.item(i, j) else "" for j in range(t.columnCount())]
        for i in range(t.rowCount())
    ]


class Options(QDialog):
    def __init__(self, parent, board, scenario):
        super().__init__(parent)
        self.b = board
        self.case = Scenario.from_dict(scenario.data())
        cfg = self.case.settings
        height = min(590, self.screen().availableGeometry().height() - 40)
        self.resize(690, height)
        compact = height < 480
        self.setWindowTitle("工况参数 · " + self.case.name)
        l = layout(self, margin=8 if compact else 14)
        tabs = QTabWidget()
        self.tabs = tabs
        l.addWidget(tabs, 1)

        def page(title):
            w = pane()
            tabs.addTab(w, title)
            return layout(w, margin=8 if compact else 15, spacing=6 if compact else 10)

        self.inputs = {}

        def inputs(layout_, entries):
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(5 if compact else 8)
            for i, (key, title, example, _) in enumerate(entries):
                pos = i // 2
                col = i % 2 * 2
                grid.addWidget(label(title), pos, col)
                box = QLineEdit(optional_number(getattr(cfg, key)))
                box.setPlaceholderText(example)
                box.setToolTip(title)
                box.setAccessibleName(title)
                grid.addWidget(box, pos, col + 1)
                self.inputs[key] = box
            layout_.addLayout(grid)

        main = page("层叠与材料")
        inputs(main, MATERIAL)
        main.addWidget(label("铜厚、介质厚度留空时读取原文件。过孔孔径按成品孔处理。", "sub", True))

        def cell(values, i):
            return optional_number(values[i]) if i < len(values) else ""

        self.stack = edit_table(
            ["铜层", "原铜厚 µm", "改为 µm", "原层间距 mm", "改为 mm"],
            [
                [
                    f"L{i + 1}  " + q.name,
                    optional_number(q.copper_um) or "未知",
                    cell(cfg.copper_um, i),
                    optional_number(q.dielectric_mm) or "—",
                    cell(cfg.gaps_mm, i),
                ]
                for i, q in enumerate(board.layers)
            ],
        )
        for i in range(self.stack.rowCount()):
            for j in (0, 1, 3):
                item = self.stack.item(i, j)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        self.stack.item(self.stack.rowCount() - 1, 4).setFlags(Qt.NoItemFlags)
        main.addWidget(self.stack, 1)
        main.addWidget(
            label("精确模式要求补齐缺项，还会将网格步长翻倍复算一次，报告两次压降差。", "sub", True)
        )

        thermal = page("温升与热源")
        self.air = QComboBox()
        self.air.addItems(["自然对流", "强制风冷", "自定义"])
        self.air.setCurrentText(cfg.airflow)
        self.initial_air = self.air.currentText()
        self.air_preset = btn("填入参考换热系数", fn=self.apply_airflow)
        row(thermal, "散热条件", self.air, None, self.air_preset)
        inputs(thermal, THERMAL)
        thermal.addWidget(
            label(
                "环境温度使用材料页的温度。器件功耗按焊盘包络分摊，串联电阻的损耗已自动计入。", "sub", True
            )
        )
        self.heat = edit_table(["器件位号", "额外发热 W"], [[x.ref, x.watts] for x in self.case.heat])
        thermal.addWidget(self.heat, 1)
        self.add_heat, self.remove_heat = table_controls(thermal, self.heat, ["", "0.1"])

        links = page("串联器件")
        links.addWidget(
            label("用真实电阻连接两个网络。例如 R9 两端填 R9.1 和 R9.2，阻值单位为毫欧。", "sub", True)
        )
        self.links = edit_table(
            ["名称", "首端焊盘", "末端焊盘", "电阻 mΩ"],
            [[x.name, board.pad(x.a).name, board.pad(x.b).name, x.ohms * 1000] for x in self.case.links],
        )
        self.initial_links = contents(self.links)
        links.addWidget(self.links)
        self.add_link, self.remove_link = table_controls(links, self.links, ["", "", "", ""])
        probes = page("测点")
        self.probe_list = QListWidget()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索焊盘或网络")
        probes.addWidget(self.search)
        probes.addWidget(self.probe_list, 1)
        probes.addWidget(label("电源和负载端自动记录。其他测点需位于本工况已求解的铜面。", "sub", True))
        requested = {board.pad(i).ident for i in self.case.probes}
        self.initial_probes = set()
        for p in board.pads:
            if not p.net:
                continue
            if p.ident in requested:
                self.initial_probes.add(p.ident)
            item = QListWidgetItem(f"{p.name}   ·   {p.net}")
            item.setCheckState(Qt.Checked if p.ident in requested else Qt.Unchecked)
            item.setData(Qt.UserRole, p.ident)
            self.probe_list.addItem(item)
        self.search.textChanged.connect(self.filter_pads)
        footer(l, self, "应用配置")

    def locate(self, key, layer=0):
        """Focus a setting without changing the draft, including for destructive actions."""
        if key in self.inputs:
            control = self.inputs[key]
            control.setFocus()
            control.selectAll()
        elif key in ("copper_um", "gaps_mm"):
            self.stack.setFocus()
            row = min(layer, self.stack.rowCount() - (2 if key == "gaps_mm" else 1))
            if row >= 0:
                self.stack.setCurrentCell(row, 4 if key == "gaps_mm" else 2)
                self.stack.scrollToItem(self.stack.currentItem())
        else:
            control = getattr(self, key)
            if key in ("heat", "links"):
                if control.rowCount():
                    control.setCurrentCell(0, control.columnCount() - 1)
                else:
                    control = self.add_heat if key == "heat" else self.add_link
            control.setFocus()

    def filter_pads(self, s):
        for i in range(self.probe_list.count()):
            item = self.probe_list.item(i)
            item.setHidden(s.casefold() not in item.text().casefold())

    def apply_airflow(self):
        for key, val in zip(("h_top", "h_bottom"), [(10, 10), (40, 25), ("", "")][self.air.currentIndex()]):
            self.inputs[key].setText(str(val))

    def accept(self):
        try:
            c = Scenario.from_dict(self.case.data())
            for k, w in self.inputs.items():
                x = numeric(w.text())
                if x is None and k in ("temperature_c", "thermal_mm", "mesh_mm", "tolerance_c"):
                    raise DesignError(w.toolTip() + " 不能为空")
                if getattr(c.settings, k) != x:
                    setattr(c.settings, k, x)
            data = contents(self.stack)
            apply_overrides(c.settings.copper_um, (r[2] for r in data))
            apply_overrides(c.settings.gaps_mm, (r[4] for r in data[:-1]))
            if self.air.currentText() != self.initial_air:
                c.settings.airflow = self.air.currentText()
            # Converting Ω to mΩ and back can alter the last bit. Preserve
            # untouched terminal identifiers and probe order for the run signature.
            links = contents(self.links)
            if links != self.initial_links:
                c.links = [
                    Link(n, self.b.pad(a).ident, self.b.pad(b).ident, float(r) / 1000)
                    for n, a, b, r in links
                ]
            heat = [Heat(name, float(watts)) for name, watts in contents(self.heat)]
            if heat != c.heat:
                c.heat = heat
            probes = [
                p.data(Qt.UserRole)
                for i in range(self.probe_list.count())
                if (p := self.probe_list.item(i)).checkState() == Qt.Checked
            ]
            if set(probes) != self.initial_probes:
                c.probes = probes
            for q in c.heat:
                if q.ref not in {x.ref for x in self.b.components}:
                    raise DesignError("未知发热器件 " + q.ref)
                bounded(q.watts, "发热功率", 0, 1e6)
            for q in c.links:
                bounded(q.ohms, "电阻", 1e-9, 1e12)
            for k, w in self.inputs.items():
                v = getattr(c.settings, k)
                if v is not None:
                    bounded(v, w.toolTip(), -100 if k == "temperature_c" else 0, 1.0e6)
            self.case = c
        except (ValueError, IndexError, KeyError) as e:
            QMessageBox.warning(self, "请检查输入", str(e))
            return
        super().accept()
