"""Choose two related traces together and preview their actual centre lines."""

from __future__ import annotations

import math
import re
from collections import defaultdict

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QDialog, QGridLayout, QLineEdit, QSizePolicy, QWidget

from ..board import DesignError
from ..project import is_return
from ..signals.report import PALETTE
from ..signals.route import route_options
from .labinputs import combo, numeric
from .palette import colors
from .style import btn, dialog_form, divider, glyph, label, layout, row


def suggestions(options, example):
    """Rank literal P/N and +/- siblings. The editor always exposes both names."""
    if example and {"SDA", "SCL"} <= set(options):
        return "SDA", "SCL", "演示板借用 SDA 和 SCL 的实际几何。两者属于独立网络。"
    nets = {k.upper(): k for k in options if not is_return(k)}
    matches = []
    for text, net in nets.items():
        for p, n in (("+", "-"), ("_P", "_N"), ("DP", "DM"), ("P", "N")):
            match = re.search(re.escape(p) + r"(\d*)$", text)
            if not match:
                continue
            other = nets.get(text[: match.start()] + n + match[1])
            if other and other != net:
                score = (int(len(options[net]) == 2 == len(options[other])), len(p))
                matches.append((score, net, other))
    if matches:
        _, first, second = max(matches)
        return first, second, "按互补网络名推荐，请核对方向及实际用途。"
    return "", "", "未识别正负网络。请分别指定两条走线。"


class PathPreview(QWidget):
    picked = Signal(str, str, bool)

    def __init__(self, board, options):
        super().__init__()
        self.lines = defaultdict(list)
        for t in board.traces:
            if t.net in options:
                self.lines[t.net].append(t)
        self.options = options
        self.refs = {}
        self.hits = []
        self.setMinimumSize(190, 116)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("两条 PCB 走线预览")
        self.setToolTip("显示选中网络的全部走线。单击焊盘更改起点，右键更改终点。圆圈是起点，方框是终点。")
        self.setCursor(Qt.CrossCursor)

    def set_pins(self, data):
        self.refs = data
        self.update()

    def mousePressEvent(self, event):
        if not self.hits:
            return
        at = event.position()
        distance, role, ident = min(
            (math.hypot(pt.x() - at.x(), pt.y() - at.y()), role, ident) for pt, role, ident in self.hits
        )
        if distance < 13:
            self.picked.emit(role, ident, event.button() == Qt.RightButton)

    def paintEvent(self, e):
        p = QPainter(self)
        try:
            self._draw(p)
        finally:
            p.end()

    def _draw(self, p):
        self.hits = []
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#101e2c"))
        p.drawRoundedRect(self.rect(), 7, 7)
        w, h = self.width(), self.height()
        p.setPen(QColor("#b1c6d6"))
        font = p.font()
        font.setPixelSize(11)
        p.setFont(font)
        pts = [pos for net, _, _ in self.refs.values() for trace in self.lines[net] for pos in trace.points]
        if not pts:
            p.drawText(self.rect(), Qt.AlignCenter, "选择两条网络后显示走线")
            return
        xs, ys = zip(*pts, strict=True)
        mx, my = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        scale = min((w - 110) / max(0.001, max(xs) - min(xs)), (h - 62) / max(0.001, max(ys) - min(ys)))

        def at(pos):
            return QPointF(w / 2 + (pos[0] - mx) * scale, h / 2 - 9 - (pos[1] - my) * scale)

        for value in range(14, w, 22):
            for line in range(14, h - 17, 22):
                p.setPen(QColor("#284254"))
                p.drawPoint(value, line)
        tags = []
        for i, (role, (net, start, end)) in enumerate(self.refs.items()):
            col = QColor(PALETTE[i])
            for trace in self.lines[net]:
                p.setPen(
                    QPen(
                        col, max(1.8, min(9, trace.width * scale)), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin
                    )
                )
                p.drawPolyline(QPolygonF([at(xy) for xy in trace.points]))
            for pad in self.options.get(net, []):
                pt = at(pad.pos)
                self.hits.append((pt, role, pad.ident))
                p.setPen(QPen(col, 1.7))
                p.setBrush(QColor("#101e2c"))
                if pad.ident == end:
                    p.drawRect(QRectF(pt.x() - 4.5, pt.y() - 4.5, 9, 9))
                else:
                    r = 5.2 if pad.ident == start else 3.0
                    p.drawEllipse(pt, r, r)
                if pad.ident in (start, end):
                    tags.append((pt, pad.name, col))
        used = []
        for pt, name, col in tags:
            text = p.fontMetrics().elidedText(name, Qt.ElideRight, 42)
            length = p.fontMetrics().horizontalAdvance(text)
            across = [pos.x() for pos, _, _ in tags if abs(pos.y() - pt.y()) < 18]
            left = pt.x() <= (min(across) + max(across)) / 2 if len(across) > 1 else pt.x() < w / 2
            x = pt.x() - length - 10 if left else pt.x() + 10
            for offset in (0, 16, -16, 32, -32):
                box = QRectF(x - 2, pt.y() - 8 + offset, length + 4, 16)
                if box.top() < 0 or box.bottom() > h - 19 or any(box.intersects(r) for r in used):
                    continue
                used.append(box)
                p.fillRect(box, QColor("#101e2c"))
                p.setPen(col)
                p.drawText(box, Qt.AlignCenter, text)
                break
        p.setPen(QColor("#d1deea"))
        p.drawText(QRectF(8, h - 24, w - 16, 20), Qt.AlignCenter, "○ 起点     □ 终点    ·    各层投影")


