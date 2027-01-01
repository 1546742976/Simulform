"""The local signal lab. Models and exports are identical to the CLI's."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSplitter,
)

from .. import __version__
from ..board import DesignError
from ..project import write_json
from ..signals.bridge import validate_mapping
from ..signals.circuit import Experiment, compile_net
from ..signals.examples import EXAMPLES
from ..signals.lab import MODELS, recipe, run_lab
from ..signals.report import failed_checks
from ..signals.route import TARGETS
from .exports import new_folder, output_file, protect_network, write_png
from .labinputs import CircuitInputs, ModelInputs
from .library import CIRCUITS, pick
from .pickcircuit import LoadDialog, SelectionDialog
from .quickfind import QuickFind
from .style import btn, divider, glyph, icon, label, layout, pane, row, set_glyph, state
from .wavepane import WavePane
from .workspace import ElidedLabel


class Solver(QThread):
    def __init__(self, parent, data):
        super().__init__(parent)
        self.data = data
        self.project = parent.project
        self.capture = None
        self.cancelled = False
        self.error = ""

    def run(self):
        try:
            self.capture = run_lab(self.data, self.project, self.isInterruptionRequested)
        except Exception as e:  # noqa: BLE001 - present the solver diagnostic
            self.error = str(e)


class SignalLab(QDialog):
    completed = Signal(bool)

    def __init__(self, owner, initial="step", autorun=True, *, plot_first=None):
        super().__init__(owner)
        self.owner = owner
        self.project = owner.project
        self.board_run = owner.runs.get(self.project.index)
        self.setWindowTitle("信号与电路    ·    Simulform")
        self.setWindowIcon(icon("logo"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint)
        self.setAcceptDrops(True)
        area = owner.screen().availableGeometry()
        # On a 150% display, the waveform and result table cannot always stack.
        compact = area.height() < 620
        self.setMinimumSize(750, 400 if compact else 530)
        height = area.height() - 40 if compact else max(540, min(898, area.height() - 75))
        self.resize(max(760, min(1430, area.width() - 40)), height)
        self.solver = None
        self.inputs = None
        self.changed = False
        self.close_pending = False
        self.focus_snapshot = None
        self.last_data = None
        self.link_requested = False
        self.finished.connect(self.share_result)
        self.entry = None
        self.catalog = owner.project.analysis.get("experiments", [])
        if not isinstance(self.catalog, list):
            self.catalog = []
        root = layout(self, spacing=0)
        bar = pane("bar")
        root.addWidget(bar)
        self.top_line = h = layout(bar, row=True, margin=(12, 5, 12, 5), spacing=5)
        h.addWidget(glyph("scope", "teal", 25))
        self.title = ElidedLabel("title")
        h.addWidget(self.title, 1)
        self.quick = QuickFind(
            self, self.commands, host=self, return_to=self.return_focus, locations=self.locations
        )
        h.addWidget(self.quick)
        self.finder = btn("实验库", "list", self.find, "flat", "查找和预览实验  Ctrl+K")
        h.addWidget(self.finder)
        self.menu = QMenu("载入样例", self)
        self.populate()
        self.saved = btn("文件", style="flat", tip="导入实验、载入样例或管理工程实验")
        self.history = QMenu(self)
        self.history.aboutToShow.connect(self.stored_menu)
        self.saved.setMenu(self.history)
        h.addWidget(self.saved)
        self.board = btn("从 PCB 提取", style="flat", tip="从当前板图提取走线、元件或负载")
        bm = QMenu(self)
        self.route_action = bm.addAction("信号走线与回流…", self.route_dialog)
        bm.addAction("选择板上元件…", lambda: self.from_board("parts"))
        bm.addAction("负载阶跃…", lambda: self.from_board("load"))
        self.board.setMenu(bm)
        h.addWidget(self.board)
        self.exports = btn("导出", "export", style="flat", tip="导出实验、数据、报告或波形图")
        em = QMenu(self)
        em.addAction("实验配置 JSON…\tCtrl+Shift+S", self.save_config)
        em.addSeparator()
        self.reports_action = em.addAction("波形、数据及报告…", self.export)
        self.network_action = em.addAction("Touchstone 网络…", self.network_save)
        self.network_action.setEnabled(False)
        self.png_action = em.addAction("当前波形 PNG…", self.image)
        self.reports_action.setEnabled(False)
        self.png_action.setEnabled(False)
        self.exports.setMenu(em)
        h.addWidget(self.exports)
        h.addWidget(divider(True))
        self.sweep_button = btn(
            "多工况", "compare", self.sweep, "flat", "对比多组参数与波形   Ctrl+Shift+R"
        )
        h.addWidget(self.sweep_button)
        self.run_button = btn("运行分析", "play", self.start, "primary", "运行或取消本次分析  F5")
        h.addWidget(self.run_button)
        self.full = btn("", "expand", self.focus_wave, "tool", "专注波形  F11")
        self.full.setCheckable(True)
        h.addWidget(self.full)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.hide()
        root.addWidget(self.progress)
        self.split = QSplitter(Qt.Horizontal)
        self.split.setHandleWidth(2)
        self.split.setChildrenCollapsible(False)
        root.addWidget(self.split, 1)
        self.sidebar = side = pane()
        side.setMinimumWidth(291)
        side.setMaximumWidth(520)
        side.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.side_layout = layout(side, spacing=0)
        doc = pane("strip")
        form = layout(
            doc, margin=(14, 3, 14, 3) if compact else (14, 10, 14, 10), spacing=3 if compact else 6
        )
        self.name = QLineEdit()
        self.name.setMaxLength(100)
        self.name.setAccessibleName("实验名称")
        self.name.setPlaceholderText("实验名称")
        self.name.textEdited.connect(self.edited)
        self.name.textChanged.connect(self.update_title)
        self.origin = ElidedLabel("sub")
        self.origin.setText(owner.project.board.title)
        self.origin.setToolTip("当前板图   " + owner.project.board.title)
        row(form, glyph("edit"), (self.name, 1))
        self.routes_tip = btn(
            "走线", "wire", self.route_dialog, "mini", "从板图中选取信号起点、终点及参考网络"
        )
        row(form, glyph("board", size=15), (self.origin, 1), self.routes_tip)
        self.side_layout.addWidget(doc)
        self.split.addWidget(side)
        self.results = WavePane(compact=compact)
        self.results.reference_button.clicked.connect(self.compare_trace)
        self.split.addWidget(self.results)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([323, 1050])
        self.footer = footer = pane("strip")
        status = layout(footer, row=True, margin=(12, 5, 12, 5))
        self.focus = btn("收起参数", "left", self.toggle, "tool", "显示或收起参数  Ctrl+1")
        status.addWidget(self.focus)
        status.addWidget(divider(True))
        self.status = label("就绪", "state")
        status.addWidget(self.status)
        self.hint = ElidedLabel()
        status.addWidget(self.hint, 1)
        self.engine = ElidedLabel()
        self.engine.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.engine.setMaximumWidth(185)
        status.addWidget(self.engine)
        self.details = btn("查看详情", "info", self.more, "mini")
        self.details.hide()
        status.addWidget(self.details)
        self.results.detailsChanged.connect(self.details_changed)
        status.addWidget(divider(True))
        self.link = btn("板图同屏", "board", self.link_board, "mini", "在板图旁查看本次波形  Ctrl+4")
        self.link.setEnabled(False)
        status.addWidget(self.link)
        status.addWidget(btn("返回板图", "arrow", self.reject, "mini", "关闭信号与电路  Esc"))
        root.addWidget(footer)
        for key, action in [
            ("F5", self.start),
            ("Ctrl+1", self.toggle),
            ("Ctrl+4", self.link_board),
            ("Ctrl+P", self.quick.begin),
            ("Ctrl+O", self.load),
            ("Ctrl+K", self.find),
            ("Ctrl+S", self.store),
            ("Ctrl+Shift+S", self.save_config),
            ("Ctrl+Shift+R", self.sweep),
            ("F11", self.focus_wave),
        ]:
            QShortcut(QKeySequence(key), self, activated=action)
        self.source_files = set()
        self.install(recipe(initial))
        self.remember_input(initial)
        self.set_inputs_visible(not (autorun if plot_first is None else plot_first))
        self.results.scope.setFocus(Qt.OtherFocusReason)
        if autorun:
            QTimer.singleShot(0, self.start)

    def update_title(self, name):
        self.title.setText(name or "信号与电路")
        self.title.setToolTip(self.title.text())
        self.setWindowTitle(f"{self.title.text()}  ·  信号与电路  ·  Simulform")

    def commands(self):
        from .features import features
        from .labfeatures import lab_features
        from .main import SAMPLES

        commands = lab_features(self)
        # Keep signal shortcuts local. Returning to the board must respect unsaved edits.
        for item in features(self.owner, SAMPLES, include_lab=False):
            if item.title in ("查找实验", "信号与电路", "功能速查"):
                continue
            commands.append(self.board_entry(item))
        return commands

    def locations(self, term):
        return [self.board_entry(item) for item in self.owner.locations(term)]

    def board_entry(self, item):
        from .labfeatures import BUSY

        return replace(
            item,
            group="主页 · " + item.group,
            aliases=tuple(s for s in item.aliases if s != item.shortcut) + ("主页",),
            shortcut="",
            summary="返回主页。" + item.summary,
            blocked=BUSY if self.solver else item.blocked,
            action=partial(self.board_command, item.action),
        )

    def board_command(self, action):
        if not self.confirm():
            return
        super().reject()
        self.owner.activateWindow()
        QTimer.singleShot(0, self.owner, action)

    def link_board(self):
        if self.solver or not self.link.isEnabled():
            self.status_text("先运行一个时域实验，再用 Ctrl+4 返回板图。", "需要波形", "warn")
            return
        if self.confirm():
            self.link_requested = True
            super().accept()

    def share_result(self):
        if self.owner.project is not self.project:
            return
        self.owner.waves.sync()
        if self.last_data and not self.results.scope.stale:
            self.owner.waves.remember(
                self.last_data, self.results.scope.capture, open_on_board=self.link_requested
            )

    def return_focus(self):
        graph = self.results.graphs.currentWidget()
        return graph if graph.isVisible() else self.run_button

    def remember_input(self, name):
        # Measurements and decks stay read-only. An experiment JSON can be
        # edited and explicitly saved back. Never put local paths in recipes.
        path = Path(name)
        if path.suffix and path.suffix.lower() != ".json":
            self.source_files.add(path.absolute())

    def export_sources(self):
        return self.project.board.source, self.project.path, *self.source_files

    def toggle(self):
        self.set_inputs_visible(self.sidebar.isHidden())

    def show_inputs(self):
        self.set_inputs_visible(True)

    def set_inputs_visible(self, visible):
        if visible:
            self.leave_focus()
        self.sidebar.setVisible(visible)
        self.focus.setText("收起参数" if visible else "显示参数")
        set_glyph(self.focus, "left" if visible else "right")

    def details_changed(self, opened):
        if opened:
            self.leave_focus()

    def leave_focus(self):
        if self.focus_snapshot is not None:
            self.focus_snapshot = None
            self.results.set_plot_focus(False)
            self.footer.show()
            self.full.setChecked(False)
            self.full.setToolTip("专注波形  F11")

    def focus_wave(self):
        if self.focus_snapshot is None:
            self.focus_snapshot = not self.sidebar.isHidden(), self.results.is_details_open()
            self.set_inputs_visible(False)
            self.results.set_plot_focus(True)
            self.footer.hide()
            self.full.setChecked(True)
            self.full.setToolTip("退出专注波形  F11")
        else:
            inputs, details = self.focus_snapshot
            self.leave_focus()
            self.set_inputs_visible(inputs)
            if details:
                self.results.show_details()
        self.return_focus().setFocus()

    def restore_layout(self):
        self.leave_focus()
        self.set_inputs_visible(False)
        self.results.show_plot()
        self.split.setSizes([323, max(320, self.width() - 325)])

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.results.clear_probe():
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "engine"):
            width = self.width()
            self.top_line.setSpacing(2 if width < 940 else 5)
            self.top_line.setContentsMargins(9, 5, 9, 5)
            self.finder.setText("实验库" if width >= 930 else "实验")
            self.board.setText("从 PCB 提取" if width >= 930 else "提取")
            self.quick.setFixedWidth(max(121, min(320, width // 4 - 50)))
            self.quick.reposition()

    def status_text(self, txt, title, mode=""):
        if mode == "error" or (mode == "warn" and self.solver is None):
            self.leave_focus()
        self.hint.setText(str(txt).replace("\n", "   "))
        self.hint.setToolTip(str(txt))
        self.status.setText(title)
        state(self.status, "status", mode)
        self.details.setVisible(mode == "error")

    def more(self):
        msg = QMessageBox(self)
        msg.setWindowTitle("分析记录")
        msg.setTextFormat(Qt.PlainText)
        msg.setText(self.hint.toolTip()[:3000])
        try:
            msg.exec()
        finally:
            msg.deleteLater()

    def populate(self):
        for title, keys in CIRCUITS.items():
            part = self.menu.addMenu(title)
            for k in keys:
                part.addAction(EXAMPLES[k], lambda checked=False, key=k: self.choose(key))

        groups = {}
        for key, model in MODELS.items():
            if model.group not in groups:
                groups[model.group] = self.menu.addMenu(model.group)
            groups[model.group].addAction(model.name, lambda checked=False, key=key: self.choose(key))

    def find(self):
        if not self.solver:
            key = pick(self, self.project)
            if isinstance(key, int):
                self.reopen(key)
            elif key is not None:
                self.choose(key)

    def choose(self, key):
        if not self.confirm():
            return
        self.install(recipe(key))
        self.start()

    def install(self, data, entry=None):
        if data.get("type") == "circuit":
            exp = Experiment.from_data(data["config"])
            panel = CircuitInputs(exp)
            self.name.setText(exp.name)
        elif data.get("type") in MODELS:
            key = data["type"]
            model = MODELS[key]
            cfg = data.get("config", {})
            panel = ModelInputs(key, model, cfg, data.get("firmware"), data.get("network"))
            panel.network_loaded.connect(self.remember_input)
            self.name.setText(cfg.get("name", model.name))
        else:
            raise DesignError("未知的实验类型")
        if self.inputs:
            self.side_layout.removeWidget(self.inputs)
            self.inputs.hide()
            self.inputs.deleteLater()
        self.inputs = panel
        self.side_layout.addWidget(panel, 1)
        self.inputs.edited.connect(self.edited)
        self.entry = entry
        self.reference = data.get("reference")
        self.lab_key = data["type"]
        self.routes = deepcopy(data.get("routes", {}))
        if not isinstance(self.routes, dict):
            self.routes = {}
        self.route_labels()
        self.changed = False
        self.invalidate()
        self.engine.clear()
        self.engine.setToolTip("")
        self.status_text("检查输入参数，按 F5 运行分析", "就绪")
        self.quick.reload()

    def data(self):
        title = self.name.text().strip()
        if not title:
            raise DesignError("请输入实验名称")
        data = self.inputs.data(title)
        if self.reference:
            data["reference"] = self.reference
        if self.routes:
            data["routes"] = deepcopy(self.routes)
        return data

    def validated(self):
        data = self.data()
        if data["type"] in MODELS:
            return data
        exp = Experiment.from_data(data["config"])
        compile_net(exp)
        if exp.mapping:
            validate_mapping(exp, self.project)
        return data

    def reject(self):
        if self.solver:
            self.close_pending = True
            self.stop()
        elif self.confirm():
            super().reject()

    def closeEvent(self, e):
        if self.solver:
            self.close_pending = True
            self.stop()
            e.ignore()
        else:
            super().closeEvent(e)

    def confirm(self):
        if self.solver:
            return False
        if not self.changed:
            return True
        q = QMessageBox.question(
            self,
            "保存本次实验",
            "是否将更改加入当前工程？关闭工程前还需保存 .sform 文件。",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if q == QMessageBox.Save:
            return self.store()
        return q == QMessageBox.Discard

    def invalidate(self):
        self.link.setEnabled(False)
        self.reports_action.setEnabled(False)
        self.png_action.setEnabled(False)
        self.network_action.setEnabled(False)
        self.results.invalidate()

    def edited(self):
        self.route_labels()
        self.changed = True
        self.invalidate()
        self.status_text("按 F5 更新分析结果", "参数已改变", "warn")
        self.quick.reload()

    def busy(self, on):
        for w in (
            self.sidebar,
            self.finder,
            self.board,
            self.exports,
            self.sweep_button,
            self.saved,
        ):
            w.setEnabled(not on)
        self.progress.setVisible(on)
        self.run_button.setText("取消计算" if on else "运行分析")
        self.run_button.setObjectName("danger" if on else "primary")
        set_glyph(self.run_button, "stop" if on else "play")
        state(self.run_button, "busy", on)
        self.quick.reload()

    def sweep(self):
        if self.solver:
            return
        from .sweep import SweepDialog

        try:
            dialog = SweepDialog(self, self.validated())
        except (ValueError, TypeError, KeyError) as exc:
            self.status_text(exc, "检查输入", "error")
            return
        dialog.exec()
        dialog.deleteLater()

    def start(self):
        if self.solver:
            self.stop()
            return
        try:
            data = self.data()
        except (ValueError, TypeError) as e:
            self.show_inputs()
            self.status_text(e, "检查输入", "error")
            self.completed.emit(False)
            return
        self.invalidate()
        self.solver = Solver(self, data)
        self.solver.finished.connect(self.finished_run)
        self.status_text("正在求解 " + data["config"]["name"], "计算中", "busy")
        self.busy(True)
        self.solver.start()

    def stop(self):
        self.solver.cancelled = True
        self.solver.requestInterruption()
        self.status_text("正在取消本次计算", "取消中", "busy")

    def finished_run(self):
        task = self.solver
        self.solver = None
        self.busy(False)
        cancelled = task.cancelled or self.close_pending
        task.deleteLater()
        ok = False
        if cancelled:
            self.status_text("可修改设置后再次运行", "已取消")
        elif task.capture is None:
            self.show_inputs()
            self.status_text(task.error, "计算失败", "error")
        else:
            c = task.capture
            self.last_data = task.data
            self.results.set_capture(c)
            self.link.setEnabled(c.axis == "time" and len(c.x) > 1)
            self.reports_action.setEnabled(True)
            self.png_action.setEnabled(True)
            self.network_action.setEnabled(bool(c.info.get("touchstone") or c.info.get("port")))
            self.engine.setText(str(c.info["engine"])[:80])
            self.engine.setToolTip(self.engine.text())
            failures = failed_checks(c.info)
            if failures:
                self.status_text("、".join(failures), f"{len(failures)} 项检查未通过", "warn")
                self.details.show()
            else:
                self.status_text(
                    f"{c.info['title']}    ·    {len(c.x):,} 个采样点    ·    "
                    + (
                        "含模型说明，请查阅"
                        if c.info.get("warnings")
                        else "单击波形查看参数"
                        if len(c.x) > 1
                        else "电源向外供电时电流为负"
                    ),
                    "已完成",
                    "ok",
                )
            ok = True
        self.quick.reload()
        self.completed.emit(ok)
        if self.close_pending:
            self.close_pending = False
            self.reject()

    def stored_menu(self):
        self.history.clear()
        self.history.addAction("导入实验、网表或网络…\tCtrl+O", self.load)
        self.history.addMenu(self.menu)
        self.history.addSeparator()
        if self.reference:
            self.history.addAction("移除参考波形并重算", self.clear_trace)
            self.history.addSeparator()
        self.history.addAction("保存实验到工程\tCtrl+S", self.store)
        if self.entry is not None:
            self.history.addAction("另存一份实验", lambda: self.store(True))
            self.history.addAction("从工程移除此实验…", self.remove)
        if self.catalog:
            self.history.addSeparator()
            for index, item in enumerate(self.catalog):
                try:
                    title = str(item["config"]["name"])
                except (KeyError, TypeError):
                    title = "实验格式无效"
                self.history.addAction(
                    f"{index + 1}   " + title[:60].replace("&", "&&"),
                    lambda checked=False, n=index: self.reopen(n),
                )

    def saved_change(self):
        self.project.analysis["experiments"] = self.catalog
        self.owner.dirty = True
        self.owner.title()
        self.changed = False
        self.quick.reload()

    def store(self, duplicate=False):
        if self.solver:
            return False
        try:
            data = self.validated()
            if self.entry is None or duplicate:
                self.entry = len(self.catalog)
                self.catalog.append(data)
            else:
                self.catalog[self.entry] = data
            self.saved_change()
            self.status_text("返回板图后保存 .sform，实验及元件设置将随工程一起保存。", "已加入工程", "ok")
            return True
        except (ValueError, TypeError, KeyError) as e:
            self.status_text(e, "检查输入", "error")
            return False

    def remove(self):
        if self.entry is None:
            return
        if (
            QMessageBox.question(self, "移除实验", "从工程移除此实验？当前窗口保留参数，仍可重新添加。")
            != QMessageBox.Yes
        ):
            return
        self.catalog.pop(self.entry)
        self.entry = None
        self.saved_change()
        self.status_text("当前电路仍可继续编辑", "已移除")

    def reopen(self, n):
        if not self.confirm():
            return
        try:
            self.install(deepcopy(self.catalog[n]), n)
            self.start()
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError) as e:
            self.status_text(e, "读取失败", "error")

    def route_labels(self):
        if isinstance(self.inputs, ModelInputs):
            self.inputs.arrange(bool(self.routes))
        active = self.lab_key in TARGETS
        has_network = getattr(self.inputs, "network", None) is not None
        can_attach = not has_network
        self.routes_tip.setVisible(active)
        self.routes_tip.setEnabled(can_attach)
        self.routes_tip.setToolTip(
            "请先移除文件再从板上提取" if has_network else "从板图中选取信号起点、终点及参考网络"
        )
        self.route_action.setEnabled(active and can_attach)
        if hasattr(self.inputs, "attach_button"):
            self.inputs.attach_button.setEnabled(not self.routes)
            self.inputs.attach_button.setToolTip(
                "请先移除板上走线" if self.routes else "载入 Touchstone，保留目前的激励和接收参数"
            )
        self.routes_tip.setText(f"走线 · {len(self.routes)}" if self.routes else "添加走线")

    def route_dialog(self):
        if self.solver or self.lab_key not in TARGETS:
            return
        from .pickcircuit import RouteDialog

        try:
            if set(TARGETS[self.lab_key]) == {"P", "N"}:
                from .pairroutes import PairRoutes

                dialog = PairRoutes(self, TARGETS[self.lab_key])
                if dialog.exec():
                    self.routes = dialog.result_routes
                    self.edited()
                    self.start()
                dialog.deleteLater()
                return
            dialog = RouteDialog(self, TARGETS[self.lab_key])
            if dialog.exec():
                key = dialog.dst.currentData()
                if dialog.spec:
                    self.routes[key] = dialog.spec
                else:
                    self.routes.pop(key, None)
                self.route_labels()
                self.edited()
                self.start()
            dialog.deleteLater()
        except ValueError as e:
            self.status_text(e, "走线需要检查", "error")

    def from_board(self, kind):
        if self.solver:
            return
        if kind == "load" and (
            not self.board_run or not self.board_run.matches(self.project, self.project.index)
        ):
            self.status_text("请先返回板图，按 F5 计算当前工况的供电和回流压降。", "缺少工况结果", "warn")
            return
        dialog = SelectionDialog(self) if kind == "parts" else LoadDialog(self)
        if dialog.exec() and self.confirm():
            self.install({"type": "circuit", "config": dialog.experiment.data()})
            self.changed = True
            self.start()
        dialog.deleteLater()

    def clear_trace(self):
        self.reference = None
        self.edited()
        self.start()

    def compare_trace(self):
        if self.solver:
            return
        from .trace import TraceDialog

        dialog = TraceDialog(self, self.results.scope.capture, self.reference)
        if dialog.exec():
            self.reference = dialog.reference
            self.results.reference = None
            self.edited()
            self.start()
        dialog.deleteLater()

    def load(self):
        if self.solver:
            return
        p, _ = QFileDialog.getOpenFileName(
            self,
            "导入实验、网表或网络",
            "",
            "可读文件 (*.json *.cir *.sp *.spice *.net *.s*p *.ts *.S*P *.TS);;Touchstone (*.s*p *.ts *.S*P *.TS);;所有文件 (*)",
        )
        if p:
            self.load_path(p)

    def load_path(self, p):
        if self.solver:
            return
        try:
            data = recipe(p)
            if self.confirm():
                self.install(data)
                self.remember_input(p)
                self.start()
        except (ValueError, OSError, TypeError, AttributeError, IndexError, KeyError) as e:
            self.status_text(e, "导入失败", "error")

    def dragEnterEvent(self, event):
        if self.solver:
            return
        from .main import is_lab_file

        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            path = urls[0].toLocalFile()
            if is_lab_file(path) or Path(path).suffix.lower() == ".json":
                event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not self.solver and len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()
            self.load_path(urls[0].toLocalFile())

    def save_config(self):
        if self.solver:
            return
        try:
            data = self.validated()
            p, _ = QFileDialog.getSaveFileName(self, "保存实验配置", "experiment.json", "JSON (*.json)")
            if p:
                path = output_file(p, ".json", sources=self.export_sources())
                write_json(path, data)
                self.changed = False
                self.status_text(str(path), "配置已保存", "ok")
        except (ValueError, OSError, TypeError) as e:
            self.status_text(e, "保存失败", "error")

    def export(self):
        if not self.reports_action.isEnabled():
            return
        p = QFileDialog.getExistingDirectory(self, "选择报告保存位置")
        if not p:
            return
        try:
            dest = new_folder(p, "Simulform-signals")
            path = self.results.scope.capture.export(dest)
            write_json(dest / "experiment.json", self.last_data)
            self.status_text(str(path), "已导出", "ok")
        except (OSError, ValueError, TypeError) as e:
            self.status_text(e, "导出失败", "error")

    def network_save(self):
        if not self.network_action.isEnabled():
            return
        from ..signals.supplements import network_suffix, output_network

        c = self.results.scope.capture
        ext = network_suffix(c)
        p, _ = QFileDialog.getSaveFileName(
            self, "导出完整 S 参数", "network" + ext, f"Touchstone (*{ext} *.ts)"
        )
        if not p:
            return
        try:
            path = output_file(p, ext, sources=self.export_sources(), alternatives=(".ts",))
            protect_network(path, c.info.get("file"))
            result = output_network(path, c)
            self.status_text(str(result), "已导出", "ok")
        except (ValueError, OSError, TypeError) as e:
            self.status_text(e, "导出失败", "error")

    def image(self):
        if not self.png_action.isEnabled():
            return
        p, _ = QFileDialog.getSaveFileName(self, "导出当前波形", "waveforms.png", "PNG (*.png)")
        if not p:
            return
        try:
            path = output_file(p, ".png", sources=self.export_sources())
            write_png(path, self.results.plot.grab())
            self.status_text(str(path), "图像已保存", "ok")
        except (OSError, ValueError) as exc:
            self.status_text(exc, "保存失败", "error")


def launch_lab(name, design=None, smoke=None):
    import sys

    from PySide6.QtWidgets import QApplication

    from ..project import Project
    from .main import Window
    from .style import theme

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Simulform")
    app.setApplicationVersion(__version__)
    theme(app)
    win = Window(False)
    if design:
        win.install(Project.load(design))
    if not smoke:
        win.show()
    dialog = SignalLab(win, name)
    dialog.setWindowModality(Qt.WindowModal)
    if smoke:
        dialog.resize(1366, 800)

        def done(ok):
            def screenshot():
                written = dialog.grab().save(str(smoke))
                if not ok and sys.stderr:
                    print(dialog.hint.toolTip(), file=sys.stderr)
                app.exit(0 if ok and written else 1)

            QTimer.singleShot(160, screenshot)

        dialog.completed.connect(done)
    dialog.show()
    return app.exec()
