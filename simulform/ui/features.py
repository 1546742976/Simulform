"""Home search catalogue. Commands use the same handlers and checks as the toolbar."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

NEEDS_RUN = "请先按 F5 运行当前工况。"
BUSY = "请等待当前计算或导入完成。"


@dataclass(frozen=True)
class Feature:
    title: str
    group: str
    action: Callable[[], object]
    icon: str
    summary: str
    aliases: tuple[str, ...]
    shortcut: str = ""
    blocked: str = ""
    detail: str = ""


def _show_dock(w, name, control):
    if w.docks[name].isHidden():
        w.toggle_dock(name)
    control.setFocus()
    if name == "editor" and w.editor.scroll.isAncestorOf(control):
        w.editor.scroll.ensureWidgetVisible(control)


def _show_wiring(w, terminal=None):
    _show_dock(w, "editor", w.editor.wiring_toggle)
    if not w.editor.wiring_toggle.isChecked():
        w.editor.wiring_toggle.click()
    if terminal is not None:
        terminal.setFocus()
        w.editor.scroll.ensureWidgetVisible(terminal)
        terminal.click()


def _menu(button, prefix=""):
    """Locate a menu item without executing it. Saves and removals require another choice."""
    from PySide6.QtCore import QPoint

    menu = button.menu()
    menu.popup(button.mapToGlobal(QPoint(0, button.height())))
    if prefix:
        _highlight(menu, prefix)


def _highlight(menu, prefix):
    for action in menu.actions():
        if action.text().startswith(prefix):
            menu.setActiveAction(action)
            return


def _open_more(w, button):
    _show_dock(w, "editor", button)
    _menu(button)


def _layer(w, index):
    _show_dock(w, "nav", w.nav.layers)
    w.change_layer(index)


def _point_at(w, aim):
    _show_wiring(w)
    aim.setFocus()
    w.editor.scroll.ensureWidgetVisible(aim)
    if not aim.isChecked():
        aim.click()


def _set_theme(w, dark):
    from PySide6.QtWidgets import QApplication

    if QApplication.instance().dark != dark:
        w.toggle_theme()


def features(w, samples, *, include_lab=True):
    """Rebuild on focus or state changes, never keeping an old project's experiment indices."""
    from .labfeatures import home_lab_features

    view = w.view
    result = w.result
    busy = BUSY if w.job or w.reader else ""
    no_results = "" if view.run or any(r.matches(w.project, i) for i, r in w.runs.items()) else NEEDS_RUN
    entries = []

    def add(title, group, action, icon, summary, aliases=(), shortcut="", *, blocked=busy):
        entries.append(
            Feature(
                title, group, action, icon, summary, (*aliases, group, shortcut), shortcut, blocked, summary
            )
        )

    # Keep common operations first. Destructive commands only locate their controls.
    add(
        "使用帮助",
        "Help",
        w.help,
        "help",
        "了解操作步骤、常用功能和验证方法。",
        ("帮助", "入门", "教程", "指南", "help", "guide", "bang zhu"),
        "F1",
        blocked="",
    )
    add(
        "打开板图、工程或实验",
        "工程",
        w.open_dialog,
        "open",
        "选择立创 EDA、Altium、工程、网表或实验设置文件。",
        (
            "打开",
            "打开设计、工程或实验",
            "导入",
            "立创",
            "嘉立创",
            "立创专业版",
            "easyeda",
            "jlc",
            "ad",
            "Altium Designer",
            "PCB",
            "PcbDoc",
            "PrjPcb",
            "epro",
            "epro2",
            "epcb",
            "epcb2",
            "eprj3",
            "epru",
            "zip",
            "sform",
            "json",
            "spice",
            "cir",
            "Touchstone 文件",
            "netlist",
            "open",
            "import",
            "da kai",
            "dao ru",
        ),
        "Ctrl+O",
    )
    add(
        "查找实验",
        "实验",
        w.find_lab,
        "list",
        "按分类浏览实验、波形预览和当前工程中保存的实验。",
        ("实验库", "模型库", "查找信号", "实验搜索", "library", "shi yan"),
        "Ctrl+K",
    )
    add(
        "搜索网络与焊盘",
        "板图",
        w.search,
        "search",
        "在左侧定位网络、元件、焊盘或引脚。",
        ("查找网络", "引脚", "位号", "net", "pad", "pin", "wang luo", "han pan"),
        "Ctrl+F",
        blocked="",
    )
    add(
        "运行当前工况",
        "仿真",
        w.current,
        "play",
        "计算当前选中的一个工况。",
        ("运行当前", "仿真", "开始", "求解", "计算", "run", "simulate", "yun xing", "fang zhen"),
        "F5",
    )
    add(
        "工况对比",
        "结果",
        partial(w.results_page, result.compare),
        "compare",
        "打开对比表，点选行切换工况。",
        ("对比", "比较", "多工况", "电源电流", "compare", "gong kuang dui bi"),
    )
    add(
        "导出报告和数据",
        "导出",
        w.export,
        "export",
        "将已有结果导出为交互报告、表格及场数据。",
        ("报告", "导出", "报表", "html", "csv", "npz", "export", "report", "bao gao", "dao chu"),
        blocked=busy or no_results,
    )
    add(
        "键盘快捷键",
        "Help",
        partial(w.help, "keys"),
        "list",
        "查看主页与实验室可用的键盘操作。",
        ("快捷键", "功能速查", "Ctrl+P", "模糊搜索", "热键", "按键", "shortcut", "hotkey", "kuai jie jian"),
        blocked="",
    )
    add(
        "关于 Simulform",
        "Help",
        partial(w.help, "about"),
        "info",
        "查看版本与软件说明。",
        ("关于", "版本", "协议", "license", "version", "about", "guan yu", "作者", "author", "ThomasYx"),
        blocked="",
    )
    add(
        "仿真组件与自检",
        "分析工具",
        w.components,
        "checkring",
        "查看求解器位置，运行基础或可选组件自检。",
        (
            "组件",
            "引擎",
            "自检",
            "基础自检",
            "刷新组件",
            "组件详情",
            "安装",
            "安装离线包",
            "复制记录",
            "ngspice",
            "renode",
            "picsimlab",
            "openems",
            "engine",
            "zi jian",
        ),
    )
    add(
        "信号与电路",
        "实验",
        w.signals,
        "scope",
        "打开信号实验室，修改参数、运行并查看波形。",
        ("信号", "电路", "示波器", "波形", "signal", "scope", "lab", "xin hao", "dian lu"),
        "Ctrl+L",
    )
    add(
        "测量对照与校准",
        "分析工具",
        w.measurements,
        "probe",
        "导入实测读数，对照计算结果或校准。",
        (
            "实测",
            "对照",
            "校准",
            "测量",
            "导入测量 CSV",
            "导出模板",
            "读数对照",
            "独立验证",
            "导出对照表",
            "measurement",
            "calibrate",
            "ce liang",
        ),
        blocked=busy or no_results,
    )
    add(
        "导入检查",
        "工程",
        w.diagnostics,
        "checkring",
        "核对板图来源、尺寸、层叠、网络和导入提示。",
        ("检查", "诊断", "解析", "diagnostics", "dao ru jian cha"),
    )
    add(
        "打开立创工程文件夹",
        "工程",
        w.open_folder,
        "open",
        "选择包含 .eprj3 的本地工程目录。",
        ("文件夹", "立创目录", "eprj3", "folder"),
    )
    add(
        "保存工程",
        "工程",
        w.save,
        "save",
        "保存工况和实验到当前 .sform 工程。",
        ("保存", "save", "bao cun"),
        "Ctrl+S",
    )
    add(
        "工程另存为",
        "工程",
        partial(w.save, True),
        "copy",
        "选择新的工程路径。",
        ("另存", "另存为", "save as"),
    )
    add(
        "导出当前板图 PNG",
        "导出",
        w.image,
        "board",
        "将当前视角和图层保存为图片。",
        ("截图", "图片", "图像", "png", "image"),
    )
    add("导出 KiPI 工程", "导出", w.ki_export, "export", "导出当前工况供 KiPI 复算。", ("KiPI", "KiCad"))

    _board(add, w)
    _wave_controls(add, w)
    _pad_controls(add, w)
    _settings(add, w)
    _experiments(add, w, samples)
    if include_lab:
        entries.extend(home_lab_features(w, busy))
    return entries


