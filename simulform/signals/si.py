"""High speed interconnect models for the experiment gallery."""

from dataclasses import dataclass
from functools import partial

from .eye import fold, run_eye
from .schema import Field, Model, choice, integer
from .si_pair import pair_model
from .si_step import TDR

__all__ = ["MODELS", "NETWORK_MODELS", "ROUTES", "fold"]


@dataclass(frozen=True)
class Profile:
    name: str
    rate: float
    z: float
    swing: float
    bias: float
    edge: float
    caveat: str
    differential: bool = True


PROFILES = {
    "eye": Profile(
        "NRZ · 通道眼图",
        1e9,
        50,
        2,
        0,
        150e-12,
        "通用单端二进制通道。使用周期测试码，按理想同步时钟读数。",
        False,
    ),
    "usb": Profile(
        "USB 2.0 HS · 480 Mb/s",
        480e6,
        90,
        1.6,
        0,
        500e-12,
        "USB 2.0 高速差分等效线。测试码未做 NRZI 或位填充，未使用 USB 认证模板。",
    ),
    "ethernet": Profile(
        "1000BASE-X · 1.25 Gb/s",
        1.25e9,
        100,
        1.6,
        0,
        120e-12,
        "千兆以太网的 1000BASE-X 串行电气通道。按编码后的线速驱动测试码，未生成以太帧和 8b/10b 码组。",
    ),
    "ddr": Profile(
        "DDR4-3200 · DQ",
        3.2e9,
        40,
        1.2,
        0.6,
        55e-12,
        "单根 DQ 数据线，端接偏置为等效模型。相位以理想随路时钟为参考，未模拟 DQS 训练和读写方向切换。",
        False,
    ),
    "pcie": Profile(
        "PCIe 3.0 · 8 GT/s",
        8e9,
        85,
        1.6,
        0,
        25e-12,
        "PCIe 第三代单通道，二进制差分激励。未加入均衡、交流隔直、链路训练和协议编码。",
    ),
    "hdmi": Profile(
        "HDMI 2.0 · 6 Gb/s",
        6e9,
        100,
        1.6,
        0,
        35e-12,
        "HDMI 2.0 的一条 TMDS 数据线对，按最高单通道线速激励。未建模视频编码、主时钟和通道间偏移。",
    ),
}


def eye_model(p):
    desc = (
        "差分" if p.differential else "单端"
    ) + "眼图。比较边沿、抖动和端接对开口的影响。可选 PCB 走线或实测通道。"
    return Model(
        "高速信号",
        p.name,
        desc,
        {
            "激励与码型": {
                "rate": Field("码率", p.rate, "bit/s", 1e6, 5e10),
                "pattern": choice(
                    "测试码",
                    "prbs7",
                    {
                        "prbs7": "PRBS7 · 127 位",
                        "prbs9": "PRBS9 · 511 位",
                        "alternating": "交替 01",
                        "runs": "连 0 连 1 各 8 位",
                    },
                ),
                "swing": Field(
                    "开路源峰峰值", p.swing, "V", 0.01, 20, tip="接匹配线后发射幅度为开路源幅度的一半。"
                ),
                "bias": Field("源与负载偏置", p.bias, "V", -10, 10),
                "edge": Field("10%–90% 边沿", p.edge, "s", 1e-13, 1e-5),
                "rs": Field("驱动内阻", p.z, "Ω", 0.1, 1e4),
                "rl": Field("负载电阻", p.z, "Ω", 0.1, 1e6),
            },
            "通道与损耗": {
                **(
                    {
                        "pair_mode": choice(
                            "板上双线",
                            "auto",
                            {"auto": "自动判断耦合", "coupled": "要求耦合段", "single": "独立单线"},
                        ),
                        "resolution": integer("截面网格", 18, 8, 40, tip="只在耦合线 PCB 模式下使用。"),
                    }
                    if p.differential
                    else {}
                ),
                "length_mm": Field("线长", 100.0, "mm", 0.01, 1e4),
                "z0": Field("差分阻抗" if p.differential else "特性阻抗", p.z, "Ω", 5, 500),
                "er_eff": Field("有效介电常数", 3.5, "", 1, 40),
                "rdc": Field("线直流电阻", 0.1, "Ω", 0, 1e4),
                "ac_loss": Field("1 GHz 导体损耗", 2.0, "dB/m", 0, 150),
                "tan_d": Field("损耗角正切", 0.015, "", 0, 0.2),
            },
            "抖动与噪声": {
                "rj": Field("随机抖动 RMS", 0.005 / p.rate, "s", 0, 1e-6),
                "sj": Field("正弦抖动峰峰值", 0.03 / p.rate, "s", 0, 1e-6),
                "cycles": integer("正弦周期数", 5, 1, 60, tip="在整个周期测试码中重复的抖动周期数。"),
                "noise": Field("采样噪声 RMS", 0.0, "V", 0, 1),
                "seed": integer("随机种子", 17, 0, 2147483647),
            },
            "接收与判读": {
                "samples": integer("每位采样数", 48, 16, 128),
                "phase": Field("采样相位", 50.0, "%", 1, 99),
                "threshold": Field("接收门限", p.bias, "V", -10, 10),
                "min_width": Field("眼宽下限", 0.0, "UI", 0, 1, tip="用户自定检查值。0 表示不额外限制。"),
                "min_height": Field("眼高下限", 0.0, "V", 0, 20, tip="用户自定检查值。0 表示不额外限制。"),
            },
            "仅用于 Touchstone": {
                "pin_order": choice(
                    "四端口配对",
                    "12",
                    {"12": "1+ 2− → 3+ 4−", "13": "1+ 3− → 2+ 4−"},
                    "选定两组正负端子。共模端接按文件参考阻抗。",
                ),
                "delay_override": Field(
                    "文件传播时间", 0, "s", 0, 1e-5, tip="0 表示根据 S21 的相位斜率估算。"
                ),
            },
        },
        partial(run_eye, profile=p),
    )


NETWORK_MODELS = set(PROFILES)
MODELS = {k: eye_model(p) for k, p in PROFILES.items()}
ROUTES = {
    k: ({"P": "正端 P", "N": "负端 N"} if p.differential else {"LINE": "单端通道"})
    for k, p in PROFILES.items()
}
MODELS = {"tdr": TDR, "xtalk": pair_model(False), "skew": pair_model(True), **MODELS}
ROUTES["tdr"] = {"LINE": "信号传输线"}
ROUTES["xtalk"] = {"P": "激励线", "N": "受扰线"}
ROUTES["skew"] = {"P": "正端 P", "N": "负端 N"}
