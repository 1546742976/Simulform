"""Three-way audit of the public Loop0 fixtures. Run as python -m scripts.audit_boards."""

import json
import re
import zipfile
from collections import Counter

import numpy as np
import shapely as sh
from gerbonara import GerberFile
from gerbonara import graphic_primitives as gp
from gerbonara.utils import MM
from scipy.optimize import linear_sum_assignment
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist
from shapely import LineString, Point, Polygon, box
from shapely.affinity import rotate, translate

from simulform.board import area_only
from simulform.copper import physical_copper, shorts
from simulform.importer import open_design, read_board

from .reference_boards import DIR, ROOT, check

ARTIFACTS = ROOT / "output" / "validation"


def correspondence(left, right):
    """Require a one-to-one nearest match, never count the same pad twice."""
    if len(left) != len(right):
        raise ValueError(f"Count mismatch {len(left)} / {len(right)}")
    ds, idx = cKDTree(right).query(left)
    if len(set(idx)) != len(idx):
        cost = cdist(left, right)
        row, idx = linear_sum_assignment(cost)
        ds = cost[row, idx]
    return ds, idx


def by_position(a, b):
    delta = np.subtract(a.outline.bounds[:2], b.outline.bounds[:2])
    result = {
        "name": a.title,
        "cad_header": a.summary(),
        "ad_header": b.summary(),
        "offset_mm": delta.tolist(),
    }
    result["outline_delta_mm2"] = a.outline.symmetric_difference(translate(b.outline, *delta)).area
    result["net_name_delta"] = sorted(set(a.nets) ^ set(b.nets))
    for attr in ("pads", "vias"):
        aa, bb = getattr(a, attr), getattr(b, attr)

        def xyz(p, offset):
            return [*np.add(p.pos, offset), p.layers[0] * 1.0e-4, p.layers[-1] * 1.0e-4]

        ds, idx = correspondence([xyz(p, 0.0) for p in aa], [xyz(q, delta) for q in bb])
        notes = []
        for p, j in zip(aa, idx):
            q = bb[j]
            if (
                (p.net, p.layers) != (q.net, q.layers)
                or attr == "pads"
                and (p.ref, p.number) != (q.ref, q.number)
            ):
                notes.append([p.ident, q.ident])
        result[attr] = dict(
            count=len(aa),
            max_position_mm=float(max(ds)),
            wrong_net_span_or_id=notes,
            max_drill_difference_mm=max(abs(p.drill - bb[j].drill) for p, j in zip(aa, idx)),
        )
    result["via_spans"] = dict(Counter(f"L{v.start + 1}-L{v.end + 1}" for v in a.vias))
    return result


def check_ipc(b):
    lines = next(DIR.glob("*.ipc")).read_text("utf8").splitlines()
    aliases = {m[1]: m[2] for line in lines if (m := re.search(r"^C\s+(\w+) replaces (.+)$", line))}
    ipc = [r for r in lines if r.startswith(("317", "327"))]
    xy = [(int(r[42:49]) * 0.00254, int(r[50:57]) * 0.00254) for r in ipc]
    pads = b.pads + b.vias
    distance, idx = correspondence([p.pos for p in pads], xy)
    errors = []
    for p, i in zip(pads, idx):
        line = ipc[i]
        ref = line[20:26].strip()
        num = line[27:31].strip()
        num = aliases.get(num, num)
        net = line[3:17].strip()
        if (net if net != "N/C" else "") != p.net or (ref, num) != (
            getattr(p, "ref", "VIA"),
            getattr(p, "number", ""),
        ):
            errors.append((p.ident, line))
    return dict(points=len(ipc), max_position_mm=float(distance.max()), wrong_name_or_net=errors)