class PairRoutes(QDialog):
    def __init__(self, parent, targets):
        super().__init__(parent)
        self.board = b = parent.project.board
        self.setWindowTitle("选择双线通道")
        self.setMinimumSize(632, min(419, self.screen().availableGeometry().height() - 40))
        self.options = options = route_options(b)
        self.result_routes = {}
        demo = b.source is None and b.key == "demo"
        positive, negative, note = suggestions(options, demo)
        self.rows = {}
        root, actions = dialog_form(self, min(850, parent.width() - 35), 525, margin=(16, 14, 16, 12))
        row(
            root,
            glyph("wire", "teal", 20),
            label("从 PCB 提取两条走线", "title"),
            None,
            label("当前工况  ·  " + parent.project.case.name[:26], "badge"),
        )
        root.addWidget(label(note, "sub", True))
        body = layout(row=True, spacing=14)
        root.addLayout(body, 1)
        left = layout(spacing=4 if root is not actions else 7)
        body.addLayout(left, 3)
        self.preview = PathPreview(b, options)
        body.addWidget(self.preview, 2)
        nets = {k: f"{k}   ·   {len(pads)} 焊盘" for k, pads in options.items()}
        refs = sorted((n for n in b.nets if n), key=lambda k: (k.upper() != "GND", not is_return(k), k))
        for i, key in enumerate(("P", "N")):
            if i:
                left.addWidget(divider())
            heading = label(targets[key], "heading")
            heading.setStyleSheet("color:" + colors()["teal" if i == 0 else "orange"])
            net = combo(nets)
            net.setPlaceholderText("选择网络")
            a, z = combo({}), combo({})
            flip = btn("", "flip", lambda role=key: self.flip(role), "tool", "交换起点和终点")
            for obj, what in [(net, "网络"), (a, "起点"), (z, "终点")]:
                obj.setAccessibleName(targets[key] + what)
            row(left, heading, (net, 1))
            row(left, label("起点", "sub"), (a, 1), flip, label("终点", "sub"), (z, 1))
            self.rows[key] = (net, a, z)
            net.currentIndexChanged.connect(lambda _, role=key: self.fill(role))
            a.currentIndexChanged.connect(self.update_preview)
            z.currentIndexChanged.connect(self.update_preview)
        left.addWidget(divider())
        self.ref = combo({name: name for name in refs})
        self.field = combo({"quick": "外层公式估算", "field": "二维截面求解"})
        self.er = QLineEdit()
        self.er.setPlaceholderText("按层叠或 4.2")
        self.er.setMaximumWidth(133)
        options_grid = QGridLayout()
        if root is not actions:
            options_grid.setVerticalSpacing(4)
        left.addLayout(options_grid)
        for i, (name, widget) in enumerate(
            [("回流参考", self.ref), ("截面模型", self.field), ("相对介电常数", self.er)]
        ):
            options_grid.addWidget(label(name), i, 0)
            options_grid.addWidget(widget, i, 1)
            widget.setAccessibleName(name)
        left.addStretch()
        self.preview.picked.connect(self.pick)
        self.note = label("", "sub", True)
        actions.addWidget(self.note)
        row(
            actions,
            btn("移除两条走线", "trash", self.remove, "flat"),
            None,
            btn("取消", fn=self.reject),
            btn("应用并运行", "play", self.choose, "primary"),
        )
        old = parent.routes
        for k, default in (("P", positive), ("N", negative)):
            net, a, z = self.rows[k]
            previous = old.get(k, {})
            if previous:
                default = b.pad(previous["source"]).net
            net.setCurrentIndex(net.findData(default))
            self.fill(k)
            if previous:
                a.setCurrentIndex(a.findData(previous["source"]))
                z.setCurrentIndex(z.findData(previous["destination"]))
                self.er.setText("" if previous.get("er") is None else str(previous["er"]))
                self.field.setCurrentIndex(1 if previous.get("field") else 0)
                self.ref.setCurrentIndex(self.ref.findData(previous.get("reference", "GND")))
        self.update_preview()

    def pick(self, role, ident, finish):
        _, a, b = self.rows[role]
        w = b if finish else a
        other = a if finish else b
        if ident == other.currentData():
            self.flip(role)
        else:
            w.setCurrentIndex(w.findData(ident))

    def flip(self, role):
        _, a, b = self.rows[role]
        x, y = a.currentIndex(), b.currentIndex()
        a.setCurrentIndex(y)
        b.setCurrentIndex(x)

    def fill(self, role):
        net, a, b = self.rows[role]
        pads = self.options.get(net.currentData(), [])
        for i, obj in enumerate([a, b]):
            obj.blockSignals(True)
            obj.clear()
            for pad in pads:
                obj.addItem(pad.name, pad.ident)
            obj.setCurrentIndex(len(pads) - 1 if i else 0)
            obj.blockSignals(False)
        self.update_preview()

    def update_preview(self):
        self.preview.set_pins(
            {k: (n.currentData(), a.currentData(), z.currentData()) for k, (n, a, z) in self.rows.items()}
        )
        self.note.setStyleSheet("")
        self.note.setText("预览显示整个网络。左键点焊盘选起点，右键选终点。仿真会沿实际连接提取路径。")

    def remove(self):
        self.result_routes = {}
        self.accept()

    def choose(self):
        try:
            specs = {}
            ref = self.ref.currentData()
            er = numeric(self.er, "相对介电常数") if self.er.text().strip() else None
            if self.rows["P"][0].currentData() == self.rows["N"][0].currentData():
                raise DesignError("请选择两条不同的网络。")
            for k, (net, start, end) in self.rows.items():
                if (
                    not net.currentData()
                    or not start.currentData()
                    or not end.currentData()
                    or start.currentData() == end.currentData()
                ):
                    raise DesignError("每条线都需要两个不同的焊盘。")
                if not ref or ref == net.currentData():
                    raise DesignError("请选择两根信号线以外的回流网络。")
                specs[k] = dict(
                    source=start.currentData(),
                    destination=end.currentData(),
                    reference=ref,
                    er=er,
                    field=self.field.currentData() == "field",
                    board_key=self.board.key,
                    fingerprint=self.board.fingerprint,
                )
            self.result_routes = specs
            self.accept()
        except ValueError as e:
            self.note.setStyleSheet("color:" + colors()["error"])
            self.note.setText(str(e))
