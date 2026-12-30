"""Two-port line, Touchstone and impedance-matching experiments."""

from __future__ import annotations

import re
from dataclasses import replace

import numpy as np

from ..board import DesignError
from .report import engineering as eng
from .rf_circuits import butterworth, run_match, sweep, transmission_only
from .rf_view import network_capture, rf_points
from .schema import Field, Model, check_abort, choice, integer
from .touchstone import read_network

__all__ = ["MODELS", "NETWORK_MODELS", "ROUTES", "rf_points"]


def parse_pairs(text, num):
    text = text.strip() if isinstance(text, str) else ""
    if text.lower() in ("auto", "自动"):
        if num < 2:
            raise DesignError("混模配对至少需要两个物理端口")
        return [(i, i + 1) for i in range(0, num - 1, 2)]
    if not text:
        raise DesignError("混模模式请填写端口对，例如 1,2 3,4")
    out = []
    for pair in re.split(r"[\s;；]+", re.sub(r"\s*[,，]\s*", ",", text)):
        if not re.fullmatch(r"[1-9]\d?,[1-9]\d?", pair):
            raise DesignError("混模端口请按正、负的顺序写成 1,2 3,4")
        a, b = (int(x) - 1 for x in pair.split(","))
        if max(a, b) >= num or a == b:
            raise DesignError("混模端口对重复或超出端口数")
        out.append((a, b))
    if len({k for pair in out for k in pair}) != len(out) * 2:
        raise DesignError("每个物理端口只能在一对中出现一次")
    return out


def run_file(v, project, cancel):
    check_abort(cancel)
    attached = v.get("_network") is not None
    if attached:
        raw = read_network(v["_network"], cancel)
    else:
        raw = butterworth(sweep(v), v["fc"], v["ref_filter"])
    net = raw
    mode = v["mode"]
    if mode in ("single", "mixed"):
        net = net.single_ended()
    forward = v["role"] == "forward" or (v["role"] == "auto" and transmission_only(net))
    if forward and (net.nports != 1 or net.order or v["new_ref"] or mode != "asfile" or v["out_port"]):
        raise DesignError("仅有一列传输数据时不支持端口变换、混模或指定输出端口")
    if v["new_ref"]:
        if net.order:
            order = net.order
            net = net.single_ended().renormalized(v["new_ref"]).to_order(order)
        else:
            net = net.renormalized(v["new_ref"])
    if mode == "mixed":
        net = net.mixed(parse_pairs(v["pairs"], net.nports))
    p = v["in_port"] - 1
    q = v["out_port"] - 1 if v["out_port"] else next((k for k in range(net.nports) if k != p), None)
    if p >= net.nports or (q is not None and (q >= net.nports or q == p)):
        raise DesignError("输入和输出编号须在文件的端口数内并且不能相同")
    reference_plane = None
    if v["delay_in"] or v["delay_out"]:
        original = net.s
        if forward:
            removed_s = np.array([[v["delay_in"] + v["delay_out"]]])
            vals = net.s * np.exp(2j * np.pi * net.frequency[:, None, None] * removed_s)
            net = replace(net, s=vals)
        else:
            delay = np.zeros(net.nports)
            delay[p] = v["delay_in"]
            if q is not None:
                delay[q] = v["delay_out"]
            elif v["delay_out"]:
                raise DesignError("一端口反射只需设置输入参考面延时")
            net = net.deembed(delay)
            removed_s = delay[:, None] + delay[None, :]
        reference_plane = (removed_s, original)
    c = network_capture(
        net,
        p=p,
        q=q,
        monitor=v["monitor"],
        cancel=cancel,
        forward=forward,
        reference_plane=reference_plane,
        engine="Simulform · Touchstone" if attached else "Simulform · 三阶低通",
    )
    notes = c.info["warnings"]
    r = c.info["readings"]
    if attached:
        notes.append("频点、端口和原始复数值取自附件。下方内置滤波器与扫频参数只用于未加载文件的样例。")
    else:
        z0 = v["ref_filter"]
        w0 = 2 * np.pi * v["fc"]
        r["内置低通 · 两只串联电感"] = eng(z0 / w0, "H") + " / 只"
        r["内置低通 · 中间并联电容"] = eng(2 / (z0 * w0), "F")
        notes.append(
            "未加载文件，使用自建三阶巴特沃斯低通。两端接设计参考阻抗时，截止处传输功率为通带的一半。"
        )
    if net.order:
        notes.append(
            "混模编号按差分对首次出现的顺序，D 为差模，C 为共模，S 为未配对单端。差模参考是单端的两倍，共模为一半。"
        )
    if v["new_ref"]:
        r["原参考 · 文件顺序"] = " / ".join(f"{z:.6g}" for z in raw.z0) + " Ω"
        notes.append("先按单端实数参考进行功率波重归一化，再进行混模变换和参考面移动。")
    if v["delay_in"] or v["delay_out"]:
        r["去除单程延时 · 输入 / 输出"] = eng(v["delay_in"], "s") + " / " + eng(v["delay_out"], "s")
        notes.append(
            "参考面仅移除已知匹配无损线的相位延时，正值去嵌，负值加线。反射按往返计算。不消除夹具失配和损耗。"
        )
    return c


