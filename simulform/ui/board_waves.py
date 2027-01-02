"""Linked PCB and oscilloscope workspace, with one cancellable solver per board window."""

from __future__ import annotations

from copy import deepcopy
from functools import partial
from threading import Event

from PySide6.QtCore import QPointF, QSignalBlocker, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QSplitter,
)
from shapely import Point

from ..board import Pad, Via
from ..project import Project
from ..signals.pointwaves import (
    Curve,
    Reading,
    Session,
    Settings,
    Source,
    Spot,
    endpoints,
    named_sources,
    subtract,
)
from ..signals.report import PALETTE, engineering
from .board_probe import sample
from .exports import output_file, write_png
from .linked_plot import LinkedPlot, PointTable, tint
from .style import btn, divider, glyph, label, layout, pane
from .workspace import ElidedLabel


class ProbeJob(QThread):
    def __init__(self, dock):
        super().__init__(dock)
        # Changing the selected case in the GUI cannot redirect an in-flight solve.
        p = dock.project
        self.project = Project(p.board, deepcopy(p.cases), p.index, p.path, dict(p.analysis))
        self.run_data = dock.owner.view.run
        self.number = dock.generation
        self.points = tuple(dock.points.values())
        self.session = dock.session
        self.superseded = Event()
        self.options = dict(
            live=dock.live,
            selected=dock.source.currentData(),
            settings=dock.settings,
            routes=dict(dock.paths),
            cancel=lambda: self.superseded.is_set() or self.isInterruptionRequested(),
            cancel_copper=self.isInterruptionRequested,
        )
        self.results = {}

    def run(self):
        try:
            self.results = self.session.solve(self.project, self.run_data, self.points, **self.options)
        except Exception as exc:  # noqa: BLE001 - surface the solver error inside the dock.
            self.results = {p.number: Reading("计算未完成", reason=str(exc)) for p in self.points}


