"""Separate-process batch protocol used by the desktop and command line."""

from __future__ import annotations

import json
import traceback
from pathlib import Path

from .board import DesignError
from .dc import simulate
from .project import Project, write_json
from .results import Run
from .scenario import Scenario, bounded

# Keeping one coarse mesh saves repeated triangulation in precise sweeps.
# Larger meshes compete with the fine-grid factorization for memory.
MAX_CACHED_COARSE_TRIANGLES = 250_000


def geometry_key(case):
    d = case.data()
    d["source"].pop("volts")
    for q in d["loads"]:
        del q["amps"]
    return json.dumps([d["source"], d["loads"], d["links"], d["settings"]], sort_keys=True)


def solve_cases(project, indices, accept, progress=lambda *_: None):
    """A failed electrical circuit must not suppress unrelated valid cases."""
    network = coarse_network = None
    previous = None
    errors = {}
    for index in indices:
        c = project.cases[index]

        def note(percent, message, index=index):
            progress(index, percent, message)

        try:
            key = geometry_key(c)
            if key != previous:
                network = coarse_network = None
            # Keep the requested solution even if a true 2:1 comparison
            # would exceed the solver's 20 mm upper limit.
            compare = (
                c.settings.precise and bounded(c.settings.mesh_mm, "电网格步长 mm", 0.01, 20.0) <= 10.0
            )
            if compare:
                coarse = Scenario.from_dict(c.data())
                coarse.settings.mesh_mm = 2 * c.settings.mesh_mm
                old = simulate(
                    project.board,
                    coarse,
                    lambda v, t: note(v * 0.28, "粗网格 · " + t),
                    network=coarse_network,
                )
                old_drop = [q.drop_v for q in old.loads]
                old_count = len(old.network.area)
                coarse_network = old.network if old_count <= MAX_CACHED_COARSE_TRIANGLES else None
                del old
            result = simulate(
                project.board,
                c,
                lambda v, t, compare=compare: note(28 + 0.7 * v if compare else 0.98 * v, t),
                network=network,
            )
            network = result.network
            previous = key
            if c.settings.precise and not compare:
                result.notes.append(
                    "网格步长翻倍将超过 20 mm，未评估压降收敛性。请将电网格步长缩小至 10 mm 或以下再计算。"
                )
            elif compare and len(network.area) <= old_count:
                result.notes.append(
                    f"两档网格的铜面单元数未增加（{old_count} → {len(network.area)}），"
                    "无法据此评估压降收敛性。请减小电网格步长再计算。"
                )
            elif compare:
                result.mesh_change = max(
                    abs(o - q.drop_v) / max(1.0e-6, abs(q.drop_v))
                    for o, q in zip(old_drop, result.loads, strict=True)
                )
                if result.mesh_change > 0.01:
                    result.notes.append(
                        f"网格加密后变化 {result.mesh_change:.2%}，超过 1%，建议减小步长复算"
                    )
            accept(index, Run.from_result(project, index, result))
            del result
            note(100, "完成")
        except (DesignError, ArithmeticError, ValueError, MemoryError, RuntimeError) as exc:
            previous = network = coarse_network = None
            errors[index] = str(exc) or "网格超出内存限制"
            note(-1, errors[index])
    return errors


def worker(folder):
    root = Path(folder)

    def send(i, p, t):
        print(json.dumps(dict(index=i, percent=p, message=t), ensure_ascii=True), flush=True)

    try:
        data = json.loads((root / "job.json").read_text("utf8"))
        project = Project.from_data(data["project"])
        errors = solve_cases(project, data["indices"], lambda i, r: r.save(root / str(i)), send)
        write_json(root / "status.json", dict(errors=errors))
        return 0
    except Exception as e:  # noqa: BLE001 - surface unexpected failures across the process boundary
        traceback.print_exc()
        write_json(root / "status.json", dict(fatal=str(e)))
        return 1