def _pad_controls(add, w):
    ports = w.ports
    group = "焊盘激励"
    blocked = BUSY if w.reader else ""
    add(
        "多源回流示例",
        "示例",
        partial(w.open_example, "SF-01-multiple-sources.sform"),
        "scope",
        "在同一网络对比两路独立激励、两个负载和真实 PCB 地平面的回流。",
        ("同网多源", "多信号源", "并联驱动", "多负载示例", "回流压降示例", "观察倒灌", "双源双载"),
        blocked=BUSY if w.reader or w.job else "",
    )
    add(
        "焊盘激励示例",
        "示例",
        partial(w.open_example, "SF-01-pad-signals.sform"),
        "scope",
        "打开带信号源、RC 负载和沿线测点的 SF-01，直接调节频率。",
        ("打开焊盘激励示例", "实时波形示例", "信号源演示", "信号源与负载示例"),
    )
    for role, name, icon, key, aliases in (
        ("source", "信号源", "power", "Shift", ("激励", "信号发生器", "signal generator", "xhy")),
        ("load", "负载", "wire", "Ctrl", ("终端负载", "接负载", "焊盘负载", "load")),
    ):
        add(
            "添加" + name,
            group,
            partial(ports.begin, role),
            icon,
            f"点击 PCB 焊盘放置{name}。按 Esc 退出放置。",
            (name, "放置" + name, "焊盘添加" + name, *aliases),
            key + " + 单击",
            blocked=blocked,
        )
        available = any(k == role for _, k, _ in ports.ports())
        add(
            "移除焊盘" + name,
            group,
            partial(ports.find_remove, role),
            "trash",
            "定位到移除按钮，点击后移除所选" + name + "。",
            ("删除" + name, "移除" + name),
            blocked=blocked or ("" if available else "请先在焊盘上添加" + name),
        )
    for role, key, title, aliases in (
        ("source", "kind", "信号源类型", ("电压源", "电流源", "编辑信号源")),
        ("source", "shape", "信号源波形", ("波形类型", "正弦波", "方波", "三角波", "锯齿波", "直流信号源")),
        ("source", "frequency_hz", "信号源频率", ("频率", "信号频率", "frequency", "pin lv")),
        ("source", "amplitude", "信号源幅值", ("幅度", "幅值", "峰值", "振幅", "amplitude")),
        ("source", "duty_pct", "信号源占空比", ("占空比", "PWM 占空比", "duty", "duty cycle")),
        ("source", "points", "自定义波形关键点", ("自定义波形", "任意波形", "分段波形", "PWL")),
        ("source", "offset", "信号源偏置", ("偏置", "偏移电压", "直流偏置", "offset")),
        ("source", "phase_deg", "信号源相位", ("相位", "相移", "phase")),
        ("source", "edge_s", "信号源边沿时间", ("波形上升时间", "下降时间", "回扫时间", "edge")),
        ("source", "resistance_ohm", "信号源内阻", ("输出阻抗", "并联内阻", "串联内阻")),
        ("source", "reference", "信号源回流网络", ("信号源参考地", "回流网络", "独立理想地")),
        (
            "source",
            "physical",
            "回流模式",
            ("PCB 实际回流", "板上回流", "真实回流路径", "理想地", "地线阻抗"),
        ),
        (
            "source",
            "return_pin",
            "选择回流焊盘",
            ("自动回流", "回流引脚", "负载负端", "信号源负端", "地脚", "接地焊盘"),
        ),
        ("source", "pick_return", "板上点选回流焊盘", ("手动回流", "板选回流", "指定回流焊盘")),
        ("source", "port", "切换同网信号源和负载", ("多源参数", "并联信号源", "切换端口", "同网负载")),
        ("load", "kind", "焊盘负载类型", ("调整负载", "RC 并联", "RL 串联", "编辑负载")),
        ("load", "resistance_ohm", "焊盘负载电阻", ("终端电阻", "电阻负载", "纯电阻")),
        ("load", "capacitance_f", "焊盘负载电容", ("容性负载", "电容负载")),
        ("load", "inductance_h", "焊盘负载电感", ("感性负载", "电感负载")),
        ("load", "current_a", "焊盘恒流负载", ("恒流吸收", "恒流值", "恒流负载电流")),
    ):
        add(
            title,
            group,
            partial(ports.edit_field, role, key),
            "tune",
            "定位相关参数。尚未放置时先点选焊盘，修改后自动更新波形。",
            aliases,
            blocked=blocked,
        )
    add(
        "测量回流焊盘",
        group,
        ports.measure_return,
        "scope",
        "将当前端口的回流焊盘加入波形对比，同时查看回流压降和电流。",
        ("回流测点", "测量回流电压", "回流电流波形", "查看地弹", "地电位", "负端波形"),
        blocked=blocked or ("" if any(c.sources for c in ports.groups.values()) else "请先添加信号源"),
    )
    for pad, role, item in ports.ports():
        name = "信号源" if role == "source" else "负载"
        add(
            f"{pad.name} · {name}",
            group,
            partial(ports.open_port, pad, role),
            "power" if role == "source" else "wire",
            f"{pad.net}   {item.summary()}",
            (f"{pad.net} {name}", f"编辑 {pad.name} {name}"),
            blocked=blocked,
        )