class BoardSplit(QSplitter):
    """Share the board area without forcing open the other workspace panels."""

    def __init__(self, owner):
        super().__init__(Qt.Horizontal)
        self.view = owner.view
        self.original_height = self.view.minimumHeight()
        self.setHandleWidth(5)
        self.setChildrenCollapsible(False)
        self.preference = "auto"
        self.addWidget(self.view)
        self.waves = BoardWaves(owner, self)
        self.addWidget(self.waves)
        self.waves.hide()
        self.setStretchFactor(0, 1)
        self.setStretchFactor(1, 1)
        self.setMinimumSize(320, self.original_height)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)

    def arrange(self, preference=None, *, reset=False):
        if preference is not None:
            self.preference = preference
        if self.waves.isHidden():
            self.view.setMinimumHeight(self.original_height)
            return
        w, h = self.width(), self.height()
        vertical = self.preference == "vertical" or (self.preference == "auto" and w < max(824, h * 1.25))
        if h < 397:
            vertical = False
        if w < 653:
            vertical = True
        target = Qt.Vertical if vertical else Qt.Horizontal
        changed = self.orientation() != target
        self.view.setMinimumHeight(
            min(150, max(72, h // 3)) if vertical else min(self.original_height, 150)
        )
        if changed:
            self.setOrientation(target)
        if reset or changed or preference is not None:
            span = h if vertical else w
            share = int(span * (0.44 if vertical else 0.55))
            self.setSizes([share, span - share])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()


class BoardWaves(QFrame):
    updated = Signal()

    def __init__(self, owner, split):
        super().__init__()
        self.setObjectName("pane")
        self.owner = owner
        self.split = split
        self.setMinimumSize(303, 178)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.points = {}
        self.active = None
        self.readings = {}
        self.hidden = set()
        self.channels = {}
        self.manual = {}
        self.paths = {}
        self.settings = Settings()
        self.live = None
        self.preview = False
        self.paired = False
        self._paired_override = False
        self.pair = None
        self.difference_unit = None
        self.delta = None
        self.stamp = None
        self.auto_open = True
        self.session = Session()
        self.job = None
        self.generation = 0
        self.queued = False
        self.pending_edit = False
        self.timer = QTimer(self, singleShot=True)
        self.timer.setInterval(62)
        self.timer.timeout.connect(self.launch)
        self._widgets()
        owner.view.wavePicked.connect(self.picked)

    @property
    def project(self):
        return self.owner.project

    def _widgets(self):
        body = layout(self, spacing=0)
        self.head = pane("strip")
        head = layout(self.head, row=True, margin=(8, 3, 5, 3), spacing=4)
        body.addWidget(self.head)
        self.logo = glyph("scope", "teal", 17)
        head.addWidget(self.logo)
        self.title = label("联动波形", "heading")
        head.addWidget(self.title)
        head.addSpacing(3)
        self.source = QComboBox()
        self.source.setMinimumWidth(94)
        self.source.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.source.setAccessibleName("测点波形来源")
        self.source.setToolTip(
            "自动匹配当前实验、工程信号及供电工况。无信号的两端线路使用标明参数的测试阶跃。"
        )
        self.source.currentIndexChanged.connect(self.change_source)
        head.addWidget(self.source, 1)
        self.vi_button = btn(
            "U/I", fn=self.toggle_paired, style="mini", tip="同时显示各测点的电压和电流，颜色对应板上编号"
        )
        self.vi_button.setCheckable(True)
        self.vi_button.setAccessibleName("同时显示电压和电流")
        self.vi_button.hide()
        head.addWidget(self.vi_button)
        self.tracks = btn("分轨", "layers", self.toggle_tracks, "mini", "叠加或分轨显示各测点")
        self.tracks.setCheckable(True)
        head.addWidget(self.tracks)
        self.compare = btn(
            "差值", "compare", self.difference_menu, "mini", "测点差值，比较同次仿真的两个电压或电流"
        )
        self.compare.setCheckable(True)
        head.addWidget(self.compare)
        self.tools = btn("工具", "tune", style="mini", tip="波形设置、测试路径、布局与导出")
        self.tools_menu = QMenu(self.tools)
        self.tools.setMenu(self.tools_menu)
        self.tools_menu.aboutToShow.connect(self.populate_menu)
        head.addWidget(self.tools)
        self.close_button = btn(
            "×", fn=lambda: self.show_split(False), style="tool", tip="收起波形，保留测点  Ctrl+4"
        )
        head.addWidget(self.close_button)
        self.legend = pane()
        self.legend_line = layout(self.legend, row=True, margin=(8, 3, 8, 3), spacing=5)
        self.legend.hide()
        body.addWidget(self.legend)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        self.scope = LinkedPlot()
        scroll.setWidget(self.scope)
        self.scroll = scroll
        body.addWidget(scroll, 1)
        self.times = ElidedLabel()
        self.times.setContentsMargins(8, 0, 5, 0)
        self.times.setFixedHeight(24)
        self.times.setAccessibleName("波形双游标与时间差")
        body.addWidget(self.times)
        self.table = PointTable()
        self.table.activatePoint.connect(self.activate)
        self.table.centerPoint.connect(self.locate)
        self.table.channelRequested.connect(self.channel_menu)
        self.table.removePoint.connect(self.remove)
        self.table.togglePoint.connect(self.toggle_point)
        self.scope.cursorMoved.connect(self.update_cursors)
        body.addWidget(self.table)
        body.addWidget(divider())
        self.footer = pane("strip")
        bottom = layout(self.footer, row=True, margin=(8, 2, 6, 2), spacing=3)
        self.hint = ElidedLabel()
        self.hint.setAccessibleName("当前测点来源与计算说明")
        bottom.addWidget(self.hint, 1)
        self.port_buttons = {}
        for role, title, symbol, key in (
            ("source", "信号源", "power", "Shift"),
            ("load", "负载", "wire", "Ctrl"),
        ):
            button = btn(
                title,
                symbol,
                lambda r=role: self.owner.ports.use_point(r),
                "mini",
                f"在所选焊盘添加或编辑{title}    {key} + 单击焊盘",
            )
            self.port_buttons[role] = button
            bottom.addWidget(button)
        self.info = btn("参数", "info", self.details, "mini", "查看测点参数与波形依据")
        self.clear_button = btn("清空", "trash", self.clear, "mini", "移除全部波形测点")
        bottom.addWidget(self.info)
        bottom.addWidget(self.clear_button)
        body.addWidget(self.footer)
        self.channel_popup = QMenu(self)
        self.difference_popup = QMenu(self)

    def show_split(self, visible, *, manual=True):
        if manual:
            self.auto_open = visible
        if visible and self.owner.editor.picking:
            self.owner.editor.cancel_pick()
        if not visible and self.owner.ports.active:
            self.owner.ports.close_editor()
        changed = self.isHidden() == visible
        self.setVisible(visible)
        self.owner.view.set_wave_mode(visible)
        self.owner.bar.sync_wave(visible)
        self.split.arrange(reset=changed)
        if visible:
            self.owner.adapt_layout()
            self.markers()
            if changed:
                self.sync()
                if (self.pending_edit or self.points.keys() - self.readings.keys()) and not self.queued:
                    self.schedule()
        else:
            self.cancel()
            self.owner.adapt_layout()
            self.owner.view.setFocus()

    def toggle(self):
        self.show_split(self.isHidden())

    def install(self):
        self.cancel()
        self.paired = False
        self._paired_override = False
        self.auto_open = True
        self.live = None
        self.stamp = None
        self.paths.clear()
        with QSignalBlocker(self.source):
            self.source.setCurrentIndex(0)
        self.settings = Settings()
        self.points.clear()
        self.hidden.clear()
        self.active = None
        self.show_split(False, manual=False)
        self.session = Session()
        self.sync()

    def sync(self):
        p = self.project
        if p is None:
            return
        stamp = (p.index, p.signature(p.index), id(self.owner.view.run), id(p.analysis.get("experiments")))
        if stamp == self.stamp:
            return
        if self.stamp and self.stamp[:2] != stamp[:2]:
            self.live = None
        self.stamp = stamp
        self.fill_sources()
        self.recompute()

    def fill_sources(self, select=None):
        old = select or self.source.currentData()
        with QSignalBlocker(self.source):
            self.source.clear()
            self.source.addItem("自动匹配", "auto")
            if self.owner.ports.groups:
                self.source.addItem("焊盘激励", "pads")
            self.source.addItem("供电阶跃", "power")
            self.source.addItem("线路测试阶跃", "line")
            for s in named_sources(self.project, self.live):
                self.source.addItem(s.title, s.key)
            self.source.setCurrentIndex(max(0, self.source.findData(old)))

    def remember(self, data, capture, *, open_on_board=False):
        if not capture or capture.axis != "time" or len(capture.x) < 2:
            return
        name = str(capture.info.get("title", "信号实验"))
        self.live = Source("live", "最近 · " + name, data, capture)
        self.fill_sources("live" if open_on_board else None)
        if open_on_board:
            self.show_split(True)
            for pad in list(endpoints(self.project, data))[:2]:
                if len(self.points) >= len(PALETTE):
                    break
                self.add(pad, self.project.board.terminal_layer(pad), pad.pos, refresh=False)
        self.recompute()

    def change_source(self, *args, keep_ports=False):
        self.pending_edit = False
        if keep_ports and self.source.currentData() in ("auto", "pads"):
            # A new DC result changes the board overlays, not the choice of
            # voltage/current at each independently driven terminal.
            driven = set(self.owner.ports.groups)
            driven.update(c.reference for c in self.owner.ports.groups.values() if c.physical)
            self.channels = {
                n: name
                for n, name in self.channels.items()
                if n in self.points and self.points[n].obj.net in driven
            }
        else:
            self.channels.clear()
        self.manual.clear()
        self.readings.clear()
        self.draw(preserve=False)
        self.schedule()

    def recompute(self):
        self.session = Session()
        self.change_source(keep_ports=True)

    def ports_edited(self, net, *, structural=False, remap=False):
        """Coalesce slider/text changes without rebuilding the board or losing the cursors."""
        previous = self.source.currentData()
        groups = self.owner.ports.groups
        if structural and not self._paired_override and any(len(c.sources) > 1 for c in groups.values()):
            self.paired = True
        if not groups:
            self.paired = self._paired_override = False
        if structural or previous not in ("auto", "pads"):
            self.fill_sources("pads" if previous == "pads" else "auto")
        if self.source.currentData() != previous:
            self.change_source()
            return
        affected = {net}
        for c in groups.values():
            if c.physical:
                affected.update((c.net, c.reference))
        for n, spot in self.points.items():
            if spot.obj.net in affected:
                self.manual.pop(n, None)
        self.pending_edit = bool(self.points)
        if structural:
            self.draw()
            self.owner.quick.reload()
        self.schedule(keep_copper=not (structural or remap))

    def cancel(self, *, keep_copper=False):
        self.timer.stop()
        self.queued = False
        self.generation += 1
        if self.job:
            if keep_copper:
                # Frequency and amplitude edits supersede the SPICE run, but
                # can use a large plane already being meshed in this worker.
                self.job.superseded.set()
            else:
                self.job.requestInterruption()

    def shutdown(self):
        self.cancel()
        return not self.job or self.job.wait(4000)

    def schedule(self, *, keep_copper=False):
        self.cancel(keep_copper=keep_copper)
        if self.points and not self.isHidden():
            self.queued = True
            self.timer.start(105 if self.pending_edit else 62)
        self.refresh_status()

    def launch(self):
        if self.job or not self.queued or self.isHidden():
            return
        self.queued = False
        self.job = ProbeJob(self)
        self.job.finished.connect(self.finished)
        self.job.start()

    def finished(self):
        job = self.job
        self.job = None
        job.deleteLater()
        if self.generation == job.number:
            self.readings = job.results
            for n, channel in list(self.channels.items()):
                reading = self.readings.get(n)
                if reading and not reading.selected(channel):
                    self.channels.pop(n, None)
            adapting = self.pending_edit
            self.pending_edit = False
            self.draw(adapt=adapting)
            self.owner.quick.reload()
            self.updated.emit()
        if self.queued and not self.timer.isActive():
            self.launch()

    def picked(self, obj, layer, xy):
        if self.owner.reader or self.owner.editor.picking or not obj.net:
            return
        opening = self.isHidden()
        if opening:
            if not self.auto_open:
                return
            self.show_split(True, manual=False)
        self.add(obj, layer, xy)
        self.owner.ports.follow(obj)
        if opening:
            self.owner.view.reveal_wave_marker()

    def add(self, obj, layer, xy, *, refresh=True):
        if isinstance(obj, Via) or (isinstance(obj, Pad) and obj.outer(layer).covers(Point(obj.pos))):
            xy = obj.pos
        for number, spot in self.points.items():
            if spot.matches(obj, layer, xy, 3 / max(0.01, self.owner.view.scale)):
                self.hidden.discard(number)
                self.active = number
                if refresh:
                    self.draw()
                    if number not in self.readings:
                        self.schedule()
                return
        if len(self.points) >= len(PALETTE):
            self.message("最多同时比较 8 个测点，请先移除一个")
            return
        number = next(n for n in range(1, len(PALETTE) + 1) if n not in self.points)
        self.points[number] = Spot(number, obj, layer, tuple(xy))
        self.active = number
        if refresh:
            self.draw()
            self.schedule()

    def remove(self, number):
        if number not in self.points:
            return
        self.cancel()
        for mapping in (self.points, self.channels, self.readings, self.manual):
            mapping.pop(number, None)
        self.hidden.discard(number)
        if self.active == number:
            self.active = next(reversed(self.points), None)
        if not self.points:
            self.pending_edit = False
        self.draw()
        if self.pending_edit or self.points.keys() - self.readings.keys():
            self.schedule()
        self.owner.quick.reload()

    def clear(self):
        self.cancel()
        self.pending_edit = False
        self.active = None
        self.points.clear()
        self.readings.clear()
        self.hidden.clear()
        self.channels.clear()
        self.manual.clear()
        self.draw()
        self.owner.quick.reload()

    def activate(self, number):
        if number in self.points:
            self.active = number
            self.markers()
            self.refresh_status()

    def markers(self):
        if not self.isHidden():
            marks = [
                (n, spot.xy, spot.layer, tint(n), self.active == n)
                for n, spot in self.points.items()
                if n not in self.hidden
            ]
            self.owner.view.set_wave_markers(marks, self.owner.ports.markers(self.points, marks))

    def locate(self, number):
        if number not in self.points:
            return
        self.show_split(True)
        self.hidden.discard(number)
        self.active = number
        point = self.points[number]
        self.owner.view.selected = point.obj
        self.owner.view.focus_at(point.xy, point.layer, point.obj.net, zoom=2)
        self.draw()

    def toggle_point(self, number):
        self.hidden.symmetric_difference_update([number])
        self.active = number
        self.draw()

    def toggle_tracks(self):
        self.scope.separate = not self.scope.separate
        self.tracks.setChecked(self.scope.separate)
        self.scope.fit_tracks()
        self.scope.update()

    def toggle_paired(self):
        self.paired = not self.paired
        self._paired_override = True
        self.draw()
        self.owner.quick.reload()

    def complement(self, n, curve):
        """Pair the selected channel with the actual voltage/current at that same probe."""
        rd = self.readings.get(n)
        if not self.paired or not rd or not rd.capture or n in self.manual:
            return None
        if rd.capture.info.get("model") != "pad_signals":
            return None
        if curve.unit == "V":
            if curve.name in ("负载端电压", "负载回流压降"):
                return rd.selected("负载电流")
            return next((c for c in rd.curves if c.unit == "A" and c.name != "设定电流"), None)
        if curve.unit == "A":
            if curve.name == "负载电流" and (v := rd.selected("负载端电压")):
                return v
            return rd.selected("端电压") or rd.selected("回流压降")
        return None

    def curve(self, n):
        if n in self.manual:
            return self.manual[n]
        if reading := self.readings.get(n):
            return reading.selected(self.channels.get(n))
        return None

    def comparison_curve(self, n, unit):
        curve = self.curve(n)
        if not unit or not curve or curve.unit == unit:
            return curve
        other = self.complement(n, curve)
        return other if other and other.unit == unit else None

    def comparable(self, a, b, unit=None):
        first, second = self.comparison_curve(a, unit), self.comparison_curve(b, unit)
        return bool(
            a != b
            and first
            and second
            and a not in self.hidden
            and b not in self.hidden
            and a not in self.manual
            and b not in self.manual
            and first.unit in ("V", "A")
            and first.unit == second.unit
            and self.readings[a].capture is not None
            and self.readings[a].capture is self.readings[b].capture
            and max(first.time[0], second.time[0]) < min(first.time[-1], second.time[-1])
        )

    def difference_menu(self):
        self.compare.setChecked(bool(self.pair))
        menu = self.difference_popup
        menu.clear()
        current = self.active
        if self.pair:
            menu.addAction("关闭差值", self.choose_difference)
            menu.addSeparator()
        paired = self.paired and bool(self.table.companions)
        choices = (("V", "电压差"), ("A", "电流差")) if paired else ((None, ""),)
        for unit, label_text in choices:
            targets = [n for n in self.points if self.comparable(current, n, unit)]
            if not targets:
                continue
            parent = menu.addMenu(label_text) if unit else menu
            for n in targets:
                for a, b in ((current, n), (n, current)):
                    title = f"P{a} − P{b}    {self.points[a].name} − {self.points[b].name}"
                    action = parent.addAction(
                        title.replace("&", "&&"), partial(self.choose_difference, (a, b), unit)
                    )
                    action.setCheckable(True)
                    action.setChecked(self.pair == (a, b) and (unit is None or self.delta.unit == unit))
        if not menu.actions():
            menu.addAction("请选择同次仿真的两个电压或两个电流").setEnabled(False)
        anchor = self.tools if self.compare.isHidden() else self.compare
        menu.popup(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def choose_difference(self, pair=None, unit=None):
        self.pair = pair or None
        self.difference_unit = unit
        self.draw()

    def unbound_preview(self):
        """A lab session can show its channels even before PCB probes are assigned."""
        capture = self.live.capture
        names = [k for k in capture.info.get("visible", capture.values) if k in capture.values][:8]
        while self.legend_line.count():
            child = self.legend_line.takeAt(0).widget()
            if child:
                child.hide()
                child.deleteLater()
        traces = {}
        for i, k in enumerate(names, 1):
            traces[k] = i, Curve(k, capture.x, capture.values[k], capture.units[k], "实验预览")
            tag = ElidedLabel()
            tag.setStyleSheet(f"background:#21384c;color:{tint(i)};border-radius:4px;padding:3px")
            tag.setText("  " + k)
            tag.setToolTip(k)
            tag.setFixedHeight(24)
            self.legend_line.addWidget(tag, 1)
        return traces

    def draw(self, *, preserve=True, adapt=False):
        self.markers()
        self.table.populate(self.points, self.active, self.hidden)
        found = {n: c for n in self.points if (c := self.curve(n))}
        companions = {n: other for n, c in found.items() if (other := self.complement(n, c))}
        self.vi_button.setVisible(
            bool(self.owner.ports.groups) and self.source.currentData() in ("auto", "pads")
        )
        self.vi_button.setChecked(self.paired)
        self.table.refresh(self.readings, found, self.queued or bool(self.job), companions)
        traces = {}
        for n, c in found.items():
            if n in self.hidden:
                continue
            name = f"P{n}  {self.points[n].name}"
            if n in companions:
                for channel in sorted((c, companions[n]), key=lambda item: item.unit != "V"):
                    traces[f"{name}  ·  {channel.name}"] = n, channel
            else:
                traces[name] = n, c
        self.preview = not found and self.live is not None and self.source.currentData() == "live"
        if self.preview:
            traces = self.unbound_preview()
        self.legend.setVisible(self.preview)
        self.delta = None
        unit = self.difference_unit
        if self.pair and self.comparable(*self.pair, unit):
            a, b = self.pair
            tag = {"V": "ΔU", "A": "ΔI"}.get(unit, "Δ")
            self.delta = subtract(
                f"{tag} P{a}−P{b}", self.comparison_curve(a, unit), self.comparison_curve(b, unit)
            )
            traces[self.delta.name] = 0, self.delta
        else:
            self.pair = self.difference_unit = None
        self.compare.setChecked(bool(self.pair))
        focus = next(
            (
                self.readings[n].capture.info["focus"]
                for n in found
                if n not in self.hidden
                and n not in self.manual
                and self.readings[n].capture
                and self.readings[n].capture.info.get("model") == "pad_signals"
            ),
            None,
        )
        self.scope.display(traces, preserve=preserve, adapt=adapt, focus=focus)
        self.refresh_status()
        self.update_cursors()
        self.fit_rows()

    def update_cursors(self):
        self.table.update_values(self.scope.cursors)
        text = tooltip = self.scope.cursor_summary()
        if self.delta and self.scope.capture:
            a, b = (engineering(self.delta.at(t), self.delta.unit, 6) for t in self.scope.cursors)
            difference = f"{self.delta.name}    A  {a}    B  {b}"
            tooltip = difference + "\n" + text
            start, stop = self.scope.cursors
            interval = "       Δt  " + engineering(stop - start, "s")
            text = difference + interval if self.width() >= 450 else difference
        self.times.setText("  " + text)
        self.times.setToolTip(tooltip)
        self.times.setVisible(bool(text) and self.height() >= 305)

    def message(self, text):
        self.hint.setText(text.replace("\n", "  "))
        self.hint.setToolTip(text)

    def refresh_status(self):
        self.owner.ports.response()
        n = self.active
        has_point = n in self.points
        has_pad = has_point and isinstance(self.points[n].obj, Pad)
        for button in self.port_buttons.values():
            button.setVisible(has_pad)
        self.clear_button.setEnabled(has_point)
        self.info.setEnabled(has_point)
        self.tracks.setEnabled(bool(self.scope.selected) or self.scope.separate)
        self.title.setText(f"波形 · {len(self.points)}" if has_point else "联动波形")
        self.scope.pending = "点击板上的焊盘或走线，添加测点"
        if self.owner.view.port_mode:
            action = self.owner.view.port_mode
            role = "信号源" if action == "source" else "负载"
            self.scope.pending = (
                "点击回流焊盘，按 Esc 取消" if action == "return" else f"点击焊盘放置{role}，按 Esc 取消"
            )
            self.message(self.scope.pending)
        elif self.pending_edit and self.points:
            self.message("更新中 · 暂显上次读数" if self.scope.capture else "正在计算焊盘激励…")
            self.scope.pending = "正在计算焊盘激励…"
        elif self.preview:
            self.message("实验预览 · 尚未绑定位置。点击板图后，从下方「通道」手动对照。")
        elif not has_point:
            self.message("右键焊盘添加信号源或负载，可同时比较 8 个测点")
        elif self.queued or self.job and self.job.number == self.generation:
            self.message("正在计算测点波形…")
            self.scope.pending = "正在计算波形…"
        elif self.hidden.issuperset(self.points):
            self.scope.pending = "点击下方测点编号，重新显示曲线"
            self.message("所有测点已隐藏")
        elif (reading := self.readings.get(n)) and (curve := self.curve(n)):
            sources = {
                self.readings[i].title
                for i in self.points
                if i in self.readings and self.curve(i) and i not in self.hidden
            }
            prefix = "独立激励 · " if len(sources) > 1 else ""
            if n in self.manual:
                prefix += "手动对照 · "
            detail = curve.detail
            if other := self.complement(n, curve):
                detail += "  ·  " + other.detail
            self.message(f"{prefix}P{n}   {reading.title}   ·   {detail}")
            self.scope.pending = "点击测点编号显示曲线"
        else:
            reason = reading.reason if reading else "请选择有时域数据的信号来源"
            self.message(f"P{n}   {reason}")
            self.scope.pending = "当前测点没有可用波形\n点击「参数」查看原因和可选操作"
        self.scope.update()

    def fit_rows(self):
        height = self.height()
        # Keep both readings in view on a small laptop even with a vertical split.
        space = max(29, height - 240)
        used = 0
        for row in range(self.table.rowCount()):
            size = self.table.rowHeight(row)
            if used and used + size > space:
                break
            used += size
        self.table.setFixedHeight(25 + max(29, used))
        self.times.setVisible(bool(self.scope.capture) and height >= 305)
        self.logo.setVisible(self.width() >= 525)
        self.title.setVisible(self.width() >= (470 if not self.vi_button.isHidden() else 408))
        self.tracks.setText("分轨" if self.width() >= 455 else "")
        self.compare.setVisible(self.width() >= 455 and len(self.points) >= 2)
        self.tools.setText("工具" if self.width() >= 384 else "")
        self.clear_button.setText("清空" if self.width() >= 405 else "")
        self.port_buttons["source"].setText("信号源" if self.width() >= 424 else "")
        self.port_buttons["load"].setText("负载" if self.width() >= 424 else "")
        self.head.setFixedHeight(38)
        self.footer.setVisible(height >= 240)
        if self.active in self.table.ids:
            self.table.scrollToItem(self.table.item(self.table.ids.index(self.active), 1))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "table"):
            self.fit_rows()

    def channel_menu(self, number=None):
        n = number or self.active
        if n not in self.points:
            return
        self.activate(n)
        row_index = self.table.ids.index(n)
        self.table.setCurrentCell(row_index, 2)
        menu = self.channel_popup
        menu.clear()
        reading = self.readings.get(n)
        curve = self.curve(n)
        if reading:
            for c in reading.curves:
                label_text = f"{c.name}   ·   {c.unit}".replace("&", "&&")
                action = menu.addAction(label_text, partial(self.choose_channel, n, c.name))
                action.setCheckable(True)
                action.setChecked(c is curve)
                action.setToolTip(c.detail)
            if reading.capture and self.source.currentData() not in ("auto", "power", "line", "pads"):
                manual_menu = menu.addMenu("手动对照其他通道")
                for key, unit in reading.capture.units.items():
                    action = manual_menu.addAction(
                        f"{key}   ·   {unit}".replace("&", "&&"), partial(self.bind_channel, n, key)
                    )
                    action.setCheckable(True)
                    action.setChecked(n in self.manual and self.manual[n].name == key)
                if n in self.manual:
                    menu.addAction("取消手动对照", partial(self.choose_channel, n, None))
        if menu.actions():
            menu.addSeparator()
        menu.addAction("定位到板图", partial(self.locate, n))
        menu.addAction("查看参数与信号来源", self.details)
        menu.addAction("显示曲线" if n in self.hidden else "隐藏曲线", partial(self.toggle_point, n))
        menu.addAction("配置线路测试…", self.configure_route)
        menu.addAction("移除此测点", partial(self.remove, n))
        cell = self.table.visualItemRect(self.table.item(row_index, 2))
        menu.popup(self.table.viewport().mapToGlobal(cell.bottomLeft()))

    def bind_channel(self, n, name):
        reading = self.readings.get(n)
        if not reading or not reading.capture or name not in reading.capture.values:
            return
        capture = reading.capture
        self.manual[n] = Curve(
            name,
            capture.x,
            capture.values[name],
            capture.units[name],
            "手动选择实验通道，未验证此位置的电气连接",
        )
        self.channels.pop(n, None)
        self.hidden.discard(n)
        self.draw()

    def choose_channel(self, n, name):
        self.manual.pop(n, None)
        self.channels[n] = name
        self.hidden.discard(n)
        self.draw()

    def populate_menu(self):
        menu = self.tools_menu
        menu.clear()
        ports = menu.addMenu("焊盘信号源与负载")
        self.owner.ports.populate(ports)
        menu.addSeparator()
        menu.addAction("复位缩放与双游标", self.scope.fit).setEnabled(bool(self.scope.capture))
        menu.addAction("测点通道…", self.channel_menu).setEnabled(bool(self.points))
        if self.owner.ports.groups:
            paired = menu.addAction("同时显示电压和电流", self.toggle_paired)
            paired.setCheckable(True)
            paired.setChecked(self.paired)
        menu.addAction("测点差值…", self.difference_menu).setEnabled(len(self.points) >= 2)
        menu.addAction("测点参数与信号来源…", self.details).setEnabled(bool(self.points))
        menu.addSeparator()
        menu.addAction("阶跃参数…", self.configure)
        menu.addAction("线路与回流参考…", self.configure_route)
        menu.addAction("重新计算波形", self.recompute).setEnabled(bool(self.points))
        menu.addSeparator()
        for key, name in (("auto", "自动分屏"), ("horizontal", "左右分屏"), ("vertical", "上下分屏")):
            action = menu.addAction(name, partial(self.split.arrange, key))
            action.setCheckable(True)
            action.setChecked(self.split.preference == key)
        menu.addSeparator()
        menu.addAction("导出同屏 PNG…", self.export)
        menu.addAction("清空波形测点", self.clear).setEnabled(bool(self.points))

    def configure(self, field=None):
        from .wave_settings import SettingsDialog

        window = SettingsDialog(self, self.settings)
        if field == "receiver_ohm":
            window.load.setCurrentIndex(1)
        if field == "load":
            window.load.setFocus()
        elif field in window.fields:
            target = window.fields[field]
            target.setFocus()
            target.selectAll()
        if window.exec() == QDialog.Accepted and window.settings != self.settings:
            self.settings = window.settings
            self.recompute()
        window.deleteLater()

    def configure_route(self):
        from .pickcircuit import RouteDialog

        previous = self.points.get(self.active)
        net = previous.obj.net if previous else ""
        self.routes = {"LINE": self.paths[net]} if net in self.paths else {}
        dialog = RouteDialog(self, {"LINE": "测试阶跃"})
        if not self.routes and dialog.net.findData(net) >= 0:
            dialog.net.setCurrentIndex(dialog.net.findData(net))
        if dialog.exec() == QDialog.Accepted:
            if dialog.spec:
                self.paths[dialog.net.currentData()] = dialog.spec
            else:
                self.paths.pop(net, None)
            self.fill_sources("line")
            self.recompute()
        dialog.deleteLater()

    def details(self):
        n = self.active
        if n not in self.points:
            return
        obj, layer, xy = self.points[n].position
        view = self.owner.view
        probe = sample(self.project.board, view.run, QPointF(*xy), layer, obj, view.kind)
        reading = self.readings.get(n)
        curve = self.curve(n)
        lines = [f"P{n}    {self.points[n].description}"]
        if reading:
            lines.append(reading.title)
            if curve:
                interval = engineering(curve.time[0], "s") + " 至 " + engineering(curve.time[-1], "s")
                lines.extend([curve.name + " · " + curve.detail, f"{len(curve.time):,} 点    {interval}"])
            else:
                lines.extend((reading.reason, "可在来源框选择已运行的实验，点「通道」手动对照。"))
            info = reading.capture.info if reading.capture else {}
            if info.get("model") == "pad_signals":
                connections = info["connections"]
                lines.extend(connections[:5])
                if len(connections) > 5:
                    lines.append("更多端口请展开下方详细信息。")
                if curve and (other := self.complement(n, curve)):
                    lines.append(other.name + " · " + other.detail)
            if power := info.get("power_probe"):
                lines.append(
                    "每个负载的去耦电容 "
                    + engineering(power["capacitance_f"], "F")
                    + "    上升时间 "
                    + engineering(power["rise_s"], "s")
                )
            if info.get("model") == "tdr":
                path = info.get("routes", {}).get("LINE", {})
                params = info.get("parameters", {})
                lines.append(
                    f"{path.get('source', '')} → {path.get('destination', '')}    "
                    f"参考 {path.get('reference', '')}    {params.get('rs', '')} Ω 驱动"
                )
            for key in ("notes", "warnings"):
                if isinstance(info.get(key), list):
                    lines.extend(str(note) for note in info[key][:6] if str(note) not in lines)
        if len({r.title for r in self.readings.values() if r.curves}) > 1:
            lines.append("不同实验按各自的仿真时间对齐，激励独立。未采样处不外推。")
        dialog = QMessageBox(self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setWindowTitle("测点参数与信号来源")
        dialog.setText("\n".join(lines)[:1300])
        if reading and reading.capture and reading.capture.info.get("model") == "pad_signals":
            info = reading.capture.info
            dialog.setDetailedText("\n".join(info["connections"] + info["notes"] + info["warnings"]))
        dialog.setInformativeText("板图参数与当前工况\n" + probe.text)
        dialog.exec()
        dialog.deleteLater()

    def export(self):
        if self.pending_edit:
            self.message("正在更新焊盘波形，请在更新完成后导出")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, "导出板图与测点波形", "Simulform-probes.png", "PNG (*.png)"
        )
        if not dest:
            return
        try:
            path = output_file(dest, ".png", sources=(self.project.board.source, self.project.path))
            write_png(path, self.split.grab())
            self.message(f"已保存 {path}")
        except (OSError, ValueError) as exc:
            self.message(str(exc))
