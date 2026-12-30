"""Reproduce PCB 6 geometry and DC cross-checks with pinned local fixtures.

Run as python -m scripts.validate_ad. See docs/ad-binary.md for inputs.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from math import hypot
from pathlib import Path

import shapely as sh
from shapely.affinity import rotate

from simulform.copper import physical_copper
from simulform.importer import read_board
from simulform.project import Project, write_json
from simulform.scenario import Load, Scenario, Settings, Source

from .reference_boards import ROOT
from .validate_dc import evaluate

# Always hash raw OLE bytes. Text newline conversion would corrupt the document.
FIXTURES = {
    "card": (
        "boards/PCB_Business_Card.PcbDoc",
        "83662641c34943ec1f5fc25de1a29a93e8444f197158cab3a308ad5ece39db79",
    ),
    "project": (
        "boards/PCB_Business_Card.PrjPcb",
        "9270a760ffbad28c99e4d8ae74c3790bd93b27df936236a2f1390bdd663200d9",
    ),
    "m2": (
        "upstream/altium_monkey/examples/assets/projects/m2_emmc/m2_emmc.PcbDoc",
        "9cccda95e1068a9dabb04d60d0bd50e6b6823415233383927e7a99669ba6d4e6",
    ),
    "slots": (
        "upstream/altium_monkey/examples/assets/projects/loz-old-man/SB0037A.PcbDoc",
        "2fd5ff8f8cc75fb5c4d8a29cab017b181264c9497c6cf0b46f5212e7e8b1d520",
    ),
    "mechanical": (
        "upstream/altium_monkey/examples/assets/projects/virtual_fab_layers/virtual_fab_layers.PcbDoc",
        "5ce3ad851cb84cd382b961d647564482ca6cbc0cb9b3043efbd64449e502a3bd",
    ),
    "markers": (
        "upstream/altium_monkey/examples/assets/projects/goomba/input/SB0041B.PCBDOC",
        "1894f88bf07303d1eb7c74701e5613c8e25842ae6d0b8b9667bd65bd188eec38",
    ),
    "planes": (
        "upstream/FYPA/ExampleDesigns/Sandbox/Sandbox.PcbDoc",
        "a00038ca8f00d2b986974481c80583c11baf5cf7b2af22a32d71e885f59fc782",
    ),
}
FILMS = "upstream/FYPA/tests/fixtures/sandbox_gerbers/Sandbox."
FIXTURES.update(
    {
        "coupon": (FILMS + "PcbDoc", "6330d4e7c5f18d634dbfde3792531158946139e9edbf2701423c03ecb1350168"),
        "GKO": (FILMS + "GKO", "f1a2e6b502ac76c8b482d8432335f75a33409581a9099bcab460ee5710963de5"),
        "GTL": (FILMS + "GTL", "b08acb9a1a2af60498c2e567cdef210156f448736b35a8af3725a7b4f8a31856"),
        "GBL": (FILMS + "GBL", "ed3e3fbef61e105424024f288fd8f9693b278778f4728e822236f2c3e419a57c"),
    }
)


def checked_files(root):
    result = {}
    for key, (name, digest) in FIXTURES.items():
        path = root / name
        if not path.is_file():
            raise FileNotFoundError(f"Missing {name}. See docs/ad-binary.md.")
        if sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected raw file fingerprint for {name}")
        result[key] = path
    return result


def _film_shape(p):
    """Gerbonara primitives, independent of the AD geometry decoder."""
    from gerbonara import graphic_primitives as gp
    from gerbonara.utils import approximate_arc

    if isinstance(p, gp.Arc):
        if (p.x1, p.y1) == (p.x2, p.y2):
            radius = hypot(p.x1 - p.cx, p.y1 - p.cy)
            center = sh.Point(p.cx, p.cy)
            outer = center.buffer(radius + p.width / 2, quad_segs=256)
            inner = center.buffer(max(0, radius - p.width / 2), quad_segs=256)
            return outer.difference(inner)
        arc = approximate_arc(p.cx, p.cy, p.x1, p.y1, p.x2, p.y2, p.clockwise, max_error=0.00005)
        return sh.LineString(list(arc)).buffer(p.width / 2, quad_segs=36)
    if isinstance(p, gp.Line):
        return sh.LineString([(p.x1, p.y1), (p.x2, p.y2)]).buffer(p.width / 2, quad_segs=36)
    if isinstance(p, gp.Circle):
        return sh.Point(p.x, p.y).buffer(p.r, quad_segs=36)
    if isinstance(p, gp.Rectangle):
        return rotate(
            sh.box(p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2), p.rotation, use_radians=True
        )
    if isinstance(p, gp.ArcPoly) and not any(p.arc_centers):
        return sh.Polygon(p.outline)
    raise ValueError(f"Unsupported Gerber primitive {type(p)}")


def compare_films(board, files):
    from gerbonara.rs274x import GerberFile
    from gerbonara.utils import MM

    def exposure(extension):
        return [p for obj in GerberFile.open(files[extension]).objects for p in obj.to_primitives(unit=MM)]

    parts = physical_copper(board, drilled=False)
    outline = exposure("GKO")
    results = {}
    for k, ext in enumerate(("GTL", "GBL")):
        art = sh.Polygon()
        remaining = outline.copy()
        for p in exposure(ext):
            if p in remaining:
                remaining.remove(p)
                continue
            g = _film_shape(p)
            art = art.union(g) if p.polarity_dark else art.difference(g)
        assert not remaining, "Expected the four duplicated outline strokes on both films"
        copper = sh.union_all([g for (_, layer), g in parts.items() if layer == k])
        xor = copper.symmetric_difference(art)
        error = 100 * xor.area / art.area
        assert error < 0.02
        results[ext] = dict(
            gerber_mm2=art.area, imported_mm2=copper.area, xor_mm2=xor.area, xor_percent=error
        )
    return results


def load_case(key, mesh):
    src_p, src_n, load_p, load_n, voltage, amps = {
        "card": ("IC1.7", "IC1.2", "C2.2", "C2.1", 1.0, 0.1),
        "coupon": ("J1.1", "J3.1", "J2.1", "J4.1", 1.0, 1.0),
        "via": ("J19.1", "J3.1", "J20.1", "J4.1", 1.0, 1.0),
        "m2": ("J1.2", "J1.1", "U2.1", "U2.2", 3.3, 0.1),
    }[key]
    return Scenario(
        key,
        Source((src_p,), (src_n,), voltage),
        [Load("sink", (load_p,), (load_n,), amps, "equal")],
        settings=Settings(
            precise=True, mesh_mm=mesh, temperature_c=20.0, rho20=1 / 5.95e7, plating_um=25.0, tcr=0.00393
        ),
    )


def verify(root, output, kipi=None):
    files = checked_files(root)
    output.mkdir(parents=True, exist_ok=True)
    boards = {key: read_board(p) for key, p in files.items() if p.suffix.lower() in (".pcbdoc", ".prjpcb")}
    assert (
        boards["card"].pads == boards["project"].pads and boards["card"].traces == boards["project"].traces
    )
    slots = [boards["slots"].pad("ENC1.M" + i) for i in ("1", "2")]
    assert all(abs(s.slot - 3) < 2e-6 and abs(s.drill - 1.6) < 2e-6 and s.slot_angle == 90 for s in slots)
    assert not boards["slots"].issues
    assert len(boards["mechanical"].holes) == 3 and not boards["mechanical"].issues
    assert {i.source_id for i in boards["markers"].issues if i.blocking} == {"P15", "P16", "P17"}
    planes = boards["planes"]
    assert [l.name for l in planes.layers] == ["Top Layer", "L2", "L3", "Bottom Layer"]
    assert {i.net for i in planes.issues if i.blocking} == {"P1V_PLANE_TEST", "GND"}
    assert all(v.layers == (0, 1, 2, 3) for v in planes.vias)
    cases = {}
    for key, step in (("card", 0.18), ("coupon", 0.25), ("via", 0.25), ("m2", 0.3)):
        pcb = boards[{"via": "coupon", "card": "project"}.get(key, key)]
        pair = []
        for i, h in enumerate((step, step / 2)):
            project = Project(pcb, [load_case(key, h)])
            path = output / f"{key}-{i}.sform"
            project.save(path)
            app = Project.load(path)
            assert app.board.fingerprint == pcb.fingerprint
            q = evaluate(app.board, app.case, output / f"{key}-{i}", kipi)
            assert not q["assumptions"] and q["energy_error"] < 1e-6 and abs(q["kcl_a"]) < 1e-7
            assert abs(q["loads"][0]["drop_v"] * app.case.loads[0].amps - q["copper_w"]) < 1e-8
            if key == "via":
                assert abs(q["max_via_a"] - 1) < 1e-6
            pair.append(q)
        coarse, fine = [q["loads"][0]["drop_v"] for q in pair]
        delta = abs(coarse - fine) / fine
        assert delta < 0.01
        cases[key] = dict(inputs=load_case(key, step).data(), runs=pair, relative_mesh_change=delta)
    checked_files(root)
    return dict(
        inputs={key: dict(path=p, sha256=digest) for key, (p, digest) in FIXTURES.items()},
        boards={key: b.summary() for key, b in boards.items()},
        slots=[dict(pin=p.name, drill_mm=p.drill, slot_mm=p.slot, angle_deg=p.slot_angle) for p in slots],
        gerber_before_drilling=compare_films(boards["coupon"], files),
        cases=cases,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=ROOT / ".work")
    parser.add_argument("--output", type=Path, default=ROOT / ".work" / "ad-qa" / "reference")
    parser.add_argument("--kipi", type=Path, help="Optional local KiPI source directory")
    args = parser.parse_args()
    report = verify(args.fixtures, args.output, args.kipi)
    write_json(args.output / "reference-ad.json", report)
    print(args.output / "reference-ad.json")
