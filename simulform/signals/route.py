"""Read back a routed path between two pads, preserving its stack and return-plane evidence."""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from dataclasses import dataclass, replace
from heapq import heappop, heappush

import shapely as sh
from shapely import LineString, Point

from ..board import DesignError
from ..copper import physical_copper
from ..scenario import bounded, resolve
from .field import microstrip, section
from .report import engineering as eng
from .schema import check_abort


@dataclass(frozen=True)
class Segment:
    ident: str
    layer: int
    length: float
    width: float
    curve: LineString | None = None
    next_layer: int | None = None


def connected_path(board, source, dest, materials):
    """Shortest routed centreline. A true overlap is required for every joint."""
    net = source.net
    for pad in (source, dest):
        if pad.lands and pad.shape(board.terminal_layer(pad)).is_empty:
            raise DesignError(f"{pad.name} 安装面没有可接触的铜面")
    traces = [q for q in board.traces if q.net == net and len(q.points) > 1]
    if not traces:
        raise DesignError("该网络没有可跟踪的走线")
    if len(traces) > 5000:
        raise DesignError("请选择较小的信号网络，最多 5000 条走线")
    paths = [LineString(q.points) for q in traces]
    copper = [q.shape() for q in traces]
    tree = sh.STRtree(copper)
    graph = defaultdict(list)
    contacts = [{} for t in traces]
    counter = itertools.count()

    def join(a, b, segment=None, cost=0.0):
        if segment:
            cost = segment.length
        graph[a].append((b, cost, segment, False))
        graph[b].append((a, cost, segment, True))

    def place(i, point):
        d = round(paths[i].project(point), 8)
        if d not in contacts[i]:
            contacts[i][d] = next(counter)
        return contacts[i][d]

    for i, path in enumerate(paths):
        place(i, Point(path.coords[0]))
        place(i, Point(path.coords[-1]))
        for j in tree.query(copper[i], predicate="intersects"):
            if i >= j or traces[i].layer != traces[j].layer:
                continue
            d1, d2 = sh.shortest_line(path, paths[j]).coords
            join(place(i, Point(d1)), place(j, Point(d2)), cost=math.dist(d1, d2))
    vias = [v for v in board.vias if v.net == net]
    through = [p for p in board.pads if p.net == net and p.drill and p.plated]
    nodes = {}
    for item in [source, dest, *vias, *[p for p in through if p.ident not in (source.ident, dest.ident)]]:
        groups = item.land_groups() if hasattr(item, "land_groups") else [(item.layers, item.shape())]
        connector = not hasattr(item, "outer") or item.drill and item.plated
        zsorted = sorted(item.layers)
        ids = {k: nodes.setdefault((item.ident, k), next(counter)) for k in zsorted}
        for layers, shape in groups:
            for i in tree.query(shape, predicate="intersects"):
                k = traces[i].layer
                if k in layers:
                    join(place(i, Point(item.pos)), ids[k])
        if connector:
            if item.drill <= 0:
                raise DesignError("过孔或通孔缺少孔径 " + item.ident)
            for a, b in itertools.pairwise(zsorted):
                join(
                    ids[a],
                    ids[b],
                    Segment(item.ident, a, float(materials.z[b] - materials.z[a]), item.drill, None, b),
                )
    from shapely.ops import substring

    for i, line in enumerate(paths):
        q = traces[i]
        sort = sorted(contacts[i].items())
        for (da, a), (db, b) in itertools.pairwise(sort):
            curve = substring(line, da, db)
            if curve.length < 1.0e-8:
                join(a, b)
            else:
                join(a, b, Segment(q.ident, q.layer, curve.length, q.width, curve))
    starts = {nodes[(source.ident, k)] for k in source.layers}
    ends = {nodes[(dest.ident, k)] for k in dest.layers}
    prev = {}
    distance = {i: 0.0 for i in starts}
    pending = []
    for n in starts:
        heappush(pending, (0.0, n))
    while pending:
        d, n = heappop(pending)
        if distance.get(n, math.inf) < d:
            continue
        if n in ends:
            route = []
            while n in prev:
                n, seg, backward = prev[n]
                if seg:
                    # Keep distances referenced to the electrical source, including
                    # paths that only use a reversed portion of an imported trace.
                    if backward:
                        if seg.curve is None:
                            seg = replace(seg, layer=seg.next_layer, next_layer=seg.layer)
                        else:
                            seg = replace(seg, curve=seg.curve.reverse())
                    route.append(seg)
            if not route:
                raise DesignError("两个焊盘间没有可量取的走线")
            return route[::-1], traces
        for m, cost, seg, backward in graph[n]:
            total = d + cost
            if distance.get(m, math.inf) > total:
                distance[m] = total
                prev[m] = (n, seg, backward)
                heappush(pending, (total, m))
    raise DesignError("两个焊盘之间未找到连续的走线与过孔。大面积铺铜和跨元件路径请使用板级求解。")


