"""Offline, modeless help for the PCB workspace and the signal lab."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QGridLayout, QLabel, QScrollArea, QTabWidget

from .. import __version__
from .style import btn, divider, glyph, label, layout, pane, row


class SignatureLogo(QLabel):
    def __init__(self, window):
        super().__init__(window)
        self.window_owner = window
        self.clicks = 0
        self.timeout = QTimer(self, singleShot=True, interval=1500)
        self.timeout.timeout.connect(self.reset_clicks)

    def reset_clicks(self):
        self.clicks = 0

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.clicks += 1
        self.timeout.start()
        if self.clicks == 7:
            self.reset_clicks()
            self.window_owner.help("about")
            self.window_owner.guide.reveal_signature()

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)


class Guide(QDialog):
    lookup = Signal(str)

    def __init__(self, parent, *, page="start"):
        super().__init__(parent)
        self.setWindowTitle("帮助中心 · Simulform")
        area = self.screen().availableGeometry()
        self.resize(min(670, area.width() - 40), min(615, area.height() - 40))
        root = layout(self, spacing=0)
        header = pane("bar")
        root.addWidget(header)
        search = btn("功能速查   Ctrl+P", "search", self.search, "secondary")
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self.search)
        row(
            layout(header, margin=(18, 10, 18, 10)),
            glyph("logo", size=28),
            label("帮助中心", "title"),
            None,
            search,
        )
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("帮助主题")
        root.addWidget(self.tabs, 1)
        self.pages = {}
        for key, name, fill in (
            ("start", "快速上手", self.start),
            ("keys", "快捷键", self.keys),
            ("about", "关于", self.about),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setAccessibleName(name)
            surface = pane()
            body = layout(surface, margin=(20, 16, 20, 16), spacing=11)
            fill(body)
            body.addStretch()
            scroll.setWidget(surface)
            self.tabs.addTab(scroll, name)
            self.pages[key] = scroll
        row(
            root,
            (
                label("模糊搜索可试「导检」或「i2c」。用 ↑ ↓ 选择，按回车打开，按 Esc 退出。", "sub", True),
                1,
            ),
            btn("关闭", fn=self.close),
        ).setContentsMargins(18, 10, 18, 10)
        self.show_page(page)

    def show_page(self, page):
        scroll = self.pages.get(page, self.pages["start"])
        self.tabs.setCurrentWidget(scroll)
        scroll.verticalScrollBar().setValue(0)
        self.tabs.tabBar().setFocus()

    def search(self):
        self.lookup.emit("")

    def keyword(self, word):
        button = btn(word, "search", lambda: self.lookup.emit(word), tip="在功能速查中搜索「" + word + "」")
        button.setMinimumWidth(104)
        return button

    def start(self, body):
        for code, title, text, term in [
            (
                "board",
                "先跑一次演示板",
                (
                    "打开双路供电演示板。算完后，在底部工况框选「满载」。"
                    "此时电流为 2\u00a0A，回路压降约为 44.87\u00a0mV。"
                ),
                "演示板",
            ),
            (
                "open",
                "换成自己的板",
                (
                    "把立创 EDA 或 Altium Designer 板图拖到主页，检查层数、网络和铺铜。"
                    "核对电源电压，在「端子连接」确认正端和回流端，再填负载电流。"
                ),
                "导入检查",
            ),
            (
                "power",
                "查看压降、电流密度和温升",
                (
                    "要看温升，先勾选「稳态温升」。按 F5 计算当前工况，"
                    "点击读数切换分布图，再点焊盘、走线或过孔。在波形区点「参数」看局部读数。"
                ),
                "压降",
            ),
            (
                "scope",
                "点板图对比波形",
                (
                    "在演示板点 J2.1 和 J3.1，选「差值」查看两点压差。点编号隐藏曲线，"
                    "双击位置返回测点。Ctrl+4 收起或展开波形，最多同时保留 8 个测点。"
                ),
                "联动波形",
            ),
            (
                "tune",
                "在焊盘上加信号源和负载",
                (
                    "右键焊盘添加信号源，在同一网络的另一个焊盘加负载。"
                    "修改频率、幅值或占空比后，测点一起更新。选「自定义」可拖动圆点，"
                    "双击加点，右键删除中间点。按 Ctrl+S 保存工程。"
                ),
                "焊盘激励示例",
            ),
            (
                "scope",
                "对比同网多源和板上回流",
                (
                    "Shift 单击焊盘添加源，Ctrl 单击添加负载。在右侧顶部切换端口，"
                    "各自设置参数和回流焊盘。点回流焊盘旁的波形图标可测负端。"
                    "用「U/I」同时看电压和电流，用「差值」比较两点。"
                ),
                "多源回流示例",
            ),
            (
                "export",
                "对比两组工况并导出",
                (
                    "复制工况，修改负载电流，按 F6 运行全部。选「工程 → 导出 → 报告和数据」，"
                    "打开 report.html 查看交互板图。"
                ),
                "报告",
            ),
            (
                "scope",
                "试做一个信号实验",
                (
                    "打开「RC 充电」，左键和右键分别读 A、B 两点的值。"
                    "按 Ctrl+1，把 C1 从 1u 改成 2u，按 F5 重算后比较上升速度。"
                ),
                "RC 充电",
            ),
            (
                "expand",
                "留出更多空间看板图",
                (
                    "按 F11 收起面板，再按一次返回。用「视图」切换布局。"
                    "按 Ctrl+P 搜功能或输入 U1、J2.1，直接查看元件或焊盘。"
                ),
                "恢复默认布局",
            ),
        ]:
            if body.count():
                body.addWidget(divider())
            line = layout(row=True, spacing=12)
            body.addLayout(line)
            line.addWidget(glyph(code, "teal", 20), 0, Qt.AlignTop)
            description = layout(spacing=3)
            line.addLayout(description, 1)
            description.addWidget(label(title, "heading", True))
            description.addWidget(label(text, wrap=True))
            line.addWidget(self.keyword(term))

    def keys(self, body):
        def section(title, bindings):
            body.addWidget(label(title, "heading"))
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(7)
            for i, (key, action) in enumerate(bindings):
                r, side = divmod(i, 2)
                grid.addWidget(label(key, "badge"), r, 2 * side, Qt.AlignRight)
                grid.addWidget(label(action, wrap=True), r, 2 * side + 1)
            grid.setColumnStretch(1, 1)
            grid.setColumnStretch(3, 1)
            body.addLayout(grid)

        section(
            "主页",
            [
                ("F1", "帮助中心"),
                ("Ctrl+P", "功能速查"),
                ("Ctrl+F", "查找网络、元件或引脚"),
                ("Ctrl+K", "查找实验"),
                ("Ctrl+O", "打开文件"),
                ("Ctrl+S", "保存工程"),
                ("Ctrl+L", "打开信号与电路"),
                ("Ctrl+Shift+L", "切换深浅主题"),
                ("F5", "运行当前工况"),
                ("F6", "运行全部或停止计算"),
                ("Esc", "关闭读数、取消计算或取点"),
                ("F11", "切换专注板图"),
                ("Ctrl+1", "显示或收起图层与网络"),
                ("Ctrl+2", "显示或收起结果"),
                ("Ctrl+3", "显示或收起工况"),
                ("Ctrl+4", "显示或收起联动波形"),
                ("Shift + 单击", "在焊盘上添加或编辑信号源"),
                ("Ctrl + 单击", "在焊盘上添加或编辑负载"),
                ("T", "切换端子电压标注"),
                ("F", "显示整板"),
                ("B", "翻面"),
            ],
        )
        body.addWidget(divider())
        section(
            "信号与电路窗口",
            [
                ("Ctrl+K", "查找实验"),
                ("Ctrl+O", "导入实验或网表"),
                ("Ctrl+S", "将实验加入工程"),
                ("Ctrl+Shift+S", "保存实验设置为 JSON"),
                ("F5", "运行或取消分析"),
                ("Ctrl+Shift+R", "对比多组参数"),
                ("Ctrl+P", "搜索功能和参数"),
                ("Ctrl+1", "显示或收起参数"),
                ("Ctrl+4", "将时域波形带回板图"),
                ("F11", "切换专注波形"),
                ("Esc", "先关闭读数，再退出窗口"),
            ],
        )

    def reveal_signature(self):
        self.signature.setText("")
        self.pen.start()

    def write_letter(self):
        length = len(self.signature.text()) + 1
        self.signature.setText("ThomasYx"[:length])
        if length >= len("ThomasYx"):
            self.pen.stop()

    def about(self, body):
        row(body, glyph("logo", size=34), label("Simulform", "brand"), label(__version__, "tag"), None)
        self.signature = label("ThomasYx", "brand")
        self.signature.setStyleSheet("font: italic 24px 'Segoe Script', 'URW Chancery L', cursive;")
        self.pen = QTimer(self, interval=95)
        self.pen.timeout.connect(self.write_letter)
        row(body, label("设计与开发", "sub"), self.signature, None)
        body.addWidget(label("在本机计算 PCB 供电与温升，分析信号、电路和固件。", wrap=True))
        body.addWidget(divider())
        body.addWidget(label("检查仿真组件", "heading"))
        body.addWidget(
            label(
                "进入「仿真组件与自检」，点「基础自检」验证内置样例。"
                "使用 Renode、PICSimLab 或 openEMS 时，可在同一窗口分别自检。",
                wrap=True,
            )
        )
        row(body, self.keyword("自检"), None)
        body.addWidget(divider())
        body.addWidget(label("离线文档", "heading"))
        body.addWidget(
            label(
                "便携版的 docs 文件夹内有入门手册 quickstart.md、信号实验指南 signals.md "
                "和固件联调指南 firmware.md。",
                wrap=True,
            )
        )
        body.addWidget(divider())
        body.addWidget(label("许可与署名", "heading"))
        body.addWidget(label("© 2026 1546742976   ·   MIT + No Capture (MITNC-1.1)", wrap=True))
        body.addWidget(label("许可全文见 LICENSE，第三方组件的许可与来源见 THIRD_PARTY.md。", "sub", True))
