"""One parameter, several operating points, and a shared scope for the lab."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QProgressBar,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QWidget,
)

from ..board import DesignError
from ..signals.report import PALETTE
from ..signals.sweep import PREFERRED, parameters, run_cases
from ..signals.sweep_results import common_traces, comparison_table, export_sweep, overlay, successful
from .labinputs import combo
from .palette import colors
from .scope import Scope
from .style import btn, divider, fill_table, glyph, icon, label, layout, pane, row, set_glyph, state, table
from .wavepane import WavePane, cells
from .workspace import ElidedLabel


class SweepWorker(QThread):
    progress = Signal(int, str)

    def __init__(self, dialog, export=None):
        super().__init__(dialog)
        self.project = dialog.parent().project
        self.cases = dialog.cases
        self.variable = dialog.variable
        self.trace = dialog.trace.currentText()
        self.export = export
        self.staging = None
        self.cancelled = False
        self.error = ""
        self.path = None

    def cancel(self):
        # QThread clears its interrupt flag when the thread finishes. The UI
        # still needs the cancellation decision when it receives finished.
        self.cancelled = True
        self.requestInterruption()

    def run(self):
        def stop():
            return self.cancelled or self.isInterruptionRequested()

        try:
            if self.export:
                self.staging = TemporaryDirectory(prefix=".sf-", dir=self.export.parent)
                folder = Path(self.staging.name) / "out"
                self.path = export_sweep(folder, self.variable, self.cases, self.trace, stop)
            else:
                run_cases(self.cases, self.project, self.progress.emit, stop)
        except Exception as exc:  # noqa: BLE001 - display the diagnostic in the dialog
            self.error = str(exc) or type(exc).__name__

    def finish_export(self):
        if self.staging is None:
            return
        # Commit on the GUI thread so a late Cancel or Close wins even when
        # the exporter has already returned and finished is still queued.
        with self.staging:
            if self.cancelled or self.error:
                return
            if self.export.exists():
                raise FileExistsError(f"导出目录已被占用，请重新导出：{self.export}")
            self.path.parent.rename(self.export)
            self.path = self.export / self.path.name


class SweepDialog(QDialog):
    completed = Signal(bool)

    def __init__(self, lab, data):
        super().__init__(lab)
        self.base = data
        self.options = parameters(data)
        if not self.options:
            raise DesignError("当前实验没有可扫描的数值参数")
        self.worker = None
        self.cases = []
        self.saved = False
        self.pending_close = False
        self.buttons = {}
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint)
        self.setWindowTitle("多工况对比　·　" + data["config"].get("name", "信号与电路"))
        self.setWindowIcon(icon("logo"))
        area = self.screen().availableGeometry()
        compact = area.height() < 570
        self.setMinimumSize(730, 400 if compact else 525)
        self.resize(min(1190, area.width() - 42), min(812, area.height() - (40 if compact else 70)))
        body = layout(self, spacing=0)
        header = pane("bar")
        body.addWidget(header)
        top = layout(header, margin=(12, 5, 12, 5) if compact else (16, 10, 16, 9), spacing=6)
        self.parameter = combo({k: p.label for k, p in self.options.items()})
        self.parameter.setFixedWidth(217)
        self.parameter.setAccessibleName("扫描参数")
        self.values = QLineEdit()
        self.values.setMaxLength(512)
        self.values.setClearButtonEnabled(True)
        self.values.setAccessibleName("各工况数值，逗号分开")
        self.defaults = btn("建议值", "reset", self.populate, "flat", "按原值填入一组对比数值")
        self.run_button = btn("运行对比", "play", self.start, "primary", "依次计算所有工况   F5")
        self.header_layout = top
        self.values_below = False
        self.controls = row(
            top,
            glyph("compare", "teal", 21),
            label("多工况对比", "title"),
            self.parameter,
            (self.values, 1),
            self.defaults,
            self.run_button,
        )
        self.setting = ElidedLabel()
        top.addWidget(self.setting)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(3)
        self.progress.setTextVisible(False)
        self.progress.hide()
        body.addWidget(self.progress)
        top_pane = pane()
        up = layout(top_pane, spacing=0)
        tools = layout(row=True, margin=(14, 5, 14, 5))
        up.addLayout(tools)
        tools.addWidget(label("叠加通道", "heading"))
        self.trace = QComboBox()
        self.trace.setAccessibleName("选择叠加通道")
        self.trace.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.trace.setMinimumContentsLength(11)
        self.trace.setMaximumWidth(310)
        tools.addWidget(self.trace, 1)
        self.coordinates = ElidedLabel()
        tools.addWidget(self.coordinates, 2)
        self.scope = Scope()
        self.scope.setMinimumHeight(148 if compact else 158)
        self.scope.cursorMoved.connect(self.cursor)
        self.scope.pending = "填写各组数值后，按 F5 叠加波形"
        tools.addWidget(btn("复位", "fit", self.scope.fit, "flat", "复位缩放与双游标"))
        up.addWidget(self.scope, 1)
        self.legend = QScrollArea()
        self.legend.setAccessibleName("工况曲线图例")
        self.legend.setWidgetResizable(True)
        self.legend.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.legend.setFixedHeight(40)
        self.legend.setStyleSheet(
            "QScrollArea {background:#101e2c;border:0} QScrollBar:horizontal {height:6px;background:#101e2c}"
        )
        content = QWidget()
        content.setStyleSheet("QWidget{background:#101e2c}")
        self.leg = layout(content, row=True, margin=(10, 0, 10, 6), spacing=5)
        self.legend.setWidget(content)
        up.addWidget(self.legend)
        self.tabs = QTabWidget()
        self.results = table([])
        self.results.setAccessibleName("工况读数对照")
        rows = self.results.verticalHeader()
        rows.setMinimumSectionSize(32)
        rows.setMaximumSectionSize(96)
        rows.setSectionResizeMode(QHeaderView.ResizeToContents)
        self.results.setSelectionBehavior(QAbstractItemView.SelectColumns)
        self.results.horizontalHeader().setSectionsClickable(True)
        self.results.horizontalHeader().sectionClicked.connect(self.choose_column)
        self.results.cellDoubleClicked.connect(self.inspect_column)
        self.results.horizontalHeader().setStretchLastSection(False)
        self.cursors = table(["工况", "游标 A", "游标 B", "差值 B − A"])
        self.tabs.addTab(self.results, "各组读数")
        self.tabs.addTab(self.cursors, "双游标")
        self.tabs.setMinimumHeight(116)
        if compact:
            self.split = QTabWidget()
            self.split.setAccessibleName("多工况结果")
            self.split.addTab(top_pane, "叠加波形")
            self.split.addTab(self.tabs, "工况对比")
        else:
            self.split = QSplitter(Qt.Vertical)
            self.split.setChildrenCollapsible(False)
            self.split.setHandleWidth(4)
            self.split.addWidget(top_pane)
            self.split.addWidget(self.tabs)
            self.split.setSizes([390, 245])
        body.addWidget(self.split, 1)
        foot = pane("strip")
        body.addWidget(foot)
        bottom = layout(foot, row=True, margin=(12, 4, 12, 4) if compact else (12, 7, 12, 7), spacing=5)
        self.state = label("就绪", "state")
        bottom.addWidget(self.state)
        self.hint = ElidedLabel()
        bottom.addWidget(self.hint, 1)
        self.detail = btn("查看本组", "scope", self.inspect, "flat", "选择结果列后查看该组波形与完整分析")
        self.save = btn(
            "加入工程", "save", self.store, "flat", "将计算成功的工况作为独立实验添加到当前工程"
        )
        self.output = btn("导出对比", "export", self.export, "flat", "保存对比报告、每组数据、波形和实验")
        for w in (self.detail, self.save, self.output):
            bottom.addWidget(w)
        bottom.addWidget(divider(True))
        bottom.addWidget(btn("关闭", fn=self.reject))
        self.results.currentCellChanged.connect(self.update_detail)
        self.trace.currentIndexChanged.connect(self.show_trace)
        self.values.textChanged.connect(self.invalidate)
        self.values.textChanged.connect(self.values.setToolTip)
        self.values.textChanged.connect(self.fit_values)
        self.values.returnPressed.connect(self.start)
        self.parameter.currentIndexChanged.connect(self.populate)
        QShortcut(QKeySequence("F5"), self, activated=self.start)
        preferred = PREFERRED.get(data["type"], "C1" if "C1" in self.options else "R1")
        if preferred not in self.options:
            preferred = next(
                (k for k in ("edge", "monitor", "tan_delta", "zref", "loss") if k in self.options),
                preferred,
            )
        self.parameter.setCurrentIndex(max(0, self.parameter.findData(preferred)))
        self.populate()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_values()

    def fit_values(self):
        """Keep a long sweep visible below the controls without changing its contents."""
        margins = self.header_layout.contentsMargins()
        fixed = sum(self.controls.itemAt(i).sizeHint().width() for i in (0, 1, 2, 4, 5))
        available = self.width() - fixed - margins.left() - margins.right() - 5 * self.controls.spacing()
        needed = self.values.fontMetrics().horizontalAdvance(self.values.text()) + 52
        below = needed > available
        if self.values_below == below:
            return
        self.values_below = below
        self.controls.takeAt(3)
        if below:
            self.controls.insertStretch(3)
            self.header_layout.insertWidget(1, self.values)
        else:
            self.header_layout.removeWidget(self.values)
            self.controls.insertWidget(3, self.values, 1)

    def message(self, title, text, mode=""):
        self.state.setText(title)
        state(self.state, "status", mode)
        self.hint.setText(str(text).replace("\n", "  "))
        self.hint.setToolTip(str(text))

    def populate(self):
        self.variable = self.options[self.parameter.currentData()]
        p = self.variable
        self.parameter.setToolTip(f"{p.label}   ·   {p.key}\n{p.spec.tip}")
        unit = p.spec.unit or "无量纲"
        note = f"原值 {p.show(p.value)}    ·    按 {unit} 填写 2 至 8 组数值，逗号分隔。k 表示千，meg 表示百万，m 表示千分之一。"
        self.setting.setText(note)
        self.setting.setToolTip(note)
        self.values.setText(p.suggestion())
        self.invalidate()

    def invalidate(self):
        self.cases = []
        self.saved = False
        self.results.setRowCount(0)
        self.results.setColumnCount(0)
        self.trace.clear()
        self.scope.pending = "填写各组数值后，按 F5 叠加波形"
        self.scope.set_capture(None)
        self.legend.hide()
        self.busy(False)
        self.message("就绪", "只改变选中的参数，原实验保持不变。")

    def busy(self, running):
        for w in (self.values, self.defaults, self.parameter):
            w.setEnabled(not running)
        finished = bool(self.cases) and not running
        self.trace.setEnabled(finished and self.trace.count() > 0)
        self.save.setEnabled(finished and not self.saved and bool(successful(self.cases)))
        self.output.setEnabled(finished)
        self.detail.setEnabled(finished and self.results.currentColumn() > 0)
        self.run_button.setText("取消" if running else "运行对比")
        set_glyph(self.run_button, "stop" if running else "play")
        self.progress.setVisible(running)

    def start(self):
        if self.worker:
            self.worker.cancel()
            self.message("停止中", "已请求取消", "warn")
            return
        self.invalidate()
        try:
            self.cases = self.variable.vary(self.base, self.values.text())
        except ValueError as exc:
            self.message("检查数值", exc, "error")
            self.values.setFocus()
            return
        self.progress.setRange(0, len(self.cases))
        self.progress.setValue(0)
        self.launch()

    def launch(self, export=None):
        self.busy(True)
        self.worker = SweepWorker(self, export)
        self.worker.progress.connect(self.progressed)
        self.worker.finished.connect(self.done_work)
        self.worker.start()

    def progressed(self, index, text):
        if not self.worker or self.worker.cancelled:
            return
        self.progress.setValue(index - 1)
        self.message(f"计算中　{index} / {len(self.cases)}", f"{self.variable.spec.label} = {text}", "busy")

    def done_work(self):
        task = self.worker
        self.worker = None
        try:
            task.finish_export()
        except OSError as exc:
            task.error = str(exc) or type(exc).__name__
        self.busy(False)
        ok = False
        if task.cancelled or task.error:
            if not task.export:
                self.invalidate()
            if task.cancelled:
                hint = "导出已取消，可重新导出本次结果。" if task.export else "未完成的结果不计入对比。"
                self.message("已取消", hint, "warn")
            else:
                self.message("失败", task.error, "error")
        elif task.export:
            ok = True
            self.message("已导出", task.path, "ok")
        else:
            self.display()
            ok = all(c.capture for c in self.cases)
        task.deleteLater()
        self.completed.emit(ok)
        if self.pending_close:
            super().reject()

    def display(self):
        table = self.results
        headers, rows = comparison_table(self.cases)
        cells(table, headers, rows, w=125)
        table.horizontalHeader().setStretchLastSection(False)
        metrics = table.horizontalHeader().fontMetrics()
        width = max(metrics.horizontalAdvance(text) for text in headers)
        table.horizontalHeader().setMinimumSectionSize(max(160, width + 28))
        for column, text in enumerate(headers):
            table.horizontalHeaderItem(column).setToolTip(text)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        table.setColumnWidth(0, 170 if table.width() < 950 else 199)
        table.setWordWrap(True)
        for i, values in enumerate(rows):
            for j, v in enumerate(values[1:], 1):
                if "通过" not in v and v != "计算失败":
                    continue
                bad = "未通过" in v or v == "计算失败"
                item = table.item(i, j)
                # Keep the verdict together when a reading wraps near the right edge.
                reading, _, verdict = v.rpartition("   ")
                if reading and verdict in ("通过", "未通过"):
                    item.setText(reading.rstrip() + "\n" + verdict)
                item.setForeground(QColor(colors()["error" if bad else "ok"]))
                item.setBackground(QColor(colors()["errorbg" if bad else "okbg"]))
        good = successful(self.cases)
        n = len(good)
        if n:
            table.setCurrentCell(0, good[0].index)
            table.clearSelection()
        self.tabs.setCurrentIndex(0)
        self.trace.addItems(common_traces(self.cases))
        if isinstance(self.split, QTabWidget):
            self.split.setCurrentIndex(0 if self.trace.count() else 1)
        self.busy(False)
        if not n:
            self.message("计算失败", self.cases[0].error, "error")
            return
        failed = len(self.cases) - n
        warnings = sum(c.status == "有未通过项" for c in good)
        if failed:
            self.message("部分完成", f"{n} 组已计算，{failed} 组失败。表格内可查看诊断。", "error")
        elif warnings:
            self.message(f"已计算 {n} 组", f"{warnings} 组存在未通过项。双击结果列可查看该组。", "warn")
        else:
            self.message(f"已计算 {n} 组", "双击结果列查看单组。叠加图只显示共同采样区间。", "ok")

    def show_trace(self):
        while self.leg.count():
            item = self.leg.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.buttons = {}
        name = self.trace.currentText()
        if not name:
            return
        try:
            graph = overlay(self.cases, name)
        except DesignError as exc:
            self.scope.pending = str(exc)
            self.scope.set_capture(None)
            self.legend.hide()
            return
        self.scope.set_capture(graph)
        for i, key in enumerate(graph.lines):
            button = btn(key, style="mini", tip=f"{key}　单击显示或隐藏")
            button.setCheckable(True)
            button.setChecked(True)
            button.setStyleSheet(
                "QPushButton#mini{color:#8199ab;background:#101e2c;border:1px solid #304859;padding:2px 7px}"
                f"QPushButton#mini:checked{{color:{PALETTE[i]};background:#1a3245;border-color:#365269}}"
                "QPushButton#mini:hover,QPushButton#mini:focus{border-color:#afcee2}"
            )
            button.toggled.connect(self.toggle)
            self.buttons[key] = button
            self.leg.addWidget(button)
        self.leg.addStretch()
        self.legend.show()
        self.cursor()

    def toggle(self):
        self.scope.set_selected([name for name, b in self.buttons.items() if b.isChecked()])

    def cursor(self):
        self.coordinates.setText(self.scope.cursor_summary())
        self.coordinates.setToolTip(self.scope.cursor_summary())
        fill_table(self.cursors, self.scope.readings())

    def update_detail(self, *args):
        col = self.results.currentColumn()
        self.detail.setEnabled(not self.worker and 1 <= col <= len(self.cases))
        self.detail.setText("查看第 " + str(col) + " 组" if col > 0 else "查看本组")

    def choose_column(self, col):
        if col > 0:
            self.results.setCurrentCell(0, col)

    def inspect(self):
        self.inspect_column(0, self.results.currentColumn())

    def inspect_column(self, _row, col):
        if self.worker or not 1 <= col <= len(self.cases):
            return
        case = self.cases[col - 1]
        if not case.capture:
            self.message("计算失败", case.error, "error")
            return
        d = QDialog(self)
        d.setWindowTitle(case.data["config"]["name"])
        d.setWindowFlags(d.windowFlags() | Qt.WindowMinMaxButtonsHint)
        d.resize(self.size())
        root = layout(d, spacing=0)
        view = WavePane(inspect_only=True, compact=self.height() < 470)
        root.addWidget(view)
        view.set_capture(case.capture)
        d.exec()
        d.deleteLater()

    def store(self):
        if self.saved or self.worker:
            return
        owner = self.parent()
        items = [case.data for case in successful(self.cases)]
        if not items:
            return
        owner.catalog.extend(items)
        owner.project.analysis["experiments"] = owner.catalog
        owner.owner.dirty = True
        owner.owner.title()
        self.saved = True
        self.save.setEnabled(False)
        self.message("已加入工程", f"新增 {len(items)} 组，返回板图后按 Ctrl+S 保存工程。", "ok")

    def export(self):
        if self.worker or not self.cases:
            return
        root = QFileDialog.getExistingDirectory(self, "选择多工况报告的保存位置")
        if not root:
            return
        dest = Path(root) / "Simulform-sweep"
        i = 1
        while dest.exists():
            i += 1
            dest = Path(root) / f"Simulform-sweep-{i}"
        self.message("导出中", str(dest), "busy")
        self.progress.setRange(0, 0)
        self.launch(dest)

    def reject(self):
        if self.worker:
            self.pending_close = True
            self.start()
        else:
            super().reject()

    def closeEvent(self, event):
        if self.worker:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