def route_options(board):
    by_net = defaultdict(list)
    traces = {t.net for t in board.traces if t.net}
    for p in board.pads:
        if p.net in traces and p.layers and (not p.drill or p.plated):
            by_net[p.net].append(p)
    return {k: pins for k, pins in sorted(by_net.items()) if len(pins) > 1}


def trace_mode(board, settings, materials, planes, ref, seg, unknown, *, er=None, field=False):
    """Shared stack and return-coverage calculation for one physical trace."""
    k, length = seg.layer, seg.length
    precise = settings.precise
    width = seg.width
    if width <= 0:
        raise DesignError("走线缺少有效线宽")
    thick = materials.copper_um[k] * 0.001
    choices = []
    for neighbor in (k - 1, k + 1):
        if not 0 <= neighbor < len(board.layers):
            continue
        plane = planes.get((ref, neighbor))
        covered = seg.curve.intersection(plane).length if plane is not None else 0.0
        height = abs(materials.z[k] - materials.z[neighbor]) - 0.5 * (
            thick + materials.copper_um[neighbor] * 0.001
        )
        choices.append((covered, neighbor, float(height)))
    choices.sort(key=lambda x: (-round(x[0], 7), x[2]))
    coverage, adj, h = choices[0]
    uncovered = max(0.0, length - coverage)
    interface = min(k, adj)
    default = board.layers[interface].er
    er = er if er is not None else default
    if er is None:
        if precise:
            raise DesignError("精确模式需要层间介电常数")
        er = 4.2
        unknown.add("介电常数按 4.2 估算")
    er = bounded(er, "相对介电常数", 1.0, 100.0)
    gaps = settings.gaps_mm
    if (len(gaps) <= interface or gaps[interface] is None) and board.layers[
        interface
    ].dielectric_mm is None:
        if precise:
            raise DesignError("精确模式需要所经介质层的实际厚度")
        unknown.add("层间距来自板厚和已知铜厚分配")
    upper = choices[1][2] if len(choices) == 2 and choices[1][0] >= 0.98 * length else None
    if len(choices) == 2 and upper is None:
        unknown.add("内层仅有一侧参考面，按单侧均匀介质估算")
    if precise and uncovered > max(0.005, 0.02 * length):
        raise DesignError("精确模式下相邻参考层存在缺口，请检查回流路径或选用快速估算")
    if upper is not None or len(choices) == 2 or field or precise:
        # A distant symmetric dielectric boundary replaces air for a buried trace with one reference.
        top = upper if upper is not None else (h * 20 if len(choices) == 2 else None)
        mode = section(float(width), h, float(thick), er, upper=top, resolution=26 if precise else 18).odd
        method = "2D"
    else:
        mode = microstrip(width, h, thick, er)
        method = "HJ"
    return mode, method, adj, h, thick, er, uncovered


