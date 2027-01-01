"""Context-aware voltage, drop, current and steady board-temperature readouts."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QGridLayout, QPushButton, QSizePolicy

from ..results import display_value, summary_row
from .style import btn, divider, label, layout, row, state


class Readings(QFrame):
    requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("well")
        self.setFixedHeight(130)
        grid = QGridLayout(self)
        grid.setContentsMargins(6, 5, 6, 5)
        grid.setSpacing(3)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        grid.addWidget(divider(True), 0, 1, 3, 1)
        grid.addWidget(divider(), 1, 0, 1, 3)
        self.items = {}
        self.compact_items = []
        self.fields = {}
        self.compact = False
        for i, (key, title, unit, target) in enumerate(
            [
                ("min_v", "最低电压", "V", "volts"),
                ("drop_mv", "回路压降", "mV", "drop"),
                ("amps", "电源电流", "A", "density"),
                ("peak_c", "最高板温", "°C", "temp"),
            ]
        ):
            b = QPushButton()
            b.setObjectName("metric")
            b.setCheckable(True)
            self.fields[target] = b
            b.setCursor(Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.setFixedHeight(54)
            b.setAutoDefault(False)
            body = layout(b, margin=(7, 4, 6, 3), spacing=1)
            body.addWidget(label(title, "sub"))
            number = label("—", "readout")
            number.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            unit_label = label(unit, "sub")
            row(body, number, unit_label, None, spacing=4)
            for child in b.findChildren(QFrame):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            b.clicked.connect(lambda checked=False, k=target: self.requested.emit(k))
            grid.addWidget(b, (i // 2) * 2, (i % 2) * 2)
            self.items[key] = (b, number, title, unit)
            self.compact_items.append((b, body, number))
        self.set_run(None)

    def adapt(self, compact):
        if compact == self.compact:
            return
        self.compact = compact
        self.setFixedHeight(100 if compact else 130)
        for b, body, n in self.compact_items:
            b.setFixedHeight(40 if compact else 54)
            body.setContentsMargins(7, 0 if compact else 4, 5, 0 if compact else 3)
            body.setSpacing(0 if compact else 1)
            n.setObjectName("shortValue" if compact else "readout")
            n.style().unpolish(n)
            n.style().polish(n)
            n.updateGeometry()

    def set_field(self, kind):
        for target, button in self.fields.items():
            button.setChecked(button.isEnabled() and target == kind)

    def set_run(self, run):
        values = summary_row(run) if run else {}
        for k, (b, n, title, unit) in self.items.items():
            x = values.get(k)
            if x is None:
                s = "—"
                info = "请先计算当前工况" if not run else "请开启稳态温升后重新计算"
            else:
                s = display_value(x, {"min_v": 4, "amps": 3, "drop_mv": 3, "peak_c": 2}[k])
                if len(s) > 7:
                    s = f"{x:.2e}".replace("e-0", "e-") if abs(x) < 0.01 else f"{x:.4g}"
                info = f"{title}  {x:.8g} {unit}"
                if k in ("drop_mv", "min_v"):
                    info += "  ·  " + values["worst_load"]
                info += (
                    "\n单击查看"
                    + {"amps": "电流密度", "min_v": "电位", "drop_mv": "压降", "peak_c": "温度"}[k]
                    + "分布"
                )
            n.setText(s)
            b.setAccessibleName(title + " " + s + " " + unit)
            b.setToolTip(info)
            b.setEnabled(x is not None)


class CaseStrip(QFrame):
    """Keep the active scenario and the four principal readings within one click."""

    def __init__(self, editor):
        super().__init__()
        self.setObjectName("pane")
        self.setAccessibleName("当前工况与读数")
        self.editor = editor
        self.setFixedHeight(54)
        self.line = line = layout(self, row=True, margin=(12, 4, 12, 4), spacing=9)
        self.caption = label("工况", "heading")
        line.addWidget(self.caption)
        self.cases = QComboBox()
        self.cases.setAccessibleName("切换当前工况")
        self.cases.setModel(editor.cases.model())
        self.cases.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.cases.activated.connect(editor.cases.setCurrentIndex)
        line.addWidget(self.cases)
        self.items = {}
        for key, (source, _, title, unit) in editor.readings.items.items():
            line.addWidget(divider(True))
            button = btn(style="metric", fn=source.click)
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
            column = layout(button, margin=(8, 0, 8, 0), spacing=0)
            caption = label(title, "sub")
            number = label("—", "shortValue")
            number.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
            column.addWidget(caption)
            row(column, number, label(unit, "sub"), None, spacing=4)
            for child in button.findChildren(QFrame):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.items[key] = button, number, column
            line.addWidget(button, 1)
        self.status = label("", "state")
        self.status.setFixedHeight(22)
        line.addWidget(self.status)
        self.run = btn("运行当前", "play", style="secondary", tip="运行当前工况  F5")
        line.addWidget(self.run)

    def resizeEvent(self, event):
        width = event.size().width()
        wide = width >= 1110
        self.caption.setVisible(width >= 900)
        self.status.setVisible(width >= 920)
        self.cases.setFixedWidth(min(180, width // 6))
        self.line.setSpacing(10 if wide else 4)
        self.line.setContentsMargins(14 if wide else 8, 4, 14 if wide else 8, 4)
        self.run.setText("运行当前" if width >= 920 else "运行")
        for button, number, body in self.items.values():
            body.setDirection(body.Direction.LeftToRight if wide else body.Direction.TopToBottom)
            body.setSpacing(8 if wide else 0)
            body.setContentsMargins(8 if wide else 3, 0, 8 if wide else 3, 0)
        super().resizeEvent(event)

    def sync(self):
        self.cases.setCurrentIndex(self.editor.cases.currentIndex())
        self.cases.setToolTip(self.cases.currentText())
        self.status.setText(self.editor.status.text())
        state(self.status, "status", self.editor.status.property("status"))
        for key, (button, number, _) in self.items.items():
            source, value, *_ = self.editor.readings.items[key]
            number.setText(value.text())
            button.setToolTip(source.toolTip())
            button.setAccessibleName(source.accessibleName())
            button.setEnabled(source.isEnabled())
            button.setChecked(source.isChecked())