def _wave_controls(add, w):
    """Use the split panel's existing controls, even when they are folded."""
    panel = w.waves
    scope = panel.scope
    group = "联动波形"
    busy = BUSY if w.reader or w.job else ""
    if w.editor.picking:
        busy = "请先按 Esc 结束焊盘选取。"
    no_point = "" if panel.points else "请先展开同屏，在板图上点选焊盘、走线或过孔。"
    no_plot = "" if scope.capture else no_point or "请先显示一条有时域数据的曲线。"

    def show(action, *args):
        if panel.isHidden():
            panel.show_split(True)
        action(*args)

    def command(title, action, symbol, summary, words=(), *, blocked=""):
        add(title, group, partial(show, action), symbol, summary, words, blocked=busy or blocked)

    add(
        "切换板图与波形同屏",
        group,
        panel.toggle,
        "scope",
        "展开或收起联动波形，保留已选测点。",
        (
            "同屏",
            "板图同屏",
            "板图与波形同屏",
            "波形同屏",
            "同屏波形",
            "联动波形",
            "波形联动",
            "split",
            "tong ping",
        ),
        "Ctrl+4",
        blocked=busy,
    )
    command(
        "展开同屏波形",
        w.view.setFocus,
        "scope",
        "在板图上点击添加测点，最多比较 8 个位置。",
        ("展开同屏", "打开同屏", "开启同屏", "显示波形面板", "添加波形测点", "多点测量", "点选波形"),
    )
    add(
        "收起同屏波形",
        group,
        partial(panel.show_split, False),
        "board",
        "收起联动波形并保留测点。",
        ("关闭同屏", "关闭同屏波形", "关闭联动波形", "收起波形", "收起同屏", "隐藏波形面板"),
        blocked="",
    )
    for key, side, words in (
        ("horizontal", "左右", ("水平分屏", "横向同屏", "并排显示")),
        ("vertical", "上下", ("垂直分屏", "纵向同屏")),
        ("auto", "自动", ("自适应分屏", "恢复自动布局")),
    ):
        command(
            side + "分屏",
            partial(w.deck.arrange, key),
            "scope",
            "设置板图与波形的排列方式。空间不足时自动调整。",
            (*words, side + "同屏", "同屏" + side, side + "布局"),
        )

    def tracks(separate):
        if scope.separate != separate:
            panel.toggle_tracks()
        scope.setFocus()

    def select_source():
        panel.source.setFocus()
        panel.source.showPopup()

    for separate, title, words in (
        (True, "分轨", ("分轨显示", "分开显示", "分别显示")),
        (False, "叠加", ("叠加显示", "叠加波形", "重叠显示")),
    ):
        command(
            "同屏波形" + title,
            partial(tracks, separate),
            "layers",
            title + "显示各测点的波形，保留已选通道。",
            (title, title + "同屏", "同屏" + title, *words),
            blocked=no_plot if separate else "",
        )
    command(
        "同屏复位缩放与双游标",
        scope.fit,
        "fit",
        "恢复同屏波形的完整时间范围与双游标。",
        ("同屏复位", "复位同屏", "复位缩放与双游标", "波形复位", "同屏双游标"),
        blocked=no_plot,
    )
    command(
        "测点差值",
        panel.difference_menu,
        "compare",
        "比较同一次仿真的两个测点。U/I 同屏时可直接选电压差或电流差。",
        ("P2-P1", "两点压差", "波形相减", "两点电流差", "测点电压差", "电流差", "电压差", "ΔI", "ΔU"),
        blocked="" if len(panel.points) >= 2 else "请先在板图上选择至少两个波形测点。",
    )
    command(
        "同时显示电压和电流",
        panel.toggle_paired,
        "scope",
        "为每个有支路电流的测点同时显示电压和电流，再次执行恢复单通道。",
        ("U/I", "电压电流同屏", "同步电流波形", "双通道波形", "回流电流", "UI 双轨"),
        blocked="" if w.ports.groups else "请先在焊盘上添加信号源。",
    )
    command(
        "同屏阶跃参数",
        panel.configure,
        "tune",
        "调整供电与线路的阶跃测试设置。",
        ("阶跃参数", "波形测试设置", "阶跃设置", "测试参数", "波形设置", "同屏设置"),
    )
    for key, label, words in (
        ("capacitance_f", "供电阶跃 · 每路去耦电容", ("每路去耦电容", "供电去耦", "供电阶跃电容")),
        ("rise_s", "供电阶跃 · 上升时间", ("供电上升时间", "阶跃上升时间")),
        ("voltage", "线路测试 · 阶跃幅度", ("线路阶跃幅度", "测试幅度")),
        ("edge_s", "线路测试 · 全幅上升时间", ("全幅上升时间", "线路上升时间")),
        ("driver_ohm", "线路测试 · 驱动内阻", ("线路驱动内阻", "测试驱动内阻")),
        ("load", "线路测试 · 接收端负载", ("接收端负载", "线路开路", "线路终端")),
        ("receiver_ohm", "线路测试 · 负载电阻", ("线路负载电阻", "自定义负载电阻")),
    ):
        command(label, partial(panel.configure, key), "tune", "定位到同屏测试参数，点击应用后生效。", words)
    command(
        "线路与回流参考",
        panel.configure_route,
        "wire",
        "选择测试走线两端的焊盘和参考网络。",
        (
            "测试线路",
            "线路测试",
            "测试线路和回流",
            "测试走线",
            "线路与回流",
            "配置线路测试",
            "同屏回流",
            "测试路径",
        ),
    )
    command(
        "选择同屏波形来源",
        select_source,
        "list",
        "选择自动匹配、供电阶跃、线路测试或实验。",
        (
            "选择来源",
            "信号来源",
            "波形来源",
            "测点波形来源",
            "同屏来源",
            "来源选择",
            *(panel.source.itemText(i) for i in range(panel.source.count())),
        ),
    )
    command(
        "重新计算波形",
        panel.recompute,
        "play",
        "按当前来源重新计算全部波形测点。",
        ("同屏重新计算", "重算波形", "波形重算", "重算同屏"),
        blocked=no_point,
    )
    command(
        "导出同屏 PNG",
        panel.export,
        "export",
        "选择保存位置，导出板图和联动波形。",
        ("导出同屏", "同屏截图", "导出板图与测点波形", "导出联动波形"),
    )
    command(
        "测点通道",
        panel.channel_menu,
        "scope",
        "查看当前测点的可用通道和来源。",
        ("查看通道", "同屏通道", "选择测点通道", "查看测点通道"),
        blocked=no_point,
    )
    command(
        "测点参数与信号来源",
        panel.details,
        "info",
        "查看当前测点的板图参数与波形依据。",
        ("同屏参数", "测点参数", "查看参数与信号来源", "波形依据", "波形参数"),
        blocked=no_point,
    )

    def channel_option(number, label):
        if number in panel.points:
            panel.channel_menu(number)
            _highlight(panel.channel_popup, label)

    reading = panel.readings.get(panel.active)
    manual_reason = no_point
    if not manual_reason and (
        not reading or not reading.capture or panel.source.currentData() in ("auto", "power", "line")
    ):
        manual_reason = "请在同屏波形来源中选定一个时域实验，等待测点计算完成。"
    command(
        "手动对照其他通道",
        partial(channel_option, panel.active, "手动对照其他通道"),
        "compare",
        "打开当前测点的手动通道菜单。所选通道不代表此处有电气连接。",
        ("手动对照", "手动选择通道"),
        blocked=manual_reason,
    )
    command(
        "取消手动对照",
        partial(channel_option, panel.active, "取消手动对照"),
        "reset",
        "定位到取消手动对照菜单项，核对后确认。",
        ("移除对照通道",),
        blocked="" if panel.active in panel.manual else "当前测点未设置手动对照。",
    )

    command(
        "同屏波形工具",
        partial(_menu, panel.tools),
        "tune",
        "打开联动波形的工具菜单。",
        ("联动工具", "同屏工具"),
    )
    command(
        "清空波形测点",
        partial(_menu, panel.tools, "清空波形测点"),
        "trash",
        "定位到清空菜单项，请核对后手动确认。",
        ("清空", "清空同屏", "清空测点", "清空波形", "移除全部波形测点"),
        blocked=no_point,
    )

    def parameters(number):
        if number in panel.points:
            panel.activate(number)
            panel.details()

    def visible(number, want):
        if number in panel.points and want == (number in panel.hidden):
            panel.toggle_point(number)

    for number, spot in panel.points.items():
        pin = f"P{number}"
        command(
            f"定位 {pin} · {spot.name}",
            partial(panel.locate, number),
            "probe",
            spot.description,
            (pin, f"定位{pin}", f"测点{pin}", f"{pin}定位", f"{pin}板图", f"{pin} {spot.obj.net}"),
        )
        command(
            f"{pin} 测点通道",
            partial(panel.channel_menu, number),
            "scope",
            "打开该测点的通道菜单，可切换通道或手动移除测点。",
            (f"{pin}通道", f"查看{pin}通道", f"{pin}查看通道"),
        )
        command(
            f"{pin} 参数与来源",
            partial(parameters, number),
            "info",
            "查看该测点的板图参数、波形依据与来源。",
            (f"{pin}参数", f"查看{pin}参数", f"{pin}来源"),
        )
        command(
            f"移除测点 {pin}",
            partial(channel_option, number, "移除此测点"),
            "trash",
            "定位到移除此测点菜单项，请核对后手动确认。",
            (f"移除{pin}", f"删除{pin}", f"删除测点{pin}"),
        )
        for verb, want in (("显示", True), ("隐藏", False)):
            command(
                f"{verb} {pin} 曲线",
                partial(visible, number, want),
                "scope" if want else "eyeoff",
                verb + "测点曲线和对应的板图标记。",
                (f"{verb}{pin}", f"{pin}{verb}"),
            )


