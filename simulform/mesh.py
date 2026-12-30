"""Conforming P1 triangular copper sheet mesh in mm.

Recover every polygon edge by splitting missing constraints before accepting
Delaunay triangles. A centroid-only crop would short narrow slots. Check area
coverage and fail closed if the domain cannot be represented.
"""

from dataclasses import dataclass

import numpy as np
import shapely as sh
from scipy.spatial import Delaunay, QhullError

from .board import DesignError

MAX_VERTICES = 600_000


@dataclass
class Triangles:
    points: np.ndarray
    triangles: np.ndarray

    @property
    def xy(self):
        return self.points[self.triangles]

    @property
    def area(self):
        return abs(twice_area(self.xy)) * 0.5


def twice_area(p):
    ab = p[:, 1] - p[:, 0]
    ac = p[:, 2] - p[:, 0]
    return ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]


def gradients(xy):
    """Return triangle areas (mm²) and ∇N for affine nodal basis functions (1/mm)."""
    twice = twice_area(xy)
    if np.any(np.abs(twice) < 1.0e-16):
        raise DesignError("存在退化单元，请检查铜面顶点")
    ab = xy[:, [1, 2, 0]] - xy[:, [2, 0, 1]]
    grad = np.stack((ab[:, :, 1], -ab[:, :, 0]), axis=2) / twice[:, None, None]
    return np.abs(twice) * 0.5, grad


def _points(poly, h):
    edges = sh.get_rings(sh.segmentize(poly, h))
    rings = [sh.get_coordinates(r)[:-1] for r in edges]
    boundary = np.concatenate(rings)
    starts = np.arange(len(boundary))
    ends = starts + 1
    offsets = np.cumsum([len(q) for q in rings])
    ends[offsets - 1] = np.r_[0, offsets[:-1]]
    # Equilateral interior lattice. Generate in strips to bound temporary arrays.
    x0, y0, x1, y1 = poly.bounds
    dy = np.sqrt(0.75) * h
    nx, ny = int((x1 - x0) / h) + 1, int((y1 - y0) / dy) + 1
    if poly.area / h**2 > MAX_VERTICES * 0.85 or nx * ny > 30_000_000 or len(boundary) > MAX_VERTICES:
        raise DesignError("单层网格过大，请增大电网格步长或缩小求解范围")
    # Keep the staggered lattice off the boundary. After rounding a point a
    # fraction of a nanometre inside a straight CAD edge could otherwise lie
    # *on* the edge and defeat its recovery. Only interior samples use this
    # clearance. All original boundaries, slots and holes stay unchanged.
    interior = poly.buffer(-0.03 * h, quad_segs=2)
    sh.prepare(interior)
    pieces = [boundary]
    for j in range(0, ny, 128):
        rows = np.arange(j, min(j + 128, ny))
        xx = x0 + (np.arange(nx)[None, :] + 0.25 + (rows[:, None] % 2) * 0.5) * h
        yy = np.broadcast_to((y0 + (rows + 0.5) * dy)[:, None], xx.shape)
        mask = sh.contains_xy(interior, xx, yy)
        if np.any(mask):
            pieces.append(np.column_stack((xx[mask], yy[mask])))
    pts, rev = np.unique(np.round(np.concatenate(pieces), 10), axis=0, return_inverse=True)
    rev = rev.reshape(-1)
    pairs = np.column_stack([rev[starts], rev[ends]])
    return pts, pairs[pairs[:, 0] != pairs[:, 1]]


def _edge_id(edges, n):
    a, b = edges.T
    return np.minimum(a, b).astype(np.int64) * n + np.maximum(a, b)


def _cdt_fallback(poly, h):
    # GEOS' constrained triangulator preserves even touching hole rings. Subdivide
    # large faces coherently once so concave fallback domains have interior nodes.
    cells = sh.get_parts(sh.constrained_delaunay_triangles(sh.segmentize(poly, h)))
    if not len(cells):
        raise DesignError("无法对该铜皮划分受约束网格")
    tri = sh.get_coordinates(cells).reshape((-1, 4, 2))[:, :3]
    a, b, c = tri.transpose((1, 0, 2))
    ab, bc, ca = (a + b) * 0.5, (b + c) * 0.5, (c + a) * 0.5
    tri = np.concatenate(
        [np.stack(s, axis=1) for s in ((a, ab, ca), (ab, b, bc), (bc, c, ca), (ca, ab, bc))]
    )
    pts, rev = np.unique(tri.reshape(-1, 2), axis=0, return_inverse=True)
    return Triangles(pts, rev.reshape((-1, 3)))


def triangulate(poly, h):
    if poly.geom_type != "Polygon" or not poly.is_valid or not poly.area > 0:
        raise DesignError("有限元网格需要有效的非空铜面")
    sh.prepare(poly)
    pts, edges = _points(poly, h)
    mesh = None
    for _ in range(12):
        if len(pts) > MAX_VERTICES:
            raise DesignError("网格节点过多，请加大步长")
        try:
            cells = Delaunay(pts).simplices
        except QhullError:
            break
        n = len(pts)
        sides = cells[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
        existing = _edge_id(sides, n)
        ok = np.isin(_edge_id(edges, n), existing)
        if ok.all():
            center = pts[cells].mean(axis=1)
            cells = cells[sh.contains_xy(poly, center[:, 0], center[:, 1])]
            # Rounded CAD coordinates can make three collinear points look
            # like a triangle, particularly after splitting a diagonal. Reject
            # numerical zero height relative to the longest edge, then verify
            # the total area again (including any true narrow copper bridge).
            p = pts[cells]
            span = np.max(np.ptp(p, axis=1), axis=1)
            keep = np.abs(twice_area(p)) > np.maximum(1.0e-15, span * 1.0e-10)
            mesh = Triangles(pts, cells[keep])
            break
        missing = edges[~ok]
        mid = pts[missing].mean(axis=1)
        indices = np.arange(n, n + len(mid))
        pts = np.concatenate([pts, mid])
        edges = np.concatenate(
            (
                edges[ok],
                np.column_stack([missing[:, 0], indices]),
                np.column_stack([indices, missing[:, 1]]),
            )
        )
    if mesh is None or abs(mesh.area.sum() - poly.area) > max(1.0e-9, poly.area * 1.0e-8):
        mesh = _cdt_fallback(poly, h)
    if abs(mesh.area.sum() - poly.area) > max(1.0e-9, poly.area * 1.0e-8):
        raise DesignError("网格未覆盖原始铜面，已停止计算")
    return mesh
