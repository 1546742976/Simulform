"""Explicit scope trace settings for a voltage or current channel."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QFileDialog, QLineEdit

from ..board import DesignError
from ..signals.compare import read_trace
from .labinputs import bind, combo, field_layout, numeric, text_number
from .style import btn, glyph, label, layout, row


class TraceDialog(QDialog):
    def __init__(self, parent, capture, previous):
        super().__init__(parent)
        self.setWindowTitle("参考波形对照")
        self.setMinimumWidth(465)
        self.resize(min(550, parent.width() - 40), 510)
        self.reference = previous
        self.channel = combo({k: k + "   /   " + u for k, u in capture.units.items() if u in ("V", "A")})
        self.capture = capture
        prev = previous or {}
        self.gain = text_number("换算系数", prev.get("gain", 1.0))
        self.probe = QLineEdit(str(prev.get("probe", "")))
        self.probe.setPlaceholderText("如 10× 电压探头，示波器已换算")
        self.probe.setMaxLength(200)
        self.edge = combo({"none": "按原始时间", "rise": "首次上穿门限", "fall": "首次下穿门限"})
        self.edge.setCurrentIndex(max(0, self.edge.findData(prev.get("edge", "none"))))
        self.trigger = text_number("触发门限", prev.get("threshold", 1.65))
        self.trigger.setEnabled(self.edge.currentData() != "none")
        self.edge.currentIndexChanged.connect(
            lambda: self.trigger.setEnabled(self.edge.currentData() != "none")
        )
        l = layout(self, margin=18, spacing=12)
        row(l, glyph("scope", "teal", 22), label("对齐示波器导出的波形", "title"), None)
        l.addWidget(
            label(
                "请导入两列 CSV。第一行写 time_us,mV 或 time_s,A 等单位。允许负时间，时间要严格递增。",
                "sub",
                True,
            )
        )
        self.file = label("尚未选择文件", "sub", True)
        row(l, btn("选择 CSV", "open", self.browse), (self.file, 1))
        grid = field_layout(l)
        bind(grid, "仿真通道", self.channel)
        bind(grid, "探头设置", self.probe)
        bind(grid, "换算系数", self.gain, "乘在导入值上。已按探头倍率换算的数据填 1")
        bind(grid, "对齐方式", self.edge)
        bind(grid, "门限  V 或 A", self.trigger)
        self.error = label("", "error", True)
        self.error.hide()
        l.addWidget(self.error)
        l.addStretch()
        self.remove = btn("移除对照", "trash", self.clear)
        self.remove.setEnabled(bool(previous))
        row(
            l,
            self.remove,
            None,
            btn("取消", fn=self.reject),
            btn("应用对照", "check", self.apply, "primary"),
        )
        if previous:
            self.channel.setCurrentIndex(max(0, self.channel.findData(prev["channel"])))
            self.describe()

    def clear(self):
        self.reference = None
        self.accept()

    def describe(self):
        r = self.reference
        self.file.setText(f"{r['name']}    ·    {len(r['samples']):,} 点    ·    {r['unit']}")

    def browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "参考波形", "", "CSV (*.csv);;所有文件 (*)")
        if not p:
            return
        try:
            self.reference = read_trace(p)
            self.describe()
            if self.capture.units.get(self.channel.currentData()) != self.reference["unit"]:
                for i in range(self.channel.count()):
                    if self.capture.units[self.channel.itemData(i)] == self.reference["unit"]:
                        self.channel.setCurrentIndex(i)
                        break
            self.error.hide()
        except (OSError, ValueError) as e:
            self.error.setText(str(e))
            self.error.show()

    def apply(self):
        try:
            if not self.reference:
                raise DesignError("请先选择参考文件")
            key = self.channel.currentData()
            if self.capture.units.get(key) != self.reference["unit"]:
                raise DesignError("请选择与参考波形单位相同的通道")
            if not self.probe.text().strip():
                raise DesignError("请记录探头类型和倍率。软件对照请注明来源。")
            self.reference = dict(
                self.reference,
                channel=key,
                probe=self.probe.text().strip(),
                gain=numeric(self.gain, "换算系数"),
                edge=self.edge.currentData(),
                threshold=numeric(self.trigger, "触发门限", self.reference["unit"])
                if self.trigger.isEnabled()
                else 0.0,
            )
            self.accept()
        except ValueError as e:
            self.error.setText(str(e))
            self.error.show()
