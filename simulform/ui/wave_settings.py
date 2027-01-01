"""Test assumptions for the board waveform viewer."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLineEdit

from ..board import DesignError
from ..signals.pointwaves import Settings
from ..signals.si_step import TDR
from ..signals.waves import NUMBER, quantity
from .labinputs import bind, combo, field_layout, heading, scroll_pane
from .style import btn, divider, label, layout, row

_SCALE = {"µF": ("F", 6), "ns": ("s", 9), "ps": ("s", 12), "V": ("V", 0), "Ω": ("Ω", 0)}


def _display(value, unit):
    """Move the decimal point in the shortest round-trip representation."""
    if value is None:
        return ""
    sign, digits, exponent = Decimal(str(value)).as_tuple()
    shifted = Decimal((sign, digits, exponent + _SCALE[unit][1]))
    if shifted.adjusted() < -6:
        return str(shifted).lower()
    text = format(shifted, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


class _Entry(QLineEdit):
    def __init__(self, title, unit, low, high):
        super().__init__()
        self.title = title
        self.unit = unit
        self.low, self.high = low, high
        self.setAlignment(Qt.AlignRight)
        self.setMaxLength(80)
        self.hint = f"{_display(low, unit)} 至 {_display(high, unit)} {unit}"
        self.textChanged.connect(lambda text: self.setToolTip(f"{text}\n{self.hint}".strip()))
        self.setToolTip(self.hint)

    def value(self):
        text = self.text().strip()
        match = NUMBER.fullmatch(text)
        if match and not match[2]:
            text += self.unit
        value = quantity(text, _SCALE[self.unit][0])
        if not self.low <= value <= self.high:
            raise DesignError(f"请输入 {self.hint}")
        return value


class SettingsDialog(QDialog):
    def __init__(self, parent, settings: Settings):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("波形测试设置")
        screen = self.screen().availableGeometry()
        self.resize(min(438, screen.width() - 36), min(514, screen.height() - 50))
        root = layout(self, spacing=0)
        self.scroll, body = scroll_pane()
        root.addWidget(self.scroll, 1)
        body.addWidget(label("这些参数是波形测试假设，不会改动 PCB 工况或已保存的实验。", "sub", True))
        heading(body, "power", "供电阶跃")
        power = field_layout(body)
        self.fields = {}

        def entry(form, key, title, unit, low, high):
            editor = _Entry(title, unit, low, high)
            editor.setObjectName(key)
            bind(form, f"{title}  {unit}", editor, editor.hint)
            self.fields[key] = editor
            editor.textChanged.connect(self._clear_error)
            return editor

        self.capacitance = entry(power, "capacitance_f", "每路去耦电容", "µF", 0, 100)
        self.rise = entry(power, "rise_s", "上升时间", "ns", 1e-15, 1e6)
        self.rise.setPlaceholderText("自动")
        self.rise.setClearButtonEnabled(True)
        body.addWidget(
            label("各负载从 0 A 同时升至工况电流。去耦填 0 可关闭，时间留空自动估算。", "sub", True)
        )
        body.addWidget(divider())
        heading(body, "wire", "线路阶跃 · TDR")
        self.line = field_layout(body)
        specs = TDR.fields

        def line_entry(key, title, unit, param):
            spec = specs[param]
            return entry(self.line, key, title, unit, spec.lo, spec.hi)

        self.voltage = line_entry("voltage", "阶跃幅度", "V", "voltage")
        self.edge = line_entry("edge_s", "全幅上升时间", "ps", "edge")
        self.driver = line_entry("driver_ohm", "驱动内阻", "Ω", "rs")
        self.load = combo({"open": "开路", "resistor": "自定义电阻"})
        bind(self.line, "接收端负载", self.load)
        self.receiver = line_entry("receiver_ohm", "负载电阻", "Ω", "rl")
        self.load.currentIndexChanged.connect(self._termination)
        body.addWidget(label("TDR 用单次阶跃观察反射。可用的上升时间取决于走线延时。", "sub", True))
        body.addStretch(1)
        root.addWidget(divider())
        footer = layout(margin=(15, 10, 15, 12))
        root.addLayout(footer)
        self.error = label("", "error", True)
        footer.addWidget(self.error)
        self.apply = btn("应用", fn=self.accept, style="primary")
        self.apply.setDefault(True)
        self.reset = btn("恢复默认", fn=lambda: self._load(Settings()), style="flat")
        row(footer, self.reset, None, btn("取消", fn=self.reject), self.apply)
        self._load(settings)

    def _clear_error(self):
        self.error.hide()

    def _termination(self):
        self.line.setRowVisible(self.receiver, self.load.currentData() == "resistor")
        self._clear_error()

    def _load(self, settings):
        for key, editor in self.fields.items():
            value = getattr(settings, key)
            if key == "receiver_ohm" and value is None:
                value = TDR.fields["rl"].default
            editor.setText(_display(value, editor.unit))
        self.load.setCurrentIndex(0 if settings.receiver_ohm is None else 1)
        self._termination()

    def accept(self):
        values = {}
        for key, editor in self.fields.items():
            if (editor is self.receiver and self.load.currentData() == "open") or (
                editor is self.rise and not editor.text().strip()
            ):
                values[key] = None
                continue
            try:
                values[key] = editor.value()
            except DesignError as exc:
                self.error.setText(f"{editor.title} · {exc}")
                self.error.show()
                editor.setFocus()
                editor.selectAll()
                self.scroll.ensureWidgetVisible(editor)
                return
        self.settings = replace(self.settings, **values)
        super().accept()
