"""Check a complete ALDO4/AGND path in the Avaota A1 EasyEDA Pro 1 archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

from simulform.board import DesignError
from simulform.copper import physical_copper
from simulform.dc import simulate
from simulform.importer import read_board
from simulform.kipi import _zone_shapes, exchange
from simulform.project import Project, read_cases, write_json

from .reference_boards import ROOT, SOURCES
from .validate_easyeda import compare_kipi, verify

PCB = "ProDoc_PCB1_2024-05-20.epro"
GERBER = "Gerber_PCB1_2024-05-20.zip"
EXAMPLE = ROOT / "examples/boards/easyeda-legacy.json"
NETS = {"ALDO4", "AGND"}
VIA_CURRENTS = {"e16071": ("ALDO4", -1), "e16059": ("AGND", 1)}


def inputs(work, fetch):
    lock = json.loads((ROOT / "docs/boards.lock.json").read_text("utf8"))
    manifest = {}
    for name in (PCB, GERBER):
        file = work / "boards" / name
        url = "https://raw.githubusercontent.com/" + next(s for s in SOURCES if s.endswith("/" + name))
        missing = not file.is_file()
        if missing:
            verify(fetch, f"Missing {file}. Supply --work or --fetch.")
            with urlopen(url, timeout=120) as stream:
                data = stream.read(50_000_000)
        else:
            data = file.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        verify(digest == lock[name], "Unexpected SHA-256 for " + name)
        if missing:
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("xb") as f:
                f.write(data)
        manifest[name] = dict(source=url, sha256=digest)
    return manifest


def drill_check(board, path):
    """Match both used via barrels to the metric production drill file."""
    with ZipFile(path) as archive:
        text = archive.read("Drill_PTH_Through_Via.DRL").decode()
    verify("METRIC,LZ" in text and ";TYPE=PLATED" in text, "Unexpected drill format")
    tools = dict(re.findall(r"^(T\d+)C([0-9.]+)", text, re.MULTILINE))
    holes = []
    for row in text.splitlines():
        if row in tools:
            diameter = float(tools[row])
        elif row.startswith("X"):
            xy = tuple(map(float, row[1:].split("Y")))
            holes.append((xy, diameter))
    verify(len(holes) == len(board.vias) == 1124, "Unexpected through-via count")
    result = {}
    for via in board.vias:
        if via.ident not in VIA_CURRENTS:
            continue
        pos = tuple(p - q for p, q in zip(via.pos, board.origin, strict=True))
        found = [(xy, d) for xy, d in holes if math.dist(pos, xy) < 1e-5]
        verify(len(found) == 1, f"Missing or ambiguous drill at {via.ident}")
        xy, diameter = found[0]
        verify(abs(diameter - via.drill) < 1e-6 and via.layers == tuple(range(8)), "Incorrect via barrel")
        result[via.ident] = dict(
            net=via.net, pcb_mm=pos, drill_xy_mm=xy, drill_mm=diameter, position_error_mm=math.dist(pos, xy)
        )
    verify(set(result) == set(VIA_CURRENTS), "Both supply and return vias are required")
    return result


def contact_check(board, case):
    copper = physical_copper(board, NETS)
    areas = {}
    for pin in (*case.pins(), "U14.W7"):
        pad = board.pad(pin)
        layer = board.terminal_layer(pad)
        shape = pad.outer()
        area = copper[pad.net, layer].intersection(shape).area
        areas[pin] = dict(
            net=pad.net,
            layer=layer + 1,
            pcb_id=pad.ident,
            width_mm=pad.width,
            height_mm=pad.height,
            pad_mm2=shape.area,
            copper_mm2=area,
        )
        verify(
            area < 1e-12 if pin == "U14.W7" else area > 0.999 * shape.area, "Unexpected contact at " + pin
        )
    via = next(v for v in board.vias if v.ident == "e16071")
    w7 = board.pad("U14.W7")
    verify(
        w7.ident == "e196/ie173"
        and math.dist(via.pos, w7.pos) < 1e-9
        and abs(w7.width - 9 * 0.0254) < 1e-9
        and abs(via.drill - 11.8 * 0.0254) < 1e-9
        and via.hole().covers(w7.outer()),
        "Expected W7 entirely inside the e16071 drill",
    )
    bad = replace(case, loads=[replace(case.loads[0], positive=("U14.W7",))])
    for solve in (simulate, exchange):
        try:
            solve(board, bad)
        except DesignError as exc:
            verify("U14.W7" in str(exc) and "没有可接触的铜面" in str(exc), "Wrong contact diagnostic")
        else:
            raise ValueError(f"{solve.__name__} accepted a load with no contact area")
    return areas


def blocked_ground(board, case):
    verify(board.pad("R28.1").net == "GND", "Wrong negative control")
    bad = replace(case, source=replace(case.source, negative=("R28.1",)))
    try:
        simulate(board, bad)
    except DesignError as exc:
        verify("e13824" in str(exc) and "GND" in str(exc), "Wrong GND diagnostic")
        return str(exc)
    raise ValueError("GND must remain blocked by the unfilled copper area")


def solution(board, case):
    result = simulate(board, case)
    e = result.electrical
    load = result.loads[0]
    verify(not result.assumptions and not result.notes, "Unexpected material or supply warning")
    verify(e.kcl_error_a < 1e-8 and e.power_error < 1e-7, "KCL or power balance")
    verify(abs(e.source_a - load.amps) < 1e-8, "Source current mismatch")
    verify(abs(load.supply_drop_v + load.return_drop_v - load.drop_v) < 1e-10, "Inconsistent voltage")
    verify(
        math.isclose(result.copper_w, load.amps * load.drop_v, rel_tol=1e-7, abs_tol=1e-14), "Copper losses"
    )
    if load.amps:
        verify(0 < load.return_drop_v < load.drop_v < 1, "Incomplete supply or return")
    else:
        verify(abs(load.drop_v) < 1e-10 and abs(result.copper_w) < 1e-14, "Open load should draw no power")
    branches = list(result.branches())
    legs = {}
    for via, (net, direction) in VIA_CURRENTS.items():
        spans = sorted(
            (r["start"], r["end"], r["current_a"])
            for r in branches
            if r["id"] == via and r["net"] == net and r["kind"] == "via"
        )
        verify([(a, b) for a, b, _ in spans] == [(n, n + 1) for n in range(1, 8)], "Incomplete via " + via)
        legs[via] = [current for _, _, current in spans]
        verify(
            all(abs(i - direction * load.amps) < 1e-8 for i in legs[via]), "Via current or direction " + via
        )
    verify(
        all(r["id"] in VIA_CURRENTS or abs(r["current_a"]) < 1e-8 for r in branches), "Unexpected via path"
    )
    return dict(
        mesh_mm=case.settings.mesh_mm,
        triangles=len(result.network.nodes),
        load=asdict(load),
        copper_w=result.copper_w,
        source_a=e.source_a,
        kcl_error_a=e.kcl_error_a,
        power_error=e.power_error,
        via_a_l1_to_l8=legs,
    )


def validate(board, cases, directory, kipi):
    project = Project(board, cases)
    project.save(directory / "legacy.sform")
    reopened = Project.load(project.path)
    verify(reopened.cases == cases, "Workspace changed test conditions")
    verify([c.loads[0].amps for c in cases] == [0, 0.05, 0.1], "Expected 0, 50 and 100 mA")
    runs = []
    for case in reopened.cases:
        verify(
            case.validate(board) == NETS
            and not case.links
            and len(case.loads) == 1
            and case.source.volts == 1
            and case.source.positive == ("C108.2",)
            and case.source.negative == ("C108.1",)
            and case.loads[0].positive == ("U14.AB9",)
            and case.loads[0].negative == ("U14.AE3",)
            and case.settings.precise
            and not case.settings.thermal
            and case.settings.temperature_c == 20
            and case.settings.plating_um == 20
            and case.settings.rho20 == 1.724e-8
            and not case.settings.copper_um
            and not case.settings.gaps_mm
            and case.settings.board_mm is None
            and case.settings.mesh_mm == 0.0225,
            "Unexpected source, load, mesh or net",
        )
        coarse = solution(reopened.board, replace(case, settings=replace(case.settings, mesh_mm=0.045)))
        fine = solution(reopened.board, case)
        verify(coarse["triangles"] < fine["triangles"], "Mesh not refined")
        row = dict(case=case.name, coarse=coarse, fine=fine)
        if case.loads[0].amps:
            drop = fine["load"]["drop_v"]
            change = abs(coarse["load"]["drop_v"] - drop) / drop
            verify(change < 0.01, "Mesh refinement changed drop by over 1%")
            row["mesh_relative_change"] = change
            if kipi:
                ki = compare_kipi(kipi, directory / f"ki-{case.loads[0].amps:g}", board, case, fine)
                verify(abs(ki["delta_over_kipi"]) < 0.01, "Over 1% difference from KiPI")
                row["kipi"] = ki
        runs.append(row)
        print(case.name, fine["load"]["drop_v"] * 1e3, "mV", flush=True)
    for key in ("supply_drop_v", "return_drop_v", "drop_v"):
        verify(
            math.isclose(2 * runs[1]["fine"]["load"][key], runs[2]["fine"]["load"][key], rel_tol=1e-8),
            "Unexpected DC scaling: " + key,
        )
    verify(
        math.isclose(4 * runs[1]["fine"]["copper_w"], runs[2]["fine"]["copper_w"], rel_tol=1e-8),
        "Unexpected loss scaling",
    )
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=ROOT / ".work")
    parser.add_argument("--fetch", action="store_true", help="Download only missing fixed-revision inputs")
    parser.add_argument("--kipi", type=Path, help="Optional independent KiPI checkout")
    parser.add_argument("--out", type=Path, default=ROOT / "output/legacy/validation.json")
    args = parser.parse_args()
    manifest = inputs(args.work, args.fetch)
    board = read_board(args.work / "boards" / PCB)
    conditions = json.loads(EXAMPLE.read_text("utf8"))
    cases = read_cases(conditions, board)
    result = dict(
        inputs=manifest,
        board=board.title,
        uuid=board.key,
        source_format=board.source_format,
        layers=[asdict(layer) for layer in board.layers],
        fixture=conditions,
        contacts=contact_check(board, cases[-1]),
        production_drills=drill_check(board, args.work / "boards" / GERBER),
        rejected_ground=blocked_ground(board, cases[-1]),
    )
    if args.kipi:
        joints = [(r, g) for r, g in _zone_shapes(board, NETS) if g is not r.geometry]
        verify(sum(g.difference(r.geometry).area for r, g in joints) < 1e-10, "KiPI export added copper")
        result["exchange"] = dict(
            trimmed_regions=len(joints), trimmed_mm2=sum(r.geometry.area - g.area for r, g in joints)
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="legacy-", dir=args.out.parent) as tmp:
        result["runs"] = validate(board, cases, Path(tmp), args.kipi)
    verify(manifest == inputs(args.work, False), "Source files changed")
    write_json(args.out, result)
    print("Validation passed", args.out)


if __name__ == "__main__":
    main()
