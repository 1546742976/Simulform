"""Execute in a separate Python environment containing the original KiPI checkout.

Usage: python scripts/kipi_check.py PATH_TO_KIPI SNAPSHOT_DIRECTORY
This optional test tool is not bundled with the application.
"""

import json
import sys
from pathlib import Path


def run(checkout, folder):
    sys.path.insert(0, str(Path(checkout).resolve()))
    from kipi.core.model.snapshot_io import load
    from kipi.dc.pi.model import PISetup
    from kipi.dc.pi.tree import solve_tree

    p = Path(folder)
    setup = PISetup.load(p / "board.kipi-setup.yml")
    tree = solve_tree(load(p / "board.kipi.json"), setup)
    out = dict(
        warnings=list(tree.warnings),
        loads=[
            dict(
                name=q.name,
                amp=q.current,
                positive_v=q.v_supply,
                negative_v=q.v_ground,
                voltage_v=q.v_effective,
                drop_v=q.nominal - q.v_effective,
            )
            for q in tree.loads
        ],
        groups={
            name: dict(converged=g.converged, energy_error=g.result.fields.summary["energy_balance_error"])
            for name, g in tree.groups.items()
        },
    )
    (p / "kipi-result.json").write_text(json.dumps(out, indent=2), encoding="utf8")
    return out


if __name__ == "__main__":
    print(run(*sys.argv[1:]))