def extract(project, spec, cancel=None):
    if not project or not isinstance(spec, dict):
        raise DesignError("走线提取需要对应的 PCB 工程")
    board = project.board
    stamp = spec.get("fingerprint", board.fingerprint)
    if stamp != board.fingerprint or spec.get("board_key", board.key) != board.key:
        raise DesignError("板图或工程已改变，需重新选取走线")
    a, b = (board.pad(spec.get(k, "")) for k in ("source", "destination"))
    if not a.net or a.net != b.net or a.ident == b.ident:
        raise DesignError("请选择同一信号网络上的两个不同焊盘")
    ref = spec.get("reference", "GND")
    if not ref or ref == a.net or ref not in board.nets:
        raise DesignError("请选择独立的参考地网络")
    if len(board.layers) < 2:
        raise DesignError("阻抗提取至少需要两层铜")
    settings = project.case.settings
    unresolved = [q for q in board.issues if q.blocking and q.net in (a.net, ref, "*")]
    if unresolved:
        raise DesignError("导入问题影响所选信号与参考层，请先查看导入检查\n" + str(unresolved[0]))
    materials = resolve(board, settings, {a.net, ref})
    notes = list(materials.assumptions)
    path, traces = connected_path(board, a, b, materials)
    planes = physical_copper(board, {ref})
    temp = settings.temperature_c
    rho = materials.rho_mm(temp)
    vias = set()
    totals = dict(length_mm=0.0, via_mm=0.0, r_ohm=0.0, l_h=0.0, c_f=0.0, delay_s=0.0, uncovered_mm=0.0)
    pieces = []
    unknown = set()
    layers = set()
    for seg in path:
        check_abort(cancel)
        k = seg.layer
        length = seg.length
        if seg.curve is None:
            vias.add(seg.ident)
            plating = materials.plating_um * 0.001
            area = math.pi * (seg.width + plating) * plating
            r = rho * length / area
            totals["via_mm"] += length
            totals["r_ohm"] += r
            pieces.append(
                dict(
                    ident=seg.ident,
                    layer=k + 1,
                    to_layer=seg.next_layer + 1,
                    length_mm=length,
                    r_ohm=r,
                    kind="via",
                )
            )
            continue
        totals["length_mm"] += length
        layers.add(k)
        width = seg.width
        mode, method, adj, h, thick, er, uncovered = trace_mode(
            board,
            settings,
            materials,
            planes,
            ref,
            seg,
            unknown,
            er=spec.get("er"),
            field=spec.get("field", False),
        )
        totals["uncovered_mm"] += uncovered
        r = rho * length / (thick * width)
        inductance = mode.l_h_m * length * 0.001
        capacitance = mode.c_f_m * length * 0.001
        delay = length * 0.001 / mode.velocity
        totals["r_ohm"] += r
        totals["l_h"] += inductance
        totals["c_f"] += capacitance
        totals["delay_s"] += delay
        pieces.append(
            dict(
                ident=seg.ident,
                layer=k + 1,
                kind="trace",
                centerline_mm=list(seg.curve.coords),
                reference_layer=adj + 1,
                method=method,
                length_mm=length,
                width_mm=width,
                thickness_mm=thick,
                gap_mm=h,
                er=er,
                uncovered_mm=uncovered,
                z0=mode.impedance,
                er_eff=mode.er_eff,
                r_ohm=r,
                c_f=capacitance,
                l_h=inductance,
                delay_s=delay,
            )
        )
    if not totals["delay_s"]:
        raise DesignError("未找到可求解的平面走线")
    totals["z0"] = math.sqrt(totals["l_h"] / totals["c_f"])
    totals["coverage_pct"] = 100 * (1 - totals["uncovered_mm"] / totals["length_mm"])
    totals["via_count"] = len(vias)
    if totals["uncovered_mm"] > 0.001:
        unknown.add("相邻参考面存在缺口，阻抗按连续参考面估算。不能据此认定回流完整。")
    if vias:
        unknown.add("走线长度和传播延迟不含过孔。孔筒计入直流电阻，孔寄生电感和电容未计。")
    other = max(0.0, sum(LineString(t.points).length for t in traces) - totals["length_mm"])
    totals["other_mm"] = other
    if other > 0.005:
        unknown.add(f"所选最短路径以外还有 {other:.4g} mm 的走线。未计支路负载与反射。")
    notes += sorted(unknown)
    notes += [
        "沿走线中心线计算，采用邻层参考面和准静态截面。未计阻焊、趋肤、弯角、粗糙度、焊盘边缘和连接器寄生。"
    ]
    return dict(
        board=board.title,
        board_key=board.key,
        fingerprint=board.fingerprint,
        source=a.name,
        destination=b.name,
        source_id=a.ident,
        destination_id=b.ident,
        condition=project.case.name,
        condition_signature=project.signature(project.index),
        er_override=spec.get("er"),
        field_requested=bool(spec.get("field")),
        temperature_c=temp,
        net=a.net,
        reference=ref,
        layers=sorted(i + 1 for i in layers),
        sections=pieces,
        assumptions=notes,
        **totals,
    )


