"""Engineering inputs and a direct, two-way editor for the circuit text."""

from __future__ import annotations

import re
from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QWidget,
)

from ..board import DesignError
from ..signals.waves import SOURCES, fmt, notation, number, quantity, samples_csv
from .style import btn, divider, glyph, label, layout, pane, row


def combo(items):
    c = QComboBox()
    for k, v in items.items():
        c.addItem(v, k)
    c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    c.setMinimumContentsLength(5)
    c.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return c


def heading(parent, code, title):
    row(parent, glyph(code, "teal", 17), label(title, "heading"), None)


def scroll_pane():
    s = QScrollArea()
    s.setWidgetResizable(True)
    s.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    w = pane()
    s.setWidget(w)
    return s, layout(w, margin=(15, 13, 15, 17), spacing=10)


def field_layout(parent):
    f = QFormLayout()
    f.setContentsMargins(0, 0, 0, 0)
    f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    f.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    f.setHorizontalSpacing(11)
    f.setVerticalSpacing(7)
    f.setFormAlignment(Qt.AlignTop)
    parent.addLayout(f)
    return f


class _NumericEdit(QLineEdit):
    """Allow the form to put a long value below its label without losing digits."""

    def __init__(self, text):
        super().__init__(text)
        self.hint = ""
        self.setAlignment(Qt.AlignRight)
        self.textChanged.connect(self.measure)
        self.measure()

    def measure(self):
        text = self.text()
        self.setMinimumWidth(min(222, self.fontMetrics().horizontalAdvance(text) + 26))
        self.setToolTip("\n".join(filter(None, (text, self.hint))))


def bind(grid, name, widget, tip=""):
    lab = label(name)
    lab.setBuddy(widget)
    lab.setMinimumWidth(93)
    if isinstance(widget, _NumericEdit):
        grid.setRowWrapPolicy(QFormLayout.WrapLongRows)
        widget.hint = tip
        widget.measure()
    elif tip:
        widget.setToolTip(tip)
    if tip:
        lab.setToolTip(tip)
    widget.setAccessibleName(name)
    grid.addRow(lab, widget)
    return lab


def text_number(key, val):
    w = _NumericEdit(notation(val))
    w.setAccessibleName(key)
    w.setMaxLength(64)
    return w


def numeric(w, key, unit=""):
    try:
        return quantity(w.text(), unit)
    except ValueError as e:
        w.setFocus()
        w.selectAll()
        raise DesignError(f"{key}  {e}") from e


def clear_layout(l):
    while l.count():
        item = l.takeAt(0)
        child = item.widget()
        if child:
            child.hide()
            child.deleteLater()
        elif item.layout():
            clear_layout(item.layout())


