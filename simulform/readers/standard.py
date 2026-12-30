"""EasyEDA Standard PCB JSON and ZIP. Coordinates use 10 mil, Y increases down."""

import json
import re
from math import asin, atan2, degrees, dist, pi
from pathlib import PurePosixPath

import shapely as sh
from shapely import Point, Polygon

from ..board import Board, Component, DesignError, Layer, Pad, Region, Trace, Via, area_only
from .geometry import bend, outline_from_edges

UNIT = 0.254
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def standard_files(files):
    for name, blob in files.items():
        if not name.lower().endswith(".json"):
            continue
        obj = json.loads(blob.decode("utf-8-sig"))
        if not isinstance(obj, dict):
            continue
        obj = obj.get("dataStr", obj)
        if isinstance(obj, str):
            obj = json.loads(obj)
        if isinstance(obj, dict) and "shape" in obj and str(obj.get("head", {}).get("docType")) == "3":
            yield name, PurePosixPath(name).stem, obj


def xy(x, y):
    return float(x) * UNIT, -float(y) * UNIT


def coords(raw):
    seq = re.findall(NUMBER, raw)
    return [xy(x, y) for x, y in zip(seq[::2], seq[1::2], strict=True)]


def paths(raw):
    tokens = re.findall(NUMBER + r"|[A-Za-z]", raw)
    i = 0
    pts = []
    mode = "M"
    while i < len(tokens):
        if tokens[i].isalpha():
            mode = tokens[i]
            i += 1
        if mode in ("Z", "z"):
            if pts:
                pts.append(pts[0])
                yield pts
                pts = []
            mode = "M"
        elif mode in ("M", "L"):
            if mode == "M" and pts:
                yield pts
                pts = []
            pts.append(xy(*tokens[i : i + 2]))
            i += 2
            mode = "L"
        elif mode == "A":
            rx, ry, _, large, reverse, x, y = map(float, tokens[i : i + 7])
            if abs(rx - ry) > 0.00001 or rx <= 0:
                raise DesignError("暂未支持标准版椭圆弧")
            target = xy(x, y)
            angle = 2 * asin(min(1.0, dist(pts[-1], target) / (2 * rx * UNIT)))
            if large:
                angle = 2 * pi - angle
            pts.extend(bend(pts[-1], target, degrees(-angle if reverse else angle))[1:])
            i += 7
        else:
            raise DesignError(f"标准版路径含未支持的指令 {mode}")
    if pts:
        yield pts


def filled(lines):
    # An area can contain many independent islands or nested holes (even-odd).
    parts = []
    for line in lines:
        shape = Polygon()
        for pts in paths(line):
            if len(pts) >= 3:
                shape = shape.symmetric_difference(area_only(Polygon(pts)))
        parts.append(shape)
    return area_only(sh.union_all(parts))


def read_standard(raw, title):
    inner = sorted(
        [
            v
            for q in raw.get("layers", [])
            if (v := q.split("~"))
            and v[0].isdigit()
            and 21 <= int(v[0]) <= 52
            and len(v) > 5
            and v[5] == "true"
        ],
        key=lambda v: int(v[0]),
    )
    layer_ids = ["1", *[v[0] for v in inner], "2"]
    layers = {k: i for i, k in enumerate(layer_ids)}
    b = Board(title, "EasyEDA Std", [Layer(v) for v in ["Top", *[s[1] for s in inner], "Bottom"]])
    b.origin = xy(raw["head"].get("x", 0), raw["head"].get("y", 0))
    edges = []

    def handle(r, ref=""):
        tag = r[0]
        if tag == "PAD":
            pos = xy(*r[2:4])
            w, h = float(r[4]) * UNIT, float(r[5]) * UNIT
            active = tuple(range(len(layers))) if r[6] == "11" else (layers.get(r[6], -1),)
            drill = float(r[9] or 0) * 2 * UNIT
            shape = "oval" if r[1] in ("ELLIPSE", "OVAL") else "rect"
            poly = area_only(Polygon(coords(r[10]))) if r[1] == "POLYGON" else None
            slot = float(r[13] or 0) * UNIT if len(r) > 13 else 0.0
            ends = coords(r[14]) if len(r) > 14 and r[14] else []
            a = degrees(atan2(ends[1][1] - ends[0][1], ends[1][0] - ends[0][0])) if len(ends) > 1 else 0.0
            b.pads.append(
                Pad(
                    r[12],
                    ref,
                    r[8],
                    r[7],
                    pos,
                    active,
                    w,
                    h,
                    float(r[11] or 0),
                    shape,
                    0.0,
                    drill,
                    slot,
                    a,
                    len(r) <= 15 or r[15] != "N",
                    poly,
                )
            )
        elif tag == "VIA":
            b.vias.append(
                Via(r[6], r[4], xy(*r[1:3]), float(r[3]) * UNIT, float(r[5]) * 2 * UNIT, 0, len(layers) - 1)
            )
        elif tag == "HOLE":
            b.holes.append(Point(xy(*r[1:3])).buffer(float(r[3]) * UNIT))
        elif tag in ("ARC", "TRACK", "CIRCLE"):
            if tag == "CIRCLE":
                k, ident, net, width = r[5], r[6], r[7] if len(r) > 7 else "", float(r[4]) * UNIT
                points = list(Point(xy(*r[1:3])).buffer(float(r[3]) * UNIT, quad_segs=40).exterior.coords)
            else:
                k = r[2]
                if k not in layers and k not in ("3", "4", "10"):
                    return
                points = coords(r[4]) if tag == "TRACK" else next(paths(r[4]), [])
                ident, net, width = r[5 if tag == "TRACK" else 6], r[3], float(r[1]) * UNIT
            if k == "10":
                edges.append(points)
            elif k in layers:
                b.traces.append(Trace(ident, net, layers[k], tuple(points), width))
            elif k in ("3", "4") and len(points) > 1:
                b.silk.append(Trace(ident, net, 0 if k == "3" else len(layers) - 1, tuple(points), width))
        elif tag == "SOLIDREGION":
            if r[4] == "npth":
                b.holes.append(filled([r[3]]))
            elif r[1] in layers and r[4] == "solid":
                b.regions.append(Region(r[5], r[2], layers[r[1]], filled([r[3]])))
        elif tag == "COPPERAREA" and r[2] in layers:
            groups = json.loads(r[10] or "[]") if len(r) > 10 else []
            g = filled([s for group in groups for s in group])
            if g.is_empty:
                b.warn("缺少标准版实际覆铜，请重新铺铜", r[3], r[7])
            else:
                b.regions.append(Region(r[7], r[3], layers[r[2]], g))

    for line in raw["shape"]:
        head, *items = line.split("#@$")
        r = head.split("~")
        if r[0] != "LIB":
            handle(r)
            continue
        sub = [s.split("~") for s in items]
        text = {s[1]: s[10] for s in sub if s[0] == "TEXT" and len(s) > 10}
        props = r[3].split(chr(96))
        attrs = dict(zip(props[::2], props[1::2]))
        ref = text.get("P") or r[6]
        side = 0 if r[7] == "1" else len(layers) - 1
        b.components.append(
            Component(
                ref,
                xy(*r[1:3]),
                side,
                float(r[4] or 0),
                attrs.get("package", ""),
                text.get("N", ""),
                attrs.get("Manufacturer Part", ""),
            )
        )
        for s in sub:
            handle(s, ref)
    outline_from_edges(b, edges)
    return b.finish()
