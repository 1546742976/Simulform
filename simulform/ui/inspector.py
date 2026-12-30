"""Context-aware voltage, drop, current and steady board-temperature readouts."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QPushButton, QSizePolicy

from ..results import summary_row
from .style import divider, glyph, label, layout, row


class Readings(QFrame):
    requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("well")
        self.setFixedHeight(130)
        grid = QGridLayout(self)
        grid.setContentsMargins(6, 5, 6, 5)
        grid.setSpacing(4)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        grid.addWidget(divider(True), 0, 1, 3, 1)
        grid.addWidget(divider(), 1, 0, 1, 3)
        self.items = {}
        self.compact_items = []
        self.compact = False
        for i, (key, title, unit, code, tint, target) in enumerate(
            [
                ("min_v", "最低电压", "V", "power", "teal", "volts"),
                ("drop_mv", "回路压降", "mV", "arrow", "blue", "drop"),
                ("amps", "电源电流", "A", "scope", "violet", "density"),
                ("peak_c", "最高板温", "°C", "heat", "orange", "temp"),
            ]
        ):
            b = QPushButton()
            b.setObjectName("metric")
            b.setCursor(Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.setFixedHeight(54)
            b.setAutoDefault(False)
            body = layout(b, margin=(7, 4, 6, 3), spacing=1)
            image = glyph(code, tint, 15)
            caption = label(title, "sub")
            row(body, image, caption, None, spacing=4)
            number = label("—", "readout")
            number.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            unit_label = label(unit, "sub")
            row(body, number, unit_label, None, spacing=4)
            for child in b.findChildren(QFrame):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            b.clicked.connect(lambda checked=False, k=target: self.requested.emit(k))
            grid.addWidget(b, (i // 2) * 2, (i % 2) * 2)
            self.items[key] = (b, number, title, unit)
            self.compact_items.append((b, body, number, caption, image))
        self.set_run(None)

    def adapt(self, compact):
        if compact == self.compact:
            return
        self.compact = compact
        self.setFixedHeight(100 if compact else 130)
        for b, body, n, title, g in self.compact_items:
            b.setFixedHeight(39 if compact else 54)
            body.setContentsMargins(7, 0 if compact else 4, 5, 0 if compact else 3)
            body.setSpacing(0 if compact else 1)
            n.setObjectName("shortValue" if compact else "readout")
            title.setObjectName("small" if compact else "sub")
            for w in (n, title):
                w.style().unpolish(w)
                w.style().polish(w)
                w.updateGeometry()

    def set_run(self, run):
        values = summary_row(run) if run else {}
        for k, (b, n, title, unit) in self.items.items():
            x = values.get(k)
            if x is None:
                s = "—"
                info = "请先计算当前工况" if not run else "请开启稳态温升后重新计算"
            else:
                s = format(x, {"min_v": ".4f", "amps": ".3f", "drop_mv": ".3f", "peak_c": ".2f"}[k])
                if len(s) > 7:
                    s = f"{x:.4g}"
                if s.startswith("-0.") and not float(s):
                    s = s[1:]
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