def _board(add, w):
    view = w.view
    fields = {
        "": ("board", ("原图", "显示板图", "pcb view", "ban tu")),
        "volts": ("power", ("节点电压", "电压分布", "voltage", "dian wei")),
        "drop": ("arrow", ("电压降", "回路压降", "压降图", "ir drop", "voltage drop", "vdrop", "ya jiang")),
        "density": (
            "wire",
            (
                "电流",
                "电流方向",
                "电流分布",
                "current density",
                "current",
                "dl",
                "dian liu",
                "dian liu mi du",
            ),
        ),
        "loss": ("power", ("功耗", "发热", "功率损耗", "铜损", "power loss", "sun hao")),
        "temp": ("heat", ("板温", "温度分布", "热图", "temperature", "wen du")),
        "rise": ("heat", ("温升图", "热分析", "temperature rise", "wen sheng")),
    }
    for key, (symbol, words) in fields.items():
        button = w.modes[key]
        blocked = ""
        if not button.isEnabled():
            blocked = NEEDS_RUN if not view.run else "请在工况设置中勾选「稳态温升」，再按 F5 运行。"
        add(
            button.text(),
            "板图显示",
            partial(w.mode, key),
            symbol,
            button.toolTip(),
            words,
            blocked=blocked,
        )
    add(
        "端子电压标注",
        "板图",
        w.bar.tags.trigger,
        "tag",
        "显示或隐藏板图上的端子电压。",
        ("标注", "电压标签", "labels"),
        "T",
        blocked="" if w.bar.tags.isEnabled() else NEEDS_RUN,
    )
    add(
        "适应窗口",
        "板图",
        view.fit,
        "fit",
        "缩放到整板大小。",
        ("整板", "复位", "重置缩放", "fit"),
        "F",
        blocked="",
    )
    add(
        "翻面",
        "板图",
        view.flip,
        "flip",
        "从板的另一面查看铜层。",
        ("翻转", "背面", "flip", "fan mian"),
        "B",
        blocked="",
    )
    add("放大", "板图", partial(view.zoom, 1.3), "plus", "放大板图。", ("zoom in",), blocked="")
    add("缩小", "板图", partial(view.zoom, 1 / 1.3), "minus", "缩小板图。", ("zoom out",), blocked="")
    add(
        "显示全部铜层",
        "板图",
        w.nav.all_layers,
        "layers",
        "显示所有铜层。",
        ("全显", "全部图层"),
        blocked="",
    )
    add("仅显示当前铜层", "板图", w.nav.one_layer, "layers", "隐藏其他铜层。", ("单层",), blocked="")
    for i, layer in enumerate(w.project.board.layers):
        add(
            f"定位铜层 L{i + 1} · {layer.name}",
            "板图",
            partial(_layer, w, i),
            "layers",
            "打开图层与网络，定位到该铜层。按空格切换可见性。",
            (f"L{i + 1}", f"第{i + 1}层", layer.name, "切换铜层", "图层可见性"),
            blocked="",
        )
    add(
        "重新显示板图读数",
        "板图",
        view.reopen_probe,
        "probe",
        "重新显示上次在板图上点选的读数。",
        ("板图点查", "浮动读数", "点选读数", "板图探针", "读数卡片"),
        blocked=(
            "请先按 Esc 结束焊盘选取。"
            if w.editor.picking
            else ""
            if view.has_probe
            else "请先在板图上单击可读数的位置。"
        ),
    )
    add(
        "关闭板图读数",
        "板图",
        view.clear_probe,
        "eyeoff",
        "关闭当前板图读数浮窗。",
        ("关闭浮卡", "隐藏读数", "关闭点查"),
        blocked="" if view.probe_visible else "板图上没有显示读数浮窗。",
    )
    add(
        "切换图层与网络面板",
        "视图",
        partial(w.toggle_dock, "nav"),
        "left",
        "显示或收起左侧导航栏。",
        ("图层与网络", "图层", "铜层", "左侧栏", "layers", "tu ceng"),
        "Ctrl+1",
        blocked="",
    )
    add(
        "切换结果面板",
        "视图",
        partial(w.toggle_dock, "result"),
        "bottom",
        "显示或收起下方结果表。",
        ("计算结果", "结果", "底栏", "results"),
        "Ctrl+2",
        blocked="",
    )
    add(
        "精简布局",
        "视图",
        partial(w.set_layout, True),
        "tune",
        "回到精简工作台，按需打开各面板。",
        ("紧凑布局", "简洁布局", "compact", "layout"),
        blocked="",
    )
    add(
        "完整布局",
        "视图",
        partial(w.set_layout, False),
        "tune",
        "展开工作台面板。窄屏可切换左右侧栏。",
        ("展开全部面板", "展开面板", "full layout"),
        blocked="",
    )
    add(
        "切换工况面板",
        "视图",
        partial(w.toggle_dock, "editor"),
        "right",
        "显示或收起右侧工况设置。",
        ("右侧栏", "sidebar"),
        "Ctrl+3",
        blocked="",
    )
    add(
        "专注板图",
        "视图",
        w.toggle_focus,
        "expand",
        "隐藏侧栏和结果，或恢复工作台。",
        ("专注模式", "全屏", "focus", "fullscreen"),
        "F11",
        blocked="",
    )
    add(
        "恢复默认布局",
        "视图",
        w.restore_layout,
        "reset",
        "退出专注模式，恢复默认的面板位置与大小。",
        ("重置布局", "恢复面板", "reset layout", "还原界面"),
        blocked="",
    )
    add(
        "切换深浅主题",
        "视图",
        w.toggle_theme,
        "dark",
        "在浅色和深色外观之间切换。",
        ("主题", "颜色", "theme", "zhu ti"),
        "Ctrl+Shift+L",
        blocked="",
    )
    for dark, title, words in (
        (True, "深色主题", ("深色", "暗色", "深色模式", "夜间模式", "dark")),
        (False, "浅色主题", ("浅色", "浅色模式", "日间模式", "light")),
    ):
        add(
            title,
            "视图",
            partial(_set_theme, w, dark),
            "dark" if dark else "light",
            "使用" + title + "。",
            words,
            blocked="",
        )


