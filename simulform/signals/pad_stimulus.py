"""Validated pad stimuli and terminations, independent of the connecting circuit.

The preview and the transient source share the same PWL knots. Time is in
seconds, phase advances the waveform, and custom abscissas are cycle percent.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields

import numpy as np

from ..board import DesignError
from ..scenario import bounded
from .report import engineering
from .waves import fmt, source_text

SHAPES = {
    "dc": "直流",
    "sine": "正弦波",
    "square": "方波",
    "triangle": "三角波",
    "saw": "锯齿波",
    "custom": "自定义",
}
DRIVE_KINDS = {"voltage": "电压源", "current": "电流源"}
LOAD_KINDS = {
    "resistor": "电阻",
    "capacitor": "电容",
    "rc": "RC 并联",
    "rl": "RL 串联",
    "current": "恒流负载",
}
MAX_POINTS = 256
_MAX_KNOTS = 50_000


def _edge_text(seconds):
    # A very narrow duty cycle can cap an edge below the plot's zero threshold.
    return f"{seconds:.7g} s" if 0 < seconds < 1e-18 else engineering(seconds, "s", 7)


def _choice(value, options, label):
    if type(value) is not str or value not in options:
        raise DesignError(label + "无效")


def _number(value, label, low, high):
    # Do not accept strings (including unit suffixes), booleans or arbitrary
    # objects with custom numeric/string conversions at the netlist boundary.
    if type(value) not in (int, float):
        raise DesignError(label + "需要有限数值")
    return bounded(value, label, low, high)


class _Spec:
    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict) or not data.keys() <= {f.name for f in fields(cls)}:
            raise DesignError("焊盘配置应为只包含已知参数的对象")
        result = cls(**data)
        result.validate()
        return result

    def data(self):
        self.validate()
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class Drive(_Spec):
    shape: str = "square"
    frequency_hz: float = 100000.0
    amplitude: float = 3.3
    offset: float = 0.0
    duty_pct: float = 50.0
    phase_deg: float = 0.0
    edge_s: float = 1e-8
    resistance_ohm: float = 50.0
    points: tuple[tuple[float, float], ...] = ((0.0, 0.0), (50.0, 1.0), (100.0, 0.0))
    kind: str = "voltage"

    def __post_init__(self):
        # Detach even direct callers' mutable JSON lists before caching a drive.
        if isinstance(self.points, (list, tuple)) and len(self.points) <= MAX_POINTS:
            rows = tuple(
                tuple(p) if isinstance(p, (tuple, list)) and len(p) == 2 else p for p in self.points
            )
            object.__setattr__(self, "points", rows)

    def validate(self):
        _choice(self.shape, SHAPES, "信号波形")
        _choice(self.kind, DRIVE_KINDS, "信号源类型")
        _number(self.frequency_hz, "频率 Hz", 1e-3, 1e10)
        _number(self.amplitude, "幅值", 0, 1e6)
        _number(self.offset, "偏置", -1e6, 1e6)
        _number(self.duty_pct, "占空比 %", 0, 100)
        _number(self.phase_deg, "相位 °", -360000, 360000)
        _number(self.edge_s, "边沿时间 s", 1e-15, 1e3)
        _number(self.resistance_ohm, "源电阻 Ω", 1e-6, 1e12)
        if not isinstance(self.points, tuple) or not 2 <= len(self.points) <= MAX_POINTS:
            raise DesignError(f"自定义波形需要 2 至 {MAX_POINTS} 个点")
        previous = -1
        for row in self.points:
            if not isinstance(row, tuple) or len(row) != 2:
                raise DesignError("每个自定义点需要周期位置和相对幅值")
            pos = _number(row[0], "周期位置 %", 0, 100)
            _number(row[1], "相对幅值", 0, 1)
            if pos <= previous:
                raise DesignError("自定义波形的周期位置必须严格递增")
            previous = pos
        if self.points[0][0] != 0 or self.points[-1][0] != 100:
            raise DesignError("自定义波形需要从 0% 开始，到 100% 结束")
        if self.shape not in ("dc", "sine") and self._constant() is None:
            # A valid saved source must resolve all knots in the four-cycle
            # board analysis, even at very low frequency or extreme duty.
            x = self._profile()[0]
            if np.any(np.diff((4 + x) / self.frequency_hz) <= 0):
                raise DesignError("边沿或自定义点间距过小，当前时间精度无法分辨")

    def data(self):
        return {**super().data(), "points": [list(row) for row in self.points]}

    def _constant(self):
        if self.shape == "dc" or self.amplitude == 0:
            return self.offset + self.amplitude
        if self.shape == "square" and self.duty_pct in (0, 100):
            return self.offset + (self.amplitude if self.duty_pct else 0)
        if self.shape == "custom" and len({y for _, y in self.points}) == 1:
            return self.offset + self.amplitude * self.points[0][1]
        return None

    @property
    def constant(self):
        return self._constant() is not None

    def _profile(self):
        """A closed piecewise-linear cycle with explicit, non-overlapping edges."""
        edge = self.edge_s * self.frequency_hz
        notes = []
        if self.shape == "square":
            duty = self.duty_pct / 100
            # The two 50% crossings lie at edge/2 and duty+edge/2.
            # Keep at least half of each interval for its flat level.
            width = min(edge, 0.5 * min(duty, 1 - duty))
            if width < edge:
                notes.append(
                    "为保留高低电平平台，上升和下降时间已限制为 "
                    + _edge_text(width / self.frequency_hz)
                    + "。"
                )
            x, y = [0, width, duty, duty + width, 1], [0, 1, 1, 0, 0]
        elif self.shape == "triangle":
            x, y = [0, 0.5, 1], [0, 1, 0]
        elif self.shape == "saw":
            width = min(edge, 0.1)
            if width < edge:
                notes.append("锯齿波的回扫时间已限制为周期的 10%。")
            x, y = [0, 1 - width, 1], [0, 1, 0]
        else:
            x = [p / 100 for p, _ in self.points]
            y = [v for _, v in self.points]
            if y[-1] != y[0]:
                # Keep all interior control points and leave the final segment
                # at least 90% of its original duration before the reset.
                width = min(edge, 0.1 * (1 - x[-2]))
                x[-1] -= width
                x.append(1)
                y.append(y[0])
                notes.append(
                    "自定义首尾值不同，末点提前 "
                    + _edge_text(width / self.frequency_hz)
                    + "，随后线性回到首点。"
                )
        return np.array(x), self.offset + self.amplitude * np.array(y, dtype=float), tuple(notes)

    def notes(self) -> tuple[str, ...]:
        self.validate()
        if self.shape == "square" and self.duty_pct in (0, 100):
            return (f"方波占空比为 {self.duty_pct:g}%，输出为恒定电平。",)
        if self._constant() is not None or self.shape == "sine":
            return ()
        return self._profile()[2]

    def _knots(self, start, stop):
        """Tile one cycle, omitting each duplicate seam. Include bracketing knots."""
        x, y, _ = self._profile()
        phase = self.phase_deg % 360 / 360
        first = math.floor(start * self.frequency_hz + phase)
        last = math.floor(stop * self.frequency_hz + phase)
        count = last - first + 1
        if count * (len(x) - 1) + 2 > _MAX_KNOTS:
            raise DesignError("周期波形展开超过 50000 个点，请缩短时长或减少自定义点")
        cycles = np.arange(count, dtype=float) + first - phase
        times = np.r_[(cycles[:, None] + x[:-1]).ravel(), last + 1 - phase] / self.frequency_hz
        if np.any(np.diff(times) <= 0):
            raise DesignError("边沿或自定义点间距过小，当前时间精度无法分辨")
        return times, np.r_[np.tile(y[:-1], count), y[0]]

    def preview_times(self, duration_s: float, count: int = 512) -> np.ndarray:
        """Keep narrow pulses and custom vertices visible between uniform samples."""
        self.validate()
        stop = _number(duration_s, "预览时长 s", 1e-15, 1e7)
        if type(count) is not int or not 2 <= count <= _MAX_KNOTS:
            raise DesignError("预览网格需要 2 至 50000 个采样点")
        uniform = np.linspace(0, stop, count)
        if self.shape == "sine" or self._constant() is not None:
            return uniform
        knots, _ = self._knots(0, stop)
        return np.union1d(uniform, knots[(knots > 0) & (knots < stop)])

    def samples(self, times) -> np.ndarray:
        self.validate()
        try:
            t = np.asarray(times)
            if t.ndim != 1 or t.dtype.kind not in "fiu":
                raise ValueError
            t = t.astype(float, copy=False)
        except (TypeError, ValueError, OverflowError) as e:
            raise DesignError("预览时间需要一维数值序列") from e
        if not len(t):
            return t.copy()
        if not np.isfinite(t).all() or np.abs(t).max() > 1e7:
            raise DesignError("预览时间应在 ±1e7 s 内")
        if (level := self._constant()) is not None:
            return np.full_like(t, level)
        if self.shape == "sine":
            angle = 2 * np.pi * self.frequency_hz * t + np.deg2rad(self.phase_deg % 360)
            return self.offset + self.amplitude * np.sin(angle)
        # A sparse query can span many periods. Fold those samples directly
        # instead of expanding every intervening cycle into a source card.
        if np.ptp(t) * self.frequency_hz > _MAX_KNOTS // MAX_POINTS - 2:
            x, y, _ = self._profile()
            return np.interp((t * self.frequency_hz + self.phase_deg % 360 / 360) % 1, x, y)
        return np.interp(t, *self._knots(float(t.min()), float(t.max())))

    def spice(self, duration_s: float) -> str:
        """Compile only a numeric source specification for a fixed V/I source card."""
        self.validate()
        stop = _number(duration_s, "仿真时长 s", 1e-15, 1e7)
        if (level := self._constant()) is not None:
            return source_text(level, 0, "", [])
        if self.shape == "sine":
            if stop * self.frequency_hz > 50000:
                raise DesignError("仿真周期过多，请缩短分析时长")
            phase = self.phase_deg % 360
            bias = self.offset + self.amplitude * math.sin(math.radians(phase))
            return source_text(
                bias, 0, "SIN", [self.offset, self.amplitude, self.frequency_hz, 0, 0, phase]
            )
        times, values = self._knots(0, stop)
        interior = (times > 0) & (times < stop)
        a, b = np.interp([0, stop], times, values)
        pairs = np.column_stack((times[interior], values[interior]))
        return source_text(a, 0, "PWL", [0, a, *pairs.ravel(), stop, b])

    def summary(self) -> str:
        self.validate()
        unit = "V" if self.kind == "voltage" else "A"
        if (level := self._constant()) is not None:
            return "直流 " + engineering(level, unit)
        parts = [
            SHAPES[self.shape],
            engineering(self.frequency_hz, "Hz"),
            engineering(self.amplitude, unit),
        ]
        if self.shape == "square":
            parts.append(fmt(self.duty_pct) + "%")
        if self.offset:
            parts.append("偏置 " + engineering(self.offset, unit))
        return " · ".join(parts)


@dataclass(frozen=True)
class Load(_Spec):
    kind: str = "resistor"
    resistance_ohm: float = 1000.0
    capacitance_f: float = 1e-10
    inductance_h: float = 1e-5
    current_a: float = 0.001

    def validate(self):
        _choice(self.kind, LOAD_KINDS, "负载类型")
        _number(self.resistance_ohm, "负载电阻 Ω", 1e-6, 1e12)
        _number(self.capacitance_f, "负载电容 F", 1e-15, 1e3)
        _number(self.inductance_h, "负载电感 H", 1e-15, 1e6)
        _number(self.current_a, "恒流负载 A", 0, 1e6)

    def summary(self) -> str:
        self.validate()
        parts = [LOAD_KINDS[self.kind]]
        if self.kind in ("resistor", "rc", "rl"):
            parts.append(engineering(self.resistance_ohm, "Ω"))
        if self.kind in ("capacitor", "rc"):
            parts.append(engineering(self.capacitance_f, "F"))
        if self.kind == "rl":
            parts.append(engineering(self.inductance_h, "H"))
        if self.kind == "current":
            parts.append(engineering(self.current_a, "A"))
        return " · ".join(parts)
