"""EasyEDA Pro PCB geometry, footprint placement, nets, final poured regions."""

import re
from collections import defaultdict
from math import isfinite

from shapely import LineString, Polygon

from ..board import Board, Component, DesignError, Layer, Pad, Region, Trace, Via, area_only
from .geometry import MIL, bend, contours, outline_from_edges, path_pts, spin
from .pro_records import Document


def stack(rows):
    copper = {
        i: d
        for i, d in rows["LAYER"]
        if d.get("layerType") in ("TOP", "BOTTOM", "SIGNAL", "PLANE") and d.get("use", True)
    }
    ids = sorted(copper, key=lambda i: -1 if i == 1 else 9999 if i == 2 else i)
    phys = dict(rows["LAYER_PHYS"])
    depths = sorted(phys, key=lambda i: phys[i].get("zIndex", 0))
    result = []
    for n, k in enumerate(ids):
        thickness = (phys.get(k, {}).get("thickness") or 0) * MIL * 1000
        gap = er = None
        if k in depths and n + 1 < len(ids) and ids[n + 1] in depths:
            die = depths[depths.index(k) + 1 : depths.index(ids[n + 1])]
            if die and all(i not in copper and phys[i].get("thickness", 0) > 0 for i in die):
                gap = sum(phys[i]["thickness"] for i in die) * MIL
                er = phys[die[0]].get("permittivity") or None
        result.append(Layer(copper[k]["layerName"], thickness or None, gap, er))
    return result, {k: n for n, k in enumerate(ids)}


def via_spans(rows, layers):
    spans = {}
    for _, rule in rows["RULE"]:
        context = rule.get("ruleContext")
        if isinstance(context, dict):
            for entry in context.get("blinds", {}).get("content", []):
                a, b = layers.get(entry.get("staLayerId")), layers.get(entry.get("endLayerId"))
                if a is not None and b is not None:
                    spans[entry["name"]] = min(a, b), max(a, b)
    return spans


def add_vias(board, rows, layers):
    spans = via_spans(rows, layers)
    for ident, d in rows["VIA"] + rows["BLIND_VIA"]:
        rule = d.get("ruleName", "")
        if d.get("viaType") in ("NORMAL", "THROUGH") or (d.get("viaType") == "SUTURE" and len(layers) == 2):
            a, b = 0, len(layers) - 1
        elif rule in spans:
            a, b = spans[rule]
        elif match := re.fullmatch(r"L(\d+)-L(\d+)", rule or "", re.IGNORECASE):
            a, b = int(match[1]) - 1, int(match[2]) - 1
        else:
            a, b = layers.get(d.get("startLayerId")), layers.get(d.get("endLayerId"))
        board.vias.append(
            Via(
                ident,
                d.get("netName") or "",
                (d["centerX"] * MIL, d["centerY"] * MIL),
                d["viaDiameter"] * MIL,
                d["holeDiameter"] * MIL,
                a,
                b,
                tuple(layers[i] for i in d.get("unusedInnerLayers", []) if i in layers),
            )
        )


def place_pad(board, layers, ident, d, net, ref="", center=(0.0, 0.0), angle=0.0, bottom=False):
    sign = -1 if bottom else 1

    def transform(x, y):
        return spin(x, y * sign, angle, center)

    layer = d["layerId"]
    if layer == 12:
        active = tuple(i for k, i in layers.items() if k not in (d.get("unusedInnerLayers") or []))
    else:
        layer = 3 - layer if bottom and layer in (1, 2) else layer
        active = (layers[layer],) if layer in layers else ()
    pad_ang = angle + sign * (d.get("padAngle") or 0)
    shape = d["defaultPad"]
    t = shape["padType"]
    hole = d.get("hole") or {}
    hx, hy = (hole.get("width") or 0) * MIL, (hole.get("height") or 0) * MIL
    drill = min(hx, hy) if hx and hy else max(hx, hy)
    slot = max(hx, hy) if hole.get("holeType") == "SLOT" else 0.0
    slot_angle = pad_ang + sign * (d.get("relativeAngle") or 0) + (90 if hy > hx else 0)
    pos = transform(d["centerX"] * MIL, d["centerY"] * MIL)
    offset = ((d.get("padOffsetX") or 0) * MIL, (d.get("padOffsetY") or 0) * MIL)
    copper_pos = spin(offset[0], offset[1] * sign, pad_ang, pos)
    polygon = None
    if t in ("POLY", "POLYGON"):
        polygon = area_only(Polygon([transform(x, y) for x, y in path_pts(shape["path"])]))
        x, y, x1, y1 = polygon.bounds
        w, h = x1 - x, y1 - y
    else:
        w, h = shape["width"] * MIL, shape["height"] * MIL
        if t not in ("RECT", "ELLIPSE", "OVAL", "ROUND"):
            board.warn("未识别焊盘类型 " + str(t), net, ident)
    if d.get("specialPad"):
        board.warn("分层异形焊盘需要核对铜层轮廓", net, ident)
    kind = "oval" if t in ("ELLIPSE", "OVAL", "ROUND") else "rect"
    radius = min(w, h) * 0.005 * (shape.get("radius") or 0)
    board.pads.append(
        Pad(
            ident,
            ref,
            str(d.get("num") or ""),
            net,
            copper_pos,
            active,
            w,
            h,
            pad_ang,
            kind,
            radius,
            drill,
            slot,
            slot_angle,
            d.get("plated", True),
            polygon,
            pos if drill else None,
        )
    )


