"""Source specifications, engineering notation and measured PWL input."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..board import DesignError
from ..scenario import bounded

PREFIX = {
    "": 1.0,
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}
NUMBER = re.compile(r"([+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*([a-zA-ZΩµμ]*)")
SOURCES = {
    "dc": "直流",
    "step": "阶跃",
    "sine": "正弦",
    "square": "方波",
    "triangle": "三角波",
    "pulse": "单脉冲",
    "pwl": "任意采样",
}


def number(text):
    """Strict SPICE multipliers. M is milli in SPICE, use meg for megohms."""
    s = str(text).strip()
    m = NUMBER.fullmatch(s)
    if not m:
        raise DesignError("数值格式无效 " + s[:65])
    unit = m[2].replace("µ", "u").replace("μ", "u")
    if unit in ("F", "A", "V", "H", "Hz", "s", "Ω", "Ohm", "ohm", "W"):
        scale = 1.0
    else:
        token = unit.lower()
        part = "meg" if token.startswith("meg") else token[:1]
        if part not in PREFIX or token[len(part) :] not in (
            "",
            "f",
            "a",
            "v",
            "h",
            "hz",
            "s",
            "ω",
            "ohm",
            "w",
        ):
            raise DesignError("单位或倍率无法识别 " + s[:65])
        scale = PREFIX[part]
    value = float(m[1]) * scale
    if not math.isfinite(value) or abs(value) > 1e30:
        raise DesignError("数值越界 " + s[:65])
    return value


# SI labels on lab inputs are different from suffixes inside a SPICE deck.
# Use powers of ten so exact units (e.g. 35 µm in a µm box) round-trip.
_SCALED = {"mm": ("m", -3), "µm": ("m", -6), "nΩ·m": ("Ω·m", -9), "mW": ("W", -3)}
_PREFIXABLE = {"Hz", "s", "F", "H", "A", "V", "Ω", "m", "m/s", "bit/s", "Bd", "Ω/m", "W", "Ω·m"}
_QUANTITY = re.compile(r"([+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*(\S*)")


def quantity(text, unit):
    """Parse SI quantities into the indicated field unit, keeping bare SPICE multipliers."""
    s = str(text).strip()
    parts = _QUANTITY.fullmatch(s)
    if not parts:
        raise DesignError("数值格式无效 " + s[:65])
    digits, suffix = parts.groups()
    suffix = re.sub("ohms?", "Ω", suffix.replace("μ", "µ"), flags=re.IGNORECASE)
    suffix = suffix.replace("bps", "bit/s").replace("Ω*m", "Ω·m")
    if not suffix or suffix == unit:
        return number(digits)
    root, power = _SCALED.get(unit, (unit, 0))
    for symbol in ("V", "A") if unit in ("V/A", "A/V") else (root,):
        if symbol not in _PREFIXABLE or not suffix.lower().endswith(symbol.lower()):
            continue
        prefix = suffix[: -len(symbol)]
        if not prefix and suffix == "f":
            break  # bare f is femto, a farad is F
        if prefix == "M":
            prefix = "meg"
        prefix = prefix.lower().replace("µ", "u")
        if prefix in PREFIX:
            return float(digits) * 10 ** (round(math.log10(PREFIX[prefix])) - power)
    if suffix != "F" and suffix.lower().replace("µ", "u") in PREFIX:
        return number(s)
    expected = "，需要 " + unit if unit else "，请填写数值"
    raise DesignError("单位或倍率无法识别 " + s[:65] + expected)


def fmt(x):
    return f"{number(x):.15g}"


def samples_csv(path):
    path = Path(path)
    if path.stat().st_size > 8_000_000:
        raise DesignError("波形文件超过 8 MB")
    samples = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        data = csv.reader(f)
        scale = 1.0
        gain = 1.0
        for n, row in enumerate(data, 1):
            if not row or row[0].startswith("#"):
                continue
            if len(row) != 2:
                raise DesignError(f"CSV 第 {n} 行需要两列，时间和电压")
            key = row[0].strip().lower().replace("µ", "u").replace("μ", "u")
            if not samples and key in ("time_s", "time_ms", "time_us", "time_ns", "time", "时间"):
                scale = {"time_ms": 1e-3, "time_us": 1e-6, "time_ns": 1e-9}.get(key, 1.0)
                label = row[1].strip().lower()
                if label not in (
                    "value",
                    "voltage",
                    "v",
                    "mv",
                    "voltage_v",
                    "voltage_mv",
                    "电压",
                    "电压_v",
                ):
                    raise DesignError("第二列标题应为 V 或 mV")
                gain = 0.001 if label.endswith("mv") else 1.0
                continue
            samples.append((number(row[0]) * scale, number(row[1]) * gain))
            if len(samples) > 50000:
                raise DesignError("采样点超过 50000 个，请缩短区间")
    return points(samples)


def points(values):
    if not isinstance(values, (tuple, list)) or not 2 <= len(values) <= 50000:
        raise DesignError("任意波形需要 2 至 50000 对时间和电压值")
    out = []
    for row in values:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            raise DesignError("每个波形采样点需要时间和值")
        t, v = map(number, row)
        if t < 0 or (out and t <= out[-1][0]):
            raise DesignError("波形时间必须非负且严格递增")
        out.append((t, v))
    return out


@dataclass
class Stimulus:
    wave: str = "step"
    low: float = 0.0
    high: float = 3.3
    hz: float = 1000.0
    duty: float = 50.0
    delay: float = 1e-6
    edge: float = 1e-9
    width: float = 0.001
    phase: float = 0.0
    ac: float = 1.0
    samples: list = field(default_factory=list)

    def encode(self, stop):
        if self.wave not in SOURCES:
            raise DesignError("波形类型无效")
        lo = bounded(self.low, "低电平", -1e9, 1e9)
        hi = bounded(self.high, "高电平", -1e9, 1e9)
        bounded(self.ac, "小信号幅度", 0, 1e9)
        delay = bounded(self.delay, "延迟 s", 0.0, 1e9)
        edge = bounded(self.edge, "边沿时间 s", 1e-15, 1e9)
        if self.wave in ("sine", "square", "triangle"):
            hz = bounded(self.hz, "频率 Hz", 1e-9, 1e14)
            if hz * stop > 50000:
                raise DesignError("仿真周期过多，缩短时长或降低频率")
            per = 1.0 / hz
        bias = lo
        function = ""
        values = []
        if self.wave == "dc":
            bias = hi
        elif self.wave == "sine":
            bias = (hi + lo) * 0.5
            function = "SIN"
            values = [bias, (hi - lo) * 0.5, hz, delay, 0.0, self.phase]
        elif self.wave == "pwl":
            pts = points(self.samples)
            bias = pts[0][1]
            function = "PWL"
            values = [x for row in pts for x in row]
        elif self.wave == "triangle":
            # Older ngspice releases replace an explicit zero PULSE plateau
            # with the entire stop time. Keep true half-period linear ramps.
            function = "PWL"
            count = max(1, math.ceil(2 * (stop - delay) / per))
            for i in range(count + 1):
                values.extend((delay + i * 0.5 * per, hi if i % 2 else lo))
        else:
            function = "PULSE"
            if self.wave == "square":
                fraction = bounded(self.duty, "占空比 %", 0.001, 99.999) / 100
                width = fraction * per - edge
                if width <= 0 or per - width - 2 * edge <= 0:
                    raise DesignError("边沿时间过长，无法达到指定占空比")
            else:
                width = (
                    2 * stop + edge if self.wave == "step" else bounded(self.width, "脉宽 s", 1e-15, 1e9)
                )
                per = 2 * (stop + width + 2 * edge)
            values = [lo, hi, delay, edge, edge, width, per]
        return source_text(bias, self.ac, function, values)


def source_text(dc, ac, kind, args):
    text = "DC " + fmt(dc) + " AC " + fmt(ac)
    if kind:
        if kind not in ("PULSE", "PWL", "SIN"):
            raise DesignError("仅支持 PULSE、PWL、SIN")
        chunks = [" ".join(fmt(v) for v in args[i : i + 12]) for i in range(0, len(args), 12)]
        text += " " + kind + "(" + "\n+ ".join(chunks) + ")"
    return text
