"""EasyEDA geometry, project round trips and DC validation with optional KiPI."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

import numpy as np
import shapely as sh

from simulform.copper import physical_copper, shorts
from simulform.dc import simulate
from simulform.importer import open_design, read_board
from simulform.kipi import _zone_shapes, write_ki
from simulform.project import Project, write_json
from simulform.scenario import Load, Scenario, Settings, Source

from .reference_boards import ROOT, SOURCES

VIEWER = "easyeda/easyeda-viewer/7f63cd8ce207f8300eea9dc37fedff44d488d672/samples/"
SAMPLES = {
    "RA6E2-eprj3/RA6E2.eprj3": "a4b1f839d15161699fb45189b556bd2dc7ce4ab0a65726cb2833e0cefaf7222a",
    "RA6E2-eprj3/pcb/PCB1.epcb2": "6b115e6b10ff2d6b0508b108bd6fa189b7a0143444cbf2a65760c7d41002a84f",
    "RA6E2-eprj3/pcb/PCB1_1.epcb2": "0d59ae45be25e6246257ae5cf0502b7adf1e5f06e24a8183c4fe8f1c22ef4f4f",
    "RA6E2-eprj3/pcb/PCB2.epcb2": "b397d46b568a09f6f320fa3c85cfc04f8d581157b8225bfb5b79c50cb2985ba3",
    "RA6E2-eprj3/pcb/PCB3.epcb2": "1acde2f870ec1f1be935b5ffb0c300b817afe290c08bf26c2451dc982a90ec7f",
    "RA6E2-epro2/RA6E2.epro2": "39a1686a90edd94721611e83df0093a6602e044b36200cbd5a6432c14d9734b5",
    "X86-PC-eprj3/X86-PC-eprj3.eprj3": "a435c7b07a993d9062f353a2d63006f950a78d310befba3eaf5ff3c15a9333e1",
    "X86-PC-eprj3/pcb/PCB.epcb2": "9abe04a1c69404883698c2c743ec58fa5d64f05d12e667b0e1381b68d831c101",
}
BOARD_FILES = {"pcb.json", "ProDoc_PCB1_2024-05-20.epro", "Gerber_PCB1_2024-05-20.zip"}
STEP = 0.2


def verify(condition, description):
    if not condition:
        raise ValueError(description)


def fixtures(work, fetch):
    lock = json.loads((ROOT / "docs/boards.lock.json").read_text("utf-8"))
    items = [
        ("boards/" + Path(url).name, url, lock[Path(url).name])
        for url in SOURCES
        if Path(url).name in BOARD_FILES
    ]
    items.extend(
        ("upstream/easyeda-viewer/samples/" + name, VIEWER + name, digest)
        for name, digest in SAMPLES.items()
    )
    manifest = {}
    for name, remote, digest in items:
        path = work / name
        url = "https://raw.githubusercontent.com/" + remote
        missing = not path.is_file()
        if missing:
            verify(fetch, f"Missing {path}. Supply --work or --fetch.")
            print("Downloading", name, flush=True)
            with urlopen(url, timeout=120) as stream:
                data = stream.read(50_000_000)
        else:
            data = path.read_bytes()
        verify(hashlib.sha256(data).hexdigest() == digest, "Unexpected SHA-256 for " + name)
        if missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(data)
        manifest[name] = dict(source=url, sha256=digest)
    return manifest


def zero_origin(design, key):
    """Reproduce the old zero-origin interpretation in memory, leaving source bytes alone."""
    footprints = dict(design.footprints)
    for uid, fp in design.footprints.items():
        if fp.kind == "FOOTPRINT" and fp.rows.get("CANVAS"):
            rows = fp.rows.copy()
            rows["CANVAS"] = []
            footprints[uid] = replace(fp, rows=rows)
    return replace(design, footprints=footprints).read(key)


def shifted_stats(old, new):
    changed = [p for p in new.pads if np.linalg.norm(np.subtract(p.pos, old.by_id[p.ident].pos)) > 1e-6]
    verify(bool(changed), "Expected nonzero library origins")
    stats = dict(
        count=len(changed),
        components=sorted({p.ref for p in changed}),
        max_displacement_mm=max(
            float(np.linalg.norm(np.subtract(p.pos, old.by_id[p.ident].pos))) for p in changed
        ),
    )
    nets = {p.net for p in changed if p.net}
    trees = {n: sh.STRtree([sh.LineString(t.points) for t in new.traces if t.net == n]) for n in nets}
    for name, board in (("zero_origin", old), ("corrected", new)):
        pads = [board.by_id[p.ident] for p in changed]
        points = [sh.Point(p.pos) for p in pads]
        hits = sum(
            bool(len(trees[p.net].query(pt, predicate="dwithin", distance=0.01)))
            for p, pt in zip(pads, points, strict=True)
            if p.net
        )
        stats[name] = dict(
            outside_outline=sum(not board.outline.covers(pt) for pt in points),
            same_net_centerline_hits_within_10um=hits,
        )
    return stats


def overlaps(b):
    return [
        dict(net_a=a, net_b=c, layer=k + 1, area_mm2=g.area) for a, c, k, g in shorts(physical_copper(b))
    ]


def origin_checks(boards, samples):
    design = open_design(samples / "RA6E2-eprj3")
    verify([q.title for q in design.boards] == ["PCB1", "PCB1_1", "PCB2", "PCB3"], "RA6E2 board listing")
    before = zero_origin(design, "PCB1")
    after = design.read("PCB1")
    ra = shifted_stats(before, after)
    ra["zero_origin"]["overlaps"] = overlaps(before)
    ra["corrected"]["overlaps"] = overlaps(after)
    verify(
        ra["count"] == 8 and len(ra["zero_origin"]["overlaps"]) == 3 and not ra["corrected"]["overlaps"],
        "RA6E2 placement",
    )
    verify(not any(i.blocking for i in after.issues), "RA6E2 import issues")
    print("Checking X86-PC and Avaota drill coordinates", flush=True)
    big = open_design(samples / "X86-PC-eprj3")
    x86 = shifted_stats(zero_origin(big, None), big.read())
    verify(
        x86["count"] == 54
        and x86["zero_origin"]["outside_outline"] == 38
        and not x86["corrected"]["outside_outline"],
        "X86-PC placement",
    )
    del big
    old = open_design(boards / "ProDoc_PCB1_2024-05-20.epro")
    with ZipFile(boards / "Gerber_PCB1_2024-05-20.zip") as archive:
        drill = archive.read("Drill_PTH_Through.DRL").decode("ascii").splitlines()
    tools = {q.split("C")[0]: float(q.split("C")[1]) for q in drill if re.fullmatch(r"T\d+C[0-9.]+", q)}
    holes = []
    for line in drill:
        if line in tools:
            diameter = tools[line]
        elif (match := re.fullmatch(r"X([-+0-9.]+)Y([-+0-9.]+)", line)) and abs(diameter - 2.7) < 1e-6:
            holes.append([float(match[1]), float(match[2])])
    verify(len(holes) >= 2, "2.7 mm plated tooling")
    fan = {}
    for label, b in (("zero_origin", zero_origin(old, None)), ("corrected", old.read())):
        # The two plated holes use the same drill tool. Require a one-to-one match.
        positions = np.array([b.pad(key).pos for key in ("FAN.1", "FAN.2")]) - np.asarray(b.origin)
        distance = np.linalg.norm(positions[:, None, :] - np.asarray(holes)[None, :, :], axis=-1)
        verify(len(np.unique(distance.argmin(axis=1))) == 2, "Ambiguous drill assignment")
        fan[label] = dict(distance_to_matching_drill_mm=distance.min(axis=1).tolist())
    verify(max(fan["corrected"]["distance_to_matching_drill_mm"]) < 1e-5, "Avaota fan hole coordinates")
    return dict(ra6e2=ra, x86_pc=x86, avaota_fan=fan), after


def test_case(board, standard, h=STEP):
    settings = Settings(mesh_mm=h, precise=True, plating_um=20.0, rho20=1.724e-8)
    if standard:
        settings.copper_um = [35, 35]
        settings.board_mm = 1.6
        supply = Source(("U3.1",), ("U3.3", "U3.9", "U3.11"), 3.3)
        load = Load("U2", ("U2.1",), ("U2.9", *(f"U2.{i}" for i in range(19, 28))), 0.1, "equal")
    else:
        supply = Source(("USB1.2", "USB1.11"), ("USB1.1", "USB1.12"), 5.0)
        load = Load("LDO1", ("LDO1.1",), ("LDO1.2",), 0.1, "equal")
    case = Scenario("DC 100 mA", supply, [load], settings=settings)
    verify(
        case.validate(board) == ({"GND", "+3.3V"} if standard else {"GND", "+5V"}), "Supply and return nets"
    )
    return case


def solution(board, case):
    result = simulate(board, case)
    e = result.electrical
    load = result.loads[0]
    verify(not result.assumptions and not result.notes, "Unexpected material or supply warning")
    verify(e.kcl_error_a < 1e-8 and e.power_error < 1e-7, "KCL or power balance")
    verify(
        abs(e.source_a - load.amps) < 1e-8 and 0 < load.drop_v < case.source.volts,
        "Invalid source current or drop",
    )
    np.testing.assert_allclose(result.copper_w, load.amps * load.drop_v, rtol=1e-7)
    return dict(
        mesh_mm=case.settings.mesh_mm,
        triangles=len(result.network.nodes),
        load=asdict(load),
        source_a=e.source_a,
        kcl_error_a=float(e.kcl_error_a),
        power_error=e.power_error,
        copper_w=result.copper_w,
        max_abs_via_a=max(abs(q["current_a"]) for q in result.branches() if q["kind"] == "via"),
    )


def compare_kipi(path, directory, board, case, native):
    write_ki(board, case, directory)
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(ROOT / "scripts/kipi_check.py"),
            str(path),
            str(directory),
        ],
        check=True,
    )
    raw = json.loads((directory / "kipi-result.json").read_text("utf-8"))
    verify(
        not raw["warnings"]
        and all(g["converged"] and g["energy_error"] < 1e-6 for g in raw["groups"].values()),
        "KiPI did not converge",
    )
    drop = raw["loads"][0]["drop_v"]
    difference = native["load"]["drop_v"] - drop
    verify(drop > 0 and abs(difference) < 0.03e-3, "Absolute DC difference over 0.03 mV")
    return dict(drop_v=drop, delta_v=difference, delta_over_kipi=difference / drop, groups=raw["groups"])


def dc_checks(board, other, folder, standard, kipi):
    case = test_case(board, standard)
    project = Project(board, [case])
    project.save(folder / "project.sform")
    reopened = Project.load(project.path)
    primary = solution(reopened.board, reopened.case)
    fine = solution(board, test_case(board, standard, 0.15))
    delta = abs(fine["load"]["drop_v"] - primary["load"]["drop_v"]) / fine["load"]["drop_v"]
    verify(delta < 0.01, "Mesh refinement changed voltage drop by over 1%")
    copies = {}
    for label, path, key in other:
        clone = read_board(path, key)
        verify(len(clone.pads) == len(board.pads) and clone.nets == board.nets, "Different pads or nets")
        diff = solution(clone, test_case(clone, standard))["load"]["drop_v"] - primary["load"]["drop_v"]
        verify(abs(diff) < 1e-9, "Container or project changed the DC drop")
        copies[label] = diff
    joints = [
        (r, shape) for r, shape in _zone_shapes(board, case.validate(board)) if shape is not r.geometry
    ]
    added = sum(g.difference(r.geometry).area for r, g in joints)
    verify(added < 1e-10, "KiPI export added copper")
    results = dict(
        name=board.title,
        fingerprint=board.fingerprint,
        counts={
            k: len(getattr(board, k)) for k in ("layers", "components", "pads", "vias", "traces", "regions")
        },
        layer_data=[asdict(layer) for layer in board.layers],
        case=case.data(),
        primary=primary,
        fine=fine,
        mesh_relative_change=delta,
        container_delta_v=copies,
        kipi_zone_edges_trimmed=len(joints),
        kipi_trimmed_area_mm2=sum(r.geometry.area - g.area for r, g in joints),
    )
    if kipi:
        results["kipi"] = compare_kipi(kipi, folder / "ki", board, case, primary)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--work",
        type=Path,
        default=ROOT / ".work",
        help="Root of boards and upstream reference directories.",
    )
    parser.add_argument(
        "--fetch", action="store_true", help="Fetch missing fixed-revision, hash-checked PCB inputs."
    )
    parser.add_argument("--kipi", type=Path, help="Optional independent KiPI checkout.")
    parser.add_argument("--out", type=Path, default=ROOT / "output/easyeda/validation.json")
    args = parser.parse_args()
    manifest = fixtures(args.work, args.fetch)
    samples = args.work / "upstream/easyeda-viewer/samples"
    boards = args.work / "boards"
    origins, pro = origin_checks(boards, samples)
    standard = read_board(boards / "pcb.json")
    verify(not overlaps(standard), "Standard cross-net overlap")
    with TemporaryDirectory(prefix="simulform-eda-", dir=args.work) as tmp:
        folder = Path(tmp)
        packed = folder / "标准版.zip"
        with ZipFile(packed, "w") as archive:
            archive.write(boards / "pcb.json", "设计/pcb.json")
        print("Checking Standard JSON, ZIP and project", flush=True)
        std = dc_checks(standard, [("zip", packed, None)], folder / "std", True, args.kipi)
        print("Checking Pro folder, board, archive and project", flush=True)
        copies = [
            ("epcb2", samples / "RA6E2-eprj3/pcb/PCB1.epcb2", None),
            ("epro2", samples / "RA6E2-epro2/RA6E2.epro2", "PCB1"),
        ]
        professional = dc_checks(pro, copies, folder / "pro", False, args.kipi)
    verify(manifest == fixtures(args.work, False), "Input files changed")
    write_json(args.out, dict(inputs=manifest, origins=origins, standard=std, professional=professional))
    print("Validation passed", args.out)


if __name__ == "__main__":
    main()
