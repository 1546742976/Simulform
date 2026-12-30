"""Altium ASCII and OLE PCB documents share the same geometry builder."""

import re
from collections import defaultdict
from math import atan2, hypot, isclose, isfinite, pi, radians

from shapely import Polygon, box
from shapely.affinity import rotate

from ..board import Board, Component, DesignError, Layer, Pad, Region, Trace, Via, area_only, capsule
from .altium_binary import MAGIC, UNIT, layer_id, properties, read_binary
from .geometry import MIL, arc, spin


def decode_text(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf16")
    for enc in ("utf-8-sig", "gb18030", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin1")


def ascii_records(data):
    out = defaultdict(list)
    for line in decode_text(data).splitlines():
        if line.strip().upper().lstrip("|").startswith("RECORD="):
            r = properties(line.strip())
            out[r.pop("RECORD").title()].append(r)
    if not out["Board"]:
        raise DesignError("未识别 AD 板图，请提供原始 PCB 6 或 ASCII PcbDoc")
    return out


def mm(value):
    if isinstance(value, (float, int)):
        return float(value)
    s = value.strip().lower()
    if s.endswith("mm"):
        return float(s[:-2])
    if s.endswith("inch"):
        return float(s[:-4]) * 25.4
    return float(s.removesuffix("mil")) * MIL


def num(r, k):
    return float(r.get(k) or 0)


def position(r, suffix=""):
    return mm(r["X" + suffix]), mm(r["Y" + suffix])


def outline(r):
    pts = []
    i = 0
    while "VX" + str(i) in r:
        s = str(i)
        p = (mm(r["VX" + s]), mm(r["VY" + s]))
        if r.get("KIND" + s) == "1" and mm(r.get("R" + s, 0)) > 0:
            c = mm(r["CX" + s]), mm(r["CY" + s])
            a = atan2(p[1] - c[1], p[0] - c[0])
            radius = mm(r["R" + s])
            start, end = num(r, "SA" + s), num(r, "EA" + s)
            sweep = radians((end - start) % 360 or 360.0)

            def angular_distance(deg, a=a):
                return abs((radians(deg) - a + pi) % (2 * pi) - pi)

            if angular_distance(end) < angular_distance(start):
                sweep = -sweep
            # The angles in text exports are rounded to tenths of a degree.
            # Use the next actual vertex to recover the arc endpoint.
            ns = str(i + 1) if "VX" + str(i + 1) in r else "0"
            q = mm(r["VX" + ns]), mm(r["VY" + ns])
            b = atan2(q[1] - c[1], q[0] - c[0])
            if abs(hypot(q[0] - c[0], q[1] - c[1]) - radius) < 0.002:
                da = (b - a - sweep + pi) % (2 * pi) - pi
                if abs(da) < 0.02:
                    sweep += da
            pts.extend(arc(c, radius, a, sweep)[:-1])
        else:
            pts.append(p)
        i += 1
    return area_only(Polygon(pts)) if len(pts) >= 3 else Polygon()


def _v9_layers(info):
    """Map ordered V9 copper records back to the numbered PCB 6 layer IDs."""
    by_name = {}
    by_id = {}
    for k in info:
        if not re.fullmatch(r"V9_STACK_LAYER\d+_COPTHICK", k):
            continue
        pre = k.removesuffix("COPTHICK")
        index = int(pre.split("LAYER")[1].strip("_"))
        name = info.get(pre + "NAME", "")
        if name:
            by_name[name] = index if name not in by_name else None
        code = info.get(pre + "LAYERID", "").strip()
        if not code.isdecimal():
            continue
        code = int(code)
        if 0x01000001 <= code <= 0x0100001F:
            by_id[code - 0x01000000] = index
        elif code == 0x0100FFFF:
            by_id[32] = index
        elif 0x01010001 <= code <= 0x01010010:
            by_id[code - 0x01010000 + 38] = index
    return by_id, by_name


def stackup(info, r):
    ids = []
    v9, names = _v9_layers(info)
    n = 1
    while n not in ids and (1 <= n <= 32 or 39 <= n <= 54):
        ids.append(n)
        if n == 32:
            break
        n = int(info.get(f"LAYER{n}NEXT", 0) or 0)
    if ids[-1] != 32 and 1 in v9 and 32 in v9:
        ordered = sorted(v9, key=v9.get)
        if ordered[0] == 1 and ordered[-1] == 32 and set(ids).issubset(v9):
            ids = ordered
    if ids[-1] != 32:
        used = {d.get("LAYER", "") for tag in ("Track", "Arc", "Region", "Pad", "Polygon") for d in r[tag]}
        if any(i > 32 for i in ids) or any(re.fullmatch("PLANE[0-9]+", l) for l in used):
            raise DesignError("AD 内电层的实际层序不完整，无法确定过孔跨度，请核对 PCB 层叠")
        mids = sorted(int(l[3:]) + 1 for l in used if re.fullmatch("MID[0-9]+", l))
        ids = [1] + mids + [32]
    layers = []
    for idx, n in enumerate(ids):
        key = f"LAYER{n}"
        name = info.get(key + "NAME") or layer_id(n)
        if n in v9:
            name = info.get(f"V9_STACK_LAYER{v9[n]}_NAME") or name
        legacy = mm(info.get(key + "COPTHICK", 0))
        height = mm(info.get(key + "DIELHEIGHT", 0))
        er = num(info, key + "DIELCONST")
        entry = v9.get(n, names.get(name))
        if entry is not None:
            # Older compatibility attributes often retain the CAD program defaults.
            legacy = mm(info[f"V9_STACK_LAYER{entry}_COPTHICK"])
            dk = f"V9_STACK_LAYER{entry + 1}_"
            height = mm(info.get(dk + "DIELHEIGHT", 0))
            er = num(info, dk + "DIELCONST")
        layers.append(
            Layer(name, legacy * 1000 or None, height or None if idx < len(ids) - 1 else None, er or None)
        )
    return layers, {layer_id(n): i for i, n in enumerate(ids)}


def read_region(r):
    if "GEOMETRY" in r:
        return area_only(r["GEOMETRY"])
    if "MVX0" in r:

        def ring(prefix, n):
            return [
                (float(r[f"{prefix}VX{i}"]) * UNIT, float(r[f"{prefix}VY{i}"]) * UNIT) for i in range(n)
            ]

        outer = ring("M", int(r["MAINCONTOURVERTEXCOUNT"]))
        inner = [
            ring("H" + str(h), int(r[f"HOLE{h}VERTEXCOUNT"])) for h in range(int(r.get("HOLECOUNT", 0)))
        ]
        return area_only(Polygon(outer, inner))
    return outline(r)


def _bare_drill(d, width, height, drill, slot, kind):
    """A known unplated through cut with no land on any copper layer."""
    if d.get("PLATED") != "FALSE" or d.get("LAYER") != "MULTILAYER" or drill <= 0:
        return False
    if kind not in ("0", "2") or (kind == "2" and slot < drill):
        return False
    # Unknown per-layer overrides leave the pad unresolved. Do not replace
    # it with a board hole solely because its top dimensions are zero.
    known = {"XSIZE", "YSIZE", "XSIZEMID", "YSIZEMID", "XSIZEBOT", "YSIZEBOT"}
    if any(("XSIZE" in name or "YSIZE" in name) and name not in known for name in d):
        return False
    dimensions = [(width, height), *d.get("_INNER_SIZES", ())]
    for x, y in (("MIDW", "MIDH"), ("BOTW", "BOTH"), ("XSIZEMID", "YSIZEMID"), ("XSIZEBOT", "YSIZEBOT")):
        if x in d or y in d:
            if x not in d or y not in d:
                return False
            dimensions.append((mm(d[x]), mm(d[y])))
    # A slot may retain its finished length as the sole nonzero extent.
    return all(
        (x == 0 and y == 0) or (kind == "2" and min(x, y) == 0 and isclose(max(x, y), slot, abs_tol=1e-6))
        for x, y in dimensions
    )


def read_altium(data, title):
    binary = data.startswith(MAGIC)
    r = read_binary(data) if binary else ascii_records(data)
    info = {k: v for h in r["Board"] for k, v in h.items()}
    stack, layers = stackup(info, r)
    b = Board(title, "Altium PCB 6" if binary else "Altium ASCII", stack, outline(r["Board"][0]))
    b.origin = mm(info.get("ORIGINX", 0)), mm(info.get("ORIGINY", 0))
    nets = {q.get("ID", str(i)): q["NAME"] for i, q in enumerate(r["Net"])}
    b.declared_nets.update(nets.values())

    def netof(d, ident):
        nid = d.get("NET", "")
        if nid in ("", "-1", "65535"):
            return ""
        if nid not in nets:
            b.warn(f"未找到网络编号 {nid}", ident=ident)
        return nets.get(nid, "")

    refs = {}
    texts = defaultdict(list)
    for x in r["Text"]:
        if "COMPONENT" in x and (binary or x.get("COMMENT") == "TRUE"):
            texts[x["COMPONENT"]].append(x.get("TEXT", ""))
    for n, d in enumerate(r["Component"]):
        key = d.get("ID", str(n))
        ref = refs[key] = d.get("SOURCEDESIGNATOR") or f"@{key}"
        value = next((t for t in texts[key] if t != ref), d.get("COMMENT", ""))
        b.components.append(
            Component(
                ref, position(d), layers.get(d["LAYER"], 0), num(d, "ROTATION"), d.get("PATTERN", ""), value
            )
        )
    for n, d in enumerate(r["Pad"]):
        ident = f"P{n}"
        ref = refs.get(d.get("COMPONENT"), "")
        net = netof(d, ident)
        side = d.get("LAYER")
        drill = mm(d.get("HOLESIZE", 0))
        w, h = mm(d["XSIZE"]), mm(d["YSIZE"])
        unconnected = d.get("NET", "") in ("", "-1", "65535")
        if (
            unconnected
            and drill == 0
            and w > 0
            and h > 0
            and (
                side in ("TOPSOLDER", "BOTTOMSOLDER")
                or re.fullmatch(r"MECHANICAL(?:[1-9]|1[0-6])", side or "")
            )
        ):
            # A mask aperture or a drafting marker cannot be a DC terminal.
            # Use the original record index for subsequent pad identifiers.
            continue
        active = tuple(range(len(stack))) if side == "MULTILAYER" else (layers.get(side, -1),)
        angle = num(d, "ROTATION")
        shape = d["SHAPE"].upper()
        if shape not in (
            "ROUND",
            "RECTANGLE",
            "ROUNDEDRECTANGLE",
            "RECTANGULAR",
            "OCTAGONAL",
            "OCTAGON",
            "RECT",
        ):
            b.warn(f"未包含焊盘形状 {shape}", net, ident)
        kind = "oval" if shape == "ROUND" else "octagon" if shape.startswith("OCT") else "rect"
        radius = num(d, "TOPLAYERCRPCT") * 0.005 * min(w, h) if shape == "ROUNDEDRECTANGLE" else 0.0
        hole_kind = (d.get("HOLETYPE") or "0") if drill > 0 else "0"
        slot = mm(d.get("HOLEWIDTH", 0)) if hole_kind == "2" else 0.0
        slot_angle = angle + num(d, "HOLEROTATION")
        if drill < 0 or not all(isfinite(x) for x in (drill, slot, slot_angle)):
            raise DesignError(f"{ident} 孔径、槽长或方向无效")
        if hole_kind == "1":
            b.warn("方孔需要人工核对", net, ident)
        elif hole_kind == "2" and slot < drill:
            b.warn("槽孔总长小于孔径或未提供", net, ident)
        elif hole_kind not in {"0", "2"}:
            b.warn(f"未识别的焊盘孔型 {hole_kind}", net, ident)
        xy = position(d)
        if unconnected and _bare_drill(d, w, h, drill, slot, hole_kind):
            b.holes.append(capsule(xy, max(slot, drill), drill, slot_angle))
            continue
        padpos = spin(mm(d.get("PADXOFFSET0", 0)), mm(d.get("PADYOFFSET0", 0)), angle, xy)
        b.pads.append(
            Pad(
                ident,
                ref,
                d.get("NAME", ""),
                net,
                padpos,
                active,
                w,
                h,
                angle,
                kind,
                radius,
                drill,
                slot,
                slot_angle,
                d.get("PLATED", "TRUE") == "TRUE",
                None,
                xy if drill else None,
            )
        )
    for n, d in enumerate(r["Via"]):
        ident = f"V{n}"
        a = layers.get(d.get("STARTLAYER"))
        end = layers.get(d.get("ENDLAYER"))
        b.vias.append(
            Via(ident, netof(d, ident), position(d), mm(d["DIAMETER"]), mm(d["HOLESIZE"]), a, end)
        )
    polygons = {d.get("ID", str(i)): d for i, d in enumerate(r["Polygon"])}
    # Inverse plane strokes delimit voids rather than depositing copper.
    # Preserve the stack and via spans without creating false conductors.
    planes = {k for k in layers if k.startswith("PLANE")}
    for plane in sorted(planes):
        attached = {netof(d, key) for key, d in polygons.items() if d.get("LAYER") == plane}
        primary = info.get(plane + "NETNAME", "").strip()
        if primary and (not primary.startswith("(") or primary in b.declared_nets):
            # In some exports only the case of the net name differs.
            matches = {t for t in b.declared_nets if t.casefold() == primary.casefold()}
            attached.update(matches or {primary})
        attached.discard("")
        msg = f"AD 内电层 {stack[layers[plane]].name} 为负片，未还原最终铜面，无法计算关联网络"
        for net in sorted(attached):
            b.warn(msg, net, plane)
        if not attached:
            b.warn(msg, "*", plane, blocking=primary.casefold() != "(no net)")
    filled = set()
    for tag in ("Track", "Arc", "Fill", "Region"):
        for n, d in enumerate(r[tag]):
            ident = f"{tag[0]}{n}"
            k = d.get("LAYER", "")
            parent = d.get("POLYGON")
            cutout = d.get("ISBOARDCUTOUT") == "TRUE" or (tag == "Region" and d.get("KIND") == "2")
            if d.get("KEEPOUT") == "TRUE" or d.get("POLYGONOUTLINE") == "TRUE":
                continue
            silk = k in ("TOPOVERLAY", "BOTTOMOVERLAY")
            if not cutout and (k in planes or (k not in layers and not silk)):
                continue
            layer = layers.get(k, len(stack) - 1 if k == "BOTTOMOVERLAY" else 0)
            net = netof(d, ident) or netof(polygons.get(parent, {}), ident)
            if parent is not None and parent in polygons:
                filled.add(parent)
            if tag in ("Track", "Arc"):
                if tag == "Track":
                    pts = (position(d, "1"), position(d, "2"))
                else:
                    a = num(d, "STARTANGLE")
                    sweep = (num(d, "ENDANGLE") - a) % 360 or 360.0
                    pts = tuple(
                        arc(
                            (mm(d["LOCATION.X"]), mm(d["LOCATION.Y"])),
                            mm(d["RADIUS"]),
                            radians(a),
                            radians(sweep),
                        )
                    )
                (b.silk if silk else b.traces).append(Trace(ident, net, layer, pts, mm(d["WIDTH"])))
            elif not silk:
                geom = (
                    read_region(d)
                    if tag == "Region"
                    else rotate(box(*position(d, "1"), *position(d, "2")), num(d, "ROTATION"))
                )
                if geom.is_empty:
                    b.warn("未能读取铜面或开孔", net, ident)
                elif cutout:
                    b.holes.append(geom)
                elif d.get("KIND", "0") == "0":
                    b.regions.append(Region(ident, net, layer, geom))
    for k in polygons.keys() - filled:
        if polygons[k].get("LAYER") in layers and polygons[k].get("LAYER") not in planes:
            b.warn("缺少最终覆铜，请重新铺铜后保存", netof(polygons[k], k), k)
    return b.finish()
