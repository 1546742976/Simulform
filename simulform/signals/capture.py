"""Sampled results with physical units, interpolated threshold events and offline export."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..board import DesignError
from ..project import atomic_write, write_json


def crossings(t, x, threshold, rising=True):
    """Times of rising (or falling) crossings. A flat sample on the threshold is counted once."""
    a, b = x[:-1], x[1:]
    mask = ((a < threshold) & (b >= threshold)) if rising else ((a > threshold) & (b <= threshold))
    f = (threshold - a[mask]) / (b[mask] - a[mask])
    return t[:-1][mask] + np.diff(t)[mask] * f


def uniform_metrics(t, x, threshold=None):
    """Exact piecewise-linear mean and RMS, even on adaptive SPICE time grids."""
    lo, hi = float(x.min()), float(x.max())
    info = dict(
        min=lo,
        max=hi,
        peak=max(abs(lo), abs(hi)),
        pp=hi - lo,
        mean=lo,
        rms=abs(lo),
        frequency_hz=None,
        duty_pct=None,
        rise_s=None,
        fall_s=None,
        threshold=threshold,
    )
    if len(t) < 2 or hi - lo < max(1.0e-15, abs(hi) * 1.0e-12):
        return info
    a, b = x[:-1], x[1:]
    weights = np.diff(t) / (t[-1] - t[0])
    info["mean"] = float(weights @ ((a + b) * 0.5))
    info["rms"] = math.sqrt(max(0, float(weights @ ((a * a + a * b + b * b) / 3))))
    cut = (lo + hi) * 0.5 if threshold is None else threshold
    info["threshold"] = float(cut)
    rising = crossings(t, x, cut)
    falling = crossings(t, x, cut, False)
    if max(len(rising), len(falling)) > 1:
        periods = np.diff(rising) if len(rising) >= len(falling) else np.diff(falling)
        info["frequency_hz"] = float(1 / np.median(periods))
    # Average complete cycles when available so a partial last cycle cannot skew duty.
    if len(rising) > 1 and len(falling):
        idx = np.searchsorted(falling, rising[:-1])
        valid = idx < len(falling)
        j = np.nonzero(valid)[0]
        j = j[falling[idx[j]] < rising[j + 1]]
        if len(j):
            info["duty_pct"] = float(
                100 * np.median((falling[idx[j]] - rising[j]) / (rising[j + 1] - rising[j]))
            )
    if info["duty_pct"] is None:
        frac = (a > cut).astype(float)
        mask = (a > cut) != (b > cut)
        frac[mask] = (np.maximum(a[mask], b[mask]) - cut) / np.abs(b[mask] - a[mask])
        info["duty_pct"] = float(100 * (weights @ frac))
    for up, key in [(True, "rise_s"), (False, "fall_s")]:
        lev1, lev2 = (0.1, 0.9) if up else (0.9, 0.1)
        start = crossings(t, x, lo + (hi - lo) * lev1, up)
        end = crossings(t, x, lo + (hi - lo) * lev2, up)
        j = np.searchsorted(end, start)
        valid = j < len(end)
        if valid.any():
            info[key] = float(np.median(end[j[valid]] - start[valid]))
    return info


def bode_metrics(freq, response, *, network=False):
    mag = np.abs(response)
    db = 20 * np.log10(np.maximum(mag, 1e-18))
    peak = int(np.argmax(mag))
    if network:
        # A reflection null or a passband notch is not a low-pass corner.
        minimum = int(np.argmin(mag))
        return dict(
            min_db=float(db[minimum]) if mag[minimum] else None,
            min_hz=float(freq[minimum]),
            max_db=float(db[peak]) if mag[peak] else None,
            peak_hz=float(freq[peak]),
        )
    level = db[0] - 10 * math.log10(2)
    cut = crossings(np.log10(freq), db, level, False)
    return dict(
        first_db=float(db[0]),
        max_db=float(db[peak]),
        peak_hz=float(freq[peak]),
        minus_3db_hz=float(10 ** cut[0]) if len(cut) else None,
    )


@dataclass
class Capture:
    axis: str
    x: np.ndarray
    values: dict[str, np.ndarray]
    units: dict[str, str]
    info: dict = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    reference: Capture | None = None

    def __post_init__(self):
        self.x = np.asarray(self.x, dtype=float)
        if self.axis not in ("time", "frequency", "point", "angle", "sweep"):
            raise DesignError("未知分析坐标")
        if self.x.ndim != 1 or not len(self.x) or not np.isfinite(self.x).all():
            raise DesignError("分析坐标无效")
        if self.axis == "frequency" and self.x[0] <= 0:
            raise DesignError("频率必须为正")
        if np.any(np.diff(self.x) <= 0):
            raise DesignError("横坐标必须严格递增")
        if not self.values or set(self.values) != set(self.units):
            raise DesignError("没有有效测点或单位不匹配")
        for k, x in self.values.items():
            a = np.asarray(x)
            if a.shape != self.x.shape or not np.all(np.isfinite(a)):
                raise DesignError(f"{k} 含无效采样值")
            self.values[k] = a.astype(complex if np.iscomplexobj(a) else float, copy=False)

    @property
    def x_unit(self):
        return {
            "time": "s",
            "frequency": "Hz",
            "point": "",
            "angle": "°",
            "sweep": self.info.get("x_unit", ""),
        }[self.axis]

    def stats(self):
        if self.axis == "frequency":
            return {k: bode_metrics(self.x, v, network="rf" in self.info) for k, v in self.values.items()}
        if self.axis == "time":
            return {k: uniform_metrics(self.x, v) for k, v in self.values.items()}
        return {
            k: dict(value=float(v[0]), min=float(v.min()), max=float(v.max()))
            for k, v in self.values.items()
        }

    def phase_degrees(self, name):
        """Unwrap before plotting, cursor interpolation and sweep alignment.

        Preserve whole turns of an explicitly moved reference plane or
        a known simulated line delay. Raw samples and CSV angles stay in
        their original representation.
        """
        signal = self.values[name]
        rf = self.info.get("rf", {})
        flight = rf.get("phase_delay_s", {}).get(name, 0.0)
        if not np.any(signal):
            # A zero channel has no phase. Avoid ±180° signed-zero artifacts.
            return np.zeros_like(self.x)
        if flight:
            linear = 2 * np.pi * flight * self.x
            residual = np.angle(signal * np.exp(1j * linear))
            residual[0] = rf.get("phase_anchor_rad", {}).get(name, residual[0])
            return np.rad2deg(np.unwrap(residual) - linear)
        return np.rad2deg(np.unwrap(np.angle(signal)))

    def channels(self):
        if self.axis != "frequency":
            return {k: (x, self.units[k]) for k, x in self.values.items()}
        out = {}
        for k, x in self.values.items():
            out[k + " 幅值"] = (20 * np.log10(np.maximum(np.abs(x), 1e-18)), "dB")
        for k in self.values:
            out[k + " 相位"] = (self.phase_degrees(k), "°")
        return out

    def export(self, folder):
        from ..results import write_rows

        root = Path(folder)
        root.mkdir(parents=True, exist_ok=True)
        import platform

        from .. import __version__

        stats = self.stats()
        meta = dict(
            axis=self.axis,
            x_unit=self.x_unit,
            samples=len(self.x),
            units=self.units,
            info=self.info,
            metrics=stats,
            platform=platform.platform(),
            version=__version__,
        )
        names = [self.axis + ("_" + self.x_unit if self.x_unit else "")]
        arrays = [self.x]
        for name, signal in self.values.items():
            unit = self.units[name]
            if np.iscomplexobj(signal):
                names.extend([f"{name} real {unit}", f"{name} imag {unit}", name + " dB", name + " deg"])
                arrays.extend(
                    [
                        signal.real,
                        signal.imag,
                        20 * np.log10(np.maximum(np.abs(signal), 1e-18)),
                        np.angle(signal, deg=True),
                    ]
                )
            else:
                names.append(f"{name} {unit}")
                arrays.append(signal)
        with (root / "waveforms.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["'" + s if s.startswith(("=", "+", "-", "@")) else s for s in names])
            writer.writerows(zip(*arrays, strict=True))
        if self.reference:
            r = self.reference
            unit = self.info["comparison"]["unit"]
            with (root / "comparison.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["time_s", "simulated_" + unit, "reference_" + unit, "difference_" + unit])
                writer.writerows(zip(r.x, *r.values.values(), strict=True))
        if self.events:
            keys = list(dict.fromkeys(key for row in self.events for key in row))
            write_rows(root / "events.csv", [{k: r.get(k, "") for k in keys} for r in self.events])
        if "spice" in self.info:
            atomic_write(root / "solver.cir", self.info["spice"].encode("ascii"))
        write_json(root / "capture.json", meta)
        write_rows(
            root / "metrics.csv", [dict(channel=k, unit=self.units[k], **v) for k, v in stats.items()]
        )
        entry = root / "signals.html"
        from .report import render
        from .supplements import additional

        atomic_write(entry, render(self, additional(self, root)).encode("utf8"))
        return entry