class _CircuitText(QPlainTextEdit):
    """Keep a few lines in view; let the outer tab scroll short screens."""

    def __init__(self, scroll, rows):
        super().__init__()
        self.scroll = scroll
        self.rows = rows
        self.setTabChangesFocus(True)

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(self.rows * self.fontMetrics().lineSpacing() + 18)
        return hint

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if event.reason() != Qt.MouseFocusReason:
            self.scroll.ensureVisible(0, self.geometry().center().y(), 0, self.height() // 2 + 5)


class CircuitInputs(QWidget):
    edited = Signal()

    def __init__(self, exp):
        super().__init__()
        self.exp = exp
        self.samples = exp.source.samples
        self.values = {}
        self.passives = {}
        self.labels = {}
        self.tabs = QTabWidget()
        root = layout(self, spacing=0)
        root.addWidget(self.tabs)
        sc, l = scroll_pane()
        self.scroll = sc
        self.tabs.addTab(sc, "参数")
        # Keep hidden editor tabs from imposing their combined text heights on
        # the parameter page. A short window can scroll each editor into view.
        editor, t = scroll_pane()
        self.tabs.addTab(editor, "网表与测点")
        mapping, m = scroll_pane()
        self.tabs.addTab(mapping, "焊盘映射")
        heading(m, "pins", "电路节点与 PCB 焊盘")
        m.addWidget(
            label(
                "每行填写一个节点，等号后写同一网络的焊盘编号。多个焊盘用逗号隔开。空白表示独立电路。",
                "sub",
                True,
            )
        )
        self.mapping = _CircuitText(mapping, 6)
        self.mapping.setPlaceholderText("IN = J1.1\nOUT = U2.4\n0 = J1.2, U2.3")
        self.mapping.setAccessibleName("节点与 PCB 焊盘对应关系")
        self.mapping.setPlainText("\n".join(f"{k} = " + ", ".join(v) for k, v in exp.mapping.items()))
        self.mapping.textChanged.connect(self.edited)
        m.addWidget(self.mapping, 1)
        m.addWidget(label("映射用于核对和定位焊盘。局部电路的电气连接由网表指定。", "sub", True))
        self.tabs.currentChanged.connect(self.tab)
        heading(t, "wire", "局部网表")
        self.net = _CircuitText(editor, 6)
        self.net.setAccessibleName("电路网表")
        self.net.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.net.setPlainText(exp.circuit)
        self.net.textChanged.connect(self.edited)
        t.addWidget(self.net, 3)
        t.addWidget(label("用 0 代表参考地。把电源值设成 @source，可在参数页调整激励。", "sub", True))
        heading(t, "probe", "电压与电流测点")
        self.probes = _CircuitText(editor, 4)
        self.probes.setPlainText("\n".join(exp.probes))
        self.probes.setAccessibleName("测点，每行一个")
        self.probes.textChanged.connect(self.edited)
        t.addWidget(self.probes, 2)
        t.addWidget(label("每行一个。V(OUT) 测对地电压，V(A,B) 测压差，I(R1) 测支路电流。", "sub", True))
        heading(l, "tune", "分析设置")
        grid = field_layout(l)
        self.kind = combo({"tran": "瞬态波形", "op": "直流工作点", "ac": "交流扫频"})
        self.kind.setCurrentIndex(self.kind.findData(exp.analysis.kind))
        bind(grid, "分析类型", self.kind)
        self.analysis_grid = grid
        self.analysis_fields = {
            "duration": "时长  s",
            "step": "最大步长  s",
            "start_hz": "起点  Hz",
            "end_hz": "终点  Hz",
            "per_decade": "点数 / 十倍频",
            "temperature_c": "温度  °C",
        }
        for key, title in self.analysis_fields.items():
            self.add_value(grid, key, title, getattr(exp.analysis, key))
        self.elements = pane()
        self.parts = layout(self.elements, spacing=10)
        l.addWidget(self.elements)
        self.excitation = pane()
        src = layout(self.excitation, spacing=10)
        src.addWidget(divider())
        heading(src, "scope", "输入激励")
        self.drive_grid = grid = field_layout(src)
        self.wave = combo(SOURCES)
        self.wave.setCurrentIndex(self.wave.findData(exp.source.wave))
        bind(grid, "波形", self.wave)
        self.source_fields = {
            "low": "低电平",
            "high": "高电平",
            "hz": "频率  Hz",
            "duty": "占空比  %",
            "delay": "延时  s",
            "edge": "边沿时间  s",
            "width": "脉宽  s",
            "phase": "相位  °",
            "ac": "交流幅值",
        }
        for key, title in self.source_fields.items():
            self.add_value(grid, key, title, getattr(exp.source, key))
        self.pwl = btn("", "open", self.import_samples, tip="导入两列时间和电压 CSV")
        self.pwl.setText(self.pwl_caption())
        src.addWidget(self.pwl)
        l.addWidget(self.excitation)
        self.fixed = label("激励由网表内的独立源定义。", "sub", True)
        l.addWidget(self.fixed)
        l.addWidget(divider())
        l.addWidget(
            label(
                "支持工程计数法。1k 表示 1000，1m 表示 0.001，1u 表示百万分之一。兆请用 meg。", "sub", True
            )
        )
        if exp.notes:
            l.addWidget(label("\n".join(map(str, exp.notes)), "sub", True))
        l.addStretch()
        self.kind.currentIndexChanged.connect(self.mode_changed)
        self.wave.currentIndexChanged.connect(self.mode_changed)
        self.passive_edits()
        self.arrange()

    def pwl_caption(self):
        return "导入 CSV   ·   " + str(len(self.samples)) + " 点"

    def add_value(self, grid, key, title, initial):
        self.values[key] = w = text_number(title, initial)
        self.labels[key] = bind(grid, title, w)
        w.textChanged.connect(self.edited)

    def tab(self, index):
        if index == 0:
            self.passive_edits()
            self.arrange()

    def passive_edits(self):
        clear_layout(self.parts)
        self.passives = {}
        self.elements.hide()
        for i, line in enumerate(self.net.toPlainText().splitlines()):
            tokens = line.split()
            if len(tokens) != 4 or tokens[0][0].upper() not in ("R", "C", "L"):
                continue
            if not self.passives:
                self.elements.show()
                self.parts.addWidget(divider())
                heading(self.parts, "chip", "元件值")
                grid = field_layout(self.parts)
            name = tokens[0]
            unit = {"R": "Ω", "C": "F", "L": "H"}[name[0].upper()]
            text = tokens[3]
            try:
                if number(text) != quantity(text, unit):
                    text = notation(number(text))
            except ValueError:
                pass
            w = _NumericEdit(text)
            w.setMaxLength(70)
            self.passives[name] = w
            bind(
                grid,
                (name if len(name) < 10 else name[:8] + "…") + "   " + unit,
                w,
                name + "   ·   " + tokens[1] + " → " + tokens[2],
            )
            w.textChanged.connect(lambda v, line=i: self.update_part(line, v))
            if len(self.passives) >= 12:
                self.parts.addWidget(label("其余元件可在网表中修改。", "sub"))
                break

    def update_part(self, index, value):
        lines = self.net.toPlainText().splitlines()
        if index >= len(lines):
            return
        tokens = lines[index].split()
        if len(tokens) >= 3:
            unit = {"R": "Ω", "C": "F", "L": "H"}[tokens[0][0].upper()]
            # The editor uses the field unit. The netlist keeps SPICE's
            # single-letter M = milli, so convert explicit units to a number.
            try:
                measured = quantity(value, unit)
                if any(c.isspace() for c in value) or len(value) > 1 and not value[-1].isdigit():
                    value = fmt(measured)
            except ValueError:
                # Keep incomplete edits visible and invalid for the parser.
                value = "?" + value.replace("\n", " ")
            lines[index] = " ".join(tokens[:3] + [value])
            self.net.setPlainText("\n".join(lines))

    def mode_changed(self):
        self.arrange()
        self.edited.emit()

    def arrange(self):
        kind = self.kind.currentData()
        wave = self.wave.currentData()
        source_pattern = re.findall(
            r"^\s*([vViI])\S*\s+\S+\s+\S+\s+@source\s*$",
            self.net.toPlainText(),
            re.MULTILINE | re.IGNORECASE,
        )
        self.fixed.setVisible(not source_pattern)
        self.excitation.setVisible(bool(source_pattern))
        unit = " / ".join(dict.fromkeys(q.upper() for q in source_pattern))
        for k in ("low", "high", "ac"):
            name = ("直流值" if k == "high" and wave == "dc" else self.source_fields[k]) + "  " + unit
            self.labels[k].setText(name)
            self.values[k].setAccessibleName(name)
        for k in self.analysis_fields:
            self.analysis_grid.setRowVisible(
                self.values[k],
                k == "temperature_c"
                or (kind == "tran" and k in ("duration", "step"))
                or (kind == "ac" and k in ("start_hz", "end_hz", "per_decade")),
            )
        for k in self.source_fields:
            show = {
                "high": wave != "pwl" and (kind == "tran" or wave in ("dc", "sine")),
                "low": wave not in ("pwl", "dc"),
                "ac": kind == "ac",
                "hz": wave in ("sine", "square", "triangle"),
                "duty": wave == "square",
                "delay": wave not in ("dc", "pwl"),
                "edge": wave in ("step", "square", "pulse"),
                "width": wave == "pulse",
                "phase": wave == "sine",
            }[k]
            self.drive_grid.setRowVisible(
                self.values[k], show and (kind == "tran" or k in ("high", "low", "ac"))
            )
        self.pwl.setVisible(wave == "pwl")

    def import_samples(self):
        p, _ = QFileDialog.getOpenFileName(self, "导入时间、电压波形", "", "CSV (*.csv);;所有文件 (*)")
        if not p:
            return
        try:
            self.samples = samples_csv(p)
            self.pwl.setText(self.pwl_caption())
            self.values["duration"].setText(notation(self.samples[-1][0]))
            self.values["step"].setText(notation(self.samples[-1][0] / 5000))
            self.edited.emit()
        except (ValueError, OSError) as ex:
            QMessageBox.warning(self, "波形导入失败", str(ex))

    def data(self, title):
        def parse(fields, grid):
            return {
                k: numeric(self.values[k], title, self.labels[k].text().partition("  ")[2].replace(" ", ""))
                for k, title in fields.items()
                if grid.isRowVisible(self.values[k])
            }

        analysis = parse(self.analysis_fields, self.analysis_grid)
        if "per_decade" in analysis and int(analysis["per_decade"]) == analysis["per_decade"]:
            analysis["per_decade"] = int(analysis["per_decade"])
        drive = parse(self.source_fields, self.drive_grid) if not self.excitation.isHidden() else {}
        mapping = {}
        for line in self.mapping.toPlainText().splitlines():
            if not line.strip():
                continue
            node, sep, pins = line.partition("=")
            node = node.strip()
            if not sep or not node or node in mapping:
                raise DesignError("焊盘映射应使用 节点 = 焊盘，且节点不能重复")
            mapping[node] = [p.strip() for p in pins.split(",") if p.strip()]
        exp = replace(
            self.exp,
            name=title,
            mapping=mapping,
            circuit=self.net.toPlainText(),
            probes=[k.strip() for k in self.probes.toPlainText().splitlines() if k.strip()],
            analysis=replace(self.exp.analysis, kind=self.kind.currentData(), **analysis),
            source=replace(self.exp.source, wave=self.wave.currentData(), samples=self.samples, **drive),
        )
        return {"type": "circuit", "config": exp.data()}


class ModelInputs(QWidget):
    edited = Signal()
    network_loaded = Signal(str)

    def __init__(self, key, model, config, image=None, network=None):
        super().__init__()
        self.model = model
        self.key = key
        self.values = {}
        current = model.values(config.get("params"))
        self.last_valid = dict(current)
        self.sections = []
        self.hidden_keys = None
        root = layout(self, spacing=0)
        self.scroll, l = scroll_pane()
        root.addWidget(self.scroll)
        row(l, glyph("info", "teal"), (label(model.about, "sub", True), 1))
        from ..firmware.images import TARGETS, firmware
        from ..signals.lab import NETWORK_MODELS

        self.network = self.network_info = None
        if key in NETWORK_MODELS:
            self.link_info = label("", "sub", True)
            self.attach_button = btn(
                "导入 S 参数", "open", self.load_file, "mini", "载入 Touchstone，保留目前的激励和接收参数"
            )
            self.detach = btn("移除文件", "reset", self.remove_file, "mini", "恢复计算通道")
            row(l, self.attach_button, self.detach, None)
            l.addWidget(self.link_info)
            self.attach(network)
        elif network is not None:
            raise DesignError("请先选择支持 Touchstone 的实验")
        self.target = TARGETS.get(key)
        self.image = None
        if self.target:
            if image is not None:
                firmware(self.target, image)
                self.image = image
            self.fw_name = label("", "sub", True)
            self.open_elf = btn(
                "载入 ELF", "open", self.choose_elf, "mini", "读取本地 32 位 ELF 固件，随工程保存"
            )
            self.reset_elf = btn("恢复示例", "reset", self.clear_elf, "mini", "使用内置示例固件")
            row(l, self.open_elf, self.reset_elf, None)
            l.addWidget(self.fw_name)
            self.show_elf()
        elif image is not None:
            raise DesignError("请先选择固件实验")
        for i, (title, group) in enumerate(model.groups.items()):
            section = pane()
            l.addWidget(section)
            form = layout(section, spacing=10)
            form.addWidget(divider())
            heading(form, ("tune", "wire", "probe", "chart")[i % 4], title)
            grid = field_layout(form)
            self.sections.append((section, grid, tuple(group)))
            for name, field in group.items():
                val = current[name]
                if field.choices:
                    w = combo(field.choices)
                    w.setCurrentIndex(w.findData(val))
                    w.currentIndexChanged.connect(self.edited)
                else:
                    if isinstance(val, str):
                        w = QLineEdit(val)
                        w.setMaxLength(4096)
                    else:
                        w = text_number(name, val)
                        if (
                            field.integer
                            or field.unit
                            in (
                                "",
                                "Bd",
                                "%",
                                "°",
                                "°C",
                                "λ",
                                "m",
                                "mm",
                                "µm",
                                "mW",
                                "nΩ·m",
                                "dB",
                                "dBi",
                                "dB/m",
                                "UI",
                            )
                            or abs(val) >= 1e5
                            and field.unit not in ("Hz", "bit/s")
                        ):
                            w.setText(fmt(val))
                    w.textChanged.connect(self.edited)
                self.values[name] = w
                bind(grid, field.label + ("  " + field.unit if field.unit else ""), w, field.tip)
        l.addWidget(divider())
        l.addWidget(
            label(
                "按栏目标注的单位填写，也可写 100MHz、2.2kΩ 或 30ps。单独的 k 表示千，meg 表示百万。",
                "sub",
                True,
            )
        )
        l.addStretch()

        self.arrange()

    def arrange(self, routed=False):
        from ..signals.controls import inactive

        selected = {k: w.currentData() for k, w in self.values.items() if isinstance(w, QComboBox)}
        if "tand" in self.values:
            try:
                selected["tand"] = self.model.fields["tand"].check(self.values["tand"].text())
            except ValueError:
                pass
        hidden = inactive(self.key, selected, routed=routed, network=self.network_info)
        if hidden == self.hidden_keys:
            return
        self.hidden_keys = hidden
        for section, grid, keys in self.sections:
            section.setVisible(any(key not in hidden for key in keys))
            for key in keys:
                grid.setRowVisible(self.values[key], key not in hidden)

    def attach(self, packet):
        from ..signals.report import engineering as eng
        from ..signals.touchstone import read_network

        if packet is not None:
            net = read_network(packet)
            self.link_info.setText(
                f"{net.name[:26]}    ·    {net.nports} 端口\n{eng(net.frequency[0], 'Hz', 4)} – {eng(net.frequency[-1], 'Hz', 4)}   ·   {len(net.frequency)} 点"
            )
            self.link_info.setToolTip(net.name + "\nSHA-256  " + net.sha256)
        else:
            self.link_info.setText(
                "可载入 s1p 实测负载。"
                if self.key == "rfmatch"
                else "未载入文件时展示内置网络。"
                if self.key == "touchstone"
                else "可用 s2p 或 s4p 替换通道，保留激励设置。"
            )
            self.link_info.setToolTip("")
        self.network_info = net if packet is not None else None
        self.network = packet
        self.detach.setEnabled(packet is not None)

    def load_file(self):
        from ..signals.touchstone import attach_network

        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Touchstone 网络", "", "Touchstone (*.s*p *.S*P *.ts *.TS);;所有文件 (*)"
        )
        if not path:
            return
        try:
            self.attach(attach_network(path))
            self.network_loaded.emit(str(path))
            if self.key == "rfmatch":
                freq = self.network_info.frequency
                points = freq[freq > 0]
                spec = self.model.fields["monitor"]
                try:
                    current = spec.check(self.values["monitor"].text())
                except ValueError:
                    current = None
                if len(points) and current is not None and not points[0] <= current <= points[-1]:
                    from ..signals.report import engineering

                    hz = float(points[len(points) // 2])
                    if spec.lo <= hz <= spec.hi:
                        self.values["monitor"].setText(notation(hz))
                        self.link_info.setText(
                            self.link_info.text()
                            + "\n原匹配频率超出文件频带，已选取 "
                            + engineering(hz, "Hz", 6)
                        )
        except (OSError, ValueError, TypeError) as e:
            QMessageBox.warning(self, "无法载入 S 参数", str(e))
            return
        self.edited.emit()

    def remove_file(self):
        self.attach(None)
        self.edited.emit()

    def show_elf(self):
        digest = self.image["sha256"] if self.image else self.target.digest
        name = self.image["name"] if self.image else self.target.part + ".elf"
        self.reset_elf.setEnabled(bool(self.image))
        self.fw_name.setText((name if len(name) < 24 else name[:20] + "…") + "   ·   " + digest[:10])
        self.fw_name.setToolTip(name + "\nSHA-256  " + digest)

    def clear_elf(self):
        self.image = None
        self.show_elf()
        self.edited.emit()

    def choose_elf(self):
        from ..firmware.images import attach_elf

        file, _ = QFileDialog.getOpenFileName(
            self, "选择 " + self.target.name + " 裸机固件", "", "程序镜像 (*.elf *.ELF)"
        )
        if not file:
            return
        try:
            self.image = attach_elf(file, self.target)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "固件导入失败", str(e))
            return
        self.show_elf()
        self.edited.emit()

    def data(self, title):
        from ..signals.controls import EXCLUSIVE

        values = {
            k: w.currentData() if isinstance(w, QComboBox) else w.text() for k, w in self.values.items()
        }
        # Do not let an incomplete field in an inactive section block a run.
        for k in self.hidden_keys & values.keys():
            if isinstance(self.values[k], QLineEdit):
                try:
                    self.model.fields[k].check(values[k])
                except ValueError:
                    values[k] = self.last_valid[k]
        for k in self.hidden_keys & EXCLUSIVE.get(self.key, set()):
            values[k] = self.model.fields[k].default
        self.last_valid = self.model.values(values)
        data = {"type": self.key, "config": dict(name=title, params=self.last_valid.copy())}
        if self.network is not None:
            data["network"] = self.network
        if self.image:
            data["firmware"] = self.image
        return data
