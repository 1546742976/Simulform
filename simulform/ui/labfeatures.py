"""Shared first-party commands for the board and the signal laboratory.

Each entry points to an existing control. The board opens a suitable example for
lab commands; the lab keeps the current settings when the control belongs to it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache, partial

from PySide6.QtWidgets import QLineEdit

from ..signals.lab import EXAMPLES, MODELS, recipe
from .features import NEEDS_RUN, Feature, _menu
from .library import SYMBOLS, catalog

BUSY = "请等待信号分析完成，或先取消计算。"
RUN = "请先按 F5 运行当前实验。"


@dataclass(frozen=True, slots=True)
class Command:
    key: str
    title: str
    group: str
    icon: str
    description: str
    action: Callable
    aliases: tuple[str, ...] = ()
    sample: str = "i2c"
    shortcut: str = ""
    capture: bool = False
    lab_only: bool = False


def _focus(lab, control):
    lab.show_inputs()
    control.setFocus()
    if isinstance(control, QLineEdit):
        control.selectAll()
    scroll = lab.inputs.scroll
    if scroll.isAncestorOf(control):
        scroll.ensureWidgetVisible(control, 5, 14)


def _details(lab, page):
    r = lab.results
    if page == "cursors":
        r.show_view("")
    if page == "probe" and not r.view_mode.currentData():
        r.show_view(r.view_mode.itemData(1))
    r.show_details(getattr(r, page))


def _scope(lab, action):
    r = lab.results
    r.show_view("")
    r.scope.setFocus()
    if action == "channels":
        r.choose_channels()
    elif action == "reference":
        r.reference_button.click()
    elif action == "unpin":
        if r.keep.isVisible():
            r.keep.setFocus()
        else:
            _menu(r.tools_button, "移除对比")
    elif action == "pin":
        r.pin()
    elif action == "fit":
        r.scope.fit()
    elif action in ("cursor_a", "cursor_b"):
        r.scope.active = int(action == "cursor_b")
        r.scope.reopen_probe()
    else:
        r.scope.zoom(1.6 if action == "zoom_in" else 0.65)


def _view(lab, mode):
    lab.results.show_view(mode)
    lab.results.graphs.currentWidget().setFocus()


def _show_tip(lab):
    lab.results.reopen_probe()


def _channel(lab, name):
    r = lab.results
    if lab.solver or r.scope.stale or name not in r.scope.curves:
        lab.status_text(RUN, "请重新计算", "warn")
        return
    r.show_view("")
    if name not in r.switches:
        r.set_legend([*r.scope.selected, name])
    button = r.switches[name]
    button.setChecked(True)
    button.setFocus()
    r.legend.ensureWidgetVisible(button)


def _reset_tip(lab):
    r = lab.results
    if not r.view_mode.currentData():
        r.show_view(r.view_mode.itemData(1))
    r.show_plot()
    r.chart.reset_probe()
    r.chart.setFocus()


def _select_model(lab, sample):
    if lab.lab_key == (sample if sample in MODELS else "circuit"):
        return True
    if not lab.confirm():
        return False
    lab.install(recipe(sample))
    return True


def _circuit(lab, sample, name):
    if not _select_model(lab, sample):
        return
    lab.show_inputs()
    inputs = lab.inputs
    tab = {"net": 1, "probes": 1, "mapping": 2}.get(name, 0)
    # Switching back to the parameters tab regenerates passive editors from the netlist.
    inputs.tabs.setCurrentIndex(tab)
    if name.startswith("part."):
        control = inputs.passives.get(name[5:])
        if not control:
            inputs.tabs.setCurrentIndex(1)
            inputs.net.setFocus()
            lab.status_text("该元件已变化，请在网表中检查元件名。", "检查网表", "warn")
            return
    elif name in inputs.values:
        control = inputs.values[name]
    else:
        control = getattr(inputs, name)
    if tab:
        control.setFocus()
        inputs.tabs.widget(tab).ensureWidgetVisible(control, 5, 14)
        return
    if (name in inputs.source_fields or name in ("wave", "pwl")) and inputs.excitation.isHidden():
        inputs.tabs.setCurrentIndex(1)
        inputs.net.setFocus()
        lab.status_text("当前激励由网表定义。使用 @source 后可调整输入激励。", "检查网表", "warn")
        return
    if control.isHidden():
        analysis = name in inputs.analysis_fields or name == "ac" or inputs.kind.currentData() != "tran"
        _focus(lab, inputs.kind if analysis else inputs.wave)
        lab.status_text(
            f"此项由分析类型和激励波形决定。可参考「{EXAMPLES[sample]}」。", "参数未启用", "warn"
        )
        return
    _focus(lab, control)


def _model(lab, sample, name):
    if not _select_model(lab, sample):
        return
    panel = lab.inputs
    if name in panel.hidden_keys:
        # Never override a network, route, solver choice or geometry to reveal a field.
        if name in ("delay_override", "pin_order", "role"):
            _focus(lab, panel.attach_button)
        elif name in ("pair_mode", "resolution", "via_l", "via_c"):
            _focus(lab, lab.routes_tip)
        else:
            controls = (
                ("solver",)
                if sample == "patch" and name in ("mesh", "boundary", "layers", "decay")
                else (
                    "observe" if name == "hz" else "geometry",
                    "method",
                    "load",
                    "termination",
                    "element",
                    "kind",
                    "mode",
                )
            )
            keys = (*controls, *panel.values)
            _focus(
                lab, next(panel.values[k] for k in keys if k in panel.values and k not in panel.hidden_keys)
            )
        lab.status_text(_hidden(sample, name), "参数未启用", "warn")
        return
    _focus(lab, panel.values[name])


def _hidden(model, field):
    if model == "patch" and field in ("mesh", "boundary", "layers", "decay"):
        return "请在求解器中选择 openEMS。"
    if field in ("delay_override", "pin_order", "role"):
        return "请先导入适用端口数的 Touchstone 网络。"
    if field in ("pair_mode", "resolution", "via_l", "via_c"):
        return "请先从 PCB 提取适用的走线，检查线路类型。"
    if model == "rfmatch" and field.startswith(("se_", "pa_", "location")):
        return "请先选择手动匹配方式和对应元件类型。"
    if model == "patch":
        return "请检查几何来源和观察频点设置。"
    if model == "tdr" and field == "rl":
        return "请先将负载类型设为电阻。"
    if model in ("dipole", "array") and field == "length":
        return "请先选择自定义阵元长度。"
    return "当前参数未启用。请检查该组的选项、已导入网络或 PCB 走线。"


def _commands():
    """Static metadata only. Capture validity and hidden controls are checked at dispatch."""
    group = "实验工具"
    yield Command(
        "link_board",
        "板图同屏",
        group,
        "board",
        "返回板图，在同屏区域查看本次时域波形。",
        lambda lab: lab.link_board(),
        (
            "同屏",
            "板图与波形同屏",
            "联动波形",
            "波形联动",
            "波形同屏",
            "同屏波形",
            "返回板图查看波形",
            "tong ping",
        ),
        shortcut="Ctrl+4",
        lab_only=True,
    )
    yield Command(
        "find",
        "查找实验",
        group,
        "list",
        "浏览实验、分类和波形预览。",
        lambda lab: lab.find(),
        ("样例", "实验库", "查找信号", "library"),
        shortcut="Ctrl+K",
        lab_only=True,
    )
    yield Command(
        "search",
        "功能速查",
        group,
        "search",
        "返回全部功能目录。",
        lambda lab: lab.quick.begin(),
        ("模糊搜索", "查找功能"),
        shortcut="Ctrl+P",
        lab_only=True,
    )
    yield Command(
        "sweep",
        "信号多工况扫描",
        group,
        "compare",
        "选择扫描参数、建议值与叠加通道，比较多组波形。",
        lambda lab: lab.sweep(),
        (
            "多工况",
            "信号多工况",
            "参数扫描",
            "扫描参数",
            "扫描工况",
            "波形对比",
            "建议值",
            "运行对比",
            "叠加通道",
            "叠加波形",
            "工况曲线",
            "各组读数",
            "查看本组",
            "导出对比",
            "sweep",
            "Ctrl+Shift+R",
        ),
        shortcut="Ctrl+Shift+R",
    )
    yield Command(
        "board",
        "从 PCB 提取",
        group,
        "board",
        "选择走线、板上元件或负载阶跃。",
        lambda lab: _menu(lab.board),
        ("提取菜单", "从板图提取"),
    )
    yield Command(
        "routes",
        "提取信号走线与回流",
        group,
        "wire",
        "从当前板图选择信号起点、终点和参考网络。",
        lambda lab: lab.route_dialog(),
        (
            "信号走线与回流",
            "走线提取",
            "添加走线",
            "移除走线",
            "布线",
            "信号路径",
            "差分走线",
            "route",
        ),
    )
    yield Command(
        "parts",
        "选择板上元件",
        group,
        "chip",
        "从当前板图选择元件，建立电路实验。",
        lambda lab: lab.from_board("parts"),
        ("提取元件", "提取电路", "component"),
        "step",
    )
    yield Command(
        "load",
        "负载阶跃",
        group,
        "scope",
        "用当前工况的供电和回流压降建立负载阶跃实验。",
        lambda lab: lab.from_board("load"),
        ("负载跳变", "负载瞬态", "load step"),
        "step",
    )
    yield Command(
        "run",
        "运行分析",
        group,
        "play",
        "运行当前信号实验。",
        lambda lab: lab.start(),
        ("信号分析", "求解实验", "启动信号仿真"),
        shortcut="F5",
    )
    yield Command(
        "cancel",
        "取消信号分析",
        group,
        "stop",
        "定位取消计算按钮，按空格确认停止。",
        lambda lab: lab.run_button.setFocus(),
        ("取消计算", "停止实验"),
        lab_only=True,
    )
    yield Command(
        "log",
        "查看分析详情",
        group,
        "info",
        "查看当前分析记录或失败原因。",
        lambda lab: lab.more(),
        ("查看详情", "分析记录", "错误", "日志", "信号日志"),
        capture=True,
    )
    yield Command(
        "back",
        "返回板图",
        group,
        "arrow",
        "退出实验室，未保存的修改会请求确认。",
        lambda lab: lab.reject(),
        ("关闭实验室", "返回主页"),
        shortcut="Esc",
        lab_only=True,
    )
    group = "实验文件"
    yield Command(
        "import",
        "导入信号实验",
        group,
        "open",
        "选择本地实验设置、SPICE 网表或 Touchstone 文件。",
        lambda lab: lab.load(),
        ("导入实验、网表或网络", "导入网表", "导入网络", "experiment.json", "cir", "导入 JSON", "spice"),
        shortcut="Ctrl+O",
    )
    yield Command(
        "files",
        "实验文件菜单",
        group,
        "list",
        "打开文件菜单，保存、读取或管理工程中的实验。",
        lambda lab: _menu(lab.saved),
        ("文件", "载入样例", "工程实验菜单", "管理实验", "实验列表", "已保存实验"),
    )
    for key, title, prefix, words in (
        ("store", "保存实验到工程", "保存实验到工程", ("保存实验", "加入工程", "写入工程")),
        ("copy", "另存一份实验", "另存一份实验", ("复制实验", "实验副本")),
        ("remove", "从工程移除此实验", "从工程移除此实验", ("删除实验", "移除实验")),
        ("remove_reference", "移除参考波形并重算", "移除参考波形", ("清除参考 CSV", "删除参考曲线")),
    ):
        yield Command(
            key,
            title,
            group,
            "save" if key == "store" else "copy" if key == "copy" else "trash",
            "定位到工程实验菜单，请核对后手动确认。",
            lambda lab, p=prefix: _menu(lab.saved, p),
            words,
            shortcut="Ctrl+S" if key == "store" else "",
        )
    for key, title, prefix, sample, words in (
        (
            "config",
            "导出实验配置 JSON",
            "实验配置 JSON",
            "i2c",
            ("保存配置", "保存实验设置", "实验 JSON", "experiment.json"),
        ),
        (
            "report",
            "导出波形、数据及报告",
            "波形、数据及报告",
            "i2c",
            ("信号报告", "导出波形数据", "时域 CSV", "实验报告"),
        ),
        (
            "network",
            "导出 Touchstone 网络",
            "Touchstone 网络",
            "touchstone",
            ("导出 S 参数", "导出网络", "s2p 导出"),
        ),
        ("png", "导出当前波形 PNG", "当前波形 PNG", "i2c", ("波形截图", "导出波形图", "保存示波器图片")),
    ):
        yield Command(
            key,
            title,
            group,
            "export",
            "打开导出菜单，核对实验后选择保存位置。",
            lambda lab, p=prefix: _menu(lab.exports, p),
            words,
            sample,
            "Ctrl+Shift+S" if key == "config" else "",
            capture=key != "config",
        )
    for key, title, attr, words, sample in (
        (
            "attach",
            "导入 S 参数",
            "attach_button",
            ("载入 Touchstone", "导入 s2p", "导入 s4p", "导入网络文件"),
            "touchstone",
        ),
        ("detach", "移除 S 参数文件", "detach", ("恢复计算通道", "移除文件", "删除网络文件"), "touchstone"),
        ("elf", "载入 ELF", "open_elf", ("导入固件", "加载程序", "裸机固件", "ELF 文件"), "stm32f407"),
        ("restore_elf", "恢复示例固件", "reset_elf", ("移除 ELF", "还原固件", "恢复示例"), "stm32f407"),
    ):
        yield Command(
            key,
            title,
            group,
            "open" if key in ("attach", "elf") else "reset",
            "定位到对应文件按钮，核对后按空格操作。",
            lambda lab, a=attr: _focus(lab, getattr(lab.inputs, a)),
            words,
            sample,
        )
    group = "实验布局"
    yield Command(
        "inputs",
        "显示参数",
        group,
        "left",
        "展开实验参数，保留当前设置。",
        lambda lab: lab.show_inputs(),
        ("参数栏", "实验设置", "输入参数", "展开参数", "侧栏"),
    )
    yield Command(
        "hide_inputs",
        "收起参数",
        group,
        "left",
        "收起参数面板，保留当前设置。",
        lambda lab: lab.set_inputs_visible(False),
        ("隐藏参数", "收起参数面板"),
    )
    yield Command(
        "toggle",
        "切换参数面板",
        group,
        "left",
        "展开或收起当前实验的参数面板。",
        lambda lab: lab.toggle(),
        ("切换参数",),
        shortcut="Ctrl+1",
    )
    yield Command(
        "name",
        "实验名称",
        group,
        "edit",
        "定位到实验名称输入框。",
        lambda lab: _focus(lab, lab.name),
        ("重命名实验", "修改实验名"),
    )
    yield Command(
        "focus",
        "专注波形",
        group,
        "expand",
        "切换波形专注模式。",
        lambda lab: lab.focus_wave(),
        ("最大化波形", "全屏波形"),
        shortcut="F11",
        capture=True,
    )
    yield Command(
        "restore",
        "恢复实验室布局",
        group,
        "reset",
        "恢复实验室默认面板。",
        lambda lab: lab.restore_layout(),
        ("恢复默认布局", "重置实验室"),
        lab_only=True,
    )
    yield Command(
        "toggle_details",
        "切换测量与分析",
        group,
        "bottom",
        "展开或收起测量面板。",
        lambda lab: lab.results.toggle_details(),
        ("切换测量区",),
        capture=True,
    )
    yield Command(
        "open_details",
        "展开测量区",
        group,
        "bottom",
        "打开测量与分析，保留当前页。",
        lambda lab: lab.results.show_details(),
        ("展开测量", "测量面板", "显示分析结果"),
        capture=True,
    )
    yield Command(
        "hide_details",
        "收起测量区",
        group,
        "bottom",
        "收起测量与分析，回到当前波形。",
        lambda lab: lab.results.show_plot(),
        ("收起测量", "隐藏分析结果"),
        capture=True,
    )
    yield Command(
        "plot",
        "波形图",
        group,
        "scope",
        "展开当前实验图表。",
        lambda lab: lab.results.show_plot(),
        ("显示波形", "回到图表"),
        capture=True,
    )
    group = "波形工具"
    yield Command(
        "tools",
        "波形工具菜单",
        group,
        "tune",
        "打开当前图表的工具菜单。",
        lambda lab: _menu(lab.results.tools_button),
        ("工具", "波形工具"),
        capture=True,
    )
    for key, title, words in (
        (
            "channels",
            "选择通道",
            ("显示或隐藏通道", "过滤通道", "选中匹配", "搜索通道", "通道选择", "channels"),
        ),
        ("pin", "保留对比", ("虚线对比", "叠加对比", "比较波形")),
        ("reference", "导入参考 CSV", ("参考波形", "触发点对照", "参考电压", "参考电流", "对比 CSV")),
        ("fit", "显示完整波形", ("复位缩放与双游标", "复位缩放", "重置游标", "整幅波形", "home")),
        ("zoom_in", "放大波形", ("波形放大", "缩放波形", "放大")),
        ("zoom_out", "缩小波形", ("波形缩小", "缩小")),
        ("cursor_a", "选择游标 A", ("移动游标 A", "左游标", "游标A")),
        ("cursor_b", "选择游标 B", ("移动游标 B", "右游标", "游标B")),
    ):
        yield Command(
            key,
            title,
            group,
            "compare" if key == "pin" else "scope",
            "回到基础曲线，选择用方向键微调的游标。"
            if key.startswith("cursor_")
            else "回到基础曲线，使用" + title + "。",
            lambda lab, k=key: _scope(lab, k),
            words,
            capture=True,
        )
    yield Command(
        "reset_probe",
        "复位读数点",
        group,
        "reset",
        "将分析图读数点恢复至初始位置。",
        _reset_tip,
        ("重置读数", "复位点查", "复位读数"),
        "eye",
        capture=True,
    )
    yield Command(
        "unpin",
        "移除对比",
        group,
        "compare",
        "定位到移除对比操作，核对后再确认。",
        lambda lab: _scope(lab, "unpin"),
        ("取消对比", "清除对比"),
        capture=True,
        lab_only=True,
    )
    yield Command(
        "reopen_probe",
        "显示图表读数卡",
        group,
        "probe",
        "显示当前波形或分析图上的读数。",
        _show_tip,
        ("波形点查", "示波器读数", "点选读数", "读数浮窗", "读数卡片", "显示读数卡片"),
        "eye",
        capture=True,
    )
    yield Command(
        "clear_probe",
        "关闭图表读数卡",
        group,
        "eyeoff",
        "关闭当前图表上的读数浮窗。",
        lambda lab: lab.results.clear_probe(),
        ("关闭浮卡", "隐藏点查", "清除读数", "隐藏读数卡片"),
        lab_only=True,
        capture=True,
    )
    group = "分析图"
    for mode, title, sample, words in (
        ("", "基础曲线", "i2c", ("示波器", "时域波形", "原始波形", "波形通道", "scope")),
        ("eye", "查看眼图", "eye", ("眼图分析", "眼高", "眼宽", "eye diagram")),
        ("response", "通道频响", "tdr", ("通道频率响应", "插入损耗", "channel response")),
        ("polar", "极坐标", "dipole", ("极坐标图", "天线方向图", "polar")),
        ("smith", "史密斯图", "touchstone", ("阻抗圆图", "史密斯圆图", "smith chart")),
        ("port", "端口反射", "dipole", ("天线反射系数", "回波损耗图")),
        ("impedance", "端口史密斯图", "dipole", ("天线端口阻抗", "天线史密斯图")),
    ):
        yield Command(
            "view." + mode,
            title,
            group,
            "chart",
            "切换分析图，显示" + title + "。",
            lambda lab, m=mode: _view(lab, m),
            words,
            sample,
            capture=True,
        )
    for axis, title, sample, words in (
        ("frequency", "幅值与相位", "touchstone", ("频率响应", "幅频曲线", "相频曲线")),
        ("angle", "角度曲线", "dipole", ("方向图曲线", "天线角度")),
    ):
        yield Command(
            "axis." + axis,
            title,
            group,
            "chart",
            "切换到" + title + "视图。",
            lambda lab: _view(lab, ""),
            words,
            sample,
            capture=True,
        )
    group = "测量与分析"
    for page, title, words in (
        ("stats", "测量值", ("波形统计", "最大值", "最小值", "有效值", "均方根", "测量与分析", "RMS")),
        ("cursors", "双游标", ("游标读数", "游标差", "B-A", "双光标")),
        ("detail", "专项检查", ("检查判据", "时序检查", "通过判定", "分析检查")),
        ("events", "事件", ("事件记录", "采样事件", "事件时间", "时序事件", "events")),
        ("note", "模型说明", ("模型警告", "模型限制", "求解器说明", "失败项")),
        ("probe", "图上读数", ("读数表", "图表测量", "分析图读数")),
    ):
        yield Command(
            "details." + page,
            title,
            group,
            "list",
            "展开测量与分析，定位到「" + title + "」。",
            lambda lab, p=page: _details(lab, p),
            words,
            "eye" if page == "probe" else "i2c",
            capture=True,
        )

    group = "电路设置"
    for name, title, sample, words in (
        ("net", "电路网表", "step", ("局部网表", "编辑网表", "网表与测点", "netlist")),
        ("probes", "电压与电流测点", "step", ("添加电路测点", "电路探针", "支路电流测点", "probes")),
        ("mapping", "焊盘映射", "step", ("电路节点与 PCB 焊盘", "映射关系", "连接节点", "mapping")),
        (
            "kind",
            "分析类型",
            "step",
            ("分析设置", "瞬态波形", "直流工作点", "交流扫频", "tran", "op", "ac"),
        ),
        ("wave", "输入激励", "step", ("激励波形", "选择信号源", "驱动波形", "source")),
        ("pwl", "导入采样 CSV", "pwl", ("导入 CSV", "任意采样点", "时间电压", "PWL 数据")),
        ("duration", "分析时长", "step", ("duration", "时间窗")),
        ("step", "最大步长", "step", ("时间步长", "求解步长")),
        ("start_hz", "扫频起点", "lowpass", ("起点 Hz", "起始频率")),
        ("end_hz", "扫频终点", "lowpass", ("终点 Hz", "终止频率")),
        ("per_decade", "点数 / 十倍频", "lowpass", ("每十倍频点数",)),
        ("temperature_c", "电路温度", "step", ("电路温度设置", "SPICE 温度")),
        ("low", "低电平", "step", ("激励低电平",)),
        ("high", "高电平", "step", ("激励高电平", "直流值")),
        ("hz", "激励频率", "sine", ("信号频率",)),
        ("duty", "激励占空比", "square", ("方波占空比", "duty")),
        ("delay", "激励延时", "step", ("延时 s",)),
        ("edge", "边沿时间", "step", ("激励上升时间",)),
        ("width", "激励脉宽", "pulse", ("脉冲宽度",)),
        ("phase", "激励相位", "sine", ("正弦相位",)),
        ("ac", "交流幅值", "lowpass", ("AC 幅度",)),
    ):
        yield Command(
            "circuit." + name,
            title,
            group,
            "tune",
            "定位到电路实验的「" + title + "」。",
            lambda lab, s=sample, n=name: _circuit(lab, s, n),
            words,
            sample,
        )
    for key, model in MODELS.items():
        short = {"adc": "传感器 ADC", "rfline": "射频走线"}.get(key, model.name.partition(" · ")[0])
        for section, fields in model.groups.items():
            for attr, field in fields.items():
                title = f"{field.label} · {short}"
                choices = tuple(field.choices.values()) if field.choices else ()
                yield Command(
                    f"field.{key}.{attr}",
                    title,
                    "模型参数",
                    "tune",
                    f"{section} · {field.label} {field.unit}".rstrip(),
                    lambda lab, s=key, n=attr: _model(lab, s, n),
                    (
                        field.label,
                        section,
                        f"{key} {field.label}",
                        f"{short} {field.label}",
                        f"{key}.{attr}",
                        *choices,
                    ),
                    key,
                )


@cache
def _registry():
    return {tool.key: tool for tool in _commands()}


def sample_for(key):
    return _registry()[key].sample


def requires_capture(key):
    return _registry()[key].capture


def _blocked(lab, tool):
    key = tool.key
    if key == "cancel":
        return "" if lab.solver else "当前没有正在计算的实验。"
    if lab.solver:
        return BUSY
    if key == "link_board":
        scope = lab.results.scope
        capture = scope.capture
        if (
            not lab.link.isEnabled()
            or scope.stale
            or not capture
            or capture.axis != "time"
            or len(capture.x) < 2
        ):
            return "请先按 F5 运行时域实验，再返回板图查看波形。"
    if key == "load" and (not lab.board_run or not lab.board_run.matches(lab.project, lab.project.index)):
        return "请返回板图，按 F5 运行当前工况。"
    if key == "routes" and not lab.route_action.isEnabled():
        return "请先移除已载入的网络，或打开支持 PCB 走线的实验，例如 I²C。"
    if key in ("copy", "remove") and lab.entry is None:
        return "请先打开或保存一组工程实验。"
    if key == "remove_reference" and not lab.reference:
        return "请先导入参考 CSV。"
    if key in ("attach", "detach"):
        if not hasattr(lab.inputs, "attach_button"):
            return "请先打开支持 S 参数的实验，例如 Touchstone。"
        if key == "attach" and not lab.inputs.attach_button.isEnabled():
            return "当前使用 PCB 走线，请先移除走线。"
        if key == "detach" and not lab.inputs.detach.isEnabled():
            return "请先载入 S 参数文件。"
    if key in ("elf", "restore_elf"):
        if not hasattr(lab.inputs, "open_elf"):
            return "请先打开支持载入固件的实验，例如 STM32F407。"
        if key == "restore_elf" and not lab.inputs.reset_elf.isEnabled():
            return "当前已使用内置固件。"
    if key.startswith("field.") and lab.lab_key == tool.sample:
        attr = key.split(".", 2)[2]
        if attr in lab.inputs.hidden_keys:
            return _hidden(tool.sample, attr)
    if not tool.capture or key == "log":
        return ""
    r = lab.results
    capture = r.scope.capture
    if not capture or r.scope.stale:
        return RUN
    if key == "network" and not lab.network_action.isEnabled():
        return "当前实验没有可导出的网络。可打开 Touchstone 或天线实验。"
    if (key == "report" and not lab.reports_action.isEnabled()) or (
        key == "png" and not lab.png_action.isEnabled()
    ):
        return RUN
    if key == "reference" and not r.reference_button.isEnabled():
        return "请运行带电压或电流通道的时域实验，例如 I²C。"
    if (
        key in ("cursor_a", "cursor_b", "details.cursors", "zoom_in", "zoom_out", "fit")
        and len(capture.x) < 2
    ):
        return "当前只有一个采样点，请切换到有多个采样点的分析。"
    if key == "pin" and r.reference is not None:
        return "已保留一组对比。请先移除对比，再保留新的结果。"
    if key == "unpin" and r.reference is None:
        return "请先保留一组对比。"
    if key == "pin" and not r.keep.isEnabled():
        return "目前不能保留对比。请运行非直流工作点实验。"
    if key.startswith("view.") and r.view_mode.findData(key[5:]) < 0:
        return "当前实验没有此图。可打开「" + MODELS[tool.sample].name + "」。"
    if key.startswith("axis.") and capture.axis != key[5:]:
        return "当前实验的横轴不匹配。可打开「" + MODELS[tool.sample].name + "」。"
    if key == "details.events" and not capture.events:
        return "当前结果没有事件。可打开 I²C 等通信实验。"
    if key == "details.detail" and not capture.info.get("readings"):
        return "当前结果没有专项检查。可打开 I²C 等实验。"
    if key in ("details.probe", "reset_probe") and r.view_mode.count() < 2:
        return "当前结果没有专项图表。可打开眼图或天线实验。"
    if not r.scope.selected and (
        key in ("cursor_a", "cursor_b") or (key == "reopen_probe" and not r.view_mode.currentData())
    ):
        return "请先在「选择通道」中勾选要查看的通道。"
    if key == "clear_probe" and not r.graphs.currentWidget().probe_visible:
        return "当前图表没有显示读数卡。"
    return ""


def invoke(lab, key):
    """Resolve the live controls again: a run, a tab or a model may have changed."""
    tool = _registry()[key]
    reason = _blocked(lab, tool)
    if reason:
        lab.status_text(reason, "暂不可用", "warn")
        return False
    tool.action(lab)
    return True


def _choice(owner, key, home):
    if home:
        owner.signals(key)
    elif isinstance(key, int):
        owner.reopen(key)
    else:
        owner.choose(key)


def _examples(owner, home, blocked):
    for e in catalog(owner.project.analysis.get("experiments")):
        symbol = SYMBOLS.get(e.group, SYMBOLS["全部实验"])[0]
        yield Feature(
            e.title,
            e.group,
            partial(_choice, owner, e.key, home),
            symbol,
            e.summary,
            e.aliases,
            blocked=blocked,
            detail=e.detail,
        )


def _row(tool, action, reason, *, home=False, switch=False):
    sample = tool.sample
    summary = tool.description
    if home or switch:
        title = MODELS[sample].name if sample in MODELS else EXAMPLES[sample]
        summary = ("打开「" if home else "切换到「") + title + "」。" + summary
    shortcut = "" if home else tool.shortcut
    return Feature(
        tool.title,
        tool.group,
        action,
        tool.icon,
        summary,
        (*tool.aliases, tool.group, shortcut),
        shortcut,
        reason,
        tool.description,
    )


_HOME_PREREQUISITES = {
    "remove": "请在已保存的工程实验中搜索此项。",
    "copy": "请在已保存的工程实验中搜索此项。",
    "remove_reference": "请在已导入参考 CSV 的实验中搜索此项。",
    "detach": "请在已载入 S 参数文件的实验中搜索此项。",
    "restore_elf": "请在已载入 ELF 文件的实验中搜索此项。",
}


def home_lab_features(w, busy):
    yield from _examples(w, True, busy)
    for tool in _registry().values():
        if tool.lab_only:
            continue
        reason = busy or _HOME_PREREQUISITES.get(tool.key, "")
        if tool.key == "load" and not w.view.run:
            reason = reason or NEEDS_RUN
        yield _row(tool, partial(w.lab_command, tool.key), reason, home=True)


def lab_features(lab):
    entries = []
    fields = []
    other = []
    for tool in _registry().values():
        is_model = tool.key.startswith("field.")
        switch = (
            is_model
            and lab.lab_key != tool.sample
            or tool.key.startswith("circuit.")
            and lab.lab_key != "circuit"
        )
        row = _row(tool, partial(invoke, lab, tool.key), _blocked(lab, tool), switch=switch)
        (other if switch else fields if is_model else entries).append(row)
    if lab.lab_key == "circuit":
        for name in lab.inputs.passives:
            kind = {"r": "电阻", "l": "电感", "c": "电容"}.get(name[:1].lower(), "元件")
            entries.append(
                Feature(
                    "元件值 · " + name,
                    "电路设置",
                    partial(_circuit, lab, "step", "part." + name),
                    "chip",
                    "定位到元件值输入框。",
                    (name, kind, "元件参数"),
                    blocked=BUSY if lab.solver else "",
                )
            )
    scope = lab.results.scope
    if scope.capture and not scope.stale:
        for name in scope.curves:
            entries.append(
                Feature(
                    "显示通道 · " + name,
                    "波形通道",
                    partial(_channel, lab, name),
                    "scope",
                    "显示并定位到此通道。按空格切换可见性。",
                    (name, "显示通道", "隐藏通道"),
                    blocked=BUSY if lab.solver else "",
                )
            )
    entries.extend(_examples(lab, False, BUSY if lab.solver else ""))
    entries.extend(fields)
    entries.extend(other)
    return entries
