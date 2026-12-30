"""Signal display shared by the circuit, interface and firmware laboratories."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QHeaderView,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QWidget,
)

from ..signals.charts import modes
from ..signals.report import LABELS, PALETTE, engineering, failed_checks
from .chartview import ChartView
from .palette import colors
from .scope import Scope
from .style import btn, divider, fill_table, label, layout, pane, table
from .workspace import ElidedLabel


def cells(t, head, rows, w=100):
    t.clearContents()
    t.setColumnCount(len(head))
    t.setHorizontalHeaderLabels(head)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    t.horizontalHeader().setMinimumSectionSize(w)
    t.horizontalHeader().setStretchLastSection(True)
    fill_table(t, rows)
    t.resizeColumnsToContents()
    for i in range(len(head)):
        t.setColumnWidth(i, min(360, max(t.columnWidth(i) + 14, w)))


def statistics(c):
    stats = c.stats()
    keys = {
        "time": [
            "max",
            "min",
            "pp",
            "rms",
            "mean",
            "frequency_hz",
            "duty_pct",
            "rise_s",
            "fall_s",
            "peak",
            "threshold",
        ],
        "frequency": ["min_db", "min_hz", "max_db", "peak_hz"]
        if "rf" in c.info
        else ["first_db", "max_db", "minus_3db_hz", "peak_hz"],
        "point": ["value"],
    }.get(c.axis, ["min", "max"])
    rows = []
    for k, s in stats.items():

        def value(key, k=k, s=s):
            unit = {
                "frequency_hz": "Hz",
                "rise_s": "s",
                "fall_s": "s",
                "duty_pct": "%",
                "first_db": "dB",
                "max_db": "dB",
                "min_db": "dB",
                "min_hz": "Hz",
                "peak_hz": "Hz",
                "minus_3db_hz": "Hz",
            }.get(key, c.units[k])
            return engineering(s[key], unit, 6)

        rows.append([k] + [value(key) for key in keys])
    return ["测点"] + [LABELS[key].split(" Hz")[0].split(" s")[0].split(" %")[0] for key in keys], rows


class WavePane(QWidget):
    def __init__(self, *, inspect_only=False, compact=False):
        super().__init__()
        self.inspect_only = inspect_only
        self.reference = None
        self.switches = {}
        self.setMinimumWidth(340)
        root = layout(self, spacing=0)
        self.plot = panel = pane()
        plot_layout = layout(panel, spacing=0)
        top = pane("bar")
        plot_layout.addWidget(top)
        h = layout(top, row=True, margin=(8, 3, 8, 3) if compact else (12, 6, 10, 6), spacing=5)
        self.caption = ElidedLabel("heading")
        self.caption.setText("示波器")
        self.view_mode = QComboBox()
        self.view_mode.setAccessibleName("切换分析图")
        self.view_mode.setMinimumContentsLength(7)
        self.view_mode.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.view_mode.setFixedWidth(143)
        self.view_mode.currentIndexChanged.connect(self.change_mode)
        self.view_mode.hide()
        h.addWidget(self.view_mode)
        h.addWidget(self.caption, 1)
        self.scope = Scope()
        self.keep = btn(
            "保留对比", "compare", self.pin, "flat", "保留本次结果。下一次运行时，相同通道将叠加虚线。"
        )
        self.keep.setCheckable(True)
        self.keep.setEnabled(False)
        self.reference_button = btn(
            "参考 CSV", "probe", style="flat", tip="导入电压或电流参考波形，按触发点对照"
        )
        self.reference_button.setEnabled(False)
        h.addWidget(self.reference_button)
        h.addWidget(self.keep)
        self.tools = [divider(True)]
        h.addWidget(self.tools[0])
        for icon, help_text, f in [
            ("minus", "缩小", lambda: self.scope.zoom(0.65)),
            ("plus", "放大", lambda: self.scope.zoom(1.6)),
            ("fit", "显示完整波形", self.scope.fit),
        ]:
            self.tools.append(btn("", icon, f, "tool", help_text))
            h.addWidget(self.tools[-1])
        self.legend = QScrollArea()
        self.legend.setWidgetResizable(True)
        self.legend.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.legend.setFixedHeight(41)
        self.legend.setStyleSheet(
            "QScrollArea {background:#101e2c} QScrollBar:horizontal {height:5px;background:#101e2c}"
        )
        self.legend.hide()
        plot_layout.addWidget(self.legend)
        self.graphs = QStackedWidget()
        self.chart = ChartView()
        if compact:
            self.scope.setMinimumHeight(self.chart.minimumHeight())
        self.graphs.addWidget(self.scope)
        self.graphs.addWidget(self.chart)
        self.chart.probed.connect(self.report_probe)
        plot_layout.addWidget(self.graphs, 1)
        self.coords = ElidedLabel("sub")
        self.coords.setAccessibleName("双游标横坐标与间隔")
        self.tip = label("左键 A   ·   右键 B   ·   滚轮缩放", "sub")
        self.tip.setToolTip(self.scope.toolTip())
        band = pane("strip")
        bar = layout(band, row=True, margin=(10, 3, 10, 3) if compact else (14, 8, 14, 8))
        bar.addWidget(self.coords, 1)
        bar.addWidget(self.tip)
        plot_layout.addWidget(band)
        self.tabs = QTabWidget()
        self.stats = table([])
        self.cursors = table(["通道", "游标 A", "游标 B", "B − A"])
        self.detail = table(["专项检查", "读数"])
        self.events = table([])
        self.events.cellClicked.connect(self.find_event)
        self.note = QPlainTextEdit()
        self.note.setReadOnly(True)
        self.note.setMinimumHeight(54)
        self.note.setFrameStyle(0)
        self.tabs.addTab(self.stats, "测量值")
        self.tabs.addTab(self.cursors, "双游标")
        self.tabs.addTab(self.detail, "专项检查")
        self.tabs.addTab(self.events, "事件")
        self.tabs.addTab(self.note, "模型说明")
        self.probe = table(["读数", "数值"])
        self.tabs.addTab(self.probe, "图上读数")
        self.tabs.setTabVisible(5, False)
        self.tabs.setTabVisible(2, False)
        self.tabs.setTabVisible(3, False)
        self.tabs.setMinimumHeight(115)
        self.tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        if compact:
            self.split = QTabWidget()
            self.split.setAccessibleName("波形与分析结果")
            self.split.addTab(panel, "波形图")
            self.split.addTab(self.tabs, "测量与分析")
        else:
            self.split = QSplitter(Qt.Vertical)
            self.split.setChildrenCollapsible(False)
            self.split.setHandleWidth(3)
            self.split.addWidget(panel)
            self.split.addWidget(self.tabs)
            self.split.setStretchFactor(0, 1)
            self.split.setStretchFactor(1, 0)
            self.split.setSizes([550, 202])
        root.addWidget(self.split)
        self.scope.cursorMoved.connect(self.update_readings)

    def change_mode(self):
        c = self.scope.capture
        if not c:
            return
        mode = self.view_mode.currentData()
        special = bool(mode)
        show_scope = not special
        self.graphs.setCurrentWidget(self.chart if special else self.scope)
        self.legend.setVisible(show_scope)
        self.keep.setVisible(show_scope and c.axis != "point" and not self.inspect_only)
        self.reference_button.setVisible(show_scope and c.axis == "time" and not self.inspect_only)
        for t in self.tools:
            t.setVisible(show_scope and c.axis != "point" and len(c.x) > 1)
        self.tabs.setTabVisible(1, show_scope and c.axis != "point" and len(c.x) > 1)
        self.tabs.setTabVisible(5, special)
        if special:
            self.caption.setText(c.info.get("title", ""))
            self.chart.show_chart(c, mode)
            self.tip.setText("单击读数   ·   ← → 逐点移动   ·   双击复位")
            self.tip.setToolTip(self.chart.toolTip())
        else:
            self.chart.clear()
            self.compare()
            self.update_readings()
            self.tip.setText("左键 A   ·   右键 B   ·   滚轮缩放" if len(c.x) > 1 else "")
            self.tip.setToolTip(self.scope.toolTip())

    def report_probe(self):
        if not self.chart.chart:
            return
        rows = list(self.chart.read().items())
        fill_table(self.probe, rows)
        summary = "      ".join(f"{key}   {val}" for key, val in rows)
        self.coords.setText(summary)
        self.coords.setToolTip(summary)

    def resizeEvent(self, e):
        self.tip.setVisible(
            self.width() >= 760 and bool(self.scope.capture and self.scope.capture.axis != "point")
        )
        self.reference_button.setText("参考 CSV" if self.width() >= 660 else "")
        self.keep.setText(("移除对比" if self.reference else "保留对比") if self.width() > 490 else "")
        super().resizeEvent(e)

    def update_readings(self):
        if self.chart.isVisible() and self.chart.chart:
            return
        self.coords.setText(self.scope.cursor_summary())
        self.coords.setToolTip(self.scope.cursor_summary())
        fill_table(self.cursors, self.scope.readings())

    def pin(self):
        if self.reference is not None:
            self.reference = None
        elif self.scope.capture is not None and not self.scope.stale:
            self.reference = self.scope.capture
        self.compare()

    def compare(self):
        c = self.scope.capture
        other = self.reference
        self.scope.comparison = {}
        text = (
            {
                "point": "直流工作点",
                "time": "示波器",
                "frequency": "频率响应",
                "sweep": "参数扫描",
                "angle": "方向图",
            }.get(c.axis, "")
            if c
            else "示波器"
        )
        if other:
            if c and other is not c and c.axis == other.axis and c.axis != "point":
                for k, (v, u) in other.channels().items():
                    if k in self.scope.curves and u == self.scope.curves[k][1]:
                        self.scope.comparison[k] = np.interp(c.x, other.x, v, left=np.nan, right=np.nan)
            mark = "虚线对比" if self.scope.comparison else "已保留" if other is c else "无匹配通道"
            text += "    /    " + mark + "  " + str(other.info.get("title", ""))
        elif c and c.reference:
            key = c.info["comparison"]["channel"]
            self.scope.comparison[key] = np.interp(
                c.x, c.reference.x, c.reference.values["参考"], left=np.nan, right=np.nan
            )
            text += "    /    虚线为参考波形  " + key
        self.keep.setChecked(bool(other))
        self.keep.setText(("移除对比" if other else "保留对比") if self.width() > 490 else "")
        self.keep.setEnabled(bool(other) or bool(c and not self.scope.stale and c.axis != "point"))
        if not self.view_mode.currentData():
            self.caption.setText(text)
        self.scope.update()

    def choose_channels(self):
        from .channels import Channels

        dialog = Channels(self, self.scope)
        if dialog.exec():
            self.set_legend(dialog.selected())
        dialog.deleteLater()

    def set_legend(self, selection):
        self.switches = {}
        content = QWidget()
        content.setObjectName("legend")
        content.setStyleSheet("""
           QWidget#legend{background:#101e2c}
           QPushButton{color:#9bb0c1;background:#101e2c;border:1px solid #334a60;padding:2px 9px;border-radius:5px}
           QPushButton:checked{color:#f5faff;background:#22374b;border-color:#354d63}
           QPushButton:hover,QPushButton:focus{border-color:#55d9bd}
        """)
        h = layout(content, row=True, margin=(12, 3, 12, 2), spacing=6)
        many = len(self.scope.curves) > 14
        if many:
            self.choose_keys = btn("选择通道", "tune", self.choose_channels, tip="搜索并选择要显示的通道")
            h.addWidget(self.choose_keys)
        for i, k in enumerate(self.scope.curves):
            if many and k not in selection:
                continue
            w = btn(k.replace("&", "&&"), tip="显示或隐藏 " + k)
            px = QPixmap(12, 4)
            px.fill(QColor(PALETTE[i % len(PALETTE)]))
            w.setIcon(QIcon(px))
            w.setCheckable(True)
            w.setChecked(k in selection)
            self.switches[k] = w
            h.addWidget(w)
            w.toggled.connect(self.update_selection)
        h.addStretch()
        self.legend.setWidget(content)
        self.update_selection()

    def update_selection(self):
        self.scope.set_selected([k for k, w in self.switches.items() if w.isChecked()])

    def find_event(self, index, column):
        scope = self.scope
        if scope.capture and scope.capture.axis == "time" and index < len(scope.capture.events):
            t = scope.capture.events[index].get("time_s")
            if t is None:
                return
            if self.view_mode.currentData():
                self.view_mode.setCurrentIndex(0)
            if not scope.start <= t <= scope.stop:
                radius = 0.5 * (scope.stop - scope.start)
                scope.window(t - radius, t + radius)
            scope.cursors[0] = t
            scope.active = 0
            scope.update()
            self.update_readings()
            if isinstance(self.split, QTabWidget):
                self.split.setCurrentIndex(0)

    def set_capture(self, c):
        if isinstance(self.split, QTabWidget):
            self.split.setCurrentIndex(0)
        old = (
            list(self.scope.selected)
            if self.scope.curves and list(c.channels()) == list(self.scope.curves)
            else None
        )
        old_mode = self.view_mode.currentData() if old else None
        self.chart.clear()
        self.view_mode.blockSignals(True)
        self.view_mode.clear()
        self.view_mode.addItem(
            {"time": "时域波形", "frequency": "幅值与相位", "angle": "角度曲线"}.get(c.axis, "曲线"), ""
        )
        for code, title in modes(c).items():
            self.view_mode.addItem(title, code)
        ix = self.view_mode.findData(old_mode) if old_mode is not None else -1
        primary = 1 if self.view_mode.count() > 1 and self.view_mode.itemData(1) != "response" else 0
        self.view_mode.setCurrentIndex(ix if ix >= 0 else primary)
        self.view_mode.setVisible(self.view_mode.count() > 1)
        self.view_mode.setEnabled(True)
        self.view_mode.blockSignals(False)
        self.scope.set_capture(c)
        self.tip.setVisible(self.width() >= 760 and c.axis != "point")
        self.scope.setCursor(Qt.ArrowCursor if c.axis == "point" else Qt.CrossCursor)
        for control in [*self.tools, self.keep]:
            control.setVisible(c.axis != "point")
        self.reference_button.setVisible(c.axis == "time")
        self.reference_button.setEnabled(
            c.axis == "time" and any(v in ("V", "A") for v in c.units.values())
        )
        self.set_legend(old or self.scope.selected)
        self.compare()
        cells(self.stats, *statistics(c), w=97)
        fill_table(self.detail, list(c.info.get("readings", {}).items()))
        for i in range(self.detail.rowCount()):
            item = self.detail.item(i, 1)
            if "通过" in item.text():
                bad = "未通过" in item.text()
                item.setForeground(QColor(colors()["error" if bad else "ok"]))
                item.setBackground(QColor(colors()["errorbg" if bad else "okbg"]))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
        self.tabs.setTabVisible(1, c.axis != "point")
        self.tabs.setTabVisible(2, bool(c.info.get("readings")))
        self.tabs.setTabVisible(3, bool(c.events))
        if c.events:
            keys = list(dict.fromkeys(k for record in c.events for k in record))
            labels = {
                "time_s": "时间",
                "bit": "位序",
                "byte": "字节序",
                "slot": "位",
                "logic": "逻辑值",
                "value": "逻辑值",
                "mosi_v": "MOSI",
                "sda_v": "SDA",
                "diff_v": "差分电压",
                "margin_v": "电平裕量",
                "value_v": "采样电压",
                "margin_s": "时间裕量",
                "setup_s": "建立",
                "hold_s": "保持",
                "event": "事件",
                "pin": "引脚",
                "adc": "转换码",
                "index": "采样序号",
                "estimate_v": "重建电压",
                "phase": "相位",
                "free_s": "空档",
                "overlap_s": "重叠时长",
                "input_v": "输入",
                "held_v": "保持",
                "error_v": "误差",
                "time_ns": "时间 ns",
                "action": "事件",
                "node_v": "电容电压",
            }

            def show(k, x):
                u = {"s": "s", "v": "V", "a": "A"}.get(k.rpartition("_")[2])
                return engineering(x, u, 7) if u and isinstance(x, (float, int)) else x

            cells(
                self.events,
                [labels.get(k, k) for k in keys],
                [[show(k, record.get(k, "")) for k in keys] for record in c.events[:3000]],
            )
            self.tabs.setTabText(
                3, "事件 · " + str(len(c.events)) if len(c.events) <= 3000 else "前 3000 条事件"
            )
        self.tabs.setCurrentIndex(2 if c.info.get("readings") else 0)
        notes = [str(c.info.get("engine", "")) + "    ·    " + format(len(c.x), ",") + " 个采样点"]
        if failures := failed_checks(c.info):
            notes.append("未通过的检查\n" + "\n".join(failures))
        if c.info.get("current_reference"):
            notes.append(str(c.info["current_reference"]))
        notes.extend(map(str, c.info.get("warnings", [])))
        if c.axis == "time":
            notes.append(
                "频率按同向过门限的周期中位数计算。门限为测量范围中点，边沿取 10% 到 90%。非周期波形的高电平占比按当前分析时间窗计算。"
            )
        elif c.axis == "frequency":
            notes.append(
                "幅值为 20 log₁₀ |x|，基准为通道的一个单位。截止频率按首次下降至起始幅值的 1/√2 计算。"
            )
        if c.info.get("board"):
            board = c.info["board"]
            notes.extend(
                [board["board"] + "   /   " + board["condition"]]
                + [
                    f"{k}  →  {info['net']}    " + ", ".join(info["pads"])
                    for k, info in board["mapping"].items()
                ]
            )
        self.note.setPlainText("\n\n".join(notes))
        self.tabs.setEnabled(True)
        self.change_mode()

    def invalidate(self):
        if self.scope.capture is None:
            return
        self.scope.stale = True
        self.chart.stale = True
        self.view_mode.setEnabled(False)
        self.chart.update()
        self.reference_button.setEnabled(False)
        self.tabs.setEnabled(False)
        self.keep.setEnabled(self.reference is not None)
        self.scope.update()
