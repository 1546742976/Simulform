"""Keyboard-accessible experiment finder shared by the board and the scope."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy, QWidget

from ..signals.lab import EXAMPLES, MODELS
from ..signals.route import TARGETS
from .palette import colors
from .search import ranked
from .style import btn, divider, glyph, icon, label, layout, pane, row
from .workspace import ElidedLabel

CIRCUITS = {
    "基础电路": {
        "step": "调节电阻和电容，测量阶跃输入后，电容电压上升到终值 63.2% 所需的时间。",
        "discharge": "让输入从 3.3 V 回到零，比较电容放电时的电流方向和衰减速度。",
        "lowpass": "看 RC 低通滤波器的幅频与相频响应，用游标查找下降 3 dB 的截止频率。",
        "divider": "用两个串联电阻分压，检查直流工作点的节点电压和支路电流。",
    },
    "信号源": {
        "dc": "设定直流电压，测量电阻负载中的电流。",
        "sine": "调整正弦波频率、幅度和偏置，对照电压与电流的有效值。",
        "square": "设置方波频率、占空比和边沿时间，比较高低电平持续时间。",
        "triangle": "改变三角波的斜率，观察电阻两端的电压。",
        "pulse": "调节单脉冲的延时、宽度与上升时间，用游标查看边沿。",
        "pwl": "输入时间和电压采样值，或导入 CSV，生成分段线性波形。",
    },
    "模拟与开关": {
        "rlc": "给串联 RLC 电路施加阶跃，改变电阻后对比过冲、振铃和电感电流。",
        "diode": "改变正弦输入幅度，观察二极管限幅和导通电流。",
        "opamp": "模拟传感器信号经过低通和同相放大器，检查反馈电阻对增益的影响。",
        "mos": "用 PWM 驱动 MOS 管，调节门极电阻，观察栅极充放电和漏极电流。",
    },
}

SYMBOLS = {
    "全部实验": ("list", "teal"),
    "工程实验": ("board", "teal"),
    "基础电路": ("power", "orange"),
    "信号源": ("scope", "teal"),
    "模拟与开关": ("chip", "blue"),
    "电机与采样": ("chart", "violet"),
    "常用通信": ("wire", "teal"),
    "固件联调": ("terminal", "blue"),
    "高速信号": ("eye", "violet"),
    "射频": ("probe", "orange"),
}


# Alternate spellings shared by the experiment picker and the home search.
ALIASES = {
    "step": ("充电", "阶跃", "RC charge", "chong dian"),
    "discharge": ("放电", "RC discharge", "fang dian"),
    "lowpass": ("低通滤波器", "RC 低通", "low pass", "bode", "波特图", "di tong"),
    "divider": ("分压器", "voltage divider", "fen ya"),
    "dc": ("直流信号", "zhi liu"),
    "sine": ("正弦波", "sin", "zheng xian"),
    "square": ("矩形波", "fang bo"),
    "triangle": ("san jiao bo",),
    "pulse": ("脉冲", "mai chong"),
    "pwl": ("任意波形", "分段线性", "csv", "采样点"),
    "rlc": ("谐振", "ringing", "zhen ling"),
    "diode": ("限幅", "er ji guan"),
    "opamp": ("运算放大器", "放大器", "yun fang"),
    "mos": ("mosfet", "场效应管"),
    "pwm": ("半桥", "电机", "脉宽调制", "dian ji"),
    "threephase": ("spwm", "三相电机", "电机控制", "san xiang"),
    "adc": ("模数转换", "模数采样", "cai yang"),
    "uart": ("串口", "异步串行", "usart", "serial", "chuan kou"),
    "spi": ("串行外设接口", "spi总线", "mosi", "sck", "cpol", "cpha"),
    "i2c": ("iic", "i²c", "开漏", "上拉", "sda", "scl", "shang la"),
    "rs485": ("485", "rs 485"),
    "can": ("canbus", "can 总线"),
    "stm32f407": ("stm32", "f407", "stm32f4"),
    "fe310": ("sifive", "hifive"),
    "esp32c3": ("esp32 c3",),
    "esp32": ("xtensa",),
    "pair": ("双芯片", "联调", "联合仿真", "双向反馈", "shuang xin pian"),
    "tdr": ("时域反射", "反射", "fan she"),
    "xtalk": ("串扰", "串音", "crosstalk", "chuan rao"),
    "skew": ("差分", "时延差", "differential", "cha fen"),
    "eye": ("眼图", "高速眼图", "nrz", "eye diagram", "yan tu"),
    "usb": ("usb hs", "usb2"),
    "ethernet": ("以太网", "千兆", "1000base-x", "yi tai wang"),
    "ddr": ("ddr4", "内存"),
    "pcie": ("pci express",),
    "touchstone": ("s 参数", "s11", "s21", "s1p", "s2p", "smith", "史密斯图", "散射参数"),
    "rfline": ("射频走线", "传输线", "双端口"),
    "rfmatch": ("阻抗匹配", "匹配网络", "pi pei"),
    "dipole": ("天线", "antenna", "偶极子", "tian xian"),
    "array": ("天线阵列", "阵列天线", "相控阵", "zhen lie"),
    "patch": ("贴片天线", "微带天线", "tie pian"),
}


@dataclass
class Entry:
    key: str | int
    group: str
    title: str
    summary: str
    fields: str
    tags: str

    @property
    def aliases(self):
        if isinstance(self.key, int):
            return (self.group, self.tags)
        return (self.key, self.group, *ALIASES.get(self.key, ()))

    @property
    def detail(self):
        return f"{self.fields} {self.tags} {self.summary}"


def catalog(saved):
    if isinstance(saved, list):
        for i, item in enumerate(saved):
            try:
                name = item["config"]["name"]
                kind = item["type"]
            except (KeyError, TypeError):
                continue
            if not isinstance(kind, str) or not isinstance(name, str):
                continue
            title = MODELS[kind].name if kind in MODELS else "电路网表"
            count = len(item["routes"]) if isinstance(item.get("routes"), dict) else 0
            yield Entry(
                i,
                "工程实验",
                name[:100],
                f"载入当前工程保存的第 {i + 1} 组实验，使用已保存的参数和测点。",
                title + (f"   ·   {count} 条走线" if count else ""),
                kind,
            )
    from ..signals.examples import example

    for group, rows in CIRCUITS.items():
        for key, about in rows.items():
            e = example(key)
            yield Entry(key, group, EXAMPLES[key], about, "   ·   ".join(e.probes), "ngspice 网表")
    for key, model in MODELS.items():
        fields = "   ·   ".join(model.groups)
        tags = " ".join(f.label for f in model.fields.values())
        if key == "ethernet":
            tags += " 以太网 千兆 光纤"
        if key in ("usb", "ddr", "pcie", "ethernet", "hdmi", "eye"):
            tags += " 抖动 信号完整性"
        if key in ("touchstone", "rfmatch", "rfline"):
            tags += " 史密斯图 smith S 参数 回波损耗 阻抗"
        if key in ("dipole", "array", "patch"):
            tags += " 天线 方向图 增益 场强"
        if key in TARGETS:
            tags += " PCB 走线 回流"
        yield Entry(key, model.group, model.name, model.about, fields, tags)


class Preview(QWidget):
    """Downsampled charts of the shipped recipes only, never user designs."""

    palette_hex = ("#43ddc9", "#ffbc57", "#94b8ff")

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(86)
        self.setMaximumHeight(132)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.curve = None
        try:
            self.data = json.loads(Path(__file__).with_name("previews.json").read_text("utf8"))
        except (ValueError, OSError):
            self.data = {}

    def select(self, key):
        self.curve = self.data.get(key)
        self.setVisible(bool(self.curve))
        if self.curve:
            self.setToolTip("默认参数的计算结果   ·   " + " / ".join(self.curve["names"]))
            self.setAccessibleName(self.toolTip())
            self.update()

    def paintEvent(self, event):
        if not self.curve:
            return
        c = self.curve
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#101e2c"))
        p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        p.setBrush(Qt.NoBrush)
        w, h = self.width(), self.height()
        f = p.font()
        f.setPixelSize(11)
        p.setFont(f)
        p.setPen(QColor("#b6cad9"))
        p.drawText(10, 17, "样例预览")
        p.drawText(7, 0, w - 17, 26, Qt.AlignRight | Qt.AlignVCenter, c["span"])
        a = 12
        b = 26
        rw = w - 24
        rh = h - 54
        p.setPen(QPen(QColor("#293e50"), 0.8))
        for i in range(5):
            p.drawLine(QPointF(a, b + rh * i / 4), QPointF(a + rw, b + rh * i / 4))
        for i in range(9):
            p.drawLine(QPointF(a + rw * i / 8, b), QPointF(a + rw * i / 8, b + rh))
        x = 10
        for name, trace, col in zip(c["names"], c["points"], self.palette_hex, strict=False):
            path = QPainterPath()
            for j, (t, val) in enumerate(trace):
                (path.lineTo if j else path.moveTo)(a + rw * t / 800, b + rh * val / 200)
            p.setPen(QPen(QColor(col), 1.6))
            p.drawPath(path)
            p.drawText(x, h - 9, name)
            x += p.fontMetrics().horizontalAdvance(name) + 8
        p.setPen(QColor("#d1e1ef"))
        txt = c["peak"] if c["peak"] == c["low"] else c["low"] + " ~ " + c["peak"]
        if w - x > p.fontMetrics().horizontalAdvance(txt) + 12:
            p.drawText(7, h - 26, w - 17, 24, Qt.AlignRight | Qt.AlignVCenter, txt)
        p.end()


class Library(QDialog):
    def __init__(self, parent, project):
        super().__init__(parent)
        self.setWindowTitle("查找实验   ·   Simulform")
        self.setWindowIcon(icon("logo"))
        self.source = list(catalog(project.analysis.get("experiments")))
        self.key = None
        g = parent.screen().availableGeometry()
        compact = g.height() < 480
        self.setMinimumSize(695, 390 if compact else 410)
        self.resize(min(875, g.width() - 48), min(505, g.height() - 70))
        self.icons = {k: icon(code, colors()[color]) for k, (code, color) in SYMBOLS.items()}
        root = layout(self, spacing=0)
        header = pane("bar")
        h = layout(header, row=True, margin=(14, 8, 14, 8) if compact else (18, 14, 18, 14), spacing=12)
        h.addWidget(glyph("scope", "teal", 25))
        h.addWidget(label("查找实验", "title"))
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setMaxLength(100)
        self.query.addAction(icon("search", colors()["muted"]), QLineEdit.LeadingPosition)
        self.query.setAccessibleName("搜索所有实验")
        self.query.setPlaceholderText("搜名称、协议或参数，如振铃、I2C、STM32")
        self.query.installEventFilter(self)
        h.addWidget(self.query, 1)
        self.count = label("", "badge")
        h.addWidget(self.count)
        root.addWidget(header)
        root.addWidget(divider())
        body = pane()
        l = layout(body, row=True, margin=(8, 0, 0, 0), spacing=8)
        root.addWidget(body, 1)
        self.groups = QListWidget()
        self.groups.setAccessibleName("实验分类")
        self.groups.setSpacing(2)
        self.groups.setFixedWidth(135)
        self.groups.setIconSize(QSize(17, 17))
        for g in dict.fromkeys(["全部实验", *(e.group for e in self.source)]):
            item = QListWidgetItem(self.icons.get(g, self.icons["全部实验"]), g)
            item.setSizeHint(QSize(114, 32))
            self.groups.addItem(item)
        self.groups.setCurrentRow(0)
        self.groups.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        l.addWidget(self.groups)
        l.addWidget(divider(True))
        self.items = QListWidget()
        self.items.setAccessibleName("匹配的实验")
        self.items.setIconSize(QSize(18, 18))
        self.items.setSpacing(2)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.ElideRight)
        l.addWidget(self.items, 5)
        l.addWidget(divider(True))
        side = pane()
        l.addWidget(side, 5)
        side.setMinimumWidth(232)
        v = layout(side, margin=(10, 13, 18, 8), spacing=10)
        self.category = label("", "tag")
        row(v, self.category, None)
        self.name = ElidedLabel("title")
        v.addWidget(self.name)
        self.summary = label("", "", True)
        self.summary.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        v.addWidget(self.summary)
        self.chart = Preview()
        v.addWidget(self.chart, 1)
        self.line = divider()
        v.addWidget(self.line)
        self.detail = label("", "sub", True)
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        v.addWidget(self.detail)
        self.board_link = label("可从 PCB 提取走线", "tag")
        row(v, self.board_link, None)
        v.addStretch(0)
        root.addWidget(divider())
        footer = pane("strip")
        f = layout(footer, margin=(14, 7, 14, 7) if compact else (18, 11, 18, 11))
        self.go = btn("打开并运行", "play", self.choose, "primary")
        row(
            f,
            label("↑ ↓  选择      Enter  运行      Esc  返回", "sub"),
            None,
            btn("取消", fn=self.reject, style="flat"),
            self.go,
        )
        root.addWidget(footer)
        self.query.textChanged.connect(self.search)
        self.groups.currentRowChanged.connect(self.refresh)
        self.items.currentRowChanged.connect(self.preview)
        self.items.itemActivated.connect(self.choose)
        self.query.returnPressed.connect(self.choose)
        self.refresh()
        self.query.setFocus()

    def eventFilter(self, obj, event):
        if (
            obj is self.query
            and event.type() == QEvent.KeyPress
            and event.key() in (Qt.Key_Up, Qt.Key_Down)
        ):
            move = 1 if event.key() == Qt.Key_Down else -1
            if self.items.count():
                self.items.setCurrentRow((self.items.currentRow() + move) % self.items.count())
            return True
        return super().eventFilter(obj, event)

    def search(self):
        self.groups.blockSignals(True)
        self.groups.setCurrentRow(0)
        self.groups.blockSignals(False)
        self.refresh()

    def refresh(self):
        group = self.groups.currentItem().text() if self.groups.currentRow() > 0 else None
        entries = (e for e in self.source if not group or group == e.group)
        self.matches = ranked(self.query.text(), entries)
        self.count.setText(f"{len(self.matches)} 项")
        self.items.clear()
        for e in self.matches:
            item = QListWidgetItem(self.icons.get(e.group, self.icons["全部实验"]), e.title)
            item.setToolTip(e.title)
            self.items.addItem(item)
        self.items.setCurrentRow(0 if self.matches else -1)
        self.preview(self.items.currentRow())

    def preview(self, n):
        e = self.matches[n] if n >= 0 and n < len(self.matches) else None
        self.go.setEnabled(bool(e))
        self.category.setText(e.group if e else "没有匹配项")
        self.name.setText(e.title if e else "换个关键词试试")
        self.name.setToolTip(self.name.text())
        self.summary.setText(e.summary if e else "清空搜索框可恢复全部实验。")
        self.detail.setText(e.fields if e else "")
        self.board_link.setVisible(bool(e and e.key in TARGETS))
        self.chart.select(e.key if e else None)
        self.line.setVisible(not self.chart.curve)

    def choose(self):
        n = self.items.currentRow()
        if 0 <= n < len(self.matches):
            self.key = self.matches[n].key
            self.accept()


def pick(parent, project):
    dlg = Library(parent, project)
    key = dlg.key if dlg.exec() else None
    dlg.deleteLater()
    return key