def _settings(add, w):
    from .dialogs import board_fields

    editor = w.editor
    result = w.result
    busy = BUSY if w.job or w.reader else ""
    add(
        "运行全部工况",
        "仿真",
        w.all_cases,
        "play",
        "按顺序计算工程内的全部工况。",
        ("运行全部", "全部运行", "批量计算", "run all", "batch"),
        "F6",
    )
    for widget, title, symbol, words in [
        (editor.cases, "工况设置", "tune", ("工况", "选择工况", "切换工况", "scenario", "gong kuang")),
        (
            editor.volt,
            "电源电压",
            "power",
            ("电压", "电源", "供电", "source", "volts", "dian ya", "dian yuan"),
        ),
        (editor.loads, "选择负载", "chip", ("支路", "负载", "load", "fu zai")),
        (editor.amps, "负载电流", "power", ("支路电流", "电流设置", "恒流", "amps", "fu zai dian liu")),
        (editor.method, "多脚分流", "wire", ("同组等电位", "按引脚均分", "分流")),
        (editor.precision, "仿真精度", "tune", ("精度", "快速估算", "精确仿真", "precision")),
        (editor.thermal, "稳态温升", "heat", ("热计算", "温升设置", "热仿真", "thermal")),
    ]:
        add(
            title,
            "工况设置",
            partial(_show_dock, w, "editor", widget),
            symbol,
            "定位到右侧的" + title + "。",
            words,
        )
    add(
        "端子连接",
        "工况设置",
        partial(_show_wiring, w),
        "pins",
        "展开电源与负载的正端、回流焊盘。",
        ("端子", "接线", "接线设置", "wiring"),
    )
    for (role, side), (button, aim) in editor.pin_widgets.items():
        title = button.accessibleName()
        add(
            title,
            "端子",
            partial(_show_wiring, w, button),
            "pins",
            "选择同一网络上的一个或多个焊盘。",
            (
                title[2:-2],
                "接地" if side == "negative" else "正极",
                "gnd" if side == "negative" else "vcc",
                "电源端子" if role == "source" else "负载端子",
            ),
        )
        add(
            aim.accessibleName(),
            "端子",
            partial(_point_at, w, aim),
            "pins",
            "展开端子连接，在板图上单击焊盘。按 Esc 取消取点。",
            ("板图取点", "点选焊盘", "准星", "从板图点选" + title[2:-2]),
        )
    add(
        "取消取点",
        "端子",
        editor.cancel_pick,
        "pins",
        "结束本次焊盘选取。",
        ("取消选点",),
        blocked=busy or ("" if editor.picking else "目前没有正在选取的焊盘。"),
    )
    for name, control, count in (
        ("工况", editor.case_more, editor.cases.count()),
        ("负载", editor.load_more, editor.loads.count()),
    ):
        add(
            f"删除当前{name}",
            "工况设置",
            partial(_open_more, w, control),
            "trash",
            f"仅打开{name}菜单。核对所选{name}后，再手动选择删除。",
            (f"删除{name}", f"移除{name}", f"更多{name}操作"),
            blocked=busy or (f"请至少保留一个{name}。" if count < 2 else ""),
        )
    add(
        "取消板图计算",
        "仿真",
        w.all_button.setFocus,
        "stop",
        "定位到取消计算按钮，再次确认后按空格停止。",
        ("停止计算", "取消计算", "停止仿真"),
        blocked="" if w.job else "当前没有正在运行的工况。",
    )
    add(
        "复制当前工况",
        "工况设置",
        editor.duplicate,
        "copy",
        "创建当前工况的副本并切换到副本。",
        ("复制工况", "新建工况", "新增工况", "duplicate"),
    )
    add("重命名工况", "工况设置", editor.rename, "edit", "修改当前工况的名称。", ("工况名称",))
    add(
        "增加负载",
        "工况设置",
        editor.add_load,
        "plus",
        "输入新负载名称，添加一条支路。",
        ("添加负载", "新增负载"),
    )
    add("重命名负载", "工况设置", editor.rename_load, "edit", "修改当前负载的名称。", ("负载名称",))
    for key, page, title, words in board_fields():
        single_layer = key == "gaps_mm" and len(w.project.board.layers) < 2
        add(
            title,
            "工况参数",
            partial(editor.options, page, key),
            "gear",
            "定位到「" + title + "」。",
            words,
            blocked=busy or ("单层板没有可设置的层间距。" if single_layer else ""),
        )
    for page, (title, symbol, words) in enumerate(
        [
            (
                "层叠与材料",
                "layers",
                (
                    "电气与热参数",
                    "参数设置",
                    "层叠",
                    "叠层",
                    "网格",
                    "铜厚",
                    "板厚",
                    "材料",
                    "孔铜厚",
                    "铜电阻率",
                    "温度系数",
                    "环境温度",
                    "电网格步长",
                    "层间距",
                    "介质厚度",
                    "层叠、散热、串联器件与测点",
                    "mesh",
                    "stackup",
                ),
            ),
            (
                "温升与热源",
                "heat",
                (
                    "散热",
                    "热源",
                    "强制风冷",
                    "自然对流",
                    "热参数",
                    "热网格步长",
                    "收敛温差",
                    "顶面换热",
                    "底面换热",
                    "换热系数",
                    "填入参考换热系数",
                    "额外发热",
                    "基板导热",
                    "铜导热",
                    "器件功耗",
                    "添加热源",
                    "删除热源",
                    "heat",
                ),
            ),
            (
                "串联器件",
                "chip",
                ("串联电阻", "分流电阻", "电阻", "添加串联器件", "删除串联器件", "resistor"),
            ),
            ("设置测点", "probe", ("添加测点", "删除测点", "探针", "测点设置", "搜索焊盘或网络")),
        ]
    ):
        add(
            title,
            "工况参数",
            partial(editor.options, page),
            symbol,
            "打开工况参数中的「" + title + "」。",
            words,
        )
    for table, title, symbol, words in [
        (result.load, "负载压降", "chip", ("供电压降", "回流压降", "负载表", "负载电压")),
        (result.branch, "过孔与器件", "layers", ("过孔", "过孔电流", "孔电流", "孔壁", "via", "guo kong")),
        (result.probe, "测点", "probe", ("测点结果", "probe", "ce dian")),
        (result.detail, "计算记录", "list", ("日志", "错误", "失败", "警告", "log")),
        (result.peaks, "热点", "heat", ("最高板温", "热点位置", "hotspot", "re dian")),
    ]:
        add(
            title,
            "结果",
            partial(w.results_page, table),
            symbol,
            "打开下方结果中的「" + result.tabs.tabText(result.tabs.indexOf(table)) + "」。",
            words,
            blocked=busy or (result.tabs.tabToolTip(5) if table is result.peaks and not result.hot else ""),
        )


def _experiments(add, w, samples):
    add(
        "双路供电演示板",
        "示例",
        partial(w.sample, "demo"),
        "board",
        "切换到演示板并运行全部工况。",
        ("打开双路供电演示板", "演示板", "示例板", "双路供电", "demo", "yan shi ban"),
    )
    add(
        "双线压降基准板",
        "示例",
        partial(w.sample, "reference"),
        "board",
        "切换到双线板并计算基准压降。",
        ("打开双线压降基准板", "基准板", "reference"),
    )
    for title, filename in samples.items():
        add(
            title,
            "示例",
            partial(w.open_example, filename),
            "board",
            "打开随附示例工程，运行第一组实验。",
            ("样例", filename),
        )
