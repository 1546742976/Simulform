"""Find co-directed, edge-coupled portions of two routed centre lines."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from itertools import pairwise, zip_longest

from ..board import DesignError
from ..copper import physical_copper
from ..scenario import resolve
from .field import section
from .route import connected_path
from .schema import check_abort
from .si_channel import Line, from_route


class NoCorridor(DesignError):
    """No eligible co-directed parallel pair on these paths."""


@dataclass(frozen=True)
class Pair:
    """In a pair first and second mean even and odd, elsewhere P and N."""

    first: Line
    second: Line
    coupled: bool = False


@dataclass(frozen=True)
class Strip:
    start: tuple[float, float]
    dx: float
    dy: float
    length: float
    offset: float
    layer: int
    width: float
    copper: float
    height: float
    upper: float | None
    er: float
    ref: int
    r_per_mm: float


@dataclass(frozen=True)
class Corridor:
    a: float
    b: float
    length: float
    gap: float
    strip: Strip


def _strips(board, materials, planes, path):
    """Directed straight pieces of the very route used by route.extract."""
    source, dest = (board.pad(path[k]) for k in ("source", "destination"))
    segs, _ = connected_path(board, source, dest, materials)
    if len(segs) != len(path["sections"]):
        raise DesignError("选定路径已经改变，请重新提取走线")
    pos = source.pos
    offset = 0.0
    result = []
    for seg, part in zip(segs, path["sections"], strict=True):
        if seg.curve is None:
            continue
        if seg.ident != part["ident"]:
            raise DesignError("所选导线顺序发生变化，请重新选点")
        coords = list(seg.curve.coords)
        if math.dist(pos, coords[-1]) < math.dist(pos, coords[0]):
            coords.reverse()
        pos = coords[-1]
        ref = part["reference_layer"] - 1
        upper = None
        k = seg.layer
        if 0 < k < len(board.layers) - 1:
            other = 2 * k - ref
            plane = planes.get((path["reference"], other))
            if plane is not None and seg.curve.intersection(plane).length >= 0.98 * seg.length:
                upper = (
                    abs(materials.z[k] - materials.z[other])
                    - (materials.copper_um[k] + materials.copper_um[other]) * 0.0005
                )
            else:
                upper = 20 * part["gap_mm"]
        for p, q in pairwise(coords):
            length = math.dist(p, q)
            if length < 1e-9:
                continue
            result.append(
                Strip(
                    p,
                    (q[0] - p[0]) / length,
                    (q[1] - p[1]) / length,
                    length,
                    offset,
                    k,
                    part["width_mm"],
                    part["thickness_mm"],
                    part["gap_mm"],
                    upper,
                    part["er"],
                    ref,
                    part["r_ohm"] / seg.length,
                )
            )
            offset += length
    return result


def _overlap(a, b):
    if a.layer != b.layer or a.ref != b.ref or a.upper != b.upper:
        return None
    if abs(a.dx * b.dy - a.dy * b.dx) > 1e-5 or a.dx * b.dx + a.dy * b.dy <= 0:
        return None
    if not math.isclose(a.width, b.width, rel_tol=1e-5) or not math.isclose(a.er, b.er, rel_tol=1e-6):
        return None
    x, y = b.start[0] - a.start[0], b.start[1] - a.start[1]
    offset = x * a.dx + y * a.dy
    start = max(0.0, offset)
    length = min(a.length, offset + b.length) - start
    if length < 0.05:
        return None
    gap = abs(y * a.dx - x * a.dy) - (a.width + b.width) / 2
    if gap <= 0.0:
        raise DesignError("两条信号走线在同层接触，无法作为独立的耦合线分析")
    if not 0.001 <= gap / a.height <= 25:
        return None
    return Corridor(a.offset + start, b.offset + start - offset, length, gap, a)


def _corridors(aa, bb, cancel):
    """Select non-overlapping spans along both routes. Ignore ambiguous turns."""
    if len(aa) * len(bb) > 500_000:
        raise DesignError("折线片段组合过多，请选取较短的信号区间")
    possible = []
    for a in aa:
        check_abort(cancel)
        for b in bb:
            overlap = _overlap(a, b)
            if overlap:
                possible.append(overlap)
    kept = []
    # Smaller separations take priority where the routes fold back on themselves.
    for seg in sorted(possible, key=lambda x: (x.gap, -x.length)):
        for prev in kept:
            if (seg.a + seg.length <= prev.a + 1e-7 and seg.b + seg.length <= prev.b + 1e-7) or (
                prev.a + prev.length <= seg.a + 1e-7 and prev.b + prev.length <= seg.b + 1e-7
            ):
                continue
            break
        else:
            kept.append(seg)
            if len(kept) > 48:
                raise DesignError("平行区间超过 48 段，请减少选取的耦合范围")
    if not kept:
        raise NoCorridor("没有同层、同向、等宽且共用参考面的平行直段。请检查 P、N 两端方向或手动输入截面。")
    return sorted(kept, key=lambda x: x.a), len(possible) - len(kept)


def _pair_line(geometry, resolution, cancel):
    check_abort(cancel)
    seg = geometry
    strip = seg.strip
    field = section(
        round(float(strip.width), 9),
        round(float(strip.height), 9),
        round(float(strip.copper), 9),
        float(strip.er),
        round(float(seg.gap), 9),
        strip.upper,
        resolution=resolution,
    )
    check_abort(cancel)

    def piece(mode):
        return Line(
            mode.impedance,
            seg.length * 0.001 / mode.velocity,
            seg.length * 0.001,
            seg.length * strip.r_per_mm,
        )

    pair = Pair(piece(field.even), piece(field.odd), True)
    a, b = field.even, field.odd
    info = dict(
        length_mm=float(seg.length),
        width_mm=float(strip.width),
        gap_mm=float(seg.gap),
        height_mm=float(strip.height),
        upper_mm=None if strip.upper is None else float(strip.upper),
        copper_um=float(strip.copper * 1000),
        er=float(strip.er),
        layer=strip.layer + 1 if strip.layer >= 0 else None,
        p_offset_mm=float(seg.a),
        n_offset_mm=float(seg.b),
        cells=field.cells,
        resolution=resolution,
        even_ohm=a.impedance,
        odd_ohm=b.impedance,
        even_delay_s=pair.first.delay,
        odd_delay_s=pair.second.delay,
        kl=(a.l_h_m - b.l_h_m) / (a.l_h_m + b.l_h_m),
        kc=(b.c_f_m - a.c_f_m) / (a.c_f_m + b.c_f_m),
    )
    return pair, info


def _between(path, start, end):
    """Extract delay and resistance of an uncoupled portion, including vias."""
    length = 0.0
    for piece in from_route(path):
        d = piece.length * 1e3
        if d == 0:
            # Each lead is separated from the next by a positive-length
            # coupled span. The barrels at either boundary belong to this
            # lead, including a zero-length lead between two such spans.
            if start - 1e-7 <= length <= end + 1e-7:
                yield piece
            continue
        use = min(length + d, end) - max(length, start)
        length += d
        if use > 1e-7:
            fraction = use / d
            yield replace(
                piece,
                length=piece.length * fraction,
                delay=piece.delay * fraction,
                resistance=piece.resistance * fraction,
            )


def geometry(v, project, cancel):
    routes = v.get("_routes", {})
    n = v["resolution"]
    check_abort(cancel)
    if not routes:
        upper = v["upper_mm"] if v["geometry"] == "stripline" else None
        strip = Strip(
            (0, 0),
            1,
            0,
            v["length_mm"],
            0.0,
            -1,
            v["width_mm"],
            v["copper_um"] * 0.001,
            v["height_mm"],
            upper,
            v["er"],
            -1,
            0.0,
        )
        pair, info = _pair_line(Corridor(0.0, 0.0, strip.length, v["gap_mm"], strip), n, cancel)
        return [pair], [info], ["按对称等宽截面求解。手填线路忽略铜损、介质损耗和连接器。"]
    if set(routes) != {"P", "N"}:
        raise DesignError("需要同时选定 P 和 N 两条 PCB 走线")
    p, m = routes["P"], routes["N"]
    if p["net"] == m["net"] or p["reference"] != m["reference"]:
        raise DesignError("请选择两个不同信号网络和共同参考网络")
    if project.case.settings.precise:
        n = max(n, 26)
    materials = resolve(project.board, project.case.settings, {p["net"], m["net"], p["reference"]})
    planes = physical_copper(project.board, {p["reference"]})
    a, b = (_strips(project.board, materials, planes, path) for path in (p, m))
    parts, skipped = _corridors(a, b, cancel)
    entries = []
    info = []
    prev_a = prev_b = 0.0

    def add_leads(sa, sb):
        left = _between(p, prev_a, sa)
        right = _between(m, prev_b, sb)
        for pp, nn in zip_longest(left, right, fillvalue=Line(0.0, 0.0, 0.0)):
            entries.append(Pair(pp, nn))

    for corridor in parts:
        add_leads(corridor.a, corridor.b)
        pair, record = _pair_line(corridor, n, cancel)
        entries.append(pair)
        info.append(record)
        prev_a, prev_b = corridor.a + corridor.length, corridor.b + corridor.length
    add_leads(p["length_mm"], m["length_mm"])
    for key, path in (("first", p), ("second", m)):
        length = sum(getattr(s, key).length for s in entries) * 1e3
        resistance = sum(getattr(s, key).resistance for s in entries)
        if not math.isclose(length, path["length_mm"], abs_tol=1e-5) or not math.isclose(
            resistance, path["r_ohm"], rel_tol=1.1e-5, abs_tol=1e-9
        ):
            raise DesignError("耦合区分段与原走线的长度或总电阻不符，请检查重叠走线与过孔")
    notes = [
        "从板图识别同层、同向、等宽、同介质且共用参考层的平行直段，取至少 0.05 mm、边距不超过参考层间距 25 倍的区间。其余部分仅保留各自的单线阻抗和延时。",
        "采用板图提取的截面和长度，忽略手填几何。铜与孔筒计直流电阻，未计弯角耦合和过孔寄生。",
    ]
    if skipped:
        notes.append(f"舍弃 {skipped} 个重叠或次序相冲的候选段，优先计入较近的线对。")
    if n != v["resolution"]:
        notes.append("精确模式按单线提取的相同精度，将耦合截面网格密度提高至 26。")
    return entries, info, notes
