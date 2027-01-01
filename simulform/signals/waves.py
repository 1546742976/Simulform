"""Source specifications, engineering notation and measured PWL input."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from ..board import DesignError
from ..scenario import bounded

_POWERS = {"": 0, "t": 12, "g": 9, "meg": 6, "k": 3, "m": -3, "u": -6, "n": -9, "p": -12, "f": -15}
PREFIX = {key: float(f"1e{power}") for key, power in _POWERS.items()}
# Consume the whole decimal once, even when an invalid suffix follows a long input.
_DIGITS = r"((?>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?))\s*"
NUMBER = re.compile(_DIGITS + r"([a-zA-ZΩµμ]*)")
SOURCES = {
    "dc": "直流",
    "step": "阶跃",
    "sine": "正弦",
    "square": "方波",
    "triangle": "三角波",
    "pulse": "单脉冲",
    "pwl": "任意采样",
}


def _scaled(digits, power, text):
    """Combine decimal exponents before the only conversion to binary floating point."""
    if power:
        mantissa, _, exponent = digits.lower().partition("e")
        if exponent:
            # Ignore zero padding. An exponent with 20 significant digits exceeds
            # even the maximum possible string length, so no mantissa can offset it.
            magnitude = exponent.lstrip("+-0")
            if len(magnitude) > 19:
                if not mantissa.strip("+-0."):
                    return float(mantissa)
                raise DesignError("数值越界 " + text[:65])
            shift = int(magnitude or "0")
            power += -shift if exponent.startswith("-") else shift
        digits = f"{mantissa}e{power}"
    value = float(digits)
    if not math.isfinite(value) or abs(value) > 1e30:
        raise DesignError("数值越界 " + text[:65])
    if value == 0 and digits.lower().partition("e")[0].strip("+-0."):
        raise DesignError("数值过小 " + text[:65])
    return value


def number(text):
    """Strict SPICE multipliers. M is milli in SPICE, use meg for megohms."""
    s = str(text).strip()
    m = NUMBER.fullmatch(s)
    if not m:
        raise DesignError("数值格式无效 " + s[:65])
    unit = m[2].replace("µ", "u").replace("μ", "u")
    if unit in ("F", "A", "V", "H", "Hz", "s", "Ω", "Ohm", "ohm", "W"):
        power = 0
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
        power = _POWERS[part]
    return _scaled(m[1], power, s)


# SI labels on lab inputs are different from suffixes inside a SPICE deck.
# Use powers of ten so exact units (e.g. 35 µm in a µm box) round-trip.
_SCALED = {"mm": ("m", -3), "µm": ("m", -6), "nΩ·m": ("Ω·m", -9), "mW": ("W", -3)}
_PREFIXABLE = {"Hz", "s", "F", "H", "A", "V", "Ω", "m", "m/s", "bit/s", "Bd", "Ω/m", "W", "Ω·m"}
_QUANTITY = re.compile(_DIGITS + r"(\S*)")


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
        return _scaled(digits, 0, s)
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
            return _scaled(digits, _POWERS[prefix] - power, s)
    if suffix != "F" and suffix.lower().replace("µ", "u") in PREFIX:
        return number(s)
    expected = "，需要 " + unit if unit else "，请填写数值"
    raise DesignError("单位或倍率无法识别 " + s[:65] + expected)


def fmt(x):
    """Keep distinct inputs distinct in editable text and SPICE decks."""
    return str(number(x)).removesuffix(".0")


def notation(value):
    """Shift the decimal point in the shortest round-trippable input string."""
    text = fmt(value)
    decimal = Decimal(text)
    power = decimal.adjusted() // 3 * 3
    if not power or power < -15 or power > 12:
        return text
    # Rebuilding the digits directly also avoids rounding by a caller's Decimal context.
    sign, digits, exponent = decimal.as_tuple()
    coefficient = format(Decimal((sign, digits, exponent - power)), "f")
    if "." in coefficient:
        coefficient = coefficient.rstrip("0").rstrip(".")
    suffix = {-15: "f", -12: "p", -9: "n", -6: "u", -3: "m", 3: "k", 6: "meg", 9: "G", 12: "T"}
    return coefficient + suffix[power]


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
