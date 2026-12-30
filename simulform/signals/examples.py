"""Self-contained experiment templates for interactive and batch analysis."""

from __future__ import annotations

from .circuit import Analysis, Experiment, Stimulus

EXAMPLES = {
    "step": "RC 充电",
    "lowpass": "低通扫频",
    "divider": "直流分压",
    "discharge": "RC 放电",
    "sine": "正弦",
    "square": "方波",
    "triangle": "三角波",
    "pulse": "单脉冲",
    "pwl": "任意采样",
    "dc": "直流源",
    "rlc": "RLC 振铃",
    "diode": "二极管钳位",
    "opamp": "运放与传感器",
    "mos": "MOS 管开关",
}
RC = "V1 IN 0 @source\nR1 IN OUT 1k\nC1 OUT 0 1u"
RC_PROBES = ["V(IN)", "V(OUT)", "I(R1)"]


def example(key):
    title = EXAMPLES[key]
    if key == "divider":
        return Experiment(
            title,
            "V1 IN 0 @source\nR1 IN OUT 1k\nR2 OUT 0 1k",
            ["V(IN)", "V(OUT)", "I(R2)", "I(V1)"],
            Analysis("op"),
            Stimulus("dc", high=5),
        )
    if key in ("step", "lowpass", "discharge"):
        return Experiment(
            title,
            RC,
            RC_PROBES[:2] if key == "lowpass" else RC_PROBES[:],
            Analysis("ac" if key == "lowpass" else "tran"),
            Stimulus(
                "step", low=3.3 if key == "discharge" else 0.0, high=0.0 if key == "discharge" else 3.3
            ),
        )
    if key == "rlc":
        return Experiment(
            title,
            "V1 IN 0 @source\nR1 IN A 4.7\nL1 A OUT 100u\nC1 OUT 0 100n",
            ["V(IN)", "V(OUT)", "I(L1)"],
            Analysis(duration=200e-6, step=100e-9),
            Stimulus("step", delay=10e-6),
        )
    if key == "diode":
        return Experiment(
            title,
            "V1 IN 0 @source\nR1 IN OUT 1k\nD1 OUT 0 DIO\n.model DIO D(IS=2n N=1.8 Rs=1 Cjo=4p)",
            ["V(IN)", "V(OUT)", "I(D1)"],
            source=Stimulus("sine", low=-3.0, high=3.0, delay=0),
            notes=["DIO 为演示硅二极管参数，未指定具体料号。"],
        )
    if key == "opamp":
        return Experiment(
            title,
            "V1 SENSOR 0 @source\nR1 SENSOR FILTER 1k\nC1 FILTER 0 100n\n"
            "E1 AMP 0 FILTER FB 100000\nR2 AMP FB 10k\nR3 FB 0 10k\nR4 AMP OUT 47\nC2 OUT 0 20p",
            ["V(SENSOR)", "V(FILTER)", "V(OUT)", "I(R4)"],
            source=Stimulus("sine", low=0.3, high=1.5, hz=1000, delay=0),
            notes=["理想受控电压源模拟开环增益 100000。未建模饱和、输入偏置或压摆率。"],
        )
    if key == "mos":
        return Experiment(
            title,
            "V1 PWM 0 @source\nV2 VDD 0 12\nRG PWM G 47\nCG G 0 1n\n"
            "RL VDD D 10\nM1 D G 0 0 NCH W=1m L=1u\n.model NCH NMOS(level=1 Vto=2 kp=10m lambda=0.01)",
            ["V(PWM)", "V(G)", "V(D)", "I(M1)"],
            Analysis(duration=200e-6, step=50e-9),
            Stimulus("square", high=5, hz=20000, duty=35.0, delay=1e-6, edge=5e-9),
            notes=["一级 MOS 模型与集中门电容。请以实际模型复核开关损耗。"],
        )
    return Experiment(
        title,
        "V1 IN 0 @source\nR1 IN 0 1k",
        ["V(IN)", "I(R1)"],
        Analysis(duration=0.004, step=1.0e-6),
        Stimulus(
            key,
            low=-1.0 if key in ("sine", "triangle") else 0.0,
            high=1.0 if key in ("sine", "triangle") else 3.3,
            hz=1000,
            duty=33.0,
            delay=0.001 if key == "pulse" else 0.0,
            edge=1e-7,
            width=0.0005,
            samples=[
                (0, 0),
                (0.0005, 1.5),
                (0.001, 0.4),
                (0.00125, 3.0),
                (0.002, 2.0),
                (0.003, 0.5),
                (0.004, 0.0),
            ],
        ),
    )