def route_readings(path):
    return {
        "PCB 路径": path["net"] + "   " + path["source"] + " → " + path["destination"],
        "走线长度 / 过孔": f"{path['length_mm']:.5g} mm / {path['via_count']} 个",
        "直流电阻": eng(path["r_ohm"], "Ω"),
        "电感 / 电容": eng(path["l_h"], "H") + " / " + eng(path["c_f"], "F"),
        "等效阻抗 / 传播时间": eng(path["z0"], "Ω") + " / " + eng(path["delay_s"], "s"),
        "相邻参考面覆盖率": f"{path['coverage_pct']:.3f}%    缺口 {path['uncovered_mm']:.5g} mm",
    }


TARGETS = {
    "uart": {"RX": "串口发送 → 接收"},
    "spi": {"MOSI": "主机数据 MOSI", "SCK": "时钟 SCK", "CS": "片选 CS"},
    "i2c": {"SDA": "数据 SDA", "SCL": "时钟 SCL"},
    "adc": {"PIN": "运放 → 采样引脚"},
    "stm32f407": {"RC": "PA6 → 外部 RC → PA0"},
    "fe310": {"RC": "GPIO16 → 外部 RC → GPIO18"},
    "esp32": {"RC": "GPIO2 → 外部 RC → GPIO4"},
    "esp32c3": {"RC": "GPIO18 → 外部 RC → GPIO4"},
    "pair": {"AB": "A 输出 → B 输入", "BA": "B 输出 → A 输入"},
    "tdr": {"LINE": "信号传输线"},
}


def paths_for(key, project, specs, cancel=None):
    if not specs:
        return {}
    if not isinstance(specs, dict) or not set(specs) <= set(TARGETS.get(key, {})):
        raise DesignError("此实验不支持指定的 PCB 连接")
    return {k: extract(project, spec, cancel) for k, spec in specs.items()}


def wire(v, key):
    """Return the driver node and an extracted lumped pi interconnect."""
    r = v.get("_routes", {}).get(key)
    if not r:
        return key, []
    from .waves import fmt

    start = key + "_PCB"
    mid = key + "_SERIES"
    line = [
        f"Cpcb1_{key} {start} 0 {fmt(r['c_f'] * 0.5)}",
        f"Rpcb_{key} {start} {mid} {fmt(r['r_ohm'])}",
        f"Lpcb_{key} {mid} {key} {fmt(r['l_h'])}",
        f"Cpcb2_{key} {key} 0 {fmt(r['c_f'] * 0.5)}",
    ]
    return start, line


def add_provenance(c, routes, model, params):
    c.info["routes"] = routes
    readings = c.info.setdefault("readings", {})
    notes = c.info.setdefault("warnings", [])
    for k, path in routes.items():
        readings.update({k + " · " + name: txt for name, txt in route_readings(path).items()})
        label = f"{k} · 静态参数" if model == "rfline" else k
        if model == "rfline":
            notes.append(f"{k} 的以下说明仅针对静态参数提取。射频级联的损耗和过孔寄生按实验设置另算。")
        notes.extend(f"{label}  {n}" for n in path["assumptions"])
        if model in ("uart", "spi", "i2c", "adc"):
            notes.append(k + "  按集中 π 型 RLC 加入，器件外加电容需扣除已计入的走线电容。")
            if 6 * path["delay_s"] > params.get("edge", 2.0e-9):
                notes.append(k + "  走线延时相对边沿不可忽略，应另做分布参数分析。")
        if path["uncovered_mm"] > 0.005:
            c.info.setdefault("checks", {})["return_" + k] = False
    return c
