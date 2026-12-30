"""Geometry conversion, arc interpolation and odd/even contour handling."""

from math import acos, atan2, ceil, cos, hypot, pi, radians, sin, tan

import shapely as sh
from shapely import LineString, Point, Polygon, box
from shapely.affinity import rotate

from ..board import XY, DesignError, area_only

MIL = 0.0254
TOL = 0.001  # maximum chord deviation, mm


def spin(x: float, y: float, deg: float, origin: XY = (0.0, 0.0)) -> XY:
    a = radians(deg)
    return origin[0] + x * cos(a) - y * sin(a), origin[1] + x * sin(a) + y * cos(a)


def arc(center: XY, radius: float, angle_rad: float, sweep_rad: float, tol=TOL) -> list[XY]:
    if not (0 < radius <= 1e6 and abs(sweep_rad) < 7):
        raise DesignError("圆弧半径或转角超出范围")
    n = max(2, ceil(abs(sweep_rad) / min(0.18, 2 * acos(max(-1.0, 1 - tol / radius)))))
    return [
        (
            center[0] + radius * cos(angle_rad + sweep_rad * i / n),
            center[1] + radius * sin(angle_rad + sweep_rad * i / n),
        )
        for i in range(n + 1)
    ]


def bend(start: XY, end: XY, sweep: float) -> list[XY]:
    dx, dy = end[0] - start[0], end[1] - start[1]
    if abs(sweep) < 1e-6 or hypot(dx, dy) < 1e-8:
        return [start, end]
    a = radians(sweep)
    k = 0.5 / tan(a * 0.5)
    center = start[0] + 0.5 * dx - dy * k, start[1] + 0.5 * dy + dx * k
    x, y = start[0] - center[0], start[1] - center[1]
    points = arc(center, hypot(x, y), atan2(y, x), a)
    points[0], points[-1] = start, end
    return points


def path_pts(path, unit=MIL) -> list[XY]:
    if not path:
        return []
    if path[0] in ("CIRCLE", "C"):
        _, x, y, r = path[:4]
        return arc((x * unit, y * unit), r * unit, 0, 2 * pi)
    if path[0] in ("R", "RECT"):
        _, x, y, w, h = path[:5]
        r = min(w / 2, h / 2, path[6] if len(path) > 6 and isinstance(path[6], (int, float)) else 0)
        p = box((x + r) * unit, (y - h + r) * unit, (x + w - r) * unit, (y - r) * unit)
        if r:
            p = p.buffer(r * unit, quad_segs=24)
        if len(path) > 5 and path[5]:
            p = rotate(p, path[5], origin=(x * unit, y * unit))
        return list(p.exterior.coords)
    i, pts = 0, []
    while i < len(path):
        if path[i] in ("L", "M"):
            i += 1
        elif path[i] in ("Z", "z"):
            pts.append(pts[0])
            i += 1
            continue
        elif path[i] in ("ARC", "A"):
            angle, x, y = path[i + 1 : i + 4]
            pts.extend(bend(pts[-1], (x * unit, y * unit), angle)[1:])
            i += 4
            continue
        if i < len(path):
            if not isinstance(path[i], (float, int)):
                raise DesignError(f"未支持的路径指令 {str(path[i])[:40]}")
            pts.append((path[i] * unit, path[i + 1] * unit))
            i += 2
    return pts


def contours(paths, unit=MIL):
    if paths and not isinstance(paths[0], list):
        paths = [paths]
    polygons = [p for path in paths if len(p := path_pts(path, unit)) >= 3]
    if not polygons:
        return Polygon()
    return area_only(Polygon(polygons[0], polygons[1:]))


def outline_from_edges(board, edges, cutouts=()):
    closed, open_lines = [], []
    for p in edges:
        if len(p) < 2:
            continue
        if len(p) > 2 and Point(p[0]).distance(Point(p[-1])) < 0.005:
            closed.append(area_only(Polygon(p)))
        else:
            open_lines.append(LineString(p))
    if open_lines:
        lines = sh.union_all(open_lines, grid_size=0.001)
        closed.extend(sh.get_parts(sh.polygonize(sh.get_parts(lines))))
    result = Polygon()
    for p in closed:
        result = result.symmetric_difference(p)
    if cutouts and not result.is_empty:
        result = result.difference(sh.union_all(cutouts))
    board.outline = result
