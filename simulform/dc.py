"""Steady DC solution. Potentials reference the source negative pin."""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field
from functools import partial

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import MatrixRankWarning, splu, spsolve

from .board import Board, DesignError
from .network import Network, assemble
from .scenario import Scenario


@dataclass
class LoadResult:
    name: str
    amps: float
    positive_v: float
    negative_v: float
    supply_drop_v: float
    return_drop_v: float
    voltage_v: float
    drop_v: float


@dataclass
class Electrical:
    volts: np.ndarray
    delta: np.ndarray
    current_density: np.ndarray
    losses: np.ndarray
    branch_current: np.ndarray
    branch_loss: np.ndarray
    terminal_current: np.ndarray
    loads: list[LoadResult]
    power_error: float
    kcl_error_a: float
    source_a: float
    port_resistance: list[tuple[float, float] | None]
    sheet_temperature: np.ndarray | None = None
    barrel_temperature: np.ndarray | None = None

    @property
    def loss_w(self):
        return float(self.losses.sum() + self.branch_loss.sum())


@dataclass
class Result:
    network: Network
    electrical: Electrical
    case: Scenario
    heat: object | None = None
    iterations: int = 0
    mesh_change: float | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def loads(self):
        return self.electrical.loads

    @property
    def assumptions(self):
        return self.network.materials.assumptions

    @property
    def copper_w(self):
        e = self.electrical
        return float(
            e.losses.sum()
            + sum(e.branch_loss[i] for i, q in enumerate(self.network.branches) if q.kind != "link")
        )

    def branches(self):
        e = self.electrical
        for i, b in enumerate(self.network.branches):
            if not math.isfinite(e.volts[b.a]):
                continue
            yield dict(
                id=b.ident,
                kind=b.kind,
                net=b.net,
                x_mm=b.pos[0],
                y_mm=b.pos[1],
                start=b.start + 1,
                end=b.end + 1,
                current_a=float(e.branch_current[i]),
                loss_w=float(e.branch_loss[i]),
                drop_v=float(e.volts[b.a] - e.volts[b.b]),
                density_a_mm2=float(abs(e.branch_current[i]) / b.area) if b.area else None,
            )


def conductance(nw, sheet_r, rb):
    # Each triangle contributes three edge terms (negative off-diagonals).
    # Coalesce equipotentials before summing to avoid self-edge cancellation.
    tri = nw.nodes
    gradient = nw.gradient
    g = -np.einsum("ijk,ijk->ij", gradient, gradient[:, [1, 2, 0]]) * (nw.area / sheet_r)[:, None]
    a = tri.ravel()
    b = tri[:, [1, 2, 0]].ravel()
    vals = g.ravel()
    if nw.branches:
        a = np.r_[a, [br.a for br in nw.branches]]
        b = np.r_[b, [br.b for br in nw.branches]]
        vals = np.r_[vals, 1.0 / rb]
    valid = (a != b) & (vals != 0.0)
    a, b, vals = a[valid], b[valid], vals[valid]
    matrix = coo_matrix((-vals, (a, b)), shape=(nw.size, nw.size)).tocsr()
    matrix = matrix + matrix.T
    matrix.setdiag(-np.asarray(matrix.sum(axis=1)).ravel())
    return matrix.tocsr()


def _potentials(matrix, free, nw, injection, total, solve):
    """Solve the grounded rails, refining large residuals in edge-current form."""

    def check(x):
        # Tiny CAD edges or low resistance links can make (G @ x) lose
        # current in subtraction. Use the zero row sum of the full Laplacian
        # to form each edge's voltage difference first. Bound temporary arrays.
        r = -injection
        for lo in range(0, nw.size, 32768):
            hi = min(lo + 32768, nw.size)
            offsets = matrix.indptr[lo : hi + 1]
            span = slice(offsets[0], offsets[-1])
            rows = np.repeat(np.arange(hi - lo), np.diff(offsets))
            currents = (x[matrix.indices[span]] - x[lo:hi][rows]) * matrix.data[span]
            r[lo:hi] += np.bincount(rows, weights=currents, minlength=hi - lo)
        if not np.all(np.isfinite(r)):
            raise DesignError("电流未收敛，请检查网格")
        kcl = max(
            abs(r[nw.plus] - total),
            abs(r[nw.minus] + total),
            float(np.max(np.abs(r[free]), initial=0.0)),
        )
        return r, kcl

    delta = np.zeros(nw.size)
    if solve is not None:
        delta[free] = solve(injection[free])
    if not np.all(np.isfinite(delta)):
        raise DesignError("电位未收敛，请检查网格")
    residual, kcl = check(delta)
    if solve is not None and kcl > max(1.0e-14, total * 1.0e-8):
        corrected = delta.copy()
        corrected[free] -= solve(residual[free])
        if np.all(np.isfinite(corrected)):
            candidate, error = check(corrected)
            if error < kcl:
                delta, residual, kcl = corrected, candidate, error
    if kcl > max(1.0e-9, total * 1.0e-6):
        raise DesignError(f"网格解未通过电流守恒检查 (电流残差 {kcl:.2g} A)")
    return delta, residual, kcl


