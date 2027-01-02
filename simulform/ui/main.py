"""Main desktop workspace. Solvers run off the UI thread and are cancellable."""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QTextBrowser,
    QWidget,
)

from .. import __version__
from ..batch import write_json
from ..board import DesignError, Pad
from ..demo import reference_board
from ..importer import open_design
from ..project import Project
from ..results import Run, export_reports
from .board_waves import BoardSplit
from .canvas import Canvas
from .controls import Editor
from .exports import new_folder, output_file, write_png
from .features import features
from .inspector import CaseStrip
from .locations import BoardLocations
from .pad_controls import PadControls
from .panels import Navigator, ResultsPane
from .quickfind import QuickFind
from .style import btn, divider, icon, label, layout, pane, row, set_glyph, state, theme
from .workspace import BoardStats, BoardTools, ElidedLabel

BOARDS = "*.epro2 *.epro *.epcb2 *.eprj3 *.epcb *.epru *.PcbDoc *.pcbdoc *.PrjPcb *.prjpcb *.json *.JSON *.zip *.sform"
LAB_FILES = "*.cir *.sp *.spice *.net *.CIR *.SP *.SPICE *.NET *.s*p *.ts *.S*P *.TS"
FORMATS = (
    f"所有支持文件 ({BOARDS} {LAB_FILES});;PCB 设计与仿真工程 ({BOARDS});;"
    f"信号实验设置 (*.json *.JSON);;Touchstone 和网表 ({LAB_FILES});;所有文件 (*)"
)
EXPERIMENT_LIMIT = 16 * 1024 * 1024  # Same bound as signals.lab.recipe, not the PCB limit.
JSON_HINT = "请选择立创标准版 PCB JSON 或 Simulform 实验设置（experiment.json），不要选择结果文件。"
SAMPLES = {
    "I²C 上拉与波形对照": "SF-01-signals.sform",
    "固件反馈与双芯片": "SF-01-firmware.sform",
    "高速走线与眼图": "highspeed/SF-01-highspeed.sform",
    "贴片天线 · 立创专业版": "antenna/SF-ANT-Pro.sform",
    "贴片天线 · Altium Designer": "antenna/SF-ANT-AD.sform",
}


def is_lab_file(path):
    return bool(re.fullmatch(r"\.(s\d{1,2}p|ts|cir|net|sp|spice)", Path(path).suffix, re.IGNORECASE))


def open_as_lab(path):
    """Identify an experiment only on open. Its normal loader still validates and runs it."""
    path = Path(path)
    if is_lab_file(path):
        return not path.is_dir()
    if path.suffix.lower() != ".json" or not path.is_file():
        return False
    size = path.stat().st_size
    if size > EXPERIMENT_LIMIT:
        return False
    with path.open("rb") as f:
        prefix = f.read(4096)
        # The board reader also accepts renamed archives and wrapped EasyEDA documents.
        if prefix.startswith(b"PK\x03\x04") or re.match(
            rb'(?:\xef\xbb\xbf)?\s*\{\s*"(?:head|shape|dataStr|layers|canvas)"\s*:', prefix
        ):
            return False
        raw = prefix + f.read(max(0, size + 1 - len(prefix)))
    if len(raw) != size:
        raise DesignError("读取时文件大小发生变化，请重新打开")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise DesignError(f"JSON 格式错误，第 {exc.lineno} 行，第 {exc.colno} 列。") from exc
    except UnicodeDecodeError as exc:
        raise DesignError("JSON 文件需要使用 UTF-8 编码。") from exc
    except (ValueError, RecursionError) as exc:
        raise DesignError("JSON 数值过长或嵌套层数过多。") from exc
    if not isinstance(data, dict):
        raise DesignError(JSON_HINT)
    if data.keys() & {"head", "shape", "dataStr", "layers", "canvas"}:
        return False

    from ..signals.lab import MODELS

    if "circuit" in data:
        kind, config = "circuit", data
    else:
        kind, config = data.get("type"), data.get("config")
    if not isinstance(kind, str) or (kind != "circuit" and kind not in MODELS):
        raise DesignError(JSON_HINT)
    if not isinstance(config, dict):
        raise DesignError("实验设置缺少有效的 config 对象。请打开导出的 experiment.json。")
    if kind == "circuit":
        from ..signals.circuit import Experiment

        Experiment.from_data(config)
    else:
        if not isinstance(config.get("name", ""), str):
            raise DesignError("实验名称需要使用文本。")
        MODELS[kind].values(config.get("params"))
    return True


class Reader(QThread):
    ready = Signal(object)
    error = Signal(str)

    def __init__(self, parent, source, design=None, key=None):
        super().__init__(parent)
        self.source = Path(source)
        self.design = design
        self.key = key

    def run(self):
        try:
            if self.source.suffix.lower() == ".sform":
                self.ready.emit(Project.load(self.source))
                return
            d = self.design or open_design(self.source)
            if not self.key and len(d.boards) > 1:
                self.ready.emit(d)
                return
            self.ready.emit(Project.create(d.read(self.key)))
        except Exception as exc:  # noqa: BLE001 - report parser failures to the GUI thread
            self.error.emit(str(exc))


