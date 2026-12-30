"""Discover local solvers and run the same short benchmark checks as the CLI."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QPlainTextEdit, QProgressBar, QScrollArea

from .. import __version__
from ..engines import COMPONENTS, check
from ..firmware.packages import install
from .style import btn, divider, glyph, icon, label, layout, pane, row, state
from .workspace import ElidedLabel


class Task(QThread):
    update = Signal(str, str, str, str)

    def __init__(self, parent, keys=(), archive=None):
        super().__init__(parent)
        self.keys = keys
        self.archive = archive
        self.message = ""
        self.failed = False
        self.cancelled = False

    def run(self):
        if self.archive:
            try:
                self.message = f"已安装到 {install(self.archive)}"
            except Exception as exc:  # noqa: BLE001 - report unpacking failures to the user
                self.failed = True
                self.message = str(exc)
            return
        for key in self.keys:
            if self.cancelled:
                break
            self.update.emit(key, "busy", "计算中", "正在运行独立样例")
            try:
                message = check(key, self.isInterruptionRequested)
                if not self.cancelled:
                    self.update.emit(key, "ok", "通过", message)
            except Exception as exc:  # noqa: BLE001 - show the solver diagnostic and continue
                if self.cancelled:
                    break
                self.failed = True
                self.update.emit(key, "error", "未通过", str(exc))


class EngineDialog(QDialog):
    completed = Signal(bool)

    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle(f"仿真组件　·　Simulform {__version__}")
        self.setWindowIcon(icon("logo"))
        area = self.screen().availableGeometry()
        compact = area.height() < 653
        self.resize(min(825, area.width() - 40), min(613, area.height() - 40))
        self.setMinimumWidth(635)
        self.worker = None
        self.pending_close = False
        self.rows = {}
        self.locations = {}
        self.statuses = {}
        root = layout(self, spacing=0)
        head = pane("bar")
        top = layout(head, margin=(17, 12, 17, 10), spacing=5)
        self.rescan = btn("刷新", "reset", self.scan, "flat", "重新查找已安装的组件")
        self.core = btn(
            "基础自检", "play", self.check_core, "primary", "依次运行前四项基准，不启动外部固件或场求解器"
        )
        row(
            top,
            glyph("tune", "teal", 21),
            label("仿真组件", "title"),
            label(f"Simulform {__version__}", "sub"),
            None,
            self.rescan,
            self.core,
        )
        root.addWidget(head)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(3)
        self.progress.setTextVisible(False)
        self.progress.hide()
        root.addWidget(self.progress)
        center = pane()
        body = layout(center, margin=(18, 9, 18, 12), spacing=4)
        if compact:
            # Only the list scrolls. Keep the selected component's log and the
            # installation/close actions visible throughout an inspection.
            rows = QScrollArea()
            rows.setAccessibleName("仿真组件清单")
            rows.setWidgetResizable(True)
            rows.setWidget(center)
            root.addWidget(rows, 1)
            records = pane()
            root.addWidget(records)
            notes = layout(records, margin=(18, 4, 18, 6), spacing=4)
        else:
            root.addWidget(center, 1)
            notes = body
        for key, item in COMPONENTS.items():
            if key in ("board", "renode"):
                if key == "renode":
                    body.addWidget(divider())
                row(
                    body,
                    label("可选扩展" if item.optional else "基础功能", "heading"),
                    label(
                        "    单独自检，按需安装" if item.optional else "    使用内置样例，不改动当前工程",
                        "sub",
                    ),
                    None,
                )
            line = layout(row=True, spacing=10)
            name = label(item.title, "heading")
            name.setFixedWidth(108)
            line.addWidget(name)
            line.addWidget(label(item.purpose, "sub"), 1)
            stamp = label("", "state")
            stamp.setAlignment(Qt.AlignCenter)
            stamp.setMinimumWidth(61)
            stamp.setFixedHeight(25)
            line.addWidget(stamp, 0, Qt.AlignVCenter)
            detail = btn(
                "详情", "info", lambda k=key: self.detail(k), "flat", item.title + " 位置与测试结果"
            )
            run = btn(
                "自检", "play", lambda k=key: self.start([k]), "secondary", f"单独运行 {item.title} 测试"
            )
            line.addWidget(detail)
            line.addWidget(run)
            self.rows[key] = (stamp, detail, run)
            body.addLayout(line)
        self.log = QPlainTextEdit()
        self.log.setAccessibleName("组件位置与检查记录")
        self.log.setReadOnly(True)
        self.log.setStyleSheet("QPlainTextEdit{min-height:68px}")
        self.log.setMaximumHeight(76 if compact else 132)
        notes.addWidget(self.log, 1)
        self.hint = ElidedLabel()
        notes.addWidget(self.hint)
        bottom = pane("bar")
        root.addWidget(bottom)
        self.importer = btn(
            "安装离线包…", "open", self.choose, "flat", "校验并解压指定版本的 Renode 或 PICSimLab 官方包"
        )
        copy = btn("复制记录", "copy", self.copy, "flat")
        self.exit = btn("关闭", fn=self.reject)
        row(layout(bottom, margin=(12, 8, 15, 10)), self.importer, copy, None, self.exit)
        self.scan()
        self.core.setFocus()

    def show_message(self, message):
        self.hint.setText(message.replace("\n", "  "))
        self.hint.setToolTip(message)

    def scan(self):
        if self.worker:
            return
        for key, item in COMPONENTS.items():
            found, detail = item.location()
            self.locations[key] = (found, detail)
            self.rows[key][2].setEnabled(found)
            self.set_result(
                key,
                "" if found or item.optional else "error",
                ("内置" if not item.finder else "已找到")
                if found
                else ("未配置" if item.optional else "缺失"),
                "",
            )
        self.log.setPlainText(
            "「已找到」仅确认组件位置。点击「自检」运行基准，查看数值和错误详情。\n离线安装支持 Renode 1.17.1 与 PICSimLab 0.9.3。openEMS 需独立 Python 环境。"
        )
        self.show_message("查看便携目录下的 docs/firmware.md 和 docs/antenna.md 获取安装说明。")

    def set_result(self, key, style, title, message):
        if self.worker and self.worker.cancelled:
            return  # Ignore queued updates that arrive after the user pressed Stop.
        stamp = self.rows[key][0]
        stamp.setText(title)
        stamp.setToolTip(message or self.locations[key][1])
        state(stamp, "status", style)
        self.statuses[key] = (style, title, message)
        if message:
            self.detail(key)

    def record(self, key):
        _, title, message = self.statuses[key]
        item = COMPONENTS[key]
        return f"{item.title}　·　{title}\n" + (message + "\n" if message else "") + self.locations[key][1]

    def detail(self, key):
        self.log.setPlainText(self.record(key))
        self.show_message(COMPONENTS[key].purpose)

    def copy(self):
        text = f"Simulform {__version__}\n\n" + "\n\n".join(self.record(k) for k in COMPONENTS)
        if self.worker is None and self.log.toPlainText() and self.log.toPlainText() not in text:
            text += "\n\n" + self.log.toPlainText()
        QApplication.clipboard().setText(text)
        self.show_message("已复制本地检查记录，包含组件路径。")

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择官方 Renode 或 PICSimLab 发行包",
            "",
            "离线安装包 (*.zip *.tar.gz *.deb);;所有文件 (*)",
        )
        if path:
            self.start(archive=path)

    def check_core(self):
        self.start([k for k, v in COMPONENTS.items() if not v.optional])

    def start(self, keys=(), archive=None):
        if self.worker:
            return
        self.worker = Task(self, keys, archive)
        self.worker.update.connect(self.set_result)
        self.worker.finished.connect(self.finished_task)
        self.busy(True)
        if archive:
            self.log.setPlainText("正在校验并解包\n" + str(archive))
            self.show_message("安装期间请保持程序开启。")
        else:
            self.log.clear()
            for key in keys:
                self.set_result(key, "", "等待中", "")
            self.show_message("正在准备自检…")
        self.worker.start()

    def busy(self, working):
        for key, (_, _, run) in self.rows.items():
            run.setEnabled(not working and self.locations[key][0])
        for button in (self.rescan, self.core, self.importer):
            button.setEnabled(not working)
        self.progress.setVisible(working)
        self.exit.setText("取消自检" if working else "关闭")
        self.exit.setEnabled(not working or not self.worker.archive)

    def finished_task(self):
        worker = self.worker
        self.worker = None
        worker.deleteLater()
        self.busy(False)
        ok = not worker.failed and not worker.cancelled
        if worker.archive:
            if ok:
                self.scan()
            self.log.setPlainText(worker.message)
            self.show_message(
                "安装完成。可单击对应组件的「自检」。" if ok else "安装失败。原有组件保持不变。"
            )
        else:
            keys = worker.keys
            if worker.cancelled:
                for key in keys:
                    if self.statuses[key][0] in ("", "busy"):
                        self.set_result(key, "", "已取消", "")
                self.show_message("已取消自检。可重新运行。")
            else:
                count = sum(self.statuses[k][0] == "ok" for k in keys)
                self.show_message(f"本次自检通过 {count} / {len(keys)} 项。点击「详情」可查看组件位置。")
            self.log.setPlainText(
                "\n".join(
                    f"{COMPONENTS[k].title}　·　{self.statuses[k][1]}　{self.statuses[k][2]}" for k in keys
                )
            )
        self.completed.emit(ok)
        if self.pending_close:
            super().reject()

    def reject(self):
        if self.worker:
            if not self.worker.archive:
                # QThread clears the interruption flag before finished_task runs.
                self.worker.cancelled = True
                self.worker.requestInterruption()
                self.exit.setEnabled(False)
                self.show_message("正在停止自检…")
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker:
            self.pending_close = True
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
