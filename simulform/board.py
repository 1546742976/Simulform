"""Physical board data. Coordinates are Cartesian (positive Y up), in mm.

Preserve source coordinates and identifiers. An unknown electrical connection stays
unknown. Only final copper, never a zone's requested boundary, belongs in regions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from math import isfinite
from pathlib import Path

import shapely as sh
from shapely import Geometry, LineString, Point, Polygon, box
from shapely.affinity import rotate, translate

XY = tuple[float, float]


class DesignError(ValueError):
    """The design or its simulation inputs are incomplete or inconsistent."""


@dataclass(frozen=True, slots=True)
class Issue:
    message: str
    net: str = "*"
    source_id: str = ""
    blocking: bool = True

    def __str__(self):
        return " · ".join(
            s for s in (self.source_id, self.net if self.net != "*" else "", self.message) if s
        )


@dataclass(frozen=True, slots=True)
class Layer:
    name: str
    copper_um: float | None = None
    dielectric_mm: float | None = None
    er: float | None = None


@dataclass(frozen=True, slots=True)
class Component:
    ref: str
    pos: XY
    side: int
    angle: float = 0
    footprint: str = ""
    value: str = ""
    part: str = ""


@dataclass(frozen=True, slots=True)
class Trace:
    ident: str
    net: str
    layer: int
    points: tuple[XY, ...]
    width: float

    def shape(self):
        return LineString(self.points).buffer(self.width * 0.5, quad_segs=8)


def local(shape: Geometry, pos: XY, angle: float) -> Geometry:
    if angle:
        shape = rotate(shape, angle, origin=(0, 0))
    return translate(shape, *pos)


def capsule(pos: XY, w: float, h: float, angle: float = 0) -> Geometry:
    if abs(w - h) < 1e-8:
        return Point(pos).buffer(0.5 * w, quad_segs=12)
    dx, dy = max(w - h, 0) * 0.5, max(h - w, 0) * 0.5
    return local(LineString([(-dx, -dy), (dx, dy)]).buffer(min(w, h) * 0.5, quad_segs=12), pos, angle)


@dataclass(frozen=True, slots=True)
class Pad:
    ident: str
    ref: str
    number: str
    net: str
    pos: XY
    layers: tuple[int, ...]
    width: float
    height: float
    angle: float = 0
    kind: str = "rect"
    rounding: float = 0  # radius in mm
    drill: float = 0
    slot: float = 0
    slot_angle: float = 0  # global angle of long axis
    plated: bool = True
    polygon: Geometry | None = None
    hole_center: XY | None = None
    # Only nonuniform pads store a contour per layer. A removed land has
    # an empty contour; the plated hole still spans the entire pad stack.
    lands: tuple[Geometry, ...] = ()

    @property
    def name(self):
        return f"{self.ref}.{self.number}" if self.ref else self.ident

    def land_groups(self):
        """Group identical contours for rendering or indexing a single pad."""
        if not self.lands:
            yield self.layers, self.outer()
            return
        groups = {}
        for layer, shape in zip(self.layers, self.lands, strict=True):
            if not shape.is_empty:
                groups.setdefault(shape, []).append(layer)
        for shape, layers in groups.items():
            yield tuple(layers), shape

    def outer(self, layer: int | None = None):
        if layer is not None:
            if layer not in self.layers:
                return Polygon()
            if self.lands:
                return self.lands[self.layers.index(layer)]
        if self.polygon is not None:
            return self.polygon
        if self.width <= 0 or self.height <= 0:
            return Polygon()
        if self.kind == "oval":
            return capsule(self.pos, self.width, self.height, self.angle)
        x, y = self.width * 0.5, self.height * 0.5
        r = min(x, y, self.rounding)
        if r >= min(x, y) - 1.0e-9:
            return capsule(self.pos, self.width, self.height, self.angle)
        p = box(-x + r, -y + r, x - r, y - r)
        if r > 0:
            p = p.buffer(r, quad_segs=8)
        if self.kind == "octagon":
            d = min(x, y) * (2 - 2**0.5)
            p = Polygon(
                [
                    (x, y - d),
                    (x - d, y),
                    (-x + d, y),
                    (-x, y - d),
                    (-x, -y + d),
                    (-x + d, -y),
                    (x - d, -y),
                    (x, -y + d),
                ]
            )
        return local(p, self.pos, self.angle)

    def hole(self):
        return capsule(
            self.hole_center or self.pos, max(self.slot, self.drill), self.drill, self.slot_angle
        )

    def shape(self, layer: int | None = None):
        s = self.outer(layer)
        return s.difference(self.hole()) if self.drill else s


@dataclass(frozen=True, slots=True)
class Via:
    ident: str
    net: str
    pos: XY
    diameter: float
    drill: float
    start: int | None
    end: int | None
    unused: tuple[int, ...] = ()

    @property
    def layers(self):
        if self.start is None or self.end is None:
            return ()
        return tuple(i for i in range(self.start, self.end + 1) if i not in self.unused)

    def hole(self):
        return Point(self.pos).buffer(0.5 * self.drill, quad_segs=12)

    def shape(self):
        return Point(self.pos).buffer(0.5 * self.diameter, quad_segs=12).difference(self.hole())


@dataclass(frozen=True, slots=True)
class Region:
    ident: str
    net: str
    layer: int
    geometry: Geometry


def area_only(geometry: Geometry) -> Geometry:
    if not geometry.is_valid:
        geometry = sh.make_valid(geometry)
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    parts = [area_only(g) for g in getattr(geometry, "geoms", ()) if g.area > 0]
    return sh.union_all(parts) if parts else Polygon()


@dataclass
class Board:
    title: str
    source_format: str
    layers: list[Layer]
    outline: Geometry = field(default_factory=Polygon)
    components: list[Component] = field(default_factory=list)
    pads: list[Pad] = field(default_factory=list)
    traces: list[Trace] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    regions: list[Region] = field(default_factory=list)
    holes: list[Geometry] = field(default_factory=list)
    silk: list[Trace] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    declared_nets: set[str] = field(default_factory=set)
    source: Path | None = None
    key: str = ""
    fingerprint: str = ""
    origin: XY = (0.0, 0.0)  # fabrication zero, in original design coordinates

    def warn(self, message: str, net: str = "*", ident: str = "", *, blocking: bool = True):
        self.issues.append(Issue(message, net or "*", ident, blocking))

    @cached_property
    def nets(self):
        names = {p.net for items in (self.pads, self.traces, self.vias, self.regions) for p in items}
        return sorted((names | self.declared_nets) - {""}, key=str.casefold)

    @cached_property
    def by_id(self):
        return {p.ident: p for p in self.pads}

    @cached_property
    def component_sides(self):
        return {c.ref: c.side for c in self.components}

    def terminal_layer(self, pad: Pad) -> int:
        """The face where the external pin contacts the copper, before barrel losses."""
        side = self.component_sides.get(pad.ref)
        return side if side in pad.layers else pad.layers[0]

    def pad(self, name: str):
        if name in self.by_id:
            return self.by_id[name]
        match = [p for p in self.pads if p.name == name]
        if len(match) != 1:
            raise DesignError(f"找不到唯一的焊盘 {name}，请重新选点")
        return match[0]

    @property
    def size(self):
        a, b, c, d = self.outline.bounds
        return c - a, d - b

    def summary(self):
        return dict(
            title=self.title,
            format=self.source_format,
            key=self.key,
            size_mm=list(self.size),
            layers=[l.name for l in self.layers],
            components=len(self.components),
            pads=len(self.pads),
            traces=len(self.traces),
            vias=len(self.vias),
            regions=len(self.regions),
            nets=len(self.nets),
            holes=len(self.holes),
            issues=[str(i) for i in self.issues],
            fingerprint=self.fingerprint,
        )

    def finish(self):
        if not self.layers:
            raise DesignError("未找到可识别的铜层")
        if len(self.pads) != len(self.by_id):
            raise DesignError("焊盘内部编号重复，无法唯一定位")
        for v in self.vias:
            if v.start is None or v.end is None or not (0 <= v.start < v.end < len(self.layers)):
                self.warn("过孔起止层缺失或无效", v.net, v.ident)
            if not (0 < v.drill < v.diameter):
                self.warn("孔径或外径无效", v.net, v.ident)
        for p in self.pads:
            if not (p.layers and min(p.layers) >= 0 and max(p.layers) < len(self.layers)):
                self.warn("焊盘所在层无效", p.net, p.ident)
            if p.lands and len(p.lands) != len(p.layers):
                raise DesignError(f"{p.name} 焊盘图形与层数不一致")
            if p.lands and all(g.is_empty for g in p.lands):
                self.warn("焊盘所有铜层均无焊环", p.net, p.ident)
            elif not p.lands and not (p.width > 0 and p.height > 0):
                self.warn("焊盘尺寸无效", p.net, p.ident)
        for t in self.traces:
            if t.width <= 0 or len(t.points) < 2 or not 0 <= t.layer < len(self.layers):
                self.warn("走线宽度、端点或层无效", t.net, t.ident)
        if self.outline.is_empty:
            coords = [p.pos for p in self.pads + self.vias] + [p for t in self.traces for p in t.points]
            if not coords:
                raise DesignError("未找到板框或铜图元")
            self.outline = sh.MultiPoint(coords).envelope.buffer(1, join_style="mitre")
            self.warn("缺少闭合板框，按图元外包框预览，不能验收板边与散热", blocking=False)
        self.outline = area_only(self.outline)
        if self.outline.is_empty or not all(isfinite(x) and 0 < x < 1.0e5 for x in self.size):
            raise DesignError("板框尺寸无效，请检查单位")
        return self