class Window(QMainWindow):
    completed = Signal(bool)
    imported = Signal()

    def __init__(self, start_demo=True, *, smoke=False):
        super().__init__()
        self.smoke = smoke
        self.setWindowTitle("Simulform")
        area = self.screen().availableGeometry()
        self.resize(min(1480, area.width() - 30), min(920, area.height() - 70))
        # Reserve space for the title bar on scaled, low-height displays.
        self.setMinimumSize(760, min(560, max(400, area.height() - 40)))
        compact_height = self.minimumHeight() < 560
        self.setAcceptDrops(True)
        self.project = None
        self.runs = {}
        self.errors = {}
        self.reader = None
        self.job = None
        self.dirty = False
        self.tmp = None
        self.stopped = False
        self.analysis_windows = []
        root = QWidget()
        self.setCentralWidget(root)
        l = layout(root, spacing=0)
        self.top = top = pane("bar")
        l.addWidget(top)
        h = layout(top, row=True, margin=(16, 10, 16, 10), spacing=8)
        from .guide import SignatureLogo

        mark = SignatureLogo(self)
        mark.setPixmap(icon("logo").pixmap(32, 32))
        mark.setAccessibleName("Simulform")
        h.addWidget(mark)
        self.brand = label("Simulform", "brand")
        h.addWidget(self.brand)
        self.title_line = divider(True)
        self.title_line.setFixedHeight(28)
        h.addWidget(self.title_line)
        self.doc = QWidget()
        self.doc.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head = layout(self.doc, spacing=2)
        self.name = ElidedLabel("title")
        self.fmt = label("", "badge")
        head.addWidget(self.name)
        self.stats = BoardStats()
        head.addWidget(self.stats)
        h.addWidget(self.doc, 1)
        self.quick = QuickFind(self, lambda: features(self, SAMPLES), locations=lambda s: self.locations(s))
        h.addWidget(self.quick)
        self.open_button = btn(
            "打开", "open", self.open_dialog, "flat", "打开设计、工程或信号实验  Ctrl+O", 17
        )
        h.addWidget(self.open_button)
        self.projects = btn("工程", style="flat", tip="打开、保存、导出与示例工程")
        pm = QMenu(self.projects)
        pm.addAction("打开设计、工程或实验…\tCtrl+O", self.open_dialog)
        pm.addAction("打开立创工程文件夹…", self.open_folder)
        pm.addAction("导入检查…", self.diagnostics)
        pm.addSeparator()
        pm.addAction("保存工程\tCtrl+S", self.save)
        pm.addAction("工程另存为…", lambda: self.save(True))
        self.export_button = btn("导出", "export", style="flat", tip="导出报告、板图或 KiPI 工程")
        em = pm.addMenu("导出")
        em.addAction("报告和数据…", self.export)
        em.addAction("当前板图 PNG…", self.image)
        em.addAction("KiPI 工程…", self.ki_export)
        self.export_button.setMenu(em)
        pm.addSeparator()
        pm.addAction("打开双路供电演示板", lambda: self.sample("demo"))
        pm.addAction("打开双线压降基准板", lambda: self.sample("reference"))
        pm.addAction("打开多源回流示例", lambda: self.open_example("SF-01-multiple-sources.sform"))
        pm.addAction("打开焊盘激励示例", lambda: self.open_example("SF-01-pad-signals.sform"))
        examples = pm.addMenu("信号与天线示例")
        for title, path in SAMPLES.items():
            examples.addAction(title, lambda checked=False, name=path: self.open_example(name))
        self.projects.setMenu(pm)
        h.addWidget(self.projects)
        self.group_line = divider(True)
        self.group_line.setFixedHeight(20)
        h.addWidget(self.group_line)
        self.lab_button = btn(
            "信号与电路", "scope", self.signals, "flat", "打开信号与电路实验室  Ctrl+L", 18
        )
        h.addWidget(self.lab_button)
        self.tools = btn("分析工具", style="flat", tip="实验库、仿真参数与测量对照")
        self.tools_menu = QMenu(self)
        self.tools.setMenu(self.tools_menu)
        self.tools_menu.addAction("查找实验…\tCtrl+K", self.find_lab)
        self.tools_menu.addSeparator()
        self.tools_menu.addAction("电气与热参数…", lambda: self.editor.options())
        self.tools_menu.addAction("测量对照与校准…", self.measurements)
        self.tools_menu.addSeparator()
        self.tools_menu.addAction("仿真组件与自检…", self.components)
        h.addWidget(self.tools)
        self.guide = None
        self.help_button = btn("Help", style="flat", tip="Help · 帮助与功能速查  F1")
        self.help_menu = QMenu(self)
        self.help_menu.addAction("功能速查\tCtrl+P", lambda: self.quick.begin())
        self.help_menu.addAction("使用帮助\tF1", self.help)
        self.help_menu.addAction("键盘快捷键", lambda: self.help("keys"))
        self.help_menu.addSeparator()
        self.help_menu.addAction("关于 Simulform", lambda: self.help("about"))
        self.help_button.setMenu(self.help_menu)
        h.addWidget(self.help_button)
        self.theme_switch = btn(
            "",
            "light" if QApplication.instance().dark else "dark",
            self.toggle_theme,
            "tool",
            "切换浅色或深色主题  Ctrl+Shift+L",
            18,
        )
        h.addWidget(self.theme_switch)
        self.all_button = btn("运行全部", "play", self.all_cases, "primary", "运行全部工况  F6")
        h.addWidget(self.all_button)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(3)
        self.progress.setTextVisible(False)
        self.progress.hide()
        l.addWidget(self.progress)
        self.nav = Navigator()
        self.editor = Editor()
        self.view = Canvas()
        self.view.probe_enabled = lambda: not self.editor.picking
        if compact_height:
            self.view.setMinimumHeight(120)
        self.view.tags = True
        self.status = self.editor.status
        self.result = ResultsPane()
        self.result.set_export_button(self.export_button)
        self.docks = {"nav": self.nav, "result": self.result, "editor": self.editor}
        self.dock_state = {name: None for name in self.docks}
        self.focus_mode = False
        self.compact_mode = True
        self.narrow_side = "editor"
        self.split = split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(2)
        split.setChildrenCollapsible(False)
        l.addWidget(split, 1)
        self.strip = CaseStrip(self.editor)
        self.strip.run.clicked.connect(self.current)
        l.addWidget(self.strip)
        split.addWidget(self.nav)
        self.center = center = QSplitter(Qt.Vertical)
        center.setHandleWidth(3)
        center.setChildrenCollapsible(False)
        split.addWidget(center)
        board_area = pane()
        center.addWidget(board_area)
        center.addWidget(self.result)
        center.setStretchFactor(0, 1)
        center.setStretchFactor(1, 0)
        center.setSizes([590, self.result.minimumHeight() if compact_height else 161])
        split.addWidget(self.editor)
        split.setStretchFactor(1, 1)
        split.setSizes([218, 948, 326])
        v = layout(board_area, spacing=0)
        self.bar = BoardTools(self.view)
        self.bar.modeChanged.connect(self.mode)
        self.bar.dockChanged.connect(self.toggle_dock)
        self.bar.toggleFocus.connect(self.toggle_focus)
        self.bar.restoreRequested.connect(self.restore_layout)
        self.bar.layoutRequested.connect(self.tidy)
        self.bar.waveRequested.connect(lambda: self.waves.toggle())
        self.editor.readings.requested.connect(self.mode)
        v.addWidget(self.bar)
        self.modes = self.bar.modes
        self.zoom_text = self.bar.zoom_text
        self.flip_button = self.bar.flip
        self.deck = BoardSplit(self)
        self.waves = self.deck.waves
        self.ports = PadControls(self)
        self.tools_menu.addSeparator()
        self.tools_menu.addMenu(self.ports.menu)
        v.addWidget(self.deck, 1)
        self.hint = ElidedLabel()
        self.hint.setText("点焊盘或走线查看波形，滚轮缩放，按住拖动")
        self.hint.setAccessibleName("操作提示与坐标")
        self.statusBar().setContentsMargins(10, 0, 6, 0)
        self.statusBar().addWidget(self.hint, 1)
        self.sel = ElidedLabel()
        self.sel.setMaximumWidth(205)
        self.statusBar().addPermanentWidget(self.sel)
        self.statusBar().addPermanentWidget(self.fmt)
        self.local = label("本地计算   ·   mm", "sub")
        self.statusBar().addPermanentWidget(self.local)
        self.view.setAccessibleName("PCB 交互视图")
        self.view.setFocus(Qt.OtherFocusReason)
        self.view.info.connect(self.message)
        self.view.picked.connect(self.picked)
        self.view.viewChanged.connect(self.view_changed)
        self.nav.diagnostics.connect(self.diagnostics)
        self.nav.net.connect(self.highlight)
        self.nav.pin.connect(self.focus_pin)
        self.nav.layer.connect(self.change_layer)
        self.nav.visibility.connect(self.visibility)
        self.editor.selected.connect(self.refresh)
        self.editor.changed.connect(self.edited)
        self.editor.reordered.connect(self.clear_results)
        self.editor.hint.connect(self.message)
        self.editor.run.clicked.connect(lambda: self.start([self.project.index]))
        self.result.choose.connect(self.editor.cases.setCurrentIndex)
        self.result.point.connect(lambda x, y, k, net: self.view.focus_at((x, y), k, net))
        self.result.pad.connect(self.focus_pin)
        self.result.hotspot.connect(self.focus_peak)
        for key, fn in [
            ("Ctrl+O", self.open_dialog),
            ("Ctrl+S", self.save),
            ("Ctrl+1", lambda: self.toggle_dock("nav")),
            ("Ctrl+2", lambda: self.toggle_dock("result")),
            ("Ctrl+3", lambda: self.toggle_dock("editor")),
            ("Ctrl+4", self.waves.toggle),
            ("Ctrl+F", self.search),
            ("Ctrl+P", self.quick.begin),
            ("F1", self.help),
            ("Ctrl+L", self.signals),
            ("Ctrl+K", self.find_lab),
            ("Ctrl+Shift+L", self.toggle_theme),
            ("F11", self.toggle_focus),
            ("T", self.bar.tags.trigger),
            ("F5", self.current),
            ("F6", self.all_cases),
            ("Escape", self.escape),
            ("F", self.view.fit),
            ("B", self.view.flip),
        ]:
            QShortcut(QKeySequence(key), self, activated=fn)
        self.install(Project.create())
        if start_demo:
            QTimer.singleShot(0, self.all_cases)

    def help(self, page="start"):
        from .guide import Guide

        if self.quick.hasFocus():
            self.quick.dismiss()
        if self.guide is None:
            self.guide = Guide(self)
            self.guide.lookup.connect(self.help_lookup)
        self.guide.show_page(page)
        self.guide.showNormal()
        self.guide.raise_()
        self.guide.activateWindow()

    def help_lookup(self, word):
        self.guide.hide()
        self.activateWindow()
        QTimer.singleShot(0, lambda: self.quick.begin(word))

    def toggle_theme(self):
        app = QApplication.instance()
        theme(app, not app.dark)
        set_glyph(self.theme_switch, "light" if app.dark else "dark")
        self.quick.recolor()
        self.nav.recolor()
        self.result.recolor()
        self.message("已切换为深色主题" if app.dark else "已切换为浅色主题")
        self.update()

    def toggle_dock(self, name):
        show = self.docks[name].isHidden()
        if self.view.port_mode:
            self.ports.cancel_pick()
        if self.ports.active:
            self.ports.close_editor()
        if self.focus_mode:
            self.focus_mode = False
        self.dock_state[name] = show
        if show and name in ("nav", "editor"):
            self.narrow_side = name
        self.adapt_layout()

    def results_page(self, table):
        if self.result.isHidden():
            self.toggle_dock("result")
        self.result.tabs.setCurrentWidget(table)
        table.setFocus()

    def tidy(self):
        self.set_layout(not self.compact_mode)

    def toggle_focus(self):
        self.focus_mode = not self.focus_mode
        self.adapt_layout()
        self.view.setFocus()

    def restore_layout(self):
        self.set_layout(True)

    def set_layout(self, compact):
        self.compact_mode = compact
        self.waves.show_split(False, manual=False)
        self.waves.auto_open = True
        self.deck.preference = "auto"
        self.focus_mode = False
        self.narrow_side = "editor"
        self.dock_state = dict.fromkeys(self.docks, not compact)
        self.editor.wiring_preference = None
        self.adapt_layout()
        self.editor.fit_wiring()
        self.split.setSizes([218, max(332, self.width() - 548), 326])
        height = min(161, max(self.result.minimumHeight(), self.center.height() // 3))
        self.center.setSizes([max(120, self.center.height() - height), height])
        self.view.setFocus()

    def search(self):
        if self.nav.isHidden():
            self.toggle_dock("nav")
        self.nav.search.setFocus()
        self.nav.search.selectAll()

    def adapt_layout(self):
        w = self.width()
        editing = self.ports.active is not None and not self.focus_mode
        if self.ports.editor:
            self.ports.editor.setVisible(editing)
        compact = w < 1000
        pad = 9 if compact else 16
        self.top.layout().setSpacing(3 if compact else 7 if w < 1300 else 10)
        self.top.layout().setContentsMargins(pad, 6, pad, 6)
        self.brand.setVisible(w >= 1140)
        self.title_line.setVisible(not compact)
        self.group_line.setVisible(not compact)
        self.quick.setFixedWidth(max(122, min(290, w // 4 - 60)))
        self.local.setVisible(w >= 1050)
        self.tools.setText("分析" if compact else "分析工具")
        self.lab_button.setText("信号" if compact else "信号与电路")
        self.open_button.setVisible(w >= 860)
        for key, widget in self.docks.items():
            show = self.dock_state[key]
            if show is None:
                show = not self.compact_mode or (
                    key == "editor"
                    and self.project is not None
                    and bool(self.project.board.source)
                    and self.waves.isHidden()
                )
            if w < 1020 and key in ("nav", "editor") and key != self.narrow_side:
                show = False
            if self.focus_mode or editing:
                show = False
            widget.setVisible(show)
        if self.editor.isHidden() and self.editor.picking:
            self.editor.cancel_pick()
            self.message("已取消取点，单击板图查看参数")
        self.strip.setVisible(self.editor.isHidden() and not self.focus_mode and not editing)
        self.statusBar().setVisible(not self.focus_mode)
        self.bar.sync_panels(self.docks, self.focus_mode, self.compact_mode)
        self.quick.reposition()
        self.view.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "bar"):
            self.adapt_layout()

    def message(self, s):
        self.hint.setText(s)

    def escape(self):
        if self.view.port_mode:
            self.ports.cancel_pick()
            self.message("已取消放置，现可单击焊盘查看波形")
        elif self.view.probe_visible and not self.editor.picking:
            self.view.clear_probe()
        elif self.ports.active and not self.job:
            self.ports.close_editor()
        elif self.job:
            self.stop()
        else:
            self.editor.cancel_pick()
            self.highlight("")

    def clear_results(self):
        self.runs.clear()
        self.errors.clear()
        self.view.set_run(None)

    def install(self, project):
        self.project = project
        self.locations = BoardLocations(self)
        b = project.board
        self.dirty = False
        self.clear_results()
        self.name.setToolTip(str(b.source or b.title))
        self.fmt.setText(b.source_format if b.source else "内置示例")
        w, h = b.size
        self.stats.set_parts(
            f"{w:.2f} × {h:.2f} mm",
            f"{len(b.layers)} 层",
            f"{len(b.components)} 元件",
            f"{len(b.pads)} 焊盘",
            f"{len(b.vias)} 过孔",
        )
        self.sel.setText("")
        self.view.set_board(b)
        self.nav.set_board(b)
        self.editor.load(project)
        self.ports.install()
        self.waves.install()
        if self.compact_mode and b.source:
            self.dock_state["editor"] = None
            self.narrow_side = "editor"
            self.focus_mode = False
        self.adapt_layout()
        self.view_changed()
        self.ports.restore_probes()
        self.result.tabs.setCurrentIndex(0)
        self.title()
        self.message(
            "已打开本地板图，请核对端子、电压与负载电流"
            if b.source
            else "点焊盘查看波形，右键添加信号源或负载"
        )
        self.ports.restore_editor()
        self.quick.reload()
        self.imported.emit()

    def title(self):
        title = ("* " if self.dirty else "") + self.project.board.title
        self.name.setText(title)
        self.setWindowTitle(title + "  ·  Simulform")

    def edited(self):
        self.dirty = True
        self.errors.pop(self.project.index, None)
        self.title()
        self.refresh()

    def refresh(self, *args):
        p = self.project
        r = self.runs.get(p.index)
        valid = r and r.matches(p, p.index)
        self.view.set_run(r if valid else None)
        self.result.refresh(p, self.runs, self.errors)
        if not self.job:
            text = "待重算" if r else "待计算"
            if p.index in self.errors:
                text = "检查工况"
            elif valid:
                text = "需复查" if r.meta["notes"] else "估算完成" if r.meta["assumptions"] else "计算完成"
            self.status.setText(text)
            state(
                self.status,
                "status",
                "error"
                if p.index in self.errors
                else "warn"
                if valid and r.meta["notes"]
                else "ok"
                if valid
                else "idle",
            )
        self.editor.readings.set_run(r if valid else None)
        self.editor.readings.set_field(self.view.kind)
        self.strip.sync()
        self.bar.sync(self.view.kind, r if valid else None)
        self.waves.sync()
        self.quick.reload()

    def mode(self, key):
        self.view.set_field(key)
        self.editor.readings.set_field(self.view.kind)
        self.strip.sync()
        self.bar.sync(self.view.kind, self.view.run)

    def visibility(self, visible):
        self.view.visible = visible
        if self.view.layer not in visible:
            self.view.set_layer(min(visible), False)
        self.view_changed()
        self.view.update()

    def change_layer(self, k):
        self.view.set_layer(k, False)
        self.view_changed()

    def view_changed(self):
        self.nav.sync(self.view.layer, self.view.visible)
        self.flip_button.setChecked(self.view.flipped)

    def highlight(self, net):
        self.view.clear_probe()
        self.view.selected = None
        self.view.highlight = net
        self.view.update()
        self.sel.setText(net)
        self.sel.setToolTip(net)

    def focus_peak(self, x, y):
        self.view.selected = None
        self.view.focus_at((x, y), net="", zoom=2)
        self.mode("temp")
        self.view.peak = (x, y)
        self.message(f"热点    X {x:.3f}    Y {y:.3f} mm")

    def focus_pin(self, name):
        p = self.project.board.pad(name)
        picking = self.editor.picking
        self.view.selected = p
        self.view.focus_at(p.pos, self.project.board.terminal_layer(p) if p.layers else 0, p.net)
        self.picked(p)
        if not picking and not self.waves.isHidden():
            self.waves.picked(p, self.project.board.terminal_layer(p) if p.layers else 0, p.pos)
        elif not picking:
            self.view.reopen_probe()

    def picked(self, p):
        if p is None:
            self.sel.setText("")
            return
        self.editor.pick(p)
        self.sel.setText((p.name if isinstance(p, Pad) else p.ident) + "    " + p.net)
        self.sel.setToolTip(self.sel.text())

    def confirm_saved(self):
        if not self.dirty:
            return True
        buttons = QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel
        choice = QMessageBox.question(
            self, "保存工况", "是否保存当前工程的修改？", buttons, QMessageBox.Save
        )
        if choice == QMessageBox.Save:
            return self.save()
        return choice == QMessageBox.Discard

    def save(self, save_as=False):
        if not self.project:
            return False
        path = None if save_as else self.project.path
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, "保存工程", "Simulform.sform", "仿真工程 (*.sform)")
            if not path:
                return False
        try:
            path = output_file(path, ".sform", sources=(self.project.board.source,), append_unknown=True)
            self.ports.save_probes()
            self.project.save(path)
            self.message("工程已保存  " + str(path))
            self.dirty = False
            self.title()
            return True
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return False

    def open_dialog(self):
        if self.job or self.reader:
            self.message("请先停止当前计算或等待导入完成")
            return
        name, _ = QFileDialog.getOpenFileName(self, "打开板图、工程、信号实验、网表或网络文件", "", FORMATS)
        if name:
            self.open_file(name)

    def open_folder(self):
        path = QFileDialog.getExistingDirectory(self, "选择包含 .eprj3 的立创工程目录")
        if path:
            self.open_file(path)

    def sample(self, name):
        if not self.job and not self.reader and self.confirm_saved():
            self.install(Project.create(reference_board() if name == "reference" else None))
            self.all_cases()

    def open_example(self, name):
        if self.job or self.reader or not self.confirm_saved():
            return
        from ..firmware.renode import root_dir

        try:
            project = Project.load(root_dir() / "examples" / name)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "示例打开失败", str(exc))
            return
        # Saving a new experiment must not silently overwrite the bundled project.
        project.path = None
        self.install(project)
        if not self.ports.groups:
            self.signals(0)

    def open_file(self, path, design=None, key=None):
        if self.job or self.reader:
            return
        try:
            if not design and open_as_lab(path):
                self.signals(Path(path))
                return
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "无法打开文件", str(exc))
            return
        self._open_board(path, design, key)

    def _open_board(self, path, design=None, key=None):
        if not design and not self.confirm_saved():
            return
        self.reader = Reader(self, path, design, key)
        self.reader.ready.connect(self.received)
        self.reader.error.connect(self.read_error)
        self.reader.finished.connect(self.reader.deleteLater)
        self.set_busy(True, "正在读取")
        self.progress.setRange(0, 0)
        self.reader.start()

    def read_error(self, text):
        if self.reader.source.suffix.lower() == ".json":
            text += "\n" + JSON_HINT + " 信号实验设置上限为 16 MiB。"
        self.reader = None
        self.set_busy(False)
        self.refresh()
        if self.smoke:
            if sys.stderr:
                print(text, file=sys.stderr)
            QApplication.exit(2)
            return
        QMessageBox.warning(self, "无法导入板图", text)

    def received(self, data):
        self.reader = None
        if isinstance(data, Project):
            self.set_busy(False)
            self.install(data)
            return
        names = [f"{i + 1}    {c.title}" for i, c in enumerate(data.boards)]
        name, ok = QInputDialog.getItem(self, "工程中有多块 PCB", "选择板图", names, 0, False)
        if ok:
            self.open_file(data.source, data, data.boards[names.index(name)].key)
        else:
            self.set_busy(False)
            self.refresh()

    def dragEnterEvent(self, event):
        if (
            not self.job
            and not self.reader
            and event.mimeData().hasUrls()
            and event.mimeData().urls()[0].isLocalFile()
        ):
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not self.job and not self.reader and urls and urls[0].isLocalFile():
            event.acceptProposedAction()
            self.open_file(urls[0].toLocalFile())

    def diagnostics(self):
        b = self.project.board
        d = QDialog(self)
        d.setWindowTitle("导入检查")
        d.resize(650, min(480, d.screen().availableGeometry().height() - 40))
        l = layout(d, margin=14)
        name = ElidedLabel("title")
        name.setText(b.title)
        name.setToolTip(b.title)
        l.addWidget(name)
        detail = QTextBrowser()
        lines = [
            str(b.source or "内置示例"),
            self.stats.text(),
            f"{len(b.traces)} 条走线    {len(b.regions)} 片实铜    {len(b.nets)} 个网络",
            "",
        ]
        for i, layer in enumerate(b.layers):
            cu = f"{layer.copper_um:.3f} µm" if layer.copper_um else "铜厚缺失"
            gap = (
                f"    间距 {layer.dielectric_mm:.4g} mm"
                if layer.dielectric_mm
                else "    间距缺失"
                if i < len(b.layers) - 1
                else ""
            )
            lines.append(f"L{i + 1}    {layer.name}    {cu}" + gap)
        lines += ["", *[("影响求解    " if q.blocking else "提示    ") + str(q) for q in b.issues]]
        if not b.issues:
            lines.append("读取器没有发现阻断项。请按生产网表和制板参数核对所选回路。")
        lines.extend(["", "设计校验值", b.fingerprint])
        detail.setPlainText("\n".join(lines))
        l.addWidget(detail)
        row(l, None, btn("关闭", fn=d.accept, style="primary"))
        try:
            d.exec()
        finally:
            d.deleteLater()

    def components(self):
        from .engines import EngineDialog

        d = EngineDialog(self)
        d.exec()
        d.deleteLater()

    def find_lab(self):
        if self.reader or self.job:
            self.message("请等板图读取或工况计算结束")
            return
        from .library import pick

        key = pick(self, self.project)
        if key is not None:
            self.signals(key)

    def lab_command(self, key):
        from .labfeatures import sample_for

        self.signals(sample_for(key), tool=key)

    def signals(self, key="step", *, tool=None):
        if isinstance(key, bool):
            key = "step"
        if self.reader or self.job:
            self.message("请等板图读取或工况计算结束")
            return
        from .lab import SignalLab

        if tool:
            from .labfeatures import invoke, requires_capture

            needs_run = requires_capture(tool)
            d = SignalLab(self, key, autorun=needs_run)

            def open_tool(ok=True):
                if ok and not d.close_pending:
                    QTimer.singleShot(0, d, lambda: invoke(d, tool) if d.isVisible() else None)

            if needs_run:
                d.completed.connect(open_tool, Qt.SingleShotConnection)
            else:
                open_tool()
        elif isinstance(key, int):
            d = SignalLab(self, autorun=False, plot_first=True)
            d.reopen(key)
        elif isinstance(key, Path):
            d = SignalLab(self, autorun=False, plot_first=True)
            d.load_path(key)
        else:
            d = SignalLab(self, key)
        try:
            d.exec()
        finally:
            d.deleteLater()

    def measurements(self):
        from .measure import Measurements

        p = self.project
        valid = [r for i, r in self.runs.items() if r.matches(p, i)]
        if not valid:
            self.message("请先运行要对照的工况")
            return
        dialog = Measurements(self, valid)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def export(self):
        p = self.project
        valid = [self.runs[i] for i in range(len(p.cases)) if i in self.runs and self.runs[i].matches(p, i)]
        if not valid:
            self.message("请先运行要导出的工况")
            return
        folder = QFileDialog.getExistingDirectory(self, "选择报告保存目录")
        if not folder:
            return
        try:
            from datetime import datetime

            dest = new_folder(folder, "Simulform-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
            report = export_reports(dest, valid, self.project.board)
            self.message(f"已导出 {len(valid)} 组有效工况  " + str(report))
            QMessageBox.information(self, "导出完成", f"已导出 {len(valid)} 组工况。报告保存在\n{report}")
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "导出失败", str(e))

    def image(self):
        p, _ = QFileDialog.getSaveFileName(self, "导出当前视图", "Simulform.png", "PNG (*.png)")
        if not p:
            return
        try:
            path = output_file(p, ".png", sources=(self.project.board.source, self.project.path))
            write_png(path, self.view.grab())
            self.message(f"已保存  {path}")
        except (OSError, ValueError) as exc:
            self.message(str(exc))

    def ki_export(self):
        folder = QFileDialog.getExistingDirectory(self, "导出当前工况到 KiPI")
        if folder:
            try:
                from ..kipi import write_ki

                dest = new_folder(folder, "Simulform-KiPI")
                write_ki(self.project.board, self.project.case, dest)
                self.message("已导出 KiPI 文件  " + str(dest))
            except (OSError, ValueError) as e:
                QMessageBox.warning(self, "无法导出", str(e))

    def current(self):
        if not self.job and not self.reader:
            self.start([self.project.index])

    def all_cases(self):
        if self.job:
            self.stop()
        elif not self.reader:
            self.start(list(range(len(self.project.cases))))

    def set_busy(self, busy, text=""):
        for w in [
            self.editor,
            self.projects,
            self.tools,
            self.lab_button,
            self.open_button,
            self.export_button,
        ]:
            w.setEnabled(not busy)
        self.result.setEnabled(not busy)
        self.strip.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.status.setText(text)
            state(self.status, "status", "busy")
        stopping = bool(busy and self.job)
        self.all_button.setEnabled(not busy or stopping)
        self.all_button.setText("取消计算" if stopping else "运行全部")
        self.all_button.setObjectName("danger" if stopping else "primary")
        set_glyph(self.all_button, "stop" if stopping else "play")
        self.all_button.style().unpolish(self.all_button)
        self.all_button.style().polish(self.all_button)
        self.strip.sync()
        self.quick.reload()

    def start(self, indices):
        if self.job or self.reader:
            return
        self.editor.cancel_pick()
        self.stopped = False
        self.tmp = tempfile.TemporaryDirectory(prefix="simulform-")
        self.job_dir = Path(self.tmp.name)
        self.indices = indices
        for i in indices:
            self.runs.pop(i, None)
            self.errors.pop(i, None)
        self.refresh()
        self.partial = b""
        write_json(self.job_dir / "job.json", dict(project=self.project.data(), indices=indices))
        proc = QProcess(self)
        self.job = proc
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        env.insert("OPENBLAS_NUM_THREADS", "1")
        proc.setProcessEnvironment(env)
        proc.readyReadStandardOutput.connect(self.worker_progress)
        proc.finished.connect(self.finish)
        proc.errorOccurred.connect(self.worker_error)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.set_busy(True, "计算中")
        folder = str(self.job_dir)
        params = [] if getattr(sys, "frozen", False) else ["-m", "simulform"]
        proc.start(sys.executable, params + ["--worker", folder])

    def worker_progress(self):
        if not self.job:
            return
        self.partial += bytes(self.job.readAllStandardOutput())
        while b"\n" in self.partial:
            line, self.partial = self.partial.split(b"\n", 1)
            try:
                data = json.loads(line)
                num = self.indices.index(data["index"])
                percent = max(0, data["percent"])
                self.progress.setValue(round((num * 100 + percent) / len(self.indices)))
                self.message(f"{num + 1}/{len(self.indices)}   " + data["message"])
            except (ValueError, KeyError):
                continue

    def worker_error(self, error):
        if error == QProcess.FailedToStart and self.job:
            self.finish(-1)

    def stop(self):
        if self.job:
            self.stopped = True
            self.job.kill()

    def finish(self, code, *args):
        if not self.job:
            return
        proc = self.job
        self.job = None
        stderr = bytes(proc.readAllStandardError()).decode("utf8", "replace")
        ok = False
        try:
            if self.stopped:
                self.message("已取消本轮计算")
                return
            file = self.job_dir / "status.json"
            status = json.loads(file.read_text("utf8")) if file.exists() else {}
            if code != 0 or "fatal" in status:
                raise DesignError(status.get("fatal") or stderr[-460:] or "计算进程异常退出")
            new = {}
            for i in self.indices:
                if str(i) in status["errors"]:
                    self.errors[i] = status["errors"][str(i)]
                else:
                    r = Run.load(self.job_dir / str(i))
                    if r.matches(self.project, i):
                        new[i] = r
            self.runs.update(new)
            failed = len(self.indices) - len(new)
            ok = failed == 0
            if failed:
                self.message(f"完成 {len(new)} 组，{failed} 组需要检查，详见计算记录")
                if self.project.index in self.errors:
                    self.results_page(self.result.detail)
                else:
                    self.results_page(self.result.compare)
            else:
                self.message(f"已完成 {len(new)} 组工况    点焊盘查看波形，右键添加信号源或负载")
        except (OSError, ValueError, KeyError) as e:
            self.message("未完成计算，请查看计算记录")
            self.errors[self.project.index] = str(e)
            self.results_page(self.result.detail)
        finally:
            self.set_busy(False)
            self.refresh()
            proc.deleteLater()
            self.tmp.cleanup()
            self.tmp = None
            self.completed.emit(ok)

    def closeEvent(self, event):
        if self.reader:
            event.ignore()
            self.message("请等待板图读取完成")
            return
        if not self.confirm_saved():
            event.ignore()
            return
        if not self.waves.shutdown():
            event.ignore()
            self.waves.job.finished.connect(self.close, Qt.SingleShotConnection)
            return
        if self.job:
            proc = self.job
            self.stop()
            proc.waitForFinished(3000)
        if self.guide is not None:
            self.guide.close()
        event.accept()


def launch(file=None, smoke=None):
    error = None
    try:
        if file and open_as_lab(file):
            from .lab import launch_lab

            return launch_lab(file, smoke=smoke)
    except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError) as exc:
        if Path(file).suffix.lower() != ".json":
            raise
        error = f"无法打开 JSON 文件。\n{exc}"
        if smoke:
            raise DesignError(error) from exc
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Simulform")
    app.setApplicationVersion(__version__)
    theme(app)
    window = Window(not file, smoke=bool(smoke))
    window.show()
    if smoke:

        def save_screen(ok):
            def capture():
                saved = window.grab().save(str(smoke))
                app.exit(0 if ok and saved else 1)

            QTimer.singleShot(180, capture)

        def done(ok):
            panel = window.waves
            if file and window.ports.groups and panel.points:
                nets = {c.net for c in window.ports.groups.values() if c.sources}
                nets.update(c.reference for c in window.ports.groups.values() if c.sources and c.physical)
                driven = {n for n, spot in panel.points.items() if spot.obj.net in nets}

                def pads_ready():
                    save_screen(
                        ok
                        and all(
                            (r := panel.readings.get(n))
                            and r.curves
                            and r.capture
                            and r.capture.info.get("model") == "pad_signals"
                            and (
                                not panel.paired
                                or not any(c.unit == "A" for c in r.curves)
                                or n in panel.table.companions
                            )
                            for n in driven
                        )
                    )

                if panel.queued or panel.job:
                    panel.updated.connect(pads_ready, Qt.SingleShotConnection)
                else:
                    pads_ready()
                return
            if not ok or file:
                save_screen(ok)
                return
            # Exercise the packaged transient solver and both panes on the built-in board.

            def compare():
                panel.choose_difference((1, 2))
                save_screen(panel.delta is not None and len(panel.scope.selected) == 3)

            panel.updated.connect(compare, Qt.SingleShotConnection)
            for name in ("J2.1", "J3.1"):
                pin = window.project.board.pad(name)
                panel.picked(pin, window.project.board.terminal_layer(pin), pin.pos)

        window.completed.connect(done)
        if file:
            window.imported.connect(window.all_cases)
        QTimer.singleShot(240000, lambda: app.exit(3))
    if error:
        QMessageBox.warning(window, "无法打开文件", error)
    elif file:
        window._open_board(file)
    return app.exec()
