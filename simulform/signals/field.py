"""Quasi-static transmission-line cross-sections. SI per metre, ratios in shared length units."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import splu

from ..board import DesignError

C0 = 299792458.0
EPS0 = 8.8541878128e-12
ETA0 = 1.0 / (C0 * EPS0)


@dataclass(frozen=True)
class Mode:
    impedance: float
    er_eff: float
    c_f_m: float
    l_h_m: float
    velocity: float


@dataclass(frozen=True)
class Section:
    even: Mode
    odd: Mode
    coupled: bool
    cells: int

    @property
    def zdiff(self):
        return 2 * self.odd.impedance

    @property
    def common(self):
        return 0.5 * self.even.impedance


def modal(c, c_air):
    if c_air <= 0 or c <= 0:
        raise DesignError("截面场求解未得到正电容")
    er = c / c_air
    v = C0 / math.sqrt(er)
    l = 1.0 / (C0 * C0 * c_air)
    return Mode(math.sqrt(l / c), er, c, l, v)


def microstrip(width, h, t, er):
    """Hammerstad–Jensen with the strip thickness correction. Does not model solder mask."""
    if min(width, h) <= 0 or t < 0 or not 1 <= er <= 120:
        raise DesignError("微带线需要正线宽、正介质厚度和有效介电常数")
    u = width / h
    t = t / h
    delta = t / math.pi * math.log1p(4 * math.e / t * math.tanh(math.sqrt(6.517 * u)) ** 2) if t else 0.0
    u1 = u + delta
    u2 = u + 0.5 * delta * (1 + 1.0 / math.cosh(math.sqrt(er - 1)))

    def z_air(w):
        f = 6 + (2 * math.pi - 6) * math.exp(-((30.666 / w) ** 0.7528))
        return ETA0 / (2 * math.pi) * math.log(f / w + math.sqrt(1 + (2 / w) ** 2))

    a = (
        1
        + math.log((u2**4 + (u2 / 52.0) ** 2) / (u2**4 + 0.432)) / 49
        + math.log1p((u2 / 18.1) ** 3) / 18.7
    )
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    effective = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u2) ** (-a * b)
    z1 = z_air(u1)
    z = z_air(u2) / math.sqrt(effective)
    effective = (z1 / z) ** 2
    v = C0 / math.sqrt(effective)
    return Mode(z, effective, 1.0 / (v * z), z / v, v)


def span(a, b, n):
    """Cosine-spaced nodes resolve both metal edges at the dielectric interface."""
    j = np.arange(n + 1)
    return a + (b - a) * 0.5 * (1.0 - np.cos(np.pi * j / n))


def outward(distance, count, first):
    return np.r_[0.0, np.geomspace(min(first, distance * 0.03), distance, count)]


def conductance(x, y, er, upper):
    """Node-centred flux stencil from a rectangular cell's four half faces."""
    ny, nx = len(y), len(x)
    idx = np.arange(nx * ny).reshape(ny, nx)
    dx = np.diff(x)
    dy = np.diff(y)
    # There is a grid row exactly at the air/dielectric interface.
    eps = (
        np.where((y[1:] + y[:-1]) * 0.5 <= 1.0 + 1.0e-12, er, 1.0)
        if upper is None
        else np.full(len(dy), er)
    )
    weights = dy * eps
    gx = (np.r_[0.0, weights] + np.r_[weights, 0.0])[:, None] / (2 * dx)
    gy = (np.r_[0.0, dx] + np.r_[dx, 0.0])[None, :] * (eps / dy)[:, None] * 0.5
    p = np.r_[idx[:, :-1].ravel(), idx[:-1].ravel()]
    q = np.r_[idx[:, 1:].ravel(), idx[1:].ravel()]
    g = np.r_[gx.ravel(), gy.ravel()]
    return coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[p, q, p, q], np.r_[p, q, q, p])), shape=(nx * ny,) * 2
    ).tocsc()


@lru_cache(maxsize=120)
def section(width, h, t, er, spacing=None, upper=None, resolution=22):
    """Two Dirichlet solves, with dielectric and in vacuum. Symmetric pair or single strip.

    h, t and optional upper gap, width and edge gap share any one length unit.
    An absent upper plane means air above the substrate. Other boundaries are insulating.
    """
    if not 6 <= resolution <= 60 or not 1 <= er <= 120 or min(h, width) <= 0 or t < 0:
        raise DesignError("截面参数越界")
    w = width / h
    thick = t / h
    gap = spacing / h if spacing is not None else None
    roof = upper / h if upper is not None else None
    if (
        not 1e-3 <= w <= 200
        or thick > 10
        or (gap is not None and not 1e-3 <= gap <= 200)
        or (roof is not None and not 1e-3 <= roof <= 200)
    ):
        raise DesignError("截面长宽比超出求解范围，请核对单位")
    windows = (
        [(-w * 0.5, w * 0.5)] if gap is None else [(-gap * 0.5 - w, -gap * 0.5), (gap * 0.5, gap * 0.5 + w)]
    )
    n = resolution
    first = 0.6 * min(1.0, w, gap if gap else 1.0) / n**2
    far = outward(24.0, n * 2, first)

    def count(q):
        return int(max(6, math.ceil(n * min(2.4, max(0.6, math.sqrt(q))))))

    pieces = [windows[0][0] - far[::-1], windows[-1][1] + far]
    for a, b in windows:
        pieces.append(span(a, b, count(w)))
    if gap is not None:
        pieces.append(span(-0.5 * gap, 0.5 * gap, count(gap)))
    x = np.unique(np.round(np.concatenate(pieces), 13))
    layers = [span(0.0, 1.0, n)]
    if thick:
        layers.append(span(1.0, 1.0 + thick, max(4, int(n * min(1.0, math.sqrt(thick))))))
    layers.append(
        1.0 + thick + (outward(24.0, 2 * n, first) if upper is None else span(0.0, roof, count(roof)))
    )
    y = np.unique(np.round(np.concatenate(layers), 13))
    xx, yy = np.meshgrid(x, y)
    xx = xx.ravel()
    yy = yy.ravel()
    fixed = yy == 0
    if roof is not None:
        fixed |= yy == y[-1]
    pin = np.zeros((len(xx), len(windows)))
    metal = (yy >= 1.0 - 1e-12) & (yy <= 1.0 + thick + 1e-12)
    for i, (a, b) in enumerate(windows):
        mask = metal & (xx >= a - 1e-12) & (xx <= b + 1e-12)
        pin[mask, i] = 1.0
        fixed |= mask

    def solve(k):
        matrix = conductance(x, y, k, roof)
        free = ~fixed
        v = pin.copy()
        factor = splu(matrix[free, :][:, free].tocsc())
        v[free] = factor.solve(-(matrix @ pin)[free])
        # Energy yields the Maxwell capacitance matrix (per unit length).
        return EPS0 * (v.T @ (matrix @ v))

    empty = solve(1.0)
    loaded = solve(er) if er != 1 else empty

    def modes(m):
        if len(m) == 1:
            return (float(m[0, 0]),) * 2
        diag = 0.5 * (m[0, 0] + m[1, 1])
        cross = 0.5 * (m[0, 1] + m[1, 0])
        return float(diag + cross), float(diag - cross)

    a, b = modes(empty)
    c, d = modes(loaded)
    return Section(modal(c, a), modal(d, b), gap is not None, (len(x) - 1) * (len(y) - 1))
