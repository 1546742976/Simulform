"""Reproduce the strip, real board, mesh and third-party checks from source files."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from simulform.dc import simulate
from simulform.demo import reference_board, reference_case
from simulform.importer import read_board
from simulform.kipi import write_ki
from simulform.scenario import Load, Scenario, Settings, Source

from .reference_boards import DIR, ROOT, check


def loop_case(h=0.2, amps=1.0):
    return Scenario(
        f"USB-C → U2 · {amps:g} A",
        Source(("J1.A4B9", "J1.B4A9"), ("J1.A1B12", "J1.B1A12"), 5.0),
        [Load("U2", ("U2.4",), ("U2.3", "U2.9"), amps, "equal")],
        settings=Settings(mesh_mm=h, board_mm=1.0, copper_um=[35.0] * 4, plating_um=20.0, rho20=1.724e-8),
    )


def evaluate(board, case, folder, kipi=None, reuse=False):
    result = simulate(board, case)
    e = result.electrical
    q = e.loads[0]
    out = dict(
        title=board.title,
        step_mm=case.settings.mesh_mm,
        triangles=len(result.network.nodes),
        loads=[vars(q) for q in result.loads],
        copper_w=result.copper_w,
        kcl_a=e.kcl_error_a,
        energy_error=e.power_error,
        assumptions=result.assumptions,
        max_via_a=max((abs(v["current_a"]) for v in result.branches() if v["kind"] == "via"), default=0.0),
    )
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "native.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8")
    if kipi:
        if not reuse:
            write_ki(board, case, folder)
            subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(ROOT / "scripts" / "kipi_check.py"),
                    str(kipi),
                    str(folder),
                ],
                check=True,
            )
        ref = json.loads((folder / "kipi-result.json").read_text(encoding="utf8"))
        assert not ref["warnings"] and all(
            v["converged"] and v["energy_error"] < 1e-6 for v in ref["groups"].values()
        )
        out["independent"] = ref["loads"][0]
        out["difference_mv"] = (q.drop_v - ref["loads"][0]["drop_v"]) * 1000
        assert abs(out["difference_mv"]) <= max(0.2, q.drop_v * 20)
    print(
        board.title,
        case.settings.mesh_mm,
        q.drop_v * 1000,
        q.return_drop_v * 1000,
        out.get("difference_mv"),
        flush=True,
    )
    return out


def verify(folder, kipi=None, reuse=False):
    check()
    ref = evaluate(reference_board(), reference_case(), folder / "ki-ref", kipi, reuse)
    assert abs(ref["loads"][0]["voltage_v"] - 4.96) < 1e-6
    values = []
    for i, b in enumerate(
        [read_board(DIR / "Loop0.epro2", "4 Charger pack"), read_board(DIR / "Loop0_Charger_Board.PcbDoc")]
    ):
        for h in [0.2, 0.1]:
            values.append(evaluate(b, loop_case(h), folder / f"ki-{i}-{h}", kipi, reuse))

        def drop(n):
            return values[n]["loads"][0]["drop_v"]

        values[-1]["mesh_change"] = abs(drop(-1) - drop(-2)) / drop(-1)
        assert values[-1]["mesh_change"] <= 0.01
    check()
    (folder / "dc.json").write_text(
        json.dumps({"reference": ref, "loop": values}, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--kipi", type=Path)
    p.add_argument(
        "--reuse",
        action="store_true",
        help="Use previously computed KiPI outputs in the validation directory",
    )
    p.add_argument("--output", type=Path, default=ROOT / "output" / "validation")
    opts = p.parse_args()
    verify(opts.output, opts.kipi, opts.reuse)
