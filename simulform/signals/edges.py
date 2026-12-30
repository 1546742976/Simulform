"""Waveform generation for switching and protocol fixtures."""

from __future__ import annotations

import numpy as np

from ..board import DesignError
from .capture import crossings
from .waves import fmt


def changes(bits, start, period):
    prev = None
    for i, bit in enumerate(bits):
        if bit != prev:
            yield start + i * period, bit
            prev = bit


def edges(initial, events, tr):
    """Piecewise linear edges with a known start, no overlaps or zero-duration jumps."""
    if tr <= 0:
        raise DesignError("边沿时间应为正数")
    t = [0.0]
    y = [initial]
    for when, v in sorted(events, key=lambda pair: pair[0]):
        if v == y[-1]:
            continue
        if when < t[-1] - 1.0e-15:
            raise DesignError("相邻边沿重叠，请缩短边沿或降低速率")
        if when > t[-1] + 1e-15:
            t.append(when)
            y.append(y[-1])
        t.append(when + tr)
        y.append(v)
    if len(t) == 1:
        return fmt(initial)
    return "PWL(" + " ".join(fmt(a) + " " + fmt(b) for a, b in zip(t, y, strict=True)) + ")"


def interp(c, key, time):
    return np.interp(time, c.x, c.values[key])


def logic(v, lo, hi):
    if v >= hi:
        return 1
    if v <= lo:
        return 0
    return None


def edges_at(c, key, threshold, up=True):
    return crossings(c.x, c.values[key], threshold, up)


def timings(c, key, lo, hi):
    """Time until the previous valid level, and until it leaves that valid region."""
    return np.unique(
        np.concatenate([edges_at(c, key, cut, edge) for cut in (lo, hi) for edge in (True, False)])
    )


def stable_window(t, when, start, stop):
    before = np.searchsorted(t, when, side="right")
    return (when - (t[before - 1] if before else start), (t[before] if before < len(t) else stop) - when)


def pulses(c, key, level, positive=True):
    starts = edges_at(c, key, level, positive)
    ends = edges_at(c, key, level, not positive)
    if not len(starts) or not len(ends):
        return []
    idx = np.searchsorted(ends, starts)
    return [float(ends[j] - a) for j, a in zip(idx, starts, strict=True) if j < len(ends)]


def slew(c, key, low, high, up=True):
    a, b = (low, high) if up else (high, low)
    start = edges_at(c, key, a, up)
    end = edges_at(c, key, b, up)
    turn = edges_at(c, key, a, not up)
    if not len(start) or not len(end):
        return []
    out = []
    for i, t in enumerate(start):
        j = np.searchsorted(end, t)
        k = np.searchsorted(turn, t)
        if (
            j < len(end)
            and (k >= len(turn) or end[j] < turn[k])
            and (i == len(start) - 1 or end[j] < start[i + 1])
        ):
            out.append(float(end[j] - t))
    return out


def mark(value):
    return "通过" if value else "未通过"


def ensure_samples(c, sample):
    if not c.x[0] <= sample <= c.x[-1]:
        raise DesignError("接收采样超出分析时间，请检查速率或传播时间")