def drills(b, archive):
    text = archive.read("Drill_PTH_Through_Via.DRL").decode()
    tools = dict(re.findall(r"^(T\d+)C([0-9.]+)", text, re.MULTILINE))
    xy = []
    diam = []
    for line in text.splitlines():
        if line in tools:
            bit = float(tools[line])
        elif line.startswith("X"):
            x, y = line[1:].split("Y")
            xy.append((float(x), float(y)))
            diam.append(bit)
    distance, idx = correspondence([np.subtract(v.pos, b.origin) for v in b.vias], xy)
    return dict(
        count=len(xy),
        max_position_mm=float(distance.max()),
        max_drill_difference_mm=max(abs(v.drill - diam[k]) for v, k in zip(b.vias, idx)),
    )


def artwork(archive, extension):
    text = archive.read(next(n for n in archive.namelist() if n.endswith("." + extension))).decode()
    artwork = GerberFile.from_string(text)
    shapes = []
    for o in artwork.objects:
        for p in o.to_primitives(unit=MM):
            if not p.polarity_dark:
                raise ValueError("This independent fixture uses only dark primitives")
            if isinstance(p, gp.Circle):
                g = Point(p.x, p.y).buffer(p.r, quad_segs=24)
            elif isinstance(p, gp.Line):
                g = LineString([(p.x1, p.y1), (p.x2, p.y2)]).buffer(p.width / 2, quad_segs=24)
            elif isinstance(p, gp.Rectangle):
                g = rotate(
                    box(p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2),
                    p.rotation,
                    use_radians=True,
                )
            elif isinstance(p, gp.ArcPoly) and not any(p.arc_centers):
                g = area_only(Polygon(p.outline))
            else:
                raise ValueError(f"Uncovered artwork primitive {type(p)}")
            shapes.append(g)
    return sh.union_all(shapes)


def compare_copper(a, b, archive):
    expected = [artwork(archive, ext) for ext in ("GTL", "G1", "G2", "GBL")]
    out = {}
    for board in (a, b):
        c = physical_copper(board, drilled=False)
        delta = np.subtract(a.outline.bounds[:2], board.outline.bounds[:2])
        results = []
        for k, g in enumerate(expected):
            imported = translate(
                sh.union_all([shape for (_, layer), shape in c.items() if layer == k]), *delta
            )
            difference = g.symmetric_difference(imported)
            name = f"{board.source_format}-L{k + 1}.wkt"
            (ARTIFACTS / name).write_text(sh.to_wkt(difference, rounding_precision=6), encoding="ascii")
            results.append(
                dict(
                    layer=k + 1,
                    gerber_mm2=g.area,
                    imported_mm2=imported.area,
                    xor_mm2=difference.area,
                    xor_percent=100 * difference.area / g.area,
                    largest_spot_mm2=max((p.area for p in sh.get_parts(difference)), default=0),
                )
            )
        out[board.source_format] = dict(
            layers=results, shorts=[(a, b, i + 1, p.area) for a, b, i, p in shorts(c)]
        )
    return out


def audit():
    check()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    design = open_design(DIR / "Loop0.epro2")
    result = {"loop0": []}
    for doc, filename in zip(
        design.boards, ["Main_Board", "Sensor_Board", "Charging_Coil", "Charger_Board"], strict=True
    ):
        a = design.read(doc.key)
        b = read_board(DIR / f"Loop0_{filename}.PcbDoc")
        result["loop0"].append(by_position(a, b))
    result["ipc"] = check_ipc(a)
    with zipfile.ZipFile(DIR / "Loop0_Charger_Board_gerber.zip") as z:
        result["drill"] = drills(a, z)
        result["copper"] = compare_copper(a, b, z)
    v1 = read_board(next(DIR.glob("*.epro")))
    with zipfile.ZipFile(next(DIR.glob("Gerber_PCB1*.zip"))) as z:
        result["avaota"] = {"board": v1.summary(), "drill": drills(v1, z)}
    result["ad_binary"] = read_board(DIR / "PCB_Business_Card.PrjPcb").summary()
    check()
    (ARTIFACTS / "boards.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8"
    )
    return result


if __name__ == "__main__":
    result = audit()
    print(result["ipc"], result["drill"], result["avaota"]["drill"])
    for key, data in result["copper"].items():
        print(
            key,
            "XOR %",
            [round(r["xor_percent"], 5) for r in data["layers"]],
            len(data["shorts"]),
            "overlaps",
        )
