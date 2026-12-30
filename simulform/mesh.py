"""Conforming P1 triangular copper sheet mesh in mm.

Recover the polygon edges before cropping the Delaunay mesh. A centroid-only
crop could short narrow slots. Verify coverage and resolution on every path.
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
    if poly.length / h > MAX_VERTICES or sh.get_num_coordinates(poly) > MAX_VERTICES + 1:
        raise DesignError("铜面边界节点过多，请增大步长或缩小求解范围")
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


def _cuts(poly, lo, hi, axis, h):
    # Place the cuts in the largest available gap between projected vertices.
    # A cut through a tangent hole can otherwise add near-zero-area triangles.
    phase = ((sh.get_coordinates(poly)[:, axis] - lo[axis]) / h) % 1
    gaps = np.sort(np.clip(np.r_[0.2, phase, 0.8], 0.2, 0.8))
    k = np.diff(gaps).argmax()
    shift = (gaps[k] + gaps[k + 1]) * 0.5
    positions = lo[axis] + (np.arange(np.ceil((hi[axis] - lo[axis]) / h)) + shift) * h
    positions = positions[positions < hi[axis]]
    cuts = np.empty((len(positions), 2, 2))
    cuts[:, :, axis] = positions[:, None]
    cuts[:, :, 1 - axis] = (lo[1 - axis] - h, hi[1 - axis] + h)
    return sh.linestrings(cuts)


def _band_mesh(poly, h, axis):
    """Build shared, subdivided strip boundaries before constrained triangulation."""
    lo, hi = np.array(poly.bounds).reshape(2, 2)
    pieces = [sh.get_rings(poly), _cuts(poly, lo, hi, axis, h)]
    # Limit strip aspect ratios. Skip the crosscuts for very sparse boards
    # to avoid materializing a large grid over empty space.
    if np.prod((hi - lo) / h) < MAX_VERTICES * 2:
        pieces.append(_cuts(poly, lo, hi, 1 - axis, 24 * h))
    lines = np.concatenate(pieces)
    edges = sh.get_parts(sh.node(sh.multilinestrings(lines)))
    # Sparse copper may have a large bounding box. Do not densify empty space.
    if sh.length(edges).sum() / h > MAX_VERTICES:
        probes = sh.line_interpolate_point(edges, 0.5, normalized=True)
        edges = edges[sh.dwithin(poly, probes, 1e-9)]
        if sh.length(edges).sum() / h > MAX_VERTICES * 1.5:
            return None
    faces = sh.get_parts(sh.polygonize(sh.segmentize(edges, h)))
    inside = faces[sh.contains(poly, sh.point_on_surface(faces))]
    cells = sh.get_coordinates(sh.constrained_delaunay_triangles(inside)).reshape(-1, 4, 2)
    if not 0 < len(cells) <= 2 * MAX_VERTICES:
        return None
    pts, rev = np.unique(cells[:, :3].reshape(-1, 2), axis=0, return_inverse=True)
    if len(pts) > MAX_VERTICES:
        return None
    mesh = Triangles(pts, rev.reshape(-1, 3))
    rim = _rim(mesh.triangles, len(pts))
    if rim is None:
        return None
    a, b = np.divmod(rim, len(pts))
    perimeter = np.linalg.norm(pts[a] - pts[b], axis=1).sum()
    if abs(perimeter - poly.length) > max(1e-8, poly.length * 1e-10):
        return None
    return mesh


def _resolved(mesh, poly, h):
    if mesh is None or not len(mesh.triangles):
        return False
    area = mesh.area
    if area.min() <= 5.0e-17 or abs(area.sum() - poly.area) > max(1e-9, poly.area * 1e-8):
        return False
    # Area alone cannot detect a few large faces across a wide copper plane.
    for start in range(0, len(mesh.triangles), 65536):
        p = mesh.points[mesh.triangles[start : start + 65536]]
        sides = p - p[:, [1, 2, 0]]
        if np.any(np.einsum("ijk,ijk->ij", sides, sides) > (1.5 * h) ** 2):
            return False
    return True


def _cdt_fallback(poly, h):
    lo, hi = np.array(poly.bounds).reshape(2, 2)
    first = int(np.argmax(hi - lo))
    for axis in (first, 1 - first):
        try:
            mesh = _band_mesh(poly, h, axis)
        except sh.errors.GEOSException:
            continue
        if _resolved(mesh, poly, h):
            return mesh
    raise DesignError("无法在给定步长下可靠划分铜面，请检查极短铜边或调整电网格步长")


def _sides(cells):
    return cells[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)


def _rim(cells, n):
    edges, counts = np.unique(_edge_id(_sides(cells), n), return_counts=True)
    if np.any(counts > 2):
        return None
    return edges[counts == 1]


def _restore_edges(pts, cells, missing):
    """Retriangulate only faces cut by an unrecovered CAD segment.

    Near-parallel sides of a very thin slot can force thousands of midpoint
    insertions. Keep the existing lattice and every edge which meets the
    missing constraints at most at a shared endpoint.
    """
    cuts = sh.STRtree(sh.linestrings(pts[missing]))
    indices = []
    for start in range(0, len(cells), 32768):
        faces = sh.polygons(pts[cells[start : start + 32768]])
        i, j = cuts.query(faces, predicate="intersects")
        cross = sh.relate_pattern(faces[i], cuts.geometries[j], "T********")
        indices.append(start + i[cross])
    touched = np.unique(np.concatenate(indices))
    if not len(touched):
        return None
    old = cells[touched]
    pairs = np.unique(np.sort(_sides(old), axis=1), axis=0)
    lines = sh.linestrings(pts[pairs])
    i, j = cuts.query(lines, predicate="intersects")
    compatible = sh.relate_pattern(lines[i], cuts.geometries[j], "FF*F*****")
    keep = np.ones(len(lines), dtype=bool)
    keep[i[~compatible]] = False
    loops = sh.get_parts(sh.polygonize(np.concatenate([lines[keep], cuts.geometries])))
    # A cut may wrap around an intact island. Its interior is not in the patch.
    patches = sh.STRtree(sh.polygons(pts[old]))
    inside, _ = patches.query(sh.point_on_surface(loops), predicate="covered_by")
    parts = sh.constrained_delaunay_triangles(loops[np.unique(inside)])
    xy = sh.get_coordinates(parts).reshape(-1, 4, 2)[:, :3]
    lookup = {tuple(pts[k]): k for k in np.unique(np.concatenate([pairs, missing]))}
    local = np.array([lookup[tuple(p)] for p in xy.reshape(-1, 2)], dtype=cells.dtype).reshape(-1, 3)
    rim = _rim(old, len(pts))
    if rim is None or not np.array_equal(rim, _rim(local, len(pts))):
        return None
    if not np.isin(_edge_id(missing, len(pts)), _edge_id(_sides(local), len(pts))).all():
        return None
    return np.concatenate([np.delete(cells, touched, axis=0), local])


def _interior(poly, pts, cells):
    center = pts[cells].mean(axis=1)
    cells = cells[sh.contains_xy(poly, center[:, 0], center[:, 1])]
    # Rounded CAD coordinates can make three collinear points look like
    # a triangle. Remove only numerical zero height and verify total area.
    p = pts[cells]
    span = np.max(np.ptp(p, axis=1), axis=1)
    keep = np.abs(twice_area(p)) > np.maximum(1.0e-15, span * 1.0e-10)
    return Triangles(pts, cells[keep])


def _delaunay(poly, pts, edges):
    origin = None
    previous_missing = 0
    for step in range(12):
        n = len(pts)
        if n > MAX_VERTICES:
            raise DesignError("网格节点过多，请加大步长")
        tri = Delaunay(pts if origin is None else pts - origin)
        cells = tri.simplices
        dropped = len(tri.coplanar) > 0
        del tri
        ok = np.isin(_edge_id(edges, n), _edge_id(_sides(cells), n))
        if ok.all():
            mesh = _interior(poly, pts, cells)
            break
        # If Qhull dropped a CAD vertex, bisecting its incident edges
        # makes the problem worse. Change only the triangulator's origin.
        if dropped and origin is None:
            origin = (pts.min(axis=0) + pts.max(axis=0)) * 0.5
            continue
        missing = edges[~ok]
        # On a long, narrow slot successive bisections can double the
        # number of constraints. Stop before exhausting the vertex budget.
        growing = step >= 6 and len(missing) > max(16, 1.5 * previous_missing)
        retry_limit = 3 if origin is not None else 11
        if dropped or growing or step >= retry_limit or n + len(missing) > MAX_VERTICES:
            repaired = _restore_edges(pts, cells, missing)
            if repaired is None:
                return None
            mesh = _interior(poly, pts, repaired)
            break
        previous_missing = len(missing)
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
    else:
        return None
    # Every external edge, including slots and hole walls, must be present
    # exactly once after clipping. A gap or a hanging node also fails this test.
    if np.array_equal(_rim(mesh.triangles, n), np.sort(_edge_id(edges, n))):
        return mesh
    return None


def triangulate(poly, h):
    if not np.isfinite(h) or h <= 0:
        raise DesignError("电网格步长应为有限正数")
    if poly.geom_type != "Polygon" or not poly.is_valid or not poly.area > 0:
        raise DesignError("有限元网格需要有效的非空铜面")
    sh.prepare(poly)
    pts, edges = _points(poly, h)
    try:
        mesh = _delaunay(poly, pts, edges)
    except (QhullError, sh.errors.GEOSException):
        mesh = None
    if not _resolved(mesh, poly, h):
        return _cdt_fallback(poly, h)
    return mesh