def solve_dc(board: Board, case: Scenario, nw: Network, temperatures=None, barrel_t=None, *, on_step=None):
    """Optionally expose the fixed-temperature nodal response to 1 A at each active port."""
    cfg = case.settings
    mat = nw.materials
    temperatures = cfg.temperature_c if temperatures is None else temperatures
    rho = mat.rho_mm(temperatures)
    thick = mat.copper_um[nw.layers] * 0.001
    sheet_r = rho / thick
    br_t = cfg.temperature_c if barrel_t is None else barrel_t
    rb = mat.rho_mm(br_t) * np.array([q.factor for q in nw.branches]) + np.array(
        [q.fixed for q in nw.branches]
    )
    if np.any(sheet_r <= 0) or np.any(rb <= 0):
        raise DesignError("电阻为零或负，请检查厚度和材料")
    matrix = conductance(nw, sheet_r, rb)
    injection = np.zeros(nw.size)

    def node(pin):
        return nw.terminals[board.pad(pin).ident]

    pins = [([node(pin) for pin in q.positive], [node(pin) for pin in q.negative]) for q in case.loads]

    def inject(vector, pos, neg, amps):
        # Multiple bonded pins can share one matrix row.
        for k in pos:
            vector[k] -= amps / len(pos)
        for k in neg:
            vector[k] += amps / len(neg)

    for q, (p, n) in zip(case.loads, pins, strict=True):
        inject(injection, p, n, q.amps)
    active = [i for i, q in enumerate(case.loads) if q.amps > 0]
    ports = [None] * len(case.loads)
    # Each connected rail has a fixed origin. Solve *changes* in potential so
    # millivolt drops keep their precision in the presence of a large DC bias.
    high = nw.components == nw.components[nw.plus]
    low = nw.components == nw.components[nw.minus]
    free = high | low
    free[[nw.plus, nw.minus]] = False
    total = sum(load.amps for load in case.loads)
    with warnings.catch_warnings():
        warnings.simplefilter("error", MatrixRankWarning)
        try:
            solve = None
            if free.any() and np.any(injection[free]):
                g = matrix[free][:, free]
                if len(active) <= 1:
                    solve = partial(spsolve, g)
                else:
                    # Reuse one factorization for the bias point and the
                    # incremental 1 A steps at fixed operating temperature.
                    solve = splu(g.tocsc()).solve
            delta, residual, kcl = _potentials(matrix, free, nw, injection, total, solve)
            if solve is not None and len(active) > 1:
                step = np.zeros(nw.size)
                for i in active:
                    pos, neg = pins[i]
                    step.fill(0)
                    inject(step, pos, neg, 1.0)
                    response, _, _ = _potentials(matrix, free, nw, step, 1.0, solve)
                    ports[i] = (-float(np.mean(response[pos])), float(np.mean(response[neg])))
                    if on_step is not None:
                        on_step(i, response)
            elif on_step is not None:
                # Single active load, or all loads wired directly to ideal source nodes.
                for i in active:
                    on_step(i, delta / case.loads[i].amps)
            del solve
        except DesignError:
            raise
        except (MatrixRankWarning, RuntimeError, ValueError) as e:
            raise DesignError("矩阵未收敛，请检查铜面连通关系和网格") from e
    v = delta + high * case.source.volts
    v[~(low | high)] = np.nan
    local = delta[nw.nodes]
    grad_v = np.einsum("ij,ijk->ik", local - local[:, 0, None], nw.gradient)
    density = -grad_v / np.asarray(rho).reshape(-1, 1)
    losses = nw.area * np.einsum("ij,ij->i", grad_v, grad_v) / sheet_r
    dv = np.array([delta[b.a] - delta[b.b] for b in nw.branches])
    branch_i = dv / rb
    branch_w = dv * branch_i
    loads = []
    for i, (q, (p, n)) in enumerate(zip(case.loads, pins, strict=True)):
        a = float(np.mean(delta[p]))
        b = float(np.mean(delta[n]))
        if q.amps > 0 and ports[i] is None:
            ports[i] = (-a / q.amps, b / q.amps)
        if ports[i] is not None and not all(math.isfinite(v) and v >= -1e-12 for v in ports[i]):
            raise DesignError("增量回路电阻异常，请检查端子与网格")
        drop = b - a
        loads.append(
            LoadResult(q.name, q.amps, case.source.volts + a, b, -a, b, case.source.volts - drop, drop)
        )
    power = sum(q.drop_v * q.amps for q in loads)
    loss = float(losses.sum() + branch_w.sum())
    error = abs(power - loss) / max(abs(power), 1.0e-12)
    if not math.isfinite(error) or (error > 1.0e-6 and abs(power - loss) > 1.0e-11):
        raise DesignError(f"网格解未通过能量或电流守恒检查 (功率偏差 {error:.2g}，电流残差 {kcl:.2g} A)")
    return Electrical(
        v,
        delta,
        density,
        losses,
        branch_i,
        branch_w,
        residual,
        loads,
        error,
        kcl,
        float(residual[nw.plus]),
        ports,
        temperatures if np.ndim(temperatures) else None,
        br_t if np.ndim(br_t) else None,
    )


def simulate(board: Board, case: Scenario, notify=lambda *_: None, *, network=None) -> Result:
    """Run one case. Reused networks must have identical electrodes and materials."""
    case = Scenario.from_dict(case.data())
    if network is not None:
        case.validate(board)
    nw = network if network is not None else assemble(board, case, notify)
    notify(65, "正在求解电流和回路压降")
    e = solve_dc(board, case, nw)
    result = Result(nw, e, case)
    if case.settings.thermal:
        from .thermal import coupled

        coupled(board, result, notify)
    if any(q.voltage_v <= 0 for q in result.loads):
        result.notes.append("负载端电压不足，恒流假设已超出供电能力")
    notify(100, "计算完成")
    return result
