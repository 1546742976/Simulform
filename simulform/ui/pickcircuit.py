"""Select real two-terminal components or a solved load without modifying the PCB."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QLineEdit, QMessageBox

from ..board import DesignError
from ..signals.bridge import candidates, load_port, local_circuit, loop_experiment
from ..signals.waves import quantity
from .labinputs import bind, combo, field_layout, notation, numeric, text_number
from .style import btn, dialog_form, fill_table, glyph, label, layout, row, table


class SelectionDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        area = self.screen().availableGeometry()
        self.setMinimumSize(610, min(425, area.height() - 40))
        self.resize(
            min(890, parent.width() - 40, area.width() - 40),
            min(650, parent.height() - 40, area.height() - 40),
        )
        self.setWindowTitle("从 PCB 提取局部电路")
        self.project = parent.project
        self.parts = candidates(self.project.board)
        self.experiment = None
        l = layout(self, margin=15, spacing=11)
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索元件或网络")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("位号、数值或网络")
        self.count = label("", "tag")
        row(
            l,
            glyph("board", "teal", 21),
            label("选择两端元件", "title"),
            self.count,
            None,
            glyph("search"),
            self.search,
        )
        l.addWidget(
            label(
                "勾选要仿真的电阻、电容和电感。双击最后一列可补填或修改数值，单位为 Ω、F、H。", "sub", True
            )
        )
        self.list = t = table(["选择", "位号", "网络 1", "网络 2", "原始标注", "确认值"])
        t.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        l.addWidget(t, 1)
        fill_table(
            t,
            [
                ["", p.ref, p.pads[0].net, p.pads[1].net, p.original, notation(p.value) if p.value else ""]
                for p in self.parts
            ],
        )
        for i, p in enumerate(self.parts):
            for j in range(6):
                item = t.item(i, j)
                if j != 5:
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if j == 0:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Unchecked)
                if j == 5:
                    item.setToolTip(
                        "双击输入 "
                        + {"R": "电阻 Ω", "C": "电容 F", "L": "电感 H"}[p.kind]
                        + "，例如 4.7k 或 100n"
                    )
        self.drive = combo({})
        self.ground = combo({})
        self.drive.setAccessibleName("激励网络")
        self.ground.setAccessibleName("参考地网络")
        row(l, "激励网络", (self.drive, 1), "参考地", (self.ground, 1))
        t.itemChanged.connect(lambda q: self.selection() if q.column() == 0 else None)
        self.search.textChanged.connect(self.filter)
        self.error = label("", "error", True)
        self.error.hide()
        l.addWidget(self.error)
        self.pick = btn("载入电路", "check", self.choose, "primary")
        row(
            l,
            (label("只提取已选器件，其他元件不参与计算。", "sub", True), 1),
            btn("取消", fn=self.reject),
            self.pick,
        )
        self.selection()
        if not self.parts:
            self.error.setText("当前板图内没有带完整网络的两端 R、L、C 元件。可用网表导入或负载阶跃。")
            self.error.show()

    def filter(self, text):
        q = text.lower().strip()
        for i, p in enumerate(self.parts):
            fields = (p.ref, p.original, p.pads[0].net, p.pads[1].net)
            self.list.setRowHidden(i, not any(q in field.lower() for field in fields))

    def indexes(self):
        return [i for i in range(len(self.parts)) if self.list.item(i, 0).checkState() == Qt.Checked]

    def selection(self, *args):
        indexes = self.indexes()
        self.count.setText(f"已选 {len(indexes)} / {len(self.parts)}")
        self.error.hide()
        nets = sorted({p.net for i in indexes for p in self.parts[i].pads})
        gnd = next(
            (k for k in nets if k.upper() in ("0", "GND", "VSS", "AGND", "DGND", "PGND")),
            nets[-1] if nets else "",
        )
        src = next(
            (k for k in nets if k.upper().startswith(("VBUS", "VCC", "3V", "VIN", "+", "VDD", "5V"))),
            nets[0] if nets else "",
        )
        for c, default in [(self.drive, src), (self.ground, gnd)]:
            previous = c.currentText()
            c.clear()
            c.addItems(nets)
            c.setCurrentText(previous if previous in nets and len(nets) > 2 else default)
        self.pick.setEnabled(len(nets) >= 2)

    def choose(self):
        try:
            selection = {}
            for i in self.indexes():
                part = self.parts[i]
                value = self.list.item(i, 5).text().strip()
                if not value:
                    self.search.clear()
                    self.list.setCurrentCell(i, 5)
                    raise DesignError(part.ref + " 缺少元件值，请双击确认值补齐")
                selection[part.ref] = quantity(value, {"R": "Ω", "C": "F", "L": "H"}[part.kind])
            self.experiment = local_circuit(
                self.project.board, selection, self.drive.currentText(), self.ground.currentText()
            )
            self.accept()
        except ValueError as e:
            self.error.setText(str(e))
            self.error.show()


class LoadDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("从 PCB 工况提取负载阶跃")
        self.setMinimumWidth(420)
        self.project = parent.project
        self.run = parent.board_run
        self.experiment = None
        l = layout(self, margin=18, spacing=14)
        row(
            l,
            glyph("power", "teal", 20),
            label("负载阶跃", "title"),
            None,
            label(self.project.case.name, "tag"),
        )
        self.port = combo({i: f"{p.name}    {p.amps:g} A" for i, p in enumerate(self.project.case.loads)})
        self.cap = text_number("并联电容", 10e-6)
        grid = field_layout(l)
        bind(grid, "阶跃负载", self.port)
        bind(grid, "并联电容  F", self.cap)
        self.port_summary = label("", "heading", True)
        self.port_summary.setAccessibleName("支路电阻和预期阶跃电压")
        l.addWidget(self.port_summary)
        l.addWidget(
            label(
                "仅改变选中支路的电流，保留其他负载和工作温度。电路包含供电与回流电阻、共用铜段的压降和理想去耦电容。",
                "sub",
                True,
            )
        )
        self.pick = btn("载入电路", "check", self.choose, "primary")
        row(l, None, btn("取消", fn=self.reject), self.pick)
        self.port.currentIndexChanged.connect(self.describe)
        self.port.setCurrentIndex(next((i for i, p in enumerate(self.project.case.loads) if p.amps > 0), 0))
        self.describe()

    def describe(self):
        i = self.port.currentData()
        try:
            rp, rn, vp, vn = load_port(self.project, self.run, i)
        except ValueError as ex:
            self.port_summary.setText(str(ex))
            self.pick.setEnabled(False)
            return
        initial = self.project.case.source.volts - vp - vn
        amps = self.project.case.loads[i].amps
        self.port_summary.setText(
            f"支路电阻   {(rp + rn) * 1000:.3f} mΩ     ·     共用压降   {(vp + vn) * 1000:.3f} mV\n"
            f"0 → {amps:g} A     ·     {initial:.5f} → {initial - amps * (rp + rn):.5f} V"
        )
        self.pick.setEnabled(True)

    def choose(self):
        try:
            self.experiment = loop_experiment(
                self.project, self.run, self.port.currentData(), numeric(self.cap, "并联电容", "F")
            )
            self.accept()
        except ValueError as ex:
            QMessageBox.warning(self, "无法提取回路", str(ex))


class RouteDialog(QDialog):
    """Attach PCB geometry to one fixture channel, preserving other channels."""

    def __init__(self, parent, targets):
        super().__init__(parent)
        from ..project import is_return
        from ..signals.route import route_options

        self.setWindowTitle("提取 PCB 走线")
        self.setMinimumWidth(448)
        self.board = parent.project.board
        self.previous = parent.routes
        self.options = route_options(self.board)
        self.spec = None
        l, actions = dialog_form(self, min(580, parent.width() - 36), 520, spacing=13)
        row(l, glyph("wire", "teal", 22), label("选择信号和回流参考", "title"), None)
        l.addWidget(
            label(
                "沿两焊盘之间的最短走线提取参数，换层时加入孔筒电阻。相邻参考铜面的缺口会在报告中标明。",
                "sub",
                True,
            )
        )
        self.dst = combo(targets)
        self.net = combo({k: f"{k}   ·   {len(a)} 个焊盘" for k, a in self.options.items()})
        self.start_pin = combo({})
        self.end_pin = combo({})
        refs = sorted(
            self.board.nets, key=lambda r: (0 if r.upper() == "GND" else 1 if is_return(r) else 2, r)
        )
        self.plane = combo({k: k for k in refs if k})
        self.er = QLineEdit()
        self.er.setPlaceholderText("沿用层叠，缺失时估算为 4.2")
        self.field = combo({"quick": "外层公式估算", "field": "二维截面求解"})
        form = field_layout(l)
        if l is not actions:
            form.setVerticalSpacing(4)
        bind(form, "实验通道", self.dst)
        bind(form, "PCB 网络", self.net)
        bind(form, "起点焊盘", self.start_pin)
        bind(form, "终点焊盘", self.end_pin)
        bind(form, "回流参考", self.plane)
        bind(form, "相对介电常数", self.er)
        bind(form, "截面模型", self.field)
        self.error = label("", "error", True)
        actions.addWidget(self.error)
        self.error.hide()
        self.note = label("", "sub", True)
        l.addWidget(self.note)
        l.addStretch()
        self.clear = btn("移除此通道", "trash", self.remove)
        self.apply = btn("应用并运行", "check", self.choose, "primary")
        row(actions, self.clear, None, btn("取消", fn=self.reject), self.apply)
        self.net.currentIndexChanged.connect(self.pins)
        self.dst.currentIndexChanged.connect(self.channel)
        self.channel()

    def channel(self):
        key = self.dst.currentData()
        old = self.previous.get(key)
        if old and isinstance(old, dict) and "source" in old and "destination" in old:
            try:
                src = self.board.pad(old["source"])
                dst = self.board.pad(old["destination"])
            except ValueError as error:
                self.error.setText(str(error))
                self.error.show()
                self.clear.setEnabled(True)
                return
            self.net.setCurrentIndex(self.net.findData(src.net))
            self.pins()
            self.start_pin.setCurrentIndex(self.start_pin.findData(src.ident))
            self.end_pin.setCurrentIndex(self.end_pin.findData(dst.ident))
            self.plane.setCurrentIndex(self.plane.findData(old.get("reference", "GND")))
            self.er.setText(str(old["er"]) if old.get("er") is not None else "")
            self.field.setCurrentIndex(int(bool(old.get("field"))))
        else:
            self.er.clear()
            aliases = {
                "RX": ["UART_TX", "TXD", "TX", "UART_RX"],
                "PIN": ["ADC", "SENSE"],
                "MOSI": ["MOSI", "UART_TX"],
                "SCK": ["SCK", "SCLK", "SCL"],
            }
            best = next(
                (k for pattern in aliases.get(key, [key]) for k in self.options if pattern in k.upper()),
                None,
            )
            if best is None:
                best = next(
                    (
                        k
                        for k, pads in self.options.items()
                        if len(pads) == 2 and k != self.plane.currentData()
                    ),
                    None,
                )
            if best is not None:
                self.net.setCurrentIndex(self.net.findData(best))
            self.pins()
        self.clear.setEnabled(bool(old))
        self.note.setText(
            "已绑定通道    "
            + ("、".join(self.previous) if self.previous else "无")
            + "。选择后会按板图和当前工况重新计算。"
        )

    def pins(self):
        self.error.hide()
        options = self.options.get(self.net.currentData(), [])
        self.start_pin.clear()
        self.end_pin.clear()
        for pin in options:
            caption = pin.name + f"    ·    ({pin.pos[0]:.3f}, {pin.pos[1]:.3f})"
            for c in (self.start_pin, self.end_pin):
                c.addItem(caption, pin.ident)
        self.end_pin.setCurrentIndex(max(0, len(options) - 1))
        self.apply.setEnabled(bool(options))
        if not options:
            self.error.setText("没有连接两个焊盘的走线网络。")
            self.error.show()

    def remove(self):
        self.spec = None
        self.accept()

    def choose(self):
        try:
            src, dst = self.start_pin.currentData(), self.end_pin.currentData()
            if not src or not dst or src == dst:
                raise DesignError("请选择两个不同焊盘")
            ref = self.plane.currentData()
            if not ref or ref == self.net.currentData():
                raise DesignError("请选择独立的回流网络")
            er = numeric(self.er, "相对介电常数") if self.er.text().strip() else None
            self.spec = dict(
                source=src,
                destination=dst,
                reference=ref,
                er=er,
                field=self.field.currentData() == "field",
                board_key=self.board.key,
                fingerprint=self.board.fingerprint,
            )
            self.accept()
        except ValueError as e:
            self.error.setText(str(e))
            self.error.show()
