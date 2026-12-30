"""Steady, thickness-averaged electrothermal finite-volume model.

Conduction is in-plane. Convection is applied on both faces. Device power is
distributed over the component's pad envelope. The result is board temperature,
not a junction temperature or a 3-D airflow calculation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import shapely as sh
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import factorized
from scipy.spatial import cKDTree

from .board import DesignError
from .dc import solve_dc


@dataclass
class HeatMap:
    bounds: tuple[float, float, float, float]
    spacing: tuple[float, float]
    temp_c: np.ndarray
    ambient_c: float
    power_w: float
    dissipated_w: float
    balance_w: float
    residual_c: float

    @property
    def peak(self):
        row, col = np.unravel_index(np.nanargmax(self.temp_c), self.temp_c.shape)
        x0, y0, _, _ = self.bounds
        dx, dy = self.spacing
        return (float(x0 + dx * (col + 0.5)), float(y0 + dy * (row + 0.5)), float(self.temp_c[row, col]))

    def at(self, x, y):
        i = int(np.floor((y - self.bounds[1]) / self.spacing[1]))
        j = int(np.floor((x - self.bounds[0]) / self.spacing[0]))
        if not (0 <= i < self.temp_c.shape[0] and 0 <= j < self.temp_c.shape[1]):
            return math.nan
        return float(self.temp_c[i, j])


class Sheet:
    def __init__(self, board, settings, mat, planes):
        self.board = board
        self.bounds = board.outline.bounds
        self.ambient = settings.temperature_c
        x0, y0, x1, y1 = self.bounds
        nx, ny = (max(1, math.ceil(d / settings.thermal_mm)) for d in board.size)
        if nx * ny > 350000:
            raise DesignError("热网格过大，请增大热网格步长")
        dx, dy = self.spacing = ((x1 - x0) / nx, (y1 - y0) / ny)
        self.x, self.y = np.meshgrid(x0 + dx * (np.arange(nx) + 0.5), y0 + dy * (np.arange(ny) + 0.5))
        solid = board.outline.difference(sh.union_all(board.holes)) if board.holes else board.outline
        sh.prepare(solid)
        mask = self.mask = sh.intersects_xy(solid, self.x, self.y)
        if not np.any(mask):
            raise DesignError("热网格未包含板面，请减小热网格步长")
        self.count = n = int(mask.sum())
        self.ids = ids = np.full(mask.shape, -1, dtype=int)
        ids[mask] = np.arange(n)
        self.tree = cKDTree(np.column_stack([self.x[mask], self.y[mask]]))
        # Sum laminate and copper conductances in parallel. Harmonic averaging
        # between cells prevents a filled square from shorting its empty neighbor.
        k = np.full(mask.shape, mat.k_board * mat.thickness_mm * 0.001)
        for (_, layer), geom in planes.items():
            xlo, ylo, xhi, yhi = geom.bounds
            xs = slice(max(0, int((xlo - x0) / dx)), min(nx, math.ceil((xhi - x0) / dx)))
            ys = slice(max(0, int((ylo - y0) / dy)), min(ny, math.ceil((yhi - y0) / dy)))
            x, y = self.x[ys, xs], self.y[ys, xs]
            if not x.size:
                continue
            sh.prepare(geom)
            coverage = (
                sum(
                    sh.intersects_xy(geom, x + i * dx / 3, y + j * dy / 3).astype(float)
                    for i in (-1, 0, 1)
                    for j in (-1, 0, 1)
                )
                / 9
            )
            k[ys, xs] += coverage * mat.copper_um[layer] * 1.0e-6 * (mat.k_copper - mat.k_board)
        self.cell_area = dx * dy * 1.0e-6
        self.h = (mat.h_top + mat.h_bottom) * self.cell_area
        ii, jj, gg = [], [], []
        for axis, ratio in [(0, dx / dy), (1, dy / dx)]:
            a = np.take(ids, range(ids.shape[axis] - 1), axis)
            b = np.take(ids, range(1, ids.shape[axis]), axis)
            keep = (a >= 0) & (b >= 0)
            i, j = a[keep], b[keep]
            ka, kb = k[mask][i], k[mask][j]
            ii.append(i)
            jj.append(j)
            gg.append(ratio * 2 * ka * kb / (ka + kb))
        i, j, g = map(np.concatenate, (ii, jj, gg))
        m = coo_matrix((-g, (i, j)), shape=(n, n)).tocsr()
        m = m + m.T
        m.setdiag(self.h - np.asarray(m.sum(axis=1)).ravel())
        self.solve = factorized(m.tocsc())

    def indices(self, xy):
        if not len(xy):
            return np.empty(0, dtype=int)
        q = np.asarray(xy)
        ix = np.floor((q[:, 0] - self.bounds[0]) / self.spacing[0]).astype(int)
        iy = np.floor((q[:, 1] - self.bounds[1]) / self.spacing[1]).astype(int)
        ids = self.ids[np.clip(iy, 0, self.ids.shape[0] - 1), np.clip(ix, 0, self.ids.shape[1] - 1)]
        bad = ids < 0
        if np.any(bad):
            ids[bad] = self.tree.query(q[bad])[1]
        return ids

    def device_heat(self, heat):
        power = np.zeros(self.count)
        for device in heat:
            c = next(q for q in self.board.components if q.ref == device.ref)
            pads = [p.outer(self.board.terminal_layer(p)) for p in self.board.pads if p.ref == device.ref]
            pads = [q for q in pads if not q.is_empty]
            site = sh.union_all(pads).envelope if pads else sh.Point(c.pos)
            mask = sh.intersects_xy(site, self.x, self.y) & self.mask
            if mask.any():
                power[self.ids[mask]] += device.watts / mask.sum()
            else:
                if not self.board.outline.covers(sh.Point(c.pos)):
                    raise DesignError(f"发热器件 {c.ref} 位于板外")
                power[self.indices([c.pos])[0]] += device.watts
        return power

    def temperature(self, power):
        rise = self.solve(power)
        if not np.all(np.isfinite(rise)):
            raise DesignError("温度矩阵没有有限解")
        temp = np.full(self.mask.shape, np.nan)
        temp[self.mask] = self.ambient + rise
        total = float(power.sum())
        removed = float(rise.sum() * self.h)
        error = abs(total - removed)
        if error > max(1e-9, total * 1e-6):
            raise DesignError(f"热平衡偏差过大 {error:.4g} W")
        return HeatMap(self.bounds, self.spacing, temp, self.ambient, total, removed, error, 0.0)


def coupled(board, result, notify=lambda *_: None):
    from .copper import physical_copper

    case, nw = result.case, result.network
    cfg = case.settings
    planes = dict(nw.planes)
    other = set(board.nets) - set(nw.nets)
    if other or any(not p.net for p in board.pads):
        planes.update(physical_copper(board, other | {""}))
    notify(72, "正在建立稳态散热模型")
    sheet = Sheet(board, cfg, nw.materials, planes)
    cells = sheet.indices(nw.xy.mean(axis=1))
    vertical = sheet.indices([q.pos for q in nw.branches])
    devices = sheet.device_heat(case.heat)
    temperature = np.full(sheet.count, cfg.temperature_c, dtype=float)
    e = result.electrical
    for step in range(1, int(cfg.max_iterations) + 1):
        notify(72 + 26 * step / cfg.max_iterations, f"电热迭代 {step}")
        q = devices + np.bincount(cells, e.losses, minlength=sheet.count)
        q += np.bincount(vertical, e.branch_loss, minlength=sheet.count)
        heat = sheet.temperature(q)
        current = heat.temp_c[sheet.mask]
        if current.max() > 500:
            raise DesignError("模型温度越界，无法在当前散热条件下得到有效稳态解")
        heat.residual_c = float(np.max(np.abs(current - temperature)))
        if heat.residual_c <= cfg.tolerance_c:
            result.electrical = e
            result.heat = heat
            result.iterations = step
            return
        temperature = current
        e = solve_dc(board, case, nw, temperature[cells], temperature[vertical])
    raise DesignError(f"电热计算未收敛，已迭代 {cfg.max_iterations} 次，温差 {heat.residual_c:.4g} °C")
