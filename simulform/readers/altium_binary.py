"""Read the OLE PCB 6 streams. All measured lengths leave this module in mm.

An outer record is a primitive tag plus one or more length-prefixed subrecords.
Keep unknown indices intact so the common decoder can report missing references.
"""

from __future__ import annotations

from collections import defaultdict
from io import BytesIO
from struct import error as StructError
from struct import unpack_from

import olefile
from shapely import Polygon

from ..board import DesignError
from .geometry import MIL

UNIT = MIL / 10000
MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
PAD_SHAPES = {1: "ROUND", 2: "RECTANGLE", 3: "OCTAGONAL", 9: "ROUNDEDRECTANGLE"}


def properties(s):
    result = {}
    for pair in s.strip("\x00\r\n|").split("|"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            result[k.upper()] = v
    for k, v in tuple(result.items()):
        if k.startswith("%UTF8%"):
            try:
                result[k[6:]] = v.encode("latin1").decode("utf8")
            except (ValueError, UnicodeError):
                pass
    return result


def block(buf, pos):
    size = unpack_from("<I", buf, pos)[0] & 0xFFFFFF
    end = pos + 4 + size
    if end > len(buf):
        raise DesignError(f"AD 子记录在字节 {pos} 处不完整")
    return buf[pos + 4 : end], end


def layer_id(i):
    if 39 <= i <= 54:
        # PCB 6 internal planes are negative artwork. Their numeric IDs
        # occupy a separate range from the positive mid-layer signals.
        return f"PLANE{i - 38}"
    if 57 <= i <= 72:
        return f"MECHANICAL{i - 56}"
    return {
        1: "TOP",
        32: "BOTTOM",
        33: "TOPOVERLAY",
        34: "BOTTOMOVERLAY",
        37: "TOPSOLDER",
        38: "BOTTOMSOLDER",
        74: "MULTILAYER",
        56: "KEEPOUT",
    }.get(i, f"MID{i - 1}" if 1 < i < 32 else f"OTHER{i}")


def common(p):
    layer, flags, net, polygon, comp = unpack_from("<BHHHH", p, 0)
    out = dict(LAYER=layer_id(layer), KEEPOUT="TRUE" if flags & 0x100 else "FALSE")
    for k, i in [("NET", net), ("POLYGON", polygon), ("COMPONENT", comp)]:
        if i != 65535:
            out[k] = str(i)
    return out


def measure(p, n, keys):
    return {key: value * UNIT for key, value in zip(keys, unpack_from("<" + str(len(keys)) + "i", p, n))}


def read_pad(p, extra):
    d = common(p)
    d.update(measure(p, 13, ["X", "Y", "XSIZE", "YSIZE", "MIDW", "MIDH", "BOTW", "BOTH", "HOLESIZE"]))
    shp = p[49]
    if d["LAYER"] == "BOTTOM" and d["BOTW"] > 0 and d["BOTH"] > 0:
        d.update(XSIZE=d["BOTW"], YSIZE=d["BOTH"])
        shp = p[51]
    d["ROTATION"] = unpack_from("<d", p, 52)[0]
    d["PLATED"] = "TRUE" if p[60] else "FALSE"
    mode = p[62] if len(p) > 62 else 0
    d["PADMODE"] = str(mode)
    if mode in (1, 2):
        d["SHAPEMID"] = PAD_SHAPES.get(p[50], f"SHAPE{p[50]}")
        d["SHAPEBOT"] = PAD_SHAPES.get(p[51], f"SHAPE{p[51]}")
    # Pad subrecord 6 starts with the widths, heights and shape codes
    # for 29 inner layers, then one reserved byte. Byte 252 is a layer
    # shape, so interpreting it as the drill shape mislabels round holes.
    hole = 29 * (4 + 4 + 1) + 1
    if d["HOLESIZE"] > 0 and len(extra) > hole:
        d["HOLETYPE"] = str(extra[hole])
        if extra[hole] == 2:
            width, rotation = unpack_from("<id", extra, hole + 1)
            d.update(HOLEWIDTH=width * UNIT, HOLEROTATION=rotation)
    bare = d["HOLESIZE"] > 0 and min(d["XSIZE"], d["YSIZE"]) == 0
    # A zero top land alone cannot establish that this is a pure cut.
    if extra and bare and len(extra) < hole + 13:
        raise DesignError("AD 无焊环孔的各层尺寸或孔型记录不完整")
    if (mode == 2 or bare) and len(extra) >= hole:
        # Mid1 is the middle pair in the main record. Mid2 through Mid30
        # use the 29 additional pairs, indexed by AD layer ID, not stack order.
        sizes = unpack_from("<58i", extra, 0)
        d["_INNER_SIZES"] = tuple((x * UNIT, y * UNIT) for x, y in zip(sizes[:29], sizes[29:], strict=True))
        d["_INNER_SHAPES"] = tuple(PAD_SHAPES.get(v, f"SHAPE{v}") for v in extra[232:261])
    if len(extra) >= 596:
        idx = 31 if d["LAYER"] == "BOTTOM" else 0
        if extra[532 + idx] == 9:
            shp = 9
            d["TOPLAYERCRPCT"] = extra[564 + idx]
        if d["LAYER"] == "MULTILAYER":
            if mode in (1, 2):
                d["_ALT_SHAPES"] = extra[532:564]
                d["_CORNERS"] = extra[564:596]
            if any(extra[275:531]):
                offsets = unpack_from("<64i", extra, 275)
                for i, (x, y) in enumerate(zip(offsets[:32], offsets[32:], strict=True)):
                    d[f"PADXOFFSET{i}"] = x * UNIT
                    d[f"PADYOFFSET{i}"] = y * UNIT
            if any(extra[596:628]):
                d["_REMOVED"] = extra[596:628]
    d["SHAPE"] = PAD_SHAPES.get(shp, f"SHAPE{shp}")
    return d


def region(p, d):
    holes = unpack_from("<H", p, 14)[0]
    attr, off = block(p, 18)
    d.update(properties(attr.decode("latin1")))
    rings = []
    for _ in range(1 + holes):
        n = unpack_from("<I", p, off)[0]
        off += 4
        if n > (len(p) - off) // 16:
            raise DesignError("AD 铜皮顶点数与数据不符")
        rings.append(
            [(x * UNIT, y * UNIT) for x, y in (unpack_from("<dd", p, off + 16 * i) for i in range(n))]
        )
        off += 16 * n
    d["GEOMETRY"] = Polygon(rings[0], rings[1:])


def pascal(raw):
    if not raw:
        return ""
    val = raw[1 : 1 + raw[0]]
    try:
        return val.decode("utf-8")
    except UnicodeDecodeError:
        return val.decode("gb18030", "replace")


def primitive(buf, i, tag):
    if buf[i] != tag:
        raise DesignError(f"AD 图元类型不匹配，字节偏移 {i}")
    p, i = block(buf, i + 1)
    if tag == 2:
        name = pascal(p)
        for _ in range(4):
            p, i = block(buf, i)
        extra, i = block(buf, i)
        return dict(read_pad(p, extra), NAME=name), i
    d = common(p)
    if tag == 1:
        d.update(measure(p, 13, ["LOCATION.X", "LOCATION.Y", "RADIUS"]))
        d["STARTANGLE"], d["ENDANGLE"], width = unpack_from("<ddi", p, 25)
        d["WIDTH"] = width * UNIT
    elif tag == 3:
        d.update(measure(p, 13, ["X", "Y", "DIAMETER", "HOLESIZE"]))
        d.update(STARTLAYER=layer_id(p[29]), ENDLAYER=layer_id(p[30]))
    elif tag == 4:
        d.update(measure(p, 13, ["X1", "Y1", "X2", "Y2", "WIDTH"]))
    elif tag == 5:
        txt, i = block(buf, i)
        d.update(TEXT=pascal(txt))
    elif tag == 6:
        d.update(measure(p, 13, ["X1", "Y1", "X2", "Y2"]))
        d["ROTATION"] = unpack_from("<d", p, 29)[0]
    elif tag == 11:
        region(p, d)
    return d, i


def read_binary(data):
    records = defaultdict(list)
    try:
        with olefile.OleFileIO(BytesIO(data)) as ole:
            if not ole.exists("Board6/Data"):
                raise DesignError("不是 Altium PCB 6 复合文档，未找到 Board6/Data")
            for kind, tag in [
                ("Board", 0),
                ("Net", 0),
                ("Component", 0),
                ("Polygon", 0),
                ("Track", 4),
                ("Arc", 1),
                ("Via", 3),
                ("Pad", 2),
                ("Region", 11),
                ("Fill", 6),
                ("Text", 5),
            ]:
                stream = kind + ("6" if kind == "Board" else "s6") + "/Data"
                if not ole.exists(stream):
                    continue
                buf = ole.openstream(stream).read()
                i = 0
                while i < len(buf):
                    if tag:
                        d, i = primitive(buf, i, tag)
                    else:
                        raw, i = block(buf, i)
                        d = properties(raw.decode("latin1"))
                        d["ID"] = str(len(records[kind]))
                    records[kind].append(d)
    except (StructError, IndexError, ValueError, OSError) as e:
        if isinstance(e, DesignError):
            raise
        raise DesignError(f"AD 二进制数据不完整或不受支持 ({e})") from e
    return records