def _footprint_base(fp, center, angle, bottom):
    """Where the library's (0, 0) lands when its CANVAS origin is placed at center."""
    if not fp.rows["CANVAS"]:
        return center
    canvas = fp.rows["CANVAS"][-1][1]
    x = float(canvas.get("originX") or 0) * MIL
    y = float(canvas.get("originY") or 0) * MIL
    if not (isfinite(x) and isfinite(y)):
        raise DesignError(f"封装 {fp.title or fp.uid} 的原点坐标无效")
    # Subtract the anchor in library coordinates, mirror Y on the back,
    # then rotate. Fold this translation into the shared placement base.
    return spin(-x, y if bottom else -y, angle, center)


def add_components(board, rows, layers, footprints):
    attrs = defaultdict(dict)
    for _, d in rows["ATTR"]:
        attrs[d.get("parentId")][d["key"]] = d.get("value")
    links = defaultdict(dict)
    numbered = defaultdict(dict)
    for key, d in rows["PAD_NET"]:
        comp, num, *pid = key
        net = d.get("padNet") or ""
        if pid and pid[0]:
            links[comp][pid[0]] = net
        numbered[comp][str(num)] = net
    for cid, d in rows["COMPONENT"]:
        a = {**(d.get("attrs") or {}), **attrs[cid]}
        device = footprints.get(("device", a.get("Device")))
        if device:
            a = {**device.attributes, **a}
        ref = a.get("Designator") or cid
        footprint = a.get("Footprint")
        fp = footprints.get(footprint)
        center = d["x"] * MIL, d["y"] * MIL
        angle = d.get("angle") or 0
        bottom = d["layerId"] == 2
        board.components.append(
            Component(
                ref,
                center,
                len(layers) - 1 if bottom else 0,
                angle,
                (fp.title if fp else None) or footprint or "",
                a.get("Value") or a.get("Name") or "",
                a.get("Manufacturer Part") or "",
            )
        )
        if not fp:
            for net in set(numbered[cid].values()) or {"*"}:
                board.warn(f"缺少封装 {footprint or cid}", net, ref)
            continue
        base = _footprint_base(fp, center, angle, bottom)
        used = set()
        for pid, p in fp.rows["PAD"]:
            num = str(p.get("num", ""))
            net = links[cid].get(pid, numbered[cid].get(num, p.get("netName") or ""))
            used.add(num)
            place_pad(board, layers, f"{cid}/{pid}", p, net, ref, base, angle, bottom)
        for pid, v in fp.rows["VIA"]:
            # A via inside a footprint uses its primitive ID as PAD_NET's pin.
            used.add(pid)
            xy = spin(v["centerX"] * MIL, v["centerY"] * MIL * (-1 if bottom else 1), angle, base)
            net = links[cid].get(pid, numbered[cid].get(pid, v.get("netName") or ""))
            ends = (0, len(layers) - 1) if v.get("viaType") == "NORMAL" else (None, None)
            board.vias.append(
                Via(f"{cid}/{pid}", net, xy, v["viaDiameter"] * MIL, v["holeDiameter"] * MIL, *ends)
            )
        for num in set(numbered[cid]) - used:
            board.warn("封装中找不到对应焊盘", numbered[cid][num], f"{ref}.{num}")
        for key, s in fp.rows["POLY"]:
            if s.get("layerId") in (3, 4):
                side = len(layers) - 1 if (s["layerId"] == 4) != bottom else 0
                try:
                    points = tuple(
                        spin(x, -y if bottom else y, angle, base) for x, y in path_pts(s["path"])
                    )
                    if len(points) > 1:
                        board.silk.append(Trace(f"{cid}/{key}", "", side, points, s["width"] * MIL))
                except (ValueError, TypeError, IndexError):
                    board.warn("封装丝印指令未覆盖", ident=ref, blocking=False)
    for pid, p in rows["PAD"]:
        place_pad(board, layers, pid, p, p.get("netName") or "")


