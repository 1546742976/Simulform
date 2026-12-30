"""Standalone openEMS Python driver. Run only with the selected external interpreter."""

from __future__ import annotations

import json
import math
from pathlib import Path


def solve(p):
    import CSXCAD
    import numpy as np
    import openEMS
    from openEMS.physical_constants import C0, EPS0

    if openEMS.__version__ != "0.37.0" or CSXCAD.__version__ != "0.7.0":
        raise ValueError("请使用 openEMS 0.37.0 与 CSXCAD 0.7.0 的 Python 环境")
    model = CSXCAD.ContinuousStructure()
    grid = model.GetGrid()
    grid.SetDeltaUnit(1e-3)
    max_steps = 30000 if p["decay"] == 40 else 60000
    threshold = 10.0 ** (-p["decay"] / 10)
    solver = openEMS.openEMS(NrTS=max_steps, EndCriteria=threshold)
    solver.SetCSX(model)
    band = p["start"], p["stop"]
    center = 0.5 * sum(band)
    # A very narrow requested sweep must not generate a near-infinite
    # excitation pulse. Sample the original band from a broader pulse instead.
    bandwidth = max(center - band[0], 0.1 * center)
    solver.SetGaussExcite(center, bandwidth)
    solver.SetBoundaryCond([p["boundary"]] * 6)
    h, x, y = p["height"], p["length"] / 2, p["width"] / 2
    ax, ay = p["board_x"] / 2, p["board_y"] / 2
    rx = 1e3 * C0 / (center + bandwidth) / p["mesh"]
    # Keep air between conductor, far-field sampling box and absorbing layers.
    margin = (13 if p["boundary"].startswith("PML") else 6) * rx
    half = max(2.0e11 / center, ax + margin, ay + margin)
    lower = max(1.0e11 / center, margin)
    upper = max(2.0e11 / center, h + margin)
    if (2 * half / rx) ** 2 * ((lower + upper) / rx + p["layers"] + 1) > 1_500_000:
        raise ValueError("预计场网格超限，请缩小基板、频率上限或降低网格密度")
    for axis in ("x", "y"):
        grid.AddLine(axis, [-half, half])
    grid.AddLine("z", [-lower, upper])
    grid.AddLine("z", np.linspace(0, h, p["layers"] + 1))

    # Metal is ideal. The dielectric is represented by a *constant* conductivity.
    kappa = math.tau * p["ref_freq"] * EPS0 * p["er"] * p["tan_delta"]
    model.AddMaterial("insulator", epsilon=p["er"], kappa=kappa).AddBox(
        [-ax, -ay, 0], [ax, ay, h], priority=0
    )
    for name, a, b, z, options in (
        ("plane", ax, ay, 0, {}),
        ("radiator", x, y, h, {"metal_edge_res": rx / 2}),
    ):
        conductor = model.AddMetal(name)
        conductor.AddBox([-a, -b, z], [a, b, z], priority=10)
        solver.AddEdges2Grid(dirs="xy", properties=conductor, **options)
    # A single, explicit lumped port. No imported XML or external project code.
    contact = [p["feed"], 0]
    probe = solver.AddLumpedPort(
        1, p["z0"], [*contact, 0], [*contact, h], "z", excite=1.0, edges2grid="xy", priority=5
    )
    grid.SmoothMeshLines("all", rx, 1.4)
    axes = [np.asarray(grid.GetLines(a), dtype=float) for a in "xyz"]
    shape = list(map(len, axes))
    points = math.prod(shape)
    shortest = float(min(np.diff(v).min() for v in axes))
    if shortest <= 0 or points > 1_500_000 or shortest < rx / 150:
        raise ValueError("场网格过大或含过小的单元，请检查材料厚度、馈点和网格参数")
    recorder = solver.CreateNF2FFBox()
    work = str(Path("field").resolve())
    solver.Run(work, numThreads=2, dump_statistics=True, exact_endcriteria=True)
    stats = (Path(work) / "openEMS_stats.txt").read_text("ascii").splitlines()
    dt = float(stats[1].split()[0])
    iterations = int(stats[2].split()[0])
    if iterations >= max_steps:
        raise ValueError("场求解达到时间步上限，未确认能量衰减。请缩小网格范围或调整激励带宽。")
    f = np.linspace(*band, p["points"])
    probe.CalcPort(work, f)
    gamma = np.divide(probe.uf_ref, probe.uf_inc)
    if not np.isfinite(gamma).all():
        raise ValueError("外部端口没有有效的入射或反射信号")
    index = int(np.argmin(abs(gamma)) if p["observe"] == "best" else np.argmin(abs(f - p["hz"])))
    if probe.P_inc[index] <= 0 or probe.P_acc[index] <= 0:
        raise ValueError("天线没有接收正的净功率，请检查馈点和频段")
    # Sweep signed theta in both principal cuts, then present 0...360 degrees.
    degrees = np.linspace(0, 360, p["angles"] + 1)
    theta = degrees[:-1] - 180.0
    far = recorder.CalcNF2FF(work, f[index], theta, [0.0, 90.0], center=[0, 0, 0.001], read_cached=False)
    power = np.abs(far.E_norm[0]) ** 2
    if power.shape != (len(theta), 2) or power.max() <= 0:
        raise ValueError("场求解器没有给出完整远场")
    norm = power / power.max()
    norm = np.roll(norm, -len(theta) // 2, axis=0)
    # Keep the physical efficiency as computed. The caller tests energy balance.
    result = dict(
        engine=f"openEMS {openEMS.__version__} / CSXCAD {CSXCAD.__version__}",
        s11_re=gamma.real.tolist(),
        s11_im=gamma.imag.tolist(),
        index=index,
        peak_directivity=float(far.Dmax[0]),
        efficiency=float(far.Prad[0] / probe.P_acc[index]),
        e=np.r_[norm[:, 0], norm[0, 0]].tolist(),
        h=np.r_[norm[:, 1], norm[0, 1]].tolist(),
        field=dict(
            grid=shape,
            points=points,
            smallest_cell_mm=shortest,
            air_mm=[2 * half, 2 * half, lower + upper],
            z_limits_mm=[-lower, upper],
            kappa_s_m=kappa,
            excitation_hz=[center - bandwidth, center + bandwidth],
            mesh_mm=rx,
            criterion=threshold,
            timestep_s=dt,
            steps=iterations,
            exact_endcriteria=True,
            max_steps=max_steps,
            reflected_peak=float(np.max(abs(gamma))),
            relative_prad=float(far.Prad[0]),
            relative_pacc=float(probe.P_acc[index]),
            relative_pinc=float(probe.P_inc[index]),
        ),
    )
    return result


if __name__ == "__main__":
    params = json.loads(Path("input.json").read_text("ascii"))
    out_file = Path("solution.json").resolve()
    output = solve(params)
    out_file.write_text(json.dumps(output, allow_nan=False), encoding="ascii")