def _band(start, stop, count):
    return {
        "start": Field("起始频率", start, "Hz", 1, 1e13),
        "stop": Field("终止频率", stop, "Hz", 1, 1e13),
        "count": integer("频点数", count, 2, 20001),
        "axis": choice("间距", "linear", {"linear": "线性", "log": "对数"}),
    }


def _manual(key):
    series = key == "se"
    prefix = "串联" if series else "并联"
    return {
        key + "_kind": choice(
            prefix + "元件",
            "L" if series else "C",
            {"L": "电感", "C": "电容", ("wire" if series else "open"): "不接元件"},
        ),
        key + "_l": Field(prefix + "电感", 4e-9, "H", 1e-15, 1),
        key + "_c": Field(prefix + "电容", 3.2e-12, "F", 1e-18, 0.1),
    }


def _line(v, project, cancel):
    from .rf_line import run_line

    return run_line(v, project, cancel)


REF = Field("参考阻抗", 50.0, "Ω", 1e-3, 1e6)
MONITOR = Field("读数频率", 1e9, "Hz", 0, 1e16, tip="取最近的扫频点。填 0 取中间的频点。")
NETWORK_MODELS = {"touchstone", "rfmatch"}
ROUTES = {"rfline": {"LINE": "射频走线 · 端口 1 至端口 2"}}
MODELS = {
    "touchstone": Model(
        "射频",
        "Touchstone · S 参数",
        "载入一至十六端口文件，查看反射、传输、群延时和差模。未载入时使用三阶低通。",
        {
            "端口和读数": {
                "in_port": integer(
                    "输入端口", 1, 1, 16, tip="从 1 开始。变换到混模后，编号按变换后的矩阵。"
                ),
                "out_port": integer("输出端口", 0, 0, 16, tip="0 表示首个其他端口。单端口保持 0。"),
                "monitor": MONITOR,
                "role": choice(
                    "单列数据",
                    "auto",
                    {"auto": "自动识别", "reflection": "反射系数", "forward": "仅传输"},
                    "文件名 s21.s1p 或 s12.s1p 自动解释为传输，其余一端口默认反射。",
                ),
            },
            "端口变换": {
                "mode": choice(
                    "端口模式",
                    "asfile",
                    {"asfile": "按原文件", "single": "还原单端", "mixed": "单端转混模"},
                ),
                "pairs": Field(
                    "差分配对",
                    "auto",
                    tip="auto 按 1,2 3,4 等相邻端口配对，多出的末端口保留单端。自定义示例 1,3 2,4，正脚在前。",
                ),
                "new_ref": Field(
                    "重归一", 0.0, "Ω", 0, 1e6, tip="0 保留文件值。非零值为每个物理端口的实数参考。"
                ),
                "delay_in": Field("输入去嵌", 0.0, "s", -1, 1, tip="正数去掉匹配无损线的单程延时。"),
                "delay_out": Field("输出去嵌", 0.0, "s", -1, 1),
            },
            "未载入时 · 低通样例": {
                "ref_filter": REF,
                "fc": Field("截止频率", 1e9, "Hz", 1, 1e13),
                **_band(10e6, 5e9, 500),
            },
        },
        run_file,
    ),
    "rfline": Model(
        "射频",
        "走线 · 双端口",
        "由微带、带状线或 PCB 的逐段几何计算 S 参数、反射、损耗和延时。",
        {
            "端口和频带": {
                "reference": choice(
                    "端口参考",
                    "real",
                    {"real": "固定实数阻抗", "trl": "宽线 TRL 参考"},
                    tip="TRL 模式仅用于手动微带和非零宽线，使用宽线复特性阻抗，输出行波比。",
                ),
                "zref": REF,
                "monitor": MONITOR,
                **_band(10e6, 6e9, 600),
            },
            "手动几何 · 未选走线时": {
                "kind": choice(
                    "截面",
                    "microstrip",
                    {
                        "microstrip": "微带线 · 解析",
                        "field": "微带线 · 二维场",
                        "stripline": "带状线 · 二维场",
                        "ideal": "指定阻抗",
                    },
                ),
                "length_mm": Field("线长", 60.0, "mm", 1e-4, 1e5),
                "width_mm": Field("线宽", 1.0, "mm", 1e-4, 100),
                "h_mm": Field("离下平面", 0.5, "mm", 1e-4, 100),
                "top_mm": Field(
                    "离上平面", 0.5, "mm", 1e-4, 100, tip="仅带状线使用。两侧均按铜表面间的净距计算。"
                ),
                "copper_um": Field("铜厚", 35.0, "µm", 0.01, 500),
                "er": Field("相对介电常数", 4.2, "", 1, 100),
                "impedance": Field(
                    "指定阻抗", 50.0, "Ω", 1, 1e4, tip="仅指定阻抗模式使用，速度按均匀介质计算。"
                ),
                "launch_mm": Field(
                    "两端宽线",
                    0.0,
                    "mm",
                    0,
                    100,
                    tip="手动微带两端的宽线宽度。0 表示无台阶。参考面在交接处，固定参考时只用于台阶寄生估算。",
                ),
            },
            "材料和损耗": {
                "loss": choice(
                    "损耗模型",
                    "both",
                    {"both": "导体和介质", "dielectric": "仅介质", "copper": "仅导体", "none": "无损"},
                ),
                "tand": Field("损耗角正切", 0.018, "", 0, 0.2),
                "disp": choice(
                    "色散",
                    "wide",
                    {"wide": "宽带介质和微带", "geometry": "仅微带几何", "off": "固定介电常数"},
                ),
                "f_ref": Field("材料参考频率", 1e9, "Hz", 1e4, 1e12),
                "rough_um": Field("均方根粗糙度", 1.0, "µm", 0, 50),
                "rho": Field(
                    "手动电阻率",
                    17.24,
                    "nΩ·m",
                    0.01,
                    50000,
                    tip="选择 PCB 走线时按对应工况的走线电阻和铜几何反算电阻率。",
                ),
                "steps": choice("宽度台阶", "auto", {"auto": "相邻微带估算", "off": "只计阻抗变化"}),
            },
            "过孔 · 每个孔另加": {
                "via_l": Field("串联电感", 0.0, "H", 0, 1e-4),
                "via_c": Field("并联电容", 0.0, "F", 0, 1e-6),
            },
        },
        _line,
    ),
    "rfmatch": Model(
        "射频",
        "L 型匹配 · 负载",
        "选择 RLC 负载或导入一端口反射文件，求电感和电容，比较反射与负载功率。",
        {
            "匹配目标": {
                "zref": REF,
                "monitor": Field("匹配频率", 1e9, "Hz", 1, 1e13, tip="在频带内选择最近的采样点计算。"),
                "method": choice(
                    "求解方式",
                    "positive",
                    {"positive": "自动 · 正支", "negative": "自动 · 负支", "manual": "手动选择"},
                ),
                "return_target": Field("最小回波损耗", 15.0, "dB", 0, 120),
                "quality": Field(
                    "元件 Q", 0.0, "", 0, 1e6, tip="0 为理想器件。非零时按匹配频率的 Q 折算固定串联损耗。"
                ),
                "power": Field("可用源功率", 10.0, "mW", 0, 1e8),
            },
            "未载入时 · 串联负载": {
                "r_load": Field("电阻", 25.0, "Ω", 1e-4, 1e8),
                "l_load": Field("电感", 0.0, "H", 0, 1),
                "c_load": Field("电容", 0.0, "F", 0, 1, tip="0 表示不串入电容。"),
                **_band(100e6, 3e9, 581),
            },
            "手动匹配元件": {
                "location": choice("并联位置", "input", {"input": "信号源侧", "load": "负载侧"}),
                **_manual("se"),
                **_manual("pa"),
            },
        },
        run_match,
    ),
}