def add_shapes(board, rows, layers):
    edges = []
    for tag in ("LINE", "ARC", "POLY"):
        for ident, d in rows[tag]:
            k = d["layerId"]
            if k not in layers and k not in (3, 4, 11):
                continue
            net = d.get("netName") or ""
            try:
                if tag == "POLY":
                    pts = path_pts(d["path"])
                else:
                    pts = bend(
                        (d["startX"] * MIL, d["startY"] * MIL),
                        (d["endX"] * MIL, d["endY"] * MIL),
                        d.get("angle", d.get("arcAngle", 0)) if tag == "ARC" else 0,
                    )
                if len(pts) < 2:
                    raise DesignError("缺少路径端点")
            except (ValueError, TypeError, IndexError) as ex:
                board.warn(f"读取路径失败 {ex}", net, ident, blocking=k not in (3, 4))
                continue
            if k == 11:
                edges.append(pts)
            elif k in (3, 4):
                board.silk.append(
                    Trace(ident, "", 0 if k == 3 else len(layers) - 1, tuple(pts), d["width"] * MIL)
                )
            else:
                board.traces.append(Trace(ident, net, layers[k], tuple(pts), d["width"] * MIL))
    for tag in ("FILL", "TEARDROP", "SOLIDREGION"):
        for ident, d in rows[tag]:
            k, net = d["layerId"], d.get("netName") or ""
            if k not in layers and k not in (11, 12):
                continue
            shape = contours(d["path"])
            if k == 12:
                board.holes.append(shape)
            elif k == 11:
                edges.append(list(shape.exterior.coords))
            elif not shape.is_empty:
                board.regions.append(Region(ident, net, layers[k], shape))
    outline_from_edges(board, edges)
    # POURED holds manufactured copper at ten times the LINE unit. Some exports
    # retain old, orphaned fills. Match the *exact* parent ID, never by index.
    poured = defaultdict(list)
    for key, d in rows["POURED"]:
        poured[key].extend(d.get("pourFill") or [])
    for ident, d in rows["POUR"]:
        net, k = d.get("netName") or "", d["layerId"]
        if k not in layers:
            board.warn("覆铜引用了无效铜层", net, ident)
            continue
        if ident not in poured:
            board.warn(
                "缺少已填充铜面，请在 EDA 重新铺铜后导出", net or "无网络", ident, blocking=bool(net)
            )
            continue
        for n, fill in enumerate(poured[ident]):
            paths = fill["path"]
            try:
                if fill.get("fill", True):
                    g = contours(paths, MIL * 10)
                    # In Pro 2 the finite-width contour is stored inset by
                    # half the minimum pour width. Legacy strokes are explicit.
                    width = (d.get("pourType") or {}).get("fineness", 0)
                    if width:
                        g = g.buffer(width * MIL / 2, quad_segs=12)
                else:
                    import shapely as sh

                    g = sh.union_all(
                        [
                            LineString(path_pts(p, MIL * 10)).buffer(fill["strokeWidth"] * MIL * 5)
                            for p in paths
                        ]
                    )
                if g.is_empty:
                    continue
                if not board.outline.is_empty and (
                    board.outline.distance(g) > 0.5 or g.area > board.outline.area * 1.05
                ):
                    raise DesignError("铜面与板框比例不一致")
                board.regions.append(Region(f"{ident}/{n}", net, layers[k], g))
            except (ValueError, TypeError, IndexError) as ex:
                board.warn(f"覆铜解析失败 {ex}", net, ident)


def read_pro(doc: Document, footprints, format_name):
    rows = doc.rows
    stackup, layers = stack(rows)
    board = Board(doc.title, format_name, stackup, key=doc.uid)
    if rows["CANVAS"]:
        canvas = rows["CANVAS"][-1][1]
        board.origin = (canvas.get("originX") or 0) * MIL, (canvas.get("originY") or 0) * MIL
    board.declared_nets.update(k for k, _ in rows["NET"] if k)
    add_components(board, rows, layers, footprints)
    add_vias(board, rows, layers)
    add_shapes(board, rows, layers)
    return board.finish()
